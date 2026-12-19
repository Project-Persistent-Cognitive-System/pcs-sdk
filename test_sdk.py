"""Cross-language contract tests using real, independent local stream pairs."""

import asyncio
import base64
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import pcs_plugin
import pcs_wire as wire
from smoke import process_table


EXAMPLES = Path(__file__).resolve().parent / "examples"


def expires(ttl=10000):
    return time.time_ns() // 1_000_000 + ttl


class Peer:
    def __init__(self, case, name):
        self.case, self.name = case, name
        self.action = "run" if name == "pulse" else "read"
        self.generation, self.token = str(uuid4()), uuid4().hex
        self.streams = {}
        self.root = Path(case.enterContext(tempfile.TemporaryDirectory())).resolve()

    async def listen(self, lane):
        loop = asyncio.get_running_loop()
        if os.name == "nt":
            path = r"\\.\pipe\pcs-tests-" + uuid4().hex
            server, = await loop.start_serving_pipe(
                lambda: asyncio.StreamReaderProtocol(
                    asyncio.StreamReader(), client_connected_cb=self.connected[lane].set_result
                ), path)
        else:
            path = str(self.root / lane)
            server = await asyncio.start_unix_server(self.connected[lane].set_result, path=path)
        self.case.addCleanup(server.close)
        return path

    async def launch(self, source=None, *, allowed=()):
        python = self.name != "pulse"
        ext = ".py" if python else ".mjs"
        entry = EXAMPLES / (self.name + ext)
        if source:
            entry = self.root / ("test" + ext)
            entry.write_text(source, encoding="utf-8")
        package = self.root / "example.pcsp"
        pcs_plugin.run(["pack", str(EXAMPLES / (self.name + ".json")), str(entry), str(package)]
                       + ["--sdk"])
        payload = self.root / ("入口" + ext)
        payload.write_bytes(base64.b64decode(json.loads(package.read_bytes())["payload"]))
        exe = ([sys.executable, "-I", "-B", "-u", "-X", "utf8"] if python else
               [shutil.which("node"), "--permission", "--disable-warning=ExperimentalWarning", "--allow-net", f"--allow-fs-read={payload}"])
        exe.extend(f"--allow-fs-read={path}" for path in allowed)
        self.connected = {lane: Connection() for lane in ("control", "data")}
        info = {"token": self.token, "generation": self.generation}
        for lane in self.connected:
            info[lane] = await self.listen(lane)
        pipe = asyncio.subprocess.PIPE
        self.child = await asyncio.create_subprocess_exec(*exe, payload, stdin=pipe, stdout=pipe, stderr=pipe)
        self.case.addAsyncCleanup(self.dispose)
        self.child.stdin.write(json.dumps(info).encode() + b"\n")
        self.child.stdin.close()
        for lane, connection in self.connected.items():
            self.streams[lane] = await asyncio.wait_for(connection.future, 5)
            raw = await self.receive(lane)
            expected = wire.encode(self.generation, "hello", api=2, token=self.token, control=lane == "control")
            self.case.assertEqual(raw, expected)
        return self

    async def dispose(self):
        for _, writer in self.streams.values():
            writer.close()
        if self.child.returncode is None:
            self.child.kill()
        await self.child.wait()

    def send(self, op, *, lane=None, **fields):
        lane = lane or ("data" if op in ("execute", "reply", "project", "port") else "control")
        self.streams[lane][1].write(wire.frame(wire.DATA_MAX, self.generation, op, **fields))

    async def receive(self, lane):
        reader = self.streams[lane][0]
        size = int.from_bytes(await asyncio.wait_for(reader.readexactly(4), 5), "big")
        self.case.assertTrue(0 < size <= (wire.CONTROL_MAX if lane == "control" else wire.DATA_MAX))
        return await asyncio.wait_for(reader.readexactly(size), 5)

    async def expect(self, op, **fields):
        lane = "control" if op in ("activated", "boundary", "renew") else "data"
        raw = await self.receive(lane)
        self.case.assertEqual(wire.decode(self.generation, raw),
                              wire.decode(self.generation, wire.encode(self.generation, op, **fields)))

    def hello(self, **overrides):
        settings_json = pcs_plugin.encode(overrides.pop("settings", {}))
        info = dict(id=self.name, instance="one", version="2.0.0", arena="public", offline=True,
                    storage=False, actions=[self.action], settings_json=settings_json, observe=False)
        self.send("activate", **(info | overrides))

    async def start(self, **options):
        self.hello(**options)
        await self.expect("activated")
        self.send("start")

    def execute(self, continuous=False, ttl=10000, *, task=None, context=None, **args):
        task = task or str(uuid4())
        self.send("execute", task=task, action=self.action, args_json=pcs_plugin.encode(args),
                  continuous=continuous, revision=int(continuous), expires_ms=expires(ttl),
                  context=context or {})
        return task

    def grant(self, task, *, revision=1, phase=1, instruction="", renewal=False):
        self.send("grant", task=task, revision=revision, phase=phase, instruction=instruction,
                  expires_ms=expires(), renewal=renewal)

    def reply(self, key, value, *, ok=True):
        self.send("reply", id=key, ok=ok, value_json=pcs_plugin.encode(value), error="" if ok else "secret")

    async def outcome(self, task, ok, value=None, revision=0):
        op, fields = wire.decode(self.generation, await self.receive("data"))
        self.case.assertEqual((op, fields["task"], fields["revision"], fields["ok"],
                               json.loads(fields["value_json"])), ("result", task, revision, ok, value))

    async def close(self, code=0, timeout=5):
        if code == 0:
            self.send("stop")
        actual = await asyncio.wait_for(self.child.wait(), timeout)
        self.case.assertEqual(actual, code, await self.child.stderr.read() if actual != code else "")
        self.case.assertEqual(await self.child.stdout.read(), b"")
        errors = await self.child.stderr.read()
        self.case.assertNotIn(self.token.encode(), errors)
        self.case.assertNotIn(b"secret", errors)
        if code == 0:
            self.case.assertEqual(errors, b"")


class Connection:
    def __init__(self):
        self.future = asyncio.get_running_loop().create_future()

    def set_result(self, reader, writer):
        self.future.set_result((reader, writer))


class ProcessAccounting(unittest.TestCase):
    @patch("smoke.sys.platform", "darwin")
    @patch("smoke.subprocess.run")
    def test_macos_requires_valid_pid_pairs_and_the_observer(self, run):
        valid = f"  0  0\n  {os.getpid()}   1\n".encode("ascii")
        run.return_value.stdout = valid
        self.assertEqual(process_table(), {0: 0, os.getpid(): 1})
        for snapshot in (b"", b"0 0\n", valid * 2, valid + b"2 x\n", valid + b"2 1 extra\n"):
            with self.subTest(snapshot=snapshot), self.assertRaises(AssertionError):
                run.return_value.stdout = snapshot
                process_table()


class Protocol(unittest.IsolatedAsyncioTestCase):
    def test_vectors_and_malformed_fields(self):
        wire_bytes = bytes.fromhex("0a0161120708021201741801")
        self.assertEqual(wire.encode("a", "hello", api=2, token="t", control=True), wire_bytes)
        for bad in (wire_bytes + b"\x20\x01", wire_bytes + b"\x0a\x01a", wire_bytes[:-1],
                    wire_bytes + b"\x32\x00", b"\x0a\x01a", b"\xff" * 12):
            with self.assertRaises(ValueError):
                wire.decode("a", bad)
        with self.assertRaises(ValueError):
            wire.encode("a", "observe", content="test", admin=True)
        with self.assertRaises(ValueError):
            wire.encode("a", "complete", prompt="test")

    async def test_counter_saves_before_activation_and_observes_only_after_start(self):
        for revision in (0, 5):
            peer = await Peer(self, "counter").launch()
            peer.hello(observe=True, storage=True, settings={"announce": True})
            await peer.expect("load", id=1)
            peer.reply(1, dict(revision=revision, value={"count": 9} if revision else None))
            count = 10 if revision else 1
            await peer.expect("save", id=2, expected=revision, value_json=pcs_plugin.encode({"count": count}))
            peer.reply(2, dict(revision=revision + 1, value={"count": count}))
            await peer.expect("activated")
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(peer.receive("data"), 0.1)
            peer.send("start")
            if not revision:
                await peer.expect("observe", id=3, content="本地计数器已首次初始化。")
                peer.reply(3, 13)
            await peer.outcome(peer.execute(), True, {"count": count, "persistent": True})
            await peer.close()

    async def test_only_sensor_without_an_action(self):
        peer = await Peer(self, "sensor").launch()
        self.assertEqual((await asyncio.to_thread(process_table)).get(peer.child.pid), os.getpid())
        await peer.start(actions=[], observe=True, settings={"announce": True})
        await peer.expect("observe", id=1, content="模拟传感器已就绪。")
        peer.reply(1, 1)
        await peer.close()
        self.assertNotIn(peer.child.pid, await asyncio.to_thread(process_table))

    async def test_initialization_error_and_early_start(self):
        for mode in ["denied", "early"]:
            peer = await Peer(self, "counter").launch()
            peer.hello(storage=True)
            await peer.expect("load", id=1)
            if mode == "denied":
                peer.reply(1, None, ok=False)
            else:
                peer.send("start")
            await peer.close(1)

    async def test_stalled_initialization_and_closed_pipe(self):
        peer = await Peer(self, "counter").launch("""
import asyncio
from pcs_sdk import Plugin
class Probe(Plugin):
    async def activate(self, ctx):
        await asyncio.sleep(60)
Probe().run()
""")
        peer.hello()
        await peer.close(1, timeout=10)
        for name in ("counter", "pulse"):
            peer = await Peer(self, name).launch()
            await peer.start()
            peer.streams["data"][1].close()
            await peer.close(1)

    async def test_no_execution_before_start_or_without_grant(self):
        for name in ("counter", "pulse"):
            peer = await Peer(self, name).launch()
            peer.hello()
            await peer.expect("activated")
            task = peer.execute(continuous=name == "pulse")
            for lane in ("control", "data"):
                with self.assertRaises(TimeoutError):
                    await asyncio.wait_for(peer.receive(lane), 0.15)
            peer.send("start")
            if name == "counter":
                await peer.outcome(task, True, {"count": 1, "persistent": False})
            else:
                await peer.expect("boundary", task=task, revision=1, committed=10)
            await peer.close()
            peer = await Peer(self, name).launch()
            await peer.start(actions=[])
            peer.execute(continuous=name == "pulse")
            await peer.close(1)

    async def test_no_early_observation_and_failed_action_is_local(self):
        peer = await Peer(self, "counter").launch("""
from pcs_sdk import Plugin
class Probe(Plugin):
    async def activate(self, ctx):
        try:
            await ctx.observe("too soon")
        except PermissionError:
            return
        raise RuntimeError("accepted before start")
    async def execute(self, ctx, task):
        if task.args:
            return "x" * (64 * 1024)
        try:
            await ctx.load()
        except PermissionError:
            return "denied"
Probe().run()
""")
        await peer.start(observe=True)
        await peer.outcome(peer.execute(large=True), False)
        await peer.outcome(peer.execute(), True, "denied")
        await peer.close()

    async def test_revoke_before_execute_does_not_issue_effects(self):
        for name in ("counter", "pulse"):
            peer = await Peer(self, name).launch()
            await peer.start()
            task = str(uuid4())
            peer.send("revoke", task=task)
            await asyncio.sleep(0.03)
            peer.execute(True, task=task)
            await peer.outcome(task, False, revision=1)
            await peer.close()

    async def test_sdk_grants_revisions_and_cancellation(self):
        peer = await Peer(self, "counter").launch("""
from pcs_sdk import Plugin, image
class Probe(Plugin):
    async def execute(self, ctx, task):
        await ctx.observe("图像", [image("image/png", b"xyz")])
        if await task.boundary(1) == "blocked":
            try:
                task.check()
            except PermissionError:
                await task.boundary(1, blocked=True)
        if task.phase == "yielding":
            try:
                task.check()
            except PermissionError:
                return "only-receipt"
        task.check()
        return task.instruction
Probe().run()
""")
        await peer.start(observe=True)
        for i, mode in enumerate(["running", "cancel", "expire", "yielding"], 1):
            task = peer.execute(True, 250 if mode == "expire" else 10000)
            await peer.expect("observe", id=i, content="图像", attachments=[{"mime": "image/png", "data": b"xyz"}])
            peer.reply(i, 99)
            await peer.expect("boundary", task=task, revision=1, committed=1)
            if mode == "cancel":
                peer.send("revoke", task=task)
            elif mode != "expire":
                peer.grant(task, phase=2)
                await peer.expect("boundary", task=task, revision=1, committed=1, blocked=True)
                peer.grant(task, revision=2, phase=1 if mode == "running" else 3, instruction="新指令")
            value = {"running": "新指令", "yielding": "only-receipt"}.get(mode)
            await peer.outcome(task, value is not None, value, revision=2 if value else 1)
        await peer.close()

    async def test_renewal_projection_evidence_and_usage(self):
        peer = await Peer(self, "counter").launch("""
import asyncio
from pcs_sdk import Plugin
class Probe(Plugin):
    async def execute(self, ctx, task):
        await task.observe("background", uncertainty=True)
        await asyncio.sleep(0.6)
        task.check()
        task.report(0, 1, "a", executed=True)
        task.usage(3)
        return task.view.style
Probe().run()
""")
        await peer.start(observe=True)
        task = peer.execute(True, ttl=400, context={"version": 1, "style": "initial"})
        await peer.expect("observe", id=1, task=task, content="background", uncertainty=True)
        peer.reply(1, 1)
        await peer.expect("renew", task=task, revision=1)
        peer.grant(task, renewal=True)
        for version, style in [(2, "latest"), (1, "stale")]:
            peer.send("project", task=task, revision=1, context={"version": version, "style": style})
        await peer.expect("report", task=task, revision=1, seq=1, start=0, end=1, text="a", evidence=2)
        await peer.expect("usage", task=task, units=3)
        await peer.outcome(task, True, "latest", revision=1)
        await peer.close()

    async def test_node_snapshot_projection_renewal_and_handoff(self):
        peer = await Peer(self, "pulse").launch("""
import { serve } from "@pcs/plugin-sdk";
await serve({
  async activate(ctx) {
    const { revision, value } = await ctx.storage.load();
    await ctx.storage.compareExchange(revision, value + 1);
  },
  async execute(session) {
    const { ctx, task } = session;
    await ctx.observe("input", [{ mime: "image/png", data: Buffer.from("xyz") }]);
    const view = await session.changed(1);
    await session.observe(view.style, true);
    session.report({ start: 0, end: 8, text: "draft", evidence: "generated" });
    session.usage(5);
    if (await session.boundary(8) !== "blocked") throw Error("missing block");
    try { session.check(); return "wrongly active"; } catch {}
    if (await session.boundary(8, true) !== "yielding") throw Error("missing handoff");
    try { session.report({ start: 0, end: 9, text: "bad", evidence: "executed" }); return "overrun"; } catch {}
    session.report({ start: 0, end: 8, text: "prefix", evidence: "executed" });
    return { task, instruction: session.instruction, revision: session.revision };
  }
});
""")
        peer.hello(storage=True, observe=True)
        await peer.expect("load", id=1)
        peer.reply(1, {"revision": 4, "value": 10})
        await peer.expect("save", id=2, expected=4, value_json=b"11")
        peer.reply(2, {"revision": 5, "value": 11})
        await peer.expect("activated")
        peer.send("start")
        task = peer.execute(True, ttl=900, context={"version": 1, "style": "first"})
        await peer.expect("observe", id=3, content="input", attachments=[{"mime": "image/png", "data": b"xyz"}])
        peer.reply(3, 22)
        await peer.expect("renew", task=task, revision=1)
        peer.grant(task, renewal=True)
        peer.send("project", task=task, revision=1, context={"version": 2, "style": "second"})
        await peer.expect("observe", id=4, content="second", task=task, uncertainty=True)
        peer.reply(4, 23)
        await peer.expect("report", task=task, revision=1, seq=1, start=0, end=8, text="draft", evidence=1)
        await peer.expect("usage", task=task, units=5)
        await peer.expect("boundary", task=task, revision=1, committed=8)
        peer.grant(task, phase=2)
        await peer.expect("boundary", task=task, revision=1, committed=8, blocked=True)
        peer.grant(task, revision=2, phase=3, instruction="handoff")
        await peer.expect("report", task=task, revision=2, seq=2, start=0, end=8, text="prefix", evidence=2)
        await peer.outcome(task, True, {"task": task, "instruction": "handoff", "revision": 2}, revision=2)
        await peer.close()

    async def test_node_management_needs_no_sensor_and_cancel_can_overtake_poll(self):
        source = """
import {serve} from '@pcs/plugin-sdk';
let release;
await serve({
  sense() { throw Error("unexpected sensor activation"); },
  async port(ctx, {json}) {
    if (ctx.canObserve || ctx.actions.length || !ctx.ports.enabled("interaction.v1"))
      throw Error("incorrect permissions");
    if (json.op === "login") {
      try { await ctx.observe("forbidden"); return; } catch {}
      try { ctx.ports.send("endpoint.v1", {}); return; } catch {}
      return {json: {state: "waiting"}, data: new Uint8Array([1,2,3])};
    }
    if (json.op === "poll") await new Promise(resolve => { release = resolve; });
    if (json.op === "cancel") release();
    return {json: {state: "cancelled"}};
  }
});
"""
        peer = await Peer(self, "pulse").launch(source)
        await peer.start(features=["interaction.v1"], actions=[], observe=False)
        channel = "interaction.v1"
        peer.send("port", id=1, channel=channel, json=b'{"op":"login"}')
        await peer.expect("port", id=1, channel=channel, json=b'{"state":"waiting"}', data=b"\x01\x02\x03")
        peer.send("port", id=2, channel=channel, json=b'{"op":"poll"}')
        peer.send("port", id=3, channel=channel, json=b'{"op":"cancel"}')
        replies = [wire.decode(peer.generation, await peer.receive("data")) for _ in range(2)]
        self.assertCountEqual([r[1]["id"] for r in replies], [2, 3])
        for op, fields in replies:
            self.assertEqual((op, fields["channel"], fields["json"], fields["data"]),
                             ("port", channel, b'{"state":"cancelled"}', b""))
        await peer.close()

    async def test_node_port_grants_uint64_and_bidirectional_pcm(self):
        source = """
import {serve} from '@pcs/plugin-sdk';
await serve({
  activate(ctx) {
    if (ctx.native) throw Error("ambient extension access");
    try { ctx.ports.send("media.v1", {}); } catch { return; }
    throw Error("send before start");
  },
  port(ctx, {channel, id, json, data}) {
    try { ctx.ports.send("endpoint.v1", {}); return; } catch {}
    if (id) return {json: {echo: String(id)}, data};
    ctx.ports.send(channel, json, data);
    ctx.ports.send(channel, {consumed: json.seq});
  }
});
"""
        peer = await Peer(self, "pulse").launch(source)
        peer.hello(features=["interaction.v1", "media.v1"])
        await peer.expect("activated")
        key = 2**64 - 1
        peer.send("port", id=key, channel="interaction.v1", json=b"{}", data=b"\x00\xfe")
        await asyncio.sleep(0.03)
        peer.send("start")
        await peer.expect("port", id=key, channel="interaction.v1",
                          json=pcs_plugin.encode({"echo": str(key)}), data=b"\x00\xfe")
        pcm = bytes(range(128)) * 5  # 20 ms of 16 kHz mono PCM16
        for i in range(50):
            frame = dict(channel="media.v1", json=pcs_plugin.encode({"seq": i}), data=pcm)
            peer.send("port", **frame)
            await peer.expect("port", **frame)
            await peer.expect("port", channel="media.v1", json=pcs_plugin.encode({"consumed": i}))
        await peer.close()
        for channel, lane in [("media.v1", "control"), ("endpoint.v1", "data"), ("native.v1", "data")]:
            peer = await Peer(self, "pulse").launch(source)
            await peer.start(features=["media.v1"])
            peer.send("port", channel=channel, json=b"{}", lane=lane)
            await peer.close(1)

    async def test_node_native_root_requires_explicit_grant_and_contained_paths(self):
        peer = Peer(self, "pulse")
        runtime, private = peer.root / "runtime", peer.root / "private"
        runtime.mkdir()
        private.mkdir()
        (runtime / "probe.txt").write_bytes(b"marker")
        env = {"PCS_NATIVE_ROOT": str(runtime), "PCS_PRIVATE_ROOT": str(private)}
        with patch.dict(os.environ, env):
            await peer.launch("""
import { serve } from "@pcs/plugin-sdk";
await serve({
  execute({ctx}) {
    const native = ctx.native;
    if (!native.resolve("probe.txt").endsWith("probe.txt")) throw Error();
    for (const file of ["../private", "./probe.txt", native.root, "missing"]) {
      try { native.resolve(file); return false; } catch {}
    }
    try { native.load("probe.txt"); return false; } catch {}
    return true;
  }
});
""", allowed=(runtime, private))
        await peer.start(features=["native.v1"])
        await peer.outcome(peer.execute(), True, True)
        await peer.close()

    async def test_node_pulse_boundaries_stop_and_cancel(self):
        peer = await Peer(self, "pulse").launch()
        await peer.start()
        task = peer.execute(True, steps=2)
        for i in (10, 20):
            await peer.expect("boundary", task=task, revision=1, committed=i)
            peer.grant(task)
        await peer.outcome(task, True, {"simulated_ticks": 20}, revision=1)
        for mode in ("cancel", "yielding", "expire"):
            task = peer.execute(True, 50 if mode == "expire" else 10000)
            if mode != "expire":
                await peer.expect("boundary", task=task, revision=1, committed=10)
                if mode == "cancel":
                    peer.send("revoke", task=task)
                else:
                    peer.grant(task, revision=2, phase=3)
            # A Yielding grant still changes the revision before the callback
            # decides whether it can handle that instruction.
            await peer.outcome(task, False, revision=2 if mode == "yielding" else 1)
        peer.execute(True)
        await peer.close()

    async def test_wrong_channel_generation_and_bad_lengths_fail_closed(self):
        for name in ("counter", "pulse"):
            for payload in (b"\x00\x01\x00\x00", b"\x00\x00\x00\x01\xff",
                            wire.frame(16384, "wrong", "stop")):
                peer = await Peer(self, name).launch()
                peer.streams["control"][1].write(payload)
                await peer.close(1)
            peer = await Peer(self, name).launch()
            peer.send("stop", lane="data")
            await peer.close(1)


if __name__ == "__main__":
    unittest.main()
