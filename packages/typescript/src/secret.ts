import { defaultClient, type Fibre } from "./client.js";

/** What the API says about a stored secret: never its value. */
export interface SecretData {
  name: string;
  version: number;
  created_at: string;
  updated_at: string;
}

/**
 * A stored secret: a value kept encrypted by Fibre and given to sandboxes by name, as an environment variable,
 * only where you name it (`secrets` on a command, or on `Sandbox.create`). Values are write-only: once set, only the
 * name, version and times can be read back.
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

  /** Set a secret: create it, or replace its value (a new version). Names are UPPER_SNAKE_CASE. */
  static async set(name: string, value: string, client: Fibre = defaultClient()): Promise<Secret> {
    return new Secret(client, await client.json<SecretData>("POST", "/v1/secrets", { body: { name, value } }));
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

  /** Delete it. Sandboxes that named it start without it from then on. */
  async delete(): Promise<void> {
    await this.#client.fetch("DELETE", `/v1/secrets/${encodeURIComponent(this.name)}`);
  }
}
