import { defaultClient, type Fibre } from "./client.js";
import type { SnapshotData } from "./types.js";

/**
 * A snapshot: a sandbox's whole state, its files, memory and running programs, from `sandbox.snapshot({ name })`.
 * Sandboxes created from it with `Sandbox.create({ snapshot: name })` start already running, exactly where the
 * source was. A snapshot outlives the sandbox it was taken from, and is kept (and counts toward storage) until you
 * delete it.
 */
export class Snapshot {
  readonly name: string;
  #data: SnapshotData;
  readonly #client: Fibre;

  /** @internal */
  constructor(client: Fibre, data: SnapshotData) {
    this.#client = client;
    this.#data = data;
    this.name = data.name;
  }

  /** A snapshot by its name. */
  static async get(name: string, client: Fibre = defaultClient()): Promise<Snapshot> {
    return new Snapshot(client, await client.json<SnapshotData>("GET", `/v1/snapshots/${encodeURIComponent(name)}`));
  }

  /** Every snapshot of the account. */
  static async list(client: Fibre = defaultClient()): Promise<Snapshot[]> {
    const { snapshots } = await client.json<{ snapshots: SnapshotData[] }>("GET", "/v1/snapshots");
    return snapshots.map((s) => new Snapshot(client, s));
  }

  /**
   * `uploading` once taken: sandboxes can start from it at once while it is being stored; then `ready`, or `failed`
   * (see `error`).
   */
  get status(): SnapshotData["status"] {
    return this.#data.status;
  }
  /** Why, when `failed`. */
  get error(): string | undefined {
    return this.#data.error;
  }
  /** The sandbox it was taken from. */
  get from(): string | null {
    return this.#data.from;
  }
  get createdAt(): Date {
    return new Date(this.#data.created_at);
  }
  /** How much it stores, in bytes: files, memory and running programs; `null` until it is `ready`. */
  get sizeBytes(): number | null {
    return this.#data.size_bytes;
  }
  /** What its size costs a month at the storage price, in US dollars (your plan's included storage comes first). */
  get monthlyCostUsd(): number | null {
    return this.#data.monthly_cost_usd;
  }
  get data(): SnapshotData {
    return this.#data;
  }

  /** Read it again: its status, and its size once stored. */
  async refresh(): Promise<this> {
    this.#data = await this.#client.json<SnapshotData>("GET", `/v1/snapshots/${encodeURIComponent(this.name)}`);
    return this;
  }

  /** Delete it. Refused while sandboxes created from it still exist. */
  async delete(): Promise<void> {
    await this.#client.fetch("DELETE", `/v1/snapshots/${encodeURIComponent(this.name)}`);
  }
}
