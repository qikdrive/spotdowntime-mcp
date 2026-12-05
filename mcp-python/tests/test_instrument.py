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
    from mcp.server.fastmcp import FastMCP
    from mcp import types as mcp_types
except ImportError:  # the real SDK isn't installed
    FastMCP = None


@unittest.skipIf(FastMCP is None, "the mcp package isn't installed")
class RealSDKTest(unittest.TestCase):
    def test_fastmcp_tool_calls(self):
        mcp = FastMCP("test")

        @mcp.tool()
        def echo(text: str) -> str:
            return text

        @mcp.tool()
        def fails() -> str:
            raise ValueError("nope")

        sent = Capture()
        rep = instrument(mcp, key="mcpk_test", _send=sent)
        handler = mcp._mcp_server.request_handlers[mcp_types.CallToolRequest]

        async def run():
            for name, args in (("echo", {"text": "hi"}), ("fails", {})):
                req = mcp_types.CallToolRequest(method="tools/call", params=mcp_types.CallToolRequestParams(name=name, arguments=args))
                await handler(req)

        asyncio.run(run())
        rep.stop()
        self.assertEqual([(c["tool"], c["ok"]) for c in sent.batches[0][2]], [("echo", True), ("fails", False)])


if __name__ == "__main__":
    unittest.main()
