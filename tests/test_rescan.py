"""ctrl+s: the server scans for new music, tamp says when it's done and shows the new home page."""

from types import SimpleNamespace
from xml.etree import ElementTree

import pytest
from plexapi.exceptions import BadRequest, Unauthorized

from tamp.app import TampApp
from tamp.library import PlexLibrary
from tamp.models import Album, Hub
from tamp.ui.main import MainScreen


async def rescan(monkeypatch, scans, error=None, key="1", wait=0.6):
    """Press ctrl+s on a page; returns the app's messages, the calls made and the rows shown."""
    monkeypatch.setattr(MainScreen, "SCAN_POLL_S", 0.01)
    monkeypatch.setattr(MainScreen, "SCAN_START_S", 0.1)
    app = TampApp(demo=True)
    said, calls, states, pressed = [], [], iter(scans), False

    def start() -> None:
        calls.append("rescan")
        if error:
            raise error

    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause(0.5)
        await pilot.press(key)
        await pilot.pause(0.3)
        monkeypatch.setattr(app.screen, "notify", lambda message, **_: said.append(message))
        monkeypatch.setattr(app.library, "rescan", start)
        monkeypatch.setattr(
            app.library, "scanning", lambda: next(states, scans[-1]) if pressed or scans == [False] else True
        )
        new = Hub("Recently added", "album", (Album(id="n", title="Brand new", artist="x"),))
        monkeypatch.setattr(app.library, "home", lambda: [new])
        await pilot.press("ctrl+s")
        await pilot.press("ctrl+s")
        pressed = True  # until now the scan goes on, however slow the key presses are
        await pilot.pause(wait)
        return said, calls, [getattr(e.value, "title", "") for e in app.screen.page.entries]


async def test_home_shows_the_new_music_when_the_scan_ends(monkeypatch) -> None:
    said, calls, rows = await rescan(monkeypatch, [False, True, True, False])
    assert calls == ["rescan"]  # the second press found it running
    assert said[-1] == "library rescanned" and "already rescanning the library" in said
    assert "Brand new" in rows


async def test_another_page_stays_put(monkeypatch) -> None:
    said, _, rows = await rescan(monkeypatch, [True, False], key="3")
    assert said[-1] == "library rescanned" and "Brand new" not in rows


async def test_a_scan_too_quick_to_see_still_ends(monkeypatch) -> None:
    said, _, _ = await rescan(monkeypatch, [False])
    assert said[-1] == "library rescanned"


async def test_a_refusal_is_a_message(monkeypatch) -> None:
    said, _, _ = await rescan(monkeypatch, [False], error=PermissionError("only the owner"))
    assert "only the owner" in said and "library rescanned" not in said


def lib(update=lambda: None, xml="<MediaContainer/>") -> PlexLibrary:
    section = SimpleNamespace(type="artist", key=3, title="Music", update=update)
    server = SimpleNamespace(
        library=SimpleNamespace(sections=lambda: [section]),
        friendlyName="s",
        query=lambda _path: ElementTree.fromstring(xml),
    )
    return PlexLibrary(server)


def test_someone_elses_server_says_who_may_rescan() -> None:
    for error, expected in (
        (Unauthorized("(401) unauthorized"), PermissionError),
        (BadRequest("(403) forbidden"), PermissionError),
        (BadRequest("(500) internal_server_error"), BadRequest),  # not about who you are
    ):

        def refuse(error=error) -> None:
            raise error

        with pytest.raises(expected):
            lib(refuse).rescan()


@pytest.mark.parametrize(("key", "refreshing", "expected"), [(3, 1, True), (3, 0, False), (4, 1, False)])
def test_only_this_section_counts_as_scanning(key, refreshing, expected) -> None:
    xml = f'<MediaContainer><Directory key="{key}" refreshing="{refreshing}"/></MediaContainer>'
    assert lib(xml=xml).scanning() is expected
