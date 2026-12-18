"""Validate SDK compatibility and archive the checked-out commit, never the local instance."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tomllib
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
BRANCH = re.compile(
    r"main|release/(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)|"
    r"(?:feat|fix|refactor|perf|exp|docs|test|build|ci|chore)/[a-z0-9]+(?:-[a-z0-9]+)*"
)
NOTICES = ("LICENSE", "THIRD_PARTY_NOTICES.md")
# https://www.apache.org/licenses/LICENSE-2.0.txt (unmodified, LF)
APACHE_SHA256 = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
FILES = (*NOTICES, "Cargo.toml", "Cargo.lock", "crates", "examples", "node", "package.json", "README.md", "PLUGIN_API.md",
         "pcs_plugin.py", "pcs_sdk.py", "pcs_wire.py", "generate_wire.py",
         "test_pack.py", "test_sdk.py", "smoke.py")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True, encoding="utf-8").strip()


def check_sdk():
    members = tomllib.loads((ROOT / "Cargo.toml").read_text("utf-8"))["workspace"]["members"]
    if set(members) != {f"crates/pcs-plugin-{part}" for part in ("protocol", "ipc", "sdk")}:
        raise SystemExit("Wrong SDK workspace members")
    packages = [tomllib.loads((ROOT / m / "Cargo.toml").read_text("utf-8"))["package"] for m in members]
    versions = {p["version"] for p in packages}
    if len(versions) != 1:
        raise SystemExit("SDK crate versions must match")
    if any(p.get("license") != "Apache-2.0" for p in packages):
        raise SystemExit("All SDK crates must declare Apache-2.0")
    node = json.loads((ROOT / "package.json").read_bytes())
    if node["version"] not in versions or node["license"] != "Apache-2.0":
        raise SystemExit("Node package must match SDK version and license")
    if hashlib.sha256((ROOT / "LICENSE").read_bytes()).hexdigest() != APACHE_SHA256:
        raise SystemExit("Expected the complete Apache-2.0 license")
    if not (ROOT / "THIRD_PARTY_NOTICES.md").read_text("utf-8").strip():
        raise SystemExit("Missing third-party notices")
    protocol = ROOT / "crates/pcs-plugin-protocol"
    if ("pub const API: u32 = 2;" not in (protocol / "src/lib.rs").read_text("utf-8").splitlines()
            or "package pcs.plugin.v2;" not in (protocol / "pcs.proto").read_text("utf-8").splitlines()
            or any(json.loads(p.read_bytes())["api"] != 2 for p in (ROOT / "examples").glob("*.json"))):
        raise SystemExit("Review API / IPC compatibility and migration before changing v2")
    return versions.pop()


def check_tag(tag, version):
    if tag != f"v{version}" or not re.fullmatch(r"v\d+\.\d+\.\d+(?:-(?:alpha|beta|rc)\.[1-9]\d*)?", tag):
        raise SystemExit("Expected v<SDK version>, with numbered prereleases")
    ref = "refs/tags/" + tag
    if git("cat-file", "-t", ref) != "tag" or git("rev-parse", ref + "^{commit}") != git("rev-parse", "HEAD"):
        raise SystemExit("Release requires an annotated tag on the checked-out commit")
    series = ".".join(version.split(".")[:2])
    branches = git("for-each-ref", "--contains=HEAD", "--format=%(refname)", "refs/remotes/origin").splitlines()
    if not {f"refs/remotes/origin/{name}" for name in ("main", f"release/{series}")}.intersection(branches):
        raise SystemExit("Release commit must be reachable from main or its maintenance branch")


def dependency_table():
    metadata = json.loads(subprocess.check_output(
        ["cargo", "metadata", "--format-version=1", "--offline", "--locked"], cwd=ROOT))
    rows = []
    for package in metadata["packages"]:
        if package["id"] in metadata["workspace_members"]:
            continue
        name, version, license_id = package["name"], package["version"], package["license"]
        if package["source"] != "registry+https://github.com/rust-lang/crates.io-index" or not license_id:
            raise SystemExit(f"Review source and license for {name} {version}")
        rows.append(f"| [{name}](https://crates.io/crates/{name}/{version}) | `{version}` | `{license_id}` |")
    return "\n".join(sorted(rows))


def archive(output, version):
    if git("status", "--porcelain", "--", *FILES):
        raise SystemExit("Commit all SDK payload changes before packaging")
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text("utf-8").splitlines()
    if [line for line in notices if line.startswith("| [")] != dependency_table().splitlines():
        raise SystemExit("Update the dependency table in THIRD_PARTY_NOTICES.md before packaging")
    output.mkdir(parents=True, exist_ok=False)
    package = output / f"pcs-sdk-{version}.zip"
    commit = git("rev-parse", "HEAD")
    git("archive", "--format=zip", "--prefix=pcs-sdk/", f"--output={package.resolve()}", commit, "--", *FILES)
    with ZipFile(package) as source:
        for name in NOTICES:
            if source.read(f"pcs-sdk/{name}") != (ROOT / name).read_bytes():
                raise SystemExit(f"Archive notice mismatch: {name}")
    manifest = output / "manifest.json"
    manifest.write_text(json.dumps({"sdk": version, "commit": commit, "license": "Apache-2.0", "plugin_api": 2,
                                    "ipc": "pcs.plugin.v2", "archive": package.name}, indent=2) + "\n",
                        encoding="utf-8", newline="\n")
    sums = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in (package, manifest)]
    (output / "SHA256SUMS").write_text("".join(sums), encoding="ascii", newline="\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    refs = parser.add_mutually_exclusive_group(required=True)
    refs.add_argument("--branch")
    refs.add_argument("--tag")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    version = check_sdk()
    if args.tag is not None:
        check_tag(args.tag, version)
    elif not BRANCH.fullmatch(args.branch):
        raise SystemExit("Use main, release/X.Y or <type>/<kebab-case> per AGENTS.md")
    if args.out:
        archive(args.out, version)
    print(f"PCS SDK {version}, plugin API 2, IPC pcs.plugin.v2")


if __name__ == "__main__":
    main()
