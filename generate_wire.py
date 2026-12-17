"""Regenerate the checked-in SDK tables from pcs.proto. Maintainers only.

Requires protoc and the Python protobuf package. End users need neither.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import tempfile

from google.protobuf.descriptor_pb2 import FileDescriptorSet, FieldDescriptorProto as F


KIT = Path(__file__).resolve().parent
PROTO = KIT / "crates/pcs-plugin-protocol/pcs.proto"


def render(compiler):
    with tempfile.TemporaryDirectory() as directory:
        dest = Path(directory) / "pcs.pb"
        subprocess.run([compiler, f"--descriptor_set_out={dest}", PROTO.name],
                       cwd=PROTO.parent, check=True)
        schema, = FileDescriptorSet.FromString(dest.read_bytes()).file
    if schema.syntax != "proto3" or schema.package != "pcs.plugin.v2":
        raise ValueError("expected v2 protobuf schema")
    kinds = {F.TYPE_UINT64: "u64", F.TYPE_UINT32: "u32", F.TYPE_BOOL: "bool",
             F.TYPE_ENUM: "u32", F.TYPE_STRING: "str", F.TYPE_BYTES: "bytes"}
    tables = {}
    for message in schema.message_type:
        fields = []
        for field in message.field:
            kind = field.type_name.split(".")[-1] if field.type == F.TYPE_MESSAGE else kinds[field.type]
            if field.label == F.LABEL_REPEATED:
                if kind in ("u32", "u64", "bool"):
                    raise ValueError("packed scalar support required")
                kind = "*" + kind
            fields.append([field.number, field.name, kind])
        tables[message.name] = fields
    # Field order and newlines are the same on POSIX and Windows.
    body = ",\n".join(f'    "{key}": {json.dumps(value, separators=(",", ":"))}'
                      for key, value in tables.items())
    return "{\n" + body + "\n}", sha256(PROTO.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protoc", default="protoc")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    table, digest = render(args.protoc)
    for path, prefix, symbol in [(KIT / "pcs_wire.py", "#", "SCHEMA"),
                                 (KIT / "examples/pulse.mjs", "//", "const SCHEMA")]:
        source = path.read_text(encoding="utf-8")
        start = prefix + " BEGIN GENERATED SCHEMA"
        end = prefix + " END GENERATED SCHEMA"
        updated, count = re.subn(start + r".*?" + end,
                                 f"{start} {digest}\n{symbol} = {table}\n{end}", source, flags=re.S)
        if count != 1 or (args.check and updated != source):
            raise SystemExit(f"Missing or stale generated schema: {path}")
        if not args.check:
            path.write_text(updated, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
