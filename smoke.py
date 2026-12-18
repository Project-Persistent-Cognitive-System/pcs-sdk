"""Exercise two real plugin runtimes in one isolated, offline PCS process.

Run from a source checkout with Python 3.11+ and Node.js 26 on PATH:
    python -B dev/plugin-kit/smoke.py --binary <path-to-pcs-app>
Only the temporary instance's authenticated loopback endpoint is queried.
"""

import argparse
import base64
from contextlib import closing, contextmanager
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import tomllib
from uuid import UUID


KIT = Path(__file__).resolve().parent
EXAMPLES = KIT / "examples"
LOOPBACK = "127.0.0.1"
MARKER = "private-settings-" + secrets.token_hex(8)
ENV = {k: v for k, v in os.environ.items() if k.upper() in
       {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG", "LC_ALL"}}


def check(condition, reason):
    if not condition:
        raise AssertionError(reason)


def process_table():
    """Read PID and parent PID only. No command lines, credentials or shell helpers."""
    if sys.platform == "darwin":
        result = subprocess.run(["/bin/ps", "-A", "-o", "pid=", "-o", "ppid="],
                                stdin=subprocess.DEVNULL, capture_output=True, env={"LC_ALL": "C"},
                                check=True, timeout=3)
        table = {}
        for row in result.stdout.splitlines():
            fields = row.split()
            check(len(fields) == 2 and all(field.isdigit() for field in fields),
                  "invalid macOS PID/PPID row")
            pid, parent = map(int, fields)
            check(pid not in table, "duplicate macOS PID")
            table[pid] = parent
        check(os.getpid() in table, "current process missing from macOS process table")
        return table

    if os.name != "nt":
        table = {}
        for path in Path("/proc").glob("[0-9]*/stat"):
            try:
                table[int(path.parent.name)] = int(path.read_bytes().rsplit(b")", 1)[1].split()[1])
            except (ProcessLookupError, FileNotFoundError, PermissionError):
                pass
        check(table, "requires Windows, macOS or Linux procfs for child process accounting")
        return table

    import ctypes as c
    from ctypes import wintypes as w

    class Entry(c.Structure):
        _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD),
                    ("heap", c.c_size_t), ("module", w.DWORD), ("threads", w.DWORD),
                    ("parent", w.DWORD), ("priority", w.LONG), ("flags", w.DWORD),
                    ("exe", w.WCHAR * 260)]

    api = c.WinDLL("kernel32", use_last_error=True)
    api.CreateToolhelp32Snapshot.restype = w.HANDLE
    for step in (api.Process32FirstW, api.Process32NextW):
        step.argtypes = (w.HANDLE, c.POINTER(Entry))
    api.CloseHandle.argtypes = (w.HANDLE,)
    snapshot = api.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if snapshot == w.HANDLE(-1).value:
        raise c.WinError(c.get_last_error())
    try:
        table = {}
        entry = Entry(size=c.sizeof(Entry))
        step = api.Process32FirstW
        while step(snapshot, c.byref(entry)):
            table[entry.pid] = entry.parent
            step = api.Process32NextW
        if c.get_last_error() != 18:  # ERROR_NO_MORE_FILES
            raise c.WinError(c.get_last_error())
        return table
    finally:
        api.CloseHandle(snapshot)


def eventually(reason, probe, timeout=15):
    until = time.monotonic() + timeout
    while True:
        result = probe()
        if result is not None:
            return result
        check(time.monotonic() < until, "timeout: " + reason)
        time.sleep(0.05)


def prepare(config, port):
    templates = Path(os.environ.get("PCS_TEST_TEMPLATES", KIT.parent / "config")).resolve(strict=True)
    (config / "personas").mkdir(parents=True)
    for name in ("default.toml", "default_seeds.toml"):
        shutil.copyfile(templates / "bootstrap/personas" / name, config / "personas" / name)
    models = (templates / "models.toml").read_text(encoding="utf-8")
    check(not any(p.get("api_key") or p.get("extra_headers")
                  for p in tomllib.loads(models)["providers"]), "expected credential-free templates")
    (config / "models.toml").write_text(models, encoding="utf-8")
    runtime = (templates / "runtime.toml").read_text(encoding="utf-8")
    runtime = runtime.replace("127.0.0.1:8787", f"{LOOPBACK}:{port}")
    parsed = tomllib.loads(runtime)
    control = parsed["control_plane"]
    check(parsed["sqlite_path"] == "./data/pcs_memory.sqlite3"
          and control["bind_addr"] == f"{LOOPBACK}:{port}"
          and control["auth_token_env"] == "PCS_CONTROL_TOKEN"
          and not control["allow_unauthenticated_local_control"], "unexpected runtime template")
    (config / "runtime.toml").write_text(runtime, encoding="utf-8")


class Instance:
    def __init__(self, root):
        self.root = root
        self.config = root / "config"
        self.desired = self.config / "extensions.json"
        self.status = self.config / "extensions.status.json"
        self.token = secrets.token_hex(32)
        with socket.socket() as sock:
            sock.bind((LOOPBACK, 0))
            self.port = sock.getsockname()[1]
        prepare(self.config, self.port)

    def cli(self, *args):
        result = subprocess.run([sys.executable, "-I", "-B", KIT / "pcs_plugin.py",
                                 "--config", self.config, *args], capture_output=True, timeout=15,
                                cwd=self.root, env=ENV)
        check(result.returncode == 0, "manager command failed: " + args[0])
        check(MARKER.encode() not in result.stdout, "manager disclosed plugin settings")
        return json.loads(result.stdout)

    def package(self, name, entry, *flags):
        output = self.root / (entry.stem + ".pcsp")
        sha = self.cli("pack", EXAMPLES / (name + ".json"), entry, output, *flags)["sha256"]
        result = self.cli("install", output, "--sha256", sha)
        check(result["grants_changed"] is False, "installation issued grants")
        return sha

    def state(self, authorized=True):
        check(self.process.poll() is None, "PCS exited unexpectedly")
        headers = {"Authorization": "Bearer " + self.token} if authorized else {}
        with closing(HTTPConnection(LOOPBACK, self.port, timeout=3)) as conn:
            conn.request("GET", "/api/v1/state", headers=headers)
            response = conn.getresponse()
            check(response.status == 200, "state query failed")
            payload = response.read()
            check(MARKER.encode() not in payload, "settings disclosed by state endpoint")
            return json.loads(payload)

    def settings(self, method, suffix, body=None, *, status=200, authorized=True):
        headers = {"Content-Type": "application/json"}
        if authorized:
            headers["Authorization"] = "Bearer " + self.token
        with closing(HTTPConnection(LOOPBACK, self.port, timeout=10)) as conn:
            conn.request(method, "/api/v1/plugins/instances" + suffix,
                         None if body is None else json.dumps(body), headers)
            response = conn.getresponse()
            raw = response.read()
            check(response.status == status, f"settings {method} {suffix} returned {response.status}")
            check(MARKER.encode() not in raw and self.token.encode() not in raw,
                  "undeclared settings or private credentials in API")
            return json.loads(raw) if raw and status == 200 else None

    @contextmanager
    def running(self, binary):
        command = [binary, "--config", self.config, "--offline", "--no-persist-control-token"]
        env = dict(ENV, PCS_CONTROL_TOKEN=self.token, RUST_LOG="off")
        with subprocess.Popen(command, cwd=self.root, env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
            self.process = process

            def listening():
                try:
                    return self.state()
                except ConnectionRefusedError:
                    return None

            try:
                check("action_space" in eventually("offline PCS startup", listening),
                      "fixture authorization failed")
                yield
            finally:
                try:
                    remaining = self.children()
                finally:
                    # A failed process snapshot must not leave the host waiting on stdin.
                    if process.poll() is None:
                        try:
                            process.communicate(b":quit\n", timeout=30)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=10)
                            raise
                check(process.returncode == 0, "PCS shutdown failed")
                eventually("processes survived PCS shutdown",
                           lambda: True if remaining.isdisjoint(process_table()) else None, 5)

    def children(self):
        return {pid for pid, parent in process_table().items() if parent == self.process.pid}

    def expect(self, active, *, failed=None, changed=None, malformed=False):
        failed = failed or {}
        expected = active | {name: sha for name, (sha, _) in failed.items()}

        def probe():
            check(self.process.poll() is None, "PCS exited during reconciliation")
            if not self.status.exists():
                return None
            raw = self.status.read_bytes()
            check(MARKER.encode() not in raw and self.token.encode() not in raw,
                  "private settings or host credential in status")
            report = json.loads(raw)
            check(report["version"] == 2 and report["pid"] == self.process.pid,
                  "wrong status protocol or host process")
            rows = {row["instance"]: row for row in report["instances"]}
            check(len(rows) == len(report["instances"]), "duplicate status entry")
            if report["error"] != ("configuration" if malformed else None) or rows.keys() != expected.keys():
                return None
            for name, sha in expected.items():
                row = rows[name]
                if row["sha256"] != sha or row["state"] != ("active" if name in active else "failed"):
                    return None
                if name in active:
                    check(row["error"] is None and UUID(row["generation"]).int, "bad active report")
                    if row["generation"] == (changed or {}).get(name):
                        return None
                else:
                    codes = failed[name][1]
                    if isinstance(codes, str):
                        codes = {codes}
                    check(row["error"] in codes and row["generation"] is None,
                          f"bad failure report for {name}: {row['error']}")
            return {name: rows[name]["generation"] for name in active}

        generations = eventually("status for " + str(sorted(expected)), probe)
        eventually("unexpected child count", lambda: True if len(self.children()) == len(active) else None)
        return generations

    def catalog(self, expected):
        actions = self.state()["action_space"]
        actual = {(arena, item["track_id"], item["action_id"], item["min_integrity"])
                  for arena, listed in actions.items() for item in listed
                  if item["action_id"].startswith("ext.")}
        check(actual == {(arena, track, track + "/" + gen, "PrincipalVerified")
                         for arena, track, gen in expected},
              "runtime action is missing, stale or available in the wrong arena")
        check("action_space" not in self.state(False), "anonymous caller saw plugin catalog")

    def snapshots(self, count):
        def probe():
            files = list(self.root.rglob("*.plugins.sqlite3"))
            if not files:
                return None
            check(len(files) == 1, "unexpected plugin database")
            with closing(sqlite3.connect(files[0].as_uri() + "?mode=ro", uri=True)) as db:
                rows = db.execute("SELECT schema_version,revision,payload,plugin_id FROM snapshots").fetchall()
            if not rows or rows[0][1] < count:
                return None
            check(len(rows) == 1 and rows[0][:2] == (1, count)
                  and json.loads(rows[0][2]) == {"count": count} and rows[0][3] == "ext.counter.desk.private",
                  "unexpected checkpoint")
            return True
        eventually("counter checkpoint", probe)

    def observation(self):
        def probe():
            turns = [(c["arena_key"], t) for c in self.state()["contexts"] for t in c["recent_turns"]
                     if t["content"] == "本地计数器已首次初始化。"]
            if not turns:
                return None
            check(len(turns) == 1, "duplicate observation")
            arena, turn = turns[0]
            check(arena == "private" and turn.get("sender_anchor") is None and
                  turn["label"] == {"integrity": "UntrustedExternal",
                                    "confidentiality": "PrincipalPrivate"}, "forged observation authority")
            return True
        eventually("private, untrusted observation", probe)


def raw_probe(root, mode):
    """Build a child using raw streams. Only use generated types for valid traffic."""
    path = root / (mode + ".py")
    reached = root / (mode + ".checked")
    source = r"""
import json, os, socket, struct, sys, time
from pcs_wire import frame, decode, CONTROL_MAX, DATA_MAX
if "PCS_CONTROL_TOKEN" in os.environ:
    sys.exit(2)
boot = json.loads(sys.stdin.buffer.readline())
generation = boot["generation"]
def connect(name):
    if os.name == "nt":
        return open(boot[name], "r+b", buffering=0)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.connect(boot[name])
    return sock.makefile("rwb", buffering=0)
def receive():
    def exact(length):
        raw = bytearray()
        while len(raw) < length:
            part = control.read(length - len(raw))
            if not part:
                raise EOFError
            raw.extend(part)
        return bytes(raw)
    return decode(generation, exact(int.from_bytes(exact(4), "big")))
control, data = connect("control"), connect("data")
auth = dict(token=boot["token"], api=1 if mode == "wrong_api" else 2)
if mode == "wrong_api":
    marker.touch()
control.write(frame(CONTROL_MAX, generation, "hello", **auth, control=True))
data.write(frame(DATA_MAX, generation, "hello", **auth, control=False))
op, activation = receive()
if op != "activate" or not activation["offline"] or activation["instance"] != "probe":
    sys.exit(3)
control.write(frame(CONTROL_MAX, generation, "activated"))
if receive()[0] != "start":
    sys.exit(4)
prefix = b"\x0a" + bytes([len(generation)]) + generation.encode()
if mode == "unknown_method":
    # Envelope field 99 is not part of the authorized method set.
    method = b"llm.complete"
    packet = prefix + b"\x9a\x06" + bytes([len(method)]) + method
else:
    # A valid observation carrying an additional bool (field 31).
    text = b"forged-input"
    obs = b"\x08\x01\x12" + bytes([len(text)]) + text + b"\xf8\x01\x01"
    packet = prefix + b"\x62" + bytes([len(obs)]) + obs
marker.touch()
data.write(struct.pack(">I", len(packet)) + packet)
# Stay alive until the host rejects and closes the connection.
time.sleep(20)
"""
    path.write_text(f"import pathlib\nmode={mode!r}\nmarker=pathlib.Path({ascii(str(reached))})\n" + source,
                    encoding="utf-8")
    return path, reached


def exercise_voice_settings(app, package, healthy):
    """Offline only. Stage synthetic data and validate a cloud draft, never commit it."""
    info = app.cli("inspect", package)
    sha = info["sha256"]
    check(info["manifest"]["id"] == "live-voice", "expected the trusted voice example")
    app.cli("install", package, "--sha256", sha)
    app.cli("enable", "voice", "--sha256", sha, "--trust-code", "--arena", "private",
            "--observe", "--action", "converse", "--resource", "converse=speech")
    expected = healthy | {"voice": sha}
    before = app.expect(expected)
    prefix = "/voice"
    path = prefix + "/settings"
    original = app.settings("GET", path)
    revision = original["revision"]
    check(original["settings"]["provider"] == "replay-moss"
          and len(original["ui_schema"]["pages"]) == 2
          and len(original["catalog"]["private"]["providers"]) == 4, "missing voice schema")
    credential = {"field": "credential_file", "revision": revision, "value": MARKER}
    app.settings("POST", prefix + "/credentials", credential, authorized=False, status=401)
    key = app.settings("POST", prefix + "/credentials", credential)
    pcm = {"field": "input_pcm", "revision": revision, "media_type": "audio/pcm",
           "data_base64": base64.b64encode(bytes(256 * 1024)).decode("ascii")}
    app.settings("POST", prefix + "/resources", dict(pcm, data_base64="AA=="), status=422)
    media = app.settings("POST", prefix + "/resources", pcm)
    check(all(set(v) == {"configured", "reference"} and v["configured"] for v in (key, media)),
          "upload returned non-reference data")
    cloud = {"provider": "gpt-live", "credential_file": key["reference"], "input_pcm": media["reference"]}
    draft = {"revision": revision, "settings": cloud}
    check(app.settings("POST", path + "/validate", draft)["valid"], "managed files were rejected")
    draft["settings"]["credential_file"] = str(app.desired)
    check(not app.settings("POST", path + "/validate", draft)["valid"], "accepted caller path")
    check(app.settings("GET", path) == original and MARKER.encode() not in app.desired.read_bytes(),
          "an upload changed settings or exposed credentials")
    replay = {"provider": "replay-gpt", "voice": "halo", "tail_ms": 500}
    app.settings("PUT", path, {"revision": revision, "settings": replay, "confirm": True})
    actual = app.expect(expected, changed={"voice": before["voice"]})
    check(actual["loop"] == before["loop"] and app.settings("GET", path)["settings"] == replay,
          "wrong voice state or unrelated reload")
    app.cli("disable", "voice")
    app.expect(healthy)
    app.cli("uninstall", "--sha256", sha)
    print("PASS live-voice schema, managed key and PCM staging, path rejection, offline mode switch")


def exercise(app, binary, voice=None):
    settings = app.root / "settings.json"
    settings.write_text(json.dumps({"announce": True, "marker": MARKER}), encoding="utf-8")
    invalid, probe = raw_probe(app.root, "wrong_api")
    with app.running(binary):
        counter = app.package("counter", EXAMPLES / "counter.py", "--sdk")
        pulse = app.package("pulse", EXAMPLES / "pulse.mjs", "--sdk")
        broken = app.package("counter", invalid, "--sdk")
        check(not app.desired.exists() and not app.children() and not probe.exists()
              and not list(app.root.rglob("*.plugins.sqlite3")), "installation started plugin code")
        app.catalog([])
        print("PASS installation without execution")
        grants = ["--trust-code", "--arena", "private", "--action", "read", "--storage",
                  "--observe", "--settings", settings]
        app.cli("enable", "desk", "--sha256", counter, *grants)
        desk = app.expect({"desk": counter})["desk"]
        app.snapshots(1)
        app.observation()
        app.catalog([("private", "ext.desk.read", desk)])
        python_pids = app.children()
        app.cli("enable", "loop", "--sha256", pulse, "--trust-code", "--arena", "public",
                "--action", "run")
        both = {"desk": counter, "loop": pulse}
        active = app.expect(both)
        loop = active["loop"]
        node_pids = app.children() - python_pids
        check(active["desk"] == desk and len(node_pids) == 1, "unrelated Python instance restarted")
        # Authenticated settings can rotate an instance, but cannot modify a grant.
        app.settings("GET", "", status=401, authorized=False)
        rows = app.settings("GET", "")["instances"]
        check({r["instance"]: r["configurable"] for r in rows} == {"desk": True, "loop": False},
              "legacy and configurable v2 instances confused")
        app.settings("GET", "/loop/settings", status=404)
        path = "/desk/settings"
        baseline = app.settings("GET", path)
        check(baseline["settings"] == {"announce": True} and baseline["generation"] == desk,
              "settings did not reflect active generation")
        draft = {"revision": baseline["revision"], "settings": {"announce": False}}
        preview = app.settings("POST", path + "/validate", draft)
        check(preview["valid"] and preview["requires_confirmation"] and preview["changes"] == ["announce"],
              "invalid preview")
        app.settings("PUT", path, dict(draft, confirm=False), status=422)
        app.settings("PUT", path, dict(draft, confirm=True, storage=False), status=422)
        app.settings("PUT", path, dict(draft, confirm=True, settings={"marker": "injected"}), status=422)
        saved = app.settings("PUT", path, dict(draft, confirm=True))
        check(saved["state"] == "pending" and saved["revision"] != draft["revision"], "expected pending")
        app.settings("PUT", path, dict(draft, confirm=True), status=409)
        active = app.expect(both, changed={"desk": desk})
        check(active["loop"] == loop and node_pids <= app.children()
              and python_pids.isdisjoint(app.children()), "reload touched the wrong process")
        actual = app.settings("GET", path)
        check(actual["settings"] == draft["settings"] and actual["state"] == "active"
              and actual["generation"] == active["desk"] and actual["revision"] == saved["revision"],
              "new settings never applied")
        check(MARKER.encode() in app.desired.read_bytes(), "an operator-only field was discarded")
        print("PASS authorized settings, preview, stale revision, no grant writes, isolated hot reload")
        node_action = ("public", "ext.loop.run", loop)
        app.catalog([node_action, ("private", "ext.desk.read", active["desk"])])
        app.snapshots(2)
        app.observation()
        print("PASS Python zipapp and Node, scoped actions, identity, hot reload, snapshot continuity")

        app.cli("enable", "desk", "--sha256", broken, *grants)
        healthy = {"loop": pulse}
        check(app.expect(healthy, failed={"desk": (broken, "handshake")})["loop"] == loop,
              "failed handshake disturbed healthy instance")
        check(probe.is_file(), "handshake probe did not receive isolated offline environment")
        app.catalog([node_action])
        app.snapshots(2)
        app.cli("rollback", "desk", "--sha256", counter, *grants)
        restored = app.expect(both)
        check(restored["loop"] == loop and restored["desk"] not in (desk, active["desk"]),
              "rollback reused an expired generation")
        app.snapshots(3)
        package = app.config / "extensions" / (counter + ".pcsp")
        original = package.read_bytes()
        package.write_bytes(original + b" ")
        plan = json.loads(app.desired.read_bytes())
        next(row for row in plan["enabled"] if row["instance"] == "desk")["revision"] += 1
        staged = app.config / "fixture.tmp"
        staged.write_text(json.dumps(plan), encoding="utf-8")
        staged.replace(app.desired)
        check(app.expect(healthy, failed={"desk": (counter, "checksum")})["loop"] == loop,
              "invalid package disturbed healthy instance")
        app.catalog([node_action])
        app.snapshots(3)
        app.cli("disable", "desk")
        app.expect(healthy)
        package.write_bytes(original)
        app.cli("uninstall", "--sha256", counter)
        app.cli("uninstall", "--sha256", broken)
        app.snapshots(3)
        print("PASS handshake rejection, rollback, host SHA256 check, uninstall retains checkpoint")

        # Bypass every SDK check. The session authenticates before sending an
        # unknown method or smuggling an undeclared field into an observation.
        for attack in ("unknown_method", "forged_observation"):
            source, reached = raw_probe(app.root, attack)
            package = app.package("counter", source, "--sdk")
            app.cli("enable", "probe", "--sha256", package, "--trust-code", "--arena",
                    "private", "--observe")
            result = app.expect(healthy, failed={"probe": (package, {"control", "data"})})
            check(reached.is_file() and result["loop"] == loop, "bad frame not isolated")
            app.catalog([node_action])
            check(all(t["content"] != "forged-input" for c in app.state()["contexts"]
                      for t in c["recent_turns"]), "forged role reached the percept router")
            app.cli("disable", "probe")
            app.expect(healthy)
            app.cli("uninstall", "--sha256", package)
        print("PASS authenticated, hand-written forbidden method and forged observation rejected")

        # Bypass the manager's own policy checks: the runtime must independently
        # reject a grant that the installed Node package did not declare.
        valid = app.desired.read_bytes()
        forged = json.loads(valid)
        forged["enabled"][0]["observe"] = True
        staged.write_text(json.dumps(forged), encoding="utf-8")
        staged.replace(app.desired)
        app.expect({}, failed={"loop": (pulse, "permission")})
        app.catalog([])
        staged.write_bytes(valid)
        staged.replace(app.desired)
        recovered = app.expect(healthy, changed={"loop": loop})

        staged.write_bytes(b'{"version":2,"enabled":')
        staged.replace(app.desired)
        app.expect({}, malformed=True)
        app.catalog([])
        staged.write_bytes(valid)
        staged.replace(app.desired)
        app.expect(healthy, changed=recovered)
        app.cli("disable", "loop")
        app.expect({})
        app.catalog([])
        app.cli("uninstall", "--sha256", pulse)
        check(app.cli("list")["installed"] == [], "uninstalled package still present")
        app.cli("install", app.root / "pulse.pcsp", "--sha256", pulse)
        app.cli("enable", "loop", "--sha256", pulse, "--trust-code", "--arena", "public",
                "--action", "run")
        app.expect(healthy)
        app.observation()
        print("PASS denied undeclared permission, malformed configuration, recovery, disable and reinstall")
        if voice:
            exercise_voice_settings(app, voice, healthy)
    stopped = json.loads(app.status.read_bytes())
    check(stopped["error"] == "stopped" and not stopped["instances"], "missing final shutdown status")
    print("PASS graceful shutdown with a live plugin, no surviving children")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--voice-package", type=Path, help="locally built, trusted live-voice.pcsp")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="PCS 扩展 ") as tmp:
        exercise(Instance(Path(tmp).resolve()), args.binary.resolve(strict=True),
                 args.voice_package.resolve(strict=True) if args.voice_package else None)
