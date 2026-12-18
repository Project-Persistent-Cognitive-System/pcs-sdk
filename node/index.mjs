// Native Node ESM. Only built-ins so sdk pack can embed this entire module.
import { createConnection } from "node:net";
import { createRequire } from "node:module";
import { lstatSync, realpathSync } from "node:fs";
import { isAbsolute, join, relative, sep } from "node:path";

// BEGIN GENERATED SCHEMA 8597a7fbd943dbfc256f189018112c7fee9e3020d4eea786d6b4d20fd79cf493
const SCHEMA = {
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
// END GENERATED SCHEMA

const CONTROL = 16384, DATA = 1048576;
const PORTS = ["interaction.v1", "endpoint.v1", "media.v1"];
const utf8 = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });
const defaults = { u32: 0, u64: 0, bool: false, bytes: Buffer.alloc(0), str: "" };
const numeric = new Set(["u32", "u64", "bool"]);
const json = bytes => JSON.parse(utf8.decode(bytes));
function ensure(valid) { if (!valid) throw Error("invalid PCS state or value"); }
function object(value) {
  ensure(value !== null && typeof value === "object" && !Array.isArray(value));
  return value;
}
function bounded(value, limit) {
  const bytes = Buffer.from(JSON.stringify(value, (_, x) => {
    if (typeof x === "number") ensure(Number.isFinite(x));
    return x;
  }));
  ensure(bytes.length <= limit);
  return bytes;
}

function varint(n) {
  ensure(typeof n === "bigint" || Number.isSafeInteger(n));
  let value = BigInt(n);
  ensure(value >= 0n && value < 1n << 64n);
  const raw = [];
  for (; value >= 128n; value >>= 7n) raw.push(Number(value & 127n) | 128);
  return Buffer.from([...raw, Number(value)]);
}

function encode(name, fields) {
  const chunks = [];
  for (const [number, key, spec] of SCHEMA[name]) {
    if (fields[key] === undefined) continue;
    const many = spec.startsWith("*"), type = many ? spec.slice(1) : spec;
    for (const value of many ? fields[key] : [fields[key]]) {
      if (numeric.has(type)) {
        if (type === "bool") ensure(typeof value === "boolean");
        if (value) chunks.push(varint(number * 8), varint(type === "bool" ? 1 : value));
      } else {
        const body = type === "str" ? Buffer.from(value) : type === "bytes" ? value : encode(type, value);
        if (body.length || many || SCHEMA[type]) chunks.push(varint(number * 8 + 2), varint(body.length), body);
      }
    }
  }
  return Buffer.concat(chunks);
}

function decode(name, raw) {
  let pos = 0;
  const fields = {};
  function take(big = false) {
    let total = 0n;
    for (let shift = 0n; shift < 64n && pos < raw.length; shift += 7n) {
      const b = raw[pos++];
      total |= BigInt(b & 127) << shift;
      if (b < 128) {
        ensure((shift === 0n || b !== 0) && total < 1n << 64n);
        if (big) return total;
        ensure(total <= Number.MAX_SAFE_INTEGER);
        return Number(total);
      }
    }
    throw Error("invalid varint");
  }
  while (pos < raw.length) {
    const tag = take();
    const [, key, spec] = SCHEMA[name].find(([number]) => number === Math.floor(tag / 8)) ?? [];
    ensure(spec);
    const many = spec.startsWith("*"), type = many ? spec.slice(1) : spec;
    ensure(many || !Object.hasOwn(fields, key));
    let value;
    if (numeric.has(type)) {
      const number = take(name === "Port" && key === "id");
      ensure((tag & 7) === 0 && (type !== "bool" || number <= 1) &&
        (type !== "u32" || number < 2 ** 32));
      value = type === "bool" ? Boolean(number) : number;
    } else {
      const length = take();
      ensure((tag & 7) === 2 && length <= raw.length - pos);
      const bytes = raw.subarray(pos, pos + length);
      pos += length;
      value = type === "str" ? utf8.decode(bytes) : type === "bytes" ? Buffer.from(bytes) : decode(type, bytes);
    }
    if (many) (fields[key] ??= []).push(value);
    else fields[key] = value;
  }
  if (name === "Port") fields.id ??= 0n;
  for (const [, key, spec] of SCHEMA[name]) {
    if (spec.startsWith("*")) fields[key] ??= [];
    else if (Object.hasOwn(defaults, spec)) fields[key] ??= defaults[spec];
  }
  return fields;
}

function nativeRuntime(signal) {
  const directory = path => {
    ensure(isAbsolute(path) && lstatSync(path).isDirectory());
    return realpathSync(path);
  };
  const root = directory(process.env.PCS_NATIVE_ROOT);
  const privateRoot = directory(process.env.PCS_PRIVATE_ROOT);
  const inside = (path, parent = root) => {
    const local = relative(parent, path);
    return local !== "" && !isAbsolute(local) && local !== ".." && !local.startsWith(".." + sep);
  };
  ensure(relative(root, privateRoot) !== "" && !inside(privateRoot) && !inside(root, privateRoot));
  function resolve(file) {
    ensure(!signal.aborted && typeof file === "string" && !isAbsolute(file));
    let path = root;
    for (const part of file.split(/[\\/]/)) {
      ensure(part && part !== "." && part !== ".." && !/[:\0]/.test(part));
      path = join(path, part);
      ensure(!lstatSync(path).isSymbolicLink());
    }
    ensure(inside(realpathSync(path)) && lstatSync(path).isFile());
    return path;
  }
  function load(file) {
    const target = resolve(file);
    ensure(target.endsWith(".node"));
    return createRequire(target)(target);
  }
  return Object.freeze({ root, privateRoot, resolve, load });
}

function view(source = {}) {
  const frozen = values => Object.freeze(values ?? []);
  return Object.freeze({
    version: source.version ?? 0, intent: source.intent ?? "",
    style: source.style ?? "", mood: source.mood ?? "",
    goals: frozen(source.goals), memories: frozen(source.memories), decisions: frozen(source.decisions),
  });
}

// A grant is converted once at receipt, including a possible wait for Start.
const deadline = ms => performance.now() + Math.min(10000, ms - Date.now());

function activity(ctx, frame, send, request, cancel) {
  const { task, action, continuous } = frame;
  const controller = new AbortController();
  const prefix = { generated: 0, executed: 0 };
  let revision = frame.revision, until = frame.until, seq = 0, committed = 0;
  let phase = "running", context = view(frame.context), instruction = context.intent;
  let next, boundary, expires, refresh, renewing = false, change;
  function live() { return !controller.signal.aborted && !ctx.signal.aborted && performance.now() < until; }
  function check() { ensure(live() && phase === "running"); }
  function arm() {
    clearTimeout(expires);
    clearTimeout(refresh);
    const ttl = until - performance.now();
    expires = setTimeout(() => live() ? arm() : cancel(), Math.max(1, Math.ceil(ttl)));
    if (continuous && ttl > 20 && phase === "running" && !renewing) {
      refresh = setTimeout(() => {
        if (!live() || phase !== "running") return;
        renewing = true;
        try { send("renew", { task, revision }); } catch { cancel(); }
      }, ttl * 0.7);
    }
  }
  const session = Object.freeze({
    ctx, task, action, continuous, signal: controller.signal,
    args: object(json(frame.args_json)), check,
    get instruction() { return instruction; },
    get revision() { return revision; },
    context() { return context; },
    changed(after = context.version) {
      ensure(live());
      ensure(Number.isSafeInteger(after) && after >= 0 && after <= context.version);
      if (context.version > after) return Promise.resolve(context);
      change ??= Promise.withResolvers();
      return change.promise;
    },
    boundary(count, blocked = false) {
      ensure(live() && continuous && !boundary && ["running", "blocked"].includes(phase));
      ensure(Number.isSafeInteger(count) && count >= committed && typeof blocked === "boolean");
      phase = "waiting";
      committed = count;
      clearTimeout(refresh);
      send("boundary", { task, revision, committed, blocked });
      boundary = Promise.withResolvers();
      return boundary.promise;
    },
    observe(content, uncertainty = false) {
      check();
      ensure(continuous);
      return request("observe", { task, content, uncertainty });
    },
    report({ start, end, evidence, text, estimated = false }) {
      ensure(live() && continuous && (phase === "running" ||
        (phase === "yielding" && end <= committed)));
      ensure(Object.hasOwn(prefix, evidence) && prefix[evidence] === start &&
        Number.isSafeInteger(end) && start < end && typeof text === "string" && Buffer.byteLength(text) <= 4096);
      send("report", { task, revision, seq: seq + 1, start, end, text,
        estimated, evidence: evidence === "executed" ? 2 : 1 });
      seq++;
      prefix[evidence] = end;
    },
    usage(units) {
      check();
      ensure(Number.isSafeInteger(units) && units > 0);
      send("usage", { task, units });
    },
  });
  function update(newView) {
    context = view(newView);
    change?.resolve(context);
    change = undefined;
  }
  arm();
  return {
    session,
    valid: () => live() && ["running", "yielding"].includes(phase),
    cancel() {
      clearTimeout(expires);
      clearTimeout(refresh);
      controller.abort();
      boundary?.reject(controller.signal.reason);
      change?.reject(controller.signal.reason);
    },
    project(p) {
      if (!continuous || !live() || p.revision < revision || phase === "yielding") return;
      ensure(p.context);
      if (p.context.version <= context.version) return;
      if (p.revision === revision) update(p.context);
      else {
        ensure(boundary && p.revision === revision + 1);
        if (!next || next.version < p.context.version) next = p.context;
      }
    },
    grant(g) {
      if (!live() || g.revision < revision || phase === "yielding") return;
      if (g.renewal) {
        ensure(renewing && g.revision === revision && g.phase === 1);
        renewing = false;
        // A renewal cannot release a pending boundary or change intent.
      } else {
        ensure(boundary && g.phase >= 1 && g.phase <= 3 && g.revision <= revision + 1);
        if (g.revision !== revision) {
          revision = g.revision;
          update(next ?? { intent: g.instruction });
        }
        next = undefined;
        renewing = false;
        instruction = g.instruction;
        phase = ["", "running", "blocked", "yielding"][g.phase];
        boundary.resolve(phase);
        boundary = undefined;
      }
      until = deadline(g.expires_ms);
      arm();
    },
  };
}

// One instance and one generation per process. Neither bootstrap credentials
// nor hook errors are written to stderr, including during partial activation.
export async function serve(plugin) {
  const controller = new AbortController(), pending = new Map(), retired = new Set();
  const early = [], closed = Promise.withResolvers();
  let identity, control, data, ctx, current, activationTimer, activePorts = 0, portBytes = 0;
  let phase = "boot", serial = 0, earlyBytes = 0;
  function close(code = 1) {
    if (phase === "closed") return;
    phase = "closed";
    process.exitCode = code;
    clearTimeout(activationTimer);
    controller.abort();
    current?.cancel();
    for (const value of pending.values()) value.reject(controller.signal.reason);
    process.stdin.destroy();
    control?.destroy();
    data?.destroy();
    closed.resolve();
  }
  function send(op, fields = {}, lane = ["activated", "renew", "boundary"].includes(op)) {
    const socket = lane ? control : data, limit = lane ? CONTROL : DATA;
    const bytes = encode("Envelope", { generation: identity.generation, [op]: fields });
    ensure(!socket.destroyed && bytes.length <= limit && socket.writableLength + bytes.length + 4 <= 2 * (limit + 4));
    const size = Buffer.alloc(4);
    size.writeUInt32BE(bytes.length);
    socket.write(Buffer.concat([size, bytes]));
  }
  async function request(op, fields = {}) {
    ensure(phase !== "closed" && pending.size < 8);
    if (op === "observe") {
      ensure(phase === "started" && ctx.canObserve && typeof fields.content === "string" &&
        Buffer.byteLength(fields.content) <= CONTROL);
    } else ensure(ctx.canStore);
    const id = ++serial, response = Promise.withResolvers();
    send(op, { id, ...fields });
    pending.set(id, response);
    const timer = setTimeout(() => response.reject(Error("PCS response timeout")), 8000);
    try {
      const reply = await response.promise;
      ensure(reply.ok);
      return json(reply.value_json);
    } finally {
      pending.delete(id);
      clearTimeout(timer);
    }
  }
  function portAllowed(channel) {
    return phase === "started" && PORTS.includes(channel) && ctx.features.includes(channel);
  }
  function port(channel, id, value, bytes = Buffer.alloc(0)) {
    ensure(portAllowed(channel) && bytes instanceof Uint8Array && bytes.length <= DATA);
    send("port", { channel, id, json: bounded(object(value), 65536), data: bytes });
  }
  async function deliver(frame) {
    const { channel, id, data: bytes } = frame;
    ensure(portAllowed(channel) && frame.json.length <= 65536 && typeof plugin.port === "function");
    const size = bytes.length + frame.json.length;
    ensure(activePorts < 32 && portBytes + size <= DATA * 2);
    activePorts++;
    portBytes += size;
    try {
      const response = await plugin.port(ctx, { channel, id, json: object(json(frame.json)), data: bytes });
      if (id && phase === "started") port(channel, id, response.json, response.data);
    } finally {
      activePorts--;
      portBytes -= size;
    }
  }
  async function activate(frame) {
    phase = "activating";
    activationTimer = setTimeout(close, 8000);
    const { id, instance, arena, version, offline, actions, features } = frame;
    ensure(new Set(features).size === features.length &&
      features.every(f => PORTS.includes(f) || f === "native.v1"));
    const signal = controller.signal;
    ctx = Object.freeze({
      id, instance, arena, version, offline, generation: identity.generation, signal,
      actions: Object.freeze(actions), features: Object.freeze(features),
      settings: object(json(frame.settings_json)), canObserve: frame.observe, canStore: frame.storage,
      storage: Object.freeze({
        load: () => request("load"),
        compareExchange(expected, value) {
          ensure(Number.isSafeInteger(expected) && expected >= 0);
          return request("save", { expected, value_json: bounded(value, 262144) });
        },
      }),
      observe(content, attachments = []) {
        ensure(Array.isArray(attachments) && attachments.length <= 4 &&
          attachments.every(a => typeof a.mime === "string" && a.data instanceof Uint8Array) &&
          attachments.reduce((sum, a) => sum + a.data.length, 0) <= DATA);
        return request("observe", { content, attachments });
      },
      ports: Object.freeze({
        enabled: channel => PORTS.includes(channel) && features.includes(channel),
        send: (channel, value, bytes) => port(channel, 0n, value, bytes),
      }),
      native: features.includes("native.v1") ? nativeRuntime(signal) : undefined,
    });
    await plugin.activate?.(ctx);
    if (signal.aborted) return;
    clearTimeout(activationTimer);
    phase = "activated";
    send("activated");
  }
  function retire(task) {
    retired.add(task);
    if (retired.size > 32) retired.delete(retired.values().next().value);
  }
  function execute(frame) {
    const { task } = frame;
    ensure(!current && task && ctx.actions.includes(frame.action) && frame.revision === Number(frame.continuous));
    function finish(ok = false, value = null) {
      if (phase !== "started" || current !== run) return;
      ok &&= run.valid();
      let value_json;
      try { value_json = bounded(ok ? value : null, 65536); }
      catch { ok = false; value_json = Buffer.from("null"); }
      retire(task);
      current = undefined;
      run.cancel();
      try { send("result", { task, revision: run.session.revision, ok, value_json }); }
      catch { close(); }
    }
    const run = current = activity(ctx, frame, send, request, finish);
    if (retired.has(task) || !run.valid()) return finish();
    Promise.resolve().then(() => {
      run.session.check();
      return plugin.execute(run.session);
    }).then(value => finish(true, value), () => finish());
    run.revoke = finish;
  }
  function dispatch(op, frame, lane, size) {
    if (lane) {
      if (op === "stop") return close(0);
      if (op === "activate" && phase === "connected") return void activate(frame).catch(() => close());
      if (op === "start" && phase === "activated") {
        phase = "started";
        if (ctx.canObserve) Promise.resolve().then(() => plugin.sense?.(ctx)).catch(() => close());
        for (const args of early.splice(0)) dispatch(...args);
        return;
      }
      ensure((phase === "started" || phase === "activated") && frame.task);
      if (op === "revoke") {
        ensure(!current || current.session.task === frame.task || retired.has(frame.task));
        retire(frame.task);
        if (current?.session.task === frame.task) current.revoke();
      } else if (op === "grant") {
        if (current?.session.task === frame.task) current.grant(frame);
      } else throw Error("invalid control operation");
      return;
    }
    ensure(ctx);
    if (op === "reply") return pending.get(frame.id)?.resolve(frame);
    if (op === "execute") frame.until ??= deadline(frame.expires_ms);
    if (phase === "activated") {
      // Independent pipes can deliver a first packet ahead of Start.
      ensure(early.length < 16 && (earlyBytes += size) <= DATA * 2);
      early.push([op, frame, lane, size]);
      return;
    }
    ensure(phase === "started");
    if (op === "execute") execute(frame);
    else if (op === "project") {
      if (current?.session.task === frame.task) current.project(frame);
    } else if (op === "port") deliver(frame).catch(() => close());
    else throw Error("invalid data operation");
  }
  function connect(lane) {
    const socket = createConnection(lane ? identity.control : identity.data);
    const buffer = Buffer.alloc((lane ? CONTROL : DATA) + 4);
    let target = 4, length = 0;
    socket.on("connect", () => {
      try { send("hello", { api: 2, token: identity.token, control: lane }, lane); }
      catch { close(); }
    });
    socket.on("data", chunk => {
      try {
        for (let pos = 0; pos < chunk.length && phase !== "closed";) {
          const count = chunk.copy(buffer, length, pos, pos + target - length);
          length += count;
          pos += count;
          if (length !== target) continue;
          if (target === 4) {
            target += buffer.readUInt32BE();
            ensure(target > 4 && target <= buffer.length);
          } else {
            const { generation, ...body } = decode("Envelope", buffer.subarray(4, target));
            ensure(generation === identity.generation && Object.keys(body).length === 1);
            const [op, fields] = Object.entries(body)[0];
            dispatch(op, fields, lane, target - 4);
            length = 0;
            target = 4;
          }
        }
      } catch { close(); }
    });
    socket.on("end", () => close());
    socket.on("error", () => close());
    return socket;
  }

  const boot = Buffer.alloc(8192);
  let length = 0;
  process.stdin.on("data", chunk => {
    try {
      ensure(phase === "boot" && length + chunk.length <= boot.length);
      length += chunk.copy(boot, length);
      const lf = boot.indexOf(10);
      if (lf < 0) return;
      ensure(lf === length - 1);
      identity = json(boot.subarray(0, lf));
      for (const key of ["control", "data", "generation", "token"])
        ensure(typeof identity[key] === "string" && identity[key]);
      ensure(identity.token.length >= 32 && identity.control !== identity.data);
      process.stdin.destroy();
      phase = "connected";
      control = connect(true);
      data = connect(false);
    } catch { close(); }
  });
  process.stdin.on("end", () => { if (phase === "boot") close(); });
  process.stdin.on("error", () => close());
  await closed.promise;
  if (ctx && plugin.stop) {
    const timer = setTimeout(() => process.exit(1), 750);
    try { await plugin.stop(); } catch { process.exitCode = 1; }
    finally { clearTimeout(timer); }
  }
}
