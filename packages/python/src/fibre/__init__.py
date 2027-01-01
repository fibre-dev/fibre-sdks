"""
Fibre sandboxes from Python: isolated Linux machines you start with one call, that sleep with their memory when
idle and wake on the next call.

    from fibre import Sandbox

    with Sandbox.create(lifetime=600) as sbx:
        print(sbx.run("python3 -c 'print(6 * 7)'").stdout)

The key comes from ``FIBRE_API_KEY``. ``AsyncSandbox`` is the same for ``asyncio``.
"""

from ._async import AsyncCommand, AsyncFiles, AsyncSandbox, AsyncSecret, AsyncSnapshot
from ._client import AsyncFibre, Fibre
from ._sandbox import Command, Files, Sandbox, Secret, Snapshot
from ._computer import AsyncComputer, Computer
from ._domains import AsyncDomains, Domains
from ._types import (
    BrowserLinks,
    CommandData,
    CommandLine,
    CommandResult,
    DesktopLink,
    FileEntry,
    FileStat,
    Need,
    OutputChunk,
    Runtime,
    SandboxData,
    Size,
    SnapshotData,
)
from ._version import VERSION
from .errors import (
    AuthenticationError,
    ConflictError,
    FibreConnectionError,
    FibreError,
    FibreTimeoutError,
    NotFoundError,
    PaymentRequiredError,
    PermissionDeniedError,
    RateLimitError,
    ServerError,
    ValidationError,
)

__version__ = VERSION
__all__ = [
    "AsyncCommand", "AsyncComputer", "AsyncDomains", "Computer", "Domains", "AsyncFibre", "AsyncFiles", "AsyncSandbox", "AsyncSecret", "AsyncSnapshot", "AuthenticationError", "BrowserLinks", "Command",
    "CommandData", "DesktopLink", "Secret", "Snapshot", "SnapshotData",
    "CommandLine", "CommandResult", "ConflictError", "Fibre", "FibreConnectionError", "FibreError", "FibreTimeoutError",
    "FileEntry", "FileStat", "Files", "Need", "NotFoundError", "OutputChunk", "PaymentRequiredError", "PermissionDeniedError",
    "RateLimitError", "Runtime", "Sandbox", "SandboxData", "ServerError", "Size", "ValidationError", "VERSION",
]
