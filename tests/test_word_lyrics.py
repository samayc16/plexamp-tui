"""Word-by-word lyrics: a .lrc with a time for every word (<mm:ss.xx>), lit as each one is sung."""

import unicodedata
from dataclasses import replace
from types import SimpleNamespace

import pytest
import requests

from tamp import lrc
from tamp.demo import DemoLibrary
from tamp.library import PlexLibrary
from tamp.models import Device, Playback, Track
from tamp.output import RemoteOutput
from tamp.player import Player
from tamp.ui import fmt
from tamp.ui.nowplaying import LYRIC_LEAD_MS, LYRIC_META, lyrics_text

WORDS = "[00:01.00]<00:01.00>one <00:01.40>two <00:01.90>three<00:02.50>"
LINES = "[00:01.00]one two three\n[00:03.00]four"
TRACK = Track(id="1", title="t", artist="a", album="b", duration_ms=10_000)


# ── reading the file ──


def test_word_times_are_read_and_never_shown() -> None:
    lyrics = lrc.parse(f"[ti:Demo]\n{WORDS}\n[00:03.00]four")
    assert lyrics.timed and lyrics.worded
    assert [line.text for line in lyrics.lines] == ["one two three", "four"]
    assert lyrics.lines[0].words == (lrc.Word(1000, "one "), lrc.Word(1400, "two "), lrc.Word(1900, "three"))
    assert lyrics.lines[1].words == ()  # a line without word times stays a whole line


def test_line_timed_lyrics_have_no_words() -> None:
    assert not lrc.parse(LINES).worded


def test_offset_and_repeated_lines_move_the_words_too() -> None:
    lyrics = lrc.parse("[offset:+100]\n[00:01.00][00:11.00]<00:01.00>one <00:01.40>two")
    assert [[w.time_ms for w in line.words] for line in lyrics.lines] == [[900, 1300], [10_900, 11_300]]


@pytest.mark.parametrize(
    ("body", "text", "times"),
    [
        ("<00:01.00> one <00:01.40> two <00:02.00>", "one two", [1000, 1400]),  # spaces after the times
        ("<00:01.00>o<00:01.20>ne", "one", [1000, 1200]),  # syllables
        ("(oh) <00:01.40>two", "(oh) two", [1000, 1400]),  # starts at the line's own time
        ("<00:01.40>one <00:01.20>two", "one two", [1400, 1400]),  # times never run backwards
        ("<00:01.00>one <00:01.40> <00:01.90>two", "one two", [1000, 1900]),
    ],
)
def test_the_shapes_word_times_come_in(body, text, times) -> None:
    (line,) = lrc.parse(f"[00:01.00]{body}").lines
    assert line.text == text == "".join(w.text for w in line.words)
    assert [w.time_ms for w in line.words] == times


def test_spot_is_the_line_and_the_word_being_sung() -> None:
    lyrics = lrc.parse(f"{WORDS}\n[00:03.00]four")
    assert [lyrics.spot_at(ms) for ms in (500, 1000, 1399, 1400, 2900, 3000)] == [
        (-1, -1), (0, 0), (0, 0), (0, 1), (0, 2), (1, -1),
    ]  # fmt: skip


# ── drawing it ──


def _in_highlight(text) -> str:
    return "".join(
        text.plain[s.start : s.end] for s in text.spans if s.style.color and s.style.color.name == fmt.YELLOW
    )


def test_words_light_up_as_they_are_sung() -> None:
    lyrics = lrc.parse(f"{WORDS}\n[00:03.00]four")
    text = lyrics_text(lyrics, position_ms=1500, height=5, width=40)
    assert text.plain.splitlines() == ["one two three", "four"]
    assert _in_highlight(text) == "one two "
    assert _in_highlight(lyrics_text(lyrics, position_ms=3100, height=5, width=40)) == "four"


def test_every_word_of_the_sung_line_still_seeks_to_the_line() -> None:
    text = lyrics_text(lrc.parse(WORDS), position_ms=1500, height=5, width=40)
    assert {s.style.meta[LYRIC_META] for s in text.spans} == {1000 - LYRIC_LEAD_MS}


def test_a_long_line_shows_the_part_being_sung() -> None:
    names = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot"]
    line = "[00:01.00]" + " ".join(f"<00:0{i + 1}.00>{name}" for i, name in enumerate(names))
    for i, name in enumerate(names):
        text = lyrics_text(lrc.parse(line), position_ms=(i + 1) * 1000, height=3, width=16)
        (row,) = text.plain.splitlines()
        assert name in row and len(row) <= 16
        assert _in_highlight(text).split()[-1] == name


def test_one_word_wider_than_the_panel_is_cut() -> None:
    text = lyrics_text(lrc.parse(f"[00:01.00]<00:01.00>{'x' * 50}"), position_ms=1000, height=3, width=12)
    assert text.plain.rstrip("\n") == "x" * 11 + "…"


# ── which of a song's lyrics tamp takes ──


class _Server:
    """Just enough of plexapi's server to serve one track's lyric streams."""

    def __init__(self, streams: list[tuple[dict, str | Exception | None]]) -> None:
        self.bodies = {f"/library/streams/{i}": body for i, (_, body) in enumerate(streams)}
        defaults = {"format": "lrc", "timed": False, "provider": "com.plexapp.agents.lyricfind"}
        self.streams = [
            SimpleNamespace(key=key, **{**defaults, **attrs})
            for key, (attrs, _) in zip(self.bodies, streams, strict=True)
        ]
        self.asked: list[str] = []
        self._session = self

    def fetchItem(self, _key):
        return SimpleNamespace(lyricStreams=lambda: self.streams)

    def url(self, key: str) -> str:
        return key

    def _headers(self) -> dict:
        return {}

    def get(self, key: str, **_kwargs):
        self.asked.append(key)
        body = self.bodies[key]
        if isinstance(body, Exception):
            raise body
        return _response(body)


def _response(body: str | bytes | None) -> requests.Response:
    """What Plex answers: text/plain or XML in UTF-8, without saying it's UTF-8."""
    r = requests.Response()
    r.status_code = 404 if body is None else 200
    r._content = body.encode() if isinstance(body, str) else body or b""
    r.headers["Content-Type"] = "text/plain"
    r.encoding = requests.utils.get_encoding_from_headers(r.headers)
    return r


LOCAL = {"provider": "com.plexapp.agents.localmedia"}  # Plex doesn't mark these as timed


def _lyrics(*streams) -> tuple[lrc.Lyrics | None, _Server]:
    server = _Server(list(streams))
    library = PlexLibrary.__new__(PlexLibrary)
    library.server = server
    return library.lyrics(TRACK), server


def test_word_times_beat_line_times() -> None:
    lyrics, server = _lyrics(({"timed": True}, LINES), ({"format": "txt"}, "plain"), (LOCAL, WORDS))
    assert lyrics.worded
    assert server.asked == ["/library/streams/2"]  # found first: nothing else is fetched


def test_line_times_beat_plain_text() -> None:
    lyrics, _ = _lyrics(({"format": "txt"}, "plain"), (LOCAL, "just words"), ({"timed": True}, LINES))
    assert lyrics.timed and not lyrics.worded


def test_plain_text_is_better_than_nothing() -> None:
    lyrics, _ = _lyrics(({"timed": True}, None), ({"format": "txt"}, "plain"))
    assert [line.text for line in lyrics.lines] == ["plain"]


@pytest.mark.parametrize(
    "body",
    [
        "[00:01.00]déjà vu, ça m'arrive où".encode(),
        "\ufeff[00:01.00]déjà vu, ça m'arrive où".encode(),  # with a byte order mark
        unicodedata.normalize("NFD", "[00:01.00]déjà vu, ça m'arrive où").encode(),  # e + ´ apart
        "[00:01.00]déjà vu, ça m'arrive où".encode("cp1252"),  # an old Windows file
        "[00:01.00]déjà vu, ça m'arrive où".encode("utf-16"),
        '<Lyrics><Line startOffset="1000"><Span text="déjà vu, ça m\'arrive où"/></Line></Lyrics>'.encode(),
        (
            '<?xml version="1.0" encoding="UTF-8"?><Lyrics><Line startOffset="1000">'
            '<Span text="déjà vu, ça m\'arrive où"/></Line></Lyrics>'
        ).encode(),
    ],
)
def test_accents_come_out_right(body) -> None:
    lyrics, _ = _lyrics((LOCAL, body))
    assert lyrics.lines[0].text == "déjà vu, ça m'arrive où"
    assert lyrics.lines[0].time_ms == 1000


def test_a_stream_that_fails_does_not_lose_the_others() -> None:
    lyrics, _ = _lyrics((LOCAL, "<broken"), ({"timed": True}, LINES))
    assert lyrics.timed
    lyrics, _ = _lyrics((LOCAL, LINES), ({"timed": True}, OSError("gone")))
    assert lyrics.timed


def test_no_lyrics_at_all() -> None:
    assert _lyrics()[0] is None
    assert _lyrics(({}, None))[0] is None


# ── keeping time with a player that's only asked once a second ──


def _following(monkeypatch, state: Playback) -> tuple[Player, list[float]]:
    clock = [100.0]
    monkeypatch.setattr("tamp.player.time.monotonic", lambda: clock[0])
    player = Player(DemoLibrary(), lambda _s, _q: None, lambda _m: None)
    player.output = RemoteOutput(Device("phone", "Phone"), server=None, library=DemoLibrary())
    player.persist = False
    player.changed(state)
    return player, clock


def test_position_keeps_moving_between_polls(monkeypatch) -> None:
    player, clock = _following(monkeypatch, Playback(TRACK, 5000, 10_000, paused=False))
    clock[0] += 0.4
    assert player.live.position_ms == 5400
    assert player.state.position_ms == 5000  # what the player said is left alone


def test_position_stops_when_the_player_goes_quiet_pauses_or_ends(monkeypatch) -> None:
    player, clock = _following(monkeypatch, Playback(TRACK, 5000, 10_000, paused=False))
    clock[0] += 60
    assert player.live.position_ms <= 7000  # no answer for a minute: don't run through the song
    player.changed(Playback(TRACK, 9900, 10_000, paused=False))
    clock[0] += 0.5
    assert player.live.position_ms == 10_000
    paused = replace(player.state, position_ms=5000, paused=True)
    player.changed(paused)
    clock[0] += 0.5
    assert player.live == paused


# ── the app redraws on the word, not on the next quarter second ──


async def test_the_app_redraws_when_the_word_changes() -> None:
    from tamp.app import TampApp

    app = TampApp(demo=True)
    async with app.run_test() as pilot:
        await pilot.pause()
        drawn: list[int] = []
        app._tick = lambda: drawn.append(app.player.live.position_ms)
        app.current_lyrics = lrc.parse(WORDS)
        for position in (1000, 1200, 1400, 1500, 1900):
            app.player.state = Playback(TRACK, position, 10_000, paused=False)
            app._follow_words()
        assert drawn == [1000, 1400, 1900]
        app.player.state = Playback(TRACK, 1000, 10_000, paused=True)
        app._follow_words()
        assert len(drawn) == 3


async def test_the_demo_has_word_by_word_lyrics() -> None:
    library = DemoLibrary()
    (track,) = [t for t in library.search("Low Orbit").tracks if t.has_lyrics][:1]
    lyrics = library.lyrics(track)
    assert lyrics.worded and "<" not in "".join(line.text for line in lyrics.lines)
