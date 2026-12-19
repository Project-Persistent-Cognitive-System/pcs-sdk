"""Build, inspect and manage local PCS process plugins. No network or package code runs here."""

import argparse
import base64
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import zipfile


PACKAGE_LIMIT = 16 * 1024 * 1024
CONFIG_LIMIT = 128 * 1024
MANIFEST_LIMIT = 32 * 1024
FEATURES = ("interaction.v1", "endpoint.v1", "media.v1", "native.v1")
ARENAS = ("public", "group", "private")
PROJECTIONS = ("style", "mood", "goals", "memories", "decisions")
IDENT = re.compile(r"[a-z][a-z0-9_-]{0,23}")
HASH = re.compile("[0-9a-f]{64}")
DEVICE = re.compile(r"(?i)con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³]")


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def parse(raw):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "duplicate JSON field")
        return obj

    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique)


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def check_path(path, *, directory=False, missing=False):
    """Only local, ordinary paths in a private tree. Do not follow links or device aliases."""
    require(not path.drive or (re.fullmatch("[A-Za-z]:", path.drive) and path.root),
            "expected a local path")
    for part in path.parts[1 if path.anchor else 0:]:
        require(part and not part.endswith((".", " ")) and not re.search(r'[<>:"|?*\\/\x00-\x1f]', part)
                and not DEVICE.fullmatch(part.split(".", 1)[0].rstrip()), "unsafe path component")
    path = path.absolute()
    for item in [*reversed(path.parents), path]:
        try:
            meta = item.lstat()
        except FileNotFoundError:
            if missing and item == path:
                return False
            raise
        require(not getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                "reparse points are not allowed")
        if item != path or directory:
            require(stat.S_ISDIR(meta.st_mode), "expected a real directory")
        else:
            require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1,
                    "expected a regular file with no links")
    return True


def read(path, limit):
    check_path(path)
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
        require(len(data) <= limit, f"file exceeds {limit} bytes")
        return data


def publish(path, data, *, replace=False):
    check_path(path, missing=True)
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        if replace:
            os.replace(tmp.name, path)
        elif os.name == "nt":
            os.rename(tmp.name, path)  # On Windows rename fails if the destination exists.
        else:
            os.link(tmp.name, path)  # Atomic no-clobber on POSIX.
    finally:
        Path(tmp.name).unlink(missing_ok=True)


@contextmanager
def writer(config):
    """Cooperating writers hold an OS lock. A crashed process leaves no stale lock."""
    path = config / ".pcs-plugin.lock"
    check_path(path, missing=True)
    with path.open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("could not acquire plugin manager lock") from exc
        yield


def fields(obj, keys):
    require(isinstance(obj, dict) and obj.keys() == set(keys.split()), f"expected fields: {keys}")


def identifier(name):
    require(isinstance(name, str) and IDENT.fullmatch(name) and not DEVICE.fullmatch(name),
            "expected a short lowercase identifier, not a device name")
    return name


def digest(value):
    require(isinstance(value, str) and HASH.fullmatch(value), "expected 64 lowercase SHA256 digits")
    return value


def names(items):
    require(isinstance(items, list), "expected an array of identifiers")
    result = {identifier(x) for x in items}
    require(len(result) == len(items), "duplicate identifier")
    return result


def validate_settings(schema, ui):
    """Check the portable manifest shape. PCS checks draft values against its live catalog."""
    require(isinstance(schema, dict) and isinstance(ui, dict), "settings require both schemas")
    fields(schema, "type properties required" + (" additionalProperties" if "additionalProperties" in schema else ""))
    props = schema["properties"]
    require(schema["type"] == "object" and schema.get("additionalProperties", False) is False
            and isinstance(props, dict) and 1 <= len(props) <= 64
            and names(schema["required"]) <= props.keys(), "invalid settings schema")
    fields(ui, "pages" + (" catalog" if "catalog" in ui else ""))
    if "catalog" in ui:
        catalog = ui["catalog"]
        fields(catalog, "providers models")
        for category in ("providers", "models"):
            rows = catalog[category]
            require(isinstance(rows, list), "invalid private catalog")
            ids = set()
            for row in rows:
                require(isinstance(row, dict), "invalid catalog entry")
                if category == "providers":
                    fields(row, "id label" + (" simulated" if "simulated" in row else ""))
                    require(isinstance(row.get("simulated", False), bool), "invalid simulation flag")
                else:
                    fields(row, "id label provider kind")
                    require(any(row["provider"] == p["id"] for p in catalog["providers"]),
                            "unknown private model provider")
                require(all(isinstance(x, str) and x.strip() and x.isprintable() and len(x.encode()) <= 512
                            for k, x in row.items() if k != "simulated") and row["id"] not in ids,
                        "invalid or duplicate catalog entry")
                ids.add(row["id"])
    types = {"text": ("string",), "select": ("string",), "switch": ("boolean",),
             "number": ("integer", "number"), "provider-picker": ("string",),
             "model-picker": ("string",), "route-editor": ("array",),
             "modality-selector": ("array",), "generation-parameters": ("object",),
             "voice-picker": ("string",), "pricing-profile": ("string",),
             "credential": ("string",), "media-resource": ("string",)}
    seen, pages = {}, set()
    require(isinstance(ui["pages"], list) and 1 <= len(ui["pages"]) <= 16, "invalid settings pages")
    for page in ui["pages"]:
        fields(page, "id title groups")
        require(identifier(page["id"]) not in pages and isinstance(page["title"], str)
                and page["title"].strip() and isinstance(page["groups"], list) and page["groups"],
                "invalid settings page")
        pages.add(page["id"])
        for group in page["groups"]:
            fields(group, "title fields")
            require(isinstance(group["title"], str) and group["title"].strip()
                    and isinstance(group["fields"], list) and group["fields"], "invalid settings group")
            for f in group["fields"]:
                require(isinstance(f, dict) and {"key", "widget", "label"} <= f.keys()
                        <= {"key", "widget", "label", "help", "visible_if", "source", "provider_field"},
                        "invalid settings field")
                k, w = identifier(f["key"]), f["widget"]
                p = props.get(k)
                require(k not in seen and isinstance(w, str) and isinstance(f["label"], str)
                        and f["label"].strip() and isinstance(p, dict)
                        and p.keys() <= {"type", "enum", "minimum", "maximum", "maxLength", "default"}
                        and p.get("type") in types.get(w, ()), "invalid field or widget type")
                if "enum" in p:
                    items = p["enum"]
                    require(isinstance(items, list) and all(isinstance(v, str) and v.strip() for v in items)
                            and len(set(items)) == len(items), "invalid choices")
                if w in ("select", "modality-selector", "voice-picker", "pricing-profile"):
                    require(p.get("enum"), "missing choices")
                if w in ("credential", "media-resource"):
                    require(p.keys() == {"type"}, "managed fields cannot contain defaults or examples")
                if "source" in f:
                    require(w in ("provider-picker", "model-picker", "route-editor")
                            and (f["source"] == "pcs" or (f["source"] == "private" and "catalog" in ui)),
                            "invalid catalog source")
                if "provider_field" in f:
                    parent = seen.get(identifier(f["provider_field"]), {})
                    require(w in ("model-picker", "route-editor") and parent.get("widget") == "provider-picker"
                            and parent.get("source", "pcs") == f.get("source", "pcs"), "invalid provider binding")
                if "visible_if" in f:
                    cond = f["visible_if"]
                    require(isinstance(cond, dict) and cond.keys() in ({"field", "equals"}, {"field", "in"})
                            and identifier(cond["field"]) in seen
                            and seen[cond["field"]]["widget"] not in ("credential", "media-resource")
                            and ("in" not in cond or (isinstance(cond["in"], list) and cond["in"])),
                            "invalid visibility condition")
                seen[k] = f
    require(seen.keys() == props.keys(), "every setting must appear once")


def features(obj):
    values = obj.get("features", [])
    require(isinstance(values, list) and all(value in FEATURES for value in values)
            and len(values) == len(set(values)), "unknown or duplicate feature")
    return set(values)


def interaction_only(ports):
    # Native access is a separate opt-in, never an entry point by itself.
    return ports in ({"interaction.v1"}, {"interaction.v1", "native.v1"})


def validate(manifest):
    require(isinstance(manifest, dict), "expected manifest")
    settings = "settings_schema" in manifest or "ui_schema" in manifest
    fields(manifest, "api id version runtime observe state_schema actions"
           + (" settings_schema ui_schema" if settings else "")
           + (" features" if "features" in manifest else "")
           + (" usage_unit" if "usage_unit" in manifest else ""))
    if settings:
        validate_settings(manifest["settings_schema"], manifest["ui_schema"])
    if "usage_unit" in manifest:
        require(manifest["usage_unit"] == "audio_ms", "invalid usage unit")
    require(type(manifest["api"]) is int and manifest["api"] == 2,
            "requires plugin API v2; rebuild old packages and explicitly reauthorize")
    identifier(manifest["id"])
    require(isinstance(manifest["version"], str)
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,39}", manifest["version"]),
            "invalid plugin version")
    require(manifest["runtime"] in ("python", "node", "native"), "unsupported runtime")
    declared = features(manifest)
    require("native.v1" not in declared or manifest["runtime"] == "node",
            "native.v1 requires the Node runtime")
    schema = manifest["state_schema"]
    require(schema is None or type(schema) is int and 0 < schema < 2**32, "invalid state_schema")
    actions = manifest["actions"]
    require(type(manifest["observe"]) is bool and isinstance(actions, list) and len(actions) <= 8
            and (manifest["observe"] or actions or interaction_only(declared)),
            "expected observation, up to eight actions or management-only interaction.v1")
    for action in actions:
        require(isinstance(action, dict), "expected action object")
        fields(action, "name description parameters continuous" +
               "".join(" " + key for key in ("resource", "flow") if key in action))
        if "resource" in action:
            identifier(action["resource"])
        desc = action["description"]
        require(isinstance(desc, str) and desc.strip() and len(desc.encode()) <= 240
                and desc.isprintable() and type(action["continuous"]) is bool,
                "invalid action description or mode")
        params = action["parameters"]
        fields(params, "type properties required additionalProperties")
        props = params["properties"]
        require(params["type"] == "object" and params["additionalProperties"] is False
                and isinstance(props, dict) and len(props) <= 16
                and names(params["required"]) <= props.keys(), "invalid parameter schema")
        for key, spec in props.items():
            identifier(key)
            fields(spec, "type")
            require(spec["type"] in ("string", "number", "integer", "boolean"), "unknown type")
        if "flow" in action:
            flow = action["flow"]
            require(not action["continuous"] and "resource" not in action and
                    isinstance(flow, dict) and flow and set(flow) <= {"provides", "accepts"},
                    "flow requires discrete data ports without a shared resource")
            for end, port in flow.items():
                fields(port, "contract kind")
                name, _, version = str(port["contract"]).partition("@")
                require(isinstance(port["contract"], str) and "." in name and len(name) <= 96
                        and version.isascii() and version.isdecimal() and not version.startswith("0")
                        and len(version) <= 5 and int(version) <= 65535, "invalid versioned data contract")
                for part in name.split("."):
                    identifier(part)
                require(port["kind"] in ("string", "number", "integer", "boolean"), "invalid port type")
                if end == "accepts":
                    require(props == {"input": {"type": port["kind"]}} and params["required"] == ["input"],
                            "receiver requires exactly one typed input")
    names([action["name"] for action in actions])
    require(len(encode(manifest)) <= MANIFEST_LIMIT, "manifest exceeds 32 KiB")


def pack(args):
    manifest = parse(read(args.manifest, CONFIG_LIMIT))
    validate(manifest)
    payload = read(args.entry, PACKAGE_LIMIT)
    require(payload, "empty entry")
    if args.sdk and manifest["runtime"] == "node":
        # The entry may already be bundled by the author. Only replace one
        # explicit ESM import, without resolving third-party code or executing it.
        pattern = rb"""(?m)^([ \t]*import\s*\{[\w,\s$]+\}\s*from\s*)["']@pcs/plugin-sdk["']([ \t]*;?[ \t]*\r?)$"""
        sdk = read(Path(__file__).with_name("node") / "index.mjs", PACKAGE_LIMIT)
        uri = b'"data:text/javascript;base64,' + base64.b64encode(sdk) + b'"'
        payload, count = re.subn(pattern, lambda m: m[1] + uri + m[2], payload)
        require(count == 1, "expected a single named import from @pcs/plugin-sdk")
    elif args.sdk:
        require(manifest["runtime"] == "python", "--sdk requires a Python or Node plugin")
        sdk = {name: read(Path(__file__).with_name(name), PACKAGE_LIMIT)
               for name in ("pcs_sdk.py", "pcs_wire.py")}
        buffer = BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, data in (("__main__.py", payload), *sdk.items()):
                info = zipfile.ZipInfo(name)  # Fixed metadata, no local paths or timestamps.
                info.create_system = 3
                archive.writestr(info, data)
        payload = buffer.getvalue()
    blob = encode({"manifest": manifest, "payload": base64.b64encode(payload).decode("ascii")})
    require(len(blob) <= PACKAGE_LIMIT, "package exceeds 16 MiB")
    publish(args.output, blob)
    return {"sha256": sha256(blob).hexdigest(), "manifest": manifest}


def package(path, expected=None):
    blob = read(path, PACKAGE_LIMIT)
    actual = sha256(blob).hexdigest()
    require(expected is None or actual == digest(expected), "package SHA256 mismatch")
    obj = parse(blob)
    fields(obj, "manifest payload")
    validate(obj["manifest"])
    payload = obj["payload"]
    require(isinstance(payload, str) and payload and
            base64.b64encode(base64.b64decode(payload, validate=True)).decode("ascii") == payload,
            "invalid base64 payload")
    return blob, {"sha256": actual, "manifest": obj["manifest"]}


def check_binding(item):
    require(isinstance(item, dict), "expected instance object")
    fields(item, "id instance sha256 arena observe actions storage interpreter settings revision" +
           "".join(" " + key for key in ("resources", "projections", "shares", "effects",
                                         "features", "native_root") if key in item))
    granted = features(item)
    require(("native.v1" in granted) == ("native_root" in item),
            "native.v1 and --native-root must be granted together")
    if "native_root" in item:
        require(isinstance(item["native_root"], str) and Path(item["native_root"]).is_absolute(),
                "native root must be an absolute path")
    identifier(item["id"])
    identifier(item["instance"])
    digest(item["sha256"])
    require(item["arena"] in ARENAS and type(item["observe"]) is bool
            and type(item["storage"]) is bool, "invalid grants")
    actions = names(item["actions"])
    require(len(actions) <= 8 and (actions or item["observe"] or interaction_only(granted)),
            "grant --observe, --action NAME or management-only --feature interaction.v1")
    resources = item.get("resources", {})
    require(isinstance(resources, dict) and resources.keys() <= actions,
            "resources must be bound to granted actions")
    for resource in resources.values():
        identifier(resource)
    for key in ("shares", "effects"):
        grants = item.get(key, {})
        require(isinstance(grants, dict) and grants.keys() <= actions, "grant must name an enabled action")
        for value in grants.values():
            if key == "shares":
                identifier(value)
            else:
                require(isinstance(value, str) and value.strip() and value.isprintable()
                        and len(value.encode()) <= 96, "invalid approved purpose")
    require(names(item.get("projections", [])) <= set(PROJECTIONS), "unsupported projection")
    require(isinstance(item["settings"], dict) and len(encode(item["settings"])) <= 8192,
            "settings must be a JSON object up to 8 KiB")
    require(type(item["revision"]) is int and 0 < item["revision"] < 2**64, "invalid revision")
    exe = item["interpreter"]
    require(exe is None or isinstance(exe, str) and Path(exe).is_absolute(),
            "expected an absolute interpreter path")


def authorize(item, manifest):
    require(item["id"] == manifest["id"], "instance belongs to a different plugin")
    require(features(item) <= features(manifest), "undeclared feature")
    if "native_root" in item:
        check_path(Path(item["native_root"]), directory=True)
    require(not item["observe"] or manifest["observe"], "package cannot observe")
    require(not item["storage"] or manifest["state_schema"] is not None, "missing state schema")
    require(set(item["actions"]) <= {a["name"] for a in manifest["actions"]}, "undeclared action")
    granted = [a for a in manifest["actions"] if a["name"] in item["actions"]]
    require(item.get("resources", {}) == {a["name"]: a["resource"] for a in granted if "resource" in a},
            "explicit --resource ACTION=ID must match each declared resource")
    require(item.get("shares", {}).keys() <= {a["name"] for a in granted if "flow" in a},
            "sharing requires an explicitly declared data port")
    require(not item.get("projections") or any(a["continuous"] for a in granted),
            "context projection requires a granted continuous action")
    exe = item["interpreter"]
    require((exe is None) == (manifest["runtime"] == "native"), "invalid interpreter")
    if exe is not None:
        path = Path(exe)
        check_path(path)
        require(os.access(path, os.X_OK) and (os.name != "nt" or path.suffix.lower() == ".exe"),
                "expected an executable interpreter")


def bindings(path):
    data = read(path, CONFIG_LIMIT) if check_path(path, missing=True) else None
    if data is None:
        return None, {}
    doc = parse(data)
    fields(doc, "version enabled")
    enabled = doc["enabled"]
    require(type(doc["version"]) is int and doc["version"] == 2
            and isinstance(enabled, list) and len(enabled) <= 32, "expected a v2 extensions.json; back up old grants and reauthorize")
    result = {}
    for item in enabled:
        check_binding(item)
        require(item["instance"] not in result, "duplicate instance")
        result[item["instance"]] = item
    return data, result


def summary(item):
    return {k: v for k, v in item.items() if k not in ("settings", "interpreter", "native_root")}


def default_interpreter(runtime):
    if runtime == "python":
        return str(Path(sys.executable).resolve(strict=True))
    if runtime == "node":
        # Do not let Windows add the current directory or resolve .cmd/.bat wrappers.
        name = "node.exe" if os.name == "nt" else "node"
        for directory in os.get_exec_path():
            candidate = Path(directory) / name
            if candidate.is_absolute() and candidate.is_file():
                return str(candidate)
        raise ValueError("node not found, specify --interpreter")
    return None


def inventory(config, store, enabled):
    installed = []
    if check_path(store, directory=True, missing=True):
        for path in sorted(store.glob("*.pcsp")):
            try:
                _, info = package(path, digest(path.stem))
                installed.append({"sha256": path.stem, **{
                    k: info["manifest"][k] for k in ("id", "version", "runtime")}})
            except (ValueError, OSError, RecursionError):
                installed.append({"file": path.name, "error": "unreadable or invalid package"})
    status = config / "extensions.status.json"
    last = parse(read(status, CONFIG_LIMIT)) if check_path(status, missing=True) else None
    return {"installed": installed, "desired": [summary(x) for x in enabled.values()],
            "last_status": last}


def manage(args):
    config = args.config
    check_path(config, directory=True)
    store = config / "extensions"
    desired = config / "extensions.json"
    cmd = args.command
    if cmd == "list":
        return inventory(config, store, bindings(desired)[1])
    with writer(config):
        before, enabled = bindings(desired)
        if cmd in ("install", "uninstall"):
            target = store / (digest(args.sha256) + ".pcsp")
            if cmd == "install":
                blob, info = package(args.package, args.sha256)
                if not check_path(store, directory=True, missing=True):
                    store.mkdir(mode=0o700)
                if check_path(target, missing=True):
                    package(target, args.sha256)
                else:
                    publish(target, blob)
                return {"installed": info, "grants_changed": False}
            require(all(x["sha256"] != args.sha256 for x in enabled.values()),
                    "disable every referencing instance first")
            package(target, args.sha256)
            target.unlink()
            return {"uninstalled": args.sha256, "state_retained": True}

        instance = identifier(args.instance)
        old = enabled.get(instance)
        if cmd != "enable":
            require(old is not None, "unknown instance")
        if cmd == "disable":
            del enabled[instance]
        else:
            revision = old["revision"] + 1 if old else 1
            key = old["sha256"] if cmd == "reload" else digest(args.sha256)
            _, info = package(store / (key + ".pcsp"), key)
            manifest = info["manifest"]
            if cmd == "reload":
                item = dict(old, revision=revision)
            else:
                require(not old or old["id"] == manifest["id"], "disable before changing plugin id")
                require(cmd != "rollback" or old["sha256"] != key, "choose another installed package")
                exe = args.interpreter
                if exe is None:
                    exe = default_interpreter(manifest["runtime"])
                settings = parse(read(args.settings, CONFIG_LIMIT)) if args.settings else {}
                def grants(option):
                    values = {}
                    for pair in getattr(args, option):
                        name, separator, value = pair.partition("=")
                        require(separator and name not in values, f"expected unique --{option} ACTION=VALUE")
                        values[identifier(name)] = value
                    return values
                item = dict(id=manifest["id"], instance=instance, sha256=key, arena=args.arena,
                            observe=args.observe, actions=args.action, storage=args.storage,
                            interpreter=exe, settings=settings, revision=revision,
                            resources=grants("resource"), projections=args.project)
                if args.feature:
                    item["features"] = args.feature
                if args.native_root is not None:
                    item["native_root"] = args.native_root
                for option in ("share", "effect"):
                    if values := grants(option):
                        item[option + "s"] = values
            check_binding(item)
            authorize(item, manifest)
            enabled[instance] = item
        updated = encode({"version": 2, "enabled": list(enabled.values())})
        require(len(enabled) <= 32 and len(updated) <= CONFIG_LIMIT, "extensions.json limit exceeded")
        require(bindings(desired)[0] == before, "extensions.json changed, reread and retry")
        publish(desired, updated, replace=True)
        return {"instance": instance, "desired": summary(enabled[instance]) if instance in enabled else None,
                "runtime_confirmed": False}


def run(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--config", type=Path, help="existing PCS configuration directory")
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("pack", help="create a single-entry .pcsp file", allow_abbrev=False)
    build.add_argument("manifest", type=Path)
    build.add_argument("entry", type=Path)
    build.add_argument("output", type=Path)
    build.add_argument("--sdk", action="store_true", help="bundle the Python (zipapp) or Node (ESM) SDK")
    commands.add_parser("inspect", help="read manifest and compute SHA256").add_argument("package", type=Path)
    commands.add_parser("list", help="show packages, desired bindings and last host report")
    for cmd in ("install", "uninstall", "enable", "rollback", "reload", "disable"):
        op = commands.add_parser(cmd, allow_abbrev=False)
        if cmd == "install":
            op.add_argument("package", type=Path)
        if cmd not in ("install", "uninstall"):
            op.add_argument("instance")
        if cmd in ("install", "uninstall", "enable", "rollback"):
            op.add_argument("--sha256", required=True, help="exact approved package digest")
        if cmd in ("enable", "rollback"):
            op.add_argument("--trust-code", action="store_true", required=True,
                            help="allow code to run with your OS user privileges, without a sandbox")
            op.add_argument("--arena", required=True, choices=ARENAS)
            op.add_argument("--feature", action="append", default=[], choices=FEATURES,
                            help="grant a declared optional protocol extension, repeatable")
            op.add_argument("--native-root", help="trusted local directory for Node native components")
            op.add_argument("--observe", action="store_true", help="grant input submission")
            op.add_argument("--action", action="append", default=[], help="grant one action, repeatable")
            op.add_argument("--resource", action="append", default=[], metavar="ACTION=ID",
                            help="authorize an action's declared resource, repeatable")
            op.add_argument("--project", action="append", default=[], choices=PROJECTIONS,
                            help="allow one category of task context, repeatable")
            op.add_argument("--share", action="append", default=[], metavar="ACTION=CHANNEL",
                            help="allow this action to exchange typed data with this arena channel")
            op.add_argument("--effect", action="append", default=[], metavar="ACTION=PURPOSE",
                            help="trusted purpose. Matching purposes and contracts allow substitution")
            op.add_argument("--storage", action="store_true", help="grant persistent snapshot access")
            op.add_argument("--settings", type=Path, help="non-secret JSON object file")
            op.add_argument("--interpreter", help="absolute, trusted Python or Node executable path")
    args = parser.parse_args(argv)
    if args.command == "pack":
        return pack(args)
    if args.command == "inspect":
        return package(args.package)[1]
    if args.config is None:
        parser.error("specify --config DIR before the command")
    return manage(args)


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True, indent=2, allow_nan=False))
    except (OSError, ValueError, RecursionError) as error:
        sys.exit("pcs_plugin: " + str(error))
