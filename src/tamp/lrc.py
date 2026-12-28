"""Lyrics: LRC (timed by line or by word) and plain text, and finding what to highlight."""

from __future__ import annotations

import bisect
import codecs
import re
import unicodedata
from dataclasses import dataclass

_TIME = re.compile(r"\[(\d+):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_WORD_TIME = re.compile(r"<(\d+):(\d{1,2})(?:[.:](\d{1,3}))?>")  # enhanced LRC: one before each word
_TAG = re.compile(r"^\[(ar|ti|al|by|offset|length|re|ve):.*\]$", re.IGNORECASE)
_OFFSET = re.compile(r"^\[offset:\s*([+-]?\d+)\]$", re.IGNORECASE)


@dataclass(frozen=True)
class Word:
    time_ms: int
    text: str  # with the space after it, so a line's words join up to its text


@dataclass(frozen=True)
class Line:
    time_ms: int | None
    text: str
    words: tuple[Word, ...] = ()  # empty when only the whole line has a time


@dataclass(frozen=True)
class Lyrics:
    lines: tuple[Line, ...]
    timed: bool

    def index_at(self, position_ms: int) -> int:
        """The line being sung at `position_ms` (-1 before the first one, or if untimed)."""
        if not self.timed:
            return -1
        times = [line.time_ms or 0 for line in self.lines]
        return bisect.bisect_right(times, position_ms) - 1

    @property
    def worded(self) -> bool:
        return any(line.words for line in self.lines)

    def spot_at(self, position_ms: int) -> tuple[int, int]:
        """The line and the word in it being sung (-1 for none, or a line without word times)."""
        index = self.index_at(position_ms)
        if index < 0:
            return -1, -1
        times = [word.time_ms for word in self.lines[index].words]
        return index, bisect.bisect_right(times, position_ms) - 1


def _ms(minutes: str, seconds: str, fraction: str | None) -> int:
    frac = (fraction or "0").ljust(3, "0")[:3]
    return (int(minutes) * 60 + int(seconds)) * 1000 + int(frac)


def _words(body: str, line_ms: int, shift_ms: int) -> tuple[Word, ...]:
    """The words of "<00:01.00>one <00:01.40>two<00:02.00>", their times moved by `shift_ms`.
    Text before the first time starts with the line."""
    lead, *rest = _WORD_TIME.split(body)
    if not rest:
        return ()
    pieces = [(line_ms, lead)]
    pieces += [(_ms(*rest[i : i + 3]) + shift_ms, rest[i + 3]) for i in range(0, len(rest), 4)]
    words: list[Word] = []
    for time_ms, piece in pieces:
        text = re.sub(r"\s+", " ", piece)
        if text.startswith(" "):  # the space belongs to the word before
            text = text[1:]
            if words and not words[-1].text.endswith(" "):
                words[-1] = Word(words[-1].time_ms, words[-1].text + " ")
        if text:  # a time with nothing after it only says where the last word ends
            words.append(Word(max(0, time_ms, words[-1].time_ms if words else 0), text))
    if words:
        words[-1] = Word(words[-1].time_ms, words[-1].text.rstrip())
    return tuple(words)


def decode(body: bytes) -> str:
    """A lyrics file as text: UTF-8 nearly always, else UTF-16 or an old Windows file. Accents
    written as a letter plus a mark become one character, which every terminal draws right."""
    if body.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = body.decode("utf-16", "replace")
    else:
        try:
            text = body.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = body.decode("cp1252", "replace")
    return unicodedata.normalize("NFC", text)


def parse(text: str) -> Lyrics:
    """Parse LRC; anything without timestamps comes back as untimed lines."""
    offset = 0
    timed: list[Line] = []
    plain: list[Line] = []
    for raw in text.splitlines():
        line = raw.strip()
        if m := _OFFSET.match(line):
            offset = int(m.group(1))
            continue
        if _TAG.match(line):
            continue
        stamps = list(_TIME.finditer(line))
        if not stamps:
            plain.append(Line(None, line))
            continue
        body = _TIME.sub("", line).strip()
        first = _ms(*stamps[0].groups())
        for stamp in stamps:  # "[00:12.00][01:30.00]chorus" repeats a line
            start = _ms(*stamp.groups())
            words = _words(body, start - offset, start - first - offset)
            sung = "".join(word.text for word in words) or _WORD_TIME.sub("", body).strip()
            timed.append(Line(max(0, start - offset), sung, words))
    if timed:
        return Lyrics(tuple(sorted(timed, key=lambda line: line.time_ms or 0)), timed=True)
    while plain and not plain[-1].text:
        plain.pop()
    return Lyrics(tuple(plain), timed=False)
