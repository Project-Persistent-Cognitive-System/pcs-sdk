/** Node 26+, ESM only. No runtime dependencies or ambient Node declarations. */
export type Channel = "interaction.v1" | "endpoint.v1" | "media.v1";
export type Feature = Channel | "native.v1";
export type Json = null | boolean | number | string | Json[] | JsonObject;
export type JsonObject = { [key: string]: Json };
export type Snapshot = { revision: number; value: Json };
export type Phase = "running" | "blocked" | "yielding";
type Awaitable<T> = T | Promise<T>;

export interface PortResponse {
  json: JsonObject;
  data?: Uint8Array;
}

export interface PortFrame extends PortResponse {
  channel: Channel;
  /** 0n is a one-way event. Requests are answered with the same ID. */
  id: bigint;
  data: Uint8Array;
}

export interface NativeRuntime {
  readonly root: string;
  readonly privateRoot: string;
  resolve(relativeFile: string): string;
  load(relativeAddon: string): unknown;
}

export interface PluginContext {
  readonly id: string;
  readonly instance: string;
  readonly generation: string;
  readonly version: string;
  readonly arena: string;
  readonly actions: readonly string[];
  readonly features: readonly Feature[];
  readonly settings: JsonObject;
  readonly offline: boolean;
  readonly signal: AbortSignal;
  readonly native?: NativeRuntime;
  readonly canObserve: boolean;
  readonly canStore: boolean;
  readonly storage: {
    load(): Promise<Snapshot>;
    compareExchange(expected: number, value: Json): Promise<Snapshot>;
  };
  readonly ports: {
    enabled(channel: Channel): boolean;
    /** Emits an event. Throws on overload, closed generation or absent grant. */
    send(channel: Channel, json: JsonObject, data?: Uint8Array): void;
  };
  observe(content: string, attachments?: readonly { mime: string; data: Uint8Array }[]): Promise<number>;
}

export interface ContextView {
  readonly version: number;
  readonly intent: string;
  readonly style: string;
  readonly mood: string;
  readonly goals: readonly string[];
  readonly memories: readonly string[];
  readonly decisions: readonly string[];
}

export interface ActionSession {
  readonly ctx: PluginContext;
  readonly task: string;
  readonly action: string;
  readonly args: JsonObject;
  readonly continuous: boolean;
  readonly signal: AbortSignal;
  readonly instruction: string;
  readonly revision: number;
  /** Check immediately before each external effect. Throws without a live grant. */
  check(): void;
  context(): ContextView;
  changed(after?: number): Promise<ContextView>;
  boundary(committed: number, blocked?: boolean): Promise<Phase>;
  report(effect: {
    start: number; end: number; text: string; evidence: "executed" | "generated"; estimated?: boolean;
  }): void;
  usage(units: number): void;
  observe(content: string, uncertainty?: boolean): Promise<number>;
}

export interface Plugin {
  activate?(context: PluginContext): Awaitable<void>;
  sense?(context: PluginContext): Awaitable<void>;
  execute?(session: ActionSession): Awaitable<Json>;
  port?(context: PluginContext, frame: PortFrame): Awaitable<PortResponse | void>;
  stop?(): Awaitable<void>;
}

/** Consume one host bootstrap, serve one generation, then close both IPC lanes. */
export function serve(plugin: Plugin): Promise<void>;
