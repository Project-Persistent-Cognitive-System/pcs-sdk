// Node 26. One file so the package stays relocatable. Simulated ticks are local.
import { createConnection } from "node:net";

// BEGIN GENERATED SCHEMA 1f5cc1bf28df323532482971aea129e5289cc4bcc966b67ee136d91684658c4e
const SCHEMA = {
    "Envelope": [[1,"generation","str"],[2,"hello","Hello"],[3,"activate","Activate"],[4,"activated","Empty"],[5,"start","Empty"],[6,"stop","Empty"],[7,"grant","Grant"],[8,"boundary","Boundary"],[9,"revoke","Revoke"],[10,"renew","Renew"],[11,"execute","Execute"],[12,"observe","Observe"],[13,"load","Load"],[14,"save","Save"],[15,"reply","Reply"],[16,"result","Outcome"],[17,"project","Project"],[18,"report","Report"],[19,"usage","Usage"]],
    "Empty": [],
    "Hello": [[1,"api","u32"],[2,"token","str"],[3,"control","bool"]],
    "Activate": [[1,"id","str"],[2,"instance","str"],[3,"version","str"],[4,"arena","str"],[5,"offline","bool"],[6,"observe","bool"],[7,"actions","*str"],[8,"storage","bool"],[9,"settings_json","bytes"]],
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
// END GENERATED SCHEMA

// Only the PCS proto3 subset. Reject unknown fields and unsafe integer values.
const utf8 = new TextDecoder("utf-8", { fatal: true });
const numeric = new Set(["u32", "u64", "bool"]);
const defaults = { u32: 0, u64: 0, bool: false, str: "", bytes: Buffer.alloc(0) };

function varint(value) {
  if (!Number.isSafeInteger(value) || value < 0) throw Error("invalid varint");
  const data = [];
  while (value >= 128) {
    data.push(128 | (value % 128));
    value = Math.floor(value / 128);
  }
  return Buffer.from([...data, value]);
}

function encode(name, fields) {
  const chunks = [];
  for (const [number, key, type] of SCHEMA[name]) {
    if (!Object.hasOwn(fields, key)) continue;
    const value = fields[key];
    if (numeric.has(type)) {
      if (value) chunks.push(varint(number * 8), varint(Number(value)));
    } else {
      const body = type === "str" ? Buffer.from(value) : type === "bytes" ? value : encode(type, value);
      if (body.length || SCHEMA[type]) chunks.push(varint(number * 8 + 2), varint(body.length), body);
    }
  }
  return Buffer.concat(chunks);
}

function decode(name, raw) {
  let pos = 0;
  const fields = {};
  function take() {
    let total = 0;
    for (let shift = 0; shift < 56 && pos < raw.length; shift += 7) {
      const b = raw[pos++];
      total += (b & 127) * 2 ** shift;
      if (b < 128 && Number.isSafeInteger(total)) return total;
    }
    throw Error("invalid or oversized varint");
  }
  while (pos < raw.length) {
    const tag = take();
    const [, key, spec] = SCHEMA[name].find(([number]) => number === Math.floor(tag / 8)) ?? [];
    if (!spec) throw Error("unknown protobuf field");
    const repeated = spec.startsWith("*");
    const type = repeated ? spec.slice(1) : spec;
    if (!repeated && Object.hasOwn(fields, key)) throw Error("duplicate field");
    let value;
    if (numeric.has(type)) {
      const number = take();
      if ((tag & 7) !== 0 || (type === "bool" && number > 1) ||
          (type === "u32" && number >= 2 ** 32)) throw Error("bad scalar");
      value = type === "bool" ? Boolean(number) : number;
    } else {
      const length = take();
      if ((tag & 7) !== 2 || length > raw.length - pos) throw Error("bad field length");
      const bytes = raw.subarray(pos, pos + length);
      pos += length;
      value = type === "str" ? utf8.decode(bytes) : type === "bytes" ? Buffer.from(bytes) : decode(type, bytes);
    }
    if (repeated) (fields[key] ??= []).push(value);
    else fields[key] = value;
  }
  for (const [, key, spec] of SCHEMA[name]) {
    if (spec.startsWith("*")) fields[key] ??= [];
    else if (Object.hasOwn(defaults, spec)) fields[key] ??= defaults[spec];
  }
  return fields;
}

let identity, control, data, activation, pending, current, phase = "boot";
const revoked = new Set();

function stop(code) {
  if (phase === "closed") return;
  phase = "closed";
  clearTimeout(current?.timer);
  current = pending = undefined;
  process.exitCode = code;
  process.stdin.destroy();
  control?.destroy();
  data?.destroy();
}

function send(socket, op, fields = {}) {
  const bytes = encode("Envelope", { generation: identity.generation, [op]: fields });
  const size = Buffer.alloc(4);
  size.writeUInt32BE(bytes.length);
  // No unbounded socket backlog. The simulator never has more than one
  // unacknowledged boundary and its outcome fits well below the budget.
  if (socket.destroyed || bytes.length + socket.writableLength > 16384) return stop(1);
  socket.write(Buffer.concat([size, bytes]));
}

function finish(ok) {
  const { task, revision, committed, timer } = current;
  clearTimeout(timer);
  current = undefined;
  const value_json = Buffer.from(JSON.stringify(ok ? { simulated_ticks: committed } : null));
  send(data, "result", { task, revision, ok, value_json });
}

function tick() {
  if (performance.now() >= current.until) return finish(false);
  if (++current.committed % 10 !== 0) {
    current.timer = setTimeout(tick, 10);
    return;
  }
  const { task, revision, committed, until } = current;
  current.waiting = true;
  current.timer = setTimeout(() => finish(false), Math.max(1, until - performance.now()));
  send(control, "boundary", { task, revision, committed });
}

function resume(expires_ms) {
  const ttl = Math.min(10000, expires_ms - Date.now());
  if (ttl <= 0) return finish(false);
  clearTimeout(current.timer);
  current.until = performance.now() + ttl;
  current.waiting = false;
  if (current.committed === current.target) return finish(true);
  current.timer = setTimeout(tick, 10);
}

function execute(frame) {
  if (phase !== "started" || current || !frame.task || frame.action !== "run" ||
      !activation.actions.includes("run") || !frame.continuous || frame.revision !== 1) return stop(1);
  current = { task: frame.task, revision: frame.revision, committed: 0 };
  if (revoked.has(frame.task)) return finish(false);
  const args = JSON.parse(utf8.decode(frame.args_json));
  const { steps = 3 } = args;
  if (!Number.isInteger(steps) || steps < 1 || steps > 10 ||
      Object.keys(args).some(key => key !== "steps")) return finish(false);
  current.target = 10 * steps;
  resume(frame.expires_ms);
}

function dispatch(bytes, isControl) {
  const { generation, ...body } = decode("Envelope", bytes);
  if (generation !== identity.generation || Object.keys(body).length !== 1) return stop(1);
  const [op, frame] = Object.entries(body)[0];
  if (!isControl) {
    if (op === "project" && phase === "started") return; // no projections needed by pulse
    if (op !== "execute") return stop(1);
    // Independent pipes can deliver Execute before the matching Start.
    if (phase === "activated" && !pending) pending = frame;
    else execute(frame);
  } else if (op === "stop") {
    stop(0);
  } else if (op === "activate" && phase === "connected" && frame.id === "pulse") {
    activation = frame;
    phase = "activated";
    send(control, "activated");
  } else if (op === "start" && phase === "activated") {
    phase = "started";
    if (pending) execute(pending);
    pending = undefined;
  } else if (op === "revoke") {
    revoked.add(frame.task);
    if (revoked.size > 32) revoked.delete(revoked.values().next().value);
    if (current?.task === frame.task) finish(false);
  } else if (op === "grant" && phase === "started") {
    if (!current || current.task !== frame.task) return;
    // This controller can't interpret redirection. Never execute the previous
    // instruction under a new revision.
    if (!current.waiting || frame.renewal || frame.phase !== 1 ||
        current.revision !== frame.revision || performance.now() >= current.until) return finish(false);
    resume(frame.expires_ms);
  } else {
    stop(1);
  }
}

function connect(isControl) {
  const socket = createConnection(isControl ? identity.control : identity.data);
  const limit = isControl ? 16384 : 1048576;
  const buffer = Buffer.alloc(limit + 4);
  let target = 4, length = 0;
  socket.on("connect", () => send(socket, "hello", { api: 2, token: identity.token, control: isControl }));
  socket.on("data", chunk => {
    try {
      for (let pos = 0; pos < chunk.length && phase !== "closed";) {
        const count = chunk.copy(buffer, length, pos, pos + target - length);
        length += count;
        pos += count;
        if (length !== target) continue;
        if (target === 4) {
          target += buffer.readUInt32BE();
          if (target <= 4 || target > buffer.length) return stop(1);
        } else {
          dispatch(buffer.subarray(4, target), isControl);
          length = 0;
          target = 4;
        }
      }
    } catch {
      stop(1);
    }
  });
  socket.on("end", () => stop(1));
  socket.on("error", () => stop(1));
  return socket;
}

// Only bootstrapping uses stdin. Never print the token, paths, or host data.
const boot = Buffer.alloc(8192);
let length = 0;
process.stdin.on("data", chunk => {
  if (phase !== "boot" || length + chunk.length > boot.length) return stop(1);
  length += chunk.copy(boot, length);
  const lf = boot.indexOf(10);
  if (lf < 0) return;
  try {
    if (lf !== length - 1) return stop(1);
    identity = JSON.parse(utf8.decode(boot.subarray(0, lf)));
    for (const key of ["control", "data", "generation", "token"]) {
      if (typeof identity[key] !== "string" || !identity[key]) return stop(1);
    }
    if (identity.token.length < 32 || identity.control === identity.data) return stop(1);
    process.stdin.destroy();
    phase = "connected";
    control = connect(true);
    data = connect(false);
  } catch {
    stop(1);
  }
});
process.stdin.on("end", () => { if (phase === "boot") stop(1); });
process.stdin.on("error", () => stop(1));
