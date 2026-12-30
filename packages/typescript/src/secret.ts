import { defaultClient, type Fibre } from "./client.js";

/** What the API says about a stored secret: never its value. */
export interface SecretData {
  name: string;
  /** `protected`: sandboxes hold a stand-in and Fibre adds the value to requests to its hosts; `direct`: the value is in the sandbox. */
  mode: "protected" | "direct";
  /** Where a protected secret may be sent. */
  hosts: string[];
  /** Header names of its own a protected secret is also added in. */
  headers: string[];
  /** Only requests that read get the value. */
  read_only: boolean;
  /** The requests the value is added to (rules); empty: any request, or with `read_only` the reading ones. */
  allow: string[];
  /** Requests the value is never added to. */
  deny: string[];
  /** The most requests one sandbox may send with it in a minute, or null. */
  per_minute: number | null;
  /** The most requests one sandbox may send with it in 24 hours, or null. */
  per_day: number | null;
  version: number;
  last_used_at: string | null;
  created_at: string;
  updated_at: string;
}

/**
 * What a protected secret may be used for. Fibre adds the value only to requests inside these rules and answers the
 * others itself (a 403 that says what to change), so a broad key becomes a narrow one.
 *
 * A rule is `"METHODS PATH"`: `"GET /repos/acme/**"`, `"POST /v1/messages"`, `"QUERY /graphql"`. `METHODS` is `*` or
 * names joined by commas (`GET`, `HEAD`, `OPTIONS`, `POST`, `PUT`, `PATCH`, `DELETE`, and for GraphQL `QUERY` and
 * `MUTATION`). In the path, `*` stays inside one segment and `**` crosses them.
 */
export interface SecretRules {
  /** Only requests that read: GET, HEAD, OPTIONS, GraphQL queries and git's fetch. */
  readOnly?: boolean;
  /** The requests the value is added to. With `readOnly`, these are allowed as well. */
  allow?: string[];
  /** Requests the value is never added to. A deny rule wins over an allow rule. */
  deny?: string[];
  /**
   * The most requests one sandbox may send with the key in a minute. Past it Fibre answers 429 with `retry-after`
   * until the minute is over, so a runaway agent slows down instead of running up a bill. `null` takes the cap off.
   */
  perMinute?: number | null;
  /** The most requests one sandbox may send with the key in 24 hours. `null` takes the cap off. */
  perDay?: number | null;
}

/** @internal Rules as the API takes them. */
export function wireRules<T extends SecretRules>(o: T): Omit<T, "readOnly" | "perMinute" | "perDay"> & { read_only?: boolean; per_minute?: number | null; per_day?: number | null } {
  const { readOnly, perMinute, perDay, ...rest } = o;
  return {
    ...rest,
    ...(readOnly === undefined ? {} : { read_only: readOnly }),
    ...(perMinute === undefined ? {} : { per_minute: perMinute }),
    ...(perDay === undefined ? {} : { per_day: perDay }),
  };
}

/** One secret as one sandbox has it: how it is kept, and how that sandbox has used it. */
export interface SandboxSecret {
  name: string;
  mode: "protected" | "direct";
  hosts: string[];
  headers: string[];
  /** What the secret may be used for: its own rules and caps. */
  read_only: boolean;
  allow: string[];
  deny: string[];
  per_minute: number | null;
  per_day: number | null;
  /** The rules this sandbox narrowed a stored secret with when it was made (a request passes both), or null. */
  narrowed_to: { read_only: boolean; allow: string[]; deny: string[]; per_minute: number | null; per_day: number | null } | null;
  /** `sandbox`: given to this sandbox alone (`secretValues`); `organization`: a stored secret. */
  scope: "organization" | "sandbox";
  /** Taken away from this sandbox with `blockSecret`. */
  blocked: boolean;
  /** Requests of this sandbox the value was added to. */
  requests: number;
  /** Requests Fibre answered itself: outside the secret's rules, or with the stand-in where the value is not added (a URL, another header, another host). */
  refused: number;
  last_used_at: string | null;
}

/**
 * One request of a sandbox that carried a protected secret, or was refused for one: a line of its request log. Never
 * a header, a body, a query string or a value.
 */
export interface SecretRequest {
  /** When the request was made (ISO 8601). */
  at: string;
  /** The secret the request carried. */
  secret: string;
  method: string;
  host: string;
  /** The request's path, without its query string. */
  path: string;
  /** For a GraphQL request whose body a rule had read: whether it only reads. */
  kind: "query" | "mutation" | null;
  /** The service's answer; for a refused request, Fibre's own (403, 429 or 400). */
  status: number;
  /** `rule`: outside what the secret may be used for; `cap`: past its cap; `misplaced`: the key was sent where it is not added; null: sent. */
  refused: "rule" | "cap" | "misplaced" | null;
  /** Why it was refused, in a few words. */
  reason: string | null;
}

/** Which lines of a sandbox's request log to read. */
export interface SecretLogOptions {
  /** Only this secret's requests. */
  name?: string;
  /** Only the requests Fibre answered itself. */
  refused?: boolean;
  /** Only requests after this time. */
  since?: Date | string;
  /** Only requests before this time: the last `at` of one page gives the next. */
  before?: Date | string;
  /** How many, newest first (100; at most 1,000). */
  limit?: number;
}

/**
 * How a sandbox gets one stored secret: under another variable's name (`env`), or as a file at an absolute path
 * (`file`, readable by the sandbox's user alone: an SSH key, a `.npmrc`). A name alone gives it as a variable of
 * that name. A protected secret's variable or file holds its stand-in. `readOnly`, `allow` and `deny` narrow what this
 * sandbox may use the secret for: a request must pass these rules and the stored secret's own.
 */
export type SecretBinding = string | ({ secret: string; env?: string; file?: string } & SecretRules);

/**
 * A secret for one sandbox alone, given when it is created and never stored with your account's secrets: for a
 * product that gives each of its users a sandbox with that user's own keys. Kept as a stored secret would be:
 * protected to its `hosts` (a well-known name knows its own), or `direct`. It is gone with the sandbox.
 */
export interface SecretValue extends SetSecretOptions {
  name: string;
  value: string;
}

/** How a secret is kept from the code that uses it, and what it may be used for. */
export interface SetSecretOptions extends SecretRules {
  /**
   * Where the secret may be sent: `api.example.com`, or `*.example.com` for its subdomains. Sandboxes hold a stand-in
   * and Fibre adds the value to requests to these hosts only. Well-known names (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`,
   * `GITHUB_TOKEN` …) know their hosts.
   */
  hosts?: string[];
  /** Header names the service takes this key in, when it is not `Authorization`, `x-api-key` or another common one. */
  headers?: string[];
  /** The value itself inside the sandbox, as an environment variable: for a database password or an SSH key. */
  direct?: boolean;
}

/** What `Secret.update` can change without the value. */
export interface UpdateSecretOptions extends SecretRules {
  hosts?: string[];
  headers?: string[];
}

/**
 * A stored secret: a value kept encrypted by Fibre and given to sandboxes by name, only where you name it (`secrets`
 * on a command, or on `Sandbox.create`). A **protected** secret (the default) never enters the sandbox: its variable
 * holds a stand-in, and Fibre puts the real value on requests to the secret's hosts. A **direct** secret is the value
 * itself in the sandbox. Values are write-only: once set, only the name, mode, hosts, version and times can be read back.
 */
export class Secret {
  readonly name: string;
  #data: SecretData;
  readonly #client: Fibre;

  /** @internal */
  constructor(client: Fibre, data: SecretData) {
    this.#client = client;
    this.#data = data;
    this.name = data.name;
  }

  /**
   * Set a secret: create it, or replace its value (a new version; running sandboxes that use it get the new value at
   * once). Names are UPPER_SNAKE_CASE. A new secret is protected: give its `hosts`, or leave them out for a well-known
   * name; `direct: true` puts the value itself in the sandbox. Set again with only a value, it keeps its mode, hosts
   * and headers.
   */
  static async set(name: string, value: string, options?: SetSecretOptions | Fibre, client?: Fibre): Promise<Secret> {
    const isClient = (o: unknown): o is Fibre => typeof (o as Fibre | undefined)?.json === "function";
    const c = isClient(options) ? options : client ?? defaultClient();
    const o: SetSecretOptions = isClient(options) ? {} : options ?? {};
    const body: Record<string, unknown> = { name, value };
    if (o.hosts) body.hosts = o.hosts;
    if (o.headers) body.headers = o.headers;
    if (o.direct) body.direct = true;
    if (o.readOnly !== undefined) body.read_only = o.readOnly;
    if (o.allow) body.allow = o.allow;
    if (o.deny) body.deny = o.deny;
    if (o.perMinute !== undefined) body.per_minute = o.perMinute;
    if (o.perDay !== undefined) body.per_day = o.perDay;
    return new Secret(c, await c.json<SecretData>("POST", "/v1/secrets", { body }));
  }

  /**
   * Change what a protected secret may be used for, or where it goes, without giving its value again. Each field
   * given replaces what the secret has (`allow: []` takes its allow rules off); the others stay. Running sandboxes
   * follow on their next request.
   */
  static async update(name: string, changes: UpdateSecretOptions, client: Fibre = defaultClient()): Promise<Secret> {
    return new Secret(client, await client.json<SecretData>("PATCH", `/v1/secrets/${encodeURIComponent(name)}`, { body: wireRules(changes) }));
  }

  /** A secret by its name (its value is never returned). */
  static async get(name: string, client: Fibre = defaultClient()): Promise<Secret> {
    return new Secret(client, await client.json<SecretData>("GET", `/v1/secrets/${encodeURIComponent(name)}`));
  }

  /** Every secret of the account, by name. */
  static async list(client: Fibre = defaultClient()): Promise<Secret[]> {
    const { secrets } = await client.json<{ secrets: SecretData[] }>("GET", "/v1/secrets");
    return secrets.map((s) => new Secret(client, s));
  }

  /** `protected`: sandboxes hold a stand-in; `direct`: the value is in the sandbox. */
  get mode(): "protected" | "direct" {
    return this.#data.mode ?? "direct";
  }
  /** Is the value kept out of sandboxes? */
  get protected(): boolean {
    return this.mode === "protected";
  }
  /** Where a protected secret may be sent. */
  get hosts(): string[] {
    return this.#data.hosts ?? [];
  }
  /** Header names of its own a protected secret is also added in. */
  get headers(): string[] {
    return this.#data.headers ?? [];
  }
  /** Do only requests that read get the value? */
  get readOnly(): boolean {
    return this.#data.read_only ?? false;
  }
  /** The requests the value is added to; empty: any request, or with `readOnly` the reading ones. */
  get allow(): string[] {
    return this.#data.allow ?? [];
  }
  /** Requests the value is never added to. */
  get deny(): string[] {
    return this.#data.deny ?? [];
  }
  /** The most requests one sandbox may send with it in a minute, or null. */
  get perMinute(): number | null {
    return this.#data.per_minute ?? null;
  }
  /** The most requests one sandbox may send with it in 24 hours, or null. */
  get perDay(): number | null {
    return this.#data.per_day ?? null;
  }
  /** When a sandbox last used it (protected secrets), or null. */
  get lastUsedAt(): Date | null {
    return this.#data.last_used_at ? new Date(this.#data.last_used_at) : null;
  }
  /** How many times its value was set. */
  get version(): number {
    return this.#data.version;
  }
  get createdAt(): Date {
    return new Date(this.#data.created_at);
  }
  get updatedAt(): Date {
    return new Date(this.#data.updated_at);
  }
  get data(): SecretData {
    return this.#data;
  }

  /** Change what it may be used for, or where it goes (see `Secret.update`). */
  async update(changes: UpdateSecretOptions): Promise<this> {
    this.#data = await this.#client.json<SecretData>("PATCH", `/v1/secrets/${encodeURIComponent(this.name)}`, { body: wireRules(changes) });
    return this;
  }

  /** Delete it. Sandboxes that named it start without it from then on. */
  async delete(): Promise<void> {
    await this.#client.fetch("DELETE", `/v1/secrets/${encodeURIComponent(this.name)}`);
  }
}
