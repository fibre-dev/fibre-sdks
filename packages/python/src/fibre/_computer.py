"""The desktop of a sandbox made with ``needs=["desktop"]`` (``sandbox.computer``), driven as computer-use models do.

One call runs a whole turn: the actions go in order and the first that fails stops the rest. ``anthropic()``,
``openai()`` and ``gemini()`` take a model's own output (the model SDKs' objects or plain dicts) and give back the
answer that model expects next. Coordinates are screen pixels.
"""

from __future__ import annotations

import inspect
import json
import re
from typing import Any, Awaitable, Callable, Union, cast

from . import _core
from .errors import FibreError

SafetyCheck = Callable[[dict[str, str]], Union[bool, Awaitable[bool]]]
"""Called with ``{"maker", "action", "message"}`` when a model asks to confirm before acting; return True to go ahead."""

NOT_EXECUTED_ANTHROPIC = "Not executed: an earlier computer action in this turn failed."
_ANTHROPIC_MEMBERS = {
    "screenshot", "zoom", "left_click", "right_click", "middle_click", "double_click", "triple_click", "left_click_drag",
    "mouse_move", "left_mouse_down", "left_mouse_up", "cursor_position", "scroll", "type", "key", "hold_key", "wait",
}


def _g(o: Any, key: str, default: Any = None) -> Any:
    """A field of a dict or of a model SDK's object."""
    if isinstance(o, dict):
        return o.get(key, default)
    return getattr(o, key, default)


def _plain(o: Any) -> Any:
    """A model SDK's object as a dict (its own ``model_dump``), a dict as it is."""
    if isinstance(o, dict) or o is None:
        return o
    dump = getattr(o, "model_dump", None) or getattr(o, "to_dict", None)
    return dump() if dump else dict(vars(o))


def _image_block(img: dict[str, Any]) -> dict[str, Any]:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": img["data"]}}


def _wheel(delta: float) -> int:
    return min(50, max(1, round(abs(delta) / 100)))


def _mods(keys: Any) -> dict[str, str]:
    return {"text": "+".join(str(k).lower() for k in keys)} if keys else {}


def _from_openai(a: dict[str, Any]) -> list[dict[str, Any]]:
    at = [round(a.get("x") or 0), round(a.get("y") or 0)]
    m = _mods(a.get("keys"))
    t = a.get("type")
    if t == "click":
        button = a.get("button") or "left"
        if button == "back":
            return [{"action": "key", "text": "alt+Left"}]
        if button == "forward":
            return [{"action": "key", "text": "alt+Right"}]
        name = "right_click" if button == "right" else "middle_click" if button in ("wheel", "middle") else "left_click"
        return [{"action": name, "coordinate": at, **m}]
    if t == "double_click":
        return [{"action": "double_click", "coordinate": at, **m}]
    if t == "move":
        return [{"action": "mouse_move", "coordinate": at}]
    if t == "drag":
        path = [[round(p[0]), round(p[1])] if isinstance(p, (list, tuple)) else [round(_g(p, "x")), round(_g(p, "y"))] for p in a.get("path") or []]
        if len(path) < 2:
            return []
        if len(path) == 2:
            return [{"action": "left_click_drag", "start_coordinate": path[0], "coordinate": path[1], **m}]
        return [{"action": "mouse_move", "coordinate": path[0]}, {"action": "left_mouse_down"},
                *({"action": "mouse_move", "coordinate": p} for p in path[1:]), {"action": "left_mouse_up"}]
    if t == "scroll":
        out = []
        sy, sx = float(a.get("scroll_y") or 0), float(a.get("scroll_x") or 0)
        if sy:
            out.append({"action": "scroll", "scroll_direction": "down" if sy > 0 else "up", "scroll_amount": _wheel(sy), "coordinate": at, **m})
        if sx:
            out.append({"action": "scroll", "scroll_direction": "right" if sx > 0 else "left", "scroll_amount": _wheel(sx), "coordinate": at, **m})
        return out
    if t == "keypress":
        return [{"action": "key", "text": "+".join(a.get("keys") or [])}]
    if t == "type":
        return [{"action": "type", "text": str(a.get("text") or "")}]
    if t == "wait":
        return [{"action": "wait", "duration": min(20, a["ms"] / 1000) if a.get("ms") else 1}]
    if t == "screenshot":
        return []
    raise FibreError(f"An OpenAI computer action this SDK does not know: {t}", code="invalid_action")


def _from_gemini(name: str, a: dict[str, Any], screen: dict[str, int]) -> list[dict[str, Any]]:
    def px(v: Any, size: int) -> int:
        return min(size - 1, max(0, round(float(v) / 1000 * size)))

    def at(x: Any, y: Any) -> list[int] | None:
        return None if x is None or y is None else [px(x, screen["width"]), px(y, screen["height"])]

    here = at(a.get("x"), a.get("y"))
    c = {"coordinate": here} if here else {}
    move = [{"action": "mouse_move", "coordinate": here}] if here else []
    if name == "click":
        return [{"action": "left_click", **c}]
    if name in ("double_click", "triple_click", "middle_click", "right_click"):
        return [{"action": name, **c}]
    if name == "mouse_down":
        return [*move, {"action": "left_mouse_down"}]
    if name == "mouse_up":
        return [*move, {"action": "left_mouse_up"}]
    if name == "move":
        return move
    if name == "type":
        return [*([{"action": "left_click", "coordinate": here}] if here else []), {"action": "type", "text": str(a.get("text") or "")},
                *([{"action": "key", "text": "Return"}] if a.get("press_enter") else [])]
    if name == "drag_and_drop":
        return [{"action": "left_click_drag", "start_coordinate": at(a.get("start_x"), a.get("start_y")), "coordinate": at(a.get("end_x"), a.get("end_y"))}]
    if name == "wait":
        return [{"action": "wait", "duration": min(20, float(a.get("seconds") or 1))}]
    if name == "press_key":
        return [{"action": "key", "text": str(a.get("key"))}]
    if name in ("key_down", "key_up"):
        return [{"action": name, "text": str(a.get("key"))}]
    if name == "hotkey":
        return [{"action": "key", "text": "+".join(a.get("keys") or [])}]
    if name == "scroll":
        d = a.get("direction") if a.get("direction") in ("up", "down", "left", "right") else "down"
        return [{"action": "scroll", "scroll_direction": d, "scroll_amount": _wheel(float(a.get("magnitude_in_pixels") or 300)), **c}]
    if name == "take_screenshot":
        return []
    if name == "navigate":
        return [{"action": "key", "text": "ctrl+l"}, {"action": "type", "text": str(a.get("url") or "")}, {"action": "key", "text": "Return"}]
    if name == "go_back":
        return [{"action": "key", "text": "alt+Left"}]
    if name == "go_forward":
        return [{"action": "key", "text": "alt+Right"}]
    raise FibreError(f"A Gemini computer action this SDK does not know: {name}", code="invalid_action")


def _anthropic_calls(blocks: Any) -> list[Any]:
    return [b for b in blocks or [] if _g(b, "type") == "tool_use" and (_g(b, "toolset_name") == "computer" or (_g(b, "toolset_name") is None and _g(b, "name") in _ANTHROPIC_MEMBERS))]


def _anthropic_answer(calls: list[Any], r: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for i, b in enumerate(calls):
        res = r["results"][i]
        base = {"type": "tool_result", "tool_use_id": _g(b, "id"), "toolset_name": "computer"}
        if not res["ok"]:
            out.append({**base, "is_error": True, "content": NOT_EXECUTED_ANTHROPIC if res.get("error") == "not_executed" else res.get("error")})
            continue
        if res.get("image"):
            content = [_image_block(res["image"])]
        elif res.get("cursor"):
            content = [{"type": "text", "text": f"X={res['cursor']['x']}, Y={res['cursor']['y']}"}]
        else:
            content = [{"type": "text", "text": "OK"}]
        if i == len(calls) - 1 and r.get("screenshot"):
            content.append(_image_block(r["screenshot"]))
        out.append({**base, "content": content})
    return out


def _openai_checks(call: Any) -> list[dict[str, Any]]:
    return [_plain(c) for c in (_g(call, "pending_safety_checks") or [])]


def _openai_actions(call: Any) -> list[dict[str, Any]]:
    raw = _g(call, "actions") or ([_g(call, "action")] if _g(call, "action") else [])
    return [x for a in raw for x in _from_openai(_plain(a))]


def _openai_answer(call: Any, checks: list[dict[str, Any]], r: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "computer_call_output",
        "call_id": _g(call, "call_id"),
        **({"acknowledged_safety_checks": [{"id": c.get("id"), "code": c.get("code"), "message": c.get("message")} for c in checks]} if checks else {}),
        "output": {"type": "computer_screenshot", "image_url": "data:image/png;base64," + ((r.get("screenshot") or {}).get("data") or "")},
    }


def _gemini_calls(calls: Any) -> list[Any]:
    out = []
    for c in calls or []:
        fc = _g(c, "function_call") or _g(c, "functionCall") or c
        if isinstance(_g(fc, "name"), str):
            out.append(fc)
    return out


def _gemini_args(c: Any) -> dict[str, Any]:
    return _plain(_g(c, "arguments") or _g(c, "args") or {}) or {}


def _gemini_answer(calls: list[Any], spans: list[list[dict[str, Any]]], acks: list[bool], r: dict[str, Any]) -> list[dict[str, Any]]:
    out, at = [], 0
    for i, c in enumerate(calls):
        mine = r["results"][at:at + len(spans[i])]
        at += len(spans[i])
        failed = next((x for x in mine if not x["ok"]), None)
        text: dict[str, Any] = {}
        if failed:
            text["error"] = "not executed: an earlier action in this turn failed" if failed.get("error") == "not_executed" else failed.get("error")
        if acks[i]:
            text["safety_acknowledgement"] = "true"
        result: list[dict[str, Any]] = [{"type": "text", "text": json.dumps(text)}]
        if i == len(calls) - 1 and r.get("screenshot"):
            result.append({"type": "image", "data": r["screenshot"]["data"], "mime_type": "image/png"})
        out.append({"type": "function_result", "name": _g(c, "name"), "call_id": _g(c, "call_id") or _g(c, "id"), "result": result})
    return out


def _refused_at(e: FibreError) -> int | None:
    m = re.match(r"^actions\[(\d+)\]", str(e.body.get("field") or ""))
    return int(m.group(1)) if m else None


def _click_action(button: str, double: bool, triple: bool) -> str:
    return "triple_click" if triple else "double_click" if double else f"{button}_click"


def _point(x: int | None, y: int | None) -> dict[str, Any]:
    return {"coordinate": [x, y]} if x is not None and y is not None else {}


class Computer:
    """A sandbox's desktop (``sandbox.computer``): screenshots, clicks, typing and keys, and the model makers' calls."""

    def __init__(self, client: Any, sandbox_id: str):
        self._client = client
        self._base = _core.path("v1", "sandboxes", sandbox_id, "computer")
        self._screen: dict[str, int] | None = None

    def act(self, actions: list[dict[str, Any]], *, screenshot: bool = False) -> dict[str, Any]:
        """Run actions in order (the names and fields of Claude's computer-use tool); with ``screenshot=True``, a
        screenshot after them. Returns ``results`` (one per action), ``screenshot``, ``cursor`` and ``screen``."""
        r = cast(dict[str, Any], self._client.json("POST", self._base, json={"actions": actions, **({"screenshot": True} if screenshot else {})}))
        self._screen = r["screen"]
        return r

    def screen(self) -> dict[str, int]:
        """The screen's size in pixels: ``{"width", "height"}``."""
        if self._screen is None:
            self.act([], screenshot=True)
        return self._screen  # type: ignore[return-value]

    def screenshot(self, *, region: tuple[int, int, int, int] | None = None) -> bytes:
        """The screen as PNG bytes, or one region of it at full size (``(x0, y0, x1, y1)``) for a closer look."""
        res = self._client.request("GET", f"{self._base}/screenshot", params=_core.compact({"region": ",".join(map(str, region)) if region else None}))
        w, h = res.headers.get("x-screen-width"), res.headers.get("x-screen-height")
        if w and h:
            self._screen = {"width": int(w), "height": int(h)}
        return cast(bytes, res.content)

    def _one(self, a: dict[str, Any]) -> dict[str, Any]:
        r = cast(dict[str, Any], self.act([a])["results"][0])
        if not r["ok"]:
            raise FibreError(r.get("error") or "The action failed", code="action_failed", status=200)
        return r

    def click(self, x: int | None = None, y: int | None = None, *, button: str = "left", double: bool = False, triple: bool = False, modifiers: str | None = None) -> None:
        """Click at a point (or where the pointer is): ``button`` left, right or middle; ``double``/``triple``; keys
        held during it, ``"shift"``."""
        self._one({"action": _click_action(button, double, triple), **_point(x, y), **({"text": modifiers} if modifiers else {})})

    def move(self, x: int, y: int) -> None:
        """Move the pointer."""
        self._one({"action": "mouse_move", "coordinate": [x, y]})

    def drag(self, start: tuple[int, int], end: tuple[int, int]) -> None:
        """Press the left button at ``start``, move to ``end``, let go."""
        self._one({"action": "left_click_drag", "start_coordinate": list(start), "coordinate": list(end)})

    def scroll(self, direction: str, *, amount: int = 3, x: int | None = None, y: int | None = None) -> None:
        """Scroll by wheel clicks, at a point or where the pointer is: ``"up"``, ``"down"``, ``"left"``, ``"right"``."""
        self._one({"action": "scroll", "scroll_direction": direction, "scroll_amount": amount, **_point(x, y)})

    def type(self, text: str) -> None:
        """Type text where the focus is, as a person would."""
        self._one({"action": "type", "text": text})

    def key(self, keys: str, *, repeat: int | None = None) -> None:
        """Press a key or a combination: ``"Enter"``, ``"ctrl+s"``, ``"ctrl+shift+t"``; ``repeat`` times."""
        self._one({"action": "key", "text": keys, **({"repeat": repeat} if repeat else {})})

    def cursor(self) -> dict[str, int]:
        """Where the pointer is: ``{"x", "y"}``."""
        return cast(dict[str, int], self._one({"action": "cursor_position"})["cursor"])

    def _turn(self, actions: list[dict[str, Any]], screenshot: bool) -> dict[str, Any]:
        """As far as the actions go, one result each: a batch the API refuses still runs up to the bad action."""
        try:
            return self.act(actions, screenshot=screenshot)
        except FibreError as e:
            if e.code != "invalid_action":
                raise
            n = _refused_at(e)
            if n is not None:
                before: dict[str, Any] = self.act(actions[:n]) if n > 0 else {"results": [], "screen": self.screen()}
                stopped = any(not r["ok"] for r in before["results"])
                results = [*before["results"], {"ok": False, "error": "not_executed" if stopped else e.message},
                           *({"ok": False, "error": "not_executed"} for _ in actions[n + 1:])]
            else:
                results = []
                for a in actions:
                    if any(not r["ok"] for r in results):
                        results.append({"ok": False, "error": "not_executed"})
                        continue
                    try:
                        results.append(self.act([a])["results"][0])
                    except FibreError as err:
                        if err.code != "invalid_action":
                            raise
                        results.append({"ok": False, "error": err.message})
            after = self.act([], screenshot=True) if screenshot else None
            return {"results": results, "screen": self.screen(), **({"screenshot": after["screenshot"], "cursor": after.get("cursor")} if after and after.get("screenshot") else {})}

    def anthropic(self, blocks: Any, *, screenshot_after: bool = False) -> list[dict[str, Any]]:
        """Claude's computer-use calls: pass the content of its answer (the ``tool_use`` blocks of the computer toolset
        are picked out) and get the ``tool_result`` blocks for your next ``user`` message, in order: images for
        screenshot and zoom, ``X=…, Y=…`` for cursor_position, ``OK`` otherwise. The first failure stops the turn and
        the rest are answered as not executed, as Claude expects. ``screenshot_after`` adds a screenshot to the last
        result when the turn did not end with one."""
        calls = _anthropic_calls(blocks)
        if not calls:
            return []
        actions = [{**(_plain(_g(b, "input")) or {}), "action": _g(b, "name")} for b in calls]
        after = screenshot_after and actions[-1]["action"] not in ("screenshot", "zoom")
        return _anthropic_answer(calls, self._turn(actions, after))

    def openai(self, call: Any, *, on_safety_check: SafetyCheck | None = None) -> dict[str, Any]:
        """OpenAI's computer-use call: pass the ``computer_call`` item and get the ``computer_call_output`` for your next
        input, with a screenshot taken after its actions. Pending safety checks go to ``on_safety_check``; without it, or
        when it answers False, nothing runs and ``FibreError`` (code ``safety_check``) is raised."""
        checks = _openai_checks(call)
        for c in checks:
            go = bool(on_safety_check({"maker": "openai", "action": str(c.get("code") or "safety_check"), "message": str(c.get("message") or "")})) if on_safety_check else False
            if not go:
                raise FibreError(f"The model asks to confirm before acting: {c.get('message') or c.get('code')}. Pass on_safety_check to answer it", code="safety_check")
        return _openai_answer(call, checks, self._turn(_openai_actions(call), True))

    def gemini(self, calls: Any, *, on_safety_check: SafetyCheck | None = None) -> list[dict[str, Any]]:
        """Gemini's computer-use calls: pass its function calls and get a ``function_result`` for each, with a screenshot
        after the last. Its 0–999 coordinates are scaled to the screen. A ``require_confirmation`` safety decision goes
        to ``on_safety_check``; without it, or when it answers False, nothing runs and ``FibreError`` is raised."""
        fcs = _gemini_calls(calls)
        if not fcs:
            return []
        screen = self.screen()
        acks = []
        for c in fcs:
            d = _plain(_gemini_args(c).get("safety_decision")) or {}
            if d.get("decision") == "blocked":
                raise FibreError(f"The model stopped for safety: {d.get('explanation') or ''}", code="safety_check")
            if d.get("decision") == "require_confirmation":
                go = bool(on_safety_check({"maker": "gemini", "action": _g(c, "name"), "message": str(d.get("explanation") or "")})) if on_safety_check else False
                if not go:
                    raise FibreError(f"The model asks to confirm before acting: {d.get('explanation') or _g(c, 'name')}. Pass on_safety_check to answer it", code="safety_check")
                acks.append(True)
            else:
                acks.append(False)
        spans = [_from_gemini(_g(c, "name"), _gemini_args(c), screen) for c in fcs]
        return _gemini_answer(fcs, spans, acks, self._turn([a for s in spans for a in s], True))


async def _maybe(v: Any) -> Any:
    return await v if inspect.isawaitable(v) else v


class AsyncComputer:
    """``Computer`` for ``AsyncSandbox``: the same calls, awaited."""

    def __init__(self, client: Any, sandbox_id: str):
        self._client = client
        self._base = _core.path("v1", "sandboxes", sandbox_id, "computer")
        self._screen: dict[str, int] | None = None

    async def act(self, actions: list[dict[str, Any]], *, screenshot: bool = False) -> dict[str, Any]:
        """See ``Computer.act``."""
        r = cast(dict[str, Any], await self._client.json("POST", self._base, json={"actions": actions, **({"screenshot": True} if screenshot else {})}))
        self._screen = r["screen"]
        return r

    async def screen(self) -> dict[str, int]:
        if self._screen is None:
            await self.act([], screenshot=True)
        return self._screen  # type: ignore[return-value]

    async def screenshot(self, *, region: tuple[int, int, int, int] | None = None) -> bytes:
        res = await self._client.request("GET", f"{self._base}/screenshot", params=_core.compact({"region": ",".join(map(str, region)) if region else None}))
        w, h = res.headers.get("x-screen-width"), res.headers.get("x-screen-height")
        if w and h:
            self._screen = {"width": int(w), "height": int(h)}
        return cast(bytes, res.content)

    async def _one(self, a: dict[str, Any]) -> dict[str, Any]:
        r = cast(dict[str, Any], (await self.act([a]))["results"][0])
        if not r["ok"]:
            raise FibreError(r.get("error") or "The action failed", code="action_failed", status=200)
        return r

    async def click(self, x: int | None = None, y: int | None = None, *, button: str = "left", double: bool = False, triple: bool = False, modifiers: str | None = None) -> None:
        await self._one({"action": _click_action(button, double, triple), **_point(x, y), **({"text": modifiers} if modifiers else {})})

    async def move(self, x: int, y: int) -> None:
        await self._one({"action": "mouse_move", "coordinate": [x, y]})

    async def drag(self, start: tuple[int, int], end: tuple[int, int]) -> None:
        await self._one({"action": "left_click_drag", "start_coordinate": list(start), "coordinate": list(end)})

    async def scroll(self, direction: str, *, amount: int = 3, x: int | None = None, y: int | None = None) -> None:
        await self._one({"action": "scroll", "scroll_direction": direction, "scroll_amount": amount, **_point(x, y)})

    async def type(self, text: str) -> None:
        await self._one({"action": "type", "text": text})

    async def key(self, keys: str, *, repeat: int | None = None) -> None:
        await self._one({"action": "key", "text": keys, **({"repeat": repeat} if repeat else {})})

    async def cursor(self) -> dict[str, int]:
        return cast(dict[str, int], (await self._one({"action": "cursor_position"}))["cursor"])

    async def _turn(self, actions: list[dict[str, Any]], screenshot: bool) -> dict[str, Any]:
        try:
            return await self.act(actions, screenshot=screenshot)
        except FibreError as e:
            if e.code != "invalid_action":
                raise
            n = _refused_at(e)
            if n is not None:
                before: dict[str, Any] = await self.act(actions[:n]) if n > 0 else {"results": [], "screen": await self.screen()}
                stopped = any(not r["ok"] for r in before["results"])
                results = [*before["results"], {"ok": False, "error": "not_executed" if stopped else e.message},
                           *({"ok": False, "error": "not_executed"} for _ in actions[n + 1:])]
            else:
                results = []
                for a in actions:
                    if any(not r["ok"] for r in results):
                        results.append({"ok": False, "error": "not_executed"})
                        continue
                    try:
                        results.append((await self.act([a]))["results"][0])
                    except FibreError as err:
                        if err.code != "invalid_action":
                            raise
                        results.append({"ok": False, "error": err.message})
            after = await self.act([], screenshot=True) if screenshot else None
            return {"results": results, "screen": await self.screen(), **({"screenshot": after["screenshot"], "cursor": after.get("cursor")} if after and after.get("screenshot") else {})}

    async def anthropic(self, blocks: Any, *, screenshot_after: bool = False) -> list[dict[str, Any]]:
        calls = _anthropic_calls(blocks)
        if not calls:
            return []
        actions = [{**(_plain(_g(b, "input")) or {}), "action": _g(b, "name")} for b in calls]
        after = screenshot_after and actions[-1]["action"] not in ("screenshot", "zoom")
        return _anthropic_answer(calls, await self._turn(actions, after))

    async def openai(self, call: Any, *, on_safety_check: SafetyCheck | None = None) -> dict[str, Any]:
        checks = _openai_checks(call)
        for c in checks:
            go = bool(await _maybe(on_safety_check({"maker": "openai", "action": str(c.get("code") or "safety_check"), "message": str(c.get("message") or "")}))) if on_safety_check else False
            if not go:
                raise FibreError(f"The model asks to confirm before acting: {c.get('message') or c.get('code')}. Pass on_safety_check to answer it", code="safety_check")
        return _openai_answer(call, checks, await self._turn(_openai_actions(call), True))

    async def gemini(self, calls: Any, *, on_safety_check: SafetyCheck | None = None) -> list[dict[str, Any]]:
        fcs = _gemini_calls(calls)
        if not fcs:
            return []
        screen = await self.screen()
        acks = []
        for c in fcs:
            d = _plain(_gemini_args(c).get("safety_decision")) or {}
            if d.get("decision") == "blocked":
                raise FibreError(f"The model stopped for safety: {d.get('explanation') or ''}", code="safety_check")
            if d.get("decision") == "require_confirmation":
                go = bool(await _maybe(on_safety_check({"maker": "gemini", "action": _g(c, "name"), "message": str(d.get("explanation") or "")}))) if on_safety_check else False
                if not go:
                    raise FibreError(f"The model asks to confirm before acting: {d.get('explanation') or _g(c, 'name')}. Pass on_safety_check to answer it", code="safety_check")
                acks.append(True)
            else:
                acks.append(False)
        spans = [_from_gemini(_g(c, "name"), _gemini_args(c), screen) for c in fcs]
        return _gemini_answer(fcs, spans, acks, await self._turn([a for s in spans for a in s], True))
