import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { Fibre, FibreError, NotFoundError, RateLimitError, Sandbox, Secret, ServerError, TimeoutError, VERSION } from "../../src/index.js";

// a fake fetch: answers in order, records every request
type Answer = { status?: number; json?: unknown; text?: string; chunks?: string[] } | Error;
function fake(answers: Answer[]) {
  const calls: { method: string; url: URL; headers: Record<string, string>; body: unknown }[] = [];
  const fetchFn: typeof fetch = (async (input: string, init: RequestInit = {}) => {
    calls.push({ method: init.method ?? "GET", url: new URL(input), headers: init.headers as Record<string, string>, body: init.body });
    const a = answers.shift();
    if (!a) throw new Error(`no answer left for ${init.method} ${input}`);
    if (a instanceof Error) throw a;
    if (a.chunks) {
      const enc = new TextEncoder();
      const stream = new ReadableStream({ start(c) { for (const ch of a.chunks!) c.enqueue(enc.encode(ch)); c.close(); } });
      return new Response(stream, { status: a.status ?? 200, headers: { "content-type": "application/x-ndjson" } });
    }
    const body = a.text ?? (a.json === undefined ? "" : JSON.stringify(a.json));
    return new Response(body, { status: a.status ?? 200, headers: { "content-type": "application/json" } });
  }) as unknown as typeof fetch;
  return { calls, client: (o = {}) => new Fibre({ apiKey: "k", baseUrl: "https://api.test", fetch: fetchFn, maxRetries: 2, ...o }) };
}

const SBX = { id: "sbx-0123456789", status: "running", runtime: "standard", url: "https://x.test", hostname: "x.test", labels: {}, expires_at: "2026-11-20T00:00:00Z", idle_timeout_sec: 300 };
const CMD = { command_id: "c1", command: ["sh", "-c", "x"], status: "running", exit_code: null, started_at: "t", ended_at: null, stdout_bytes: 0, stderr_bytes: 0 };

describe("client", () => {
  it("the version matches package.json", () => {
    expect(VERSION).toBe(JSON.parse(readFileSync(new URL("../../package.json", import.meta.url), "utf8")).version);
  });

  it("takes the key from FIBRE_API_KEY, then FIBRE_TOKEN, and the address from FIBRE_API_URL", () => {
    const saved = { ...process.env };
    try {
      delete process.env.FIBRE_API_KEY;
      process.env.FIBRE_TOKEN = "t";
      process.env.FIBRE_API_URL = "https://elsewhere.test/";
      const c = new Fibre();
      expect(c.baseUrl).toBe("https://elsewhere.test");
      expect(c.url("/v1/x", { a: 1, b: undefined })).toBe("https://elsewhere.test/v1/x?a=1");
    } finally {
      process.env = saved;
    }
  });

  it("refuses to send a request with no key", async () => {
    const saved = { ...process.env };
    delete process.env.FIBRE_API_KEY;
    delete process.env.FIBRE_TOKEN;
    try {
      await expect(new Fibre({ fetch: (() => {}) as never }).json("GET", "/v1/sandboxes")).rejects.toMatchObject({ code: "missing_api_key" });
    } finally {
      process.env = saved;
    }
  });

  it("sends the key and a user agent with the version", async () => {
    const f = fake([{ json: SBX }]);
    await Sandbox.get("sbx-0123456789", f.client());
    expect(f.calls[0].headers.authorization).toBe("Bearer k");
    expect(f.calls[0].headers["user-agent"]).toBe(`fibre-sdk-typescript/${VERSION}`);
  });

  it("turns error answers into typed errors with code, request id and docs url", async () => {
    const f = fake([{ status: 404, json: { error: "No sandbox", code: "sandbox_not_found", request_id: "req_1", docs_url: "https://d/#sandbox_not_found" } }]);
    const e = await Sandbox.get("sbx-0000000000", f.client()).catch((x) => x);
    expect(e).toBeInstanceOf(NotFoundError);
    expect(e).toBeInstanceOf(FibreError);
    expect(e).toMatchObject({ status: 404, code: "sandbox_not_found", requestId: "req_1", docsUrl: "https://d/#sandbox_not_found", message: "No sandbox" });
  });

  it("retries a read on 503 and a dropped connection, and reports retry_after on 429", async () => {
    const f = fake([{ status: 503, json: { error: "busy", code: "x" } }, new TypeError("socket hang up"), { json: SBX }]);
    expect((await Sandbox.get("sbx-0123456789", f.client())).id).toBe("sbx-0123456789");
    expect(f.calls).toHaveLength(3);
    const g = fake([{ status: 429, json: { error: "slow down", code: "rate_limited", retry_after_ms: 120000 } }]);
    const e = await Sandbox.get("sbx-0123456789", g.client()).catch((x) => x);
    expect(e).toBeInstanceOf(RateLimitError);
    expect(e.retryAfter).toBe(120);
    expect(g.calls).toHaveLength(1); // a wait over a minute is the caller's to decide
  });

  it("does not retry a command start; retries a create with the same idempotency key", async () => {
    const f = fake([{ status: 502, json: { error: "x", code: "engine_unreachable" } }]);
    const sbx = new (Sandbox as any)(f.client(), SBX) as Sandbox;
    await expect(sbx.spawn("true")).rejects.toBeInstanceOf(ServerError);
    expect(f.calls).toHaveLength(1);
    const g = fake([{ status: 502, json: { error: "x", code: "engine_unreachable" } }, { status: 201, json: SBX }]);
    await Sandbox.create({ labels: { a: "b" }, idleTimeout: 60 }, g.client());
    expect(g.calls).toHaveLength(2);
    expect(g.calls[0].headers["idempotency-key"]).toBeTruthy();
    expect(g.calls[1].headers["idempotency-key"]).toBe(g.calls[0].headers["idempotency-key"]);
    expect(JSON.parse(g.calls[0].body as string)).toMatchObject({ labels: { a: "b" }, idle_timeout_sec: 60 });
    // the caller's own key, as given: the same job run again gets the same sandbox
    const h = fake([{ status: 201, json: SBX }]);
    await Sandbox.create({ idempotencyKey: "job-42" }, h.client());
    expect(h.calls[0].headers["idempotency-key"]).toBe("job-42");
    expect(JSON.parse(h.calls[0].body as string)).not.toHaveProperty("idempotencyKey");
  });

  it("does not retry a create that failed with 503; the API's `error` is the whole message", async () => {
    const f = fake([{ status: 503, json: { error: "Sandbox started but port 8000 not ready after 120s", code: "engine_error", message: "an internal cause" } }]);
    const e = await Sandbox.create({}, f.client()).catch((x) => x);
    expect(e).toBeInstanceOf(ServerError);
    expect(e.message).toBe("Sandbox started but port 8000 not ready after 120s");
    expect(f.calls).toHaveLength(1);
  });
});

describe("commands", () => {
  it("run starts a command (a string through sh -c) and collects its output from the stream, split anywhere", async () => {
    const f = fake([
      { status: 201, json: CMD },
      { chunks: ['{"stream":"stdout","data":"hel', 'lo\\n","offset":0}\n{"stream":"stderr","data":"warn\\n","offset":0}\n', '{"event":"end","exit_code":3,"status":"exited"}\n'] },
    ]);
    const sbx = new (Sandbox as any)(f.client(), SBX) as Sandbox;
    const r = await sbx.run("echo hello; exit 3");
    expect(r).toEqual({ exitCode: 3, status: "exited", stdout: "hello\n", stderr: "warn\n" });
    expect(f.calls[0].url.pathname).toBe("/v1/sandboxes/sbx-0123456789/commands");
    expect(JSON.parse(f.calls[0].body as string).command).toEqual(["sh", "-c", "echo hello; exit 3"]);
    expect(f.calls[1].url.searchParams.get("follow")).toBe("1");
  });

  it("run is one request when the API streams the start: the started line, the output, the end", async () => {
    const f = fake([
      { status: 201, chunks: [JSON.stringify({ event: "started", ...CMD }) + "\n", '{"stream":"stdout","data":"hi\\n","offset":0}\n{"event":"end","exit_code":0,"status":"exited"}\n'] },
    ]);
    const sbx = new (Sandbox as any)(f.client(), SBX) as Sandbox;
    const r = await sbx.run("echo hi");
    expect(r).toEqual({ exitCode: 0, status: "exited", stdout: "hi\n", stderr: "" });
    expect(f.calls).toHaveLength(1);
    expect(f.calls[0].method).toBe("POST");
    expect(f.calls[0].url.searchParams.get("follow")).toBe("1");
  });

  it("a streamed start that drops picks up with the logs at its offsets", async () => {
    const f = fake([
      { status: 201, chunks: [JSON.stringify({ event: "started", ...CMD }) + "\n", '{"stream":"stdout","data":"abcd","offset":0}\n'] },
      { chunks: ['{"stream":"stdout","data":"ef","offset":4}\n{"event":"end","exit_code":0,"status":"exited"}\n'] },
    ]);
    const sbx = new (Sandbox as any)(f.client(), SBX) as Sandbox;
    const r = await sbx.run(["cat", "x"]);
    expect(r.stdout).toBe("abcdef");
    expect(f.calls[1].url.pathname).toBe("/v1/sandboxes/sbx-0123456789/commands/c1/logs");
    expect(f.calls[1].url.searchParams.get("stdout_offset")).toBe("4");
  });

  it("a streamed start that closes before its first line is a connection error", async () => {
    const f = fake([{ status: 201, chunks: [] }]);
    const sbx = new (Sandbox as any)(f.client(), SBX) as Sandbox;
    await expect(sbx.run("true")).rejects.toMatchObject({ code: "connection_failed" });
  });

  it("output picks up where it left off when the stream drops before the end", async () => {
    const f = fake([
      { status: 201, json: CMD },
      { chunks: ['{"stream":"stdout","data":"ab","offset":0}\n'] },
      { json: CMD },
      { chunks: ['{"stream":"stdout","data":"bc","offset":1}\n{"event":"end","exit_code":0,"status":"exited"}\n'] },
    ]);
    const sbx = new (Sandbox as any)(f.client(), SBX) as Sandbox;
    const r = await sbx.run(["cat", "x"]);
    expect(r.stdout).toBe("abc");
    expect(f.calls[3].url.searchParams.get("stdout_offset")).toBe("2");
  });

  it("binary output is decoded and text split inside a character stays whole", async () => {
    const blob = new Uint8Array([0xff, 0xfe, 0x00, 0x01]);
    const euro = new TextEncoder().encode("€"); // three bytes, split across two lines below
    const b64 = (b: Uint8Array) => btoa(String.fromCharCode(...b));
    const line = (o: object) => JSON.stringify(o) + "\n";
    const f = fake([
      { status: 201, json: CMD },
      { chunks: [
        line({ stream: "stdout", data: b64(blob), encoding: "base64", offset: 0 }),
        line({ stream: "stderr", data: b64(euro.slice(0, 1)), encoding: "base64", offset: 0 }),
        line({ stream: "stderr", data: b64(euro.slice(1)), encoding: "base64", offset: 1 }),
        line({ event: "end", exit_code: 0, status: "exited" }),
      ] },
    ]);
    const sbx = new (Sandbox as any)(f.client(), SBX) as Sandbox;
    const chunks = [];
    for await (const c of (await sbx.spawn("x")).output()) chunks.push(c);
    expect(chunks[0].raw).toEqual(blob);
    expect(chunks.filter((c) => c.stream === "stderr").map((c) => c.data).join("")).toBe("€");
  });

  it("a timeout stops the command and throws", async () => {
    const never = { status: 200, chunks: [] as string[] };
    const slow = (async (input: string, init: RequestInit = {}) => {
      if (input.includes("/logs")) return new Promise((_, reject) => init.signal!.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))));
      if (input.endsWith("/kill")) return new Response(JSON.stringify({ ...CMD, status: "killed" }), { status: 200 });
      return new Response(JSON.stringify(CMD), { status: 201 });
    }) as unknown as typeof fetch;
    void never;
    const sbx = new (Sandbox as any)(new Fibre({ apiKey: "k", baseUrl: "https://api.test", fetch: slow }), SBX) as Sandbox;
    await expect(sbx.run("sleep 100", { timeout: 0.2 })).rejects.toBeInstanceOf(TimeoutError);
  });
});

describe("sandboxes and files", () => {
  it("published ports: sent on create and update, their addresses read back", async () => {
    const urls = { "3000": "https://sbx-0123456789-3000--o.fibre.run" };
    const f = fake([{ status: 201, json: { ...SBX, public_ports: [3000], port_urls: urls } }, { json: { ...SBX, public_ports: [], port_urls: {} } }]);
    const sbx = await Sandbox.create({ publicPorts: [3000] }, f.client());
    expect(JSON.parse(f.calls[0].body as string)).toMatchObject({ public_ports: [3000] });
    expect(sbx.publicPorts).toEqual([3000]);
    expect(sbx.portUrl(3000)).toBe(urls["3000"]);
    expect(sbx.portUrl(5173)).toBeUndefined();
    await sbx.update({ publicPorts: [] });
    expect(f.calls[1].method).toBe("PATCH");
    expect(JSON.parse(f.calls[1].body as string)).toEqual({ public_ports: [] });
    expect(sbx.publicPorts).toEqual([]);
    expect(new (Sandbox as any)(f.client(), SBX).publicPorts).toEqual([]);
  });

  it("resize: size and restart sent, the new size and how it applied read back", async () => {
    const f = fake([{ json: { ...SBX, size: "medium", resize: { applied: "live" } } }]);
    const sbx = new (Sandbox as any)(f.client(), { ...SBX, size: "small" }) as Sandbox;
    expect(sbx.size).toBe("small");
    await sbx.update({ size: "medium" });
    expect(JSON.parse(f.calls[0].body as string)).toEqual({ size: "medium" });
    expect(sbx.size).toBe("medium");
    expect((sbx.data as any).resize).toEqual({ applied: "live" });
    const g = fake([{ json: { ...SBX, size: "large", resize: { applied: "restarted" } } }]);
    await new (Sandbox as any)(g.client(), SBX).update({ size: "large", restart: true });
    expect(JSON.parse(g.calls[0].body as string)).toEqual({ size: "large", restart: true });
  });

  it("list follows the pages and passes labels", async () => {
    const f = fake([{ json: { sandboxes: [SBX], next_cursor: "n1" } }, { json: { sandboxes: [{ ...SBX, id: "sbx-1111111111" }], next_cursor: null } }]);
    const ids: string[] = [];
    for await (const s of Sandbox.list({ labels: { team: "docs" } }, f.client())) ids.push(s.id);
    expect(ids).toEqual(["sbx-0123456789", "sbx-1111111111"]);
    expect(f.calls[0].url.searchParams.get("label.team")).toBe("docs");
    expect(f.calls[1].url.searchParams.get("cursor")).toBe("n1");
  });

  it("files.write sends the bytes as they are, to the path", async () => {
    const f = fake([{ json: { path: "/w/a.bin", size: 3, sha256: "h" } }]);
    const sbx = new (Sandbox as any)(f.client(), SBX) as Sandbox;
    await sbx.files.write("/w/a.bin", new Uint8Array([0, 1, 2]));
    expect(f.calls[0].method).toBe("PUT");
    expect(f.calls[0].url.searchParams.get("path")).toBe("/w/a.bin");
    expect(f.calls[0].body).toEqual(new Uint8Array([0, 1, 2]));
  });

  it("hooks around sleep: on create, read back, changed and taken away on update", async () => {
    const withHooks = { ...SBX, hooks: { before_sleep: "make save", after_wake: "make reconnect" } };
    const f = fake([{ json: withHooks }, { json: { ...withHooks, hooks: { before_sleep: "make save" } } }, { json: { ...SBX, hooks: null } }]);
    const sbx = await Sandbox.create({ hooks: { beforeSleep: "make save", afterWake: "make reconnect" } }, f.client());
    expect(JSON.parse(f.calls[0].body as string).hooks).toEqual({ before_sleep: "make save", after_wake: "make reconnect" });
    expect(sbx.hooks).toEqual({ beforeSleep: "make save", afterWake: "make reconnect" });
    await sbx.update({ hooks: { afterWake: null } });
    expect(JSON.parse(f.calls[1].body as string)).toEqual({ hooks: { after_wake: null } });
    expect(sbx.hooks).toEqual({ beforeSleep: "make save" });
    await sbx.update({ hooks: null });
    expect(JSON.parse(f.calls[2].body as string)).toEqual({ hooks: null });
    expect(sbx.hooks).toEqual({});
  });

  it("sessions: made on the server, opened in the page with the session's token and address; revoke all", async () => {
    const sess = { id: SBX.id, token: "fb_live_session", api_url: "https://api.example.test", expires_at: "2030-01-01T00:00:00.000Z" };
    const f = fake([{ json: SBX }, { status: 201, json: sess }, { json: { id: SBX.id, revoked: 1 } }]);
    const sbx = await Sandbox.create({}, f.client());
    expect(await sbx.session({ expiresIn: 600 })).toEqual(sess);
    expect(JSON.parse(f.calls[1].body as string)).toEqual({ expires_in_sec: 600 });
    expect(f.calls[1].url.pathname).toBe(`/v1/sandboxes/${SBX.id}/sessions`);
    expect(await sbx.revokeSessions()).toBe(1);
    const seen: { url: string; auth: string }[] = [];
    const orig = globalThis.fetch;
    globalThis.fetch = (async (input: any, init: any) => {
      seen.push({ url: String(input), auth: init.headers.authorization });
      return new Response(JSON.stringify(SBX), { status: 200, headers: { "content-type": "application/json" } });
    }) as any;
    try {
      const inPage = await Sandbox.fromSession(sess);
      expect(inPage.id).toBe(SBX.id);
      expect(seen[0]).toEqual({ url: `https://api.example.test/v1/sandboxes/${SBX.id}`, auth: "Bearer fb_live_session" });
    } finally {
      globalThis.fetch = orig;
    }
  });

  it("embed links: the body in the API's names, the answer in the SDK's; revoke all", async () => {
    const link = { id: SBX.id, view: "desktop", url: "https://example.test/v1/embed/x", origins: ["https://app.example.com"], read_only: true, expires_at: "2030-01-01T00:00:00.000Z" };
    const f = fake([{ json: SBX }, { status: 201, json: link }, { status: 201, json: { ...link, view: "preview", read_only: false, expires_at: null } }, { json: { id: SBX.id, revoked: 2 } }]);
    const sbx = await Sandbox.create({}, f.client());
    const e = await sbx.embed({ view: "desktop", origins: ["https://app.example.com"], readOnly: true, expiresIn: 600 });
    expect(f.calls[1].url.pathname).toBe(`/v1/sandboxes/${SBX.id}/embed`);
    expect(JSON.parse(f.calls[1].body as string)).toEqual({ view: "desktop", origins: ["https://app.example.com"], expires_in_sec: 600, read_only: true });
    expect([e.url, e.readOnly, e.expiresAt?.toISOString()]).toEqual([link.url, true, link.expires_at]);
    expect((await sbx.embed({ view: "preview", origins: ["https://app.example.com"] })).expiresAt).toBeNull();
    expect(await sbx.revokeEmbeds()).toBe(2);
    expect(f.calls[3].method).toBe("DELETE");
  });

  it("named commands that restart: spawn sends name, restart (kept) and max_restarts; found again by name", async () => {
    const named = { ...CMD, command_id: "c2", status: "detached", name: "web", restart: true, alive: true, restarts: 2, last_exit: 1 };
    const f = fake([{ json: SBX }, { status: 201, json: named }, { json: named }]);
    const sbx = await Sandbox.create({}, f.client());
    const c = await sbx.spawn("npm run dev", { name: "web", restart: true, maxRestarts: 5 });
    expect(JSON.parse(f.calls[1].body as string)).toMatchObject({ name: "web", restart: true, keep: true, max_restarts: 5 });
    expect([c.name, c.alive, c.restarts]).toEqual(["web", true, 2]);
    await sbx.command("web");
    expect(f.calls[2].url.pathname).toBe(`/v1/sandboxes/${SBX.id}/commands/web`);
    const plain = fake([{ json: SBX }, { status: 201, json: CMD }]);
    await (await Sandbox.create({}, plain.client())).spawn("true");
    const body = JSON.parse(plain.calls[1].body as string);
    expect(["name", "restart", "max_restarts", "keep"].filter((k) => k in body)).toEqual([]);
  });

  it("secrets: named on create and on a command, and set / list / get / delete", async () => {
    const info = { name: "OPENAI_API_KEY", version: 1, created_at: "2026-11-21T00:00:00Z", updated_at: "2026-11-21T00:00:00Z" };
    const f = fake([{ json: { ...SBX, secrets: ["OPENAI_API_KEY"] } }, { json: CMD }, { status: 201, json: info }, { json: { secrets: [info] } }, { json: info }, { json: { name: "OPENAI_API_KEY", deleted: true } }]);
    const c = f.client();
    const sbx = await Sandbox.create({ secrets: ["OPENAI_API_KEY"] }, c);
    expect(JSON.parse(f.calls[0].body as string).secrets).toEqual(["OPENAI_API_KEY"]);
    expect(sbx.secrets).toEqual(["OPENAI_API_KEY"]);
    await sbx.spawn("env", { secrets: ["DB_PASSWORD"] });
    expect(JSON.parse(f.calls[1].body as string).secrets).toEqual(["DB_PASSWORD"]);
    const s = await Secret.set("OPENAI_API_KEY", "sk-1", c);
    expect(JSON.parse(f.calls[2].body as string)).toEqual({ name: "OPENAI_API_KEY", value: "sk-1" });
    expect([s.name, s.version]).toEqual(["OPENAI_API_KEY", 1]);
    expect((await Secret.list(c)).map((x) => x.name)).toEqual(["OPENAI_API_KEY"]);
    await (await Secret.get("OPENAI_API_KEY", c)).delete();
    expect([f.calls[5].method, f.calls[5].url.pathname]).toEqual(["DELETE", "/v1/secrets/OPENAI_API_KEY"]);
  });


  it("protected secrets: hosts, headers and direct on set, what a secret says of itself, block and unblock on a sandbox", async () => {
    const prot = { name: "STRIPE_SECRET_KEY", mode: "protected", hosts: ["api.stripe.com"], headers: [], version: 1, last_used_at: "2026-12-30T10:00:00Z", created_at: "2026-12-30T09:00:00Z", updated_at: "2026-12-30T09:00:00Z" };
    const shop = { ...prot, name: "SHOP_TOKEN", hosts: ["acme.myshopify.com"], headers: ["x-shopify-access-token"], last_used_at: null };
    const direct = { ...prot, name: "DATABASE_URL", mode: "direct", hosts: [], last_used_at: null };
    const used = { name: "STRIPE_SECRET_KEY", mode: "protected", hosts: ["api.stripe.com"], headers: [], blocked: false, requests: 7, refused: 1, last_used_at: "2026-12-30T10:00:00Z" };
    const f = fake([{ status: 201, json: prot }, { status: 201, json: shop }, { status: 201, json: direct }, { status: 201, json: prot }, { json: SBX }, { json: { blocked: true } }, { json: { blocked: false } }, { json: { id: SBX.id, secrets: [used] } }]);
    const c = f.client();
    const a = await Secret.set("STRIPE_SECRET_KEY", "sk_live_1", { hosts: ["api.stripe.com"] }, c);
    expect(JSON.parse(f.calls[0].body as string)).toEqual({ name: "STRIPE_SECRET_KEY", value: "sk_live_1", hosts: ["api.stripe.com"] });
    expect([a.mode, a.protected, a.hosts, a.headers, a.lastUsedAt?.toISOString()]).toEqual(["protected", true, ["api.stripe.com"], [], "2026-12-30T10:00:00.000Z"]);
    const b = await Secret.set("SHOP_TOKEN", "shpat_1", { hosts: ["acme.myshopify.com"], headers: ["x-shopify-access-token"] }, c);
    expect(JSON.parse(f.calls[1].body as string).headers).toEqual(["x-shopify-access-token"]);
    expect([b.headers, b.lastUsedAt]).toEqual([["x-shopify-access-token"], null]);
    const d = await Secret.set("DATABASE_URL", "postgres://…", { direct: true }, c);
    expect(JSON.parse(f.calls[2].body as string)).toEqual({ name: "DATABASE_URL", value: "postgres://…", direct: true });
    expect([d.mode, d.protected]).toEqual(["direct", false]);
    // the client alone as the third argument still works, and sends nothing but the name and the value
    await Secret.set("STRIPE_SECRET_KEY", "sk_live_2", c);
    expect(JSON.parse(f.calls[3].body as string)).toEqual({ name: "STRIPE_SECRET_KEY", value: "sk_live_2" });
    const sbx = await Sandbox.get(SBX.id, c);
    await sbx.blockSecret("STRIPE_SECRET_KEY");
    await sbx.unblockSecret("STRIPE_SECRET_KEY");
    expect([f.calls[5].method, f.calls[5].url.pathname]).toEqual(["POST", `/v1/sandboxes/${SBX.id}/secrets/STRIPE_SECRET_KEY/block`]);
    expect([f.calls[6].method, f.calls[6].url.pathname]).toEqual(["DELETE", `/v1/sandboxes/${SBX.id}/secrets/STRIPE_SECRET_KEY/block`]);
    const g = fake([{ json: SBX }]);
    await Sandbox.create({ secrets: ["A", { secret: "B", env: "C" }, { secret: "K", file: "/home/user/k" }], secretValues: [{ name: "USER_KEY", value: "u", hosts: ["api.example.com"] }] }, g.client());
    const sent = JSON.parse(g.calls[0].body as string);
    expect(sent.secrets).toEqual(["A", { secret: "B", env: "C" }, { secret: "K", file: "/home/user/k" }]);
    expect(sent.secret_values).toEqual([{ name: "USER_KEY", value: "u", hosts: ["api.example.com"] }]);
    const mine = await sbx.listSecrets();
    expect([f.calls[7].method, f.calls[7].url.pathname]).toEqual(["GET", `/v1/sandboxes/${SBX.id}/secrets`]);
    expect([mine[0].name, mine[0].requests, mine[0].refused, mine[0].blocked]).toEqual(["STRIPE_SECRET_KEY", 7, 1, false]);
  });
  it("what a secret may be used for: rules on set, update without the value, a sandbox narrowing them", async () => {
    const base = { name: "GITHUB_TOKEN", mode: "protected", hosts: ["github.com", "api.github.com"], headers: [], version: 1, last_used_at: null, created_at: "2026-12-30T09:00:00Z", updated_at: "2026-12-30T09:00:00Z" };
    const ro = { ...base, read_only: true, allow: ["POST /repos/acme/app/issues"], deny: [] };
    const f = fake([{ status: 201, json: ro }, { json: { ...ro, read_only: false, allow: [], deny: ["DELETE /**"] } }, { json: { ...ro, allow: [] } }, { json: SBX }]);
    const c = f.client();
    const s = await Secret.set("GITHUB_TOKEN", "ghp_1", { readOnly: true, allow: ["POST /repos/acme/app/issues"] }, c);
    expect(JSON.parse(f.calls[0].body as string)).toEqual({ name: "GITHUB_TOKEN", value: "ghp_1", read_only: true, allow: ["POST /repos/acme/app/issues"] });
    expect([s.readOnly, s.allow, s.deny]).toEqual([true, ["POST /repos/acme/app/issues"], []]);
    // each field given replaces; the value is never sent
    const u = await Secret.update("GITHUB_TOKEN", { readOnly: false, allow: [], deny: ["DELETE /**"] }, c);
    expect([f.calls[1].method, f.calls[1].url.pathname, JSON.parse(f.calls[1].body as string)]).toEqual(["PATCH", "/v1/secrets/GITHUB_TOKEN", { read_only: false, allow: [], deny: ["DELETE /**"] }]);
    expect([u.readOnly, u.allow, u.deny]).toEqual([false, [], ["DELETE /**"]]);
    await s.update({ allow: [] });
    expect(JSON.parse(f.calls[2].body as string)).toEqual({ allow: [] });
    expect([s.readOnly, s.allow]).toEqual([true, []]);
    // a secret from before rules existed answers none
    expect([new Secret(c, base as any).readOnly, new Secret(c, base as any).allow, new Secret(c, base as any).deny]).toEqual([false, [], []]);
    await Sandbox.create(
      {
        secrets: ["A", { secret: "GITHUB_TOKEN", readOnly: true, deny: ["* /repos/acme/secret/**"] }],
        secretValues: [{ name: "USER_KEY", value: "u", hosts: ["api.example.com"], allow: ["POST /v1/messages"], readOnly: false }],
      },
      c,
    );
    const sent = JSON.parse(f.calls[3].body as string);
    expect(sent.secrets).toEqual(["A", { secret: "GITHUB_TOKEN", read_only: true, deny: ["* /repos/acme/secret/**"] }]);
    expect(sent.secret_values).toEqual([{ name: "USER_KEY", value: "u", hosts: ["api.example.com"], allow: ["POST /v1/messages"], read_only: false }]);
  });
  it("caps: the most requests a sandbox may send with a secret, set, read and taken off", async () => {
    const base = { name: "OPENAI_API_KEY", mode: "protected", hosts: ["api.openai.com"], headers: [], read_only: false, allow: [], deny: [], version: 1, last_used_at: null, created_at: "2026-12-30T09:00:00Z", updated_at: "2026-12-30T09:00:00Z" };
    const f = fake([{ status: 201, json: { ...base, per_minute: 60, per_day: 5000 } }, { json: { ...base, per_minute: null, per_day: 5000 } }, { json: SBX }]);
    const c = f.client();
    const s = await Secret.set("OPENAI_API_KEY", "sk-1", { perMinute: 60, perDay: 5000 }, c);
    expect(JSON.parse(f.calls[0].body as string)).toEqual({ name: "OPENAI_API_KEY", value: "sk-1", per_minute: 60, per_day: 5000 });
    expect([s.perMinute, s.perDay]).toEqual([60, 5000]);
    await s.update({ perMinute: null });
    expect(JSON.parse(f.calls[1].body as string)).toEqual({ per_minute: null });
    expect([s.perMinute, s.perDay]).toEqual([null, 5000]);
    await Sandbox.create({ secrets: [{ secret: "OPENAI_API_KEY", perMinute: 10 }] }, c);
    expect(JSON.parse(f.calls[2].body as string).secrets).toEqual([{ secret: "OPENAI_API_KEY", per_minute: 10 }]);
  });
  it("checkpoints and rewind: save a sandbox, list its save points, go back to one", async () => {
    const cp = { name: "before-migration", why: "user", note: null, created_at: "2026-12-30T09:00:00Z" };
    const f = fake([{ json: SBX }, { status: 201, json: { id: SBX.id, ...cp } }, { status: 201, json: { id: SBX.id, ...cp, name: "cp-1" } }, { json: { id: SBX.id, checkpoints: [cp] } }, { json: { id: SBX.id, rewound_to: cp, undo: "cp-2", status: "running" } }, { json: { id: SBX.id, rewound_to: cp, undo: null, status: "running" } }, { json: { deleted: true } }]);
    const sbx = await Sandbox.get(SBX.id, f.client());
    expect((await sbx.checkpoint("before-migration")).name).toBe("before-migration");
    expect([f.calls[1].method, f.calls[1].url.pathname, JSON.parse(f.calls[1].body as string)]).toEqual(["POST", `/v1/sandboxes/${SBX.id}/checkpoints`, { name: "before-migration" }]);
    expect((await sbx.checkpoint({ note: "all well" })).name).toBe("cp-1");
    expect(JSON.parse(f.calls[2].body as string)).toEqual({ note: "all well" });
    expect((await sbx.checkpoints()).map((c) => c.name)).toEqual(["before-migration"]);
    const r = await sbx.rewind("before-migration");
    expect([f.calls[4].url.pathname, JSON.parse(f.calls[4].body as string), r.rewound_to.name, r.undo]).toEqual([`/v1/sandboxes/${SBX.id}/rewind`, { to: "before-migration" }, "before-migration", "cp-2"]);
    await sbx.rewind();
    expect(JSON.parse(f.calls[5].body as string)).toEqual({});
    await sbx.deleteCheckpoint("before-migration");
    expect([f.calls[6].method, f.calls[6].url.pathname]).toEqual(["DELETE", `/v1/sandboxes/${SBX.id}/checkpoints/before-migration`]);
  });
  it("schedules: add one, list them, run one now, delete one", async () => {
    const s = { id: "0b0e2f6e-1111-4222-8333-444455556666", cron: "0 7 * * 1-5", timezone: "Europe/Paris", command: "npm run report", cwd: null, secrets: [], next_run_at: "2027-01-04T06:00:00Z", last_run: null, created_at: "2026-12-31T00:00:00Z" };
    const f = fake([{ json: SBX }, { status: 201, json: { schedule: s } }, { json: { schedules: [s] } }, { status: 202, json: { schedule: { ...s, last_run: { at: "x", status: "running", exit_code: null, output: "", error: null } } } }, { json: { id: s.id, deleted: true } }]);
    const sbx = await Sandbox.get(SBX.id, f.client());
    const made = await sbx.schedule({ cron: "0 7 * * 1-5", command: "npm run report", timezone: "Europe/Paris" });
    expect([f.calls[1].method, f.calls[1].url.pathname, JSON.parse(f.calls[1].body as string)]).toEqual(["POST", `/v1/sandboxes/${SBX.id}/schedules`, { cron: "0 7 * * 1-5", command: "npm run report", timezone: "Europe/Paris" }]);
    expect(made.next_run_at).toBe("2027-01-04T06:00:00Z");
    expect((await sbx.schedules()).map((x) => x.cron)).toEqual(["0 7 * * 1-5"]);
    expect((await sbx.runSchedule(s.id)).last_run?.status).toBe("running");
    expect([f.calls[3].method, f.calls[3].url.pathname]).toEqual(["POST", `/v1/sandboxes/${SBX.id}/schedules/${s.id}/run`]);
    await sbx.deleteSchedule(s.id);
    expect([f.calls[4].method, f.calls[4].url.pathname]).toEqual(["DELETE", `/v1/sandboxes/${SBX.id}/schedules/${s.id}`]);
  });

  it("stats of one and of all (by labels), and activity with its page", async () => {
    const st = { id: SBX.id, name: "my-app", status: "running", runtime: "standard", vcpus: 2, awake_since: "2026-12-30T09:00:00Z", awake_seconds: 60, cpu_percent: 166.6, memory_mb: 720, memory_limit_mb: 4096, disk_mb: 300, network_rx_bytes: 6494, network_tx_bytes: 1823, cost: { this_wake: 0.0004, today: 0.01, total: 0.43 } };
    const item = { at: "2026-12-30T09:00:00Z", kind: "woke", reason: "request", text: "woke: a request to its address" };
    const f = fake([{ json: { sandboxes: [st] } }, { json: SBX }, { json: st }, { json: { id: SBX.id, activity: [item], has_more: false } }]);
    const c = f.client();
    const all = await Sandbox.listStats({ labels: { team: "a" } }, c);
    expect([f.calls[0].method, f.calls[0].url.pathname, f.calls[0].url.searchParams.get("label.team"), all[0].cpu_percent]).toEqual(["GET", "/v1/sandboxes/stats", "a", 166.6]);
    const sbx = await Sandbox.get(SBX.id, c);
    const s = await sbx.stats();
    expect([f.calls[2].url.pathname, s.cost.total, s.memory_mb]).toEqual([`/v1/sandboxes/${SBX.id}/stats`, 0.43, 720]);
    const a = await sbx.activity({ limit: 10, before: "2026-12-31T00:00:00Z" });
    expect([f.calls[3].url.pathname, f.calls[3].url.searchParams.get("limit"), f.calls[3].url.searchParams.get("before"), a[0].text]).toEqual([`/v1/sandboxes/${SBX.id}/activity`, "10", "2026-12-31T00:00:00Z", "woke: a request to its address"]);
  });

  it("private addresses: private on create and update; share makes a link, links lists them, revokeLink stops one", async () => {
    const info = { id: "0b0e2f6e-1111-4222-8333-444455556666", port: null, note: "for Sam", expires_at: "2026-12-31T09:00:00Z", last_used_at: null, created_at: "2026-12-30T09:00:00Z" };
    const made = { ...info, token: "fl_abcdefghijklmnopqrstuvwxyzABCDEF", url: "https://sbx-0000000001--acme.fibre.run/?fibre_link=fl_abcdefghijklmnopqrstuvwxyzABCDEF", private: true };
    const f = fake([{ status: 201, json: { ...SBX, private: true } }, { status: 201, json: made }, { status: 201, json: { ...made, port: 3000 } }, { json: { id: SBX.id, private: true, links: [info] } }, { json: { id: SBX.id, link: info.id, revoked: true } }, { json: { ...SBX, private: false } }]);
    const sbx = await Sandbox.create({ private: true }, f.client());
    expect(JSON.parse(f.calls[0].body as string)).toEqual({ private: true });
    expect(sbx.private).toBe(true);
    const link = await sbx.share({ note: "for Sam" });
    expect([f.calls[1].method, f.calls[1].url.pathname, JSON.parse(f.calls[1].body as string)]).toEqual(["POST", `/v1/sandboxes/${SBX.id}/links`, { note: "for Sam" }]);
    expect([link.url, link.token, link.port]).toEqual([made.url, made.token, null]);
    expect((await sbx.share({ port: 3000, expiresIn: 3600 })).port).toBe(3000);
    expect(JSON.parse(f.calls[2].body as string)).toEqual({ port: 3000, expires_in_sec: 3600 });
    expect((await sbx.links()).map((l) => [l.id, l.note])).toEqual([[info.id, "for Sam"]]);
    await sbx.revokeLink(info.id);
    expect([f.calls[4].method, f.calls[4].url.pathname]).toEqual(["DELETE", `/v1/sandboxes/${SBX.id}/links/${info.id}`]);
    await sbx.update({ private: false });
    expect([f.calls[5].method, JSON.parse(f.calls[5].body as string), sbx.private]).toEqual(["PATCH", { private: false }, false]);
  });

  it("adopt: a sandbox becomes what another one is now", async () => {
    const cp = { name: "cp-4", why: "rewind", note: "kept from sbx-0000000002", created_at: "2026-12-30T09:00:00Z" };
    const f = fake([{ json: SBX }, { json: { ...SBX, id: "sbx-0000000002" } }, { json: { id: SBX.id, adopted_from: "sbx-0000000002", checkpoint: cp, undo: "cp-3", status: "running" } }, { json: { id: SBX.id, adopted_from: "sbx-0000000002", checkpoint: cp, undo: null, status: "running" } }]);
    const c = f.client();
    const sbx = await Sandbox.get(SBX.id, c);
    const other = await Sandbox.get("sbx-0000000002", c);
    const r = await sbx.adopt(other);
    expect([f.calls[2].method, f.calls[2].url.pathname, JSON.parse(f.calls[2].body as string)]).toEqual(["POST", `/v1/sandboxes/${SBX.id}/adopt`, { from: "sbx-0000000002" }]);
    expect([r.adopted_from, r.checkpoint.name, r.undo]).toEqual(["sbx-0000000002", "cp-4", "cp-3"]);
    await sbx.adopt("sbx-0000000002");
    expect(JSON.parse(f.calls[3].body as string)).toEqual({ from: "sbx-0000000002" });
  });
  it("the request log: a sandbox's requests with its secrets, filtered", async () => {
    const line = { at: "2026-12-30T09:15:41.000Z", secret: "GITHUB_TOKEN", method: "DELETE", host: "api.github.com", path: "/repos/acme/app", kind: null, status: 403, refused: "rule", reason: "this secret is read-only here" };
    const f = fake([{ json: SBX }, { json: { id: SBX.id, requests: [line], has_more: false } }, { json: { id: SBX.id, requests: [], has_more: false } }]);
    const sbx = await Sandbox.get(SBX.id, f.client());
    const log = await sbx.secretLog({ name: "GITHUB_TOKEN", refused: true, since: new Date("2026-12-30T09:00:00Z"), limit: 50 });
    expect([f.calls[1].method, f.calls[1].url.pathname]).toEqual(["GET", `/v1/sandboxes/${SBX.id}/secrets/log`]);
    expect(Object.fromEntries(f.calls[1].url.searchParams)).toEqual({ name: "GITHUB_TOKEN", refused: "1", since: "2026-12-30T09:00:00.000Z", limit: "50" });
    expect([log[0].secret, log[0].refused, log[0].reason]).toEqual(["GITHUB_TOKEN", "rule", "this secret is read-only here"]);
    expect(await sbx.secretLog()).toEqual([]);
    expect(f.calls[2].url.search).toBe("");
  });
  it("lifetime: none means kept until deleted; update sets one or removes it with null", async () => {
    const f = fake([{ json: { ...SBX, expires_at: null } }, { json: SBX }, { json: { ...SBX, expires_at: null } }, { json: SBX }]);
    const sbx = await Sandbox.create({}, f.client());
    expect(sbx.expiresAt).toBeNull();
    await sbx.update({ lifetime: 7200 });
    expect(JSON.parse(f.calls[1].body as string)).toEqual({ lifetime_sec: 7200 });
    expect(sbx.expiresAt?.toISOString()).toBe("2026-11-20T00:00:00.000Z");
    await sbx.update({ lifetime: null });
    expect(JSON.parse(f.calls[2].body as string)).toEqual({ lifetime_sec: null });
    expect(sbx.expiresAt).toBeNull();
    await sbx.update({ idleTimeout: 60 });
    expect(JSON.parse(f.calls[3].body as string)).toEqual({ idle_timeout_sec: 60 });
  });
});
