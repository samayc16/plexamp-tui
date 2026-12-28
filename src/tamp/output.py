"""Where the music plays.

LocalOutput: mpv on this computer. mpv's playlist only ever holds [current, next]: enough for
gapless playback, while the app's Queue stays the single source of truth.
RemoteOutput: a Plex/Plexamp player elsewhere. What it plays comes from the server's session
list (works for phones too); controls go through Plex's remote-control API when it accepts them.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable, Coroutine
from dataclasses import replace
from typing import Any, Protocol

from tamp import playqueues
from tamp.companion import Relay, Timeline
from tamp.errors import describe
from tamp.library import QUICK_TIMEOUT, Library, with_timeout
from tamp.models import THIS_DEVICE, Device, Playback, Stream, Track
from tamp.mpv import Mpv, MpvError
from tamp.playqueues import QueueFinder
from tamp.queue import Queue

REMOTE_WINDOW = 100  # tracks handed to a remote player around the current one
PER_FILE_GAIN = (0, 38)  # the first mpv with volume-gain, set per track through loadfile


class Output(Protocol):
    device: Device
    controllable: bool

    async def start(self) -> None: ...
    async def load(self, queue: Queue) -> None: ...
    async def queue_changed(self, queue: Queue) -> None: ...
    async def toggle(self) -> None: ...
    async def seek(self, position_ms: int) -> None: ...
    async def set_volume(self, volume: int) -> None: ...
    async def set_repeat(self, mode: str) -> None: ...
    async def stop(self) -> None: ...
    async def close(self) -> None: ...


QUEUE_UNKNOWN = "tamp hasn't found that player's queue on your server yet: try again in a moment"


class ReadOnly(RuntimeError):
    """The player shows up in Plex but doesn't accept remote control."""


class TaskSet:
    """Background tasks we keep a reference to (so they aren't garbage-collected mid-flight)
    and whose failures surface as messages instead of vanishing."""

    def __init__(self, on_error: Callable[[str], None]) -> None:
        self.on_error = on_error
        self._tasks: set[asyncio.Task] = set()

    def spawn(self, coro: Coroutine[Any, Any, Any]) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._done)

    def _done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            self.on_error(describe(exc))

    def cancel_all(self) -> None:
        for task in self._tasks:
            task.cancel()


class LocalOutput:
    """mpv. Calls `on_change(playback)` on every state change and `on_advance()` when mpv moves
    on to the prefetched next track by itself (the gapless hand-off)."""

    controllable = True

    def __init__(
        self,
        library: Library,
        mpv: Mpv,
        on_change: Callable[[Playback], None],
        on_advance: Callable[[], None],
        on_finished: Callable[[Track], None],
        loudness: bool = True,
        on_error: Callable[[str], None] = lambda _m: None,
    ) -> None:
        self.device = THIS_DEVICE
        self.library = library
        self.mpv = mpv
        self.on_change = on_change
        self.on_advance = on_advance
        self.on_finished = on_finished
        self.on_error = on_error
        self.loudness = loudness
        self.queue = Queue()
        self.state = Playback()
        self._loaded: list[str] = []  # track ids in mpv's playlist: [current] or [current, next]
        self._streams: dict[str, Stream] = {}
        self._headers: tuple[tuple[str, str], ...] | None = None
        self._lock = asyncio.Lock()  # one playlist edit at a time
        self._tasks = TaskSet(lambda m: self.on_error(f"playback: {m}"))
        self._said_no_gain = False

    async def start(self) -> None:
        await self.mpv.start()
        self._headers = None  # a fresh mpv has none set

    def handle_event(self, msg: dict) -> None:
        """Called by Mpv for every event (wired up by the app)."""
        event = msg.get("event")
        if event == "property-change":
            name, value = msg.get("name"), msg.get("data")
            s = self.state
            if name == "time-pos" and value is not None:
                self.state = replace(s, position_ms=int(value * 1000))
            elif name == "duration" and value:
                self.state = replace(s, duration_ms=int(value * 1000))
            elif name == "pause":
                self.state = replace(s, paused=bool(value))
            elif name == "volume" and value is not None:
                self.state = replace(s, volume=int(value))
            elif name == "playlist-pos" and value == 1 and len(self._loaded) == 2:
                self._loaded.pop(0)
                self.on_advance()  # the Player moves its queue on and hands it back to us
                self._tasks.spawn(self._after_advance())
            elif name == "idle-active" and value:
                self.state = replace(s, paused=True)
            else:
                return
            self.on_change(self.state)
        elif event == "end-file" and msg.get("reason") == "eof" and self.queue.track:
            self.on_finished(self.queue.track)

    async def _after_advance(self) -> None:
        async with self._lock:
            with contextlib.suppress(MpvError):
                await self.mpv.command("playlist-remove", 0)  # the finished track: keep [current, next]
            await self._sync_next()

    async def _stream(self, track: Track) -> Stream:
        if track.id not in self._streams:
            self._streams[track.id] = await asyncio.to_thread(self.library.stream, track)
        return self._streams[track.id]

    async def _append(self, track: Track, mode: str) -> None:
        stream = await self._stream(track)
        if stream.headers != self._headers:
            await self.mpv.set("http-header-fields", [f"{k}: {v}" for k, v in stream.headers])
            self._headers = stream.headers
        if not self.loudness or stream.gain_db is None:
            await self.mpv.command("loadfile", stream.url, mode)
        elif self.mpv.version is not None and self.mpv.version < PER_FILE_GAIN:
            # volume-gain, and loadfile's index argument before the options, came in mpv 0.38
            if not self._said_no_gain:
                self._said_no_gain = True
                have = ".".join(map(str, self.mpv.version))
                self.on_error(f"loudness leveling needs mpv 0.38 or newer (this is {have})")
            await self.mpv.command("loadfile", stream.url, mode)
        else:
            gain = {"volume-gain": f"{stream.gain_db:.2f}"}
            await self.mpv.command("loadfile", stream.url, mode, -1, gain)

    async def load(self, queue: Queue) -> None:
        """Play queue.track from the start, with the next one prefetched."""
        async with self._lock:
            self.queue = queue
            self._loaded = []
            if queue.track is None:
                await self._stop()
                return
            self.state = Playback(
                track=queue.track,
                duration_ms=queue.track.duration_ms,
                paused=False,
                volume=self.state.volume,
                index=queue.current,
            )
            self.on_change(self.state)
            await self._append(queue.track, "replace")
            self._loaded = [queue.track.id]
            await self.mpv.set("pause", False)
            await self._sync_next()

    async def queue_changed(self, queue: Queue) -> None:
        """The queue changed around the playing track: fix up what mpv plays next."""
        if queue.track is None:
            await self.stop()
            return
        if self._loaded and queue.track.id != self._loaded[0]:
            await self.load(queue)  # the playing track itself changed
            return
        async with self._lock:
            self.queue = queue
            self.state = replace(self.state, track=queue.track, index=queue.current)
            await self._sync_next()

    async def _sync_next(self) -> None:
        """Make mpv's second entry the queue's next track (or nothing). Call with the lock held."""
        if not self._loaded:
            return
        after, repeat = self.queue.advanced(), self.queue.repeat
        # repeat all wraps, even from a lone track back to itself; off stops at the end
        moves_on = repeat == "all" or (repeat == "off" and after.current != self.queue.current)
        nxt = after.track if moves_on else None
        want = nxt.id if nxt else None
        have = self._loaded[1] if len(self._loaded) > 1 else None
        if want == have:
            return
        if have is not None:
            with contextlib.suppress(MpvError):
                await self.mpv.command("playlist-remove", 1)
            self._loaded = self._loaded[:1]
        if nxt is not None:
            try:
                await self._append(nxt, "append")
            except Exception as e:  # can't fetch the next stream: play on, say why it'll stop
                self.on_error(f"couldn't queue {nxt.title}: {describe(e)}")
                return
            self._loaded.append(nxt.id)

    async def toggle(self) -> None:
        await self.mpv.command("cycle", "pause")

    async def seek(self, position_ms: int) -> None:
        await self.mpv.command("seek", max(0, position_ms) / 1000, "absolute")

    async def set_volume(self, volume: int) -> None:
        await self.mpv.set("volume", max(0, min(100, volume)))

    async def set_repeat(self, mode: str) -> None:
        await self.mpv.set("loop-file", "inf" if mode == "one" else "no")
        async with self._lock:
            self.queue = replace(self.queue, repeat=mode)
            await self._sync_next()

    async def stop(self) -> None:
        async with self._lock:
            await self._stop()

    async def _stop(self) -> None:
        with contextlib.suppress(MpvError):
            await self.mpv.command("stop")
        self._loaded = []
        self.state = replace(self.state, track=None, paused=True, position_ms=0)
        self.on_change(self.state)

    async def close(self) -> None:
        self._tasks.cancel_all()
        await self.mpv.quit()


class RemoteOutput:
    """A Plex/Plexamp player somewhere else: your phone, a desktop or headless Plexamp, a TV.

    With a Companion client (the player is on this network and accepts remote control) its own
    timeline says what it's playing and every control works. Without one, or when it stops
    answering (your phone left the Wi-Fi), the server's session list still says what it plays:
    every Plex player reports there. Between reports the position is extrapolated so synced
    lyrics stay in time."""

    POLL_S = 1.0
    HANDOFF_S = 15.0  # how long a player may take to move to a queue tamp handed it
    FAILURES_BEFORE_SAYING = 5  # polls in a row that fail before it's worth a message
    VOLUME_KNOWN_S = 600.0  # after that long, someone may have changed it on the player
    RELOAD_S = 2.0  # for a player to reload its queue; a phone took 0.4 s on Wi-Fi

    def __init__(
        self,
        device: Device,
        server,
        library,
        companion=None,
        on_change: Callable[[Playback], None] | None = None,
    ) -> None:
        self.device = device
        self.server = server
        self._quick = with_timeout(server, QUICK_TIMEOUT)  # for what's asked every second
        self.library = library
        self.companion = companion
        self.on_change = on_change or (lambda _state: None)
        self.on_error: Callable[[str], None] = lambda _m: None
        self._failures = 0
        self.queue = Queue()
        self.state = Playback()
        self.play_queue_id = ""
        self._poller: asyncio.Task | None = None
        self._tracks: dict[str, Track] = {}
        self._seen: tuple[str, int, bool, float] | None = None  # track id, offset, playing, when
        # the player's own queue, shown when it isn't one tamp handed it (you started it on the phone)
        self.on_queue: Callable[[Queue], None] = lambda _queue: None
        self._own_pq = ""  # the play queue made from tamp's queue: its tracks are already known
        self._pq_seen: tuple[str, int] = ("", -1)
        # after load(): the play queue the player had, and until when to wait for it to move on
        self._handoff: tuple[str, float] | None = None
        self._loads = 0  # counts load() calls: a queue fetched across one is stale
        self._handed: frozenset[str] = frozenset()  # track ids in the window tamp last handed it
        self._finder = QueueFinder(self._quick)  # for a player that can't say which queue it's on
        self._finding: asyncio.Task | None = None
        self._volume_set_at: float | None = None
        self._tasks = TaskSet(lambda message: self.on_error(message))

    @property
    def controllable(self) -> bool:
        return self.companion is not None

    @property
    def volume_known(self) -> bool:
        """Nothing says how loud a player on another network is, except tamp having just set it.
        A step from a guess could blast. (True where it can't be set: there's nothing to ask.)"""
        if not isinstance(self.companion, Relay) or not self.companion.takes_details:
            return True
        at = self._volume_set_at
        return at is not None and time.monotonic() - at < self.VOLUME_KNOWN_S

    @property
    def _name_only(self) -> bool:
        """A player that gets no more of a command than its name: see Relay."""
        return isinstance(self.companion, Relay) and not self.companion.takes_details

    def _require(self):
        if self.companion is None:
            raise ReadOnly(
                f"{self.device.name} isn't reachable for remote control (same Wi-Fi? Plexamp's "
                "Remote Control setting on?): showing what it plays"
            )
        return self.companion

    async def start(self) -> None:
        self._poller = asyncio.create_task(self._poll())

    async def _poll(self) -> None:
        while True:
            try:
                await self._poll_once()
                self._failures = 0
            except Exception as e:  # a flaky network shouldn't take the UI down; try again
                self._failures += 1
                if self._failures == self.FAILURES_BEFORE_SAYING:  # not a blip: say so, once
                    self.on_error(f"can't follow this player: {describe(e)} (still trying)")
            await asyncio.sleep(self.POLL_S)

    async def _poll_once(self, now: float | None = None) -> None:
        """One look at the player. Network calls run in threads; every decision about what to
        show is made here, on the event loop, so it can't race load()."""
        now = time.monotonic() if now is None else now
        timeline = await asyncio.to_thread(self._timeline)
        if timeline is not None:
            self.play_queue_id = timeline.play_queue_id or self.play_queue_id
            await self._follow_queue(timeline.play_queue_id, timeline.play_queue_version, timeline.rating_key)
            key = timeline.rating_key
            track = await asyncio.to_thread(self._track, key) if key else None
            state = self._playback(track, timeline.time_ms, timeline.state == "playing", now, timeline.volume)
        else:
            item, player = await asyncio.to_thread(self._session)
            state = self._from_session(item, player, now)
            if state.track and (self._finding is None or self._finding.done()):
                self._finding = asyncio.create_task(self._find_queue(state.track.id, now))
        self.state = state
        self.on_change(state)

    def _timeline(self) -> Timeline | None:
        if self.companion is None:
            return None
        try:
            return self.companion.timeline()
        except Exception:
            return None  # gone quiet (asleep, off the Wi-Fi): fall back to the server

    async def _follow_queue(self, pq_id: str, version: int, rating_key: str) -> None:
        """Pick up the player's play queue when it's someone else's: one started on the phone, or
        changed there."""
        if not self._wants_queue(pq_id, version, rating_key):
            return
        loads = self._loads
        queue = await asyncio.to_thread(self._fetch_queue, pq_id)
        if queue is None or loads != self._loads or self._handoff is not None:
            return  # tamp handed it a queue meanwhile: this one is on its way out
        self.queue = queue
        self.on_queue(queue)

    async def _find_queue(self, rating_key: str, now: float) -> None:
        """The player can't be asked for its queue: find it on the server. On the side, because
        a search takes a second or more and what's playing shouldn't wait for it."""
        handing_over = self._handoff is not None and time.monotonic() < self._handoff[1]
        if handing_over and rating_key not in self._handed:
            return  # still on what it played before tamp handed it a queue
        loads = self._loads
        try:
            head = await asyncio.to_thread(self._finder.locate, rating_key, now)
        except Exception:  # a server that won't say: what's playing still shows
            head = None
        if loads != self._loads:
            return
        self.play_queue_id = head.id if head else ""  # "" while unsure: nothing's added to a guess
        if head is None:
            return
        try:
            await self._follow_queue(head.id, head.version, rating_key)
        except Exception:
            self._pq_seen = ("", -1)  # fetch it again next time

    def _wants_queue(self, pq_id: str, version: int, rating_key: str) -> bool:
        if not pq_id:
            return False
        seen, self._pq_seen = self._pq_seen, (pq_id, version)
        if self._handoff is not None:
            before, until = self._handoff
            if pq_id != before:  # it moved to the queue tamp handed it
                self._own_pq, self._handoff = pq_id, None
                return False
            if time.monotonic() < until:
                return False  # still on its old queue: the hand-off hasn't landed yet
            self._handoff, seen = None, ("", -1)  # it never moved: follow what it really plays
        if pq_id == self._own_pq:
            return False
        playing_is_known = any(t.id == rating_key for t in self.queue.tracks)
        return (pq_id, version) != seen or not playing_is_known

    def _fetch_queue(self, pq_id: str) -> Queue | None:
        try:
            items, at = playqueues.contents(self._quick, pq_id, REMOTE_WINDOW // 2)
        except Exception:
            return None
        current = sum(getattr(item, "type", "") == "track" for item in items[:at])
        tracks = tuple(
            self.library.track_from(item) for item in items if getattr(item, "type", "") == "track"
        )
        self._tracks.update((t.id, t) for t in tracks)
        return Queue(tracks=tracks, current=current if tracks else -1, source=self.device.name)

    def _track(self, rating_key: str) -> Track:
        if rating_key not in self._tracks:
            self._tracks[rating_key] = self.library.track(rating_key)
        return self._tracks[rating_key]

    def _session(self):
        for item in self._quick.sessions():
            player = getattr(item, "player", None)
            if player is not None and player.machineIdentifier == self.device.id and item.type == "track":
                return item, player
        return None, None

    def _from_session(self, item, player, now: float) -> Playback:
        """What the server's session list says it plays (no network: the item has it all)."""
        if item is None:
            self._seen = None
            return Playback(volume=self.state.volume)
        track = self.library.track_from(item)
        return self._playback(
            track, int(item.viewOffset or 0), (player.state or "") == "playing", now, self.state.volume
        )

    def _playback(self, track: Track | None, offset: int, playing: bool, now: float, volume: int) -> Playback:
        if track is None:
            return Playback(volume=volume)
        if self._seen is None or self._seen[:3] != (track.id, offset, playing):
            self._seen = (track.id, offset, playing, now)  # a new report: restart the clock
        position = offset + (int((now - self._seen[3]) * 1000) if playing else 0)
        position = min(position, track.duration_ms or position)
        index = next((i for i, t in enumerate(self.queue.tracks) if t.id == track.id), -1)
        return Playback(
            track=track,
            position_ms=position,
            duration_ms=track.duration_ms,
            paused=not playing,
            volume=volume,
            index=index,
        )

    async def load(self, queue: Queue) -> None:
        """Hand the player a window of tracks around the current one; it builds the queue."""
        companion = self._require()
        self.queue = queue
        if queue.track is None:
            await self.stop()
            return
        if self._name_only:
            window = [t.id for t in queue.tracks[queue.current :][:REMOTE_WINDOW]]
            await self._skip_to(lambda pq_id: playqueues.replace_rest(self.server, pq_id, window))
            return
        self._loads += 1
        before = self._pq_seen[0]
        if not before:  # not polled yet: learn which queue it has, so that one isn't taken for ours
            timeline = await asyncio.to_thread(self._timeline)
            before = timeline.play_queue_id if timeline else ""
        self._handoff = (before, time.monotonic() + self.HANDOFF_S)
        start = max(0, queue.current - REMOTE_WINDOW // 4)
        window = [t.id for t in queue.tracks[start : start + REMOTE_WINDOW]]
        self._handed = frozenset(window)
        try:
            await asyncio.to_thread(companion.play_queue, self.server, window, queue.track.id)
        except Exception:
            self._handoff = None  # it kept its own queue: go on following that
            raise

    async def _skip_to(self, arrange: Callable[[str], None]) -> None:
        """Get a player that can't be told which track to the one `arrange` puts next in its
        queue on the server: it reloads the queue, then skips."""
        companion, pq_id = self._require(), self.play_queue_id
        if not pq_id and self.state.track is None:
            raise ReadOnly("from another network, tamp needs it playing: start any song on it first")
        if not pq_id:
            raise ReadOnly(QUEUE_UNKNOWN)
        self._loads += 1
        loads = self._loads

        def prepare() -> None:
            companion.refresh_play_queue(pq_id)  # not connected? then this fails, and nothing's changed
            arrange(pq_id)
            companion.refresh_play_queue(pq_id)

        await asyncio.to_thread(prepare)
        self._tasks.spawn(self._skip_once_reloaded(loads))

    async def _skip_once_reloaded(self, loads: int) -> None:
        await asyncio.sleep(self.RELOAD_S)
        if loads == self._loads:  # else something else was picked meanwhile: that one skips
            await self.skip(1)

    async def queue_changed(self, queue: Queue) -> None:
        """Only additions (add) and jumps (jump) reach a remote player; the Player refuses
        other edits there, so there's nothing to send."""
        self.queue = queue

    async def jump(self, queue: Queue) -> None:
        """Play queue.track from the queue the player already has (skipTo), keeping that queue
        whole: a playlist stays long, a station keeps going."""
        companion = self._require()
        if queue.track is None:
            return
        if self._name_only:
            await self._skip_to(lambda pq_id: self._bring_up(pq_id, queue))
            self.queue = queue
            return
        if isinstance(companion, Relay) and not self.play_queue_id:
            # its queue isn't found (yet): skip within what tamp handed it
            if queue.track.id not in self._handed:
                await self.load(queue)
                return
            await asyncio.to_thread(companion.skip_to, queue.track.id)
            self.queue = queue
            return
        ours = bool(self._own_pq) and self.play_queue_id == self._own_pq
        if not self.play_queue_id or (ours and queue.track.id not in self._handed):
            await self.load(queue)  # nothing there, or past tamp's own window: hand over a new one
            return
        await asyncio.to_thread(companion.skip_to, queue.track.id)
        self.queue = queue

    def _bring_up(self, pq_id: str, queue: Queue) -> None:
        """Make queue.track the next one in the player's queue."""
        assert queue.track is not None
        items, at = playqueues.contents(self.server, pq_id, REMOTE_WINDOW // 2)
        there = [i for i, item in enumerate(items) if i != at and str(item.ratingKey) == queue.track.id]
        if not there:
            playqueues.add(self.server, pq_id, [queue.track.id], play_next=True)
            return
        meant = at + queue.current - self.queue.current  # the same track can be in it twice
        index = min(there, key=lambda i: abs(i - meant))
        if index != at + 1:
            playqueues.move_up(self.server, pq_id, items[index].playQueueItemID, items[at].playQueueItemID)

    async def add(self, queue: Queue, tracks: list[Track], play_next: bool) -> None:
        """Add tracks to the player's play queue on the server, at the front or the end of its
        Up Next, as the Player did to `queue`; nothing restarts. Each track is added as itself,
        so one already in the queue is added again. Read with own=0: never taken over."""
        companion = self._require()
        pq_id = self.play_queue_id
        if isinstance(companion, Relay) and not pq_id:
            raise ReadOnly(QUEUE_UNKNOWN)
        if not pq_id:
            raise ReadOnly(f"{self.device.name} has nothing queued to add to: play something first")

        def push() -> None:
            playqueues.add(self.server, pq_id, [t.id for t in tracks], play_next)
            companion.refresh_play_queue(pq_id)

        await asyncio.to_thread(push)
        self.queue = queue

    async def skip(self, step: int) -> None:
        await asyncio.to_thread(self._require().command, "skipNext" if step > 0 else "skipPrevious")

    async def toggle(self) -> None:
        await asyncio.to_thread(self._require().command, "play" if self.state.paused else "pause")

    async def seek(self, position_ms: int) -> None:
        await asyncio.to_thread(self._require().seek, max(0, position_ms))

    async def set_volume(self, volume: int) -> None:
        companion = self._require()
        volume = max(0, min(100, volume))
        await asyncio.to_thread(companion.set_parameters, volume=volume)
        self._volume_set_at = time.monotonic()
        self.state = replace(self.state, volume=volume)
        self.on_change(self.state)  # the next step starts from here, not from the last poll

    async def set_repeat(self, mode: str) -> None:
        if self.companion is not None:
            await asyncio.to_thread(
                self.companion.set_parameters, repeat={"off": 0, "one": 1, "all": 2}[mode]
            )

    async def stop(self) -> None:
        if self.companion is not None:
            await asyncio.to_thread(self.companion.command, "stop")

    async def close(self) -> None:
        self._tasks.cancel_all()
        if self._finding:
            self._finding.cancel()
        if self._poller:
            self._poller.cancel()
