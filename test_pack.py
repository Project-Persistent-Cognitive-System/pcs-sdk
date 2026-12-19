"""Offline plugin distribution checks. Run with python -B dev/plugin-kit/test_pack.py."""

import base64
from contextlib import redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pcs_plugin as kit


def manifest(**overrides):
    action = {
        "name": "echo", "description": "返回原文", "continuous": False,
        "parameters": {"type": "object", "properties": {"text": {"type": "string"}},
                       "required": ["text"], "additionalProperties": False},
    }
    return dict(dict(api=2, id="demo", runtime="python", version="1.0.0", observe=True,
                     state_schema=1, actions=[action]), **overrides)


class Distribution(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "插件 测试"
        self.root.mkdir()
        self.desired = self.root / "extensions.json"
        self.store = self.root / "extensions"
        self.entry = self.root / "sample.py"
        self.entry.write_text("raise RuntimeError('do not execute')", encoding="utf-8")

    def cli(self, *args):
        return kit.run(["--config", str(self.root), *map(str, args)])

    def build(self, name="test", *, sdk=False, **kwargs):
        spec = self.root / "manifest.json"
        spec.write_bytes(kit.encode(manifest(**kwargs)))
        output = self.root / (name + ".pcsp")
        info = self.cli("pack", spec, self.entry, output, *(["--sdk"] if sdk else []))
        self.assertEqual(self.cli("inspect", output), info)
        return output, info["sha256"]

    def install(self, *args, **kwargs):
        path, digest = self.build(*args, **kwargs)
        self.cli("install", path, "--sha256", digest)
        return digest

    def grant(self, digest, *flags, op="enable", name="desk"):
        return self.cli(op, name, "--sha256", digest, "--arena", "public", "--trust-code", *flags)

    def test_settings_schema_is_optional_but_never_executes_ui_or_embeds_credentials(self):
        schema = {"type": "object", "properties": {"secret": {"type": "string"}}, "required": []}
        field = {"key": "secret", "label": "API key", "widget": "credential"}
        layout = {"pages": [{"id": "keys", "title": "Keys",
                              "groups": [{"title": "Cloud", "fields": [field]}]}]}
        self.install(settings_schema=schema, ui_schema=layout, usage_unit="audio_ms")
        self.assertFalse(self.desired.exists())
        for invalid in [dict(settings_schema=schema), dict(ui_schema=layout),
                        dict(settings_schema=schema, ui_schema=dict(layout, script="run()")),
                        dict(usage_unit="trusted_charge")]:
            with self.assertRaises(ValueError):
                kit.validate(manifest(**invalid))
        for bad in [{"widget": "script"}, {"visible_if": {"field": "secret", "equals": True}},
                    {"html": "<script>1</script>"}]:
            with patch.dict(field, bad), self.assertRaises(ValueError):
                kit.validate(manifest(settings_schema=schema, ui_schema=layout))
        schema["properties"]["secret"]["default"] = "dummy"
        with self.assertRaises(ValueError):
            kit.validate(manifest(settings_schema=schema, ui_schema=layout))

    def test_upgrade_rollback_revoke_without_regrant_or_execution(self):
        v1 = self.install()
        v2 = self.install("next", version="1.1")
        self.assertFalse(self.desired.exists())
        settings = self.root / "settings"
        settings.write_text('{"timezone":"UTC"}')
        result = self.grant(v1, "--observe", "--action", "echo", "--storage", "--settings", settings)
        self.assertFalse(result["runtime_confirmed"])
        self.assertNotIn("timezone", json.dumps(self.cli("list")))
        self.assertEqual(kit.parse(self.desired.read_bytes())["enabled"][0]["settings"], {"timezone": "UTC"})
        self.grant(v1, "--observe", name="other")
        self.assertEqual(self.cli("reload", "desk")["desired"]["revision"], 2)
        self.grant(v2, "--action", "echo")
        current, other = self.cli("list")["desired"]
        self.assertEqual((current["sha256"], current["revision"], other["sha256"]), (v2, 3, v1))
        self.assertFalse(current["observe"] or current["storage"])
        prior = self.grant(v1, "--observe", op="rollback")["desired"]
        self.assertEqual((prior["sha256"], prior["revision"], prior["actions"]), (v1, 4, []))
        self.cli("disable", "desk")
        with self.assertRaises(ValueError):
            self.cli("uninstall", "--sha256", v1)
        self.cli("disable", "other")
        self.cli("uninstall", "--sha256", v1)
        self.assertEqual([x["sha256"] for x in self.cli("list")["installed"]], [v2])
        self.assertEqual(self.cli("list")["desired"], [])

    def test_optional_features_require_declaration_pairing_and_fresh_grants(self):
        for values in [["native.v1"], ["media.v1", "media.v1"], ["unknown"], {}, "media.v1"]:
            with self.assertRaises(ValueError):
                kit.validate(manifest(features=values))
        self.entry.write_text('import { serve } from "@pcs/plugin-sdk";\nawait serve({});\n', encoding="utf-8")
        options = dict(runtime="node", sdk=True, features=["media.v1", "native.v1"])
        key = self.install(**options)
        self.assertEqual(self.build("copy", **options)[1], key)
        grant = ("--observe", "--interpreter", str(Path(sys.executable).resolve()))
        self.grant(key, *grant)
        self.assertNotIn("features", kit.parse(self.desired.read_bytes())["enabled"][0])
        before = self.desired.read_bytes()
        for flags in [("--feature", "native.v1"), ("--native-root", self.root),
                      ("--feature", "native.v1", "--native-root", "."),
                      ("--feature", "native.v1", "--native-root", self.entry),
                      ("--feature", "endpoint.v1"), ("--feature", "media.v1", "--feature", "media.v1")]:
            with self.assertRaises(ValueError):
                self.grant(key, *grant, *flags)
            self.assertEqual(before, self.desired.read_bytes())
        result = self.grant(key, *grant, "--feature", "native.v1", "--native-root", self.root,
                            "--feature", "media.v1")
        self.assertNotIn("native_root", result["desired"])
        self.cli("reload", "desk")
        active = kit.parse(self.desired.read_bytes())["enabled"][0]
        self.assertEqual(active["features"], ["native.v1", "media.v1"])
        self.assertEqual(active["native_root"], str(self.root))
        self.grant(key, *grant)
        active = kit.parse(self.desired.read_bytes())["enabled"][0]
        self.assertNotIn("native_root", active)
        self.assertNotIn("features", active)

    def test_interaction_only_grant_is_explicit_and_cannot_enable_communication(self):
        self.entry.write_text('import { serve } from "@pcs/plugin-sdk";\nawait serve({});\n', encoding="utf-8")
        simple = dict(runtime="node", actions=[], observe=False, state_schema=None)
        interaction = ["interaction.v1"]
        for extra in (["native.v1"], ["endpoint.v1"], ["media.v1"],
                      interaction + ["endpoint.v1"], interaction + ["native.v1", "media.v1"]):
            with self.subTest(features=extra), self.assertRaises(ValueError):
                kit.validate(manifest(**simple, features=extra))
        key = self.install(**simple, features=interaction, sdk=True)
        grant = ("--feature", "interaction.v1", "--interpreter", str(Path(sys.executable).resolve()))
        native = ("--feature", "native.v1", "--native-root", self.root)
        for flags in [(), (*grant, "--observe"), (*grant, "--storage"), (*grant, *native)]:
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                self.grant(key, *flags)
        self.assertFalse(self.desired.exists())
        self.grant(key, *grant)
        item = self.cli("reload", "desk")["desired"]
        self.assertEqual((item["observe"], item["actions"], item["features"]), (False, [], interaction))
        full = self.install("full", runtime="node", sdk=True, observe=True, actions=[],
                            features=interaction + ["endpoint.v1", "media.v1", "native.v1"])
        self.grant(full, *grant, *native)
        active = kit.parse(self.desired.read_bytes())["enabled"][0]
        self.assertEqual(active["features"], interaction + ["native.v1"])
        self.assertFalse(active["observe"])
        before = self.desired.read_bytes()
        for flags in (native, (*grant, "--feature", "endpoint.v1"),
                      (*grant, *native, "--feature", "media.v1")):
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                self.grant(full, *flags)
            self.assertEqual(self.desired.read_bytes(), before)
        self.grant(key, *grant, op="rollback")
        self.assertNotIn("native_root", kit.parse(self.desired.read_bytes())["enabled"][0])

    def test_digest_recomputed_before_install_and_activation(self):
        path, key = self.build()
        self.assertEqual(key, self.build("copy")[1])
        with self.assertRaises(FileExistsError):
            self.build()
        with self.assertRaises(ValueError):
            self.cli("install", path, "--sha256", "0" * 64)
        self.assertFalse(self.store.exists())
        self.cli("install", path, "--sha256", key)
        (self.store / (key + ".pcsp")).write_bytes(path.read_bytes() + b"\n")
        with self.assertRaises(ValueError):
            self.grant(key, "--observe")
        self.assertFalse(self.desired.exists())
        self.assertIn("error", self.cli("list")["installed"][0])

    def test_data_permissions_cannot_create_ports_or_change_destination(self):
        direct = self.install()
        with self.assertRaises(ValueError):
            self.grant(direct, "--action", "echo", "--share", "echo=room")
        port = {"contract": "sample.line@1", "kind": "string"}
        action = manifest()["actions"][0]
        action["flow"] = {"accepts": port}
        with self.assertRaises(ValueError):
            kit.validate(manifest(actions=[action]))
        action["parameters"].update(properties={"input": {"type": "string"}}, required=["input"])
        for wrong in ("noversion", "a.b@0", "a.b@02", "a.b@65536", ".b@1", "a.b@-1"):
            with patch.dict(port, contract=wrong), self.subTest(wrong=wrong), self.assertRaises(ValueError):
                kit.validate(manifest(actions=[action]))
        for change in ({"continuous": True}, {"resource": "speech"}, {"flow": {}}):
            with patch.dict(action, change), self.assertRaises(ValueError):
                kit.validate(manifest(actions=[action]))
        with patch.dict(port, kind="number"), self.assertRaises(ValueError):
            kit.validate(manifest(actions=[action]))
        digest = self.install("source", actions=[action])
        for flag in [("--share", "unknown=room"), ("--effect", "echo=x\ny"),
                     ("--share", "echo=a", "--share", "echo=b"), ("--effect", "echo=")]:
            with self.assertRaises(ValueError):
                self.grant(digest, "--action", "echo", *flag)
        self.assertFalse(self.desired.exists())
        item = self.grant(digest, "--action", "echo", "--share", "echo=room", "--effect", "echo=读一行")["desired"]
        self.assertEqual(item["shares"], {"echo": "room"})
        self.assertEqual(item["effects"], {"echo": "读一行"})
        self.cli("reload", "desk")
        self.assertEqual(json.loads(self.desired.read_bytes())["enabled"][0]["shares"], {"echo": "room"})

    def test_only_declared_and_explicit_permissions(self):
        key = self.install(observe=False, state_schema=None)
        with self.assertRaises(SystemExit), redirect_stderr(StringIO()):
            self.cli("enable", "desk", "--arena", "public", "--action", "echo", "--sha256", key)
        for args in [(), ("--observe",), ("--action", "missing"), ("--storage", "--action", "echo"),
                     ("--action", "echo", "--action", "echo"), ("--action", "echo", "--interpreter", "python")]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.grant(key, *args)
        self.assertFalse(self.desired.exists())
        self.grant(key, "--action", "echo")
        old = self.desired.read_bytes()
        invalid = self.install("another", id="another")
        with self.assertRaises(ValueError):
            self.grant(invalid, "--observe", op="rollback")
        self.assertEqual(self.desired.read_bytes(), old)

    def test_resource_and_projection_require_specific_grants(self):
        action = dict(manifest()["actions"][0], continuous=True, resource="speech")
        key = self.install(actions=[action])
        base = ["--action", "echo"]
        for args in [(), ("--project", "style"), ("--resource", "echo=wrong"),
                     ("--resource", "echo=speech", "--resource", "echo=speech"),
                     ("--resource", "echo=speech", "--project", "goals", "--project", "goals")]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.grant(key, *base, *args)
        self.assertFalse(self.desired.exists())
        grants = self.grant(key, *base, "--resource", "echo=speech", "--project", "style")["desired"]
        self.assertEqual(grants["resources"], {"echo": "speech"})
        self.assertEqual(grants["projections"], ["style"])
        self.assertEqual(self.cli("reload", "desk")["desired"]["resources"], grants["resources"])
        discrete = self.install("discrete")
        with self.assertRaises(ValueError):
            self.grant(discrete, *base, "--project", "style")
        self.assertEqual(self.grant(discrete, *base)["desired"]["projections"], [])

    def test_v1_grants_are_never_carried_forward(self):
        self.desired.write_bytes(b'{"version":1,"enabled":[]}')
        with self.assertRaises(ValueError):
            self.cli("list")
        self.assertEqual(self.desired.read_bytes(), b'{"version":1,"enabled":[]}')

    def test_runtime_and_settings_constraints(self):
        native = self.install(runtime="native")
        with self.assertRaises(ValueError):
            self.grant(native, "--observe", "--interpreter", sys.executable)
        self.grant(native, "--observe")
        self.assertIsNone(kit.parse(self.desired.read_bytes())["enabled"][0]["interpreter"])
        node = self.install("node", runtime="node")
        with patch.object(kit.os, "get_exec_path", return_value=["."]), self.assertRaises(ValueError):
            self.grant(node, "--observe")
        settings = self.root / "opts.json"
        for raw in (b"[]", b'{"x":NaN}', b'{"x":0,"x":1}', b'{"x":"' + b'x' * 8192 + b'"}'):
            settings.write_bytes(raw)
            with self.assertRaises(ValueError):
                self.grant(native, "--observe", "--settings", settings)
        self.assertEqual(self.cli("list")["desired"][0]["revision"], 1)

    def test_refuse_ambiguous_or_invalid_documents(self):
        for change in [dict(api=1), dict(api=True), dict(observe=False, actions=[]), dict(state_schema=0),
                       dict(version="1/v"), dict(id="con"), dict(observe=1), dict(runtime="cmd"),
                       dict(actions=manifest()["actions"] * 2), dict(path="run.exe")]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                kit.validate(manifest(**change))
        for field, bad in [("required", ["missing"]), ("additionalProperties", True),
                           ("properties", {"key": {"type": "file"}})]:
            obj = manifest()
            obj["actions"][0]["parameters"][field] = bad
            with self.assertRaises(ValueError):
                kit.validate(obj)
        with self.assertRaises(ValueError):
            kit.parse(b'{"manifest":{"id":"one","id":"two"}}')
        for bad in ("", "???", "aGk=AA", "aGm="):
            path = self.root / "bad.pcsp"
            path.write_bytes(kit.encode(dict(manifest=manifest(), payload=bad)))
            with self.assertRaises(ValueError):
                self.cli("inspect", path)
        self.desired.write_bytes(b'{"version":1,"enabled":[],"enabled":[]}')
        with self.assertRaises(ValueError):
            self.cli("list")

    def test_paths_and_link_rejection(self):
        for name in ["..", "CON.exe", "AUX", "Lpt9", "COM1.txt", "test.", "file:stream", "test "]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                kit.check_path(self.root / name, missing=True)
        with self.assertRaises(ValueError):
            self.cli("uninstall", "--sha256", "../x")
        with self.assertRaises(ValueError):
            self.cli("inspect", self.root)
        os.link(self.entry, self.root / "other")
        with self.assertRaises(ValueError):
            self.build()

    def test_no_redirection_through_parent(self):
        link = self.root / "redirect"
        try:
            link.symlink_to(self.root, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symlink privilege unavailable: {exc}")
        with self.assertRaises(ValueError):
            kit.read(link / self.entry.name, kit.PACKAGE_LIMIT)

    def test_failed_publish_and_concurrent_writer_preserve_config(self):
        key = self.install()
        self.grant(key, "--observe")
        before = self.desired.read_bytes()
        with kit.writer(self.root), self.assertRaises(ValueError):
            self.cli("disable", "desk")
        with patch.object(kit.os, "replace", side_effect=OSError("busy")), self.assertRaises(OSError):
            self.cli("reload", "desk")
        self.assertEqual(before, self.desired.read_bytes())
        self.assertFalse(list(self.root.glob("tmp*")))

    def test_python_zipapp_is_reproducible_and_isolated(self):
        self.entry.write_text("import pcs_sdk\nprint('ok')", encoding="utf-8")
        path, digest = self.build(sdk=True)
        self.assertEqual(digest, self.build("copy", sdk=True)[1])
        app = self.root / "plugin.py"
        app.write_bytes(base64.b64decode(kit.parse(path.read_bytes())["payload"]))
        proc = subprocess.run([sys.executable, "-I", "-B", "-u", "-X", "utf8", app],
                              capture_output=True, check=True, timeout=5)
        self.assertEqual(proc.stdout.strip(), b"ok")


if __name__ == "__main__":
    unittest.main()
