"""This tamp as a player other devices control from anywhere: Plexamp on your phone, or tamp in
an SSH session at work. It works the way Plexamp reaches a player away from home: while tamp
runs it is registered on plex.tv as a player and listens on Plex's cloud (pubsub.plex.tv); a
controller asks plex.tv, which hands each command over. What tamp plays goes back the usual
way: tamp reports it to your server, and controllers read the server's sessions.

Every command is checked before anything happens: player commands only, well-formed numbers
and library keys only, and music from your own server only. Addresses, ports and tokens a
command carries are never used."""

from __future__ import annotations

import asyncio
import contextlib
import re
import threading
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from xml.etree import ElementTree

import requests

from tamp.errors import describe
from tamp.plex import CONTROLLER, PLEX_TV, headers

PUBSUB = "https://pubsub.plex.tv/sub/eventsource"
PLAYER = "client,player,pubsub-player"  # what Plexamp says it provides; "controller" when off
RETRY_S = (2.0, 5.0, 15.0, 30.0, 60.0)  # pauses between reconnects; the last one repeats
READ_TIMEOUT_S = 35.0  # pubsub sends a keepalive every 10 s: three missed means it's gone
STEADY_S = 60.0  # connected this long: a later drop starts the pauses from the beginning again

MAX_LINE = 64 * 1024  # a pubsub message is a few hundred bytes: anything this long isn't one
SENDER_MAX = 64

_DIGITS = re.compile(r"[0-9]{1,10}")  # [0-9], not \d: int() takes other scripts' digits too
_TRACK_KEY = re.compile(r"/library/metadata/([0-9]{1,10})")
_QUEUE_KEY = re.compile(r"/playQueues/([0-9]{1,10})(?:\?.*)?")
_URI_OK = re.compile(r"[\x21-\x7e]{1,2048}")  # printable, no spaces: handed to our server as is
REPEAT = {0: "off", 1: "one", 2: "all"}  # the Companion protocol's numbers
PLAY_PATHS = ("/player/playback/createPlayQueue", "/player/playback/playMedia")


@dataclass(frozen=True)
class Command:
    path: str
    args: dict[str, str] = field(default_factory=dict)
    sender: str = ""


@dataclass(frozen=True)
class Action:
    kind: str  # play pause toggle stop next prev seek skip_to volume repeat shuffle create play_queue
    sender: str = ""
    number: int = 0  # seek: ms; volume: 0-100; repeat: 0-2
    key: str = ""  # a track's rating key
    uri: str = ""  # create: what our server builds the queue from
    play_queue_id: str = ""
    shuffle: bool = False


def _clean(name: str) -> str:
    """A device name from the network, fit to show: no control or formatting characters, and
    short."""
    kept = "".join(ch if not unicodedata.category(ch).startswith("C") else " " for ch in name)
    return " ".join(kept.split())[:SENDER_MAX]


def parse(data: str) -> list[Command]:
    """The commands in one pubsub message. Arguments arrive as query* attributes (queryOffset
    for the request's offset=…)."""
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError:
        return []
    if root.tag != "Message" or root.get("command") != "processRemoteControlCommand":
        return []
    commands = []
    for c in root.iter("Command"):
        args = {k[5].lower() + k[6:]: v for k, v in c.attrib.items() if k.startswith("query") and len(k) > 5}
        commands.append(Command(c.get("path", ""), args, _clean(c.get("deviceName", ""))))
    return commands


_SIMPLE = {
    "/player/playback/play": "play",
    "/player/playback/pause": "pause",
    "/player/playback/playPause": "toggle",
    "/player/playback/stop": "stop",
    "/player/playback/skipNext": "next",
    "/player/playback/skipPrevious": "prev",
}


def _number(text: str | None, top: int) -> int | None:
    return int(text) if text and _DIGITS.fullmatch(text) and int(text) <= top else None


def _track(text: str | None) -> str | None:
    m = _TRACK_KEY.fullmatch(text or "")
    return m.group(1) if m else None


def _uri_from(uri: str, server_id: str) -> bool:
    if not _URI_OK.fullmatch(uri):
        return False
    return uri.startswith((f"server://{server_id}/com.plexapp.plugins.library/", "library://"))


def action_for(command: Command, server_id: str) -> Action | None:
    """What a command asks of this player, or None for anything tamp won't do."""
    a, sender = command.args, command.sender
    if command.path in _SIMPLE:
        return Action(_SIMPLE[command.path], sender)
    match command.path:
        case "/player/playback/seekTo":
            offset = _number(a.get("offset"), 24 * 3600 * 1000)
            return None if offset is None else Action("seek", sender, number=offset)
        case "/player/playback/skipTo":
            key = _track(a.get("key"))
            return None if key is None else Action("skip_to", sender, key=key)
        case "/player/playback/setParameters":
            if (volume := _number(a.get("volume"), 100)) is not None:
                return Action("volume", sender, number=volume)
            if (repeat := _number(a.get("repeat"), 2)) is not None:
                return Action("repeat", sender, number=repeat)
            return Action("shuffle", sender) if a.get("shuffle") == "1" else None
        case "/player/playback/createPlayQueue":
            uri = a.get("uri", "")
            key = _track(a.get("key")) if "key" in a else ""
            if not _uri_from(uri, server_id) or key is None:
                return None
            return Action("create", sender, key=key, uri=uri, shuffle=a.get("shuffle") == "1")
        case "/player/playback/playMedia":
            m = _QUEUE_KEY.fullmatch(a.get("containerKey", ""))
            key = _track(a.get("key")) if "key" in a else ""
            if not m or key is None or a.get("machineIdentifier", server_id) != server_id:
                return None
            return Action("play_queue", sender, key=key, play_queue_id=m.group(1))
    return None


# ── doing it ──
def _new_play_queue(server, uri: str, key: str, shuffle: bool):
    """Our server builds the queue from `uri`, as it does for Plexamp's createPlayQueue."""
    from plexapi import utils
    from plexapi.playqueue import PlayQueue

    args = {"type": "audio", "uri": uri, "shuffle": int(shuffle), "repeat": 0, "continuous": 0}
    if key:
        args["key"] = f"/library/metadata/{key}"
    path = "/playQueues" + utils.joinArgs(args)
    return PlayQueue(server, server.query(path, method=server._session.post), initpath=path)


def _existing_play_queue(server, play_queue_id: str):
    from plexapi.playqueue import PlayQueue

    return PlayQueue.get(server, int(play_queue_id), own=False, window=100)


class RemoteControl:
    """Checks commands and runs them on the Player, on the app's event loop: one at a time, in
    the order they came (a play waits for its tracks; a pause after it mustn't overtake it)."""

    def __init__(
        self, player, library, server, notify: Callable[[str], None], show_sender: bool = True
    ) -> None:
        self.player = player
        self.library = library
        self.server = server
        self.notify = notify
        self.show_sender = show_sender  # False with --hide-names: device names stay off screen
        self._queue: asyncio.Queue[Action] = asyncio.Queue()

    def _who(self, sender: str) -> str:
        return sender if self.show_sender and sender else "a remote"

    def receive(self, command: Command) -> None:
        """A command from the listener (call on the event loop): checked, then queued."""
        action = action_for(command, self.server.machineIdentifier)
        if action is not None:
            self._queue.put_nowait(action)
        elif command.path in PLAY_PATHS:  # the controller heard "delivered": say why nothing plays
            self.notify(f"{self._who(command.sender)} asked for music tamp can't play: only your server's")

    async def serve(self) -> None:
        while True:
            action = await self._queue.get()
            try:
                await self.run(action)
            except Exception as e:
                self.notify(f"remote control: {describe(e)}")

    async def run(self, action: Action) -> None:
        p = self.player
        if p.remote:  # playing on another device: passing commands on could loop between two tamps
            self.notify(f"{self._who(action.sender)} can control tamp only while it plays here")
            return
        match action.kind:
            case "toggle":
                await p.toggle()
            case "play":
                if p.state.track is None or p.state.paused:
                    await p.toggle()
            case "pause":
                if p.state.track is not None and not p.state.paused:
                    await p.toggle()
            case "stop":
                await p.stop()
            case "next":
                await p.next()
            case "prev":
                await p.prev()
            case "seek":
                await p.seek(action.number)
            case "skip_to":
                index = next((i for i, t in enumerate(p.queue.tracks) if t.id == action.key), None)
                if index is not None:
                    await p.jump(index)
            case "volume":
                await p.volume_by(action.number - p.state.volume)
            case "repeat":
                await p.set_repeat(REPEAT[action.number])
            case "shuffle":
                await p.shuffle()
            case "create" | "play_queue":
                await self._play(action)

    async def _play(self, action: Action) -> None:
        try:
            tracks, start = await asyncio.to_thread(self._tracks, action)
        except Exception as e:
            self.notify(f"{self._who(action.sender)} asked for music tamp couldn't get: {describe(e)}")
            return
        if not tracks:
            return
        await self.player.play(tracks, start, source=self._who(action.sender))
        self.notify(f"{self._who(action.sender)} started {tracks[start].title}")

    def _tracks(self, action: Action) -> tuple[list, int]:
        if action.kind == "create":
            pq = _new_play_queue(self.server, action.uri, action.key, action.shuffle)
        else:
            pq = _existing_play_queue(self.server, action.play_queue_id)
        items = [i for i in pq.items if getattr(i, "type", "") == "track"]
        tracks = [self.library.track_from(i) for i in items]
        start = next((n for n, i in enumerate(items) if i.playQueueItemID == pq.playQueueSelectedItemID), 0)
        if action.kind == "play_queue" and action.key:
            start = next((n for n, t in enumerate(tracks) if t.id == action.key), start)
        return tracks, start


# ── being reachable ──
def register(client_id: str, token: str, player: bool, base_url: str = PLEX_TV) -> None:
    """Tell plex.tv whether this tamp is a player (Plexamp's way: PUT /devices/<id>). It shows
    up in Plexamp and other tamps only while it's also listening."""
    h = {**headers(client_id, token), "X-Plex-Provides": PLAYER if player else CONTROLLER}
    r = requests.put(
        f"{base_url}/devices/{client_id}", params={"name": h["X-Plex-Device-Name"]}, headers=h, timeout=10
    )
    r.raise_for_status()


class Listener:
    """Holds the pubsub subscription on a thread and hands each command to `deliver` (on that
    thread). Reconnects after a pause that grows while connecting keeps failing.

    pubsub takes the token only in the URL, so no error from here is ever shown as text: a
    requests error quotes the URL. They're named by type alone."""

    def __init__(
        self,
        url: str,
        token: str,
        deliver: Callable[[Command], None],
        on_error: Callable[[str], None] = lambda _m: None,
        retry_s: tuple[float, ...] = RETRY_S,
        read_timeout: float = READ_TIMEOUT_S,
    ) -> None:
        self.url = url
        self._token = token
        self.deliver = deliver
        self.on_error = on_error
        self.retry_s = retry_s
        self.read_timeout = read_timeout
        self._stop = threading.Event()
        self._response: requests.Response | None = None
        self._thread = threading.Thread(target=self._run, name="tamp-remote", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        """Returns at once. Closing the line waits for the read in progress (up to a keepalive
        away), so that happens on a thread of its own; the listener's own is a daemon."""
        self._stop.set()
        response = self._response
        if response is not None:
            threading.Thread(target=self._close, args=(response,), daemon=True).start()

    @staticmethod
    def _close(response: requests.Response) -> None:
        with contextlib.suppress(Exception):  # it's going away either way
            response.close()

    def _say(self, message: str) -> None:
        if not self._stop.is_set():  # quitting: the closed line's error is no news
            self.on_error(message)

    def _run(self) -> None:
        import time

        failures = 0
        while not self._stop.is_set():
            began = time.monotonic()
            try:
                self._listen()
                problem = ""
            except requests.HTTPError as e:
                if e.response is not None and e.response.status_code in (401, 403):
                    self._say("remote control is off: plex.tv turned down the sign-in (signed out?)")
                    return
                problem = f"no line to Plex's cloud (HTTP {e.response.status_code if e.response is not None else '?'})"
            except requests.RequestException as e:
                problem = f"no line to Plex's cloud ({type(e).__name__})"
            except Exception as e:  # a bad message mustn't end remote control
                problem = f"a message it couldn't read ({type(e).__name__})"
            if time.monotonic() - began > STEADY_S:
                failures = 0  # it held for a while: this is a fresh drop
            if problem and failures == len(self.retry_s):  # not a blip: say so, once
                self._say(f"remote control: {problem}, still trying")
            self._stop.wait(self.retry_s[min(failures, len(self.retry_s) - 1)])
            failures += 1

    def _listen(self) -> None:
        with requests.get(
            self.url,
            params={"X-Plex-Token": self._token},
            headers={"Accept": "text/event-stream"},
            stream=True,
            timeout=(10, self.read_timeout),
            allow_redirects=False,
        ) as r:
            self._response = r
            r.raise_for_status()
            data: list[str] = []
            for line in _lines(r):
                if self._stop.is_set():
                    return
                if line.startswith("data:"):
                    data.append(line[5:].lstrip())
                elif not line and data:  # a blank line ends an event
                    for command in parse("\n".join(data)):
                        self.deliver(command)
                    data = []
        self._response = None


def _lines(response: requests.Response):
    """The stream's lines, split at LF (CRLF too) and decoded as UTF-8, as server-sent events
    are. Not requests' iter_lines: it decodes by the charset header (none means Latin-1), and
    str.splitlines also breaks at U+0085, a byte inside many names' UTF-8 (Å, 々)."""
    line = bytearray()
    for byte in response.iter_content(chunk_size=1):
        if byte == b"\n":
            yield line.rstrip(b"\r").decode("utf-8", "replace")
            line.clear()
        else:
            line += byte
            if len(line) > MAX_LINE:
                raise ValueError("a line too long to be a pubsub message")
