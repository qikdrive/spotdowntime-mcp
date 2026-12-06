"""Spot Downtime middleware for MCP servers built on the official Python SDK.

It times every tools/call and sends batches of {tool, ms, ok} to Spot
Downtime, where they show on the MCP monitor's page with per-tool error rates
and latency, and can alert::

    from mcp.server.mcpserver import MCPServer   # mcp 2.x (FastMCP in 1.x)
    from spotdowntime_mcp import instrument

    mcp = MCPServer("docs")
    instrument(mcp)  # reads SPOTDOWNTIME_MCP_KEY

On mcp 2.x it's added to the server's own middleware list; on 1.x it wraps
the tools/call handler.

Only the tool's name, how long it took and whether it worked are sent: never
arguments, results, error messages or anything about the caller. Reporting
runs on a background thread, never raises into your server and never slows a
tool call down. No dependencies beyond the standard library.
"""

from __future__ import annotations

import atexit
import json
import os
import threading
import time
import urllib.request
import warnings
from typing import Any, Callable, Optional

__all__ = ["instrument", "Reporter"]
__version__ = "0.1.2"

DEFAULT_ENDPOINT = "https://spotdowntime.com/api/v1/mcp/calls"
_MAX_QUEUE = 10_000
_WRAPPED = "__spotdowntime_wrapped__"


class Reporter:
    """Collects tool calls and sends them in batches from a background thread."""

    def __init__(
        self,
        key: str,
        endpoint: str = DEFAULT_ENDPOINT,
        flush_interval: float = 10.0,
        max_batch: int = 1000,
        send: Optional[Callable[[str, dict, bytes], int]] = None,
        on_error: Optional[Callable[[Exception], None]] = None,
    ) -> None:
        self._key = key
        self._endpoint = endpoint
        self._interval = flush_interval
        self._max_batch = min(max_batch, 1000)  # the API takes up to 1000
        self._send = send or _urllib_send
        self._on_error = on_error or _warn_once
        self._queue: list[dict] = []
        self._lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._wake = threading.Event()
        self._stopped = False
        self._thread = threading.Thread(target=self._run, name="spotdowntime-mcp", daemon=True)
        self._thread.start()
        atexit.register(self.flush)

    def record(self, tool: Any, ms: float, ok: bool) -> None:
        if self._stopped:
            return
        name = tool if isinstance(tool, str) and tool else "(unknown)"
        with self._lock:
            self._queue.append({"tool": name, "ms": round(ms, 1), "ok": bool(ok)})
            if len(self._queue) > _MAX_QUEUE:
                # The API is unreachable: keep the newest. Drop the oldest tenth at once,
                # so a full queue costs one move per thousand calls rather than one per call.
                del self._queue[: len(self._queue) - _MAX_QUEUE * 9 // 10]
            full = len(self._queue) >= self._max_batch
        if full:
            self._wake.set()

    def flush(self) -> None:
        """Sends what's been recorded now."""
        with self._send_lock:
            while True:
                with self._lock:
                    batch = self._queue[: self._max_batch]
                    del self._queue[: self._max_batch]
                if not batch:
                    return
                body = json.dumps({"calls": batch}).encode()
                headers = {
                    "Authorization": "Bearer " + self._key,
                    "Content-Type": "application/json",
                    # Firewalls in front of the API (Cloudflare's included) block Python-urllib's default.
                    "User-Agent": f"spotdowntime-mcp/{__version__} (python; +https://spotdowntime.com)",
                }
                try:
                    status = self._send(self._endpoint, headers, body)
                    if status >= 300:
                        hint = ": check the ingest key" if status == 401 else ""
                        raise RuntimeError(f"HTTP {status}{hint}")
                except Exception as err:  # the batch is dropped: they're statistics
                    self._on_error(err)

    def stop(self) -> None:
        """Stops recording and sends what's left, e.g. on shutdown."""
        self._stopped = True
        self._wake.set()
        self.flush()

    def _run(self) -> None:
        while not self._stopped:
            self._wake.wait(self._interval)
            self._wake.clear()
            self.flush()


def _urllib_send(url: str, headers: dict, body: bytes) -> int:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status
    except urllib.error.HTTPError as err:
        return err.code


_warned = False


def _warn_once(err: Exception) -> None:
    global _warned
    if not _warned:
        _warned = True
        warnings.warn(f"spotdowntime_mcp: couldn't send tool calls: {err}", RuntimeWarning, stacklevel=2)


def _is_call_tool(key: Any) -> bool:
    return getattr(key, "__name__", "") == "CallToolRequest"


def _failed(result: Any) -> bool:
    """Whether a tools/call result reports the tool's own failure (isError).

    mcp 1.x wraps it in ServerResult(root=CallToolResult) with isError; 2.x
    returns a CallToolResult (is_error) or a plain dict."""
    result = getattr(result, "root", result)
    if isinstance(result, dict):
        return bool(result.get("isError") or result.get("is_error"))
    return bool(getattr(result, "is_error", False) or getattr(result, "isError", False))


class _Middleware:
    """mcp 2.x server middleware: (ctx, call_next), around every request."""

    def __init__(self, reporter: Reporter) -> None:
        self.reporter = reporter

    async def __call__(self, ctx: Any, call_next: Callable) -> Any:
        if getattr(ctx, "method", None) != "tools/call":
            return await call_next(ctx)
        params = getattr(ctx, "params", None) or {}
        name = params.get("name") if isinstance(params, dict) else None
        started = time.perf_counter()
        ok = True
        try:
            result = await call_next(ctx)
            if _failed(result):
                ok = False
            return result
        except BaseException:
            ok = False
            raise
        finally:
            self.reporter.record(name, (time.perf_counter() - started) * 1000, ok)


def _wrap(handler: Callable, reporter: Reporter) -> Callable:
    if getattr(handler, _WRAPPED, False):
        return handler

    async def wrapped(req: Any) -> Any:
        started = time.perf_counter()
        ok = True
        try:
            result = await handler(req)
            if _failed(result):  # the tool reported its own failure
                ok = False
            return result
        except BaseException:
            ok = False
            raise
        finally:
            name = getattr(getattr(req, "params", None), "name", None)
            reporter.record(name, (time.perf_counter() - started) * 1000, ok)

    setattr(wrapped, _WRAPPED, True)
    return wrapped


class _Handlers(dict):
    """request_handlers that wraps a tools/call handler set after instrument()."""

    def __init__(self, base: dict, reporter: Reporter) -> None:
        super().__init__(base)
        self._reporter = reporter

    def __setitem__(self, key: Any, value: Any) -> None:
        if _is_call_tool(key):
            value = _wrap(value, self._reporter)
        super().__setitem__(key, value)


def instrument(
    server: Any,
    key: Optional[str] = None,
    endpoint: str = DEFAULT_ENDPOINT,
    flush_interval: float = 10.0,
    max_batch: int = 1000,
    on_error: Optional[Callable[[Exception], None]] = None,
    _send: Optional[Callable[[str, dict, bytes], int]] = None,
) -> Reporter:
    """Starts reporting every tools/call of an MCPServer (FastMCP in mcp 1.x) or low-level Server.

    key is the MCP monitor's ingest key (mcpk_...), from its page; it defaults
    to the SPOTDOWNTIME_MCP_KEY environment variable. Call it once, before or
    after registering tools.
    """
    key = key or os.environ.get("SPOTDOWNTIME_MCP_KEY")
    if not key:
        raise ValueError("spotdowntime_mcp: pass key= or set SPOTDOWNTIME_MCP_KEY (copy it from the MCP monitor's page)")
    # The low-level Server: MCPServer keeps it in _lowlevel_server (mcp 2.x), FastMCP in _mcp_server (1.x).
    low = getattr(server, "_lowlevel_server", None) or getattr(server, "_mcp_server", None) or server
    middleware = getattr(low, "middleware", None)
    handlers = getattr(low, "request_handlers", None)
    if not isinstance(middleware, list) and not isinstance(handlers, dict):
        raise TypeError("spotdowntime_mcp: this doesn't look like an MCP server from the mcp package")
    reporter = Reporter(key, endpoint, flush_interval, max_batch, _send, on_error)

    if isinstance(middleware, list):
        # mcp 2.x: the supported hook. Once per server, so instrumenting twice doesn't double count.
        if not any(isinstance(m, _Middleware) for m in middleware):
            middleware.append(_Middleware(reporter))
        return reporter
    wrapped = _Handlers(handlers, reporter)
    for k in list(wrapped):
        if _is_call_tool(k):
            dict.__setitem__(wrapped, k, _wrap(wrapped[k], reporter))
    low.request_handlers = wrapped
    return reporter
