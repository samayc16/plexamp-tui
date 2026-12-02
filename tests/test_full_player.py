"""F opens the full-screen player, also while its widgets aren't there yet."""

from tamp.app import TampApp
from tamp.ui.nowplaying import PlayerScreen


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
