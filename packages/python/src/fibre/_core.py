"""What the sync and the async clients share: settings, request bodies, retry rules and reading a command's
output stream. Nothing here does I/O, so the two clients cannot drift apart."""

from __future__ import annotations

import base64
import codecs
import json
import os
import random
from typing import Any, Iterator, Sequence
from urllib.parse import quote

from ._types import CommandLine, OutputChunk
from ._version import VERSION

DEFAULT_BASE_URL = "https://api.fibre.dev"
USER_AGENT = f"fibre-sdk-python/{VERSION}"
RETRY_STATUSES = frozenset({429, 502, 503, 504})
TRANSIENT_STATUSES = frozenset({429, 502, 504})
SAFE_METHODS = frozenset({"GET", "HEAD", "PUT", "DELETE"})


def settings(api_key: str | None, base_url: str | None) -> tuple[str | None, str]:
    """The key (``FIBRE_API_KEY``, or ``FIBRE_TOKEN``) and the address (``FIBRE_API_URL``), unless given."""
    key = api_key or os.environ.get("FIBRE_API_KEY") or os.environ.get("FIBRE_TOKEN") or None
    url = (base_url or os.environ.get("FIBRE_API_URL") or DEFAULT_BASE_URL).rstrip("/")
    return key, url


def backoff(attempt: int) -> float:
    """Half a second, doubling, with jitter, at most 8 seconds."""
    return float(min(8.0, 0.5 * 2.0**attempt) * (0.75 + random.random() * 0.5))


def error_body(status: int, text: str, reason: str) -> dict[str, Any]:
    try:
        body = json.loads(text)
        if isinstance(body, dict):
            return body
    except ValueError:
        pass
    return {"error": text[:300] or reason or f"status {status}"}


class _Unset:
    """A field left as it is, where ``None`` means something (``update(lifetime=None)`` removes the lifetime)."""

    def __repr__(self) -> str:
        return "UNSET"


UNSET: Any = _Unset()


def compact(d: dict[str, Any]) -> dict[str, Any]:
    """Leave out what was not given, so the API's defaults apply."""
    return {k: v for k, v in d.items() if v is not None}


def path(*parts: str) -> str:
    return "/" + "/".join(quote(p, safe="") for p in parts)


def argv(cmd: CommandLine) -> list[str]:
    """A string runs in ``sh -c``; a list is the program and its arguments."""
    return ["sh", "-c", cmd] if isinstance(cmd, str) else list(cmd)


def create_body(
    *,
    image: str | None,
    size: str | None,
    runtime: str | None,
    needs: Sequence[str] | None,
    init: str | None,
    env: dict[str, str] | None,
    secrets: Sequence[str | dict[str, str]] | None,
    secret_values: Sequence[dict[str, Any]] | None,
    labels: dict[str, str] | None,
    idle_timeout: int | None,
    lifetime: int | None,
    exposed_port: int | None,
    public_ports: Sequence[int] | None,
    private: bool | None,
    snapshot: str | None,
    network: dict[str, Any] | None,
    entrypoint: list[str] | None,
    ready: str | None,
    hooks: dict[str, str] | None = None,
) -> dict[str, Any]:
    return compact(
        {
            "image": image,
            "size": size,
            "runtime": runtime,
            "needs": list(needs) if needs is not None else None,
            "init": init,
            "env_vars": env,
            "secrets": list(secrets) if secrets is not None else None,
            "secret_values": list(secret_values) if secret_values is not None else None,
            "labels": labels,
            "idle_timeout_sec": idle_timeout,
            "lifetime_sec": lifetime,
            "exposed_port": exposed_port,
            "public_ports": list(public_ports) if public_ports is not None else None,
            "private": private,
            "hooks": hooks,
            "snapshot": snapshot,
            "network": network,
            "entrypoint": entrypoint,
            "ready": ready,
        }
    )


def spawn_body(cmd: CommandLine, *, cwd: str | None, env: dict[str, str] | None, secrets: Sequence[str] | None, keep: bool | None, stdin: bool | None,
               timeout_sec: int | None, name: str | None = None, restart: bool | None = None, max_restarts: int | None = None) -> dict[str, Any]:
    return compact({"command": argv(cmd), "cwd": cwd, "env": env, "secrets": list(secrets) if secrets is not None else None,
                    "keep": True if restart else keep, "stdin": stdin, "timeout_sec": timeout_sec, "name": name, "restart": restart,
                    "max_restarts": max_restarts})


def list_params(labels: dict[str, str] | None, page_size: int | None, cursor: str | None) -> dict[str, Any]:
    params = compact({"limit": page_size, "cursor": cursor})
    for k, v in (labels or {}).items():
        params[f"label.{k}"] = v
    return params


class Lines:
    """Splits a newline-delimited JSON stream into parsed lines, whatever the size of the pieces it arrives in."""

    def __init__(self) -> None:
        self._buf = b""

    def feed(self, piece: bytes) -> Iterator[dict[str, Any]]:
        self._buf += piece
        while (nl := self._buf.find(b"\n")) >= 0:
            line, self._buf = self._buf[:nl].strip(), self._buf[nl + 1 :]
            if line:
                yield json.loads(line)

    def end(self) -> Iterator[dict[str, Any]]:
        rest, self._buf = self._buf.strip(), b""
        if rest:
            yield json.loads(rest)


class Output:
    """
    Turns the lines of a command's output stream into chunks: base64 lines decoded to bytes, text decoded as UTF-8
    even when a character is split across lines, and bytes already seen skipped after a reconnect (the stream is
    asked again from ``offsets``).
    """

    def __init__(self) -> None:
        self.offsets = {"stdout": 0, "stderr": 0}
        self._text = {s: codecs.getincrementaldecoder("utf-8")(errors="replace") for s in self.offsets}
        self.end: dict[str, Any] | None = None

    def take(self, line: dict[str, Any]) -> OutputChunk | None:
        if line.get("event") == "end":
            self.end = line
            return None
        stream = line.get("stream")
        if stream not in self.offsets:
            return None
        raw = base64.b64decode(line["data"]) if line.get("encoding") == "base64" else line["data"].encode()
        skip = max(0, self.offsets[stream] - line["offset"])
        self.offsets[stream] = max(self.offsets[stream], line["offset"] + len(raw))
        raw = raw[skip:]
        if not raw:
            return None
        return OutputChunk(stream=stream, raw=raw, data=self._text[stream].decode(raw))


# Waits until something listens on a port in the sandbox (research/dx/60-): the kernel's socket tables, any image.
WAIT_PORT = r"""p=$(printf '%04X' "$1"); end=$(( $(date +%s) + $2 ))
while :; do
  if grep -Eq "^ *[0-9]+: [0-9A-F]+:$p [0-9A-F]+:0000 0A" /proc/net/tcp /proc/net/tcp6 2>/dev/null; then exit 0; fi
  [ "$(date +%s)" -ge "$end" ] && exit 124
  sleep 0.2
done"""
