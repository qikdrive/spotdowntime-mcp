"""Tests for spotdowntime_mcp.

The first group uses a stand-in shaped like the mcp package's low-level
Server (request_handlers keyed by the CallToolRequest class, results wrapped
in ServerResult). The last test runs real tool calls through the mcp package
when it's installed, and is skipped otherwise.
"""

import asyncio
import json
import unittest
from types import SimpleNamespace

from spotdowntime_mcp import instrument


class CallToolRequest:  # the name is what the middleware looks for
    def __init__(self, name):
        self.params = SimpleNamespace(name=name, arguments={})


class ListToolsRequest:
    pass


class FakeServer:
    def __init__(self):
        self.request_handlers = {ListToolsRequest: self._list}

    async def _list(self, req):
        return []

    def call_tool(self, fn):
        # Like the SDK's decorator: wraps the result and turns a throw into isError.
        async def handler(req):
            try:
                out = await fn(req.params.name)
                return SimpleNamespace(root=SimpleNamespace(isError=False, content=out))
            except ValueError:
                return SimpleNamespace(root=SimpleNamespace(isError=True, content=[]))

        self.request_handlers[CallToolRequest] = handler


async def tools(name):
    if name == "fails":
        raise ValueError("nope")
    if name == "crashes":
        raise RuntimeError("bug")
    return ["ok"]


class Capture:
    def __init__(self, status=202):
        self.status = status
        self.batches = []

    def __call__(self, url, headers, body):
        assert headers["User-Agent"].startswith("spotdowntime-mcp/"), headers  # never Python-urllib's default
        self.batches.append((url, headers["Authorization"], json.loads(body)["calls"]))
        return self.status


def call(server, name):
    return asyncio.run(server.request_handlers[CallToolRequest](CallToolRequest(name)))


class InstrumentTest(unittest.TestCase):
    def test_reports_each_call(self):
        server = FakeServer()
        server.call_tool(tools)
        sent = Capture()
        rep = instrument(server, key="mcpk_test", endpoint="https://example.test/calls", _send=sent)
        call(server, "echo")
        call(server, "fails")
        with self.assertRaises(RuntimeError):
            call(server, "crashes")
        rep.stop()
        self.assertEqual(len(sent.batches), 1)
        url, auth, calls = sent.batches[0]
        self.assertEqual(url, "https://example.test/calls")
        self.assertEqual(auth, "Bearer mcpk_test")
        self.assertEqual([(c["tool"], c["ok"]) for c in calls], [("echo", True), ("fails", False), ("crashes", False)])
        for c in calls:
            self.assertEqual(sorted(c), ["ms", "ok", "tool"])  # nothing else is ever sent
            self.assertIsInstance(c["ms"], float)

    def test_instrument_before_tools_are_registered(self):
        server = FakeServer()
        sent = Capture()
        rep = instrument(server, key="mcpk_test", _send=sent)
        server.call_tool(tools)
        call(server, "late")
        rep.stop()
        self.assertEqual([c["tool"] for c in sent.batches[0][2]], ["late"])
        self.assertIn(ListToolsRequest, server.request_handlers)  # other handlers stay

    def test_fastmcp_shape_and_batches(self):
        low = FakeServer()
        low.call_tool(tools)
        fast = SimpleNamespace(_mcp_server=low)
        sent = Capture()
        rep = instrument(fast, key="mcpk_test", max_batch=2, flush_interval=60, _send=sent)
        instrument(fast, key="mcpk_test", _send=sent).stop()  # a second instrument doesn't double count
        for _ in range(5):
            call(low, "echo")
        rep.stop()
        self.assertEqual(sum(len(b[2]) for b in sent.batches), 5)
        self.assertTrue(all(len(b[2]) <= 2 for b in sent.batches))

    def test_a_failing_endpoint_never_breaks_the_server(self):
        server = FakeServer()
        server.call_tool(tools)
        errors = []
        rep = instrument(server, key="mcpk_test", _send=Capture(401), on_error=lambda e: errors.append(str(e)))
        result = call(server, "echo")
        self.assertEqual(result.root.content, ["ok"])
        rep.stop()
        self.assertEqual(errors, ["HTTP 401: check the ingest key"])

    def test_mcp2_middleware(self):
        # mcp 2.x: MCPServer keeps the low-level Server in _lowlevel_server, which has a middleware list.
        low = SimpleNamespace(middleware=["otel"])
        server = SimpleNamespace(_lowlevel_server=low)
        sent = Capture()
        rep = instrument(server, key="mcpk_test", _send=sent)
        instrument(server, key="mcpk_test", _send=sent).stop()  # added once, not twice
        self.assertEqual(len(low.middleware), 2)
        mw = low.middleware[1]

        async def run():
            async def handler_ok(ctx):
                return {"content": [], "isError": False}

            async def handler_err(ctx):
                return SimpleNamespace(is_error=True)

            async def handler_raises(ctx):
                raise RuntimeError("bug")

            ctx = lambda method, name=None: SimpleNamespace(method=method, params={"name": name} if name else {})
            await mw(ctx("tools/list"), handler_ok)  # not a tool call: not recorded
            await mw(ctx("tools/call", "echo"), handler_ok)
            await mw(ctx("tools/call", "fails"), handler_err)
            with self.assertRaises(RuntimeError):
                await mw(ctx("tools/call", "crashes"), handler_raises)

        asyncio.run(run())
        rep.stop()
        calls = [c for b in sent.batches for c in b[2]]
        self.assertEqual([(c["tool"], c["ok"]) for c in calls], [("echo", True), ("fails", False), ("crashes", False)])

    def test_needs_a_key_and_a_server(self):
        import os

        saved = os.environ.pop("SPOTDOWNTIME_MCP_KEY", None)
        try:
            with self.assertRaisesRegex(ValueError, "SPOTDOWNTIME_MCP_KEY"):
                instrument(FakeServer())
            with self.assertRaisesRegex(TypeError, "doesn't look like an MCP server"):
                instrument(object(), key="mcpk_x")
        finally:
            if saved:
                os.environ["SPOTDOWNTIME_MCP_KEY"] = saved


try:
    import mcp  # noqa: F401  (the real SDK, 1.x or 2.x)

    HAVE_MCP = True
except ImportError:
    HAVE_MCP = False


@unittest.skipIf(not HAVE_MCP, "the mcp package isn't installed")
class RealSDKTest(unittest.TestCase):
    """Real tool calls through whichever mcp version is installed."""

    def test_tool_calls(self):
        sent = Capture()
        try:
            from mcp.server.mcpserver import MCPServer  # mcp 2.x
            from mcp.client import Client
        except ImportError:
            MCPServer = None

        def echo(text: str) -> str:
            return text

        def fails() -> str:
            raise ValueError("nope")

        if MCPServer is not None:
            server = MCPServer("test")
            server.tool()(echo)
            server.tool()(fails)
            rep = instrument(server, key="mcpk_test", _send=sent)

            async def run():
                async with Client(server) as client:
                    await client.call_tool("echo", {"text": "hi"})
                    await client.call_tool("fails", {})

        else:  # mcp 1.x
            from mcp import types as mcp_types
            from mcp.server.fastmcp import FastMCP

            server = FastMCP("test")
            server.tool()(echo)
            server.tool()(fails)
            rep = instrument(server, key="mcpk_test", _send=sent)
            handler = server._mcp_server.request_handlers[mcp_types.CallToolRequest]

            async def run():
                for name, args in (("echo", {"text": "hi"}), ("fails", {})):
                    req = mcp_types.CallToolRequest(method="tools/call", params=mcp_types.CallToolRequestParams(name=name, arguments=args))
                    await handler(req)

        asyncio.run(run())
        rep.stop()
        calls = [c for b in sent.batches for c in b[2]]
        self.assertEqual([(c["tool"], c["ok"]) for c in calls], [("echo", True), ("fails", False)])


if __name__ == "__main__":
    unittest.main()
