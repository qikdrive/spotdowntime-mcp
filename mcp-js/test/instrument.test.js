// Runs real tool calls through the official SDK (a client and server joined
// by its in-memory transport) and checks what would be sent. The SDK is the
// dev dependency (npm install); MCP_SDK_DIR points at another copy instead.
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { instrument } from "../index.js";

const here = dirname(fileURLToPath(import.meta.url));
// Inside the Spot Downtime monorepo, the frontend's copy works without an install.
const monorepo = join(here, "../../../frontend/node_modules/@modelcontextprotocol/sdk");
const sdkDir = process.env.MCP_SDK_DIR ?? (existsSync(join(here, "../node_modules/@modelcontextprotocol/sdk")) || !existsSync(monorepo) ? null : monorepo);
const load = (p) => (sdkDir ? import(pathToFileURL(join(sdkDir, "dist/esm", p)).href) : import(`@modelcontextprotocol/sdk/${p}`));
const { McpServer } = await load("server/mcp.js");
const { Client } = await load("client/index.js");
const { InMemoryTransport } = await load("inMemory.js");

function fakeFetch(status = 202) {
  const batches = [];
  const fn = async (url, init) => {
    batches.push({ url, auth: init.headers.Authorization, calls: JSON.parse(init.body).calls });
    return { ok: status < 300, status };
  };
  return { fn, batches };
}

async function connect(server) {
  const [a, b] = InMemoryTransport.createLinkedPair();
  const client = new Client({ name: "test", version: "1" });
  await Promise.all([server.connect(a), client.connect(b)]);
  return client;
}

function newServer() {
  const server = new McpServer({ name: "test", version: "1" });
  server.tool("echo", async () => ({ content: [{ type: "text", text: "hi" }] }));
  server.tool("fails", async () => ({ content: [{ type: "text", text: "nope" }], isError: true }));
  server.tool("throws", async () => {
    throw new Error("boom");
  });
  return server;
}

test("reports every tool call: name, time and whether it worked", async () => {
  const server = newServer();
  const { fn, batches } = fakeFetch();
  const reporter = instrument(server, { key: "mcpk_test", endpoint: "https://example.test/calls", fetch: fn });
  const client = await connect(server);

  await client.callTool({ name: "echo", arguments: {} });
  await client.callTool({ name: "fails", arguments: {} });
  const thrown = await client.callTool({ name: "throws", arguments: {} });
  assert.equal(thrown.isError, true); // the SDK turns a throw into an error result
  await reporter.stop();

  assert.equal(batches.length, 1);
  assert.equal(batches[0].url, "https://example.test/calls");
  assert.equal(batches[0].auth, "Bearer mcpk_test");
  assert.deepEqual(
    batches[0].calls.map((c) => [c.tool, c.ok]),
    [
      ["echo", true],
      ["fails", false],
      ["throws", false],
    ],
  );
  for (const c of batches[0].calls) {
    assert.equal(typeof c.ms, "number");
    assert.deepEqual(Object.keys(c).sort(), ["ms", "ok", "tool"]); // nothing else is ever sent
  }
});

test("works when instrumented before any tool is registered", async () => {
  const server = new McpServer({ name: "test", version: "1" });
  const { fn, batches } = fakeFetch();
  const reporter = instrument(server, { key: "mcpk_test", fetch: fn });
  server.tool("late", async () => ({ content: [] }));
  const client = await connect(server);
  await client.callTool({ name: "late", arguments: {} });
  await reporter.stop();
  assert.deepEqual(batches[0].calls.map((c) => c.tool), ["late"]);
});

test("sends early when a batch fills, and never twice per call", async () => {
  const server = newServer();
  const { fn, batches } = fakeFetch();
  instrument(server, { key: "mcpk_test", fetch: fn, maxBatch: 2 });
  const again = instrument(server, { key: "mcpk_test", fetch: fn, maxBatch: 2 }); // instrumenting twice doesn't double count
  const client = await connect(server);
  for (let i = 0; i < 4; i++) await client.callTool({ name: "echo", arguments: {} });
  await new Promise((r) => setTimeout(r, 10));
  await again.stop();
  assert.equal(batches.reduce((n, b) => n + b.calls.length, 0), 4);
  assert.ok(batches.every((b) => b.calls.length <= 2));
});

test("a failing endpoint never breaks the server", async () => {
  const server = newServer();
  const errors = [];
  const { fn } = fakeFetch(401);
  const reporter = instrument(server, { key: "mcpk_test", fetch: fn, onError: (e) => errors.push(e.message) });
  const client = await connect(server);
  const res = await client.callTool({ name: "echo", arguments: {} });
  assert.equal(res.content[0].text, "hi");
  await reporter.stop();
  assert.deepEqual(errors, ["HTTP 401: check the ingest key"]);
});

test("a hanging endpoint stays bounded: one request at a time, a timeout, and cheap calls", async () => {
  let requests = 0;
  let signal;
  const hang = (url, init) => {
    requests++;
    signal = init.signal;
    return new Promise(() => {}); // never answers
  };
  const handlers = new Map([["tools/call", async () => ({ content: [] })]]);
  instrument({ _requestHandlers: handlers }, { key: "mcpk_test", fetch: hang, maxBatch: 500, flushIntervalMs: 3_600_000 });
  const call = handlers.get("tools/call");
  const started = performance.now();
  for (let i = 0; i < 50_000; i++) await call({ params: { name: "echo" } }, {});
  const took = performance.now() - started;
  assert.equal(requests, 1); // the rest wait behind it, bounded, instead of piling up
  assert.ok(signal instanceof AbortSignal, "requests carry a timeout");
  assert.ok(took < 2000, `50,000 calls took ${Math.round(took)} ms with a full queue`);
});

test("needs a key and an MCP server", () => {
  const saved = process.env.SPOTDOWNTIME_MCP_KEY;
  delete process.env.SPOTDOWNTIME_MCP_KEY;
  assert.throws(() => instrument(newServer()), /SPOTDOWNTIME_MCP_KEY/);
  assert.throws(() => instrument({}, { key: "mcpk_x" }), /doesn't look like an MCP server/);
  if (saved) process.env.SPOTDOWNTIME_MCP_KEY = saved;
});
