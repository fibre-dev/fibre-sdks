import { describe, expect, it } from "vitest";
import { Fibre, Sandbox, FibreError } from "../../src/index.js";

const SBX = { id: "sbx-0123456789", status: "running", runtime: "vm", url: "https://x.test", hostname: "x.test", labels: {}, expires_at: "2026-11-20T00:00:00Z", idle_timeout_sec: 300 };
const IMG = { data: "iVBORw0KGgo=", width: 1280, height: 800, media_type: "image/png" };

/** A fake API for the computer calls: answers as the route does; `failAt` fails that action in the desktop, `invalidAt` refuses the batch at that index. */
function desk(o: { failAt?: number; invalidAt?: number } = {}) {
  const batches: any[] = [];
  let failUsed = false;
  const fetchFn = (async (input: string, init: RequestInit = {}) => {
    const url = new URL(input);
    if (url.pathname.endsWith("/computer/screenshot")) {
      return new Response(new Uint8Array([137, 80, 78, 71]), { status: 200, headers: { "content-type": "image/png", "x-screen-width": "1280", "x-screen-height": "800" } });
    }
    const body = JSON.parse(String(init.body));
    batches.push(body);
    if (o.invalidAt !== undefined && body.actions.length > o.invalidAt) {
      return new Response(JSON.stringify({ error: "bad action", code: "invalid_action", field: `actions[${o.invalidAt}].coordinate` }), { status: 400, headers: { "content-type": "application/json" } });
    }
    let failed = false;
    const mayFail = !failUsed && body.actions.length > 0;
    if (mayFail) failUsed = true;
    const results = body.actions.map((a: any, i: number) => {
      if (failed) return { ok: false, error: "not_executed" };
      if (o.failAt === i && mayFail) { failed = true; return { ok: false, error: "(symbol) No such key name 'Nope'. Ignoring it." }; }
      if (a.action === "screenshot" || a.action === "zoom") return { ok: true, image: IMG };
      if (a.action === "cursor_position") return { ok: true, cursor: { x: 3, y: 4 } };
      return { ok: true };
    });
    return new Response(JSON.stringify({ results, ...(body.screenshot ? { screenshot: IMG } : {}), cursor: { x: 1, y: 2 }, screen: { width: 1280, height: 800 } }), { status: 200, headers: { "content-type": "application/json" } });
  }) as unknown as typeof fetch;
  const client = new Fibre({ apiKey: "k", baseUrl: "https://api.test", fetch: fetchFn, maxRetries: 0 });
  return { batches, sbx: new (Sandbox as any)(client, SBX) as Sandbox };
}

describe("computer: plain calls", () => {
  it("click, type, key, scroll, drag, cursor: one action a call, as the API names them", async () => {
    const { sbx, batches } = desk();
    await sbx.computer.click(10, 20, { button: "right" });
    await sbx.computer.click(5, 5, { double: true, modifiers: "shift" });
    await sbx.computer.type("hello");
    await sbx.computer.key("ctrl+s", { repeat: 2 });
    await sbx.computer.scroll("down", { amount: 4, x: 1, y: 2 });
    await sbx.computer.drag([1, 1], [9, 9]);
    expect(await sbx.computer.cursor()).toEqual({ x: 3, y: 4 });
    expect(batches.map((b) => b.actions[0])).toEqual([
      { action: "right_click", coordinate: [10, 20] },
      { action: "double_click", coordinate: [5, 5], text: "shift" },
      { action: "type", text: "hello" },
      { action: "key", text: "ctrl+s", repeat: 2 },
      { action: "scroll", scroll_direction: "down", scroll_amount: 4, coordinate: [1, 2] },
      { action: "left_click_drag", start_coordinate: [1, 1], coordinate: [9, 9] },
      { action: "cursor_position" },
    ]);
  });

  it("a failed action throws with its reason", async () => {
    const { sbx } = desk({ failAt: 0 });
    await expect(sbx.computer.key("Nope")).rejects.toThrow(/Nope/);
  });

  it("screenshot: PNG bytes, and it learns the screen size", async () => {
    const { sbx } = desk();
    const png = await sbx.computer.screenshot({ region: [0, 0, 10, 10] });
    expect(Array.from(png.slice(0, 4))).toEqual([137, 80, 78, 71]);
    expect(await sbx.computer.screen()).toEqual({ width: 1280, height: 800 });
  });
});

describe("computer: Claude's calls", () => {
  const turn = [
    { type: "text", text: "I'll open the menu." },
    { type: "tool_use", id: "t1", name: "left_click", toolset_name: "computer", input: { coordinate: [10, 20] } },
    { type: "tool_use", id: "t2", name: "key", toolset_name: "computer", input: { text: "ctrl+l" } },
    { type: "tool_use", id: "other", name: "get_weather", input: { city: "Paris" } },
    { type: "tool_use", id: "t3", name: "cursor_position", toolset_name: "computer", input: {} },
    { type: "tool_use", id: "t4", name: "screenshot", toolset_name: "computer", input: {} },
  ];

  it("one call for the turn; one tool_result per computer call with toolset_name; images, cursor, OK", async () => {
    const { sbx, batches } = desk();
    const out = await sbx.computer.anthropic(turn);
    expect(batches).toHaveLength(1);
    expect(batches[0].actions).toEqual([{ action: "left_click", coordinate: [10, 20] }, { action: "key", text: "ctrl+l" }, { action: "cursor_position" }, { action: "screenshot" }]);
    expect(out.map((r) => r.tool_use_id)).toEqual(["t1", "t2", "t3", "t4"]);
    expect(out.every((r) => r.type === "tool_result" && r.toolset_name === "computer")).toBe(true);
    expect(out[0].content).toEqual([{ type: "text", text: "OK" }]);
    expect(out[2].content).toEqual([{ type: "text", text: "X=3, Y=4" }]);
    expect(out[3].content[0]).toEqual({ type: "image", source: { type: "base64", media_type: "image/png", data: IMG.data } });
  });

  it("the first failure stops the turn: is_error, then Claude's exact not-executed text", async () => {
    const { sbx } = desk({ failAt: 1 });
    const out = await sbx.computer.anthropic(turn);
    expect(out[0].is_error).toBeUndefined();
    expect(out[1]).toMatchObject({ is_error: true, content: expect.stringContaining("Nope") });
    expect(out[2]).toMatchObject({ is_error: true, content: "Not executed: an earlier computer action in this turn failed." });
    expect(out[3].content).toBe("Not executed: an earlier computer action in this turn failed.");
  });

  it("a call the API refuses: the ones before it run, it fails, the rest are not executed", async () => {
    const { sbx, batches } = desk({ invalidAt: 2 });
    const out = await sbx.computer.anthropic(turn);
    expect(batches[1].actions).toHaveLength(2);
    expect(out.map((r) => !!r.is_error)).toEqual([false, false, true, true]);
    expect(out[2].content).toBe("bad action");
  });

  it("screenshotAfter adds one to the last result when the turn did not end with one", async () => {
    const { sbx, batches } = desk();
    const out = await sbx.computer.anthropic(turn.slice(0, 3), { screenshotAfter: true });
    expect(batches[0].screenshot).toBe(true);
    expect(out[1].content.map((c: any) => c.type)).toEqual(["text", "image"]);
    expect(await desk().sbx.computer.anthropic([{ type: "text", text: "done" }])).toEqual([]);
  });
});

describe("computer: OpenAI's call", () => {
  const call = {
    type: "computer_call", call_id: "call_1", status: "completed",
    actions: [
      { type: "click", button: "left", x: 10, y: 20, keys: ["SHIFT"] },
      { type: "keypress", keys: ["CTRL", "A"] },
      { type: "scroll", x: 5, y: 6, scroll_x: 0, scroll_y: 250 },
      { type: "type", text: "hi" },
      { type: "drag", path: [[1, 1], { x: 2, y: 2 }, [3, 3]] },
      { type: "move", x: 7, y: 8 },
      { type: "click", button: "back", x: 0, y: 0 },
      { type: "screenshot" },
    ],
  };

  it("maps every action, screenshots after, answers computer_call_output", async () => {
    const { sbx, batches } = desk();
    const out = await sbx.computer.openai(call);
    expect(batches[0].screenshot).toBe(true);
    expect(batches[0].actions).toEqual([
      { action: "left_click", coordinate: [10, 20], text: "shift" },
      { action: "key", text: "CTRL+A" },
      { action: "scroll", scroll_direction: "down", scroll_amount: 3, coordinate: [5, 6] },
      { action: "type", text: "hi" },
      { action: "mouse_move", coordinate: [1, 1] }, { action: "left_mouse_down" }, { action: "mouse_move", coordinate: [2, 2] }, { action: "mouse_move", coordinate: [3, 3] }, { action: "left_mouse_up" },
      { action: "mouse_move", coordinate: [7, 8] },
      { action: "key", text: "alt+Left" },
    ]);
    expect(out).toEqual({ type: "computer_call_output", call_id: "call_1", output: { type: "computer_screenshot", image_url: `data:image/png;base64,${IMG.data}` } });
  });

  it("the older single-action form works too", async () => {
    const { sbx, batches } = desk();
    await sbx.computer.openai({ call_id: "c", action: { type: "double_click", x: 1, y: 2 } });
    expect(batches[0].actions).toEqual([{ action: "double_click", coordinate: [1, 2] }]);
  });

  it("pending safety checks: refused without onSafetyCheck, acknowledged when it says yes", async () => {
    const checked = { ...call, pending_safety_checks: [{ id: "cu_1", code: "malicious_instructions", message: "Check this page" }] };
    const { sbx, batches } = desk();
    await expect(sbx.computer.openai(checked)).rejects.toBeInstanceOf(FibreError);
    expect(batches).toHaveLength(0);
    const out = await sbx.computer.openai(checked, { onSafetyCheck: () => true });
    expect(out.acknowledged_safety_checks).toEqual([{ id: "cu_1", code: "malicious_instructions", message: "Check this page" }]);
  });
});

describe("computer: Gemini's calls", () => {
  it("scales 0-999 to the screen, maps the actions, one function_result each with the screenshot on the last", async () => {
    const { sbx, batches } = desk();
    const out = await sbx.computer.gemini([
      { type: "function_call", name: "click", call_id: "a", arguments: { x: 500, y: 500, intent: "open" } },
      { type: "function_call", name: "type", call_id: "b", arguments: { text: "weather", press_enter: true } },
      { functionCall: { name: "hotkey", id: "c", args: { keys: ["ctrl", "t"] } } },
      { type: "function_call", name: "scroll", call_id: "d", arguments: { x: 999, y: 0, direction: "down", magnitude_in_pixels: 600 } },
      { type: "function_call", name: "drag_and_drop", call_id: "e", arguments: { start_x: 0, start_y: 0, end_x: 250, end_y: 750 } },
    ]);
    const turn = batches[batches.length - 1];
    expect(turn.screenshot).toBe(true);
    expect(turn.actions).toEqual([
      { action: "left_click", coordinate: [640, 400] },
      { action: "type", text: "weather" }, { action: "key", text: "Return" },
      { action: "key", text: "ctrl+t" },
      { action: "scroll", scroll_direction: "down", scroll_amount: 6, coordinate: [1279, 0] },
      { action: "left_click_drag", start_coordinate: [0, 0], coordinate: [320, 600] },
    ]);
    expect(out.map((r) => [r.type, r.name, r.call_id])).toEqual([["function_result", "click", "a"], ["function_result", "type", "b"], ["function_result", "hotkey", "c"], ["function_result", "scroll", "d"], ["function_result", "drag_and_drop", "e"]]);
    expect(out[4].result[1]).toEqual({ type: "image", data: IMG.data, mime_type: "image/png" });
    expect(out[0].result).toEqual([{ type: "text", text: "{}" }]);
  });

  it("a failure is reported on its call and the ones after; require_confirmation needs onSafetyCheck", async () => {
    const { sbx } = desk({ failAt: 1 });
    const out = await sbx.computer.gemini([
      { name: "click", call_id: "a", arguments: { x: 1, y: 1 } },
      { name: "press_key", call_id: "b", arguments: { key: "Nope" } },
      { name: "wait", call_id: "c", arguments: {} },
    ]);
    expect(JSON.parse(out[1].result[0].text).error).toContain("Nope");
    expect(JSON.parse(out[2].result[0].text).error).toMatch(/not executed/);
    const confirm = [{ name: "click", call_id: "a", arguments: { x: 1, y: 1, safety_decision: { decision: "require_confirmation", explanation: "Buying something" } } }];
    await expect(desk().sbx.computer.gemini(confirm)).rejects.toThrow(/Buying something/);
    const ok = await desk().sbx.computer.gemini(confirm, { onSafetyCheck: () => true });
    expect(JSON.parse(ok[0].result[0].text).safety_acknowledgement).toBe("true");
  });
});

describe("domains", () => {
  it("add, list and remove, as the API names them", async () => {
    const calls: { method: string; url: string; body: any }[] = [];
    const row = { domain: "app.example.com", port: null, status: "pending", target: "sbx-0123456789--acme.fibre.run", records: [{ type: "CNAME", name: "app.example.com", value: "sbx-0123456789--acme.fibre.run" }], url: "https://app.example.com", created_at: "t" };
    const fetchFn = (async (input: string, init: RequestInit = {}) => {
      calls.push({ method: init.method ?? "GET", url: new URL(input).pathname, body: init.body ? JSON.parse(String(init.body)) : undefined });
      const body = init.method === "GET" ? { domains: [row] } : init.method === "DELETE" ? { domain: row.domain, removed: true } : row;
      return new Response(JSON.stringify(body), { status: init.method === "POST" ? 201 : 200, headers: { "content-type": "application/json" } });
    }) as unknown as typeof fetch;
    const sbx = new (Sandbox as any)(new Fibre({ apiKey: "k", baseUrl: "https://api.test", fetch: fetchFn, maxRetries: 0 }), SBX) as Sandbox;
    expect((await sbx.domains.add("app.example.com", { port: 3000 })).target).toBe(row.target);
    expect((await sbx.domains.list())[0].status).toBe("pending");
    await sbx.domains.remove("app.example.com");
    expect(calls.map((c) => [c.method, c.url, c.body])).toEqual([
      ["POST", "/v1/sandboxes/sbx-0123456789/domains", { domain: "app.example.com", port: 3000 }],
      ["GET", "/v1/sandboxes/sbx-0123456789/domains", undefined],
      ["DELETE", "/v1/sandboxes/sbx-0123456789/domains/app.example.com", undefined],
    ]);
  });
});
