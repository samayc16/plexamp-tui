"""Play queues as the server keeps them: finding the one a player is on when the player itself
can't be asked (another network), reading it and changing it.

Plexamp keeps its queue on the server, and the server moves the queue's current track along as
the player reports what it plays. The sessions list says what that track is but not which queue
it's from, so look for it: ids only go up, so make a queue to learn the newest one and look back
from there for one that's at the track being played.

Blocking; call from a thread."""

from __future__ import annotations

from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from urllib.parse import quote
from xml.etree import ElementTree

CHECK_EVERY_S = 5.0  # how often a known queue is checked for changes while one track plays
SETTLE_S = 8.0  # the server hears of the next track a moment after the session shows it
LOOK_BACK = 480  # ids: a few days of a busy server (most are gone: a player keeps one queue)
WORKERS = 8
RETRY_S = (60.0, 300.0, 1800.0)  # pauses after a search that found nothing; the last repeats


@dataclass(frozen=True)
class Head:
    """Where a play queue is, without its tracks."""

    id: str
    version: int  # bumps when its contents change
    rating_key: str  # its current track


def contents(server, pq_id: str, window: int) -> tuple[list, int]:
    """Its items, up to `window` on each side of the current one, and which of them that is.
    own=0: read it, never take it over from the player. (plexapi's PlayQueue mistakes the current
    item's place in the whole queue for its place in the window, and fails far into a long one.)"""
    data = server.query(f"/playQueues/{pq_id}?own=0&window={window}&includeBefore=1&includeAfter=1")
    items = server.findItems(data)
    selected = data.get("playQueueSelectedItemID")
    return items, next((i for i, item in enumerate(items) if str(item.playQueueItemID) == selected), 0)


def add(server, pq_id: str, rating_keys: list[str], play_next: bool) -> None:
    """Add tracks, in this order, at the front or the end of its Up Next."""
    uri = f"server://{server.machineIdentifier}/com.plexapp.plugins.library/library/metadata/{','.join(rating_keys)}"
    server.query(f"/playQueues/{pq_id}?uri={quote(uri, safe='')}&next={int(play_next)}", server._session.put)


def move_up(server, pq_id: str, item_id: int, after: int) -> None:
    """Move an item to right after another."""
    server.query(f"/playQueues/{pq_id}/items/{item_id}/move?after={after}", server._session.put)


def replace_rest(server, pq_id: str, rating_keys: list[str]) -> None:
    """Keep only the current item and put these after it."""
    server.query(f"/playQueues/{pq_id}/items", server._session.delete)
    add(server, pq_id, rating_keys, play_next=True)


class QueueFinder:
    def __init__(self, server) -> None:
        self.server = server
        self._found: Head | None = None
        self._asked: tuple[str, float] = ("", 0.0)  # the track of the last look, and when
        self._lost_at: float | None = None  # since when the known queue is at another track
        self._search_at = 0.0
        self._failures = 0

    def locate(self, rating_key: str, now: float) -> Head | None:
        """The queue that's at this track, or None if there's none to be sure of."""
        asked, at = self._asked
        if self._found and self._lost_at is None and asked == rating_key and now - at < CHECK_EVERY_S:
            return self._found
        self._asked = (rating_key, now)
        if self._found:
            head = self._head(self._found.id)
            if head and head.rating_key == rating_key:
                self._found, self._lost_at = head, None
                return head
            if self._lost_at is None:
                self._lost_at = now
            if head and now - self._lost_at < SETTLE_S:
                return None
        if now < self._search_at:
            return None
        self._found, self._lost_at = self._search(rating_key), None
        self._failures = 0 if self._found else self._failures + 1
        pause = RETRY_S[min(self._failures, len(RETRY_S)) - 1] if self._failures else 0.0
        self._search_at = now + pause
        return self._found

    def _search(self, rating_key: str) -> Head | None:
        newest = self._newest_id()
        batch = WORKERS * 4
        with ThreadPoolExecutor(WORKERS, thread_name_prefix="queues") as pool:
            for start in range(newest - 1, max(0, newest - LOOK_BACK), -batch):
                heads: Iterable[Head | None] = pool.map(self._head, range(start, max(0, start - batch), -1))
                for head in heads:
                    if head and head.rating_key == rating_key:
                        return head
        return None

    def _newest_id(self) -> int:
        """The id a queue made right now gets. It's for a track that doesn't exist, so it stays
        empty and no search takes it for a player's; the server drops it when tamp makes another."""
        uri = f"server://{self.server.machineIdentifier}/com.plexapp.plugins.library/library/metadata/0"
        made = self.server.query(
            f"/playQueues?type=audio&uri={uri}&shuffle=0&repeat=0&own=1", method=self.server._session.post
        )
        return int(made.get("playQueueID"))

    def _head(self, pq_id: int | str) -> Head | None:
        """own=0: read it, never take it over from the player."""
        r = self.server._session.get(
            self.server.url(f"/playQueues/{pq_id}?own=0&window=1"),
            headers=self.server._headers(),
            timeout=self.server._timeout,
        )
        if not r.ok:  # most ids: the queue is gone, or it's someone else's
            return None
        root = ElementTree.fromstring(r.content)
        key = root.get("playQueueSelectedMetadataItemID") or ""
        return Head(str(pq_id), int(root.get("playQueueVersion") or 0), key) if key else None
