"""F, the full-screen player: opening it, the queue or lyrics under the song, and its divider."""

import pytest

from tamp import config
from tamp.app import TampApp
from tamp.lrc import parse
from tamp.models import Playback
from tamp.queue import Queue
from tamp.ui.nowplaying import NO_LYRICS, PLAYER_MIN, PanelEdge, PlayerScreen

SONG = parse("\n".join(f"[00:{n:02d}.00]line number {n}" for n in range(40)))


@pytest.fixture(autouse=True)
def saved(monkeypatch) -> list[config.Config]:
    """Settings written to disk, oldest first; each test starts from the defaults."""
    written: list[config.Config] = []
    monkeypatch.setattr(config, "save", written.append)
    monkeypatch.setattr(config, "load", lambda: written[-1] if written else config.Config(client_id="t"))
    return written


async def open_player(app: TampApp, pilot, lyrics=SONG) -> None:
    """The player, with a song paused at line 20 and more after it."""
    await pilot.pause(0.3)
    tracks = (app.library.search("").tracks * 40)[:40]
    app._shown_track = tracks[0].id  # don't load its own lyrics
    app.player.queue = Queue().play(tracks, source="An album")
    app.player.state = Playback(tracks[0], 20_000, 200_000, paused=True)
    app.current_lyrics = lyrics
    app._art = None
    await pilot.press("F")
    await pilot.pause(0.2)


def shown(app: TampApp, pane: str) -> str:
    """What fits of it, "" if it's hidden."""
    widget = app.screen.query_one(pane)
    return "\n".join(widget.render().plain.splitlines()[: widget.size.height]) if widget.display else ""


def left(app: TampApp) -> int:
    return app.screen.query_one("#fp-left").outer_size.width


async def test_f_opens_the_full_screen_player() -> None:
    app = TampApp(demo=True)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause(0.5)
        await pilot.press("F")
        await pilot.pause()
        assert isinstance(app.screen, PlayerScreen)


async def test_art_arriving_before_the_screen_is_composed_is_harmless() -> None:
    app = TampApp(demo=True)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause(0.5)
        app.push_screen(PlayerScreen())
        app.refresh_art()
        app._dirty = True
        app._tick()
        await pilot.pause()
        assert isinstance(app.screen, PlayerScreen)


@pytest.mark.parametrize("container", ["#np", "#fp-left"])
async def test_a_tick_before_a_views_own_widgets_are_there_is_harmless(container) -> None:
    """A slow start: the panel is there, what's in it isn't yet."""
    app = TampApp(demo=True)
    async with app.run_test(size=(140, 45)) as pilot:
        await pilot.pause(0.3)
        if container == "#fp-left":
            await pilot.press("F")
            await pilot.pause(0.1)
        await app.screen.query_one(container).remove_children()
        app.refresh_art()
        app._dirty = True
        app._tick()


async def test_the_queue_is_under_the_song_and_x_swaps_it_with_the_lyrics(saved) -> None:
    app = TampApp(demo=True)
    async with app.run_test(size=(140, 45)) as pilot:
        await open_player(app, pilot)
        assert shown(app, "#fp-below").startswith("up next · An album")
        assert len(shown(app, "#fp-below").splitlines()) >= 8
        assert "line number 20" in shown(app, "#fp-lyrics")
        await pilot.press("x")
        await pilot.pause(0.1)
        assert "line number 20" in shown(app, "#fp-below")
        assert shown(app, "#fp-lyrics").startswith("up next · An album")
        assert saved[-1].player_side == "lyrics"
        await pilot.press("x")
        await pilot.pause(0.1)
        assert shown(app, "#fp-below").startswith("up next") and saved[-1].player_side == "queue"


async def test_l_hides_the_queue_for_bigger_art(saved) -> None:
    app = TampApp(demo=True)
    async with app.run_test(size=(140, 45)) as pilot:
        await open_player(app, pilot)
        small = app.screen.art_size()
        await pilot.press("l")
        await pilot.pause(0.1)
        assert shown(app, "#fp-below") == "" and app.screen.art_size() > small
        assert saved[-1].player_side == ""
        await pilot.press("l")
        await pilot.pause(0.1)
        assert shown(app, "#fp-below").startswith("up next") and app.screen.art_size() == small


async def test_without_lyrics_the_queue_isnt_shown_twice() -> None:
    app = TampApp(demo=True)
    async with app.run_test(size=(140, 45)) as pilot:
        await open_player(app, pilot, lyrics=None)
        assert shown(app, "#fp-lyrics").startswith("up next") and shown(app, "#fp-below") == ""
        await pilot.press("x")
        await pilot.pause(0.1)
        assert shown(app, "#fp-lyrics").startswith("up next") and shown(app, "#fp-below") == NO_LYRICS


async def test_the_divider_moves_and_is_remembered(saved) -> None:
    app = TampApp(demo=True)
    async with app.run_test(size=(140, 45)) as pilot:
        await open_player(app, pilot)
        before = left(app)
        x = app.screen.query_one(PanelEdge).region.x
        await pilot.mouse_down(offset=(x, 10))
        await pilot.hover(offset=(x - 10, 10))
        await pilot.mouse_up(offset=(x - 20, 10))
        await pilot.pause(0.1)
        assert left(app) == before - 20
        assert [c.player_width for c in saved] == [before - 20]  # once, when let go
        await pilot.press("greater_than_sign")
        await pilot.pause(0.1)
        assert before - 20 < left(app) < before and saved[-1].player_width == left(app)
        chosen = left(app)
        await pilot.press("escape", "F")
        await pilot.pause(0.2)
        assert left(app) == chosen
        await pilot.click(PanelEdge, offset=(0, 10), times=2)
        await pilot.pause(0.1)
        assert left(app) == before and saved[-1].player_width == 0


@pytest.mark.parametrize("size", [(50, 20), (100, 30), (240, 70)])
@pytest.mark.parametrize("width", [-3, 0, 100_000])
async def test_both_halves_fit_at_any_size(saved, size, width) -> None:
    saved.append(config.Config(client_id="t", player_width=width))
    app = TampApp(demo=True)
    async with app.run_test(size=size) as pilot:
        await open_player(app, pilot)
        least = min(PLAYER_MIN, (size[0] - 7) // 2)
        right = app.screen.query_one("#fp-lyrics")
        assert left(app) >= least and right.outer_size.width >= least
        assert right.region.right <= size[0]


@pytest.mark.parametrize("keys", [(), ("x",)])  # the queue under the song, and in the big half
async def test_a_song_in_the_queue_can_be_picked_with_the_keyboard(saved, monkeypatch, keys) -> None:
    app = TampApp(demo=True)
    async with app.run_test(size=(140, 45)) as pilot:
        await open_player(app, pilot)
        jumps: list[int] = []

        async def jump(position: int) -> None:
            jumps.append(position)

        monkeypatch.setattr(app.player, "jump", jump)
        await pilot.press(*keys, "enter")
        assert jumps == []  # nothing picked yet
        await pilot.press("down", "down", "j", "up", "enter")
        await pilot.pause(0.1)
        assert jumps == [2]
        pane = app.screen.query_one("#fp-lyrics" if keys else "#fp-below")
        await pilot.press(*["down"] * 60)  # past the end, and past what fits
        await pilot.pause(0.1)
        assert pane.chosen == 39
        titles = [pane.render().plain.splitlines()[pane.size.height - 1]]
        assert titles[0].startswith(app.player.queue.tracks[39].title)
        await pilot.press(*["up"] * 60)
        await pilot.pause(0.1)
        assert pane.chosen == 1 and pane.render().plain.startswith("up next")


async def test_a_song_in_the_full_screen_queue_plays_on_a_click(saved, monkeypatch) -> None:
    app = TampApp(demo=True)
    async with app.run_test(size=(140, 45)) as pilot:
        await open_player(app, pilot)
        jumps: list[int] = []

        async def jump(position: int) -> None:
            jumps.append(position)

        monkeypatch.setattr(app.player, "jump", jump)
        await pilot.click("#fp-below", offset=(2, 2))
        await pilot.pause(0.1)
        assert jumps == [2]


async def test_picking_with_the_queue_hidden_does_nothing(saved) -> None:
    saved.append(config.Config(client_id="t", player_side=""))
    app = TampApp(demo=True)
    async with app.run_test(size=(140, 45)) as pilot:
        await open_player(app, pilot)
        before = app.player.queue.current
        await pilot.press("down", "enter")
        await pilot.pause(0.1)
        assert app.player.queue.current == before and isinstance(app.screen, PlayerScreen)
