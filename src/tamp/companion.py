"""Plex Companion: controlling a Plex / Plexamp player directly over the local network.

This is the protocol Plexamp's own "play on" uses between devices on a LAN. Targets: Plexamp
desktop (with Remote Control enabled in its settings), Plexamp headless / Caldera, Android,
and an iPhone while Plexamp is alive on the same Wi-Fi. Off that network, Relay sends the
same commands through plex.tv, which hands them to the player over Plex's cloud, as Plexamp
does; what the player plays then comes from the server's sessions.

Every request carries the headers the protocol requires and an increasing commandID.
Blocking; call from a thread."""

from __future__ import annotations

import itertools
import threading
from dataclasses import dataclass
from urllib.parse import urlparse
from xml.etree import ElementTree

import requests

from tamp import PRODUCT
from tamp.plex import PLEX_TV
from tamp.plex import headers as plex_headers

TIMEOUT = 4


class PlayerError(RuntimeError):
    """A player didn't answer. The message names the host and the kind of failure, never the
    URL: requests puts the whole URL, query string and all, in its errors."""


class Refused(PlayerError):
    """The player answered with an HTTP error status: it doesn't support that command."""


@dataclass(frozen=True)
class Timeline:
    state: str  # playing paused stopped buffering
    time_ms: int
    duration_ms: int
    rating_key: str
    play_queue_id: str
    volume: int
    play_queue_version: int = 0  # bumps when the queue's contents change


class Companion:
    def __init__(
        self, base_url: str, target_id: str, client_id: str, token: str, timeout: float = TIMEOUT
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.host = urlparse(self.base_url).hostname or self.base_url
        self.target_id = target_id
        self.client_id = client_id
        self.token = token
        self.timeout = timeout
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self._session = requests.Session()

    def _headers(self) -> dict[str, str]:
        return {
            **plex_headers(self.client_id, self.token),
            "Accept": "application/xml",
            "X-Plex-Target-Client-Identifier": self.target_id,
            "X-Plex-Device-Name": PRODUCT,
        }

    def _get(self, path: str, **params: object) -> requests.Response:
        with self._lock:
            command_id = next(self._ids)
        try:
            r = self._session.get(
                self.base_url + path,
                params={**params, "commandID": command_id},
                headers=self._headers(),
                timeout=self.timeout,
                allow_redirects=False,  # a redirect would carry the token header to another host
            )
        except requests.RequestException as e:
            raise PlayerError(f"no answer from {self.host} ({type(e).__name__})") from None
        if not 200 <= r.status_code < 300:  # a redirect isn't followed, so it isn't success either
            raise self._refusal(path.rsplit("/", 1)[-1], r.status_code)
        return r

    def _refusal(self, command: str, status: int) -> PlayerError:
        return Refused(f"{self.host} refused {command} (HTTP {status})")

    # ── who's there ──
    def identity(self) -> str | None:
        """The player's machineIdentifier, or None if nothing answers like a Plex player."""
        try:
            r = self._session.get(
                self.base_url + "/resources",
                headers=self._headers(),
                timeout=self.timeout,
                allow_redirects=False,
            )
            player = ElementTree.fromstring(r.content).find("Player")
        except (requests.RequestException, ElementTree.ParseError):
            return None
        return player.get("machineIdentifier") if player is not None else None

    # ── playback ──
    def play_queue(self, server, rating_keys: list[str], start_key: str, shuffle: bool = False) -> None:
        """Hand the player a list of tracks starting at `start_key`; it builds the play queue on
        the server itself (Plexamp's preferred way). Only a player that answers that it can't
        (an HTTP error) gets the older playMedia: after a timeout the queue may well have
        arrived, and a second one would replace it."""
        where = self._server_location(server)
        uri = f"server://{server.machineIdentifier}/com.plexapp.plugins.library/library/metadata/{','.join(rating_keys)}"
        try:
            self._get(
                "/player/playback/createPlayQueue",
                uri=uri,
                key=f"/library/metadata/{start_key}",
                type="audio",
                shuffle=int(shuffle),
                **where,
            )
            return
        except Refused:
            pass  # an older player (a TV, say): give it a play queue made on the server
        self._play_media(server, rating_keys, start_key, shuffle, where)

    @staticmethod
    def _server_location(server) -> dict[str, object]:
        location = urlparse(server._baseurl)
        return {
            "machineIdentifier": server.machineIdentifier,
            "protocol": location.scheme,
            "address": location.hostname,
            "port": location.port or (443 if location.scheme == "https" else 32400),
        }

    def _play_media(self, server, rating_keys: list[str], start_key: str, shuffle: bool, where: dict) -> None:
        from plexapi.playqueue import PlayQueue

        items = server.fetchItems([int(k) for k in rating_keys])
        start = next((i for i in items if str(i.ratingKey) == start_key), items[0])
        pq = PlayQueue.create(server, items, startItem=start, shuffle=int(shuffle))
        params = {
            "key": f"/library/metadata/{start_key}",
            "containerKey": f"/playQueues/{pq.playQueueID}?window=100&own=1",
            "type": "music",
            **where,
        }
        # The protocol hands the player a token for the server in the query string. Like Plex's
        # own apps, send a short-lived one made for this, never yours, and only to a player that
        # may have the token at all.
        if self.token and (transient := server.createToken()):
            params["token"] = transient
        self._get("/player/playback/playMedia", **params)

    def skip_to(self, rating_key: str) -> None:
        """Play another track of the queue the player already has (as plexapi's skipTo)."""
        self._get("/player/playback/skipTo", key=f"/library/metadata/{rating_key}", type="music")

    def refresh_play_queue(self, play_queue_id: str) -> None:
        self._get("/player/playback/refreshPlayQueue", playQueueID=play_queue_id, type="music")

    def command(self, name: str) -> None:
        """play pause stop skipNext skipPrevious"""
        self._get(f"/player/playback/{name}", type="music")

    def seek(self, offset_ms: int) -> None:
        self._get("/player/playback/seekTo", offset=max(0, offset_ms), type="music")

    def set_parameters(self, **params: int) -> None:
        """volume=0-100, shuffle=0|1, repeat=0|1|2"""
        self._get("/player/playback/setParameters", type="music", **params)

    def timeline(self, wait: bool = False) -> Timeline | None:
        r = self._get("/player/timeline/poll", wait=int(wait), includeMetadata=1, type="music")
        for t in ElementTree.fromstring(r.content).iter("Timeline"):
            if t.get("type") != "music":
                continue
            return Timeline(
                state=t.get("state", "stopped"),
                time_ms=int(t.get("time") or 0),
                duration_ms=int(t.get("duration") or 0),
                rating_key=t.get("ratingKey", ""),
                play_queue_id=t.get("playQueueID", ""),
                volume=int(t.get("volume") or 100),
                play_queue_version=int(t.get("playQueueVersion") or 0),
            )
        return None


class Relay(Companion):
    """The same commands for a player that isn't on this network: tamp asks plex.tv, which hands
    each one to the player over Plex's cloud (pubsub.plex.tv), the way Plexamp reaches a player
    elsewhere. Works wherever both can reach plex.tv, an SSH session at work included.

    Only plex.tv answers, saying whether it handed the command on: no timeline comes back, so
    what the player plays is read from the server's sessions. The token goes to plex.tv alone.

    Plexamp (up to 5.1 at least) takes only the name of a command that comes this way and drops
    the rest: "seek to 1:05" arrives as "seek", which restarts the song. `takes_details` is False
    for it, and what would go wrong is refused here instead of sent."""

    def __init__(
        self,
        target_id: str,
        client_id: str,
        token: str,
        creates_queues: bool = True,
        takes_details: bool = True,
        base_url: str = PLEX_TV,
        timeout: float = TIMEOUT,
    ) -> None:
        super().__init__(base_url, target_id, client_id, token, timeout)
        self.host = "plex.tv"
        self.creates_queues = creates_queues  # Plexamp does; a TV wants a server-made queue
        self.takes_details = takes_details

    def _headers(self) -> dict[str, str]:
        # the full name, "tamp (Linux)": the player says who started the music
        return {
            **super()._headers(),
            "X-Plex-Device-Name": plex_headers(self.client_id)["X-Plex-Device-Name"],
        }

    def _refusal(self, command: str, status: int) -> PlayerError:
        # no device name here: the Player puts the one it may show in front
        if status == 400:
            return PlayerError("not connected to Plex right now (is the app open on it?)")
        if status == 404:
            return PlayerError("plex.tv doesn't know this player")
        if status in (401, 403):
            return PlayerError("plex.tv turned the command down (signed out?)")
        return PlayerError(f"plex.tv couldn't pass on {command} (HTTP {status})")

    def identity(self) -> str | None:
        return None

    def timeline(self, wait: bool = False) -> Timeline | None:
        return None

    def seek(self, offset_ms: int) -> None:
        if offset_ms > 0 and not self.takes_details:
            raise PlayerError("from another network, Plexamp can only go back to the start of a song")
        super().seek(offset_ms)

    def set_parameters(self, **params: int) -> None:
        if not self.takes_details:
            what = "volume" if "volume" in params else "repeat and shuffle"
            raise PlayerError(f"Plexamp doesn't take {what} from another network: change it on the player")
        super().set_parameters(**params)

    def play_queue(self, server, rating_keys: list[str], start_key: str, shuffle: bool = False) -> None:
        """A relayed command can't be refused back to us, so pick by player: Plexamp builds the
        queue itself; anything else is handed one made on the server."""
        if self.creates_queues:
            super().play_queue(server, rating_keys, start_key, shuffle)
        else:
            self._play_media(server, rating_keys, start_key, shuffle, self._server_location(server))
