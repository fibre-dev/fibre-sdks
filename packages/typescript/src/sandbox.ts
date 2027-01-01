import { defaultClient, Fibre } from "./client.js";
import { Command, ndjson } from "./command.js";
import { Files } from "./files.js";
import { Computer } from "./computer.js";
import { Domains } from "./domains.js";
import { Snapshot } from "./snapshot.js";
import { ConnectionError, FibreError, TimeoutError, ValidationError } from "./errors.js";
import { wireRules, type SandboxSecret, type SecretBinding, type SecretLogOptions, type SecretRequest, type SecretValue } from "./secret.js";
import type { BrowserLinks, CommandData, CommandLine, CommandResult, DesktopLink, Need, Runtime, SandboxData, Size, SnapshotData } from "./types.js";

export interface SandboxCreateOptions {
  /** The image to run. Left out: fibre's default image (a shell, Python, Node, git and a browser). */
  image?: string;
  /** xsmall, small, medium, large or xlarge; small if left out. */
  size?: Size;
  /**
   * `standard` for most work, `vm` for a full virtual machine with its own kernel — also the fastest for package
   * installs, builds and test suites. Left out, Fibre picks.
   */
  runtime?: Runtime;
  /** What the sandbox needs: `docker`, `fuse`, `cgroups`, `loop`, `iptables` (these call for `vm`), `browser`, `desktop`. */
  needs?: Need[];
  /** `systemd` as the first process (`vm` only). */
  init?: "systemd";
  /** Environment variables for everything run in it. */
  env?: Record<string, string>;
  /**
   * Stored secrets (set with `Secret.set`) that every command in it gets as environment variables, by name. Only
   * the names are kept with the sandbox; the values are read at each start. Prefer `secrets` on the one command that
   * needs a secret.
   * Beside a name, `{ secret, env }` gives a stored secret under another variable's name and `{ secret, file }` as a
   * file at an absolute path, readable by the sandbox's user alone (an SSH key, a `.npmrc`).
   */
  secrets?: SecretBinding[];
  /**
   * Secrets for this sandbox alone, never stored with your account's: each of your users' sandboxes gets that
   * user's own keys. Protected to their `hosts` (the sandbox holds a stand-in), or `direct`. Gone with the sandbox.
   */
  secretValues?: SecretValue[];
  /** Your own labels, to find it again with `Sandbox.list({ labels })`. */
  labels?: Record<string, string>;
  /** Seconds without activity before it sleeps (300); `0` never sleeps. */
  idleTimeout?: number;
  /** Seconds before it is deleted automatically, 60 up to 10 years; left out, it is kept until you delete it. Change or
   * remove it later with `update({ lifetime })`. */
  lifetime?: number;
  /** The port its `url` serves. */
  exposedPort?: number;
  /** Other ports, up to 10, each with its own public address (`portUrl(port)`), such as `[3000, 5173]`. A program
   * that listens only on `localhost` is reachable too. */
  publicPorts?: number[];
  /** `true`: its addresses open only with a share link (`share()`), not for everybody who has them. A visit without
   * a link gets a 401 and does not wake it. */
  private?: boolean;
  /** Commands it runs around sleep: `beforeSleep` before it sleeps when idle (10 seconds to finish), `afterWake` in
   * the background each time it wakes. Their output: `command("before-sleep")` / `command("after-wake")`. */
  hooks?: SandboxHooks;
  /** Start from a snapshot: a sandbox saved with its memory, already running where it was. */
  snapshot?: string;
  /** Which sites it may reach: `{ block: true }`, or `{ allow: ["example.com", …] }`. */
  network?: { block?: boolean; allow?: string[] };
  /** The command its image runs, instead of the image's own. */
  entrypoint?: string[];
  /**
   * When the answer comes: `process`, once it runs (the default with fibre's image, a snapshot, `init` or a desktop);
   * `port`, once something listens on `exposedPort` (the default with an image of your own). Pass `process` for an
   * image that serves nothing.
   */
  ready?: "port" | "process";
  /** Seconds to wait for the answer (300): a first start of an image can take a while. */
  timeout?: number;
  /**
   * Your own key for this create, such as a job's ID: the same key again (a retried job, a process that restarted)
   * returns the sandbox the first call made instead of a second one. Left out, a fresh key covers the SDK's own retries.
   */
  idempotencyKey?: string;
}

/** Waits until something listens on a port in the sandbox: the kernel's socket tables, any image. */
const WAIT_PORT = `p=\$(printf '%04X' "\$1"); end=\$(( \$(date +%s) + \$2 ))
while :; do
  if grep -Eq "^ *[0-9]+: [0-9A-F]+:\$p [0-9A-F]+:0000 0A" /proc/net/tcp /proc/net/tcp6 2>/dev/null; then exit 0; fi
  [ "\$(date +%s)" -ge "\$end" ] && exit 124
  sleep 0.2
done`;

export interface SandboxListOptions {
  /** Only sandboxes with every one of these labels. */
  labels?: Record<string, string>;
  /** How many to fetch per page (50, at most 200). */
  pageSize?: number;
}

/** Commands a sandbox runs around sleep. */
export interface SandboxHooks {
  /** Run before it sleeps when idle; it has 10 seconds, then the sandbox sleeps. */
  beforeSleep?: string;
  /** Run in the background each time it wakes; the request that woke it does not wait. */
  afterWake?: string;
}

/** For `update`: a hook given is set, `null` takes it away, one left out stays. */
export interface SandboxHookChanges {
  beforeSleep?: string | null;
  afterWake?: string | null;
}

function wireHooks(h: SandboxHookChanges): { before_sleep?: string | null; after_wake?: string | null } {
  return { ...(h.beforeSleep !== undefined ? { before_sleep: h.beforeSleep } : {}), ...(h.afterWake !== undefined ? { after_wake: h.afterWake } : {}) };
}

export interface SpawnOptions {
  cwd?: string;
  env?: Record<string, string>;
  /** Stored secrets this command alone gets as environment variables, by name. */
  secrets?: string[];
  /** Keep it running on its own, across the sandbox's sleep: for dev servers, databases, daemons. */
  keep?: boolean;
  /** Open its standard input, to `write()` to it. */
  stdin?: boolean;
  /** Seconds after which the sandbox stops it. */
  timeoutSec?: number;
  /** A name to find it by in place of its ID (`command("web")`): lowercase letters, digits and `-`. */
  name?: string;
  /** Start it again when it exits with a non-zero code, waiting 1 s doubling to 30 s (implies `keep`). */
  restart?: boolean;
  /** With `restart`: at most this many times (0 or left out: no limit). */
  maxRestarts?: number;
}

/** A save point of one sandbox. */
export interface Checkpoint {
  name: string;
  /** `user`: you took it; `prompt`: taken before an agent's turn; `rewind`: the state a rewind left. */
  why: "user" | "prompt" | "rewind";
  note: string | null;
  created_at: string;
}

/** What a sandbox is doing and costing now. Reading never wakes it; the resource fields are null while it sleeps. */
export interface SandboxStats {
  id: string;
  name: string | null;
  status: string;
  runtime: string;
  vcpus: number;
  /** When this awake period began; null while asleep. */
  awake_since: string | null;
  awake_seconds: number | null;
  /** CPU in use now, in percent of one core: up to `vcpus` × 100. */
  cpu_percent: number | null;
  memory_mb: number | null;
  memory_limit_mb: number;
  /** Disk its own files take. */
  disk_mb: number | null;
  network_rx_bytes: number | null;
  network_tx_bytes: number | null;
  /** In US dollars: this awake period so far (0 asleep), since midnight UTC, and since it was created. */
  cost: { this_wake: number; today: number; total: number };
}

/** Something that happened to a sandbox. `kind`: woke (with `reason`), slept (with `awake_seconds` and `cost`),
 * crashed, create, update, checkpoint, rewind, adopt, link_create, link_revoke, flagged, secret_refused. */
export interface ActivityItem {
  at: string;
  kind: string;
  /** What happened, in words: "woke: a request to its address", "slept (idle) after 22m 4s awake, $0.0040". */
  text: string;
  [field: string]: unknown;
}

/** A command run in a sandbox at the times of a cron expression; a sleeping sandbox wakes for each run. */
export interface Schedule {
  id: string;
  cron: string;
  timezone: string;
  command: string | string[];
  cwd: string | null;
  secrets: string[];
  next_run_at: string;
  /** The last run: `exited`, `failed`, `running` or `refused`, its exit code and the end of its output. */
  last_run: { at: string; status: string; exit_code: number | null; output: string; error: string | null } | null;
  created_at: string;
}

/** A share link to a sandbox's addresses, as listed: never its token. */
export interface ShareLinkInfo {
  id: string;
  /** The one published port it opens; `null`: every address of the sandbox. */
  port: number | null;
  note: string | null;
  expires_at: string;
  last_used_at: string | null;
  created_at: string;
}

/** A share link just made. Its `url` and `token` are in this answer only. */
/** What an embed link shows: a shell, the desktop, the sandbox's browser (its tabs), or the app at its address. */
export type EmbedView = "terminal" | "desktop" | "browser" | "preview";

/** A session for a web page (`session()`): hand all of it to the page, which opens it with `Sandbox.fromSession()`. */
export interface SandboxSession {
  /** The sandbox. */
  id: string;
  /** Works this sandbox only; treat it like a short-lived password. */
  token: string;
  /** The API's address for the page. */
  api_url: string;
  expires_at: string;
}

/** A link for your web app's `<iframe>` (`embed()`). */
export interface EmbedLink {
  /** Put it in `<iframe src>`. */
  url: string;
  view: EmbedView;
  /** The only sites that may frame it. */
  origins: string[];
  /** Watch only: the desktop or browser takes no keys, pointer or clipboard. */
  readOnly: boolean;
  /** When it stops working; `null` for a public sandbox's preview (its address does not expire). */
  expiresAt: Date | null;
}

export interface ShareLink extends ShareLinkInfo {
  /** The address with the link in it: opens in a browser as it is, and works for a webhook. */
  url: string;
  /** For a program: send it as the `x-fibre-link` header. */
  token: string;
  /** Whether the sandbox is private. On a public one a link changes nothing until `update({ private: true })`. */
  private: boolean;
}

/** What `adopt` did. */
export interface Adopted {
  adopted_from: string;
  /** The checkpoint of this sandbox that holds the adopted state. */
  checkpoint: Checkpoint;
  /** The checkpoint of the state just left: rewind to it to undo this. Null when none could be taken. */
  undo: string | null;
}

/** What a rewind did. */
export interface Rewound {
  rewound_to: Checkpoint;
  /** The checkpoint of the state just left: rewind to it to undo this. Null when none could be taken. */
  undo: string | null;
}

export interface RunOptions {
  cwd?: string;
  env?: Record<string, string>;
  /** Stored secrets this command alone gets as environment variables, by name. */
  secrets?: string[];
  /** Seconds; a command still running then is stopped and a `TimeoutError` thrown. No limit by default. */
  timeout?: number;
  signal?: AbortSignal;
}

const argv = (cmd: CommandLine): string[] => (typeof cmd === "string" ? ["sh", "-c", cmd] : cmd);

/**
 * A sandbox: an isolated Linux machine for code you do not want on your own. Create one, run commands in it, move
 * files in and out, and delete it when you are done. When nobody uses it, it sleeps with its memory and comes back
 * on the next call: every method works the same whether it is awake or asleep.
 */
export class Sandbox {
  readonly id: string;
  /** Its files: write, read, list, stat, remove. */
  readonly files: Files;
  /** Its desktop (`needs: ["desktop"]`), driven as computer-use models do: screenshots, clicks, typing, keys; and the
   * model makers' own calls with `anthropic()`, `openai()`, `gemini()`. */
  readonly computer: Computer;
  /** Its custom domains: `add`, `list`, `remove`. */
  readonly domains: Domains;
  #data: SandboxData;
  readonly #client: Fibre;

  /** @internal */
  constructor(client: Fibre, data: SandboxData) {
    this.#client = client;
    this.#data = data;
    this.id = data.id;
    this.files = new Files(client, data.id);
    this.computer = new Computer(client, data.id);
    this.domains = new Domains(client, data.id);
  }

  /** Create and start a sandbox; the answer comes once it is running. */
  static async create(o: SandboxCreateOptions = {}, client: Fibre = defaultClient()): Promise<Sandbox> {
    const body = {
      image: o.image,
      size: o.size,
      runtime: o.runtime,
      needs: o.needs,
      init: o.init,
      env_vars: o.env,
      secrets: o.secrets?.map((s) => (typeof s === "string" ? s : wireRules(s))),
      secret_values: o.secretValues?.map(wireRules),
      labels: o.labels,
      idle_timeout_sec: o.idleTimeout,
      lifetime_sec: o.lifetime,
      exposed_port: o.exposedPort,
      public_ports: o.publicPorts,
      private: o.private,
      hooks: o.hooks ? wireHooks(o.hooks) : undefined,
      snapshot: o.snapshot,
      network: o.network,
      entrypoint: o.entrypoint,
      ready: o.ready,
    };
    // the same key on a retry returns the first sandbox instead of making a second one. A 503 is not retried: it can
    // be a start that failed for good (a port that never opened), not a busy platform
    const data = await client.json<SandboxData>("POST", "/v1/sandboxes", {
      body,
      headers: { "idempotency-key": o.idempotencyKey ?? crypto.randomUUID() },
      retry: "transient",
      timeout: o.timeout ?? 300,
    });
    return new Sandbox(client, data);
  }

  /** A sandbox you created earlier, by its id, asleep or awake. */
  /**
   * In a web page: this sandbox, through a session your server made with `session()`. The page then runs commands,
   * uses files and opens the terminal of this sandbox only; your API key stays on your server.
   */
  static async fromSession(s: { id: string; token: string; api_url?: string }): Promise<Sandbox> {
    return Sandbox.get(s.id, new Fibre({ apiKey: s.token, baseUrl: s.api_url }));
  }

  static async get(id: string, client: Fibre = defaultClient()): Promise<Sandbox> {
    return new Sandbox(client, await client.json<SandboxData>("GET", `/v1/sandboxes/${encodeURIComponent(id)}`));
  }

  /** Every sandbox of the account, newest first, optionally by labels; the pages are fetched as you go. */
  static async *list(o: SandboxListOptions = {}, client: Fibre = defaultClient()): AsyncGenerator<Sandbox, void, undefined> {
    let cursor: string | undefined;
    do {
      const query: Record<string, string | number | undefined> = { limit: o.pageSize, cursor };
      for (const [k, v] of Object.entries(o.labels ?? {})) query[`label.${k}`] = v;
      const page = await client.json<{ sandboxes: SandboxData[]; next_cursor: string | null }>("GET", "/v1/sandboxes", { query });
      for (const s of page.sandboxes) yield new Sandbox(client, s);
      cursor = page.next_cursor ?? undefined;
    } while (cursor);
  }

  /**
   * What every sandbox is doing and costing now (at most 100: awake first), optionally by labels. Reading never
   * wakes one. For a dashboard, or an agent that checks its own spending.
   */
  static async listStats(o: { labels?: Record<string, string> } = {}, client: Fibre = defaultClient()): Promise<SandboxStats[]> {
    const query: Record<string, string> = {};
    for (const [k, v] of Object.entries(o.labels ?? {})) query[`label.${k}`] = v;
    return (await client.json<{ sandboxes: SandboxStats[] }>("GET", "/v1/sandboxes/stats", { query })).sandboxes;
  }

  /** `running` while awake, `standby` while it sleeps. */
  get status(): string {
    return this.#data.status;
  }
  get runtime(): Runtime {
    return this.#data.runtime as Runtime;
  }
  /** Why it runs on its runtime (`default`, `requested`, `needs:docker`, …), as the create answered. */
  get runtimeReason(): string | undefined {
    return this.#data.runtime_reason;
  }
  /** Its public https address: anyone who has it can open what the sandbox serves on its exposed port. */
  get url(): string {
    return this.#data.url;
  }
  get hostname(): string {
    return this.#data.hostname;
  }
  /** Its size (`xsmall` … `xlarge`), from its CPU and memory. */
  get size(): Size | null {
    return (this.#data.size as Size | null) ?? null;
  }
  /** The ports besides the exposed one that have their own public address. */
  get publicPorts(): number[] {
    return this.#data.public_ports ?? [];
  }
  /** The public https address of a port in `publicPorts`; `undefined` for a port not published (`update({ publicPorts })`). */
  portUrl(port: number): string | undefined {
    return this.#data.port_urls?.[String(port)];
  }
  /** `true`: its addresses open only with a share link (`share()`); `false`: for anybody who has them. */
  get private(): boolean {
    return !!(this.#data as { private?: boolean }).private;
  }
  /** The commands it runs around sleep (`{}` when none). */
  get hooks(): SandboxHooks {
    const h = (this.#data as { hooks?: { before_sleep?: string; after_wake?: string } | null }).hooks;
    return { ...(h?.before_sleep ? { beforeSleep: h.before_sleep } : {}), ...(h?.after_wake ? { afterWake: h.after_wake } : {}) };
  }
  get labels(): Record<string, string> {
    return this.#data.labels;
  }
  /** The stored secrets it gets as environment variables, by name (never their values). */
  get secrets(): string[] {
    return this.#data.secrets ?? [];
  }
  /** When its lifetime ends and it is deleted; `null` when it has none (kept until you delete it). */
  get expiresAt(): Date | null {
    return this.#data.expires_at ? new Date(this.#data.expires_at) : null;
  }
  /** Seconds without activity before it sleeps. */
  get idleTimeout(): number {
    return this.#data.idle_timeout_sec;
  }
  /** Everything the API said about it. */
  get data(): SandboxData {
    return this.#data;
  }

  /** Its current state, from the API. */
  async refresh(): Promise<this> {
    this.#data = { ...this.#data, ...(await this.#client.json<SandboxData>("GET", `/v1/sandboxes/${this.id}`)) };
    return this;
  }

  /** Set a new lifetime (seconds, counted from now) or remove it (`null`: kept until you delete it), change its size,
   * idle timeout, labels or published ports (the whole list: `[]` takes every one down), or make its addresses
   * private (`private: true`: they open only with a share link) or public again. A new `size` applies at once on
   * `standard` (programs keep running), when it wakes if asleep, and on a running `vm` when it next starts, or now with
   * `restart: true` (files kept, running programs stop); `data.resize.applied` says which. `hooks` sets the commands it
   * runs around sleep: a hook left out stays, `null` takes one away, `hooks: null` takes both. */
  async update(o: { lifetime?: number | null; idleTimeout?: number; labels?: Record<string, string>; publicPorts?: number[]; private?: boolean; size?: Size; restart?: boolean; hooks?: SandboxHookChanges | null }): Promise<this> {
    const body = {
      lifetime_sec: o.lifetime, idle_timeout_sec: o.idleTimeout, labels: o.labels, public_ports: o.publicPorts, private: o.private, size: o.size, restart: o.restart,
      ...(o.hooks !== undefined ? { hooks: o.hooks === null ? null : wireHooks(o.hooks) } : {}),
    };
    this.#data = { ...this.#data, ...(await this.#client.json<SandboxData>("PATCH", `/v1/sandboxes/${this.id}`, { body })) };
    return this;
  }

  /**
   * This sandbox's secrets: how each is kept (protected or direct), where it may go, whether it is blocked here, and
   * how many of the sandbox's requests used it or were refused. Never a value.
   */
  async listSecrets(): Promise<SandboxSecret[]> {
    return (await this.#client.json<{ secrets: SandboxSecret[] }>("GET", `/v1/sandboxes/${this.id}/secrets`)).secrets;
  }

  /**
   * Wait until a program in the sandbox listens on `port` (on any address): after starting a server, before sending it
   * requests. Throws a `TimeoutError` after `timeout` seconds (30).
   */
  async waitForPort(port: number, o: { timeout?: number } = {}): Promise<void> {
    if (!Number.isInteger(port) || port < 1 || port > 65535) throw new ValidationError(`${port} is not a port`, { status: 0, code: "validation_failed" });
    const timeout = o.timeout ?? 30;
    const r = await this.run(["sh", "-c", WAIT_PORT, "fibre-wait-port", String(port), String(Math.ceil(timeout))], { timeout: timeout + 30 });
    if (r.exitCode === 124) throw new TimeoutError(`Nothing listens on port ${port} in ${this.id} after ${timeout} s`, { status: 0, code: "timeout" });
    if (r.exitCode !== 0) throw new FibreError(`Waiting for port ${port} failed: ${r.stderr.trim() || `exit ${r.exitCode}`}`, { status: 0, code: "wait_failed" });
  }

  /**
   * Run a command in this sandbox at the times of a cron expression (`"0 7 * * 1-5"`, `"@hourly"`), in `timezone`
   * (UTC unless given). A sleeping sandbox wakes for each run and sleeps again after; the last run's outcome is kept.
   * A string runs in `sh -c`; `secrets` are stored secrets given to each run by name.
   */
  async schedule(o: { cron: string; command: CommandLine; timezone?: string; cwd?: string; secrets?: string[] }): Promise<Schedule> {
    const r = await this.#client.json<{ schedule: Schedule }>("POST", `/v1/sandboxes/${this.id}/schedules`, {
      body: { cron: o.cron, command: o.command, timezone: o.timezone, cwd: o.cwd, secrets: o.secrets },
    });
    return r.schedule;
  }

  /** This sandbox's schedules, each with its next run and its last run's outcome. */
  async schedules(): Promise<Schedule[]> {
    return (await this.#client.json<{ schedules: Schedule[] }>("GET", `/v1/sandboxes/${this.id}/schedules`)).schedules;
  }

  /** Run a schedule now, besides its times; its outcome lands in `last_run`. */
  async runSchedule(id: string): Promise<Schedule> {
    return (await this.#client.json<{ schedule: Schedule }>("POST", `/v1/sandboxes/${this.id}/schedules/${encodeURIComponent(id)}/run`)).schedule;
  }

  async deleteSchedule(id: string): Promise<void> {
    await this.#client.fetch("DELETE", `/v1/sandboxes/${this.id}/schedules/${encodeURIComponent(id)}`);
  }

  /**
   * What this sandbox is doing and costing now: CPU, memory, disk and network while it is awake, and its cost this
   * awake period, today and in all. Reading never wakes it.
   */
  async stats(): Promise<SandboxStats> {
    return this.#client.json<SandboxStats>("GET", `/v1/sandboxes/${this.id}/stats`);
  }

  /**
   * What happened to this sandbox, newest first: when and why it woke, when it slept and what that cost, crashes,
   * changes, checkpoints, share links and refused key requests. `before` (an item's `at`) gives the next page.
   */
  async activity(o: { limit?: number; before?: string } = {}): Promise<ActivityItem[]> {
    const query: Record<string, string | number | undefined> = { limit: o.limit, before: o.before };
    return (await this.#client.json<{ activity: ActivityItem[] }>("GET", `/v1/sandboxes/${this.id}/activity`, { query })).activity;
  }

  /**
   * A link that opens this sandbox's addresses for whoever has it: for a private sandbox (`private: true`), the way
   * in. Send `url` to a person (it opens in a browser and keeps working as they click around) or give it to a
   * webhook; a program sends `token` in the `x-fibre-link` header. Your app never sees the link. It works for 24
   * hours unless `expiresIn` (seconds, a year at most) says otherwise; `port` keeps it to one published port.
   */
  async share(o: { port?: number; expiresIn?: number; note?: string } = {}): Promise<ShareLink> {
    return this.#client.json<ShareLink>("POST", `/v1/sandboxes/${this.id}/links`, { body: { port: o.port, expires_in_sec: o.expiresIn, note: o.note } });
  }

  /** This sandbox's live share links, newest first: what each opens, until when, when it was last used. Never a token. */
  async links(): Promise<ShareLinkInfo[]> {
    return (await this.#client.json<{ links: ShareLinkInfo[] }>("GET", `/v1/sandboxes/${this.id}/links`)).links;
  }

  /** Stop a share link working, by its `id`. */
  async revokeLink(id: string): Promise<void> {
    await this.#client.fetch("DELETE", `/v1/sandboxes/${this.id}/links/${encodeURIComponent(id)}`);
  }

  /**
   * A link for your web app's `<iframe>`: this sandbox's terminal, desktop, browser or app (`preview`), so your user
   * sees what it does while your key stays on your server. Only the sites in `origins` may frame it (https, or
   * `http://localhost:<port>` while developing); it works for an hour, or `expiresIn` seconds (a day at most), and
   * can be opened again until then. `readOnly` makes a desktop or browser watch-only. `port`: a preview of one
   * published port. Call it from your server, then hand `url` to the page.
   */
  async embed(o: { view: EmbedView; origins: string[]; expiresIn?: number; readOnly?: boolean; port?: number }): Promise<EmbedLink> {
    const r = await this.#client.json<{ url: string; view: EmbedView; origins: string[]; read_only: boolean; expires_at: string | null }>("POST", `/v1/sandboxes/${this.id}/embed`, {
      body: { view: o.view, origins: o.origins, expires_in_sec: o.expiresIn, read_only: o.readOnly, port: o.port },
      timeout: 120,
    });
    return { url: r.url, view: r.view, origins: r.origins, readOnly: r.read_only, expiresAt: r.expires_at ? new Date(r.expires_at) : null };
  }

  /**
   * A session for a web page (call it on your server): a token that works this sandbox's files, commands and
   * terminal only, for an hour or `expiresIn` seconds (a day at most), and the one kind of key the API takes from a
   * page on another site. Send the whole answer to the page and open it there with `Sandbox.fromSession()`.
   */
  async session(o: { expiresIn?: number } = {}): Promise<SandboxSession> {
    return this.#client.json<SandboxSession>("POST", `/v1/sandboxes/${this.id}/sessions`, { body: { expires_in_sec: o.expiresIn } });
  }

  /** Revoke every session of this sandbox: their tokens stop working at once. How many. */
  async revokeSessions(): Promise<number> {
    return (await this.#client.json<{ revoked: number }>("DELETE", `/v1/sandboxes/${this.id}/sessions`)).revoked;
  }

  /** Revoke every embed link of this sandbox: their pages stop and their connections close at once. How many. */
  async revokeEmbeds(): Promise<number> {
    return (await this.#client.json<{ revoked: number }>("DELETE", `/v1/sandboxes/${this.id}/embed`)).revoked;
  }

  /**
   * Save the sandbox as it is now: files, memory and the programs kept running. It keeps running. Go back with
   * `rewind`. Named ones are kept until deleted (20 a sandbox).
   */
  async checkpoint(o: string | { name?: string; note?: string } = {}): Promise<Checkpoint> {
    const body = typeof o === "string" ? { name: o } : { name: o.name, note: o.note };
    return this.#client.json<Checkpoint>("POST", `/v1/sandboxes/${this.id}/checkpoints`, { body });
  }

  /** This sandbox's checkpoints, newest first: yours, the ones taken before an agent's turn, and those a rewind left. */
  async checkpoints(): Promise<Checkpoint[]> {
    return (await this.#client.json<{ checkpoints: Checkpoint[] }>("GET", `/v1/sandboxes/${this.id}/checkpoints`)).checkpoints;
  }

  async deleteCheckpoint(name: string): Promise<void> {
    await this.#client.fetch("DELETE", `/v1/sandboxes/${this.id}/checkpoints/${encodeURIComponent(name)}`);
  }

  /**
   * Take the sandbox back to a checkpoint (the newest when none is named), in place: the same sandbox, with the
   * files, memory and kept programs it had then. The present is saved first: `undo` names that checkpoint, and a
   * rewind to it undoes this one.
   */
  async rewind(to?: string): Promise<Rewound> {
    return this.#client.json<Rewound>("POST", `/v1/sandboxes/${this.id}/rewind`, { body: to ? { to } : {} });
  }

  /**
   * Make this sandbox what another of your sandboxes is now, in place: its files, memory and kept programs, under
   * this sandbox's name, URL, secrets and keys. For keeping one of several tries: fork a sandbox, let each copy work,
   * then adopt the one you like. The other keeps running; this sandbox's present is saved first (`undo`).
   */
  async adopt(other: Sandbox | string): Promise<Adopted> {
    const from = typeof other === "string" ? other : other.id;
    return this.#client.json<Adopted>("POST", `/v1/sandboxes/${this.id}/adopt`, { body: { from } });
  }

  /**
   * What this sandbox did with its protected secrets: each request a secret was added to, and each one Fibre refused
   * (outside the secret's rules, or with the key where it is not added), newest first. Kept 30 days.
   */
  async secretLog(o: SecretLogOptions = {}): Promise<SecretRequest[]> {
    const time = (t: Date | string | undefined) => (t instanceof Date ? t.toISOString() : t);
    const query = { name: o.name, refused: o.refused ? 1 : undefined, since: time(o.since), before: time(o.before), limit: o.limit };
    return (await this.#client.json<{ requests: SecretRequest[] }>("GET", `/v1/sandboxes/${this.id}/secrets/log`, { query })).requests;
  }

  /**
   * Take a protected secret away from this sandbox, at once: its requests no longer get the value, and neither do the
   * sandbox's later copies. Other sandboxes that use the secret are not affected.
   */
  async blockSecret(name: string): Promise<void> {
    await this.#client.fetch("POST", `/v1/sandboxes/${this.id}/secrets/${encodeURIComponent(name)}/block`);
  }

  /** Give a blocked secret back to this sandbox. */
  async unblockSecret(name: string): Promise<void> {
    await this.#client.fetch("DELETE", `/v1/sandboxes/${this.id}/secrets/${encodeURIComponent(name)}/block`);
  }

  /** Delete it, with everything in it. */
  async delete(): Promise<void> {
    await this.#client.fetch("DELETE", `/v1/sandboxes/${this.id}`);
  }

  /**
   * Run a command and wait for it: its exit code and all of its output. A string runs in `sh -c`; an array is the
   * program and its arguments. No time limit unless you give `timeout` (seconds). A non-zero exit code is a result,
   * not an error.
   */
  async run(cmd: CommandLine, o: RunOptions = {}): Promise<CommandResult> {
    // one request: the command started and its output streamed in the same answer; an API without that answers with
    // the command, and its output is then followed as for spawn(). The timeout counts from here.
    const body = { command: argv(cmd), cwd: o.cwd, env: o.env, secrets: o.secrets };
    const stop = o.timeout ? AbortSignal.timeout(o.timeout * 1000) : undefined;
    const signal = stop && o.signal ? AbortSignal.any([stop, o.signal]) : (stop ?? o.signal);
    let res: Response;
    try {
      res = await this.#client.fetch("POST", `/v1/sandboxes/${this.id}/commands`, { body, query: { follow: 1 }, timeout: 0, signal });
    } catch (e) {
      if (stop?.aborted) throw new TimeoutError(`the command did not start within ${o.timeout} s`, { code: "timeout" });
      throw e;
    }
    if (!(res.headers.get("content-type") ?? "").includes("ndjson")) {
      const data = (await res.json()) as CommandData;
      return new Command(this.#client, this.id, data).wait({ timeout: o.timeout, signal, _stop: stop });
    }
    const lines = ndjson(res);
    const first = await lines.next();
    if (first.done) throw new ConnectionError("the connection closed before the command started", { code: "connection_failed" });
    const { event: _, ...started } = first.value as unknown as CommandData & { event: string };
    return new Command(this.#client, this.id, started as CommandData, lines).wait({ timeout: o.timeout, signal, _stop: stop });
  }

  /**
   * Start a command in the background and get it at once: follow its `output()`, `wait()` for it, `write()` to it,
   * `kill()` it, or find it again later with `command(id)`. With `keep: true` it runs on its own and carries on
   * across the sandbox's sleep: start dev servers, databases and daemons this way. (On the `standard` runtime, a
   * program still running at a sleep is kept only if it was started with `keep`.) With `name` you find it again by
   * name, and with `restart: true` it is started again whenever it fails:
   * `sbx.spawn("npm run dev", { name: "web", restart: true })`, later `sbx.command("web")`.
   */
  async spawn(cmd: CommandLine, o: SpawnOptions = {}): Promise<Command> {
    const body = {
      command: argv(cmd), cwd: o.cwd, env: o.env, secrets: o.secrets, keep: o.keep || o.restart || undefined, stdin: o.stdin, timeout_sec: o.timeoutSec,
      name: o.name, restart: o.restart, max_restarts: o.maxRestarts,
    };
    const data = await this.#client.json<CommandData>("POST", `/v1/sandboxes/${this.id}/commands`, { body });
    return new Command(this.#client, this.id, data);
  }

  /** A command started earlier, by its ID or its name (from this or another process). */
  async command(id: string): Promise<Command> {
    const data = await this.#client.json<CommandData>("GET", `/v1/sandboxes/${this.id}/commands/${encodeURIComponent(id)}`);
    return new Command(this.#client, this.id, data);
  }

  /**
   * Take a snapshot: its whole state, files, memory and running programs. Sandboxes created from it start already
   * running, exactly as this one is now. This sandbox keeps running. On the `vm` runtime, wait until its commands
   * have ended first.
   */
  async snapshot(o: { name: string }): Promise<Snapshot> {
    // taken while it runs; the answer comes once the snapshot is stored
    const data = await this.#client.json<SnapshotData>("POST", "/v1/snapshots", { body: { name: o.name, from: this.id }, timeout: 600 });
    return new Snapshot(this.#client, data);
  }

  /**
   * Links to its browser, starting it if needed: `cdpUrl` for your code, `liveViewUrl` to watch. They work for an
   * hour, or `ttl` seconds (60 to a day, never past the sandbox's lifetime if it has one). Treat `cdpUrl` as a password.
   */
  async browser(o: { ttl?: number } = {}): Promise<BrowserLinks> {
    const r = await this.#client.json<{ cdp_url: string; live_view_url: string; expires_at: string }>("POST", `/v1/sandboxes/${this.id}/browser`, {
      body: { ttl_sec: o.ttl },
      timeout: 120,
    });
    return { cdpUrl: r.cdp_url, liveViewUrl: r.live_view_url, expiresAt: new Date(r.expires_at) };
  }

  /** Revoke every link to its browser, close their connections and stop the browser. */
  async closeBrowser(): Promise<void> {
    await this.#client.fetch("DELETE", `/v1/sandboxes/${this.id}/browser`);
  }

  /** A single-use link to watch and use its desktop (a sandbox created with `needs: ["desktop"]`). */
  async desktop(): Promise<DesktopLink> {
    const r = await this.#client.json<{ url: string; expires_in: number }>("POST", `/v1/sandboxes/${this.id}/desktop`);
    return { url: r.url, expiresIn: r.expires_in };
  }

  /** The commands of its current awake period. */
  async commands(): Promise<Command[]> {
    const { commands } = await this.#client.json<{ commands: CommandData[] }>("GET", `/v1/sandboxes/${this.id}/commands`);
    return commands.map((c) => new Command(this.#client, this.id, c));
  }
}
