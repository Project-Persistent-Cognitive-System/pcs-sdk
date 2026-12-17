"""PCS process plugin API v2. Package Python 3.10+ entries with pack --sdk.

Use async hooks and check the grant before every effect. Never run blocking code
on the event loop. Raw IPC, connection credentials and request IDs stay here.
"""

import asyncio
from collections import deque
from itertools import islice
from dataclasses import dataclass
import json
import os
import sys
import time

from pcs_wire import CONTROL_MAX, DATA_MAX, decode, frame


def _json(value, limit):
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(raw) > limit:
        raise ValueError("oversized JSON value")
    return raw


def image(media_type: str, data: bytes) -> dict:
    """Pass an image to observe. Protobuf carries binary data directly."""
    if not media_type.startswith("image/") or not data or len(data) > DATA_MAX:
        raise ValueError("invalid or oversized image")
    return {"mime": media_type, "data": data}


@dataclass(frozen=True)
class ContextView:
    """A task-scoped, host-selected projection. Empty fields convey no authority."""
    version: int = 0
    intent: str = ""
    style: str = ""
    mood: str = ""
    goals: tuple[str, ...] = ()
    memories: tuple[str, ...] = ()
    decisions: tuple[str, ...] = ()

    @classmethod
    def _from(cls, fields):
        if not fields:
            return cls()
        return cls(fields["version"], fields["intent"], fields["style"], fields["mood"],
                   tuple(fields["goals"]), tuple(fields["memories"]), tuple(fields["decisions"]))


class Context:
    """Instance-scoped metadata. Storage opens at activate, observations at start."""

    def __init__(self, activation, control, data):
        self.id = activation["id"]
        self.instance = activation["instance"]
        self.version = activation["version"]
        self.generation = data.generation
        self.arena = activation["arena"]
        self.offline = activation["offline"]
        self.settings = json.loads(activation["settings_json"])
        self.actions = frozenset(activation["actions"])
        self.can_observe = activation["observe"]
        self.storage = activation["storage"]
        self._control = control
        self._data = data
        self._phase = "activating"
        self._next = 0
        self._pending = {}

    async def _request(self, op, **fields):
        allowed = (self.can_observe and self._phase == "started" if op == "observe"
                   else self.storage and self._phase in ("activating", "activated", "started"))
        if not allowed:
            raise PermissionError("inactive or service not granted")
        if len(self._pending) >= 8:
            raise RuntimeError("too many pending host requests")
        self._next += 1
        key = self._next
        reply = self._pending[key] = asyncio.get_running_loop().create_future()
        try:
            self._data.send(op, id=key, **fields)
            response = await asyncio.wait_for(reply, 10)
            if not response["ok"]:
                raise RuntimeError(response["error"])
            return json.loads(response["value_json"])
        finally:
            del self._pending[key]

    async def observe(self, content: str, attachments=()) -> int:
        """Return the routed sequence. This does not imply attention or a response."""
        images = tuple(islice(attachments, 5))
        if (len(images) > 4 or len(content.encode("utf-8")) > 16384 or
                sum(len(item["data"]) for item in images) > DATA_MAX):
            raise ValueError("oversized observation")
        return await self._request("observe", content=content, attachments=images)

    async def load(self) -> dict:
        """Return {revision, value} for this instance's private snapshot."""
        return await self._request("load")

    async def save(self, expected: int, value) -> dict:
        """Compare-and-swap the snapshot. None clears it while advancing revision."""
        return await self._request("save", expected=expected, value_json=_json(value, 262144))


class Task:
    """One invocation. Inspect view after a boundary and check before each effect."""

    def __init__(self, ctx, request):
        self._ctx = ctx
        self.id = request["task"]
        self.action = request["action"]
        self.args = json.loads(request["args_json"])
        self.continuous = request["continuous"]
        self.revision = request["revision"]
        self.committed = 0
        self.view = ContextView._from(request.get("context"))
        self.instruction = self.view.intent
        self.phase = "running"
        self._next_view = None
        self._waiting = self._timer = self._refresh = None
        self._seq = 0
        self._prefix = {False: 0, True: 0}
        self._deadline(request["expires_ms"])

    def _deadline(self, expires_ms):
        # Convert once, so a later wall-clock correction cannot extend the grant.
        ttl = min(10, expires_ms / 1000 - time.time())
        self._expires = time.monotonic() + ttl

    def _revoke(self):
        self.phase = "cancelled"
        for timer in (self._timer, self._refresh):
            if timer:
                timer.cancel()

    def _arm(self, worker):
        loop = asyncio.get_running_loop()
        ttl = self._expires - time.monotonic()
        for timer in (self._timer, self._refresh):
            if timer:
                timer.cancel()
        self._timer = loop.call_later(max(0, ttl), worker.cancel)
        if self.continuous and self.phase == "running" and ttl > 0.1:
            self._refresh = loop.call_later(ttl / 2, self._renew)

    def _renew(self):
        if self.phase == "running" and not self._waiting and time.monotonic() < self._expires:
            try:
                self._ctx._control.send("renew", task=self.id, revision=self.revision)
            except BufferError:
                # The old deadline still expires. No unsent request can grant time.
                pass

    def check(self):
        if (self.phase != "running" or self._waiting or time.monotonic() >= self._expires
                or self._ctx._control.reader.at_eof() or self._ctx._data.reader.at_eof()):
            raise PermissionError("no live execution grant")

    async def observe(self, content: str, *, uncertainty=False) -> int:
        """Submit a low-trust observation associated with this activity."""
        self.check()
        if not self.continuous or len(content.encode("utf-8")) > 16384:
            raise ValueError("expected a bounded observation for an active session")
        return await self._ctx._request("observe", task=self.id, content=content,
                                       uncertainty=uncertainty)

    def report(self, start: int, end: int, text: str, *, executed: bool, estimated=False):
        """Record local evidence. No report can certify reception or goal completion."""
        self.check()
        if (not self.continuous or not 0 <= start < end or type(executed) is not bool
                or len(text.encode("utf-8")) > 4096 or start != self._prefix[executed]):
            raise ValueError("invalid evidence")
        self._ctx._data.send("report", task=self.id, revision=self.revision, seq=self._seq + 1,
                             start=start, end=end, text=text, evidence=2 if executed else 1,
                             estimated=estimated)
        self._seq += 1
        self._prefix[executed] = end

    def usage(self, units: int):
        """Report self-declared use, separate from host accounting."""
        self.check()
        self._ctx._data.send("usage", task=self.id, units=units)

    async def boundary(self, committed: int, blocked: bool = False) -> str:
        """Accept a revision at a natural boundary. Yielding allows only a final receipt."""
        if (not self.continuous or self._waiting or self.phase not in ("running", "blocked")
                or type(committed) is not int or not self.committed <= committed < 2**64
                or type(blocked) is not bool or time.monotonic() >= self._expires):
            raise PermissionError("invalid or expired boundary")
        self._waiting = asyncio.get_running_loop().create_future()
        self.committed = committed
        self.phase = "waiting"
        try:
            self._ctx._control.send("boundary", task=self.id, revision=self.revision,
                                    committed=committed, blocked=blocked)
            await self._waiting
            return self.phase
        finally:
            self._waiting = None

    def _project(self, revision, view):
        if view.version <= self.view.version:
            return
        if revision == self.revision:
            self.view = view
        elif revision == self.revision + 1 and (
                self._next_view is None or view.version > self._next_view.version):
            self._next_view = view

    def _grant(self, grant, worker):
        if self.phase in ("cancelled", "yielding") or time.monotonic() >= self._expires:
            return
        if grant["renewal"]:
            if (grant["revision"] == self.revision and self.phase == "running"
                    and grant["phase"] == 1 and not self._waiting):
                self._deadline(grant["expires_ms"])
                self._arm(worker)
            return
        if (self._waiting is None or self._waiting.done() or self.phase != "waiting"
                or grant["revision"] not in (self.revision, self.revision + 1)
                or grant["phase"] not in (1, 2, 3)):
            raise ValueError("unexpected grant")
        if grant["revision"] != self.revision:
            self.revision = grant["revision"]
            self.view = self._next_view or ContextView(intent=grant["instruction"])
            self._next_view = None
        self.instruction = grant["instruction"]
        self.phase = ("", "running", "blocked", "yielding")[grant["phase"]]
        self._deadline(grant["expires_ms"])
        self._arm(worker)
        self._waiting.set_result(None)


class Plugin:
    async def activate(self, ctx: Context):
        """Initialize within 8 seconds. Only granted snapshot access is available here."""

    async def sense(self, ctx: Context):
        """Optional sensor loop. Runs after start, only with observe permission."""

    async def execute(self, ctx: Context, task: Task):
        """Return a JSON value. Exceptions become failed results without a traceback."""
        raise NotImplementedError

    async def stop(self):
        """Release resources after cancellation, including partial initialization."""

    def run(self):
        """Run a single generation. The bootstrap credential never reaches a hook."""
        try:
            raw = sys.stdin.buffer.readline(8193)
            if len(raw) > 8192 or not raw.endswith(b"\n"):
                raise ValueError("invalid bootstrap")
            asyncio.run(_Session(self).serve(json.loads(raw)))
        except Exception:
            raise SystemExit("PCS plugin session failed") from None


class _Channel:
    """Separate bounded read and write loops for each lane."""

    def __init__(self, generation, reader, writer, limit):
        self.generation = generation
        self.reader, self.writer, self.limit = reader, writer, limit
        self.out = asyncio.Queue(16)
        self.queued = 0

    @classmethod
    async def connect(cls, bootstrap, control):
        address = bootstrap["control" if control else "data"]
        limit = CONTROL_MAX if control else DATA_MAX
        if os.name == "nt":
            loop = asyncio.get_running_loop()
            reader = asyncio.StreamReader(limit)
            protocol = asyncio.StreamReaderProtocol(reader)
            transport, _ = await loop.create_pipe_connection(lambda: protocol, address)
            writer = asyncio.StreamWriter(transport, protocol, reader, loop)
        else:
            reader, writer = await asyncio.open_unix_connection(address, limit=limit)
        channel = cls(bootstrap["generation"], reader, writer, limit)
        channel.send("hello", api=2, token=bootstrap["token"], control=control)
        return channel

    def send(self, op, **fields):
        packet = frame(self.limit, self.generation, op, **fields)
        if self.out.full() or self.queued + len(packet) > self.limit * 2 + 8:
            raise BufferError("PCS channel at capacity")
        self.out.put_nowait(packet)
        self.queued += len(packet)

    async def write(self):
        while True:
            packet = await self.out.get()
            self.writer.write(packet)
            await asyncio.wait_for(self.writer.drain(), 10)
            self.queued -= len(packet)

    async def read(self, dispatch):
        while True:
            length = int.from_bytes(await self.reader.readexactly(4), "big")
            if not 0 < length <= self.limit:
                raise ValueError("invalid frame length")
            dispatch(*decode(self.generation, await self.reader.readexactly(length)))
            # readexactly() can return without suspension for a buffered frame.
            await asyncio.sleep(0)


class _Session:
    def __init__(self, plugin):
        self.plugin = plugin
        self.ctx = self.task = self.worker = self.pending = None
        self.jobs = set()
        self.revoked = deque(maxlen=32)

    def _spawn(self, coro):
        job = asyncio.create_task(coro)
        self.jobs.add(job)
        job.add_done_callback(self._done)
        return job

    def _done(self, job):
        self.jobs.discard(job)
        if not job.cancelled() and job.exception() is not None and not self.closed.done():
            self.closed.set_exception(job.exception())

    async def _activate(self):
        await asyncio.wait_for(self.plugin.activate(self.ctx), 8)
        self.ctx._phase = "activated"
        self.control.send("activated")

    async def _execute(self):
        self.task.check()
        return await self.plugin.execute(self.ctx, self.task)

    def _finish(self, worker):
        task = self.task
        self.worker = self.task = None
        try:
            try:
                value = worker.result()
                if task.phase != "yielding":
                    task.check()
                raw, ok = _json(value, 65536), True
            except (Exception, asyncio.CancelledError):
                raw, ok = b"null", False
            if not self.closed.done():
                self.data.send("result", task=task.id, ok=ok, value_json=raw, revision=task.revision)
        except Exception as error:
            if not self.closed.done():
                self.closed.set_exception(error)
        finally:
            task._revoke()

    def _on_control(self, op, fields):
        if self.closed.done():
            return
        if op == "stop":
            self.closed.set_result(None)
        elif self.ctx is None:
            if op != "activate":
                raise ValueError("expected activation")
            self.ctx = Context(fields, self.control, self.data)
            self._spawn(self._activate())
        elif op == "start" and self.ctx._phase == "activated":
            self.ctx._phase = "started"
            if self.ctx.can_observe:
                self._spawn(self.plugin.sense(self.ctx))
            if self.pending:
                self._on_data("execute", self.pending)
                self.pending = None
        elif op == "revoke":
            self.revoked.append(fields["task"])
            if self.task and self.task.id == fields["task"]:
                self.task._revoke()
                self.worker.cancel()
        elif op == "grant":
            if self.task and self.task.id == fields["task"]:
                self.task._grant(fields, self.worker)
        else:
            raise ValueError("unexpected control frame")

    def _on_data(self, op, fields):
        if self.closed.done():
            return
        if not self.ctx:
            raise ValueError("data before activation")
        if op == "reply":
            reply = self.ctx._pending.get(fields["id"])
            if reply is not None and not reply.done():
                reply.set_result(fields)
        elif op == "project":
            if self.task and self.task.id == fields["task"]:
                self.task._project(fields["revision"], ContextView._from(fields["context"]))
        elif op == "execute" and self.ctx._phase == "activated" and self.pending is None:
            self.pending = fields  # Do not run while Start is still in flight.
        elif (op == "execute" and self.ctx._phase == "started" and self.task is None
              and fields["action"] in self.ctx.actions and fields["task"]
              and fields["revision"] == int(fields["continuous"])):
            self.task = Task(self.ctx, fields)
            if self.task.id in self.revoked:
                self.task._revoke()
            self.worker = asyncio.create_task(self._execute())
            self.worker.add_done_callback(self._finish)
            self.task._arm(self.worker)
        else:
            raise ValueError("unexpected data frame")

    async def serve(self, bootstrap):
        if (len(bootstrap["token"]) < 32 or bootstrap["control"] == bootstrap["data"]
                or not bootstrap["generation"]):
            raise ValueError("invalid bootstrap")
        self.closed = asyncio.get_running_loop().create_future()
        self.control = await asyncio.wait_for(_Channel.connect(bootstrap, True), 5)
        try:
            self.data = await asyncio.wait_for(_Channel.connect(bootstrap, False), 5)
            for channel, dispatch in [(self.control, self._on_control), (self.data, self._on_data)]:
                self._spawn(channel.read(dispatch))
                self._spawn(channel.write())
            await self.closed
        finally:
            self.control.writer.close()
            if hasattr(self, "data"):
                self.data.writer.close()
            if self.ctx:
                self.ctx._phase = "closed"
            if self.task:
                self.task._revoke()
                self.jobs.add(self.worker)
            for job in self.jobs:
                job.cancel()
            await asyncio.gather(*self.jobs, return_exceptions=True)
            if self.ctx:
                await self.plugin.stop()
