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

  it("an unknown snapshot is a typed error", async () => {
    const e = await Sandbox.create({ snapshot: `${RUN}-none`, labels }).catch((x) => x);
    expect(e).toBeInstanceOf(FibreError);
    expect(e.status).toBeGreaterThanOrEqual(400);
  });
});
