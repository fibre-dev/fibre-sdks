import type { Fibre } from "./client.js";
import { FibreError } from "./errors.js";

/** A point on the screen, in pixels from the top left. */
export type Point = [x: number, y: number];

/** One action on the desktop. The names and fields are those of Claude's computer-use tool. */
export type ComputerAction =
  | { action: "screenshot" }
  | { action: "zoom"; region: [x0: number, y0: number, x1: number, y1: number] }
  | { action: "left_click" | "right_click" | "middle_click" | "double_click" | "triple_click"; coordinate?: Point; text?: string }
  | { action: "left_click_drag"; start_coordinate: Point; coordinate: Point; text?: string }
  | { action: "mouse_move"; coordinate: Point }
  | { action: "left_mouse_down" | "left_mouse_up" | "cursor_position" }
  | { action: "scroll"; scroll_direction: "up" | "down" | "left" | "right"; scroll_amount: number; coordinate?: Point; text?: string }
  | { action: "type"; text: string }
  | { action: "key"; text: string; repeat?: number }
  | { action: "hold_key"; text: string; duration: number }
  | { action: "key_down" | "key_up"; text: string }
  | { action: "wait"; duration: number };

/** A PNG of the screen, or of a region of it. */
export interface ScreenImage {
  /** base64 */
  data: string;
  width: number;
  height: number;
  media_type: "image/png";
}

export interface ComputerActionResult {
  ok: boolean;
  /** screenshot and zoom */
  image?: ScreenImage;
  /** cursor_position */
  cursor?: { x: number; y: number };
  /** why it failed; `not_executed` when an earlier action in the same call failed */
  error?: string;
}

export interface ComputerResult {
  /** one per action, in order */
  results: ComputerActionResult[];
  /** after the actions, when asked */
  screenshot?: ScreenImage;
  cursor?: { x: number; y: number };
  screen: { width: number; height: number };
}

/** A safety check a model asks you to confirm before its action runs. Return true to go ahead. */
export type SafetyCheck = (check: { maker: "openai" | "gemini"; action: string; message: string }) => boolean | Promise<boolean>;

const NOT_EXECUTED_ANTHROPIC = "Not executed: an earlier computer action in this turn failed.";
const ANTHROPIC_MEMBERS = new Set([
  "screenshot", "zoom", "left_click", "right_click", "middle_click", "double_click", "triple_click", "left_click_drag",
  "mouse_move", "left_mouse_down", "left_mouse_up", "cursor_position", "scroll", "type", "key", "hold_key", "wait",
]);

/**
 * The desktop of a sandbox made with `needs: ["desktop"]` (`sandbox.computer`), driven the way computer-use models do:
 * look at the screen, click, type, press keys, scroll. Coordinates are screen pixels.
 *
 * One call runs a whole turn: the actions go in order and the first that fails stops the rest. For a model's own output,
 * use `anthropic()`, `openai()` or `gemini()`: each takes the model's actions as they come and gives back the answer
 * that model expects next.
 */
export class Computer {
  readonly #client: Fibre;
  readonly #base: string;
  #screen: { width: number; height: number } | null = null;

  /** @internal */
  constructor(client: Fibre, sandboxId: string) {
    this.#client = client;
    this.#base = `/v1/sandboxes/${sandboxId}/computer`;
  }

  /** Run actions in order; with `screenshot: true`, a screenshot after them. */
  async act(actions: ComputerAction[], o: { screenshot?: boolean } = {}): Promise<ComputerResult> {
    const r = await this.#client.json<ComputerResult>("POST", this.#base, { body: { actions, ...(o.screenshot ? { screenshot: true } : {}) } });
    this.#screen = r.screen;
    return r;
  }

  /** The screen's size in pixels. */
  async screen(): Promise<{ width: number; height: number }> {
    if (!this.#screen) await this.act([], { screenshot: true });
    return this.#screen!;
  }

  /** The screen as PNG bytes, or one region of it at full size (`[x0, y0, x1, y1]`) for a closer look. */
  async screenshot(o: { region?: [number, number, number, number] } = {}): Promise<Uint8Array> {
    const r = await this.#client.fetch("GET", `${this.#base}/screenshot`, { query: { region: o.region?.join(",") } });
    const w = Number(r.headers.get("x-screen-width")), h = Number(r.headers.get("x-screen-height"));
    if (w && h) this.#screen = { width: w, height: h };
    return new Uint8Array(await r.arrayBuffer());
  }

  /** Click at a point (or where the pointer is): `button` left, right or middle; `double`/`triple`; keys held, `"shift"`. */
  async click(x?: number, y?: number, o: { button?: "left" | "right" | "middle"; double?: boolean; triple?: boolean; modifiers?: string } = {}): Promise<void> {
    const action = o.triple ? "triple_click" : o.double ? "double_click" : (`${o.button ?? "left"}_click` as "left_click");
    await this.#one({ action, ...(x !== undefined && y !== undefined ? { coordinate: [x, y] as Point } : {}), ...(o.modifiers ? { text: o.modifiers } : {}) });
  }

  /** Move the pointer. */
  async move(x: number, y: number): Promise<void> {
    await this.#one({ action: "mouse_move", coordinate: [x, y] });
  }

  /** Press the left button at `from`, move to `to`, let go. */
  async drag(from: Point, to: Point): Promise<void> {
    await this.#one({ action: "left_click_drag", start_coordinate: from, coordinate: to });
  }

  /** Scroll by wheel clicks (`amount`, 3 by default), at a point or where the pointer is. */
  async scroll(direction: "up" | "down" | "left" | "right", o: { amount?: number; x?: number; y?: number } = {}): Promise<void> {
    await this.#one({ action: "scroll", scroll_direction: direction, scroll_amount: o.amount ?? 3, ...(o.x !== undefined && o.y !== undefined ? { coordinate: [o.x, o.y] as Point } : {}) });
  }

  /** Type text where the focus is, as a person would. */
  async type(text: string): Promise<void> {
    await this.#one({ action: "type", text });
  }

  /** Press a key or a combination: `"Enter"`, `"ctrl+s"`, `"ctrl+shift+t"`; `repeat` times. */
  async key(keys: string, o: { repeat?: number } = {}): Promise<void> {
    await this.#one({ action: "key", text: keys, ...(o.repeat ? { repeat: o.repeat } : {}) });
  }

  /** Where the pointer is. */
  async cursor(): Promise<{ x: number; y: number }> {
    return (await this.#one({ action: "cursor_position" })).cursor!;
  }

  async #one(a: ComputerAction): Promise<ComputerActionResult> {
    const r = (await this.act([a])).results[0];
    if (!r.ok) throw new FibreError(r.error ?? "The action failed", { code: "action_failed", status: 200 });
    return r;
  }

  /**
   * Run actions as far as they go and answer one result per action, as a model's turn needs: when the API refuses
   * the batch as a whole (a malformed action, a limit), the actions before the bad one still run and the rest are
   * `not_executed`, exactly as if the bad one had failed in the desktop.
   */
  async #turn(actions: ComputerAction[], screenshot: boolean): Promise<ComputerResult> {
    try {
      return await this.act(actions, { screenshot });
    } catch (e) {
      if (!(e instanceof FibreError) || e.code !== "invalid_action") throw e;
      const field = String((e.body as any)?.field ?? "");
      const at = /^actions\[(\d+)\]/.exec(field);
      if (at) {
        const n = Number(at[1]);
        const before = n > 0 ? await this.act(actions.slice(0, n), { screenshot: false }) : { results: [], screen: await this.screen() };
        const stopped = before.results.some((r) => !r.ok);
        const results: ComputerActionResult[] = [
          ...before.results,
          stopped ? { ok: false, error: "not_executed" } : { ok: false, error: e.message },
          ...actions.slice(n + 1).map(() => ({ ok: false, error: "not_executed" })),
        ];
        const after = screenshot ? await this.act([], { screenshot: true }) : null;
        return { results, screen: before.screen, ...(after?.screenshot ? { screenshot: after.screenshot, cursor: after.cursor } : {}) };
      }
      // a limit on the whole call (images, characters typed, waiting): one action a call, in order
      const results: ComputerActionResult[] = [];
      let screen = this.#screen;
      for (const a of actions) {
        if (results.some((r) => !r.ok)) {
          results.push({ ok: false, error: "not_executed" });
          continue;
        }
        try {
          const r = await this.act([a]);
          screen = r.screen;
          results.push(r.results[0]);
        } catch (err) {
          if (!(err instanceof FibreError) || err.code !== "invalid_action") throw err;
          results.push({ ok: false, error: err.message });
        }
      }
      const after = screenshot ? await this.act([], { screenshot: true }) : null;
      return { results, screen: screen ?? (await this.screen()), ...(after?.screenshot ? { screenshot: after.screenshot, cursor: after.cursor } : {}) };
    }
  }

  /**
   * Claude's computer-use calls: pass the `tool_use` blocks of its answer (the computer ones are picked out by their
   * `toolset_name`, or by name) and get the `tool_result` blocks for your next `user` message, in order. Screenshots
   * and zooms come back as images, `cursor_position` as `X=…, Y=…`, the rest as `OK`; the first failure stops the turn
   * and the rest are answered as not executed, as Claude expects. `screenshotAfter` adds a screenshot to the last
   * result when the turn did not end with one.
   */
  async anthropic(blocks: readonly any[], o: { screenshotAfter?: boolean } = {}): Promise<any[]> {
    const calls = blocks.filter((b) => b?.type === "tool_use" && (b.toolset_name === "computer" || (b.toolset_name === undefined && ANTHROPIC_MEMBERS.has(b.name))));
    if (calls.length === 0) return [];
    const actions = calls.map((b) => ({ ...(b.input ?? {}), action: b.name }) as ComputerAction);
    const last = actions[actions.length - 1].action;
    const after = !!o.screenshotAfter && last !== "screenshot" && last !== "zoom";
    const r = await this.#turn(actions, after);
    return calls.map((b, i) => {
      const res = r.results[i];
      const base = { type: "tool_result", tool_use_id: b.id, toolset_name: "computer" };
      if (!res.ok) return { ...base, is_error: true, content: res.error === "not_executed" ? NOT_EXECUTED_ANTHROPIC : res.error };
      const content: any[] = [];
      if (res.image) content.push(imageBlock(res.image));
      else if (res.cursor) content.push({ type: "text", text: `X=${res.cursor.x}, Y=${res.cursor.y}` });
      else content.push({ type: "text", text: "OK" });
      if (i === calls.length - 1 && r.screenshot) content.push(imageBlock(r.screenshot));
      return { ...base, content };
    });
  }

  /**
   * OpenAI's computer-use call: pass the `computer_call` item and get the `computer_call_output` for your next input,
   * with a screenshot taken after its actions. Pending safety checks are passed to `onSafetyCheck`; without it, or
   * when it answers false, nothing runs and an error is thrown. A failed action stops the rest; the screenshot shows
   * where things stand, and `act()` gives the details if you need them.
   */
  async openai(call: any, o: { onSafetyCheck?: SafetyCheck } = {}): Promise<any> {
    const checks: any[] = call?.pending_safety_checks ?? [];
    for (const c of checks) {
      const go = o.onSafetyCheck ? await o.onSafetyCheck({ maker: "openai", action: String(c.code ?? "safety_check"), message: String(c.message ?? "") }) : false;
      if (!go) throw new FibreError(`The model asks to confirm before acting: ${c.message ?? c.code}. Pass onSafetyCheck to answer it`, { code: "safety_check", status: 0 });
    }
    const raw: any[] = call?.actions ?? (call?.action ? [call.action] : []);
    const actions = raw.flatMap(fromOpenAI);
    const r = await this.#turn(actions, true);
    return {
      type: "computer_call_output",
      call_id: call.call_id,
      ...(checks.length ? { acknowledged_safety_checks: checks.map((c) => ({ id: c.id, code: c.code, message: c.message })) } : {}),
      output: { type: "computer_screenshot", image_url: `data:image/png;base64,${r.screenshot?.data ?? ""}` },
    };
  }

  /**
   * Gemini's computer-use calls: pass its `function_call` steps (or `functionCall` parts) and get a `function_result`
   * for each, with a screenshot after the last. Its 0–999 coordinates are scaled to the screen. A
   * `require_confirmation` safety decision goes to `onSafetyCheck`; without it, or when it answers false, nothing runs
   * and an error is thrown. Keys held with key_down are let go at the end of the turn.
   */
  async gemini(calls: readonly any[], o: { onSafetyCheck?: SafetyCheck } = {}): Promise<any[]> {
    const list = calls.map((c) => c?.functionCall ?? c).filter((c) => c && typeof c.name === "string");
    if (list.length === 0) return [];
    const screen = await this.screen();
    const acks: boolean[] = [];
    for (const c of list) {
      const args = c.arguments ?? c.args ?? {};
      const d = args.safety_decision;
      if (d?.decision === "blocked") throw new FibreError(`The model stopped for safety: ${d.explanation ?? ""}`, { code: "safety_check", status: 0 });
      if (d?.decision === "require_confirmation") {
        const go = o.onSafetyCheck ? await o.onSafetyCheck({ maker: "gemini", action: c.name, message: String(d.explanation ?? "") }) : false;
        if (!go) throw new FibreError(`The model asks to confirm before acting: ${d.explanation ?? c.name}. Pass onSafetyCheck to answer it`, { code: "safety_check", status: 0 });
        acks.push(true);
      } else acks.push(false);
    }
    const spans = list.map((c) => fromGemini(c.name, c.arguments ?? c.args ?? {}, screen));
    const actions = spans.flat();
    const r = await this.#turn(actions, true);
    let at = 0;
    return list.map((c, i) => {
      const mine = r.results.slice(at, at + spans[i].length);
      at += spans[i].length;
      const failed = mine.find((x) => !x.ok);
      const text: Record<string, unknown> = {};
      if (failed) text.error = failed.error === "not_executed" ? "not executed: an earlier action in this turn failed" : failed.error;
      if (acks[i]) text.safety_acknowledgement = "true";
      const result: any[] = [{ type: "text", text: JSON.stringify(text) }];
      if (i === list.length - 1 && r.screenshot) result.push({ type: "image", data: r.screenshot.data, mime_type: "image/png" });
      return { type: "function_result", name: c.name, call_id: c.call_id ?? c.id, result };
    });
  }
}

function imageBlock(img: ScreenImage) {
  return { type: "image", source: { type: "base64", media_type: "image/png", data: img.data } };
}

const mods = (keys: unknown): string | undefined => (Array.isArray(keys) && keys.length ? keys.map((k) => String(k).toLowerCase()).join("+") : undefined);
const withMods = (text: string | undefined) => (text ? { text } : {});
const wheel = (delta: number) => Math.min(50, Math.max(1, Math.round(Math.abs(delta) / 100)));

/** OpenAI's actions as ours. */
function fromOpenAI(a: any): ComputerAction[] {
  const at: Point = [Math.round(a.x ?? 0), Math.round(a.y ?? 0)];
  const m = withMods(mods(a.keys));
  switch (a.type) {
    case "click":
      if (a.button === "back") return [{ action: "key", text: "alt+Left" }];
      if (a.button === "forward") return [{ action: "key", text: "alt+Right" }];
      return [{ action: a.button === "right" ? "right_click" : a.button === "wheel" || a.button === "middle" ? "middle_click" : "left_click", coordinate: at, ...m }];
    case "double_click":
      return [{ action: "double_click", coordinate: at, ...m }];
    case "move":
      return [{ action: "mouse_move", coordinate: at }];
    case "drag": {
      const path: Point[] = (a.path ?? []).map((p: any) => (Array.isArray(p) ? [Math.round(p[0]), Math.round(p[1])] : [Math.round(p.x), Math.round(p.y)]));
      if (path.length < 2) return [];
      if (path.length === 2) return [{ action: "left_click_drag", start_coordinate: path[0], coordinate: path[1], ...m }];
      return [{ action: "mouse_move", coordinate: path[0] }, { action: "left_mouse_down" }, ...path.slice(1).map((p) => ({ action: "mouse_move", coordinate: p }) as ComputerAction), { action: "left_mouse_up" }];
    }
    case "scroll": {
      const out: ComputerAction[] = [];
      const sy = Number(a.scroll_y ?? 0), sx = Number(a.scroll_x ?? 0);
      if (sy) out.push({ action: "scroll", scroll_direction: sy > 0 ? "down" : "up", scroll_amount: wheel(sy), coordinate: at, ...m });
      if (sx) out.push({ action: "scroll", scroll_direction: sx > 0 ? "right" : "left", scroll_amount: wheel(sx), coordinate: at, ...m });
      return out;
    }
    case "keypress":
      return [{ action: "key", text: (a.keys ?? []).join("+") }];
    case "type":
      return [{ action: "type", text: String(a.text ?? "") }];
    case "wait":
      return [{ action: "wait", duration: a.ms ? Math.min(20, a.ms / 1000) : 1 }];
    case "screenshot":
      return [];
    default:
      throw new FibreError(`An OpenAI computer action this SDK does not know: ${a.type}`, { code: "invalid_action", status: 0 });
  }
}

/** Gemini's actions as ours; its coordinates are 0–999 across the screen. */
function fromGemini(name: string, a: any, screen: { width: number; height: number }): ComputerAction[] {
  const px = (v: number, size: number) => Math.min(size - 1, Math.max(0, Math.round((Number(v) / 1000) * size)));
  const at = (x: unknown, y: unknown): Point | undefined => (x === undefined || y === undefined ? undefined : [px(x as number, screen.width), px(y as number, screen.height)]);
  const here = at(a.x, a.y);
  const c = here ? { coordinate: here } : {};
  switch (name) {
    case "click":
      return [{ action: "left_click", ...c }];
    case "double_click":
    case "triple_click":
    case "middle_click":
    case "right_click":
      return [{ action: name, ...c }];
    case "mouse_down":
      return [...(here ? [{ action: "mouse_move", coordinate: here } as ComputerAction] : []), { action: "left_mouse_down" }];
    case "mouse_up":
      return [...(here ? [{ action: "mouse_move", coordinate: here } as ComputerAction] : []), { action: "left_mouse_up" }];
    case "move":
      return here ? [{ action: "mouse_move", coordinate: here }] : [];
    case "type":
      return [...(here ? [{ action: "left_click", coordinate: here } as ComputerAction] : []), { action: "type", text: String(a.text ?? "") }, ...(a.press_enter ? [{ action: "key", text: "Return" } as ComputerAction] : [])];
    case "drag_and_drop":
      return [{ action: "left_click_drag", start_coordinate: at(a.start_x, a.start_y)!, coordinate: at(a.end_x, a.end_y)! }];
    case "wait":
      return [{ action: "wait", duration: Math.min(20, Number(a.seconds ?? 1)) }];
    case "press_key":
      return [{ action: "key", text: String(a.key) }];
    case "key_down":
      return [{ action: "key_down", text: String(a.key) }];
    case "key_up":
      return [{ action: "key_up", text: String(a.key) }];
    case "hotkey":
      return [{ action: "key", text: (a.keys ?? []).join("+") }];
    case "scroll": {
      const d = ["up", "down", "left", "right"].includes(a.direction) ? a.direction : "down";
      return [{ action: "scroll", scroll_direction: d, scroll_amount: wheel(Number(a.magnitude_in_pixels ?? 300)), ...c }];
    }
    case "take_screenshot":
      return [];
    case "navigate":
      return [{ action: "key", text: "ctrl+l" }, { action: "type", text: String(a.url ?? "") }, { action: "key", text: "Return" }];
    case "go_back":
      return [{ action: "key", text: "alt+Left" }];
    case "go_forward":
      return [{ action: "key", text: "alt+Right" }];
    default:
      throw new FibreError(`A Gemini computer action this SDK does not know: ${name}`, { code: "invalid_action", status: 0 });
  }
}
