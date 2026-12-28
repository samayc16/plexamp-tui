"""The now-playing panel: drag its edge or press < > to resize it, l for lyrics or the queue in it,
x to swap those two with the middle. Its size and what it shows are remembered."""

import pytest
from textual import events

from tamp import config
from tamp.app import TampApp
from tamp.lrc import parse
from tamp.models import Playback, Track
from tamp.queue import Queue
from tamp.ui.main import CENTER_MIN
from tamp.ui.nowplaying import (
    NO_LYRICS,
    PANEL_MIN,
    PANEL_WIDTH,
    LyricsView,
    NowPlaying,
    PanelEdge,
    queue_length,
    queue_text,
)

SONG = parse("\n".join(f"[00:{n:02d}.00]line number {n}" for n in range(40)))


@pytest.fixture(autouse=True)
def saved(monkeypatch) -> list[config.Config]:
    """Settings written to disk, oldest first; each test starts from the defaults."""
    written: list[config.Config] = []
    monkeypatch.setattr(config, "save", written.append)
    monkeypatch.setattr(config, "load", lambda: written[-1] if written else config.Config(client_id="t"))
    return written


def width(app: TampApp) -> int:
    """The panel with its edge."""
    return (
        app.screen.query_one(NowPlaying).outer_size.width + app.screen.query_one(PanelEdge).outer_size.width
    )


async def drag(app: TampApp, pilot, by: int) -> None:
    x = app.screen.query_one(PanelEdge).region.x
    await pilot.mouse_down(offset=(x, 10))
    for step in (by // 2, by):
        await pilot.hover(offset=(max(0, min(app.size.width - 1, x + step)), 10))
    await pilot.mouse_up(offset=(max(0, min(app.size.width - 1, x + by)), 10))
    await pilot.pause(0.15)


async def sing(app: TampApp, pilot, position_ms: int = 20_000, songs: int = 5) -> str:
    """Have a synced song paused at `position_ms`, more after it; returns what's under the controls."""
    tracks = (app.library.search("").tracks * songs)[:songs]
    app._shown_track = tracks[0].id  # don't load its own lyrics
    app.player.queue = Queue().play(tracks, source="An album")
    app.player.state = Playback(tracks[0], position_ms, 200_000, paused=True)
    app.current_lyrics = SONG
    app._main().tick()
    await pilot.pause()
    return below(app)


def middle(app: TampApp) -> str:
    """What the big part of the screen shows."""
    main = app._main()
    if main.query_one(LyricsView).display:
        return "lyrics" if "line number" in main.query_one(LyricsView).render().plain else "no lyrics"
    return main.page.kind


def below(app: TampApp) -> str:
    """The rows of it that fit."""
    pane = app.screen.query_one("#np-below")
    return "\n".join(pane.render().plain.splitlines()[: pane.size.height])


async def test_dragging_the_edge_resizes_the_panel_and_is_remembered(saved) -> None:
    app = TampApp(demo=True)
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause(0.3)
        assert width(app) == PANEL_WIDTH
        await drag(app, pilot, -20)
        assert width(app) == PANEL_WIDTH + 20
        assert [c.panel_width for c in saved] == [PANEL_WIDTH + 20]  # once, when let go
        browser = app.screen.query_one("#browser")
        rows = [browser.get_option_at_index(i).prompt for i in range(browser.option_count)]
        assert max(row.cell_len for row in rows) <= browser.size.width  # the list made room
        await drag(app, pilot, 30)
        assert width(app) == PANEL_WIDTH - 10
    again = TampApp(demo=True)
    async with again.run_test(size=(160, 45)) as pilot:
        await pilot.pause(0.3)
        assert width(again) == PANEL_WIDTH - 10


async def test_neither_side_can_be_dragged_away() -> None:
    app = TampApp(demo=True)
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause(0.3)
        await drag(app, pilot, -150)
        assert app.screen.query_one("#center").outer_size.width == CENTER_MIN
        await drag(app, pilot, 150)
        assert width(app) == PANEL_MIN


async def test_the_keys_move_the_edge_the_way_they_point(saved) -> None:
    app = TampApp(demo=True)
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause(0.3)
        await pilot.press("less_than_sign")
        await pilot.pause(0.1)
        wider = width(app)
        assert wider > PANEL_WIDTH and saved[-1].panel_width == wider
        await pilot.press("greater_than_sign", "greater_than_sign")
        await pilot.pause(0.1)
        assert width(app) == PANEL_WIDTH - (wider - PANEL_WIDTH)


async def test_a_double_click_on_the_edge_puts_it_back(saved) -> None:
    app = TampApp(demo=True)
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause(0.3)
        await drag(app, pilot, -20)
        await pilot.click(PanelEdge, offset=(0, 10), times=2)
        await pilot.pause(0.1)
        assert width(app) == PANEL_WIDTH and saved[-1].panel_width == PANEL_WIDTH


async def test_a_smaller_terminal_doesnt_forget_the_size(saved) -> None:
    saved.append(config.Config(client_id="t", panel_width=80))
    app = TampApp(demo=True)
    async with app.run_test(size=(200, 45)) as pilot:
        await pilot.pause(0.3)
        assert width(app) == 80
        await pilot.resize_terminal(110, 45)
        await pilot.pause(0.1)
        assert width(app) < 80 and app.screen.query_one("#center").outer_size.width == CENTER_MIN
        await pilot.resize_terminal(90, 45)  # no room for it at all
        await pilot.pause(0.1)
        assert not app.screen.query_one(PanelEdge).display
        await pilot.press("less_than_sign")
        await pilot.resize_terminal(200, 45)
        await pilot.pause(0.1)
        assert width(app) == 80 and len(saved) == 1


@pytest.mark.parametrize("bad", [-5, 0, 100_000])
async def test_a_nonsense_width_in_the_config_still_fits(saved, bad) -> None:
    saved.append(config.Config(client_id="t", panel_width=bad))
    app = TampApp(demo=True)
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause(0.3)
        assert PANEL_MIN <= width(app) <= 160 - CENTER_MIN


async def test_l_hides_the_panels_lyrics_and_shows_the_queue(saved) -> None:
    app = TampApp(demo=True)
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause(0.3)
        assert "line number 20" in await sing(app, pilot)
        await pilot.press("l")
        await pilot.pause(0.1)
        assert "line number" not in below(app) and below(app).startswith("up next")
        assert saved[-1].panel_lyrics is False
        await pilot.press("l")
        await pilot.pause(0.1)
        assert "line number 20" in below(app) and saved[-1].panel_lyrics is True


@pytest.mark.parametrize("columns", [PANEL_MIN, PANEL_WIDTH, 100])
async def test_the_sung_line_and_the_next_ones_are_in_view_at_any_size(saved, columns) -> None:
    """A wider panel has bigger art, which leaves the lyrics fewer rows."""
    saved.append(config.Config(client_id="t", panel_width=columns))
    app = TampApp(demo=True)
    async with app.run_test(size=(180, 45)) as pilot:
        await pilot.pause(0.3)
        shown = await sing(app, pilot)
        assert "line number 20" in shown and "line number 23" in shown


async def test_x_swaps_lyrics_and_queue(saved) -> None:
    app = TampApp(demo=True)
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause(0.3)
        await sing(app, pilot)
        await pilot.press("x")
        await pilot.pause(0.1)
        assert middle(app) == "lyrics" and below(app).startswith("up next · An album")
        shown = app.screen.query_one(LyricsView).render().plain
        assert "line number 20" in shown and "line number 35" in shown  # all the room, though paused
        await pilot.press("x")
        await pilot.pause(0.1)
        assert middle(app) == "queue" and "line number 20" in below(app)
        await pilot.press("x", "2")  # browsing brings the lyrics back to the side
        await pilot.pause(0.3)
        assert middle(app) == "artists" and "line number 20" in below(app)


async def test_the_swap_shows_lyrics_on_the_side_even_if_they_were_hidden(saved) -> None:
    app = TampApp(demo=True)
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause(0.3)
        await sing(app, pilot)
        await pilot.press("l", "x")
        await pilot.pause(0.1)
        assert middle(app) == "lyrics" and below(app).startswith("up next")
        await pilot.press("x")
        await pilot.pause(0.1)
        assert middle(app) == "queue" and "line number 20" in below(app)


async def test_l_moves_lyrics_from_the_middle_to_the_side() -> None:
    app = TampApp(demo=True)
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause(0.3)
        await sing(app, pilot)
        await pilot.press("L")
        await pilot.pause(0.1)
        assert middle(app) == "lyrics" and below(app).startswith("up next")
        await pilot.press("l")
        await pilot.pause(0.1)
        assert middle(app) == "home" and "line number 20" in below(app)


async def test_the_panels_queue_scrolls_and_plays_on_a_click(saved, monkeypatch) -> None:
    saved.append(config.Config(client_id="t", panel_lyrics=False))
    app = TampApp(demo=True)
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause(0.3)
        await sing(app, pilot, songs=60)
        jumps: list[int] = []

        async def jump(position: int) -> None:
            jumps.append(position)

        monkeypatch.setattr(app.player, "jump", jump)
        await pilot.click("#np-below", offset=(2, 0))  # the heading
        await pilot.click("#np-below", offset=(2, 3), button=3)
        await pilot.pause(0.1)
        assert jumps == []
        await pilot.pause(0.6)
        await pilot.click("#np-below", offset=(2, 3), times=2)
        await pilot.pause(0.1)
        assert jumps == [3]  # under the heading: songs 1, 2, 3; a double-click is still one jump
        pane = app.screen.query_one("#np-below")
        for _ in range(60):  # far past the end
            pane.post_message(events.MouseScrollDown(pane, 2, 2, 0, 1, 0, False, False, False))
        await pilot.pause(0.2)
        assert len(below(app).splitlines()) == pane.size.height  # the last page is a full one
        await pilot.pause(0.6)
        await pilot.click("#np-below", offset=(2, pane.size.height - 1))
        await pilot.pause(0.1)
        assert jumps == [3, 59]
        app.player.queue = app.player.queue.jump(20)  # another song: from the top again
        app._main().tick()
        assert below(app).startswith("up next")


async def test_the_song_under_the_mouse_lights_up(saved) -> None:
    saved.append(config.Config(client_id="t", panel_lyrics=False))
    app = TampApp(demo=True)
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause(0.3)
        await sing(app, pilot, songs=60)
        pane = app.screen.query_one("#np-below")
        await pilot.hover("#np-below", offset=(2, 3))
        await pilot.pause(0.1)
        assert pane.chosen == 3
        await pilot.hover("#np-below", offset=(2, 0))  # the heading
        await pilot.pause(0.1)
        assert pane.chosen is None
        await pilot.hover("#np-below", offset=(2, 4))
        await pilot.hover("#nav")
        await pilot.pause(0.1)
        assert pane.chosen is None


async def test_the_queue_page_never_has_the_queue_beside_it(saved) -> None:
    app = TampApp(demo=True)
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause(0.3)
        await sing(app, pilot)
        await pilot.press("8")
        await pilot.pause(0.1)
        assert middle(app) == "queue" and "line number 20" in below(app)
        await pilot.press("l")  # nothing to swap with
        await pilot.pause(0.1)
        assert "line number 20" in below(app) and not saved
        await pilot.press("1", "l")
        await pilot.pause(0.2)
        assert below(app).startswith("up next")
        await pilot.press("8")  # hidden elsewhere, but here the queue has the middle
        await pilot.pause(0.2)
        assert "line number 20" in below(app)
        app.current_lyrics = None
        app._main().tick()
        assert below(app) == NO_LYRICS


def test_the_panels_queue_has_what_you_added_first() -> None:
    tracks = [Track(str(n), f"song {n}", "Someone", "An album", 200_000) for n in range(6)]
    q = Queue().play(tracks[:4], source="An album").add_up_next(tracks[4:])
    rows = queue_text(q, 0, 99, 40).plain.splitlines()
    assert [row.split("  ")[0] for row in rows] == [
        *("up next", "song 4", "song 5"),
        *("then · An album", "song 1", "song 2", "song 3"),
    ]
    assert len(rows) == queue_length(q)
    assert queue_text(q, 2, 3, 40).plain.splitlines() == rows[2:5]
