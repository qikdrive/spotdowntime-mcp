# Spot Downtime middleware for MCP servers

See how your MCP server's tools behave for real users: calls, error rate and latency per tool, with an alert when a tool starts failing. Add one line to a server built on an official MCP SDK, and its tool calls show up on your MCP server monitor in [Spot Downtime](https://spotdowntime.com).

| Package | For | Install |
|---|---|---|
| [`@spotdowntime/mcp`](mcp-js) | TypeScript and JavaScript, [`@modelcontextprotocol/sdk`](https://github.com/modelcontextprotocol/typescript-sdk) | `npm install @spotdowntime/mcp` |
| [`spotdowntime-mcp`](mcp-python) | Python, [`mcp`](https://github.com/modelcontextprotocol/python-sdk) (including FastMCP) | `pip install spotdowntime-mcp` |

```ts
import { instrument } from "@spotdowntime/mcp";
instrument(server); // reads SPOTDOWNTIME_MCP_KEY
```

```python
from spotdowntime_mcp import instrument
instrument(mcp)  # reads SPOTDOWNTIME_MCP_KEY
```

The key comes from your MCP server monitor's page in Spot Downtime (**Tool calls → Set up**).

## What's sent, and what isn't

For each `tools/call`: the tool's name, how long it took, and whether it worked. That's all. Never arguments, results, error messages, session IDs, or anything about who called. Calls are sent in batches every 10 seconds from your server, never from your users' devices.

The middleware can't break your server: reporting never throws into it, never delays a tool call, and drops batches if Spot Downtime can't be reached. You can check all of this in the code; each package is a single short file with no dependencies.

## Development

```sh
cd mcp-js && npm install && npm test        # runs real tool calls through the official SDK
cd mcp-python && pip install mcp && PYTHONPATH=. python -m unittest discover -s tests
```

Issues and pull requests are welcome. To report a security problem, email support@spotdowntime.com rather than opening an issue.

## License

[MIT](LICENSE)
