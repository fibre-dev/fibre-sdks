import asyncio
import json
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest

from fibre import AsyncFibre, AsyncSandbox, Fibre, FibreError, Sandbox
from fibre._computer import NOT_EXECUTED_ANTHROPIC

SBX = {"id": "sbx-0123456789", "status": "running", "runtime": "vm", "url": "https://x.test", "hostname": "x.test", "labels": {},
       "expires_at": "2026-11-20T00:00:00Z", "idle_timeout_sec": 300}
IMG = {"data": "iVBORw0KGgo=", "width": 1280, "height": 800, "media_type": "image/png"}


class Desk:
    """A fake API for the computer calls: answers as the route does. ``fail_at`` fails that action in the desktop (the
    first batch with actions), ``invalid_at`` refuses a batch that long at that index."""

    def __init__(self, fail_at: int | None = None, invalid_at: int | None = None):
        self.fail_at, self.invalid_at, self.batches, self.fail_used = fail_at, invalid_at, [], False

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/computer/screenshot"):
            return httpx2.Response(200, content=b"\x89PNG", headers={"content-type": "image/png", "x-screen-width": "1280", "x-screen-height": "800"})
        body = json.loads(request.content)
        self.batches.append(body)
        if self.invalid_at is not None and len(body["actions"]) > self.invalid_at:
            return httpx2.Response(400, json={"error": "bad action", "code": "invalid_action", "field": f"actions[{self.invalid_at}].coordinate"})
        may_fail = not self.fail_used and bool(body["actions"])
        self.fail_used = self.fail_used or may_fail
        results, failed = [], False
        for i, a in enumerate(body["actions"]):
            if failed:
                results.append({"ok": False, "error": "not_executed"})
            elif may_fail and self.fail_at == i:
                failed = True
                results.append({"ok": False, "error": "(symbol) No such key name 'Nope'. Ignoring it."})
            elif a["action"] in ("screenshot", "zoom"):
                results.append({"ok": True, "image": IMG})
            elif a["action"] == "cursor_position":
                results.append({"ok": True, "cursor": {"x": 3, "y": 4}})
            else:
                results.append({"ok": True})
        return httpx2.Response(200, json={"results": results, **({"screenshot": IMG} if body.get("screenshot") else {}), "cursor": {"x": 1, "y": 2}, "screen": {"width": 1280, "height": 800}})

    def sandbox(self) -> Sandbox:
        return Sandbox(Fibre(api_key="k", base_url="https://api.test", transport=httpx2.MockTransport(self), max_retries=0), SBX)  # type: ignore[arg-type]

    def async_sandbox(self) -> AsyncSandbox:
        return AsyncSandbox(AsyncFibre(api_key="k", base_url="https://api.test", transport=httpx2.MockTransport(self), max_retries=0), SBX)  # type: ignore[arg-type]


def test_plain_calls_one_action_a_call() -> None:
    d = Desk()
    c = d.sandbox().computer
    c.click(10, 20, button="right")
    c.click(5, 5, double=True, modifiers="shift")
    c.type("hello")
    c.key("ctrl+s", repeat=2)
    c.scroll("down", amount=4, x=1, y=2)
    c.drag((1, 1), (9, 9))
    assert c.cursor() == {"x": 3, "y": 4}
    assert [b["actions"][0] for b in d.batches] == [
        {"action": "right_click", "coordinate": [10, 20]},
        {"action": "double_click", "coordinate": [5, 5], "text": "shift"},
        {"action": "type", "text": "hello"},
        {"action": "key", "text": "ctrl+s", "repeat": 2},
        {"action": "scroll", "scroll_direction": "down", "scroll_amount": 4, "coordinate": [1, 2]},
        {"action": "left_click_drag", "start_coordinate": [1, 1], "coordinate": [9, 9]},
        {"action": "cursor_position"},
    ]


def test_a_failed_action_raises_and_screenshot_is_png_bytes() -> None:
    with pytest.raises(FibreError, match="Nope"):
        Desk(fail_at=0).sandbox().computer.key("Nope")
    c = Desk().sandbox().computer
    assert c.screenshot(region=(0, 0, 10, 10)) == b"\x89PNG"
    assert c.screen() == {"width": 1280, "height": 800}


# Claude's answer, as the anthropic SDK's objects (attributes) and as dicts
TURN = [
    SimpleNamespace(type="text", text="I'll open the menu."),
    SimpleNamespace(type="tool_use", id="t1", name="left_click", toolset_name="computer", input={"coordinate": [10, 20]}),
    {"type": "tool_use", "id": "t2", "name": "key", "toolset_name": "computer", "input": {"text": "ctrl+l"}},
    SimpleNamespace(type="tool_use", id="other", name="get_weather", toolset_name=None, input={"city": "Paris"}),
    SimpleNamespace(type="tool_use", id="t3", name="cursor_position", toolset_name="computer", input={}),
    SimpleNamespace(type="tool_use", id="t4", name="screenshot", toolset_name="computer", input={}),
]


def test_anthropic_one_call_a_turn_one_result_each() -> None:
    d = Desk()
    out = d.sandbox().computer.anthropic(TURN)
    assert len(d.batches) == 1
    assert d.batches[0]["actions"] == [{"coordinate": [10, 20], "action": "left_click"}, {"text": "ctrl+l", "action": "key"}, {"action": "cursor_position"}, {"action": "screenshot"}]
    assert [r["tool_use_id"] for r in out] == ["t1", "t2", "t3", "t4"]
    assert all(r["type"] == "tool_result" and r["toolset_name"] == "computer" for r in out)
    assert out[0]["content"] == [{"type": "text", "text": "OK"}]
    assert out[2]["content"] == [{"type": "text", "text": "X=3, Y=4"}]
    assert out[3]["content"][0] == {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": IMG["data"]}}


def test_anthropic_first_failure_stops_the_turn() -> None:
    out = Desk(fail_at=1).sandbox().computer.anthropic(TURN)
    assert "is_error" not in out[0]
    assert out[1]["is_error"] and "Nope" in out[1]["content"]
    assert out[2]["content"] == NOT_EXECUTED_ANTHROPIC and out[3]["content"] == NOT_EXECUTED_ANTHROPIC


def test_anthropic_a_refused_batch_runs_up_to_the_bad_action() -> None:
    d = Desk(invalid_at=2)
    out = d.sandbox().computer.anthropic(TURN)
    assert len(d.batches[1]["actions"]) == 2
    assert [bool(r.get("is_error")) for r in out] == [False, False, True, True]
    assert out[2]["content"] == "bad action"


def test_anthropic_screenshot_after() -> None:
    d = Desk()
    out = d.sandbox().computer.anthropic(TURN[:3], screenshot_after=True)
    assert d.batches[0]["screenshot"] is True
    assert [c["type"] for c in out[1]["content"]] == ["text", "image"]
    assert Desk().sandbox().computer.anthropic([SimpleNamespace(type="text", text="done")]) == []


class Dumped:
    """A model SDK object with model_dump (as the openai SDK's)."""

    def __init__(self, **kw: Any):
        self.__dict__.update(kw)

    def model_dump(self) -> dict[str, Any]:
        return dict(self.__dict__)


def test_openai_maps_every_action_and_answers_computer_call_output() -> None:
    call = SimpleNamespace(type="computer_call", call_id="call_1", pending_safety_checks=[], actions=[
        Dumped(type="click", button="left", x=10, y=20, keys=["SHIFT"]),
        Dumped(type="keypress", keys=["CTRL", "A"]),
        Dumped(type="scroll", x=5, y=6, scroll_x=0, scroll_y=250),
        Dumped(type="type", text="hi"),
        Dumped(type="drag", path=[[1, 1], {"x": 2, "y": 2}, [3, 3]]),
        Dumped(type="move", x=7, y=8),
        Dumped(type="click", button="back", x=0, y=0),
        Dumped(type="screenshot"),
    ])
    d = Desk()
    out = d.sandbox().computer.openai(call)
    assert d.batches[0]["screenshot"] is True
    assert d.batches[0]["actions"] == [
        {"action": "left_click", "coordinate": [10, 20], "text": "shift"},
        {"action": "key", "text": "CTRL+A"},
        {"action": "scroll", "scroll_direction": "down", "scroll_amount": 2, "coordinate": [5, 6]},
        {"action": "type", "text": "hi"},
        {"action": "mouse_move", "coordinate": [1, 1]}, {"action": "left_mouse_down"}, {"action": "mouse_move", "coordinate": [2, 2]}, {"action": "mouse_move", "coordinate": [3, 3]}, {"action": "left_mouse_up"},
        {"action": "mouse_move", "coordinate": [7, 8]},
        {"action": "key", "text": "alt+Left"},
    ]
    assert out == {"type": "computer_call_output", "call_id": "call_1", "output": {"type": "computer_screenshot", "image_url": "data:image/png;base64," + IMG["data"]}}


def test_openai_safety_checks() -> None:
    call = {"call_id": "c", "actions": [{"type": "click", "button": "left", "x": 1, "y": 1}],
            "pending_safety_checks": [{"id": "cu_1", "code": "malicious_instructions", "message": "Check this page"}]}
    d = Desk()
    with pytest.raises(FibreError) as e:
        d.sandbox().computer.openai(call)
    assert e.value.code == "safety_check" and d.batches == []
    out = d.sandbox().computer.openai(call, on_safety_check=lambda c: c["message"] == "Check this page")
    assert out["acknowledged_safety_checks"] == [{"id": "cu_1", "code": "malicious_instructions", "message": "Check this page"}]


def test_gemini_scales_and_maps_one_result_each() -> None:
    d = Desk()
    out = d.sandbox().computer.gemini([
        {"type": "function_call", "name": "click", "call_id": "a", "arguments": {"x": 500, "y": 500, "intent": "open"}},
        SimpleNamespace(type="function_call", name="type", call_id="b", arguments={"text": "weather", "press_enter": True}),
        {"function_call": {"name": "hotkey", "id": "c", "args": {"keys": ["ctrl", "t"]}}},
        {"name": "scroll", "call_id": "d", "arguments": {"x": 999, "y": 0, "direction": "down", "magnitude_in_pixels": 600}},
        {"name": "drag_and_drop", "call_id": "e", "arguments": {"start_x": 0, "start_y": 0, "end_x": 250, "end_y": 750}},
    ])
    turn = d.batches[-1]
    assert turn["screenshot"] is True
    assert turn["actions"] == [
        {"action": "left_click", "coordinate": [640, 400]},
        {"action": "type", "text": "weather"}, {"action": "key", "text": "Return"},
        {"action": "key", "text": "ctrl+t"},
        {"action": "scroll", "scroll_direction": "down", "scroll_amount": 6, "coordinate": [1279, 0]},
        {"action": "left_click_drag", "start_coordinate": [0, 0], "coordinate": [320, 600]},
    ]
    assert [(r["type"], r["name"], r["call_id"]) for r in out] == [("function_result", "click", "a"), ("function_result", "type", "b"), ("function_result", "hotkey", "c"), ("function_result", "scroll", "d"), ("function_result", "drag_and_drop", "e")]
    assert out[4]["result"][1] == {"type": "image", "data": IMG["data"], "mime_type": "image/png"}
    assert out[0]["result"] == [{"type": "text", "text": "{}"}]


def test_gemini_failures_and_confirmation() -> None:
    out = Desk(fail_at=1).sandbox().computer.gemini([
        {"name": "click", "call_id": "a", "arguments": {"x": 1, "y": 1}},
        {"name": "press_key", "call_id": "b", "arguments": {"key": "Nope"}},
        {"name": "wait", "call_id": "c", "arguments": {}},
    ])
    assert "Nope" in json.loads(out[1]["result"][0]["text"])["error"]
    assert "not executed" in json.loads(out[2]["result"][0]["text"])["error"]
    confirm = [{"name": "click", "call_id": "a", "arguments": {"x": 1, "y": 1, "safety_decision": {"decision": "require_confirmation", "explanation": "Buying something"}}}]
    with pytest.raises(FibreError, match="Buying something"):
        Desk().sandbox().computer.gemini(confirm)
    ok = Desk().sandbox().computer.gemini(confirm, on_safety_check=lambda c: True)
    assert json.loads(ok[0]["result"][0]["text"])["safety_acknowledgement"] == "true"


def test_async_the_same_calls() -> None:
    async def main() -> None:
        d = Desk(fail_at=1)
        c = d.async_sandbox().computer
        out = await c.anthropic(TURN)
        assert [bool(r.get("is_error")) for r in out] == [False, True, True, True]
        assert (await c.screenshot()) == b"\x89PNG"
        assert (await c.openai({"call_id": "x", "actions": [{"type": "type", "text": "a"}]}))["call_id"] == "x"
        async def yes(_: dict[str, str]) -> bool:
            return True
        r = await c.gemini([{"name": "click", "call_id": "a", "arguments": {"x": 1, "y": 1, "safety_decision": {"decision": "require_confirmation", "explanation": "ok?"}}}], on_safety_check=yes)
        assert json.loads(r[0]["result"][0]["text"])["safety_acknowledgement"] == "true"
    asyncio.run(main())


def test_domains_add_list_remove() -> None:
    calls: list[tuple[str, str, Any]] = []
    row = {"domain": "app.example.com", "port": None, "status": "pending", "target": "sbx-0123456789--acme.fibre.run",
           "records": [{"type": "CNAME", "name": "app.example.com", "value": "sbx-0123456789--acme.fibre.run"}], "url": "https://app.example.com", "created_at": "t"}

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content) if request.content else None
        calls.append((request.method, request.url.path, body))
        if request.method == "GET":
            return httpx2.Response(200, json={"domains": [row]})
        if request.method == "DELETE":
            return httpx2.Response(200, json={"domain": row["domain"], "removed": True})
        return httpx2.Response(201, json=row)

    sbx = Sandbox(Fibre(api_key="k", base_url="https://api.test", transport=httpx2.MockTransport(handler), max_retries=0), SBX)  # type: ignore[arg-type]
    assert sbx.domains.add("app.example.com", port=3000)["target"] == row["target"]
    assert sbx.domains.list()[0]["status"] == "pending"
    sbx.domains.remove("app.example.com")
    assert calls == [
        ("POST", "/v1/sandboxes/sbx-0123456789/domains", {"domain": "app.example.com", "port": 3000}),
        ("GET", "/v1/sandboxes/sbx-0123456789/domains", None),
        ("DELETE", "/v1/sandboxes/sbx-0123456789/domains/app.example.com", None),
    ]
