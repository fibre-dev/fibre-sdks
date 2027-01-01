import type { Fibre } from "./client.js";

/** One of a sandbox's custom domains. */
export interface SandboxDomain {
  domain: string;
  /** the published port it serves; null: the sandbox's own address */
  port: number | null;
  /** active once its DNS reaches Fibre; the certificate follows on the first HTTPS request */
  status: "pending" | "active";
  /** the name to point a CNAME record at */
  target: string;
  /** the DNS records to add */
  records: { type: "CNAME"; name: string; value: string }[];
  /** for a root domain, which cannot be a CNAME: this TXT record, beside an A or ALIAS record to Fibre, proves it is yours */
  verification?: { type: "TXT"; name: string; value: string };
  /** while pending: what is missing */
  error?: string;
  url: string;
  created_at: string;
  active_since?: string;
}

/**
 * A sandbox's custom domains (`sandbox.domains`): serve it, or one of its published ports, at your own domain. Add the
 * domain, point a CNAME record at `target`, and it turns active by itself once the record resolves; the certificate is
 * handled.
 */
export class Domains {
  readonly #client: Fibre;
  readonly #base: string;

  /** @internal */
  constructor(client: Fibre, sandboxId: string) {
    this.#client = client;
    this.#base = `/v1/sandboxes/${sandboxId}/domains`;
  }

  /** Add a domain, for the sandbox's own address or a published `port`; answers the record to add. */
  async add(domain: string, o: { port?: number } = {}): Promise<SandboxDomain> {
    return this.#client.json("POST", this.#base, { body: { domain, ...(o.port !== undefined ? { port: o.port } : {}) } });
  }

  /** The sandbox's domains, each with its status and, while pending, what is missing. */
  async list(): Promise<SandboxDomain[]> {
    return (await this.#client.json<{ domains: SandboxDomain[] }>("GET", this.#base)).domains;
  }

  /** Remove a domain: it stops serving the sandbox at once. */
  async remove(domain: string): Promise<void> {
    await this.#client.json("DELETE", `${this.#base}/${encodeURIComponent(domain)}`);
  }
}
