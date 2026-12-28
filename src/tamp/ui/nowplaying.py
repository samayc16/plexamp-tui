"""What's playing: the side panel, full-size lyrics, and the full-screen player (F)."""

from __future__ import annotations

import time
from collections.abc import Iterator
from itertools import islice
from typing import ClassVar

from rich.cells import cell_len
from rich.style import Style
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.screen import Screen
from textual.widgets import Static

from tamp.config import Config
from tamp.lrc import Lyrics, Word
from tamp.models import Playback, Track
from tamp.queue import Queue
from tamp.ui import fmt
from tamp.ui.fmt import duration, fit

BAR_FULL, BAR_EMPTY, KNOB = "━", "─", "●"
LYRIC_LEAD_MS = 250  # land just before the line so you hear it start
PANEL_WIDTH = Config.panel_width  # with its edge
PANEL_MIN = 26
EDGE_WIDTH = 3
EDGE_STEP = 4  # columns per < or >
PLAYER_WIDTH = 70  # the full-screen player's left half, where there's room
PLAYER_MIN = 24  # columns either half keeps
LYRIC_META = "tamp_lyric_ms"  # a private tag, not Textual's @click: that would style lines as links
QUEUE_META = "tamp_queue_position"
WHEEL_ROWS = 3
NO_LYRICS = "no lyrics for this track"


def lyric_seek(event: events.Click) -> int | None:
    """Where a click on a lyric line should seek to, if it landed on one."""
    meta = event.style.meta if event.style else {}
    value = meta.get(LYRIC_META)
    return int(value) if value is not None else None


class Seek(Message):
    """The progress bar was clicked: seek to this fraction of the track."""

    def __init__(self, fraction: float) -> None:
        super().__init__()
        self.fraction = fraction


class ProgressLine(Static):
    """0:42 ━━━━━━●──────── 3:51. Click or drag to seek: while dragging the knob and time
    follow the mouse, and the seek happens once, on release."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._dur = 0
        self._bar_x = 0
        self._bar_w = 0
        self._position = 0
        self._drag: float | None = None  # fraction under the mouse while dragging

    def show(self, position_ms: int, duration_ms: int) -> None:
        self._position, self._dur = position_ms, duration_ms
        self._draw()

    def _draw(self) -> None:
        dragging = self._drag is not None and self._dur
        position = int(self._drag * self._dur) if dragging else self._position
        width = max(10, self.size.width)
        left, right = duration(position), duration(self._dur)
        self._bar_x = len(left) + 1
        self._bar_w = max(4, width - len(left) - len(right) - 2)
        done = min(self._bar_w - 1, int(self._bar_w * position / self._dur)) if self._dur else 0
        self.update(
            Text.assemble(
                (left + " ", f"bold {fmt.YELLOW}" if dragging else fmt.DIM),
                (BAR_FULL * done, fmt.YELLOW if dragging else fmt.GREEN),
                (KNOB if self._dur else BAR_EMPTY, f"bold {fmt.YELLOW if dragging else fmt.GREEN}"),
                (BAR_EMPTY * (self._bar_w - done - 1), fmt.DIM),
                (" " + right, fmt.DIM),
            )
        )

    def _fraction(self, x: int) -> float:
        return min(1.0, max(0.0, (x - self._bar_x) / self._bar_w)) if self._bar_w else 0.0

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if self._dur and event.button == 1:
            self._drag = self._fraction(event.x)
            self.capture_mouse()
            self._draw()

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if self._drag is not None:
            self._drag = self._fraction(event.x)
            self._draw()

    def on_mouse_up(self, event: events.MouseUp) -> None:
        if self._drag is None:
            return
        fraction = self._drag  # where the press or the last move put it
        self._drag = None
        self.release_mouse()
        self._position = int(fraction * self._dur)  # show the new spot until playback catches up
        self._draw()
        self.post_message(Seek(fraction))


def _row_with(words: tuple[Word, ...], current: int, width: int) -> tuple[int, int]:
    """Which words to show (start, stop) when a line is wrapped and only one row is drawn: the
    row with the current word."""
    start = used = 0
    for i, word in enumerate(words):
        if i > start and used + cell_len(word.text.rstrip()) > width:
            if i > current:
                return start, i
            start, used = i, 0
        used += cell_len(word.text)
    return start, len(words)


def sung_words(words: tuple[Word, ...], current: int, width: int, style: Style) -> Text:
    """A line lit up to the word being sung; a long one turns to its next part when it gets there."""
    start, stop = 0, len(words)
    if cell_len("".join(word.text for word in words)) > width:
        start, stop = _row_with(words, current, width - 2)  # room for a "…" on both sides
    ahead, cut = style + Style(color=fmt.FG), style + Style(color=fmt.DIM)
    sung = "".join(word.text for word in words[start : current + 1])
    rest = "".join(word.text for word in words[max(start, current + 1) : stop])
    text = Text.assemble(("…" if start else "", cut), (sung, style), (rest.rstrip(), ahead))
    text.append("…" if stop < len(words) else "", style=cut)
    text.truncate(width, overflow="ellipsis")
    return text


def lyrics_text(lyrics: Lyrics, position_ms: int, height: int, width: int, big: bool = False) -> Text:
    """The sung line bright and bold (word by word if its words have times), the next ones
    normal, the past ones dim; centred."""
    if not lyrics.lines:
        return Text()
    current, word = lyrics.spot_at(position_ms)
    anchor = max(current, 0)
    start = max(0, anchor - height // 3) if lyrics.timed else 0
    text = Text()
    for i, line in enumerate(lyrics.lines[start : start + height], start=start):
        words = line.text or "♪"
        sung = lyrics.timed and i == current
        if sung:
            style = Style(color=fmt.YELLOW, bold=True, underline=False)
            words = fit(words, width).rstrip()
        else:
            colour = fmt.DIM if lyrics.timed and i < current else fmt.FG
            style = Style(color=colour, underline=False)
            words = fit(words, width).rstrip()
        if lyrics.timed and line.time_ms is not None:  # click a line to jump there (see lyric_seek)
            style += Style(meta={LYRIC_META: max(0, line.time_ms - LYRIC_LEAD_MS)})
        if sung and line.words:
            text.append_text(sung_words(line.words, word, width, style))
        else:
            text.append(words, style=style)
        text.append("\n" + ("\n" if big else ""))
    return text


def _queue_rows(queue: Queue) -> Iterator[tuple[str, int]]:
    """What's still to play: headings ("up next", 0) and tracks ("", their place in the queue)."""
    first = queue.current + 1
    source = f" · {queue.source}" if queue.source else ""
    if queue.up_next:
        yield "up next", 0
        yield from (("", first + n) for n in range(len(queue.up_next)))
    if queue.rest:
        yield (f"then{source}" if queue.up_next else f"up next{source}"), 0
        yield from (("", first + queue.queued + n) for n in range(len(queue.rest)))


def queue_length(queue: Queue) -> int:
    """How many rows `queue_text` has, headings included."""
    return len(queue.upcoming) + bool(queue.up_next) + bool(queue.rest)


def queue_text(queue: Queue, first: int, height: int, width: int, chosen: int | None = None) -> Text:
    """`height` rows of what's still to play, from row `first`, with the `chosen` song lit."""
    text = Text()
    for heading, position in islice(_queue_rows(queue), first, first + height):
        if heading:
            text.append(fit(heading, width).rstrip() + "\n", style=f"bold {fmt.DIM}")
            continue
        track = queue.tracks[position]
        artist = fmt.FG if position == chosen else fmt.DIM  # dim is hard to read on a lit row
        row = Text.assemble((track.title, fmt.FG), (f"  {track.artist}", artist))
        row.truncate(width, overflow="ellipsis")
        if position == chosen:
            row.pad_right(width - row.cell_len)
            row.stylize(Style(bgcolor=fmt.SELECT))
        row.stylize(Style(meta={QUEUE_META: position}))  # a click plays it (see SongPane)
        text.append_text(row).append("\n")
    return text


def status_line(state: Playback, queue: Queue, device: str, sleep_at: float | None, loudness: bool) -> Text:
    icon = ("⏸ paused", fmt.YELLOW) if state.paused or not state.track else ("▶ playing", fmt.GREEN)
    repeat = {"off": "", "all": "  ⟳ all", "one": "  ⟳ one"}.get(queue.repeat, "")
    like = "  ♥" if state.track and state.track.liked else ""
    sleep = f"  zz {max(0, int(sleep_at - time.time()) // 60)}m" if sleep_at else ""
    vol_bars = "▮" * round(state.volume / 20) + "▯" * (5 - round(state.volume / 20))
    return Text.assemble(
        icon,
        (repeat, fmt.PURPLE),
        (like, fmt.PINK),
        (sleep, fmt.ORANGE),
        ("  " + vol_bars, fmt.DIM),
        ("\n→ ", fmt.DIM),
        (device, fmt.CYAN),
        ("  · leveling" if loudness else "", fmt.DIM),
    )


def track_info(state: Playback, width: int, queued: Track | None = None) -> Text:
    """What's playing; with nothing loaded, the queue's track (press space to play it)."""
    t = state.track or queued
    if t is None:
        return Text("nothing playing\n", style=fmt.DIM) + Text(
            "pick something and press enter", style=fmt.DIM
        )
    year = f" ({t.year})" if t.year else ""
    quality = " · ".join(
        x
        for x in (t.codec.upper() if t.codec else "", f"{t.bitrate_kbps} kbps" if t.bitrate_kbps else "")
        if x
    )
    return Text.assemble(
        (fit(t.title, width) + "\n", f"bold {fmt.FG}"),
        (fit(t.artist, width) + "\n", fmt.PINK),
        (fit(f"{t.album}{year}", width) + "\n", fmt.CYAN),
        (quality, fmt.DIM),
    )


class PanelEdge(Static):
    """The line between two parts of the screen. Drag it to give one more room; double-click to
    put it back."""

    class Moved(Message):
        """It was dragged to this column. `done`: and let go."""

        def __init__(self, x: int, done: bool) -> None:
            super().__init__()
            self.x, self.done = x, done

    class Reset(Message):
        pass

    _grabbed: int | None = None  # which of its columns the mouse holds
    _moved = False

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button == 1:
            self._grabbed, self._moved = event.screen_x - self.region.x, False
            self.capture_mouse()
            self.add_class("dragging")

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if self._grabbed is not None:
            self._moved = True
            self.post_message(self.Moved(event.screen_x - self._grabbed, done=False))

    def on_mouse_up(self, event: events.MouseUp) -> None:
        if self._grabbed is None:
            return
        grabbed, self._grabbed = self._grabbed, None
        self.release_mouse()
        self.remove_class("dragging")
        if self._moved:  # a plain click changes nothing
            self.post_message(self.Moved(event.screen_x - grabbed, done=True))

    def on_click(self, event: events.Click) -> None:
        if event.chain == 2 and not self._moved:
            self.post_message(self.Reset())


def _queued_at(event: events.MouseEvent) -> int | None:
    """The song in the queue under the mouse."""
    return event.style.meta.get(QUEUE_META) if event.style else None


class SongPane(Static):
    """Lyrics or the queue, in the room it has. The wheel scrolls the queue; a click plays from
    there."""

    class PlayQueued(Message):
        """A song in the queue was picked."""

        def __init__(self, position: int) -> None:
            super().__init__()
            self.position = position

    chosen: int | None = None  # the song under the mouse, or picked with the keyboard
    _queue: Queue | None = None  # while that's what it shows
    _first = 0  # the row on top
    _scrolled_during = -1  # the song (its place in the queue) it was scrolled during

    def show_lyrics(self, lyrics: Lyrics, position_ms: int) -> None:
        self._queue = None
        room = max(4, self.size.height)
        body = lyrics_text(lyrics, position_ms, room - 1, max(10, self.size.width))
        self.update(Text("lyrics\n", style=f"bold {fmt.DIM}") + body)

    def show_big_lyrics(self, lyrics: Lyrics, position_ms: int) -> None:
        self._queue = None
        rows, width = max(4, self.size.height // 2), max(10, self.size.width - 2)
        self.update(lyrics_text(lyrics, position_ms, rows, width, big=True))

    def show_queue(self, queue: Queue) -> None:
        self._queue = queue
        if not queue.upcoming:
            self.update(Text(queue.source or "nothing up next", style=fmt.DIM))
            return
        if self._scrolled_during != queue.current:  # another song: back to the top
            self._first, self._scrolled_during = 0, queue.current
        if self.chosen is not None and not queue.current < self.chosen < len(queue.tracks):
            self.chosen = None  # played by now, or gone
        height = max(4, self.size.height)
        self._first = max(0, min(self._first, queue_length(queue) - height))
        self.update(queue_text(queue, self._first, height, max(10, self.size.width), self.chosen))

    def show_text(self, text: str) -> None:
        self._queue = None
        self.update(Text(text, style=fmt.DIM))

    def _scroll(self, rows: int) -> None:
        if self._queue is not None:
            self._first += rows
            self.show_queue(self._queue)

    def on_mouse_scroll_down(self) -> None:
        self._scroll(WHEEL_ROWS)

    def on_mouse_scroll_up(self) -> None:
        self._scroll(-WHEEL_ROWS)

    @property
    def has_songs(self) -> bool:
        """Whether there are songs to pick in it."""
        return self.display and self._queue is not None and bool(self._queue.upcoming)

    def _choose(self, position: int | None) -> None:
        if position != self.chosen:
            self.chosen = position
            if self._queue is not None:
                self.show_queue(self._queue)

    def move(self, by: int) -> None:
        """Pick the next song down (1) or up (-1), scrolling to it."""
        rows = [
            (row, position) for row, (heading, position) in enumerate(_queue_rows(self._queue)) if not heading
        ]
        now = next((n for n, (_, position) in enumerate(rows) if position == self.chosen), None)
        n = 0 if now is None else max(0, min(now + by, len(rows) - 1))
        row, position = rows[n]
        height = max(4, self.size.height)
        top = 0 if n == 0 else row  # with the heading over the first song
        self._first = max(row - height + 1, min(self._first, top))
        self._choose(position)

    def play_chosen(self) -> None:
        if self.chosen is not None:
            self.post_message(self.PlayQueued(self.chosen))

    def on_mouse_move(self, event: events.MouseMove) -> None:
        self._choose(_queued_at(event))

    def on_leave(self) -> None:
        self._choose(None)

    def on_click(self, event: events.Click) -> None:
        position = _queued_at(event)
        if position is not None and event.button == 1 and event.chain == 1:
            self.post_message(self.PlayQueued(position))


class NowPlaying(Vertical):
    """The panel: art, the song, and under it its lyrics or the queue."""

    show_lyrics = True
    show_queue = True  # not while the middle has it

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.state = Playback()
        self.queue = Queue()
        self.lyrics: Lyrics | None = None
        self.device = "This computer"
        self.sleep_at: float | None = None
        self.loudness = True

    def compose(self) -> ComposeResult:
        yield Static("", id="np-art")
        yield Static("", id="np-info")
        yield ProgressLine("", id="np-progress")
        yield Static("", id="np-status")
        yield SongPane("", id="np-below")

    def art_size(self) -> int:
        """Rows of art (each is two pixels, so it's twice as many columns): as wide as the panel,
        while at least a third of a tall one stays for lyrics or the queue."""
        width, height = self.size
        return max(5, min((width - 4) // 2, height - 20, max(17, height * 2 // 3 - 11)))

    def set_art(self, art: Text | None) -> None:
        self.query_one("#np-art", Static).update(art or Text())

    def refresh_view(self) -> None:
        width = max(10, self.size.width - 2)
        self.query_one("#np-info", Static).update(track_info(self.state, width, self.queue.track))
        t = self.state.track
        bar = self.query_one(ProgressLine)
        if t:
            bar.show(self.state.position_ms, self.state.duration_ms or t.duration_ms)
        else:
            bar.update("")
        self.query_one("#np-status", Static).update(
            status_line(self.state, self.queue, self.device, self.sleep_at, self.loudness)
        )
        below = self.query_one("#np-below", SongPane)
        if self.show_lyrics and self.lyrics and self.lyrics.lines:
            below.show_lyrics(self.lyrics, self.state.position_ms)
        elif self.show_queue:
            below.show_queue(self.queue)
        else:
            below.show_text(NO_LYRICS if self.state.track else "")


class LyricsView(Static):
    """Full-size lyrics (L)."""

    def show(self, lyrics: Lyrics | None, position_ms: int, title: str) -> None:
        height = max(5, self.size.height - 2)
        width = max(10, self.size.width - 4)
        if not lyrics or not lyrics.lines:
            self.update(Text(f"\n  no lyrics for {title}" if title else "\n  nothing playing", style=fmt.DIM))
            return
        body = lyrics_text(lyrics, position_ms, height, width - 2)
        tag = "" if lyrics.timed else "  (not synced)"
        indented = Text("\n").join(Text("  ") + line for line in body.split())
        self.update(Text(f"  {title}{tag}\n\n", style=f"bold {fmt.PINK}") + indented)


class PlayerScreen(Screen):
    """Big art on the left, large synced lyrics on the right (F). Under the song: the queue, or the
    lyrics with the queue on the right, or nothing and bigger art."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape,F,q", "app.pop_screen", "back"),
        Binding("space", "app.toggle", "play/pause"),
        Binding("n", "app.next", "next"),
        Binding("p", "app.prev", "prev"),
        Binding("right,right_square_bracket", "app.seek(10000)", "seek", show=False),
        Binding("left,left_square_bracket", "app.seek(-10000)", "seek", show=False),
        Binding("plus,equals_sign", "app.volume(5)", "vol+", show=False),
        Binding("minus", "app.volume(-5)", "vol-", show=False),
        Binding("asterisk", "app.like_playing", "like", show=False),
        Binding("x", "swap", "swap lyrics and queue", show=False),
        Binding("l", "under_song", "queue under the song", show=False),
        Binding("down,j", "pick(1)", "next song in the queue", show=False),
        Binding("up,k", "pick(-1)", "previous song in the queue", show=False),
        Binding("enter", "play_picked", "play that song", show=False),
        Binding("less_than_sign", "divide(-1)", "divider left", show=False),
        Binding("greater_than_sign", "divide(1)", "divider right", show=False),
    ]

    def compose(self) -> ComposeResult:
        with Horizontal(id="fp"):
            with Vertical(id="fp-left"):
                yield Static("", id="fp-art")
                yield Static("", id="fp-info")
                yield ProgressLine("", id="fp-progress")
                yield Static("", id="fp-status")
                yield SongPane("", id="fp-below")
            yield PanelEdge("", id="fp-edge")
            yield SongPane("", id="fp-lyrics")
        hint = (
            "  esc back · space pause · n p next / previous · ← → seek · + - volume · * like"
            " · ↑ ↓ enter pick · l queue · x swap · < > size"
        )
        yield Static(Text(hint, style=fmt.DIM), id="fp-hint")

    @property
    def under(self) -> str:
        """What's under the song: "queue", "lyrics" or "" (nothing)."""
        side = self.app.cfg.player_side
        return side if side in ("queue", "lyrics", "") else "queue"

    def on_mount(self) -> None:
        self._arrange()

    def on_resize(self) -> None:
        if self.query("#fp-below"):  # composed yet?
            self._arrange()

    def _arrange(self, width: int | None = None) -> int:
        """Lay it out with `width` columns for the left half (what you chose, if not given), or as
        near as leaves the other half some; returns how many it got."""
        room = self.size.width - 2 * 2 - EDGE_WIDTH  # the padding on both sides
        if width is None:
            width = self.app.cfg.player_width or min(PLAYER_WIDTH, room // 2)
        width = max(min(PLAYER_MIN, room // 2), min(width, room - PLAYER_MIN))
        self.query_one("#fp-left").styles.width = width
        self.query_one("#fp-below").display = bool(self.under)
        self.call_after_refresh(self._redraw)  # the art and the lists need the laid-out size
        return width

    def _redraw(self) -> None:
        self.app.refresh_art()
        self.call_after_refresh(self.app.redraw)

    def on_panel_edge_moved(self, event: PanelEdge.Moved) -> None:
        width = self._arrange(event.x - self.query_one("#fp-left").region.x)
        if event.done:
            self.app.remember(player_width=width)

    def on_panel_edge_reset(self) -> None:
        self.app.remember(player_width=0)
        self._arrange()

    def action_divide(self, direction: int) -> None:
        now = self.query_one("#fp-left").outer_size.width
        self.app.remember(player_width=self._arrange(now + direction * EDGE_STEP))

    @property
    def _songs(self) -> SongPane | None:
        """The half with the queue in it, if there is one."""
        return next((pane for pane in self.query(SongPane) if pane.has_songs), None)

    def action_pick(self, by: int) -> None:
        if pane := self._songs:
            pane.move(by)

    def action_play_picked(self) -> None:
        if pane := self._songs:
            pane.play_chosen()

    def action_swap(self) -> None:
        self.app.remember(player_side="queue" if self.under == "lyrics" else "lyrics")
        self._arrange()

    def action_under_song(self) -> None:
        self.app.remember(player_side="" if self.under else "queue")
        self._arrange()

    def art_size(self) -> int:
        """Rows of art that fit (each row is two pixels; width is twice the rows)."""
        # leave room below for title, artist, album, format, progress, status and where it plays
        room = self.size.height - 14
        if self.under:
            room -= max(6, self.size.height // 4)
        return max(6, min(self.query_one("#fp-left").size.width // 2 - 1, room))

    def set_art(self, art: Text | None) -> None:
        self.query_one("#fp-art", Static).update(art or Text())

    def refresh_view(
        self, state: Playback, queue: Queue, lyrics: Lyrics | None, device: str, sleep_at, loudness: bool
    ) -> None:
        width = max(10, self.query_one("#fp-left").size.width - 2)
        self.query_one("#fp-info", Static).update(track_info(state, width, queue.track))
        if state.track:
            self.query_one(ProgressLine).show(state.position_ms, state.duration_ms or state.track.duration_ms)
        self.query_one("#fp-status", Static).update(status_line(state, queue, device, sleep_at, loudness))
        left, right = self.query_one("#fp-below", SongPane), self.query_one("#fp-lyrics", SongPane)
        found = lyrics if lyrics and lyrics.lines else None
        if self.under == "lyrics":
            right.show_queue(queue)
            left.show_lyrics(found, state.position_ms) if found else left.show_text(NO_LYRICS)
        elif found:
            right.show_big_lyrics(found, state.position_ms)
            left.show_queue(queue)
        elif queue.upcoming:  # no lyrics: the queue gets the big half, not both
            right.show_queue(queue)
            left.show_text("")
        else:
            right.show_text(NO_LYRICS)
            left.show_queue(queue)
