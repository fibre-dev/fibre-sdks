import asyncio
import base64
import json
import time
import tomllib
from pathlib import Path
from typing import Any

import httpx2
import pytest

from fibre import (
    VERSION,
    AsyncFibre,
    AsyncSandbox,
    Command,
    Fibre,
    FibreConnectionError,
    FibreError,
    FibreTimeoutError,
    NotFoundError,
    RateLimitError,
    Sandbox,
    Secret,
    ServerError,
    Snapshot,
)
from fibre import _core

SBX = {"id": "sbx-0123456789", "status": "running", "runtime": "standard", "url": "https://x.test", "hostname": "x.test", "labels": {},
       "expires_at": "2026-11-20T00:00:00Z", "idle_timeout_sec": 300}
CMD = {"command_id": "c1", "command": ["sh", "-c", "x"], "status": "running", "exit_code": None, "started_at": "t", "ended_at": None,
       "stdout_bytes": 0, "stderr_bytes": 0}


def ndjson(*lines: dict[str, Any]) -> bytes:
    return b"".join(json.dumps(line).encode() + b"\n" for line in lines)


class Fake:
    """A fake API: answers in order, records every request."""

    def __init__(self, answers: list[Any]):
        self.answers = list(answers)
        self.calls: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.calls.append(request)
        if not self.answers:
            raise AssertionError(f"no answer left for {request.method} {request.url}")
        a = self.answers.pop(0)
        if callable(a):
            a = a(request)
        if isinstance(a, Exception):
            raise a
        if isinstance(a, bytes):
            return httpx2.Response(200, content=a, headers={"content-type": "application/x-ndjson"})
        status, body = a if isinstance(a, tuple) else (200, a)
        return httpx2.Response(status, json=body) if body is not None else httpx2.Response(status)

    def client(self, **kw: Any) -> Fibre:
        return Fibre(api_key="k", base_url="https://api.test", transport=httpx2.MockTransport(self), **kw)

    def async_client(self, **kw: Any) -> AsyncFibre:
        return AsyncFibre(api_key="k", base_url="https://api.test", transport=httpx2.MockTransport(self), **kw)


@pytest.fixture(autouse=True)
def quick_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_core, "backoff", lambda attempt: 0.0)


def test_the_version_matches_pyproject() -> None:
    assert VERSION == tomllib.loads((Path(__file__).parents[2] / "pyproject.toml").read_text())["project"]["version"]


def test_key_from_fibre_api_key_then_fibre_token_and_address_from_fibre_api_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FIBRE_API_KEY", raising=False)
    monkeypatch.setenv("FIBRE_TOKEN", "t")
    monkeypatch.setenv("FIBRE_API_URL", "https://elsewhere.test/")
    assert _core.settings(None, None) == ("t", "https://elsewhere.test")
    monkeypatch.setenv("FIBRE_API_KEY", "k")
    assert _core.settings(None, None)[0] == "k"
    assert _core.settings("given", "https://given.test")[0] == "given"


def test_refuses_to_send_a_request_with_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FIBRE_API_KEY", raising=False)
    monkeypatch.delenv("FIBRE_TOKEN", raising=False)
    fake = Fake([])
    with pytest.raises(FibreError) as e:
        Fibre(transport=httpx2.MockTransport(fake)).json("GET", "/v1/sandboxes")
    assert e.value.code == "missing_api_key"
    assert fake.calls == []


def test_sends_the_key_and_a_user_agent_with_the_version() -> None:
    fake = Fake([SBX])
    Sandbox.get("sbx-0123456789", client=fake.client())
    assert fake.calls[0].headers["authorization"] == "Bearer k"
    assert fake.calls[0].headers["user-agent"] == f"fibre-sdk-python/{VERSION}"
    assert fake.calls[0].url.path == "/v1/sandboxes/sbx-0123456789"


def test_error_answers_become_typed_errors_with_code_request_id_and_docs_url() -> None:
    body = {"error": "no such sandbox", "code": "sandbox_not_found", "request_id": "req-1", "docs_url": "https://docs.test/errors#sandbox_not_found"}
    with pytest.raises(NotFoundError) as e:
        Sandbox.get("sbx-0000000000", client=Fake([(404, body)]).client())
    assert (e.value.status, e.value.code, e.value.request_id, e.value.docs_url) == (404, "sandbox_not_found", "req-1", body["docs_url"])
    assert str(e.value) == "no such sandbox"


def test_retries_a_read_on_503_and_a_dropped_connection_and_reports_retry_after_on_429() -> None:
    fake = Fake([(503, {"error": "busy"}), httpx2.ConnectError("dropped"), SBX])
    assert Sandbox.get("sbx-0123456789", client=fake.client()).id == "sbx-0123456789"
    assert len(fake.calls) == 3
    with pytest.raises(RateLimitError) as e:
        Sandbox.get("sbx-0123456789", client=Fake([(429, {"error": "slow down", "retry_after_ms": 120_000})]).client())
    assert e.value.retry_after == 120
    with pytest.raises(FibreConnectionError):
        Sandbox.get("x", client=Fake([httpx2.ConnectError("a"), httpx2.ConnectError("b"), httpx2.ConnectError("c")]).client())


def test_does_not_retry_a_command_start_and_retries_a_create_with_the_same_idempotency_key() -> None:
    sbx = Sandbox(Fake([]).client(), SBX)  # type: ignore[arg-type]
    fake = Fake([httpx2.ConnectError("dropped")])
    sbx._client = fake.client()
    with pytest.raises(FibreConnectionError):
        sbx.spawn("echo")
    assert len(fake.calls) == 1

    fake = Fake([httpx2.ConnectError("dropped"), (429, {"error": "busy"}), SBX])
    Sandbox.create(labels={"a": "b"}, client=fake.client())
    keys = {c.headers["idempotency-key"] for c in fake.calls}
    assert len(fake.calls) == 3 and len(keys) == 1
    assert json.loads(fake.calls[0].content) == {"labels": {"a": "b"}}
    # the caller's own key, as given: the same job run again gets the same sandbox
    fake = Fake([SBX])
    Sandbox.create(idempotency_key="job-42", client=fake.client())
    assert fake.calls[0].headers["idempotency-key"] == "job-42"
    assert "idempotency_key" not in json.loads(fake.calls[0].content)


def test_does_not_retry_a_create_that_failed_with_503_and_the_error_is_the_whole_message() -> None:
    fake = Fake([(503, {"error": "could not start the sandbox", "code": "start_failed", "message": "an internal cause"})])
    with pytest.raises(ServerError) as e:
        Sandbox.create(client=fake.client())
    assert len(fake.calls) == 1
    assert str(e.value) == "could not start the sandbox"


def test_create_sends_the_options_in_the_api_s_names() -> None:
    fake = Fake([SBX])
    Sandbox.create(size="small", needs=["docker"], env={"A": "1"}, idle_timeout=60, lifetime=600, exposed_port=3000, ready="process", client=fake.client())
    assert json.loads(fake.calls[0].content) == {"size": "small", "needs": ["docker"], "env_vars": {"A": "1"}, "idle_timeout_sec": 60,
                                                 "lifetime_sec": 600, "exposed_port": 3000, "ready": "process"}


def test_published_ports_are_sent_on_create_and_update_and_read_back() -> None:
    urls = {"3000": "https://sbx-0123456789-3000--o.fibre.run"}
    fake = Fake([{**SBX, "public_ports": [3000], "port_urls": urls}, {**SBX, "public_ports": [], "port_urls": {}}])
    sbx = Sandbox.create(public_ports=[3000], client=fake.client())
    assert json.loads(fake.calls[0].content) == {"public_ports": [3000]}
    assert (sbx.public_ports, sbx.port_url(3000), sbx.port_url(5173)) == ([3000], urls["3000"], None)
    sbx.update(public_ports=[])
    assert (fake.calls[1].method, json.loads(fake.calls[1].content)) == ("PATCH", {"public_ports": []})
    assert sbx.public_ports == []
    assert Sandbox(fake.client(), SBX).public_ports == []  # type: ignore[arg-type]


def test_resize_sends_size_and_restart_and_reads_the_size_back() -> None:
    fake = Fake([{**SBX, "size": "medium", "resize": {"applied": "live"}}, {**SBX, "size": "large", "resize": {"applied": "restarted"}}])
    small: Any = {**SBX, "size": "small"}
    sbx = Sandbox(fake.client(), small)
    assert sbx.size == "small"
    sbx.update(size="medium")
    assert json.loads(fake.calls[0].content) == {"size": "medium"}
    answered: Any = sbx.data
    assert (sbx.size, answered["resize"]) == ("medium", {"applied": "live"})
    sbx.update(size="large", restart=True)
    assert json.loads(fake.calls[1].content) == {"size": "large", "restart": True}


def test_run_starts_a_command_through_sh_c_and_collects_its_output() -> None:
    fake = Fake([CMD, ndjson({"stream": "stdout", "data": "hel", "offset": 0}, {"stream": "stderr", "data": "oops\n", "offset": 0},
                            {"stream": "stdout", "data": "lo\n", "offset": 3}, {"event": "end", "status": "exited", "exit_code": 3})])
    sbx = Sandbox(fake.client(), SBX)  # type: ignore[arg-type]
    r = sbx.run("echo hello; exit 3", cwd="/work")
    assert (r.exit_code, r.status, r.stdout, r.stderr) == (3, "exited", "hello\n", "oops\n")
    assert json.loads(fake.calls[0].content) == {"command": ["sh", "-c", "echo hello; exit 3"], "cwd": "/work"}
    assert fake.calls[1].url.params["follow"] == "1"


def test_run_is_one_request_when_the_api_streams_the_start() -> None:
    fake = Fake([ndjson({"event": "started", **CMD}, {"stream": "stdout", "data": "hi\n", "offset": 0}, {"event": "end", "status": "exited", "exit_code": 0})])
    r = Sandbox(fake.client(), SBX).run(["echo", "hi"])  # type: ignore[arg-type]
    assert (r.exit_code, r.status, r.stdout) == (0, "exited", "hi\n")
    assert len(fake.calls) == 1
    assert (fake.calls[0].method, fake.calls[0].url.path, fake.calls[0].url.params["follow"]) == ("POST", "/v1/sandboxes/sbx-0123456789/commands", "1")
    assert json.loads(fake.calls[0].content) == {"command": ["echo", "hi"]}


def test_run_whose_streamed_start_closes_before_its_first_line_is_a_connection_error() -> None:
    fake = Fake([b""])
    with pytest.raises(FibreConnectionError) as e:
        Sandbox(fake.client(), SBX).run("true")  # type: ignore[arg-type]
    assert e.value.code == "connection_failed"


def test_run_picks_up_from_its_offsets_when_the_streamed_start_drops_before_the_end() -> None:
    fake = Fake([ndjson({"event": "started", **CMD}, {"stream": "stdout", "data": "one\n", "offset": 0}),
                 ndjson({"stream": "stdout", "data": "one\ntwo\n", "offset": 0}, {"event": "end", "status": "exited", "exit_code": 0})])
    r = Sandbox(fake.client(), SBX).run("x")  # type: ignore[arg-type]
    assert (r.stdout, r.status) == ("one\ntwo\n", "exited")
    assert (fake.calls[1].method, fake.calls[1].url.path, fake.calls[1].url.params["stdout_offset"]) == ("GET", "/v1/sandboxes/sbx-0123456789/commands/c1/logs", "4")


async def test_async_run_is_one_request_when_the_api_streams_the_start() -> None:
    fake = Fake([ndjson({"event": "started", **CMD}, {"stream": "stderr", "data": "e\n", "offset": 0}, {"event": "end", "status": "exited", "exit_code": 2})])
    c = fake.async_client()
    r = await AsyncSandbox(c, SBX).run("x")  # type: ignore[arg-type]
    assert (r.exit_code, r.stderr) == (2, "e\n")
    assert len(fake.calls) == 1 and fake.calls[0].url.params["follow"] == "1"
    await c.close()


def test_ndjson_is_split_correctly_wherever_the_pieces_break() -> None:
    raw = ndjson({"stream": "stdout", "data": "a", "offset": 0}, {"event": "end", "status": "exited", "exit_code": 0})
    for size in (1, 3, 7, len(raw)):
        lines = _core.Lines()
        got = [line for i in range(0, len(raw), size) for line in lines.feed(raw[i : i + size])] + list(lines.end())
        assert [g.get("stream") or g.get("event") for g in got] == ["stdout", "end"]


def test_binary_output_is_decoded_and_text_split_inside_a_character_stays_whole() -> None:
    blob = bytes([0xFF, 0xFE, 0x00, 0x01])
    euro = "€".encode()  # three bytes, split across two lines below
    fake = Fake([CMD, ndjson({"stream": "stdout", "data": base64.b64encode(blob).decode(), "encoding": "base64", "offset": 0},
                            {"stream": "stderr", "data": base64.b64encode(euro[:1]).decode(), "encoding": "base64", "offset": 0},
                            {"stream": "stderr", "data": base64.b64encode(euro[1:]).decode(), "encoding": "base64", "offset": 1},
                            {"event": "end", "status": "exited", "exit_code": 0})])
    cmd = Sandbox(fake.client(), SBX).spawn("x")  # type: ignore[arg-type]
    chunks = list(cmd.output())
    assert chunks[0].raw == blob
    assert "".join(c.data for c in chunks if c.stream == "stderr") == "€"


def test_output_picks_up_where_it_left_off_when_the_stream_drops_before_the_end() -> None:
    fake = Fake([ndjson({"stream": "stdout", "data": "one\n", "offset": 0}), {**CMD},
                 ndjson({"stream": "stdout", "data": "one\ntwo\n", "offset": 0}, {"event": "end", "status": "exited", "exit_code": 0})])
    cmd = Command(fake.client(), "sbx-0123456789", CMD)  # type: ignore[arg-type]
    assert "".join(c.data for c in cmd.output()) == "one\ntwo\n"
    assert fake.calls[2].url.params["stdout_offset"] == "4"
    assert cmd.status == "exited"


def test_a_timeout_stops_the_command_and_raises() -> None:
    def slow(request: httpx2.Request) -> Exception:
        time.sleep(0.4)
        return httpx2.ReadTimeout("no data", request=request)

    fake = Fake([CMD, slow, {**CMD, "status": "killed"}])
    with pytest.raises(FibreTimeoutError) as e:
        Sandbox(fake.client(), SBX).run("sleep 60", timeout=0.3)  # type: ignore[arg-type]
    assert e.value.code == "command_timeout"
    assert fake.calls[2].url.path.endswith("/kill")


def test_list_follows_the_pages_and_passes_labels() -> None:
    fake = Fake([{"sandboxes": [SBX], "next_cursor": "n1"}, {"sandboxes": [{**SBX, "id": "sbx-1111111111"}], "next_cursor": None}])
    ids = [s.id for s in Sandbox.list(labels={"team": "docs"}, client=fake.client())]
    assert ids == ["sbx-0123456789", "sbx-1111111111"]
    assert fake.calls[0].url.params["label.team"] == "docs"
    assert fake.calls[1].url.params["cursor"] == "n1"


def test_files_write_sends_the_bytes_as_they_are_to_the_path() -> None:
    fake = Fake([{"path": "/w/a.bin", "size": 3, "sha256": "x"}, (200, None)])
    sbx = Sandbox(fake.client(), SBX)  # type: ignore[arg-type]
    assert sbx.files.write("/w/a.bin", b"\x00\x01\x02", mode="755")["size"] == 3
    assert fake.calls[0].method == "PUT" and fake.calls[0].content == b"\x00\x01\x02"
    assert dict(fake.calls[0].url.params) == {"path": "/w/a.bin", "mode": "755"}
    sbx.files.remove("/w", recursive=True)
    assert dict(fake.calls[1].url.params) == {"path": "/w", "recursive": "true"}


def test_a_with_block_deletes_the_sandbox() -> None:
    fake = Fake([SBX, (204, None)])
    with Sandbox.create(client=fake.client()) as sbx:
        assert sbx.status == "running"
    assert fake.calls[1].method == "DELETE" and fake.calls[1].url.path == "/v1/sandboxes/sbx-0123456789"


async def test_async_the_same_create_run_list_and_errors() -> None:
    fake = Fake([SBX, CMD, ndjson({"stream": "stdout", "data": "hi\n", "offset": 0}, {"event": "end", "status": "exited", "exit_code": 0}),
                 {"sandboxes": [SBX], "next_cursor": None}, (404, {"error": "gone", "code": "sandbox_not_found"}), (204, None)])
    c = fake.async_client()
    async with await AsyncSandbox.create(lifetime=60, client=c) as sbx:
        r = await sbx.run(["echo", "hi"])
        assert (r.exit_code, r.stdout) == (0, "hi\n")
        assert [s.id async for s in AsyncSandbox.list(client=c)] == [sbx.id]
        with pytest.raises(NotFoundError):
            await AsyncSandbox.get("sbx-0000000000", client=c)
    assert fake.calls[-1].method == "DELETE"
    await c.close()


def test_snapshot_browser_and_desktop_send_and_read_the_api_s_fields() -> None:
    tpl = {"name": "t1", "from": "sbx-0123456789", "image": None, "cpu_cores": 2, "memory_mb": 4096, "exposed_port": None, "size_bytes": 10,
           "monthly_cost_usd": 0.0, "created_at": "2026-11-20T00:00:00Z"}
    fake = Fake([tpl, {"cdp_url": "wss://b.test/cdp", "live_view_url": "https://b.test/view", "expires_at": "2026-11-20T01:00:00Z"},
                 {"url": "https://d.test/once", "expires_in": 300},
                 {"snapshots": [tpl]}, (204, None)])
    c = fake.client()
    sbx = Sandbox(c, SBX)  # type: ignore[arg-type]
    t = sbx.snapshot(name="t1")
    assert (t.name, t.source, t.size_bytes, t.monthly_cost_usd) == ("t1", "sbx-0123456789", 10, 0.0)
    assert json.loads(fake.calls[0].content) == {"name": "t1", "from": "sbx-0123456789"}
    links = sbx.browser(ttl=600)
    assert (links.cdp_url, links.live_view_url, links.expires_at.hour) == ("wss://b.test/cdp", "https://b.test/view", 1)
    assert json.loads(fake.calls[1].content) == {"ttl_sec": 600}
    assert sbx.desktop().expires_in == 300
    assert [x.name for x in Snapshot.list(client=c)] == ["t1"]
    Snapshot(c, tpl).delete()  # type: ignore[arg-type]
    assert fake.calls[-1].method == "DELETE" and fake.calls[-1].url.path == "/v1/snapshots/t1"


def test_hooks_around_sleep() -> None:
    with_hooks = {**SBX, "hooks": {"before_sleep": "make save", "after_wake": "make reconnect"}}
    fake = Fake([with_hooks, {**with_hooks, "hooks": {"before_sleep": "make save"}}, {**SBX, "hooks": None}])
    sbx = Sandbox.create(hooks={"before_sleep": "make save", "after_wake": "make reconnect"}, client=fake.client())
    assert json.loads(fake.calls[0].content)["hooks"] == {"before_sleep": "make save", "after_wake": "make reconnect"}
    assert sbx.hooks == {"before_sleep": "make save", "after_wake": "make reconnect"}
    sbx.update(hooks={"after_wake": None})
    assert json.loads(fake.calls[1].content) == {"hooks": {"after_wake": None}}
    assert sbx.hooks == {"before_sleep": "make save"}
    sbx.update(hooks=None)
    assert json.loads(fake.calls[2].content) == {"hooks": None}
    assert sbx.hooks == {}


def test_named_commands_that_restart() -> None:
    named = {**CMD, "command_id": "c2", "status": "detached", "name": "web", "restart": True, "alive": True, "restarts": 2, "last_exit": 1}
    fake = Fake([SBX, (201, named), named])
    sbx = Sandbox.create(client=fake.client())
    c = sbx.spawn("npm run dev", name="web", restart=True, max_restarts=5)
    body = json.loads(fake.calls[1].content)
    assert (body["name"], body["restart"], body["keep"], body["max_restarts"]) == ("web", True, True, 5)
    assert (c.name, c.alive, c.restarts) == ("web", True, 2)
    sbx.command("web")
    assert fake.calls[2].url.path == f"/v1/sandboxes/{SBX['id']}/commands/web"
    plain = Fake([SBX, (201, CMD)])
    Sandbox.create(client=plain.client()).spawn("true")
    assert not {"name", "restart", "max_restarts", "keep"} & set(json.loads(plain.calls[1].content))


def test_secrets_named_on_create_and_on_a_command_and_set_list_get_delete() -> None:
    info = {"name": "OPENAI_API_KEY", "version": 1, "created_at": "2026-11-21T00:00:00Z", "updated_at": "2026-11-21T00:00:00Z"}
    fake = Fake([{**SBX, "secrets": ["OPENAI_API_KEY"]}, CMD, (201, info), {"secrets": [info]}, info, {"name": "OPENAI_API_KEY", "deleted": True}])
    c = fake.client()
    sbx = Sandbox.create(secrets=["OPENAI_API_KEY"], client=c)
    assert json.loads(fake.calls[0].content)["secrets"] == ["OPENAI_API_KEY"]
    assert sbx.secrets == ["OPENAI_API_KEY"]
    sbx.spawn("env", secrets=["DB_PASSWORD"])
    assert json.loads(fake.calls[1].content)["secrets"] == ["DB_PASSWORD"]
    s = Secret.set("OPENAI_API_KEY", "sk-1", client=c)
    assert json.loads(fake.calls[2].content) == {"name": "OPENAI_API_KEY", "value": "sk-1"}
    assert (s.name, s.version) == ("OPENAI_API_KEY", 1)
    assert [x.name for x in Secret.list(client=c)] == ["OPENAI_API_KEY"]
    Secret.get("OPENAI_API_KEY", client=c).delete()
    assert (fake.calls[5].method, fake.calls[5].url.path) == ("DELETE", "/v1/secrets/OPENAI_API_KEY")



def test_what_a_secret_may_be_used_for_rules_on_set_update_without_the_value_and_a_sandbox_narrowing_them() -> None:
    base = {"name": "GITHUB_TOKEN", "mode": "protected", "hosts": ["github.com", "api.github.com"], "headers": [], "version": 1,
            "last_used_at": None, "created_at": "2026-12-30T09:00:00Z", "updated_at": "2026-12-30T09:00:00Z"}
    ro = {**base, "read_only": True, "allow": ["POST /repos/acme/app/issues"], "deny": []}
    fake = Fake([(201, ro), {**ro, "read_only": False, "allow": [], "deny": ["DELETE /**"]}, SBX])
    c = fake.client()
    s = Secret.set("GITHUB_TOKEN", "ghp_1", read_only=True, allow=["POST /repos/acme/app/issues"], client=c)
    assert json.loads(fake.calls[0].content) == {"name": "GITHUB_TOKEN", "value": "ghp_1", "read_only": True, "allow": ["POST /repos/acme/app/issues"]}
    assert (s.read_only, s.allow, s.deny) == (True, ["POST /repos/acme/app/issues"], [])
    # each argument given replaces, an empty list included; the value is never sent
    u = Secret.update("GITHUB_TOKEN", read_only=False, allow=[], deny=["DELETE /**"], client=c)
    assert (fake.calls[1].method, fake.calls[1].url.path) == ("PATCH", "/v1/secrets/GITHUB_TOKEN")
    assert json.loads(fake.calls[1].content) == {"read_only": False, "allow": [], "deny": ["DELETE /**"]}
    assert (u.read_only, u.allow, u.deny) == (False, [], ["DELETE /**"])
    # a secret from before rules existed answers none
    old = Secret(c, base)
    assert (old.read_only, old.allow, old.deny) == (False, [], [])
    Sandbox.create(secrets=["A", {"secret": "GITHUB_TOKEN", "read_only": True, "deny": ["* /repos/acme/secret/**"]}],
                   secret_values=[{"name": "USER_KEY", "value": "u", "hosts": ["api.example.com"], "allow": ["POST /v1/messages"]}], client=c)
    sent = json.loads(fake.calls[2].content)
    assert sent["secrets"] == ["A", {"secret": "GITHUB_TOKEN", "read_only": True, "deny": ["* /repos/acme/secret/**"]}]
    assert sent["secret_values"] == [{"name": "USER_KEY", "value": "u", "hosts": ["api.example.com"], "allow": ["POST /v1/messages"]}]


def test_caps_the_most_requests_a_sandbox_may_send_with_a_secret_set_read_and_taken_off() -> None:
    base = {"name": "OPENAI_API_KEY", "mode": "protected", "hosts": ["api.openai.com"], "headers": [], "read_only": False, "allow": [], "deny": [],
            "version": 1, "last_used_at": None, "created_at": "2026-12-30T09:00:00Z", "updated_at": "2026-12-30T09:00:00Z"}
    fake = Fake([(201, {**base, "per_minute": 60, "per_day": 5000}), {**base, "per_minute": None, "per_day": 100}, SBX])
    c = fake.client()
    s = Secret.set("OPENAI_API_KEY", "sk-1", per_minute=60, per_day=5000, client=c)
    assert json.loads(fake.calls[0].content) == {"name": "OPENAI_API_KEY", "value": "sk-1", "per_minute": 60, "per_day": 5000}
    assert (s.per_minute, s.per_day) == (60, 5000)
    # 0 takes a cap off, a number sets it, nothing given leaves it
    u = Secret.update("OPENAI_API_KEY", per_minute=0, per_day=100, client=c)
    assert json.loads(fake.calls[1].content) == {"per_minute": None, "per_day": 100}
    assert (u.per_minute, u.per_day) == (None, 100)
    Sandbox.create(secrets=[{"secret": "OPENAI_API_KEY", "per_minute": 10}], client=c)
    assert json.loads(fake.calls[2].content)["secrets"] == [{"secret": "OPENAI_API_KEY", "per_minute": 10}]


def test_checkpoints_and_rewind_save_a_sandbox_list_its_save_points_go_back_to_one() -> None:
    cp = {"name": "before-migration", "why": "user", "note": None, "created_at": "2026-12-30T09:00:00Z"}
    fake = Fake([SBX, (201, {"id": SBX["id"], **cp}), (201, {"id": SBX["id"], **cp, "name": "cp-1"}), {"id": SBX["id"], "checkpoints": [cp]},
                 {"id": SBX["id"], "rewound_to": cp, "undo": "cp-2", "status": "running"}, {"id": SBX["id"], "rewound_to": cp, "undo": None, "status": "running"}, {"deleted": True}])
    sbx = Sandbox.get(SBX["id"], client=fake.client())
    assert sbx.checkpoint("before-migration")["name"] == "before-migration"
    assert (fake.calls[1].method, fake.calls[1].url.path, json.loads(fake.calls[1].content)) == ("POST", f"/v1/sandboxes/{SBX['id']}/checkpoints", {"name": "before-migration"})
    assert sbx.checkpoint(note="all well")["name"] == "cp-1"
    assert json.loads(fake.calls[2].content) == {"note": "all well"}
    assert [c["name"] for c in sbx.checkpoints()] == ["before-migration"]
    r = sbx.rewind("before-migration")
    assert (fake.calls[4].url.path, json.loads(fake.calls[4].content), r["rewound_to"]["name"], r["undo"]) == (f"/v1/sandboxes/{SBX['id']}/rewind", {"to": "before-migration"}, "before-migration", "cp-2")
    sbx.rewind()
    assert json.loads(fake.calls[5].content) == {}
    sbx.delete_checkpoint("before-migration")
    assert (fake.calls[6].method, fake.calls[6].url.path) == ("DELETE", f"/v1/sandboxes/{SBX['id']}/checkpoints/before-migration")


def test_schedules_add_list_run_delete() -> None:
    s = {"id": "0b0e2f6e-1111-4222-8333-444455556666", "cron": "0 7 * * 1-5", "timezone": "Europe/Paris", "command": "npm run report", "cwd": None,
         "secrets": [], "next_run_at": "2027-01-04T06:00:00Z", "last_run": None, "created_at": "2026-12-31T00:00:00Z"}
    ran = {**s, "last_run": {"at": "x", "status": "running", "exit_code": None, "output": "", "error": None}}
    fake = Fake([SBX, (201, {"schedule": s}), {"schedules": [s]}, (202, {"schedule": ran}), {"id": s["id"], "deleted": True}])
    sbx = Sandbox.get(SBX["id"], client=fake.client())
    made = sbx.schedule("0 7 * * 1-5", "npm run report", timezone="Europe/Paris")
    assert (fake.calls[1].method, fake.calls[1].url.path, json.loads(fake.calls[1].content)) == (
        "POST", f"/v1/sandboxes/{SBX['id']}/schedules", {"cron": "0 7 * * 1-5", "command": "npm run report", "timezone": "Europe/Paris"})
    assert made["next_run_at"] == "2027-01-04T06:00:00Z"
    assert [x["cron"] for x in sbx.schedules()] == ["0 7 * * 1-5"]
    assert sbx.run_schedule(s["id"])["last_run"]["status"] == "running"
    assert (fake.calls[3].method, fake.calls[3].url.path) == ("POST", f"/v1/sandboxes/{SBX['id']}/schedules/{s['id']}/run")
    sbx.delete_schedule(s["id"])
    assert (fake.calls[4].method, fake.calls[4].url.path) == ("DELETE", f"/v1/sandboxes/{SBX['id']}/schedules/{s['id']}")


def test_stats_of_one_and_of_all_and_activity() -> None:
    st = {"id": SBX["id"], "name": "my-app", "status": "running", "runtime": "standard", "vcpus": 2, "awake_since": "2026-12-30T09:00:00Z", "awake_seconds": 60,
          "cpu_percent": 166.6, "memory_mb": 720, "memory_limit_mb": 4096, "disk_mb": 300, "network_rx_bytes": 6494, "network_tx_bytes": 1823,
          "cost": {"this_wake": 0.0004, "today": 0.01, "total": 0.43}}
    item = {"at": "2026-12-30T09:00:00Z", "kind": "woke", "reason": "request", "text": "woke: a request to its address"}
    fake = Fake([{"sandboxes": [st]}, SBX, st, {"id": SBX["id"], "activity": [item], "has_more": False}])
    c = fake.client()
    every = Sandbox.list_stats(labels={"team": "a"}, client=c)
    assert (fake.calls[0].method, fake.calls[0].url.path, fake.calls[0].url.params.get("label.team"), every[0]["cpu_percent"]) == ("GET", "/v1/sandboxes/stats", "a", 166.6)
    sbx = Sandbox.get(SBX["id"], client=c)
    s = sbx.stats()
    assert (fake.calls[2].url.path, s["cost"]["total"], s["memory_mb"]) == (f"/v1/sandboxes/{SBX['id']}/stats", 0.43, 720)
    a = sbx.activity(limit=10, before="2026-12-31T00:00:00Z")
    assert (fake.calls[3].url.path, fake.calls[3].url.params.get("limit"), fake.calls[3].url.params.get("before"), a[0]["text"]) == (
        f"/v1/sandboxes/{SBX['id']}/activity", "10", "2026-12-31T00:00:00Z", "woke: a request to its address")


def test_private_addresses_private_on_create_and_update_share_links_revoke() -> None:
    info = {"id": "0b0e2f6e-1111-4222-8333-444455556666", "port": None, "note": "for Sam", "expires_at": "2026-12-31T09:00:00Z", "last_used_at": None,
            "created_at": "2026-12-30T09:00:00Z"}
    made = {**info, "token": "fl_abcdefghijklmnopqrstuvwxyzABCDEF", "url": "https://sbx-0000000001--acme.fibre.run/?fibre_link=fl_abcdefghijklmnopqrstuvwxyzABCDEF", "private": True}
    fake = Fake([(201, {**SBX, "private": True}), (201, made), (201, {**made, "port": 3000}), {"id": SBX["id"], "private": True, "links": [info]},
                 {"id": SBX["id"], "link": info["id"], "revoked": True}, {**SBX, "private": False}])
    sbx = Sandbox.create(private=True, client=fake.client())
    assert json.loads(fake.calls[0].content) == {"private": True}
    assert sbx.private is True
    link = sbx.share(note="for Sam")
    assert (fake.calls[1].method, fake.calls[1].url.path, json.loads(fake.calls[1].content)) == ("POST", f"/v1/sandboxes/{SBX['id']}/links", {"note": "for Sam"})
    assert (link["url"], link["token"], link["port"]) == (made["url"], made["token"], None)
    assert sbx.share(port=3000, expires_in=3600)["port"] == 3000
    assert json.loads(fake.calls[2].content) == {"port": 3000, "expires_in_sec": 3600}
    assert [(x["id"], x["note"]) for x in sbx.links()] == [(info["id"], "for Sam")]
    sbx.revoke_link(info["id"])
    assert (fake.calls[4].method, fake.calls[4].url.path) == ("DELETE", f"/v1/sandboxes/{SBX['id']}/links/{info['id']}")
    sbx.update(private=False)
    assert (fake.calls[5].method, json.loads(fake.calls[5].content), sbx.private) == ("PATCH", {"private": False}, False)


def test_embed_links_and_revoke() -> None:
    link = {"id": SBX["id"], "view": "desktop", "url": "https://example.test/v1/embed/x", "origins": ["https://app.example.com"], "read_only": True,
            "expires_at": "2030-01-01T00:00:00.000Z"}
    fake = Fake([SBX, (201, link), {"id": SBX["id"], "revoked": 1}])
    sbx = Sandbox.get(SBX["id"], client=fake.client())
    e = sbx.embed("desktop", origins=["https://app.example.com"], read_only=True, expires_in=600)
    assert (fake.calls[1].method, fake.calls[1].url.path) == ("POST", f"/v1/sandboxes/{SBX['id']}/embed")
    assert json.loads(fake.calls[1].content) == {"view": "desktop", "origins": ["https://app.example.com"], "expires_in_sec": 600, "read_only": True}
    assert (e["url"], e["read_only"]) == (link["url"], True)
    assert sbx.revoke_embeds() == 1
    assert fake.calls[2].method == "DELETE"


def test_sessions_for_a_web_page() -> None:
    sess = {"id": SBX["id"], "token": "fb_live_session", "api_url": "https://api.example.test", "expires_at": "2030-01-01T00:00:00.000Z"}
    fake = Fake([SBX, (201, sess), {"id": SBX["id"], "revoked": 1}])
    sbx = Sandbox.get(SBX["id"], client=fake.client())
    assert sbx.session(expires_in=600) == sess
    assert (fake.calls[1].url.path, json.loads(fake.calls[1].content)) == (f"/v1/sandboxes/{SBX['id']}/sessions", {"expires_in_sec": 600})
    assert sbx.revoke_sessions() == 1


def test_adopt_a_sandbox_becomes_what_another_one_is_now() -> None:
    cp = {"name": "cp-4", "why": "rewind", "note": "kept from sbx-0000000002", "created_at": "2026-12-30T09:00:00Z"}
    answer = {"id": SBX["id"], "adopted_from": "sbx-0000000002", "checkpoint": cp, "undo": "cp-3", "status": "running"}
    fake = Fake([SBX, {**SBX, "id": "sbx-0000000002"}, answer, answer])
    c = fake.client()
    sbx, other = Sandbox.get(SBX["id"], client=c), Sandbox.get("sbx-0000000002", client=c)
    r = sbx.adopt(other)
    assert (fake.calls[2].method, fake.calls[2].url.path, json.loads(fake.calls[2].content)) == ("POST", f"/v1/sandboxes/{SBX['id']}/adopt", {"from": "sbx-0000000002"})
    assert (r["adopted_from"], r["checkpoint"]["name"], r["undo"]) == ("sbx-0000000002", "cp-4", "cp-3")
    sbx.adopt("sbx-0000000002")
    assert json.loads(fake.calls[3].content) == {"from": "sbx-0000000002"}


def test_the_request_log_a_sandboxs_requests_with_its_secrets_filtered() -> None:
    line = {"at": "2026-12-30T09:15:41.000Z", "secret": "GITHUB_TOKEN", "method": "DELETE", "host": "api.github.com", "path": "/repos/acme/app",
            "kind": None, "status": 403, "refused": "rule", "reason": "this secret is read-only here"}
    fake = Fake([SBX, {"id": SBX["id"], "requests": [line], "has_more": False}, {"id": SBX["id"], "requests": [], "has_more": False}])
    sbx = Sandbox.get(SBX["id"], client=fake.client())
    log = sbx.secret_log(name="GITHUB_TOKEN", refused=True, since="2026-12-30T09:00:00Z", limit=50)
    assert (fake.calls[1].method, fake.calls[1].url.path) == ("GET", f"/v1/sandboxes/{SBX['id']}/secrets/log")
    assert dict(fake.calls[1].url.params) == {"name": "GITHUB_TOKEN", "refused": "1", "since": "2026-12-30T09:00:00Z", "limit": "50"}
    assert (log[0]["secret"], log[0]["refused"], log[0]["reason"]) == ("GITHUB_TOKEN", "rule", "this secret is read-only here")
    assert sbx.secret_log() == []
    assert fake.calls[2].url.query == b""


def test_protected_secrets_hosts_headers_direct_and_block_on_a_sandbox() -> None:
    prot = {"name": "STRIPE_SECRET_KEY", "mode": "protected", "hosts": ["api.stripe.com"], "headers": [], "version": 1,
            "last_used_at": "2026-12-30T10:00:00Z", "created_at": "2026-12-30T09:00:00Z", "updated_at": "2026-12-30T09:00:00Z"}
    shop = {**prot, "name": "SHOP_TOKEN", "hosts": ["acme.myshopify.com"], "headers": ["x-shopify-access-token"], "last_used_at": None}
    direct = {**prot, "name": "DATABASE_URL", "mode": "direct", "hosts": [], "last_used_at": None}
    used = {"name": "STRIPE_SECRET_KEY", "mode": "protected", "hosts": ["api.stripe.com"], "headers": [], "blocked": False, "requests": 7, "refused": 1, "last_used_at": "2026-12-30T10:00:00Z"}
    fake = Fake([(201, prot), (201, shop), (201, direct), (201, prot), SBX, {"blocked": True}, {"blocked": False}, {"id": SBX["id"], "secrets": [used]}])
    c = fake.client()
    a = Secret.set("STRIPE_SECRET_KEY", "sk_live_1", hosts=["api.stripe.com"], client=c)
    assert json.loads(fake.calls[0].content) == {"name": "STRIPE_SECRET_KEY", "value": "sk_live_1", "hosts": ["api.stripe.com"]}
    assert (a.mode, a.protected, a.hosts, a.headers) == ("protected", True, ["api.stripe.com"], [])
    assert a.last_used_at is not None and a.last_used_at.isoformat().startswith("2026-12-30T10:00:00")
    b = Secret.set("SHOP_TOKEN", "shpat_1", hosts=["acme.myshopify.com"], headers=["x-shopify-access-token"], client=c)
    assert json.loads(fake.calls[1].content)["headers"] == ["x-shopify-access-token"]
    assert (b.headers, b.last_used_at) == (["x-shopify-access-token"], None)
    d = Secret.set("DATABASE_URL", "postgres://x", direct=True, client=c)
    assert json.loads(fake.calls[2].content) == {"name": "DATABASE_URL", "value": "postgres://x", "direct": True}
    assert (d.mode, d.protected) == ("direct", False)
    # a value alone sends nothing else: the secret keeps its mode, hosts and headers
    Secret.set("STRIPE_SECRET_KEY", "sk_live_2", client=c)
    assert json.loads(fake.calls[3].content) == {"name": "STRIPE_SECRET_KEY", "value": "sk_live_2"}
    sbx = Sandbox.get(SBX["id"], client=c)
    sbx.block_secret("STRIPE_SECRET_KEY")
    sbx.unblock_secret("STRIPE_SECRET_KEY")
    assert (fake.calls[5].method, fake.calls[5].url.path) == ("POST", f"/v1/sandboxes/{SBX['id']}/secrets/STRIPE_SECRET_KEY/block")
    assert (fake.calls[6].method, fake.calls[6].url.path) == ("DELETE", f"/v1/sandboxes/{SBX['id']}/secrets/STRIPE_SECRET_KEY/block")
    g = Fake([SBX])
    Sandbox.create(secrets=["A", {"secret": "B", "env": "C"}, {"secret": "K", "file": "/home/user/k"}],
                   secret_values=[{"name": "USER_KEY", "value": "u", "hosts": ["api.example.com"]}], client=g.client())
    sent = json.loads(g.calls[0].content)
    assert sent["secrets"] == ["A", {"secret": "B", "env": "C"}, {"secret": "K", "file": "/home/user/k"}]
    assert sent["secret_values"] == [{"name": "USER_KEY", "value": "u", "hosts": ["api.example.com"]}]
    mine = sbx.list_secrets()
    assert (fake.calls[7].method, fake.calls[7].url.path) == ("GET", f"/v1/sandboxes/{SBX['id']}/secrets")
    assert (mine[0]["name"], mine[0]["requests"], mine[0]["refused"], mine[0]["blocked"]) == ("STRIPE_SECRET_KEY", 7, 1, False)

def test_lifetime_none_means_kept_and_update_sets_or_removes_it() -> None:
    fake = Fake([{**SBX, "expires_at": None}, SBX, {**SBX, "expires_at": None}, SBX])
    sbx = Sandbox.create(client=fake.client())
    assert sbx.expires_at is None
    sbx.update(lifetime=7200)
    assert json.loads(fake.calls[1].content) == {"lifetime_sec": 7200}
    assert sbx.expires_at is not None and sbx.expires_at.year == 2026
    sbx.update(lifetime=None)
    assert json.loads(fake.calls[2].content) == {"lifetime_sec": None}
    assert sbx.expires_at is None
    sbx.update(idle_timeout=60)
    assert json.loads(fake.calls[3].content) == {"idle_timeout_sec": 60}


async def test_async_update_removes_the_lifetime_with_none() -> None:
    fake = Fake([{**SBX, "expires_at": None}])
    c = fake.async_client()
    sbx = AsyncSandbox(c, SBX)  # type: ignore[arg-type]
    await sbx.update(lifetime=None)
    assert json.loads(fake.calls[0].content) == {"lifetime_sec": None}
    assert sbx.expires_at is None
    await c.close()


def test_the_default_async_client_is_one_per_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    from fibre import _client

    monkeypatch.setenv("FIBRE_API_KEY", "k")
    monkeypatch.setattr(_client, "_shared_async", None)

    async def two() -> tuple[AsyncFibre, AsyncFibre]:
        return _client.default_async_client(), _client.default_async_client()

    a, b = asyncio.run(two())
    c, _ = asyncio.run(two())
    assert a is b and c is not a

