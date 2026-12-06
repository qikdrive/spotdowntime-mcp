# Spot Downtime middleware for MCP servers

See how your MCP server's tools behave for real users: calls, error rate and latency per tool, with an alert when a tool starts failing. Add one line to a server built on an official MCP SDK, and its tool calls show up on your MCP server monitor in [Spot Downtime](https://spotdowntime.com).

| Package | For | Install |
|---|---|---|
| [`@spotdowntime/mcp`](mcp-js) | TypeScript and JavaScript, [`@modelcontextprotocol/sdk`](https://github.com/modelcontextprotocol/typescript-sdk) | `npm install @spotdowntime/mcp` |
| [`spotdowntime-mcp`](mcp-python) | Python, [`mcp`](https://github.com/modelcontextprotocol/python-sdk) 1.x and 2.x | `pip install spotdowntime-mcp` |
| [`mcp-go`](mcp-go) | Go, [`go-sdk`](https://github.com/modelcontextprotocol/go-sdk) 1.x | `go get github.com/qikdrive/spotdowntime-mcp/mcp-go` |
| [`SpotDowntime.Mcp`](mcp-dotnet) | C# / .NET 8+, [`ModelContextProtocol`](https://github.com/modelcontextprotocol/csharp-sdk) 2.x | `dotnet add package SpotDowntime.Mcp` |

```ts
import { instrument } from "@spotdowntime/mcp";
instrument(server); // reads SPOTDOWNTIME_MCP_KEY
```

```python
from spotdowntime_mcp import instrument
instrument(mcp)  # reads SPOTDOWNTIME_MCP_KEY
```

```go
import spotdowntime "github.com/qikdrive/spotdowntime-mcp/mcp-go"
reporter, err := spotdowntime.Instrument(server, nil) // reads SPOTDOWNTIME_MCP_KEY
```

```csharp
builder.Services.AddMcpServer().WithHttpTransport().WithSpotDowntime(); // reads SPOTDOWNTIME_MCP_KEY
```

Servers in other languages can send calls to the same API directly: see **Tool calls → Set up → Any language** on the monitor's page.

The key comes from your MCP server monitor's page in Spot Downtime (**Tool calls → Set up**).

## What's sent, and what isn't

For each `tools/call`: the tool's name, how long it took, and whether it worked. That's all. Never arguments, results, error messages, session IDs, or anything about who called. Calls are sent in batches every 10 seconds from your server, never from your users' devices.

The middleware can't break your server: reporting never throws into it, never delays a tool call, and drops batches if Spot Downtime can't be reached. You can check all of this in the code; each package is a single short file with no dependencies beyond the MCP SDK it plugs into.

## Development

```sh
cd mcp-js && npm install && npm test        # runs real tool calls through the official SDK
cd mcp-python && pip install mcp && PYTHONPATH=. python -m unittest discover -s tests
cd mcp-go && go test -race ./...             # runs real tool calls through the official SDK
cd mcp-dotnet && dotnet test SpotDowntime.Mcp.Tests   # likewise, on .NET 8 and 10
```

Issues and pull requests are welcome. To report a security problem, email support@spotdowntime.com rather than opening an issue.

## License

[MIT](LICENSE)
