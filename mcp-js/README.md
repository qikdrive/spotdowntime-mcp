# @spotdowntime/mcp

See how your MCP server's tools behave for real users: calls, error rate and latency per tool, with an alert when a tool starts failing. It works with servers built on the official TypeScript SDK, [`@modelcontextprotocol/sdk`](https://www.npmjs.com/package/@modelcontextprotocol/sdk).

```sh
npm install @spotdowntime/mcp
```

```ts
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { instrument } from "@spotdowntime/mcp";
import { z } from "zod";

const server = new McpServer({ name: "docs", version: "1.0.0" });
instrument(server); // reads SPOTDOWNTIME_MCP_KEY

server.tool("search_docs", { query: z.string() }, async ({ query }) => { /* … */ });
```

Get the key from your MCP server monitor's page in Spot Downtime (**Tool calls → Set up**), and set it as `SPOTDOWNTIME_MCP_KEY` where the server runs. Calls show up on the monitor's page within a minute.

## What's sent

For each `tools/call`: the tool's name, how long it took in milliseconds, and whether it worked. A call fails when the tool throws or returns `isError: true`.

Nothing else: no arguments, results, error messages, session IDs or anything about who called. Calls are sent in batches every 10 seconds from your server, never from your users.

## Options

```ts
const reporter = instrument(server, {
  key: "mcpk_…", // default: process.env.SPOTDOWNTIME_MCP_KEY
  flushIntervalMs: 10_000, // how often batches are sent
  onError: (err) => {}, // a batch couldn't be sent (it's dropped); default: one console warning
});

await reporter.stop(); // on shutdown: sends what's left
```

Reporting never throws into your server and never delays a tool call. If Spot Downtime can't be reached, batches are dropped.

Works with `McpServer` and the low-level `Server`, whether you call `instrument` before or after registering tools. Node 18 or later.
