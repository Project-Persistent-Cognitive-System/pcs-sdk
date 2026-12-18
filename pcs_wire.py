"""Small, generated-schema binary codec for PCS v2's proto3 subset.

One Envelope per frame. Strict duplicate handling fails closed for control data.
Only non-packed fields present in pcs.proto are accepted, without any reflection
on untrusted input. SDK authors do not need the protobuf compiler or runtime.
"""

# BEGIN GENERATED SCHEMA 8597a7fbd943dbfc256f189018112c7fee9e3020d4eea786d6b4d20fd79cf493
SCHEMA = {
    "Envelope": [[1,"generation","str"],[2,"hello","Hello"],[3,"activate","Activate"],[4,"activated","Empty"],[5,"start","Empty"],[6,"stop","Empty"],[7,"grant","Grant"],[8,"boundary","Boundary"],[9,"revoke","Revoke"],[10,"renew","Renew"],[11,"execute","Execute"],[12,"observe","Observe"],[13,"load","Load"],[14,"save","Save"],[15,"reply","Reply"],[16,"result","Outcome"],[17,"project","Project"],[18,"report","Report"],[19,"usage","Usage"],[20,"port","Port"]],
    "Empty": [],
    "Hello": [[1,"api","u32"],[2,"token","str"],[3,"control","bool"]],
    "Activate": [[1,"id","str"],[2,"instance","str"],[3,"version","str"],[4,"arena","str"],[5,"offline","bool"],[6,"observe","bool"],[7,"actions","*str"],[8,"storage","bool"],[9,"settings_json","bytes"],[10,"features","*str"]],
    "Port": [[1,"channel","str"],[2,"id","u64"],[3,"json","bytes"],[4,"data","bytes"]],
    "Grant": [[1,"task","str"],[2,"revision","u64"],[3,"expires_ms","u64"],[4,"instruction","str"],[5,"phase","u32"],[6,"renewal","bool"]],
    "Boundary": [[1,"task","str"],[2,"revision","u64"],[3,"committed","u64"],[4,"blocked","bool"]],
    "Revoke": [[1,"task","str"]],
    "Renew": [[1,"task","str"],[2,"revision","u64"]],
    "Execute": [[1,"task","str"],[2,"action","str"],[3,"args_json","bytes"],[4,"continuous","bool"],[5,"revision","u64"],[6,"expires_ms","u64"],[7,"context","ContextView"]],
    "Attachment": [[1,"mime","str"],[2,"data","bytes"]],
    "Observe": [[1,"id","u64"],[2,"content","str"],[3,"attachments","*Attachment"],[4,"task","str"],[5,"uncertainty","bool"]],
    "Load": [[1,"id","u64"]],
    "Save": [[1,"id","u64"],[2,"expected","u64"],[3,"value_json","bytes"]],
    "Reply": [[1,"id","u64"],[2,"ok","bool"],[3,"value_json","bytes"],[4,"error","str"]],
    "Outcome": [[1,"task","str"],[2,"ok","bool"],[3,"value_json","bytes"],[4,"revision","u64"]],
    "ContextView": [[1,"version","u64"],[2,"intent","str"],[3,"style","str"],[4,"mood","str"],[5,"goals","*str"],[6,"memories","*str"],[7,"decisions","*str"]],
    "Project": [[1,"task","str"],[2,"revision","u64"],[3,"context","ContextView"]],
    "Report": [[1,"task","str"],[2,"revision","u64"],[3,"seq","u64"],[4,"start","u64"],[5,"end","u64"],[6,"evidence","u32"],[7,"text","str"],[8,"estimated","bool"]],
    "Usage": [[1,"task","str"],[2,"units","u64"]]
}
# END GENERATED SCHEMA

CONTROL_MAX = 16 * 1024
DATA_MAX = 1024 * 1024
_NUMERIC = {"bool": 1, "u32": 32, "u64": 64}
_DEFAULT = {"str": "", "bytes": b"", "bool": False, "u32": 0, "u64": 0}
_FIELDS = {name: {num: (key, kind) for num, key, kind in fields} for name, fields in SCHEMA.items()}
_KEYS = {name: {key for _, key, _ in fields} for name, fields in SCHEMA.items()}


def _put(out, value):
    while value >= 128:
        out.append(128 | (value & 127))
        value >>= 7
    out.append(value)


def _get(data, pos):
    value = 0
    for shift in range(0, 70, 7):
        if pos >= len(data):
            raise ValueError("truncated varint")
        byte = data[pos]
        pos += 1
        value |= (byte & 127) << shift
        if byte < 128:
            if value >= 1 << 64:
                break
            return value, pos
    raise ValueError("varint overflow")


def _encode(name, fields):
    if not fields.keys() <= _KEYS[name]:
        raise ValueError("undefined protobuf field")
    out = bytearray()
    for number, key, spec in SCHEMA[name]:
        if key not in fields:
            continue
        repeated = spec.startswith("*")
        kind = spec.lstrip("*")
        for value in fields[key] if repeated else [fields[key]]:
            if kind in _NUMERIC:
                if type(value) is not (bool if kind == "bool" else int) or not 0 <= value < (1 << _NUMERIC[kind]):
                    raise ValueError("invalid protobuf integer")
                if value:
                    _put(out, number << 3)
                    _put(out, value)
            else:
                raw = (value.encode("utf-8") if kind == "str" else value if kind == "bytes"
                       else _encode(kind, value))
                if raw or repeated or kind in SCHEMA:
                    _put(out, (number << 3) | 2)
                    _put(out, len(raw))
                    out.extend(raw)
    return out


def _decode(name, data):
    fields = {}
    pos = 0
    while pos < len(data):
        tag, pos = _get(data, pos)
        spec = _FIELDS[name].get(tag >> 3)
        if not spec:
            raise ValueError("undefined protobuf field")
        key, kind = spec
        repeated = kind.startswith("*")
        kind = kind.lstrip("*")
        if not repeated and key in fields:
            raise ValueError("duplicate protobuf field")
        if kind in _NUMERIC:
            value, pos = _get(data, pos)
            if tag & 7 or value >= 1 << _NUMERIC[kind]:
                raise ValueError("invalid protobuf integer")
            if kind == "bool":
                value = bool(value)
        else:
            length, pos = _get(data, pos)
            if tag & 7 != 2 or pos + length > len(data):
                raise ValueError("invalid length-delimited field")
            raw = data[pos:pos + length]
            pos += length
            value = (raw.decode("utf-8") if kind == "str" else raw if kind == "bytes"
                     else _decode(kind, raw))
        if repeated:
            fields.setdefault(key, []).append(value)
        else:
            fields[key] = value
    for _, key, kind in SCHEMA[name]:
        if kind.startswith("*"):
            fields.setdefault(key, [])
        elif kind in _DEFAULT:
            fields.setdefault(key, _DEFAULT[kind])
    return fields


def encode(generation, op, **fields):
    if not generation or op == "generation":
        raise ValueError("missing envelope identity or body")
    return bytes(_encode("Envelope", {"generation": generation, op: fields}))


def decode(generation, data):
    envelope = _decode("Envelope", data)
    if not generation or envelope.pop("generation") != generation or len(envelope) != 1:
        raise ValueError("wrong generation or invalid envelope body")
    return envelope.popitem()


def frame(limit, generation, op, **fields):
    raw = encode(generation, op, **fields)
    if len(raw) > limit:
        raise ValueError("oversized PCS frame")
    return len(raw).to_bytes(4, "big") + raw
