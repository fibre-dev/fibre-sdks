import { afterAll, describe, expect, it } from "vitest";
import { AuthenticationError, Fibre, FibreError, NotFoundError, Sandbox, Secret, TimeoutError } from "../../src/index.js";

// against a real fibre API: FIBRE_API_KEY (and FIBRE_API_URL for another address). Every sandbox made here carries
// a label with this run's id and is deleted at the end.
const live = !!(process.env.FIBRE_API_KEY || process.env.FIBRE_TOKEN);
const RUN = `sdk-${Date.now()}`;
const labels = { "sdk-test": RUN };

describe.skipIf(!live)("the SDK against a real API", { timeout: 300_000 }, () => {
  let sbx: Sandbox;

  afterAll(async () => {
    for await (const s of Sandbox.list({ labels })) await s.delete().catch(() => {});
  });

  it("creates a sandbox", async () => {
    sbx = await Sandbox.create({ labels, lifetime: 1800 });
    expect(sbx.id).toMatch(/^sbx-[0-9a-f]{10}$/);
    expect(sbx.status).toBe("running");
    expect(sbx.runtime).toBe("standard");
    expect(sbx.runtimeReason).toBe("default");
    expect(sbx.url).toMatch(/^https:\/\//);
  });

  it("runs a command and returns its output and exit code", async () => {
    expect(await sbx.run("echo hello; echo careful >&2; exit 3")).toEqual({ exitCode: 3, status: "exited", stdout: "hello\n", stderr: "careful\n" });
    expect((await sbx.run(["python3", "-c", "print(6 * 7)"])).stdout).toBe("42\n");
  });

  it("runs a command longer than 30 seconds", async () => {
    const r = await sbx.run("sleep 35 && echo done");
    expect(r).toMatchObject({ exitCode: 0, stdout: "done\n" });
  });

  it("stops a command past its timeout", async () => {
    await expect(sbx.run("sleep 60", { timeout: 2 })).rejects.toBeInstanceOf(TimeoutError);
  });

  it("spawns a command, follows its output, finds it again by id", async () => {
    const cmd = await sbx.spawn("for i in 1 2 3; do echo line $i; sleep 1; done");
    const seen: string[] = [];
    for await (const chunk of cmd.output()) seen.push(chunk.data);
    expect(seen.join("")).toBe("line 1\nline 2\nline 3\n");
    expect(cmd.status).toBe("exited");
    expect((await sbx.command(cmd.id)).exitCode).toBe(0);
    expect((await sbx.commands()).some((c) => c.id === cmd.id)).toBe(true);
  });

  it("writes to a command's input", async () => {
    const cmd = await sbx.spawn("cat", { stdin: true });
    await cmd.write("from stdin\n");
    await cmd.closeStdin();
    expect((await cmd.wait()).stdout).toBe("from stdin\n");
  });

  it("kills a command", async () => {
    const cmd = await sbx.spawn(["sleep", "300"]);
    expect((await cmd.kill()).status).toBe("killed");
  });

  it("keeps a program running on its own", async () => {
    const cmd = await sbx.spawn(["python3", "-m", "http.server", "8000"], { keep: true });
    expect(cmd.status).toBe("detached");
    expect(cmd.pid).toBeGreaterThan(0);
    expect(cmd.log).toMatch(/^\//);
    expect((await sbx.run(`kill -0 ${cmd.pid} && echo alive`)).stdout).toBe("alive\n");
  });

  it("writes, reads, lists, stats and removes files, binary-safe", async () => {
    const bytes = new Uint8Array(256 * 64).map((_, i) => i % 256);
    expect((await sbx.files.write("/work/blob.bin", bytes)).size).toBe(bytes.length);
    expect(await sbx.files.readBytes("/work/blob.bin")).toEqual(bytes);
    await sbx.files.write("/work/hello.txt", "hello\n");
    expect(await sbx.files.read("/work/hello.txt")).toBe("hello\n");
    expect((await sbx.files.list("/work")).entries.map((e) => e.name).sort()).toEqual(["blob.bin", "hello.txt"]);
    expect((await sbx.files.stat("/work/hello.txt", { checksum: "sha256" })).sha256).toMatch(/^[0-9a-f]{64}$/);
    await sbx.files.remove("/work", { recursive: true });
    await expect(sbx.files.read("/work/hello.txt")).rejects.toMatchObject({ code: "file_not_found" });
  });

  it("finds it again by id and by labels, and updates it", async () => {
    expect((await Sandbox.get(sbx.id)).id).toBe(sbx.id);
    const found: string[] = [];
    for await (const s of Sandbox.list({ labels })) found.push(s.id);
    expect(found).toContain(sbx.id);
    const before = sbx.expiresAt!.getTime();
    await new Promise((r) => setTimeout(r, 1100));
    await sbx.update({ lifetime: 3600, labels: { ...labels, stage: "review" } });
    expect(sbx.expiresAt!.getTime()).toBeGreaterThan(before);
    expect(sbx.labels.stage).toBe("review");
    await sbx.update({ lifetime: null });
    expect(sbx.expiresAt).toBeNull();
    await sbx.update({ lifetime: 1800 });
  });

  it("works the same after the sandbox has slept", async () => {
    await sbx.update({ idleTimeout: 60 });
    const t0 = Date.now();
    while (Date.now() - t0 < 240_000 && (await sbx.refresh()).status !== "standby") await new Promise((r) => setTimeout(r, 5000));
    expect(sbx.status).toBe("standby");
    expect((await sbx.run("echo awake")).stdout).toBe("awake\n");
    expect((await sbx.refresh()).status).toBe("running");
  });

  it("runs on the vm runtime the same way", async () => {
    const vm = await Sandbox.create({ runtime: "vm", labels, lifetime: 900 });
    expect(vm.runtime).toBe("vm");
    expect((await vm.run("echo from a vm")).stdout).toBe("from a vm\n");
    await vm.delete();
  });

  it("answers errors as typed errors with their code", async () => {
    const e = await Sandbox.get("sbx-0000000000").catch((x) => x);
    expect(e).toBeInstanceOf(NotFoundError);
    expect(e).toMatchObject({ code: "sandbox_not_found", status: 404 });
    expect(e.docsUrl).toContain("sandbox_not_found");
    expect(e.requestId).toBeTruthy();
    const refused = await Sandbox.create({ runtime: "standard", needs: ["docker"], labels }).catch((x) => x);
    expect(refused).toBeInstanceOf(FibreError);
    expect(refused.code).toBe("needs_vm");
    const bad = await Sandbox.get(sbx.id, new Fibre({ apiKey: "not-a-key" })).catch((x) => x);
    expect(bad).toBeInstanceOf(AuthenticationError);
  });

  it("gives a direct secret only where it is named", async () => {
    const name = `SDK_TEST_${Date.now()}`;
    const value = `v-${Math.random().toString(36).slice(2)}`;
    const untold = await Secret.set(name, value).catch((x) => x);
    expect(untold.code).toBe("secret_hosts_required");
    const secret = await Secret.set(name, value, { direct: true });
    expect([secret.mode, secret.protected]).toEqual(["direct", false]);
    try {
      expect(JSON.stringify(secret.data)).not.toContain(value);
      expect((await Secret.list()).some((s) => s.name === name)).toBe(true);
      expect((await sbx.run(`printenv ${name} || echo absent`)).stdout).toBe("absent\n");
      expect((await sbx.run(`printenv ${name}`, { secrets: [name] })).stdout).toBe(`${value}\n`);
      const named = await Sandbox.create({ secrets: [name], labels, lifetime: 600 });
      expect(named.secrets).toEqual([name]);
      expect((await named.run(`printenv ${name}`)).stdout).toBe(`${value}\n`);
      await named.delete();
      const e = await Sandbox.create({ secrets: [`${name}_NONE`], labels }).catch((x) => x);
      expect(e).toBeInstanceOf(NotFoundError);
      expect(e.code).toBe("secret_not_found");
    } finally {
      await secret.delete();
    }
  });

  it("a protected secret: the sandbox holds a stand-in, the service gets the value, block and unblock", async () => {
    const name = `SDK_TEST_P_${Date.now()}`;
    const value = `pv${Math.random().toString(36).slice(2)}${Date.now().toString(36)}`;
    const secret = await Secret.set(name, value, { hosts: ["httpbin.org"] });
    try {
      expect([secret.mode, secret.protected, secret.hosts]).toEqual(["protected", true, ["httpbin.org"]]);
      const named = await Sandbox.create({ secrets: [name], labels, lifetime: 600 });
      try {
        const held = (await named.run(`printenv ${name}`)).stdout.trim();
        expect(held).toMatch(/^fibre-standin-/);
        expect(held).not.toContain(value);
        const use = async () => (await named.run(`curl -s -m 20 -o /dev/null -w "%{http_code}" -u "user:$${name}" https://httpbin.org/basic-auth/user/${value}`)).stdout.trim();
        expect(await use()).toBe("200");
        await named.blockSecret(name);
        expect(await use()).not.toBe("200");
        await named.unblockSecret(name);
        expect(await use()).toBe("200");
      } finally {
        await named.delete();
      }
    } finally {
      await secret.delete();
    }
  });

  it("a sandbox's own secret, a secret under another name and a secret as a file", async () => {
    const stamp = Date.now();
    const stored = `SDK_TEST_F_${stamp}`, fileValue = `file-value-${stamp}`, own = `ownvalue${stamp}abcdefgh`;
    const secret = await Secret.set(stored, fileValue, { direct: true });
    try {
      const named = await Sandbox.create({
        secrets: [{ secret: stored, env: "RENAMED" }, { secret: stored, file: "/home/user/.config/sdk-test/key" }],
        secretValues: [{ name: "USER_OWN_KEY", value: own, hosts: ["httpbin.org"] }],
        labels,
        lifetime: 600,
      });
      try {
        expect((await named.run(`echo "$RENAMED"; printenv ${stored} || echo absent`)).stdout).toBe(`${fileValue}\nabsent\n`);
        expect((await named.run("cat /home/user/.config/sdk-test/key; stat -c ' %a' /home/user/.config/sdk-test/key")).stdout).toBe(`${fileValue} 600\n`);
        expect((await named.run("printenv USER_OWN_KEY")).stdout).toMatch(/^fibre-standin-/);
        expect((await named.run(`curl -s -m 20 -o /dev/null -w "%{http_code}" -u "user:$USER_OWN_KEY" https://httpbin.org/basic-auth/user/${own}`)).stdout.trim()).toBe("200");
        const mine = await named.listSecrets();
        expect(mine.find((s) => s.name === "USER_OWN_KEY")).toMatchObject({ mode: "protected", hosts: ["httpbin.org"] });
        expect((await Secret.list()).some((s) => s.name === "USER_OWN_KEY")).toBe(false);
      } finally {
        await named.delete();
      }
    } finally {
      await secret.delete();
    }
  });

  it("deletes it", async () => {
    await sbx.delete();
    await expect(Sandbox.get(sbx.id)).rejects.toBeInstanceOf(NotFoundError);
  });
});
