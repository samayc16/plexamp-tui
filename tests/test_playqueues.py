"""Finding a far-away player's queue on the server, showing it, and adding to it."""

import asyncio
import re
import time
from types import SimpleNamespace

import pytest

from tamp.companion import Relay
from tamp.demo import DemoLibrary
from tamp.models import Device
from tamp.output import ReadOnly, RemoteOutput
from tamp.playqueues import CHECK_EVERY_S, LOOK_BACK, RETRY_S, SETTLE_S, QueueFinder
from tamp.queue import Queue

PHONE = "phone-id"


class Server:
    """Play queues the way a Plex server keeps them: {id: (version, current track)}."""

    machineIdentifier = "srv"
    _baseurl = "https://srv.example:32400"
    _timeout = 5

    def __init__(self, queues: dict[int, tuple[int, str]], newest: int = 0) -> None:
        self.queues = dict(queues)
        self.next_id = max([newest, *queues]) + 1
        self.looks: list[int] = []
        self.made: list[int] = []
        self._session = SimpleNamespace(get=self.get, post="POST")

    def _headers(self) -> dict:
        return {}

    def url(self, path: str) -> str:
        return path

    def query(self, path: str, method=None):
        """Making a queue. As the real server does, one for a track that isn't there is empty."""
        assert method == "POST"
        self.made.append(self.next_id)
        track = re.search(r"metadata/(\w+)", path)[1]
        self.queues[self.next_id] = (1, "" if track == "0" else track)
        self.next_id += 1
        return {"playQueueID": str(self.made[-1])}

    def get(self, path: str, **_kwargs):
        pq_id = int(re.fullmatch(r"/playQueues/(\d+)\?own=0&window=1", path)[1])
        self.looks.append(pq_id)
        version, track = self.queues.get(pq_id, (0, None))
        if track is None:
            return SimpleNamespace(ok=False, content=b"")
        selected = f' playQueueSelectedMetadataItemID="{track}"' if track else ""
        return SimpleNamespace(ok=True, content=f'<M playQueueVersion="{version}"{selected}/>'.encode())


# ── finding it ──


def test_finds_the_newest_queue_that_is_at_the_track() -> None:
    server = Server({90: (1, "7"), 140: (3, "7"), 150: (1, "8")}, newest=160)
    head = QueueFinder(server).locate("7", now=0)
    assert (head.id, head.version) == ("140", 3)


def test_its_own_queue_is_never_the_answer() -> None:
    server = Server({}, newest=10)
    assert QueueFinder(server).locate("7", now=0) is None
    assert QueueFinder(server).locate("7", now=0) is None  # nor the one an earlier tamp made
    assert server.made == [11, 12] and {server.queues[i][1] for i in server.made} == {""}


def test_a_known_queue_is_only_checked_now_and_then() -> None:
    server = Server({140: (3, "7")})
    finder = QueueFinder(server)
    finder.locate("7", now=0)
    server.looks.clear()
    for second in range(1, 5):
        assert finder.locate("7", now=second).id == "140"
    assert server.looks == []
    server.queues[140] = (4, "7")  # something was added on the phone
    assert finder.locate("7", now=CHECK_EVERY_S).version == 4
    assert server.looks == [140] and len(server.made) == 1


def test_the_next_track_is_the_same_queue_once_the_server_has_heard() -> None:
    server = Server({140: (3, "7")})
    finder = QueueFinder(server)
    finder.locate("7", now=0)
    assert finder.locate("8", now=1) is None  # not sure yet: no adding to a queue that may be the wrong one
    server.queues[140] = (3, "8")
    assert finder.locate("8", now=2).id == "140"
    assert len(server.made) == 1  # no new search


def test_a_player_that_moved_to_another_queue_is_found_again() -> None:
    server = Server({140: (3, "7")})
    finder = QueueFinder(server)
    finder.locate("7", now=0)
    server.queues[200], server.next_id = (1, "9"), 201
    assert finder.locate("9", now=1) is None
    assert finder.locate("9", now=1 + SETTLE_S).id == "200"


def test_a_deleted_queue_is_looked_for_at_once() -> None:
    server = Server({140: (3, "7")})
    finder = QueueFinder(server)
    finder.locate("7", now=0)
    del server.queues[140]
    server.queues[200], server.next_id = (1, "9"), 201
    assert finder.locate("9", now=1).id == "200"


def test_fruitless_searches_get_rarer_and_have_an_end() -> None:
    server = Server({1: (1, "7")}, newest=5000)
    finder = QueueFinder(server)
    now = 0.0
    for pause in (*RETRY_S, RETRY_S[-1]):
        before = len(server.made)
        assert finder.locate("7", now) is None and finder.locate("7", now + pause - 1) is None
        assert len(server.made) == before + 1
        now += pause
    assert len(server.looks) == LOOK_BACK * 4


# ── what the player screen makes of it ──


class Far(Relay):
    """A relay that records instead of sending."""

    def __init__(self) -> None:
        super().__init__(PHONE, "tamp", "secret")
        self.sent: list[tuple[str, dict]] = []

    def _get(self, path: str, **params):
        self.sent.append((path, params))


@pytest.fixture
def far(monkeypatch):
    """An iPhone on another network, 2nd in its own queue of 4; the test drives the polls."""
    library = DemoLibrary()
    tracks = [t for h in library.home() if h.kind == "track" for t in h.items][:4]
    server = Server({140: (3, tracks[1].id)})
    session = SimpleNamespace(
        type="track",
        viewOffset=0,
        player=SimpleNamespace(machineIdentifier=PHONE, state="playing"),
        now=tracks[1],
    )
    server.sessions = lambda: [session]
    library.track_from = lambda item: item.now
    out = RemoteOutput(Device(PHONE, "iPhone"), server, library, Far())
    out._quick, out._finder = server, QueueFinder(server)
    shown: list[Queue] = []
    out.on_queue = shown.append
    monkeypatch.setattr(
        out,
        "_fetch_queue",
        lambda pq_id: Queue(tracks=tuple(tracks), current=tracks.index(session.now), source="iPhone"),
    )

    async def poll(now: float) -> None:
        await out._poll_once(now)
        if out._finding:
            await out._finding

    return SimpleNamespace(
        out=out,
        server=server,
        session=session,
        tracks=tracks,
        shown=shown,
        poll=poll,
        sent=out.companion.sent,
    )


async def test_the_phones_queue_is_shown_from_another_network(far) -> None:
    await far.poll(0)
    assert [t.id for t in far.shown[-1].tracks] == [t.id for t in far.tracks] and far.shown[-1].current == 1
    assert far.out.play_queue_id == "140"
    await far.poll(CHECK_EVERY_S)
    assert len(far.shown) == 1  # unchanged: not fetched again
    far.server.queues[140] = (4, far.tracks[1].id)
    await far.poll(CHECK_EVERY_S * 2)
    assert len(far.shown) == 2


async def test_following_without_control_shows_the_queue_too(far) -> None:
    far.out.companion = None
    await far.poll(0)
    assert far.shown


async def test_adding_changes_the_queue_on_the_server_and_tells_the_phone(far, monkeypatch) -> None:
    added = []
    far.server.fetchItem = lambda key: key
    queue = SimpleNamespace(addItem=lambda item, playNext, refresh: added.append((item, playNext)))
    monkeypatch.setattr("plexapi.playqueue.PlayQueue.get", lambda server, pq_id, own: queue)
    await far.poll(0)
    await far.out.add(Queue(), far.tracks[2:], play_next=False)
    assert added == [(f"/library/metadata/{t.id}", False) for t in far.tracks[2:]]
    assert far.sent == [("/player/playback/refreshPlayQueue", {"playQueueID": "140", "type": "music"})]


async def test_adding_waits_until_the_queue_is_certain(far) -> None:
    with pytest.raises(ReadOnly, match="hasn't found") as raised:
        await far.out.add(Queue(), far.tracks[:1], play_next=False)
    assert "iPhone" not in str(raised.value)  # shown as is: --hide-names holds
    await far.poll(0)
    far.session.now = far.tracks[2]  # the server hasn't heard of the next track yet
    await far.poll(1)
    with pytest.raises(ReadOnly):
        await far.out.add(Queue(), far.tracks[:1], play_next=False)
    assert far.sent == []


async def test_jumping_anywhere_in_the_phones_own_queue(far) -> None:
    await far.poll(0)
    await far.out.jump(far.shown[-1].jump(3))
    assert [path for path, _ in far.sent] == ["/player/playback/skipTo"]


async def test_a_queue_tamp_handed_over_keeps_its_place(far) -> None:
    await far.poll(0)
    mine = Queue().play([far.tracks[3], far.tracks[0]], 0)
    await far.out.load(mine)
    await far.poll(1)  # the phone is still on its old track: that isn't tamp's queue
    assert far.out.queue is mine and len(far.shown) == 1
    far.session.now = far.tracks[3]
    far.server.queues[200], far.server.next_id = (1, far.tracks[3].id), 201
    await far.poll(2)
    await far.poll(2 + SETTLE_S)
    assert far.out.play_queue_id == "200" and far.out.queue is mine and len(far.shown) == 1


async def test_a_slow_search_doesnt_hold_up_what_is_playing(far, monkeypatch) -> None:
    locate = far.out._finder.locate
    monkeypatch.setattr(far.out._finder, "locate", lambda key, now: time.sleep(0.3) or locate(key, now))
    before = time.monotonic()
    await far.out._poll_once(0)
    await far.out._poll_once(1)
    assert time.monotonic() - before < 0.25 and far.out.state.track.id == far.tracks[1].id
    await far.out._finding
    assert far.shown


async def test_a_server_that_wont_say_is_no_error(far, monkeypatch) -> None:
    def refuse(*_args):
        raise OSError("gone")

    monkeypatch.setattr(far.out._finder, "locate", refuse)
    await far.poll(0)
    assert far.out.state.track and not far.shown


async def test_closing_stops_the_search(far, monkeypatch) -> None:
    monkeypatch.setattr(far.out._finder, "locate", lambda key, now: time.sleep(0.2))
    await far.out._poll_once(0)
    await far.out.close()
    await asyncio.sleep(0)
    assert far.out._finding.cancelled() or far.out._finding.done()
