from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, NotRequired

from ._generated import api

# the API's own shapes, generated from its OpenAPI spec (src/fibre/_generated/api.py, scripts/generate.sh)


class SandboxData(api.Sandbox):
    runtime_reason: NotRequired[str]
    browser: NotRequired[api.BrowserLinks]
    desktop_url: NotRequired[str]
    desktop_expires_in: NotRequired[int]


CommandData = api.Command
FileEntry = api.FileEntry


class FileStat(FileEntry):
    """A ``files.stat()`` answer: the file's entry, with ``sha256`` when it was asked for (``checksum="sha256"``)."""

    sha256: NotRequired[str]
SnapshotData = api.Snapshot

Runtime = Literal["standard", "vm"]
"""Where a sandbox runs: ``standard`` for most work, ``vm`` for a full virtual machine with its own kernel."""
Need = Literal["docker", "fuse", "cgroups", "loop", "iptables", "browser", "desktop"]
"""What a sandbox needs: the first five call for ``vm``; ``browser`` and ``desktop`` start it with those ready."""
Size = Literal["xsmall", "small", "medium", "large", "xlarge"]

CommandLine = str | list[str]
"""A command: a string runs in ``sh -c``, a list is the program and its arguments."""


@dataclass(frozen=True)
class CommandResult:
    """The finished result of a command."""

    exit_code: int | None
    status: str
    """``exited``, or ``killed`` when it was stopped."""
    stdout: str
    stderr: str


@dataclass(frozen=True)
class OutputChunk:
    """A piece of a command's output, as it was written."""

    stream: Literal["stdout", "stderr"]
    data: str
    """The text (UTF-8; bytes that are not text are replaced). ``raw`` has the bytes exactly."""
    raw: bytes = field(repr=False)


@dataclass(frozen=True)
class BrowserLinks:
    """Links to a sandbox's browser. ``cdp_url`` is a credential: anyone who has it can control the browser until
    ``expires_at``."""

    cdp_url: str
    """For a DevTools client: Playwright ``chromium.connect_over_cdp(cdp_url)``."""
    live_view_url: str
    """A page that shows the browser and passes on clicks and keys, and nothing else: safe to share with a person."""
    expires_at: datetime


@dataclass(frozen=True)
class DesktopLink:
    """A single-use link to a sandbox's desktop: whoever opens it first watches and uses it."""

    url: str
    expires_in: int
    """Seconds before an unopened link expires."""
