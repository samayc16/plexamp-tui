"""Which players to offer, and finding one again: Plexamp gets a new id each time it's reinstalled
or signed in again, and plex.tv keeps listing the old one under the same name."""

from types import SimpleNamespace

import pytest

from tamp import plex
from tamp.app import TampApp
from tamp.companion import Relay
from tamp.models import Device
from tamp.plex import PlayerInfo


def phone(ident: str, online: bool, seen: float, name: str = "My iPhone") -> PlayerInfo:
    return PlayerInfo(Device(ident, name, "Plexamp"), (), relay=True, online=online, seen=seen)


OLDEST, OLD, NEW = phone("oldest", False, 1), phone("old", False, 2), phone("new", True, 3)


@pytest.fixture
def account(monkeypatch):
    """Sets the players plex.tv lists; nothing on this computer or network answers."""
    listed: list[PlayerInfo] = []
    monkeypatch.setattr(plex, "players", lambda _token: list(listed))
    monkeypatch.setattr(plex, "gdm_players", dict)
    monkeypatch.setattr(plex, "_identifies_as", lambda *_args: False)
    return listed


def server(playing: str | None = None) -> SimpleNamespace:
    player = SimpleNamespace(machineIdentifier=playing, title="My iPhone", product="Plexamp")
    return SimpleNamespace(sessions=lambda: [SimpleNamespace(type="track", player=player)] if playing else [])


def offered(server: SimpleNamespace) -> list[tuple[str, str]]:
    return [(d.id, d.product) for d in plex.list_players("tamp", "secret", server)]


def test_a_phones_old_ids_arent_offered(account) -> None:
    account += [OLDEST, OLD, NEW]
    assert offered(server()) == [("new", "Plexamp")]
    account[:] = [OLDEST, OLD]  # asleep: the latest is the one to pick later
    assert offered(server()) == [("old", "Plexamp · not connected")]


def test_what_is_playing_comes_first_then_what_is_connected(account) -> None:
    account += [phone("tv", False, 9, "TV"), phone("mac", True, 1, "Mac"), OLD, NEW]
    assert offered(server("new")) == [
        ("new", "Plexamp · playing now"),
        ("mac", "Plexamp"),
        ("tv", "Plexamp · not connected"),
    ]
    assert ("old", "Plexamp · playing now") in offered(
        server("old")
    )  # plays: it's real, whatever plex.tv says


def test_the_remembered_phone_is_found_under_its_new_id(account) -> None:
    account += [OLDEST, OLD, NEW]
    out = plex.output_for("oldest", "tamp", "secret", None, None)
    assert out.device.id == "new" and isinstance(out.companion, Relay) and out.companion.target_id == "new"


@pytest.mark.parametrize(
    "other",
    [phone("other", True, 3, "Someone else's"), phone("other", False, 3), phone("other", True, 1)],
    ids=["another name", "not connected either", "older than it"],
)
def test_another_device_never_stands_in_for_it(account, other) -> None:
    account += [OLD, other]
    assert plex.output_for("old", "tamp", "secret", None, None).device.id == "old"


async def test_the_new_id_is_remembered(account, monkeypatch) -> None:
    account += [OLD, NEW]
    saved = []
    monkeypatch.setattr("tamp.app.config.save", saved.append)
    app = TampApp(demo=True)
    async with app.run_test() as pilot:
        await pilot.pause(0.3)
        app.server = server()
        app.server._timeout = 5
        await app.switch_output("old")
        assert app.cfg.device_id == "new" and saved[-1].device_id == "new"
