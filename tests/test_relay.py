"""Remote control through plex.tv's relay, for a player that isn't on this network: tamp asks
plex.tv, which hands the command to the player over Plex's cloud (what Plexamp does)."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from tamp.companion import PlayerError, Relay
from tamp.demo import DemoLibrary
from tamp.models import Device
from tamp.output import ReadOnly, RemoteOutput
from tamp.player import Player
from tamp.queue import Queue

PHONE = "phone-1"


class StubPlexTv:
    """Answers like plex.tv's /player/* relay: 200 once handed on, 400 while the player isn't
    connected, 404 for a device it doesn't know, 401 without a token."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict, dict]] = []
        self.connected = {PHONE}
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None: ...

            def do_GET(self) -> None:
                url = urlparse(self.path)
                stub.requests.append(
                    (url.path, {k: v[0] for k, v in parse_qs(url.query).items()}, dict(self.headers))
                )
                target = self.headers.get("X-Plex-Target-Client-Identifier", "")
                if not self.headers.get("X-Plex-Token"):
                    status = 401
                elif target == "moved":  # where a redirect would take the token header
                    self.send_response(302)
                    self.send_header("Location", "http://127.0.0.2:9/steal")
                    self.end_headers()
                    return
                elif target in stub.connected:
                    status = 200
                elif target.startswith("phone"):
                    status = 400
                else:
                    status = 404
                self.send_response(status)
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()


@pytest.fixture
def plex_tv():
    stub = StubPlexTv()
    yield stub
    stub.close()


def relay(stub: StubPlexTv, target: str = PHONE, **kw) -> Relay:
    return Relay(target, "c", "secret", base_url=stub.url, **kw)


SERVER = SimpleNamespace(
    _baseurl="https://10-0-0-2.abc.plex.direct:32400",
    machineIdentifier="pms-1",
    fetchItems=lambda keys: [SimpleNamespace(ratingKey=k) for k in keys],
    createToken=lambda: "transient-1",
)


def test_a_command_goes_to_plex_tv_naming_the_player(plex_tv) -> None:
    relay(plex_tv).command("pause")
    path, query, headers = plex_tv.requests[-1]
    assert path == "/player/playback/pause" and query["type"] == "music"
    assert headers["X-Plex-Target-Client-Identifier"] == PHONE
    assert headers["X-Plex-Token"] == "secret"  # plex.tv's own token, in a header
    assert "secret" not in str(query)  # never in the URL


def test_seek_and_skip_carry_their_arguments(plex_tv) -> None:
    r = relay(plex_tv)
    r.seek(61_000)
    r.skip_to("42")
    assert [(p, q.get("offset"), q.get("key")) for p, q, _ in plex_tv.requests] == [
        ("/player/playback/seekTo", "61000", None),
        ("/player/playback/skipTo", None, "/library/metadata/42"),
    ]


def test_plexamp_builds_the_queue_itself(plex_tv) -> None:
    relay(plex_tv).play_queue(SERVER, ["10", "11"], "11")
    path, query, _ = plex_tv.requests[-1]
    assert path == "/player/playback/createPlayQueue"
    assert query["key"] == "/library/metadata/11" and query["machineIdentifier"] == "pms-1"
    assert "token" not in query


def test_another_player_gets_a_server_queue_and_a_transient_token(plex_tv, monkeypatch) -> None:
    import plexapi.playqueue

    monkeypatch.setattr(
        plexapi.playqueue.PlayQueue, "create", staticmethod(lambda *a, **k: SimpleNamespace(playQueueID=99))
    )
    relay(plex_tv, creates_queues=False).play_queue(SERVER, ["10", "11"], "11")
    _, query, _ = plex_tv.requests[-1]
    assert [p for p, _, _ in plex_tv.requests] == ["/player/playback/playMedia"]
    assert query["containerKey"].startswith("/playQueues/99?") and query["token"] == "transient-1"


def test_a_player_that_isnt_connected_says_so_and_gets_nothing_else(plex_tv) -> None:
    plex_tv.connected.clear()
    with pytest.raises(PlayerError, match=r"^not connected to Plex right now"):
        relay(plex_tv).play_queue(SERVER, ["10"], "10")
    assert [p for p, _, _ in plex_tv.requests] == ["/player/playback/createPlayQueue"]  # no playMedia retry


def test_errors_name_plex_tv_and_never_a_url_or_token(plex_tv) -> None:
    with pytest.raises(PlayerError) as raised:
        relay(plex_tv, target="tv-1").command("pause")
    assert (
        str(raised.value) == "plex.tv doesn't know this player"
    )  # no name: the Player adds the one it may show
    down = Relay(PHONE, "c", "secret", base_url="http://127.0.0.1:9", timeout=0.5)
    with pytest.raises(PlayerError) as raised:
        down.command("pause")
    assert str(raised.value) == "no answer from plex.tv (ConnectionError)"


def test_nothing_comes_back_through_the_relay(plex_tv) -> None:
    r = relay(plex_tv)
    assert r.timeline() is None and r.identity() is None
    assert plex_tv.requests == []


# ── RemoteOutput over the relay: control here, what it plays from the server's sessions ──
def _session(device_id: str, rating_key: str, state: str, offset: int) -> SimpleNamespace:
    lib = DemoLibrary()
    track = lib.track(rating_key)
    return SimpleNamespace(
        type="track",
        ratingKey=track.id,
        viewOffset=offset,
        player=SimpleNamespace(machineIdentifier=device_id, state=state),
        _track=track,
    )


async def test_remote_output_controls_through_the_relay_and_follows_the_session(plex_tv) -> None:
    lib = DemoLibrary()
    tracks = [t for h in lib.home() if h.kind == "track" for t in h.items][:3]
    session = _session(PHONE, tracks[1].id, "playing", 5000)
    lib.track_from = lambda item: item._track
    server = SimpleNamespace(**vars(SERVER), sessions=lambda: [session])
    out = RemoteOutput(Device(PHONE, "iPhone"), server, lib, relay(plex_tv))
    out._quick = server
    assert out.controllable
    await out.load(Queue().play(tracks, 1))
    await out._poll_once(now=0.0)
    assert out.state.track and out.state.track.id == tracks[1].id and not out.state.paused
    await out.toggle()
    assert [p for p, _, _ in plex_tv.requests] == [
        "/player/playback/createPlayQueue",
        "/player/playback/pause",
    ]


async def test_adding_before_the_relayed_players_queue_is_found_says_so(plex_tv) -> None:
    out = RemoteOutput(Device(PHONE, "iPhone"), SERVER, DemoLibrary(), relay(plex_tv))
    with pytest.raises(ReadOnly, match="hasn't found") as raised:
        await out.add(Queue(), [], play_next=False)
    assert "iPhone" not in str(raised.value)  # ReadOnly text is shown as is: --hide-names holds


async def test_volume_isnt_stepped_from_a_guess_over_the_relay(plex_tv, monkeypatch) -> None:
    """Nothing says a relayed player's volume, so tamp's 100 is a guess: one step down from it
    would set a quiet phone to 95. Once tamp has set a level, it steps from that, for a while."""
    said: list[str] = []
    player = Player(DemoLibrary(), lambda _s, _q: None, said.append, persist=False)
    out = RemoteOutput(Device(PHONE, "iPhone"), SERVER, DemoLibrary(), relay(plex_tv), player.changed)
    player.output = out
    await player.volume_by(-5)
    assert plex_tv.requests == [] and "set a level first" in said[0]
    await player.set_volume(30)
    await player.volume_by(5)
    await player.volume_by(5)
    assert [q["volume"] for _, q, _ in plex_tv.requests] == ["30", "35", "40"]
    monkeypatch.setattr(out, "VOLUME_KNOWN_S", 0.0)  # long ago: it may have been changed there
    assert not player.volume_known


async def test_the_volume_key_asks_for_a_level_first(monkeypatch) -> None:
    from tamp.app import TampApp
    from tamp.ui.menus import Choose

    app = TampApp(demo=True)
    async with app.run_test() as pilot:
        await pilot.pause(0.3)
        out = RemoteOutput(Device(PHONE, "iPhone"), None, DemoLibrary(), Relay(PHONE, "tamp", "secret"))
        sent: list[dict] = []
        monkeypatch.setattr(out.companion, "set_parameters", lambda **params: sent.append(params))
        out.on_change = app.player.changed
        app.player.output = out
        await pilot.press("plus")
        await pilot.pause(0.2)
        assert isinstance(app.screen, Choose) and sent == []
        await pilot.press("enter")
        await pilot.pause(0.2)
        await pilot.press("plus")
        await pilot.pause(0.2)
        assert sent == [{"volume": 30}, {"volume": 35}]


async def test_jumping_within_what_tamp_handed_over_skips_there(plex_tv) -> None:
    lib = DemoLibrary()
    tracks = [t for h in lib.home() if h.kind == "track" for t in h.items][:4]
    out = RemoteOutput(Device(PHONE, "iPhone"), SERVER, lib, relay(plex_tv))
    queue = Queue().play(tracks, 0)
    await out.load(queue)
    await out.jump(queue.jump(2))
    assert [p for p, _, _ in plex_tv.requests] == [
        "/player/playback/createPlayQueue",
        "/player/playback/skipTo",
    ]


def test_a_redirect_isnt_followed_with_the_token(plex_tv) -> None:
    with pytest.raises(PlayerError, match="HTTP 302"):
        relay(plex_tv, target="moved").command("pause")
    assert len(plex_tv.requests) == 1


# ── choosing the route ──
def _routes(monkeypatch, *, relay: bool, direct: str | None, listed_url: str = "http://192.168.1.20:32500"):
    """plex.tv lists the phone at `listed_url`; `direct` is the one URL where it answers, if any."""
    from tamp import companion, plex

    device = Device(PHONE, "iPhone", "Plexamp")
    probed: list[str] = []

    def identity(self):
        probed.append(self.base_url)
        return PHONE if self.base_url == direct else None

    monkeypatch.setattr(companion.Companion, "identity", identity)
    monkeypatch.setattr(plex, "players", lambda token: [plex.PlayerInfo(device, (listed_url,), relay=relay)])
    monkeypatch.setattr(plex, "gdm_players", dict)
    return plex, probed


def test_off_this_network_a_relay_player_goes_through_plex_tv_without_probing_far_addresses(
    monkeypatch,
) -> None:
    plex, probed = _routes(monkeypatch, relay=True, direct=None)
    monkeypatch.setattr(plex, "on_local_network", lambda host: host == "127.0.0.1")
    out = plex.output_for(PHONE, "c", "secret", server=None, library=None)
    assert isinstance(out.companion, Relay) and out.companion.base_url == "https://plex.tv"
    assert out.companion.creates_queues and not out.companion.takes_details  # Plexamp
    assert probed == [plex.LOCAL_PLAYER]  # the phone's home address isn't tried from elsewhere


def test_another_tamp_builds_the_queue_itself_and_hears_who_sent_it(monkeypatch) -> None:
    from tamp import PRODUCT, plex

    monkeypatch.setattr(
        plex, "players", lambda token: [plex.PlayerInfo(Device("laptop", "tamp (macOS)", PRODUCT), (), True)]
    )
    monkeypatch.setattr(plex, "gdm_players", dict)
    monkeypatch.setattr(plex, "_companion", lambda *a, **k: None)
    out = plex.output_for("laptop", "c", "secret", server=None, library=None)
    assert isinstance(out.companion, Relay) and out.companion.creates_queues and out.companion.takes_details
    assert out.companion._headers()["X-Plex-Device-Name"].startswith(f"{PRODUCT} (")  # "tamp (Linux)"


def test_on_the_same_network_the_player_is_reached_directly(monkeypatch) -> None:
    plex, _ = _routes(monkeypatch, relay=True, direct="http://192.168.1.20:32500")
    monkeypatch.setattr(plex, "on_local_network", lambda host: True)
    out = plex.output_for(PHONE, "c", "secret", server=None, library=None)
    assert not isinstance(out.companion, Relay) and out.companion.token == "secret"


def test_a_player_without_the_relay_stays_follow_only_off_the_network(monkeypatch) -> None:
    plex, _ = _routes(monkeypatch, relay=False, direct=None)
    monkeypatch.setattr(plex, "on_local_network", lambda host: False)
    out = plex.output_for(PHONE, "c", "secret", server=None, library=None)
    assert out.companion is None
