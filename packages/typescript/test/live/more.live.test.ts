import { chromium } from "playwright-core";
import { afterAll, describe, expect, it } from "vitest";
import { FibreError, Sandbox, Snapshot } from "../../src/index.js";

// snapshots, the browser and the desktop, against a real fibre API (FIBRE_API_KEY, FIBRE_API_URL).
// Every sandbox and snapshot made here carries this run's id and is deleted at the end.
const live = !!(process.env.FIBRE_API_KEY || process.env.FIBRE_TOKEN);
const RUN = `sdk-${Date.now()}`;
const labels = { "sdk-test": RUN };
const snapshots: string[] = [];

// a file and a running program to find again in a copy
async function prepare(sbx: Sandbox): Promise<number> {
  await sbx.files.write("/work/marker.txt", RUN);
  const kept = await sbx.spawn(["python3", "-c", "import time\nwhile True: time.sleep(1)"], { keep: true });
  return kept.pid!;
}

describe.skipIf(!live)("snapshots, browser and desktop against a real API", { timeout: 600_000 }, () => {
  afterAll(async () => {
    for await (const s of Sandbox.list({ labels })) await s.delete().catch(() => {});
    for (const name of snapshots) await (await Snapshot.get(name).catch(() => null))?.delete().catch(() => {});
  });

  for (const runtime of ["standard", "vm"] as const) {
    it(`${runtime}: a snapshot starts copies with the source's files, memory and running programs`, async () => {
      const src = await Sandbox.create({ runtime, labels, lifetime: 1800 });
      const pid = await prepare(src);
      const name = `${RUN}-${runtime}`;
      snapshots.push(name);
      const snap = await src.snapshot({ name });
      expect(snap.name).toBe(name);
      expect(snap.from).toBe(src.id);
      // answered once taken: copies start from it at once, while it is stored
      expect(snap.status).toBe("uploading");
      expect((await Snapshot.list()).some((t) => t.name === name)).toBe(true);

      const copy = await Sandbox.create({ snapshot: name, labels, lifetime: 900 });
      expect(copy.runtime).toBe(runtime);
      expect(await copy.files.read("/work/marker.txt")).toBe(RUN);
      expect((await copy.run(`kill -0 ${pid} && echo running`)).stdout).toBe("running\n");
      expect((await src.run("echo still here")).stdout).toBe("still here\n");
      // then stored, with its size and price
      for (let i = 0; i < 240 && (await snap.refresh()).status === "uploading"; i++) await new Promise((r) => setTimeout(r, 500));
      expect(snap.status).toBe("ready");
      expect(snap.sizeBytes).toBeGreaterThan(0);
      expect(snap.monthlyCostUsd).toBeCloseTo((snap.sizeBytes! / 1e9) * 0.1, 4);

      await copy.delete();
      await src.delete();
      await (await Snapshot.get(name)).delete();
      snapshots.splice(snapshots.indexOf(name), 1);
    });
  }

  it("browser(): Playwright connects, drives a page, and the links are revoked", async () => {
    const sbx = await Sandbox.create({ labels, lifetime: 900 });
    const links = await sbx.browser({ ttl: 600 });
    expect(links.cdpUrl).toMatch(/^wss?:\/\//);
    expect(links.liveViewUrl).toMatch(/^https?:\/\//);
    expect(links.expiresAt.getTime()).toBeGreaterThan(Date.now());

    const browser = await chromium.connectOverCDP(links.cdpUrl);
    const context = browser.contexts()[0];
    const page = context.pages()[0] ?? (await context.newPage());
    await page.setContent("<title>from the sdk</title><h1 id=h>hello</h1>");
    expect(await page.title()).toBe("from the sdk");
    expect(await page.textContent("#h")).toBe("hello");
    await browser.close();

    expect((await fetch(links.liveViewUrl)).status).toBe(200);
    await sbx.closeBrowser();
    const after = await chromium.connectOverCDP(links.cdpUrl, { timeout: 10_000 }).then(
      (b) => b.close().then(() => "connected"),
      () => "refused",
    );
    expect(after).toBe("refused");
    await sbx.delete();
  });

  it('needs: ["browser"] starts it with the browser ready, on vm', async () => {
    const sbx = await Sandbox.create({ needs: ["browser"], labels, lifetime: 600 });
    expect(sbx.runtime).toBe("vm");
    expect(sbx.runtimeReason).toBe("needs:browser");
    expect(sbx.data.browser?.cdp_url).toMatch(/^wss?:\/\//);
    await sbx.delete();
  });

  it("desktop(): a single-use link to a desktop sandbox", async () => {
    const sbx = await Sandbox.create({ needs: ["desktop"], labels, lifetime: 600 });
    expect(sbx.runtime).toBe("vm");
    expect(sbx.data.desktop_url).toBeTruthy();
    const link = await sbx.desktop();
    expect(link.url).toMatch(/^https?:\/\//);
    expect(link.expiresIn).toBe(300);
    expect((await sbx.run("DISPLAY=:1 scrot -o /tmp/s.png && echo shot")).stdout).toBe("shot\n");
    await sbx.delete();
  });

  it("computer: the screen, a zoom, a turn that stops at its first failure, and Claude's calls answered in Claude's format", async () => {
    const sbx = await Sandbox.create({ needs: ["desktop"], labels, lifetime: 600 });
    const png = await sbx.computer.screenshot();
    expect(Array.from(png.slice(1, 4))).toEqual([80, 78, 71]);
    expect(await sbx.computer.screen()).toEqual({ width: 1280, height: 800 });
    const zoom = await sbx.computer.screenshot({ region: [0, 0, 200, 100] });
    expect(new DataView(zoom.buffer, zoom.byteOffset).getUint32(16)).toBe(200);
    await sbx.computer.move(100, 120);
    expect(await sbx.computer.cursor()).toEqual({ x: 100, y: 120 });
    const turn = await sbx.computer.act([{ action: "key", text: "Escape" }, { action: "key", text: "NoSuchKey" }, { action: "left_click" }], { screenshot: true });
    expect(turn.results.map((r) => r.ok)).toEqual([true, false, false]);
    expect(turn.results[2].error).toBe("not_executed");
    expect(turn.screenshot?.width).toBe(1280);
    const claude = [
      { type: "tool_use", id: "t1", name: "left_click", toolset_name: "computer", input: { coordinate: [640, 400] } },
      { type: "tool_use", id: "t2", name: "zoom", toolset_name: "computer", input: { region: [0, 0, 100, 50] } },
      { type: "tool_use", id: "t3", name: "left_click", toolset_name: "computer", input: { coordinate: [9999, 1] } },
      { type: "tool_use", id: "t4", name: "screenshot", toolset_name: "computer", input: {} },
    ];
    const out = await sbx.computer.anthropic(claude);
    expect(out[0].content).toEqual([{ type: "text", text: "OK" }]);
    expect(out[1].content[0].type).toBe("image");
    expect(out[2].is_error).toBe(true);
    expect(out[2].content).toMatch(/outside the 1280x800 screen/);
    expect(out[3].content).toBe("Not executed: an earlier computer action in this turn failed.");
    const oa = await sbx.computer.openai({ call_id: "c1", actions: [{ type: "keypress", keys: ["CTRL", "A"] }, { type: "scroll", x: 640, y: 400, scroll_x: 0, scroll_y: 300 }] });
    expect(oa.output.image_url).toMatch(/^data:image\/png;base64,iVBOR/);
    const gm = await sbx.computer.gemini([{ type: "function_call", name: "click", call_id: "g1", arguments: { x: 500, y: 500 } }, { type: "function_call", name: "hotkey", call_id: "g2", arguments: { keys: ["ctrl", "l"] } }]);
    expect(gm[1].result[1].mime_type).toBe("image/png");
    expect(await sbx.computer.cursor()).toEqual({ x: 640, y: 400 });
    await sbx.delete();
  });

  it("an unknown snapshot is a typed error", async () => {
    const e = await Sandbox.create({ snapshot: `${RUN}-none`, labels }).catch((x) => x);
    expect(e).toBeInstanceOf(FibreError);
    expect(e.status).toBeGreaterThanOrEqual(400);
  });
});
