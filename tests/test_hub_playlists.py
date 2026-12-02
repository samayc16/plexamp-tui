"""Mixes and stations from the home hubs have no ratingKey: their id is a path on the server.
They must still play, in this session and after a restart (when only the cached id is left)."""

from types import SimpleNamespace

from tamp import library
from tamp.library import PlexLibrary
from tamp.models import Playlist

MIX = "/library/sections/1/all?artist.id=&or=1&album.id=10,11"
STATION = "/library/sections/1/stations/2"


def plex_track(n: int) -> SimpleNamespace:
    return SimpleNamespace(
        type="track", ratingKey=n, title=f"t{n}", originalTitle=None, grandparentTitle="a",
        parentTitle="b", duration=1000, index=1, parentYear=None, year=None, parentThumb=None,
        thumb=None, userRating=None, media=[], parentRatingKey=2, grandparentRatingKey=3,
    )  # fmt: skip


class Server:
    friendlyName = "Home"
    machineIdentifier = "abc"
    _timeout = 0

    def __init__(self) -> None:
        self.fetched: list[str] = []
        self.posted: list[str] = []
        self._session = SimpleNamespace(post="POST")
        self.library = SimpleNamespace(
            sections=lambda: [SimpleNamespace(type="artist", key=1, title="Music")]
        )

    def fetchItems(self, key: str) -> list:
        self.fetched.append(key)
        if "type=10" in key:
            return [plex_track(1), plex_track(2)]
        return [SimpleNamespace(type="artist", ratingKey=9)]  # the mix's key on its own

    def fetchItem(self, key):
        raise AssertionError(f"mixes and stations are not single items: {key}")

    def query(self, path: str, method=None) -> str:
        assert method == "POST"
        self.posted.append(path)
        return "<MediaContainer/>"


def test_a_mix_plays_its_tracks_not_its_artists() -> None:
    server = Server()
    tracks = PlexLibrary(server).playlist_tracks(Playlist(id=MIX, title="Some Mix", count=0))
    assert [t.id for t in tracks] == ["1", "2"]
    assert server.fetched == [MIX + "&type=10&sort=random"]  # shuffled, not album by album


def test_a_station_plays_from_a_play_queue(monkeypatch) -> None:
    made = []

    def play_queue(server, data, path):
        made.append(path)
        return SimpleNamespace(items=[plex_track(5)])

    monkeypatch.setattr(library, "PlayQueue", play_queue)
    server = Server()
    tracks = PlexLibrary(server).station_tracks(
        Playlist(id=STATION, title="Library Radio", count=0, radio=True)
    )
    assert [t.id for t in tracks] == ["5"]
    (path,) = server.posted
    assert path.startswith("/playQueues?type=audio&uri=server%3A%2F%2Fabc%2Fcom.plexapp.plugins.library")
    assert "%2Flibrary%2Fsections%2F1%2Fstations%2F2" in path and made == [path]


def test_listing_a_hub_mix_does_not_reload_it() -> None:
    class Partial:
        _autoReload = True

        def __init__(self) -> None:
            self.key, self.title, self.ratingKey, self.smart = MIX, "Some Mix", None, True

    item = Partial()
    playlist = PlexLibrary(Server())._playlist(item)
    assert playlist.id == MIX and item._autoReload is False
