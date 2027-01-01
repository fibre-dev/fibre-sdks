"""The async API: ``AsyncSandbox``, ``AsyncCommand`` and ``AsyncFiles``, with the same methods as the sync ones."""

from __future__ import annotations

import builtins
import json
import time
import uuid
from datetime import datetime
from typing import Any, cast, AsyncGenerator, AsyncIterator

from . import _core
from ._computer import AsyncComputer
from ._domains import AsyncDomains
from ._client import AsyncFibre, default_async_client
from ._types import BrowserLinks, CommandData, CommandLine, CommandResult, DesktopLink, FileEntry, FileStat, Need, OutputChunk, Runtime, SandboxData, Size, SnapshotData
from .errors import FibreConnectionError, FibreTimeoutError


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class AsyncSandbox:
    """
    A sandbox: an isolated Linux machine for code you do not want on your own. Create one, run commands in it, move
    files in and out, and delete it when you are done. When nobody uses it, it sleeps with its memory and comes back
    on the next call: every method works the same whether it is awake or asleep.

    The same as ``Sandbox``, for ``asyncio``. Used as an async context manager
    (``async with await AsyncSandbox.create() as sbx:``), it is deleted at the end of the block.
    """

    def __init__(self, client: AsyncFibre, data: SandboxData):
        self._client = client
        self._data = data
        self.id: str = data["id"]
        self.files = AsyncFiles(client, self.id)
        """Its files: write, read, list, stat, remove."""
        self.computer = AsyncComputer(client, self.id)
        self.domains = AsyncDomains(client, self.id)
        """Its custom domains: ``add``, ``list``, ``remove``."""
        """Its desktop (``needs=["desktop"]``), driven as computer-use models do: screenshots, clicks, typing, keys; and
        the model makers' own calls with ``anthropic()``, ``openai()``, ``gemini()``."""

    @classmethod
    async def create(
        cls,
        *,
        image: str | None = None,
        size: Size | None = None,
        runtime: Runtime | None = None,
        needs: list[Need] | None = None,
        init: str | None = None,
        env: dict[str, str] | None = None,
        secrets: builtins.list[str | dict[str, str]] | None = None,
        secret_values: builtins.list[dict[str, Any]] | None = None,
        labels: dict[str, str] | None = None,
        idle_timeout: int | None = None,
        lifetime: int | None = None,
        exposed_port: int | None = None,
        public_ports: builtins.list[int] | None = None,
        private: bool | None = None,
        hooks: dict[str, str] | None = None,
        snapshot: str | None = None,
        network: dict[str, Any] | None = None,
        entrypoint: list[str] | None = None,
        ready: str | None = None,
        timeout: float = 300,
        idempotency_key: str | None = None,
        client: AsyncFibre | None = None,
    ) -> AsyncSandbox:
        """
        Create and start a sandbox; the answer comes once it is running.

        :param image: the image to run; Fibre's default image (a shell, Python, Node, git and a browser) unless given.
        :param size: ``xsmall``, ``small``, ``medium``, ``large`` or ``xlarge``; ``small`` if left out.
        :param runtime: ``standard`` for most work, ``vm`` for a full virtual machine with its own kernel — also the
            fastest for package installs, builds and test suites; Fibre picks unless given.
        :param needs: what it needs: ``docker``, ``fuse``, ``cgroups``, ``loop``, ``iptables`` (these call for
            ``vm``), ``browser``, ``desktop``.
        :param init: ``systemd`` as the first process (``vm`` only).
        :param env: environment variables for everything run in it.
        :param secrets: stored secrets (``Secret.set``) every command in it gets as environment variables, by name;
            ``{"secret": NAME, "env": VAR}`` gives one under another variable's name, ``{"secret": NAME, "file": PATH}``
            as a file at an absolute path, readable by the sandbox's user alone (an SSH key, a ``.npmrc``).
            ``"read_only"``, ``"allow"`` and ``"deny"`` in such a dict narrow what this sandbox may use the secret
            for: a request must pass these rules and the stored secret's own.
        :param secret_values: secrets for this sandbox alone, never stored with your account's (each of your users'
            sandboxes gets that user's own keys): ``{"name": ..., "value": ..., "hosts": [...]}`` protected to its
            hosts (with ``"read_only"``, ``"allow"``, ``"deny"`` for what it may be used for), or ``"direct": True``.
            Gone with the sandbox.
            Only the names are kept with the sandbox; the values are read at each start. Prefer ``secrets`` on the one
            command that needs a secret.
        :param labels: your own labels, to find it again with ``Sandbox.list(labels=…)``.
        :param idle_timeout: seconds without activity before it sleeps (300); 0 never sleeps.
        :param lifetime: seconds before it is deleted automatically, 60 up to 10 years; left out, it is kept until you
            delete it. Change or remove it later with ``update()``.
        :param exposed_port: the port its ``url`` serves.
        :param public_ports: other ports, up to 10, each with its own public address (``port_url(port)``), such as
            ``[3000, 5173]``. A program that listens only on ``localhost`` is reachable too.
        :param private: ``True``: its addresses open only with a share link (``share()``), not for everybody who has
            them. A visit without a link gets a 401 and does not wake it.
        :param hooks: commands it runs around sleep: ``{"before_sleep": "…"}`` before it sleeps when idle (10 seconds to
            finish), ``{"after_wake": "…"}`` in the background each time it wakes. Their output: ``command("before-sleep")``
            / ``command("after-wake")``.
        :param snapshot: start from a snapshot: a sandbox saved with its memory, already running where it was.
        :param network: which sites it may reach: ``{"block": True}``, or ``{"allow": ["example.com", …]}``.
        :param entrypoint: the command its image runs, instead of the image's own.
        :param ready: ``process``: answer once it runs (the default with Fibre's image); ``port``: once something
            listens on ``exposed_port`` (the default with an image of your own). Pass ``process`` for an image that
            serves nothing.
        :param timeout: seconds to wait for the answer (300): a first start of an image can take a while.
        :param idempotency_key: your own key for this create, such as a job's ID: the same key again (a retried job, a
            process that restarted) returns the sandbox the first call made instead of a second one.
        """
        c = client or default_async_client()
        body = _core.create_body(image=image, size=size, runtime=runtime, needs=needs, init=init, env=env, secrets=secrets, secret_values=secret_values, labels=labels, idle_timeout=idle_timeout,
                                 lifetime=lifetime, exposed_port=exposed_port, public_ports=public_ports, private=private, snapshot=snapshot, network=network, entrypoint=entrypoint, ready=ready,
                                 hooks=hooks)
        # the same key on a retry returns the first sandbox instead of making a second one. A 503 is not retried: it can
        # be a start that failed for good (a port that never opened), not a busy platform
        data = await c.json("POST", "/v1/sandboxes", json=body, headers={"idempotency-key": idempotency_key or str(uuid.uuid4())}, retry="transient", timeout=timeout)
        return cls(c, data)

    @classmethod
    async def get(cls, id: str, *, client: AsyncFibre | None = None) -> AsyncSandbox:
        """A sandbox you created earlier, by its ID, asleep or awake."""
        c = client or default_async_client()
        return cls(c, await c.json("GET", _core.path("v1", "sandboxes", id)))

    @classmethod
    async def list_stats(cls, *, labels: dict[str, str] | None = None, client: AsyncFibre | None = None) -> builtins.list[dict[str, Any]]:
        """
        What every sandbox is doing and costing now (at most 100: awake first), optionally by labels. Reading never
        wakes one. Each is a dict as ``stats()`` returns.
        """
        c = client or default_async_client()
        params = {f"label.{k}": v for k, v in (labels or {}).items()}
        return builtins.list((await c.json("GET", "/v1/sandboxes/stats", params=params))["sandboxes"])

    @classmethod
    async def list(cls, *, labels: dict[str, str] | None = None, page_size: int | None = None, client: AsyncFibre | None = None) -> AsyncIterator[AsyncSandbox]:
        """Every sandbox of the account, newest first, optionally by labels; the pages are fetched as you go."""
        c = client or default_async_client()
        cursor: str | None = None
        while True:
            page = await c.json("GET", "/v1/sandboxes", params=_core.list_params(labels, page_size, cursor))
            for s in page["sandboxes"]:
                yield cls(c, s)
            cursor = page.get("next_cursor")
            if not cursor:
                return

    async def __aenter__(self) -> AsyncSandbox:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.delete()

    def __repr__(self) -> str:
        return f"<AsyncSandbox {self.id} {self.status}>"

    @property
    def status(self) -> str:
        """``running`` while awake, ``standby`` while it sleeps."""
        return self._data["status"]

    @property
    def runtime(self) -> Runtime:
        return self._data["runtime"]

    @property
    def runtime_reason(self) -> str | None:
        """Why it runs on its runtime (``default``, ``requested``, ``needs:docker``, …), as the create answered."""
        return self._data.get("runtime_reason")

    @property
    def url(self) -> str:
        """Its public https address: anyone who has it can open what the sandbox serves on its exposed port."""
        return self._data["url"]

    @property
    def hostname(self) -> str:
        return self._data["hostname"]

    @property
    def size(self) -> str | None:
        """Its size (``xsmall`` … ``xlarge``), from its CPU and memory."""
        return self._data.get("size")

    @property
    def public_ports(self) -> builtins.list[int]:
        """The ports besides the exposed one that have their own public address."""
        return self._data.get("public_ports") or []

    def port_url(self, port: int) -> str | None:
        """The public https address of a port in ``public_ports``; ``None`` for a port not published (``update(public_ports=…)``)."""
        return (self._data.get("port_urls") or {}).get(str(port))

    @property
    def private(self) -> bool:
        """``True``: its addresses open only with a share link (``share()``); ``False``: for anybody who has them."""
        return bool(self._data.get("private"))

    @property
    def hooks(self) -> dict[str, str]:
        """The commands it runs around sleep: ``before_sleep``, ``after_wake`` (``{}`` when none)."""
        hooks: dict[str, object] = dict(self._data.get("hooks") or {})
        return {k: v for k, v in hooks.items() if isinstance(v, str)}

    @property
    def labels(self) -> dict[str, str]:
        return self._data["labels"]

    @property
    def secrets(self) -> builtins.list[str]:
        """The stored secrets it gets as environment variables, by name (never their values)."""
        return self._data.get("secrets", [])

    @property
    def expires_at(self) -> datetime | None:
        """When its lifetime ends and it is deleted; ``None`` when it has none (kept until you delete it)."""
        when = self._data.get("expires_at")
        return _time(when) if when else None

    @property
    def idle_timeout(self) -> int:
        """Seconds without activity before it sleeps."""
        return self._data["idle_timeout_sec"]

    @property
    def data(self) -> SandboxData:
        """Everything the API said about it."""
        return self._data

    async def refresh(self) -> AsyncSandbox:
        """Its current state, from the API."""
        self._data = {**self._data, **await self._client.json("GET", _core.path("v1", "sandboxes", self.id))}
        return self

    async def update(self, *, lifetime: int | None = _core.UNSET, idle_timeout: int | None = None, labels: dict[str, str] | None = None,
               public_ports: builtins.list[int] | None = None, private: bool | None = None, size: str | None = None,
               restart: bool | None = None, hooks: dict[str, str | None] | None = _core.UNSET) -> AsyncSandbox:
        """Set a new lifetime (seconds, counted from now) or remove it (``None``: kept until you delete it), change its size,
        idle timeout, labels or published ports (the whole list: ``[]`` takes every one down), or make its addresses
        private (``private=True``: they open only with a share link) or public again. A new ``size`` applies at once
        on ``standard`` (programs keep running), when it wakes if asleep, and on a running ``vm`` when it next starts, or now
        with ``restart=True`` (files kept, running programs stop); ``data["resize"]["applied"]`` says which. ``hooks``
        sets the commands it runs around sleep: a hook left out stays, ``None`` as its value takes it away,
        ``hooks=None`` takes both."""
        body = _core.compact({"idle_timeout_sec": idle_timeout, "labels": labels, "public_ports": list(public_ports) if public_ports is not None else None,
                              "private": private, "size": size, "restart": restart})
        if lifetime is not _core.UNSET:
            body["lifetime_sec"] = lifetime
        if hooks is not _core.UNSET:
            body["hooks"] = hooks
        self._data = {**self._data, **await self._client.json("PATCH", _core.path("v1", "sandboxes", self.id), json=body)}
        return self

    async def list_secrets(self) -> builtins.list[dict[str, Any]]:
        """
        This sandbox's secrets: how each is kept (``mode``: protected or direct), where it may go (``hosts``), whether
        it is ``blocked`` here, what it may be used for (``read_only``, ``allow``, ``deny``, and ``narrowed_to`` for
        the rules this sandbox narrowed it with), and how many of the sandbox's requests used it (``requests``) or
        were ``refused``. Never a value.
        """
        return builtins.list((await self._client.json("GET", _core.path("v1", "sandboxes", self.id, "secrets")))["secrets"])

    async def schedule(self, cron: str, command: CommandLine, *, timezone: str | None = None, cwd: str | None = None,
                 secrets: builtins.list[str] | None = None) -> dict[str, Any]:
        """
        Run a command in this sandbox at the times of a cron expression (``"0 7 * * 1-5"``, ``"@hourly"``), in
        ``timezone`` (UTC unless given). A sleeping sandbox wakes for each run and sleeps again after; the last run's
        outcome is kept. A string runs in ``sh -c``; ``secrets`` are stored secrets given to each run by name.
        """
        body = _core.compact({"cron": cron, "command": command if isinstance(command, str) else builtins.list(command), "timezone": timezone,
                              "cwd": cwd, "secrets": builtins.list(secrets) if secrets is not None else None})
        return cast(dict[str, Any], (await self._client.json("POST", _core.path("v1", "sandboxes", self.id, "schedules"), json=body))["schedule"])

    async def schedules(self) -> builtins.list[dict[str, Any]]:
        """This sandbox's schedules, each with ``next_run_at`` and ``last_run`` (``status``, ``exit_code``, ``output``)."""
        return builtins.list((await self._client.json("GET", _core.path("v1", "sandboxes", self.id, "schedules")))["schedules"])

    async def run_schedule(self, id: str) -> dict[str, Any]:
        """Run a schedule now, besides its times; its outcome lands in ``last_run``."""
        return cast(dict[str, Any], (await self._client.json("POST", _core.path("v1", "sandboxes", self.id, "schedules", id, "run")))["schedule"])

    async def delete_schedule(self, id: str) -> None:
        await self._client.request("DELETE", _core.path("v1", "sandboxes", self.id, "schedules", id))

    async def wait_for_port(self, port: int, *, timeout: float = 30) -> None:
        """
        Wait until a program in the sandbox listens on ``port`` (on any address): after starting a server, before
        sending it requests. Raises ``FibreTimeoutError`` after ``timeout`` seconds (30).
        """
        if not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError(f"{port} is not a port")
        r = await self.run(["sh", "-c", _core.WAIT_PORT, "fibre-wait-port", str(port), str(int(-(-timeout // 1)))], timeout=timeout + 30)
        if r.exit_code == 124:
            raise FibreTimeoutError(f"Nothing listens on port {port} in {self.id} after {timeout:g} s")
        if r.exit_code != 0:
            raise FibreConnectionError(f"Waiting for port {port} failed: {r.stderr.strip() or f'exit {r.exit_code}'}")

    async def stats(self) -> dict[str, Any]:
        """
        What this sandbox is doing and costing now. Reading never wakes it. ``cpu_percent`` (of one core, up to
        ``vcpus`` × 100), ``memory_mb``, ``disk_mb``, ``network_rx_bytes``, ``network_tx_bytes`` and ``awake_seconds``
        while awake (``None`` asleep), and ``cost``: ``this_wake``, ``today`` and ``total`` in US dollars.
        """
        return cast(dict[str, Any], await self._client.json("GET", _core.path("v1", "sandboxes", self.id, "stats")))

    async def activity(self, *, limit: int | None = None, before: str | None = None) -> builtins.list[dict[str, Any]]:
        """
        What happened to this sandbox, newest first: when and why it woke, when it slept and what that cost, crashes,
        changes, checkpoints, share links and refused key requests. Each has ``at``, ``kind`` and ``text``; ``before``
        (an item's ``at``) gives the next page.
        """
        params = _core.compact({"limit": limit, "before": before})
        return builtins.list((await self._client.json("GET", _core.path("v1", "sandboxes", self.id, "activity"), params=params))["activity"])

    async def share(self, *, port: int | None = None, expires_in: int | None = None, note: str | None = None) -> dict[str, Any]:
        """
        A link that opens this sandbox's addresses for whoever has it: for a private sandbox (``private=True``), the
        way in. Send ``url`` to a person (it opens in a browser and keeps working as they click around) or give it
        to a webhook; a program sends ``token`` in the ``x-fibre-link`` header. Your app never sees the link. It
        works for 24 hours unless ``expires_in`` (seconds, a year at most) says otherwise; ``port`` keeps it to one
        published port. Returns ``id``, ``url``, ``token``, ``port``, ``note``, ``expires_at`` and ``private``; the
        ``url`` and ``token`` are in this answer only.
        """
        body = {k: v for k, v in (("port", port), ("expires_in_sec", expires_in), ("note", note)) if v is not None}
        return cast(dict[str, Any], await self._client.json("POST", _core.path("v1", "sandboxes", self.id, "links"), json=body))

    async def links(self) -> builtins.list[dict[str, Any]]:
        """This sandbox's live share links, newest first: what each opens, until when, when it was last used. Never a token."""
        return builtins.list((await self._client.json("GET", _core.path("v1", "sandboxes", self.id, "links")))["links"])

    async def embed(
        self,
        view: str,
        *,
        origins: builtins.list[str],
        expires_in: int | None = None,
        read_only: bool | None = None,
        port: int | None = None,
    ) -> dict[str, Any]:
        """
        A link for your web app's ``<iframe>``: this sandbox's terminal, desktop, browser or app (``view="preview"``),
        so your user sees what it does while your key stays on your server. Only the sites in ``origins`` may frame
        it (https, or ``http://localhost:<port>`` while developing); it works for an hour, or ``expires_in`` seconds
        (a day at most), and can be opened again until then. ``read_only`` makes a desktop or browser watch-only;
        ``port`` is a preview of one published port. Returns ``url``, ``view``, ``origins``, ``read_only`` and
        ``expires_at`` (``None`` for a public sandbox's preview). Call it from your server, then hand ``url`` to the page.
        """
        body: dict[str, Any] = {"view": view, "origins": origins}
        body.update({k: v for k, v in (("expires_in_sec", expires_in), ("read_only", read_only), ("port", port)) if v is not None})
        return cast(dict[str, Any], await self._client.json("POST", _core.path("v1", "sandboxes", self.id, "embed"), json=body, timeout=120))

    async def session(self, *, expires_in: int | None = None) -> dict[str, Any]:
        """
        A session for a web page (call it on your server): a token that works this sandbox's files, commands and
        terminal only, for an hour or ``expires_in`` seconds (a day at most), and the one kind of key the API takes
        from a page on another site. Returns ``id``, ``token``, ``api_url`` and ``expires_at``: send them to the page,
        which opens the sandbox with the TypeScript SDK's ``Sandbox.fromSession()``.
        """
        body = {"expires_in_sec": expires_in} if expires_in is not None else {}
        return cast(dict[str, Any], await self._client.json("POST", _core.path("v1", "sandboxes", self.id, "sessions"), json=body))

    async def revoke_sessions(self) -> int:
        """Revoke every session of this sandbox: their tokens stop working at once. How many."""
        return int((await self._client.json("DELETE", _core.path("v1", "sandboxes", self.id, "sessions")))["revoked"])

    async def revoke_embeds(self) -> int:
        """Revoke every embed link of this sandbox: their pages stop and their connections close at once. How many."""
        return int((await self._client.json("DELETE", _core.path("v1", "sandboxes", self.id, "embed")))["revoked"])

    async def revoke_link(self, id: str) -> None:
        """Stop a share link working, by its ``id``."""
        await self._client.request("DELETE", _core.path("v1", "sandboxes", self.id, "links", id))

    async def checkpoint(self, name: str | None = None, *, note: str | None = None) -> dict[str, Any]:
        """
        Save the sandbox as it is now: files, memory and the programs kept running. It keeps running. Go back with
        ``rewind``. Returns the checkpoint (``name``, ``why``, ``note``, ``created_at``); named ones are kept until
        deleted (20 a sandbox).
        """
        body = {k: v for k, v in (("name", name), ("note", note)) if v is not None}
        return cast(dict[str, Any], await self._client.json("POST", _core.path("v1", "sandboxes", self.id, "checkpoints"), json=body))

    async def checkpoints(self) -> builtins.list[dict[str, Any]]:
        """This sandbox's checkpoints, newest first: yours, the ones taken before an agent's turn, and those a rewind left."""
        return builtins.list((await self._client.json("GET", _core.path("v1", "sandboxes", self.id, "checkpoints")))["checkpoints"])

    async def delete_checkpoint(self, name: str) -> None:
        await self._client.request("DELETE", _core.path("v1", "sandboxes", self.id, "checkpoints", name))

    async def rewind(self, to: str | None = None) -> dict[str, Any]:
        """
        Take the sandbox back to a checkpoint (the newest when none is named), in place: the same sandbox, with the
        files, memory and kept programs it had then. The present is saved first: ``undo`` in the answer names that
        checkpoint, and a rewind to it undoes this one.
        """
        return cast(dict[str, Any], await self._client.json("POST", _core.path("v1", "sandboxes", self.id, "rewind"), json={"to": to} if to else {}))

    async def adopt(self, other: AsyncSandbox | str) -> dict[str, Any]:
        """
        Make this sandbox what another of your sandboxes is now, in place: its files, memory and kept programs, under
        this sandbox's name, URL, secrets and keys. For keeping one of several tries: fork a sandbox, let each copy
        work, then adopt the one you like. The other keeps running; this sandbox's present is saved first (``undo``
        in the answer).
        """
        source = other if isinstance(other, str) else other.id
        return cast(dict[str, Any], await self._client.json("POST", _core.path("v1", "sandboxes", self.id, "adopt"), json={"from": source}))

    async def secret_log(self, *, name: str | None = None, refused: bool = False, since: datetime | str | None = None,
                   before: datetime | str | None = None, limit: int | None = None) -> builtins.list[dict[str, Any]]:
        """
        What this sandbox did with its protected secrets: each request a secret was added to, and each one Fibre
        refused (outside the secret's rules, or with the key where it is not added), newest first. Each is a dict
        with ``at``, ``secret``, ``method``, ``host``, ``path``, ``kind``, ``status``, ``refused`` (``rule``,
        ``misplaced`` or None) and ``reason``. Never a header, a body, a query string or a value. Kept 30 days.

        :param name: only this secret's requests.
        :param refused: only the requests Fibre answered itself.
        :param since: only requests after this time.
        :param before: only requests before this time: the last ``at`` of one page gives the next.
        :param limit: how many (100; at most 1,000).
        """
        def when(t: datetime | str | None) -> str | None:
            return t.isoformat() if isinstance(t, datetime) else t

        given = {"name": name, "refused": 1 if refused else None, "since": when(since), "before": when(before), "limit": limit}
        params = {k: v for k, v in given.items() if v is not None}
        return builtins.list((await self._client.json("GET", _core.path("v1", "sandboxes", self.id, "secrets", "log"), params=params))["requests"])

    async def block_secret(self, name: str) -> None:
        """
        Take a protected secret away from this sandbox, at once: its requests no longer get the value, and neither do
        the sandbox's later copies. Other sandboxes that use the secret are not affected.
        """
        await self._client.request("POST", _core.path("v1", "sandboxes", self.id, "secrets", name, "block"))

    async def unblock_secret(self, name: str) -> None:
        """Give a blocked secret back to this sandbox."""
        await self._client.request("DELETE", _core.path("v1", "sandboxes", self.id, "secrets", name, "block"))

    async def delete(self) -> None:
        """Delete it, with everything in it."""
        await self._client.request("DELETE", _core.path("v1", "sandboxes", self.id))

    async def run(self, cmd: CommandLine, *, cwd: str | None = None, env: dict[str, str] | None = None, secrets: builtins.list[str] | None = None,
            timeout: float | None = None) -> CommandResult:
        """
        Run a command and wait for it: its exit code and all of its output. A string runs in ``sh -c``; a list is the
        program and its arguments. No time limit unless you give ``timeout`` (seconds). A non-zero exit code is a
        result, not an error. ``secrets`` names stored secrets this command alone gets as environment variables.
        """
        # one request: the command started and its output streamed in the same answer; an API without that answers
        # with the command, and its output is then followed as for spawn()
        body = _core.spawn_body(cmd, cwd=cwd, env=env, secrets=secrets, keep=None, stdin=None, timeout_sec=None)
        stream = self._start_and_follow(body, timeout)
        first = await anext(stream, None)
        if first is None:
            raise FibreConnectionError("the connection closed before the command started", code="connection_failed")
        if first.get("event") != "started":
            await stream.aclose()
            return await AsyncCommand(self._client, self.id, cast(CommandData, first)).wait(timeout=timeout)
        command = AsyncCommand(self._client, self.id, cast(CommandData, {k: v for k, v in first.items() if k != "event"}))
        command._opened = stream
        return await command.wait(timeout=timeout)

    async def _start_and_follow(self, body: dict[str, Any], timeout: float | None) -> AsyncGenerator[dict[str, Any], None]:
        """The lines of ``POST …/commands?follow=1``: the started line, then the output; or, from an API without it,
        the command's JSON alone."""
        path = _core.path("v1", "sandboxes", self.id, "commands")
        async with self._client.stream("POST", path, params={"follow": 1}, json=body, timeout=timeout or 0) as res:
            if "ndjson" not in res.headers.get("content-type", ""):
                yield json.loads(await res.aread())
                return
            lines = _core.Lines()
            async for piece in res.aiter_bytes():
                for line in lines.feed(piece):
                    yield line
            for line in lines.end():
                yield line

    async def spawn(self, cmd: CommandLine, *, cwd: str | None = None, env: dict[str, str] | None = None, secrets: builtins.list[str] | None = None,
              keep: bool | None = None, stdin: bool | None = None, timeout_sec: int | None = None, name: str | None = None,
              restart: bool | None = None, max_restarts: int | None = None) -> AsyncCommand:
        """
        Start a command in the background and get it at once: follow its ``output()``, ``wait()`` for it,
        ``write()`` to it, ``kill()`` it, or find it again later with ``command(id)``. With ``keep=True`` it runs on
        its own and carries on across the sandbox's sleep: start dev servers, databases and daemons this way. (On the
        ``standard`` runtime, a program still running at a sleep is kept only if it was started with ``keep``.) With
        ``name`` you find it again by name, and with ``restart=True`` it is started again whenever it fails (waiting 1 s
        doubling to 30 s, at most ``max_restarts`` times, no limit by default): ``sbx.spawn("npm run dev", name="web",
        restart=True)``, later ``sbx.command("web")``.
        """
        body = _core.spawn_body(cmd, cwd=cwd, env=env, secrets=secrets, keep=keep, stdin=stdin, timeout_sec=timeout_sec,
                                name=name, restart=restart, max_restarts=max_restarts)
        return AsyncCommand(self._client, self.id, await self._client.json("POST", _core.path("v1", "sandboxes", self.id, "commands"), json=body))

    async def command(self, id: str) -> AsyncCommand:
        """A command started earlier, by its ID or its name (from this or another process)."""
        return AsyncCommand(self._client, self.id, await self._client.json("GET", _core.path("v1", "sandboxes", self.id, "commands", id)))

    async def commands(self) -> builtins.list[AsyncCommand]:
        """The commands of its current awake period."""
        page = await self._client.json("GET", _core.path("v1", "sandboxes", self.id, "commands"))
        return [AsyncCommand(self._client, self.id, c) for c in page["commands"]]

    async def snapshot(self, *, name: str) -> AsyncSnapshot:
        """
        Take a snapshot: its whole state, files, memory and running programs. Sandboxes created from it start already
        running, exactly as this one is now. This sandbox keeps running. On the ``vm`` runtime, wait until its
        commands have ended first.
        """
        # taken while it runs; the answer comes once the snapshot is stored
        return AsyncSnapshot(self._client, await self._client.json("POST", "/v1/snapshots", json={"name": name, "from": self.id}, timeout=600))

    async def browser(self, *, ttl: int | None = None) -> BrowserLinks:
        """
        Links to its browser, starting it if needed: ``cdp_url`` for your code, ``live_view_url`` to watch. They work
        for an hour, or ``ttl`` seconds (60 to a day, never past the sandbox's lifetime if it has one). Treat ``cdp_url`` as a
        password.
        """
        r = await self._client.json("POST", _core.path("v1", "sandboxes", self.id, "browser"), json=_core.compact({"ttl_sec": ttl}), timeout=120)
        return BrowserLinks(cdp_url=r["cdp_url"], live_view_url=r["live_view_url"], expires_at=_time(r["expires_at"]))

    async def close_browser(self) -> None:
        """Revoke every link to its browser, close their connections and stop the browser."""
        await self._client.request("DELETE", _core.path("v1", "sandboxes", self.id, "browser"))

    async def desktop(self) -> DesktopLink:
        """A single-use link to watch and use its desktop (a sandbox created with ``needs=["desktop"]``)."""
        r = await self._client.json("POST", _core.path("v1", "sandboxes", self.id, "desktop"))
        return DesktopLink(url=r["url"], expires_in=r["expires_in"])


class AsyncCommand:
    """
    A command running in a sandbox, started with ``sandbox.spawn()`` or found again with ``sandbox.command(id)``.
    Follow its output with ``output()``, wait for it with ``wait()``, write to it, or stop it. A kept command
    (``keep=True``) runs on its own: its status is ``detached`` and its output goes to the file named in ``log``.
    """

    def __init__(self, client: AsyncFibre, sandbox_id: str, data: CommandData):
        self._client = client
        self._data = data
        self.id: str = data["command_id"]
        self._base = _core.path("v1", "sandboxes", sandbox_id, "commands", self.id)
        # the output stream of the request that started it (``run``), read before any follow of our own
        self._opened: AsyncGenerator[dict[str, Any], None] | None = None

    def __repr__(self) -> str:
        return f"<AsyncCommand {self.id} {self.status}>"

    @property
    def status(self) -> str:
        """``running``, then ``exited`` or ``killed``; ``detached`` for a kept command; ``lost`` if the sandbox lost
        track of it."""
        return self._data["status"]

    @property
    def exit_code(self) -> int | None:
        return self._data["exit_code"]

    @property
    def pid(self) -> int | None:
        """A kept command's process ID in the sandbox."""
        return self._data.get("pid")

    @property
    def log(self) -> str | None:
        """A kept command's output file in the sandbox (``output()`` reads it too)."""
        return self._data.get("log")

    @property
    def name(self) -> str | None:
        """The name it was started with, if any."""
        return self._data.get("name")

    @property
    def alive(self) -> bool | None:
        """A kept command, as last looked at: is it running in the sandbox now."""
        return self._data.get("alive")

    @property
    def restarts(self) -> int:
        """Started with ``restart``: how many times it has been started again so far."""
        return self._data.get("restarts") or 0

    @property
    def data(self) -> CommandData:
        return self._data

    async def refresh(self) -> AsyncCommand:
        """The command's current status, from the sandbox."""
        self._data = await self._client.json("GET", self._base)
        return self

    async def output(self, *, follow: bool = True, _deadline: float | None = None) -> AsyncIterator[OutputChunk]:
        """
        The command's output as it is written, until it ends. Pass ``follow=False`` for what is there now. If the
        connection drops, it picks up where it left off. ``chunk.data`` is text; ``chunk.raw`` the exact bytes.
        """
        out = _core.Output()
        # each stream is read to its close, the end line included: an answer closed unread drops its connection, and
        # the next request pays a new one (~2-3 round trips)
        if self._opened is not None:
            opened, self._opened = self._opened, None
            try:
                async for line in opened:
                    if (chunk := out.take(line)) is not None:
                        yield chunk
                    if _deadline and time.monotonic() > _deadline:
                        raise FibreTimeoutError("deadline", code="timeout")
            except FibreConnectionError:
                pass  # the connection dropped: picked up below, from the offsets
            finally:
                await opened.aclose()
            if out.end:
                self._data = {**self._data, "status": out.end["status"], "exit_code": out.end.get("exit_code")}
                return
        for reconnects in range(6):
            params = _core.compact({"follow": 1 if follow else None, "stdout_offset": out.offsets["stdout"], "stderr_offset": out.offsets["stderr"]})
            limit = max(0.1, _deadline - time.monotonic()) if _deadline else (0 if follow else None)
            lines = _core.Lines()
            async with self._client.stream("GET", f"{self._base}/logs", params=params, timeout=limit) as res:
                async for piece in res.aiter_bytes():
                    for line in lines.feed(piece):
                        if (chunk := out.take(line)) is not None:
                            yield chunk
                        if _deadline and time.monotonic() > _deadline:
                            raise FibreTimeoutError("deadline", code="timeout")
                if not out.end:
                    for line in lines.end():
                        if (chunk := out.take(line)) is not None:
                            yield chunk
            if out.end:
                self._data = {**self._data, "status": out.end["status"], "exit_code": out.end.get("exit_code")}
                return
            if not follow:
                return
            # the stream closed before the end: the command may be over, or the connection dropped
            if (await self.refresh()).status != "running" or reconnects >= 5:
                return

    async def wait(self, *, timeout: float | None = None) -> CommandResult:
        """
        Wait for the command to end and return its result with all of its output. With ``timeout`` (seconds), a
        command still running is stopped and a ``FibreTimeoutError`` raised. A kept command returns at once.
        """
        if self.status == "detached":
            return CommandResult(exit_code=None, status="detached", stdout="", stderr="")
        raw = {"stdout": b"", "stderr": b""}
        deadline = time.monotonic() + timeout if timeout else None
        try:
            async for chunk in self.output(_deadline=deadline):
                raw[chunk.stream] += chunk.raw
        except FibreTimeoutError:
            if deadline and time.monotonic() >= deadline - 0.2:
                try:
                    await self.kill()
                except Exception:
                    pass
                raise FibreTimeoutError(f"command {self.id} still running after {timeout} s; stopped", code="command_timeout") from None
            raise
        if self.status == "running":
            await self.refresh()
        return CommandResult(exit_code=self.exit_code, status=self.status, stdout=raw["stdout"].decode(errors="replace"), stderr=raw["stderr"].decode(errors="replace"))

    async def write(self, data: str | bytes) -> None:
        """Write to the command's standard input (start it with ``stdin=True``)."""
        await self._client.request("POST", f"{self._base}/stdin", content=data, headers={"content-type": "application/octet-stream"})

    async def close_stdin(self) -> None:
        """Close the command's standard input, so it sees the end of its input."""
        await self._client.request("POST", f"{self._base}/stdin/close")

    async def kill(self, *, signal: str | None = None, grace: float | None = None) -> AsyncCommand:
        """Stop the command: ``TERM``, then ``KILL`` after ``grace`` seconds (5); ``signal="KILL"`` stops it at once."""
        self._data = await self._client.json("POST", f"{self._base}/kill", json=_core.compact({"signal": signal, "grace_s": grace}))
        return self


class AsyncFiles:
    """
    The files of a sandbox (``sandbox.files``): write, read, list, inspect and remove. Any content, text or binary,
    as large as the sandbox's free disk. Paths are absolute. A sleeping sandbox is woken first.
    """

    def __init__(self, client: AsyncFibre, sandbox_id: str):
        self._client = client
        self._base = _core.path("v1", "sandboxes", sandbox_id, "files")

    async def write(self, path: str, content: str | bytes, *, mode: str | None = None) -> dict[str, Any]:
        """Write a file, creating the directories on the way; a file already there is replaced. Returns its ``path``,
        ``size`` and ``sha256``."""
        return cast(dict[str, Any], await self._client.json("PUT", f"{self._base}/content", params=_core.compact({"path": path, "mode": mode}), content=content,
                                 headers={"content-type": "application/octet-stream"}))

    async def read(self, path: str) -> str:
        """A file's content as text (UTF-8)."""
        return (await self.read_bytes(path)).decode(errors="replace")

    async def read_bytes(self, path: str) -> bytes:
        """A file's content as bytes."""
        return (await self._client.request("GET", f"{self._base}/content", params={"path": path})).content

    async def list(self, path: str, *, limit: int | None = None) -> dict[str, Any]:
        """One level of a directory: ``entries`` (each a ``FileEntry``), and ``truncated`` when there were more than
        ``limit``."""
        return cast(dict[str, Any], await self._client.json("GET", self._base, params=_core.compact({"path": path, "limit": limit})))

    async def stat(self, path: str, *, checksum: str | None = None) -> FileStat:
        """One file or directory: its type, size, mode and time; with ``checksum="sha256"``, its hash."""
        return cast(FileStat, await self._client.json("GET", f"{self._base}/stat", params=_core.compact({"path": path, "checksum": checksum})))

    async def remove(self, path: str, *, recursive: bool = False) -> None:
        """Remove a file, or a directory with ``recursive=True``."""
        await self._client.request("DELETE", self._base, params=_core.compact({"path": path, "recursive": "true" if recursive else None}))


class AsyncSnapshot:
    """
    A snapshot: a sandbox's whole state, its files, memory and running programs, from ``sandbox.snapshot(name=…)``.
    Sandboxes created from it with ``AsyncSandbox.create(snapshot=name)`` start already running, exactly where the source
    was. A snapshot outlives the sandbox it was taken from, and is kept (and counts toward storage) until deleted.
    """

    def __init__(self, client: AsyncFibre, data: SnapshotData):
        self._client = client
        self._data = data
        self.name: str = data["name"]

    @classmethod
    async def get(cls, name: str, *, client: AsyncFibre | None = None) -> AsyncSnapshot:
        """A snapshot by its name."""
        c = client or default_async_client()
        return cls(c, await c.json("GET", _core.path("v1", "snapshots", name)))

    @classmethod
    async def list(cls, *, client: AsyncFibre | None = None) -> builtins.list[AsyncSnapshot]:
        """Every snapshot of the account."""
        c = client or default_async_client()
        return [cls(c, t) for t in (await c.json("GET", "/v1/snapshots"))["snapshots"]]

    def __repr__(self) -> str:
        return f"<AsyncSnapshot {self.name}>"

    @property
    def status(self) -> str:
        """``uploading`` once taken: sandboxes can start from it at once while it is being stored; then ``ready``, or
        ``failed`` (see ``error``)."""
        return self._data["status"]

    @property
    def error(self) -> str | None:
        """Why, when ``failed``."""
        return self._data.get("error")

    @property
    def source(self) -> str | None:
        """The sandbox it was taken from."""
        return self._data["from"]

    @property
    def created_at(self) -> datetime:
        return _time(self._data["created_at"])

    @property
    def size_bytes(self) -> int | None:
        """How much it stores, in bytes: files, memory and running programs; ``None`` until it is ``ready``."""
        return self._data["size_bytes"]

    @property
    def monthly_cost_usd(self) -> float | None:
        """What its size costs a month at the storage price, in US dollars (your plan's included storage comes first)."""
        return self._data["monthly_cost_usd"]

    @property
    def data(self) -> SnapshotData:
        return self._data

    async def refresh(self) -> AsyncSnapshot:
        """Read it again: its status, and its size once stored."""
        self._data = await self._client.json("GET", _core.path("v1", "snapshots", self.name))
        return self

    async def delete(self) -> None:
        """Delete it. Refused while sandboxes created from it still exist."""
        await self._client.request("DELETE", _core.path("v1", "snapshots", self.name))


class AsyncSecret:
    """
    A stored secret: a value kept encrypted by Fibre and given to sandboxes by name, only where you name it
    (``secrets`` on a command, or on ``AsyncSandbox.create``). A **protected** secret (the default) never enters the sandbox:
    its variable holds a stand-in, and Fibre puts the real value on requests to the secret's hosts. A **direct**
    secret is the value itself in the sandbox. Values are write-only: once set, only the name, mode, hosts, version
    and times can be read back.
    """

    def __init__(self, client: AsyncFibre, data: dict[str, Any]):
        self._client = client
        self._data = data
        self.name: str = data["name"]

    @classmethod
    async def set(cls, name: str, value: str, *, hosts: builtins.list[str] | None = None, headers: builtins.list[str] | None = None,
                  direct: bool = False, read_only: bool | None = None, allow: builtins.list[str] | None = None,
                  deny: builtins.list[str] | None = None, per_minute: int | None = None, per_day: int | None = None,
                  client: AsyncFibre | None = None) -> AsyncSecret:
        """
        Set a secret: create it, or replace its value (a new version; running sandboxes that use it get the new value
        at once). Names are UPPER_SNAKE_CASE. A new secret is protected: give its ``hosts``, or leave them out for a
        well-known name (``ANTHROPIC_API_KEY``, ``OPENAI_API_KEY``, ``GITHUB_TOKEN`` …); ``direct=True`` puts the value
        itself in the sandbox. Set again with only a value, it keeps its mode, hosts and headers.

        :param hosts: where the secret may be sent: ``api.example.com``, or ``*.example.com`` for its subdomains.
        :param headers: header names the service takes this key in, when it is not ``Authorization``, ``x-api-key``
            or another common one.
        :param direct: the value itself inside the sandbox, for a database password or an SSH key.
        :param read_only: add the value only to requests that read: GET, HEAD, OPTIONS, GraphQL queries and git's
            fetch. Fibre answers the others itself, with what to change.
        :param allow: the requests the value is added to, as ``"METHODS PATH"`` rules: ``"POST /v1/messages"``,
            ``"GET /repos/acme/**"`` (``*`` stays inside one path segment, ``**`` crosses them). With ``read_only``,
            these are allowed as well.
        :param deny: requests the value is never added to, such as ``"DELETE /**"``. A deny rule wins.
        :param per_minute: the most requests one sandbox may send with the key in a minute. Past it Fibre answers
            429 with ``retry-after`` until the minute is over, so a runaway agent slows down.
        :param per_day: the most requests one sandbox may send with the key in 24 hours.
        """
        c = client or default_async_client()
        body: dict[str, Any] = {"name": name, "value": value}
        if hosts:
            body["hosts"] = builtins.list(hosts)
        if headers:
            body["headers"] = builtins.list(headers)
        if direct:
            body["direct"] = True
        if read_only is not None:
            body["read_only"] = read_only
        if allow is not None:
            body["allow"] = builtins.list(allow)
        if deny is not None:
            body["deny"] = builtins.list(deny)
        if per_minute:
            body["per_minute"] = per_minute
        if per_day:
            body["per_day"] = per_day
        return cls(c, await c.json("POST", "/v1/secrets", json=body))

    @staticmethod
    def _changes(hosts: builtins.list[str] | None, headers: builtins.list[str] | None, read_only: bool | None,
                 allow: builtins.list[str] | None, deny: builtins.list[str] | None, per_minute: int | None = None,
                 per_day: int | None = None) -> dict[str, Any]:
        given = {"hosts": hosts, "headers": headers, "read_only": read_only, "allow": allow, "deny": deny}
        out: dict[str, Any] = {k: (builtins.list(v) if isinstance(v, (builtins.list, tuple)) else v) for k, v in given.items() if v is not None}
        # a cap: a number sets it, 0 takes it off, None leaves it as it is
        for key, cap in (("per_minute", per_minute), ("per_day", per_day)):
            if cap is not None:
                out[key] = cap or None
        return out

    @classmethod
    async def update(cls, name: str, *, hosts: builtins.list[str] | None = None, headers: builtins.list[str] | None = None,
               read_only: bool | None = None, allow: builtins.list[str] | None = None, deny: builtins.list[str] | None = None,
               per_minute: int | None = None, per_day: int | None = None, client: AsyncFibre | None = None) -> AsyncSecret:
        """
        Change what a protected secret may be used for, or where it goes, without giving its value again. Each
        argument given replaces what the secret has (``allow=[]`` takes its allow rules off, ``per_minute=0`` its cap
        a minute); the others stay. Running sandboxes follow on their next request.
        """
        c = client or default_async_client()
        return cls(c, await c.json("PATCH", _core.path("v1", "secrets", name), json=cls._changes(hosts, headers, read_only, allow, deny, per_minute, per_day)))

    @classmethod
    async def get(cls, name: str, *, client: AsyncFibre | None = None) -> AsyncSecret:
        """A secret by its name (its value is never returned)."""
        c = client or default_async_client()
        return cls(c, await c.json("GET", _core.path("v1", "secrets", name)))

    @classmethod
    async def list(cls, *, client: AsyncFibre | None = None) -> builtins.list[AsyncSecret]:
        """Every secret of the account, by name."""
        c = client or default_async_client()
        return [cls(c, s) for s in (await c.json("GET", "/v1/secrets"))["secrets"]]

    def __repr__(self) -> str:
        return f"<AsyncSecret {self.name} v{self.version}>"

    @property
    def mode(self) -> str:
        """``protected``: sandboxes hold a stand-in; ``direct``: the value is in the sandbox."""
        return str(self._data.get("mode") or "direct")

    @property
    def protected(self) -> bool:
        """Is the value kept out of sandboxes?"""
        return self.mode == "protected"

    @property
    def hosts(self) -> builtins.list[str]:
        """Where a protected secret may be sent."""
        return builtins.list(self._data.get("hosts") or [])

    @property
    def headers(self) -> builtins.list[str]:
        """Header names of its own a protected secret is also added in."""
        return builtins.list(self._data.get("headers") or [])

    @property
    def read_only(self) -> bool:
        """Do only requests that read get the value?"""
        return bool(self._data.get("read_only"))

    @property
    def allow(self) -> builtins.list[str]:
        """The requests the value is added to; empty: any request, or with ``read_only`` the reading ones."""
        return builtins.list(self._data.get("allow") or [])

    @property
    def deny(self) -> builtins.list[str]:
        """Requests the value is never added to."""
        return builtins.list(self._data.get("deny") or [])

    @property
    def per_minute(self) -> int | None:
        """The most requests one sandbox may send with it in a minute, or None."""
        return self._data.get("per_minute") or None

    @property
    def per_day(self) -> int | None:
        """The most requests one sandbox may send with it in 24 hours, or None."""
        return self._data.get("per_day") or None

    @property
    def last_used_at(self) -> datetime | None:
        """When a sandbox last used it (protected secrets), or None."""
        when = self._data.get("last_used_at")
        return _time(when) if when else None

    @property
    def version(self) -> int:
        """How many times its value was set."""
        return int(self._data["version"])

    @property
    def created_at(self) -> datetime:
        return _time(self._data["created_at"])

    @property
    def updated_at(self) -> datetime:
        return _time(self._data["updated_at"])

    @property
    def data(self) -> dict[str, Any]:
        return self._data

    async def delete(self) -> None:
        """Delete it. Sandboxes that named it start without it from then on."""
        await self._client.request("DELETE", _core.path("v1", "secrets", self.name))
