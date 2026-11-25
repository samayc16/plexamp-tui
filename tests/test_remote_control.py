"""tamp as a player other devices control through plex.tv: the commands it accepts, what each
does to the Player, and the subscription that brings them."""

import threading
import time
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from tamp import remote
from tamp.models import Playback, Track
from tamp.queue import Queue
from tamp.remote import Action, Command

OURS = "pms-1"
# conftest blocks these for every other test; here they talk to a loopback stub
REGISTER, START = remote.register, remote.Listener.start


def message(path: str, sender: str = "Samay's iPhone", **query: str) -> str:
    attrs = " ".join(f'query{k[0].upper()}{k[1:]}="{escape(v)}"' for k, v in query.items())
    return (
        f'<Message command="processRemoteControlCommand"><Command commandID="3" path="{path}" '
        f'clientIdentifier="phone-1" deviceName="{sender}" {attrs}/></Message>'
    )


def act(path: str, **query: str) -> Action | None:
    (command,) = remote.parse(message(path, **query))
    return remote.action_for(command, OURS)


# ── what a message says ──
def test_a_message_becomes_commands_with_their_arguments() -> None:
    (c,) = remote.parse(message("/player/playback/seekTo", offset="61000", type="music"))
    assert c == Command("/player/playback/seekTo", {"offset": "61000", "type": "music"}, "Samay's iPhone")
    (c,) = remote.parse(message("/player/playback/playMedia", containerKey="/playQueues/9", playQueueID="9"))
    assert c.args == {"containerKey": "/playQueues/9", "playQueueID": "9"}


@pytest.mark.parametrize(
    "data",
    [
        "",
        "not xml <",
        '<Message command="somethingElse"><Command path="/player/playback/pause"/></Message>',
        "<a/>",
    ],
)
def test_anything_else_is_no_command(data: str) -> None:
    assert remote.parse(data) == []


# ── which commands are accepted, checked ──
@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("/player/playback/play", "play"),
        ("/player/playback/pause", "pause"),
        ("/player/playback/playPause", "toggle"),
        ("/player/playback/stop", "stop"),
        ("/player/playback/skipNext", "next"),
        ("/player/playback/skipPrevious", "prev"),
    ],
)
def test_transport_commands(path: str, kind: str) -> None:
    assert act(path, type="music") == Action(kind, sender="Samay's iPhone")


def test_seek_and_skip_take_only_well_formed_arguments() -> None:
    assert act("/player/playback/seekTo", offset="61000").number == 61000
    for offset in ("-5", "1e9", "abc", "", "9" * 12):
        assert act("/player/playback/seekTo", offset=offset) is None
    assert act("/player/playback/skipTo", key="/library/metadata/42").key == "42"
    for key in ("/library/metadata/42/../7", "/library/metadata/", "42", "/library/sections/1"):
        assert act("/player/playback/skipTo", key=key) is None


def test_set_parameters() -> None:
    assert act("/player/playback/setParameters", volume="40") == Action("volume", "Samay's iPhone", number=40)
    assert act("/player/playback/setParameters", repeat="2") == Action("repeat", "Samay's iPhone", number=2)
    assert act("/player/playback/setParameters", shuffle="1") == Action("shuffle", "Samay's iPhone")
    for bad in ({"volume": "150"}, {"repeat": "3"}, {"shuffle": "0"}, {}):
        assert act("/player/playback/setParameters", **bad) is None


def test_a_new_queue_comes_from_our_own_server_only() -> None:
    uri = f"server://{OURS}/com.plexapp.plugins.library/library/metadata/10,11"
    got = act(
        "/player/playback/createPlayQueue",
        uri=uri,
        key="/library/metadata/11",
        shuffle="1",
        address="203.0.113.9",
        port="32400",
        token="whatever",
    )
    assert got == Action("create", "Samay's iPhone", key="11", uri=uri, shuffle=True)  # no address, no token
    assert (
        act("/player/playback/createPlayQueue", uri="library://abc/station/x").uri
        == "library://abc/station/x"
    )
    for uri in (
        "server://someone-else/com.plexapp.plugins.library/library/metadata/10",
        f"server://{OURS}/com.plexapp.plugins.other/x",
        "http://203.0.113.9/x",
        f"server://{OURS}/com.plexapp.plugins.library/a b",
    ):
        assert act("/player/playback/createPlayQueue", uri=uri) is None


def test_play_media_names_a_queue_on_our_server() -> None:
    got = act(
        "/player/playback/playMedia",
        containerKey="/playQueues/99?window=100&own=1",
        key="/library/metadata/11",
        machineIdentifier=OURS,
        token="whatever",
    )
    assert got == Action("play_queue", "Samay's iPhone", key="11", play_queue_id="99")
    assert act("/player/playback/playMedia", containerKey="/playQueues/99", machineIdentifier="other") is None
    assert act("/player/playback/playMedia", containerKey="/library/metadata/5") is None


@pytest.mark.parametrize(
    "path",
    ["/player/timeline/subscribe", "/player/timeline/poll", "/player/mirror/details", "/resources", "/"],
)
def test_other_paths_do_nothing(path: str) -> None:
    assert act(path) is None


# ── what each does to the Player ──
def T(i: str) -> Track:
    return Track(id=i, title=f"t{i}", artist="a", album="b", duration_ms=200_000)


class FakePlayer:
    def __init__(self, paused: bool = False, track: bool = True, remote: bool = False) -> None:
        self.remote = remote  # playing on another device
        self.calls: list[tuple] = []
        self.queue = Queue().play([T("1"), T("2"), T("3")], 0)
        self.state = Playback(track=self.queue.track if track else None, paused=paused, volume=100)

    def __getattr__(self, name: str):
        async def record(*args, **kwargs) -> None:
            self.calls.append((name, *args, *kwargs.values()))

        return record


def control(player: FakePlayer, server=None, library=None) -> tuple[remote.RemoteControl, list[str]]:
    said: list[str] = []
    return remote.RemoteControl(player, library, server, said.append), said


@pytest.mark.parametrize(
    ("kind", "paused", "track", "calls"),
    [
        ("pause", False, True, [("toggle",)]),
        ("pause", True, True, []),  # already paused: a toggle would start it
        ("play", True, True, [("toggle",)]),
        ("play", False, True, []),
        ("play", False, False, [("toggle",)]),  # nothing loaded yet: resume the saved queue
        ("toggle", False, True, [("toggle",)]),
        ("next", False, True, [("next",)]),
        ("prev", False, True, [("prev",)]),
        ("stop", False, True, [("stop",)]),
    ],
)
async def test_transport(kind: str, paused: bool, track: bool, calls: list) -> None:
    player = FakePlayer(paused=paused, track=track)
    rc, _ = control(player)
    await rc.run(Action(kind))
    assert player.calls == calls


async def test_seek_skip_volume_repeat_shuffle() -> None:
    player = FakePlayer()
    rc, _ = control(player)
    for action in (
        Action("seek", number=61000),
        Action("skip_to", key="3"),
        Action("skip_to", key="404"),  # not in the queue: nothing
        Action("volume", number=40),
        Action("repeat", number=2),
        Action("shuffle"),
    ):
        await rc.run(action)
    assert player.calls == [
        ("seek", 61000),
        ("jump", 2),
        ("volume_by", -60),
        ("set_repeat", "all"),
        ("shuffle",),
    ]


class FakeServer:
    machineIdentifier = OURS

    def __init__(self) -> None:
        self.queries: list[str] = []
        self._session = SimpleNamespace(post="POST")

    def query(self, path: str, method=None):
        self.queries.append(path)
        return "made"


@pytest.fixture
def play_queues(monkeypatch):
    import plexapi.playqueue

    got: list[tuple] = []

    class FakePlayQueue:
        """A play queue of tracks 10-12 with 11 selected (its item id is the key plus 100)."""

        def __init__(self, server, data, initpath=None) -> None:
            got.append(("new", data, initpath))
            self.items = [
                SimpleNamespace(type="track", ratingKey=k, playQueueItemID=int(k) + 100)
                for k in ("10", "11", "12")
            ]
            self.playQueueSelectedItemID = 111

        @classmethod
        def get(cls, server, play_queue_id, own=False, window=50, **_kw):
            got.append(("get", play_queue_id, own))
            return cls(server, None)

    monkeypatch.setattr(plexapi.playqueue, "PlayQueue", FakePlayQueue)
    return got


LIB = SimpleNamespace(track_from=lambda item: T(str(item.ratingKey)))


async def test_a_new_queue_is_built_by_our_server_and_played_from_its_start(play_queues) -> None:
    player, server = FakePlayer(), FakeServer()
    rc, said = control(player, server, LIB)
    uri = f"server://{OURS}/com.plexapp.plugins.library/library/metadata/10,11,12"
    await rc.run(Action("create", "Samay's iPhone", key="11", uri=uri))
    (path,) = server.queries
    query = {k: v[0] for k, v in parse_qs(urlparse(path).query).items()}
    assert urlparse(path).path == "/playQueues"
    assert query["uri"] == uri and query["key"] == "/library/metadata/11" and query["type"] == "audio"
    name, tracks, start, _ = player.calls[0]
    assert (name, [t.id for t in tracks], start) == ("play", ["10", "11", "12"], 1)
    assert said == ["Samay's iPhone started t11"]


async def test_with_hidden_names_the_sender_stays_off_screen(play_queues) -> None:
    said: list[str] = []
    player = FakePlayer()
    rc = remote.RemoteControl(player, LIB, FakeServer(), said.append, show_sender=False)
    await rc.run(Action("create", "Samay's iPhone", uri=f"server://{OURS}/com.plexapp.plugins.library/x"))
    assert said == ["a remote started t11"]
    assert player.calls[0][-1] == "a remote"  # the queue's "from …" too


async def test_play_media_plays_that_queue_without_taking_it_over(play_queues) -> None:
    player = FakePlayer()
    rc, _ = control(player, FakeServer(), LIB)
    await rc.run(Action("play_queue", "tamp (Linux)", key="12", play_queue_id="99"))
    assert ("get", 99, False) in play_queues
    _, tracks, start, _ = player.calls[0]
    assert [t.id for t in tracks][start] == "12"


async def test_a_failing_server_is_reported_without_details(monkeypatch) -> None:
    player = FakePlayer()
    server = FakeServer()
    server.query = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("http://x/?X-Plex-Token=abc123"))
    rc, said = control(player, server, LIB)
    await rc.run(
        Action("create", "iPhone", uri=f"server://{OURS}/com.plexapp.plugins.library/library/metadata/1")
    )
    assert player.calls == [] and said and "abc123" not in said[0]


# ── the subscription ──
class StubPubsub:
    """Streams server-sent events like pubsub.plex.tv, then holds the line open."""

    def __init__(
        self, events: list[str], status: int = 200, content_type: str = "text/event-stream", hold: float = 1.5
    ) -> None:
        self.requests: list[tuple[str, dict, dict]] = []
        self.events = events
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None: ...

            def do_GET(self) -> None:
                url = urlparse(self.path)
                stub.requests.append(
                    (url.path, {k: v[0] for k, v in parse_qs(url.query).items()}, dict(self.headers))
                )
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.end_headers()
                if status != 200:
                    return
                self.wfile.write(b":\n\n")
                for e in stub.events:
                    self.wfile.write(f"data: {e}\r\n\r\n".encode())  # CRLF, which SSE allows
                self.wfile.flush()
                time.sleep(hold)

            def do_PUT(self) -> None:
                url = urlparse(self.path)
                stub.requests.append(
                    (url.path, {k: v[0] for k, v in parse_qs(url.query).items()}, dict(self.headers))
                )
                self.send_response(200)
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()


def test_the_listener_hands_on_each_command_and_reconnects() -> None:
    stub = StubPubsub([message("/player/playback/pause"), message("/player/playback/skipNext")])
    got: list[Command] = []
    listener = remote.Listener(
        stub.url + "/sub/eventsource/7/me", "secret", got.append, retry_s=(0.1,), read_timeout=1.0
    )
    try:
        START(listener)
        deadline = time.monotonic() + 5
        while len(stub.requests) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        listener.stop()
        stub.close()
    assert [c.path for c in got[:2]] == ["/player/playback/pause", "/player/playback/skipNext"]
    assert len(stub.requests) >= 2  # the line closed, and it came back
    path, query, _ = stub.requests[0]
    assert (
        path == "/sub/eventsource/7/me" and query["X-Plex-Token"] == "secret"
    )  # pubsub takes it nowhere else


def test_registering_says_what_this_tamp_provides() -> None:
    stub = StubPubsub([])
    try:
        REGISTER("me", "secret", True, base_url=stub.url)
        REGISTER("me", "secret", False, base_url=stub.url)
    finally:
        stub.close()
    (p1, q1, h1), (p2, _, h2) = stub.requests
    assert p1 == p2 == "/devices/me" and q1["name"].startswith("tamp")
    assert h1["X-Plex-Provides"] == "client,player,pubsub-player" and h2["X-Plex-Provides"] == "controller"
    assert h1["X-Plex-Token"] == "secret" and "X-Plex-Token" not in q1


def _listen(stub: StubPubsub, until, **kw) -> tuple[remote.Listener, list[Command], list[str]]:
    got: list[Command] = []
    errors: list[str] = []
    listener = remote.Listener(stub.url + "/sub/eventsource/7/me", "secret", got.append, errors.append, **kw)
    START(listener)
    deadline = time.monotonic() + 5
    while not until(got, errors) and time.monotonic() < deadline:
        time.sleep(0.02)
    return listener, got, errors


def test_names_arrive_as_utf8_whatever_the_charset_header_says() -> None:
    """No charset means Latin-1 to requests, and splitlines breaks at U+0085, a byte inside
    "Å" in UTF-8: that message would vanish."""
    names = ["Samay\u2019s iPhone", "\u00c5sa's Mac", "\u3005 tamp"]
    stub = StubPubsub([message("/player/playback/pause", sender=n) for n in names])
    listener, got, _ = _listen(stub, lambda got, _e: len(got) == 3, retry_s=(5.0,))
    listener.stop()
    stub.close()
    assert [c.sender for c in got] == names


def test_stop_returns_at_once_while_the_line_is_idle() -> None:
    stub = StubPubsub([message("/player/playback/pause")], hold=10)
    listener, _, _ = _listen(stub, lambda got, _e: got, read_timeout=30)
    began = time.monotonic()
    listener.stop()
    assert time.monotonic() - began < 0.2
    stub.close()


def test_a_refused_sign_in_ends_listening_with_one_message() -> None:
    stub = StubPubsub([], status=401)
    listener, _, errors = _listen(stub, lambda _g, errors: errors, retry_s=(0.05,))
    time.sleep(0.3)
    listener.stop()
    stub.close()
    assert errors == ["remote control is off: plex.tv turned down the sign-in (signed out?)"]
    assert len(stub.requests) == 1  # no retrying a revoked token


def test_trouble_is_said_once_not_on_every_retry() -> None:
    stub = StubPubsub([], status=502)
    listener, _, errors = _listen(stub, lambda _g, _e: len(stub.requests) >= 6, retry_s=(0.01, 0.01))
    listener.stop()
    stub.close()
    assert errors == ["remote control: no line to Plex's cloud (HTTP 502), still trying"]


def test_a_sender_name_is_cleaned_and_capped() -> None:
    (c,) = remote.parse(message("/player/playback/pause", sender="evil\u0085\u202ename" + "x" * 200))
    assert c.sender.startswith("evil name") and len(c.sender) == remote.SENDER_MAX


# ── one at a time, only while playing here ──
async def test_commands_run_in_the_order_they_came(play_queues, monkeypatch) -> None:
    """A play waits for its tracks; the pause sent after it mustn't overtake it."""
    import asyncio

    player = FakePlayer()
    rc, _ = control(player, FakeServer(), LIB)
    slow = remote._new_play_queue

    def slow_queue(*args):
        time.sleep(0.2)
        return slow(*args)

    monkeypatch.setattr(remote, "_new_play_queue", slow_queue)
    uri = f"server://{OURS}/com.plexapp.plugins.library/library/metadata/10"
    rc.receive(Command("/player/playback/createPlayQueue", {"uri": uri}, "iPhone"))
    rc.receive(Command("/player/playback/pause", {}, "iPhone"))
    serving = asyncio.create_task(rc.serve())
    await asyncio.sleep(0.5)
    serving.cancel()
    assert [c[0] for c in player.calls] == ["play", "toggle"]


async def test_music_from_elsewhere_is_refused_out_loud() -> None:
    rc, said = control(FakePlayer(), FakeServer(), LIB)
    rc.receive(
        Command(
            "/player/playback/createPlayQueue",
            {"uri": "server://other/com.plexapp.plugins.library/x"},
            "iPhone",
        )
    )
    rc.receive(Command("/player/timeline/subscribe", {}, "iPhone"))  # not a play: nothing to say
    assert said == ["iPhone asked for music tamp can't play: only your server's"]
    assert rc._queue.empty()


async def test_while_playing_elsewhere_commands_are_not_passed_on() -> None:
    """tamp playing on another device would pass a pause on to it; two tamps playing on each
    other would bounce it forever."""
    player = FakePlayer(remote=True)
    rc, said = control(player)
    await rc.run(Action("pause", "tamp (Linux)"))
    assert player.calls == [] and said == ["tamp (Linux) can control tamp only while it plays here"]


def test_once_a_player_every_request_says_so() -> None:
    """plex.tv rewrites a device from account lookups too: one still saying "controller" would
    undo the registration a moment later."""
    import plexapi

    from tamp import plex

    try:
        plex.advertise(remote.PLAYER)
        assert plex.headers("c", "t")["X-Plex-Provides"] == remote.PLAYER
        assert plexapi.BASE_HEADERS["X-Plex-Provides"] == remote.PLAYER
    finally:
        plex.advertise(plex.CONTROLLER)
    assert plex.headers("c")["X-Plex-Provides"] == "controller"
