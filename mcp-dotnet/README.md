# SpotDowntime.Mcp

See how your MCP server's tools behave for real users: calls, error rate and latency per tool, with an alert when a tool starts failing. It works with servers built on the official C# SDK, [`ModelContextProtocol`](https://github.com/modelcontextprotocol/csharp-sdk).

```sh
dotnet add package SpotDowntime.Mcp
```

```csharp
builder.Services
    .AddMcpServer()
    .WithHttpTransport()
    .WithTools<DocsTools>()
    .WithSpotDowntime(); // reads SPOTDOWNTIME_MCP_KEY
```

Get the key from your MCP server monitor's page in Spot Downtime (**Tool calls → Set up**), and set it as `SPOTDOWNTIME_MCP_KEY` where the server runs. Calls show up on the monitor's page within a minute.

## What's sent

For each `tools/call`: the tool's name, how long it took in milliseconds, and whether it worked. A call fails when the tool throws or returns `IsError = true`.

Nothing else: no arguments, results, error messages, session IDs or anything about who called. Calls are sent in batches every 10 seconds from your server, never from your users.

## Options

```csharp
.WithSpotDowntime(o =>
{
    o.Key = "mcpk_…";                         // default: SPOTDOWNTIME_MCP_KEY
    o.FlushInterval = TimeSpan.FromSeconds(10); // how often batches are sent
    o.OnError = err => { };                    // a batch couldn't be sent (it's dropped); default: one line on stderr
});
```

Reporting never fails a tool call and never delays one: calls are queued in memory and sent in the background. If Spot Downtime can't be reached, batches are dropped. It runs as a hosted service, so what's left is sent when the host stops.

Works with every transport (HTTP and stdio). .NET 8 or later, ModelContextProtocol 2.4.1 or later.
