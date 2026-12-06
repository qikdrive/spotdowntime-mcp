# spotdowntime-mcp for Go

See how your MCP server's tools behave for real users: calls, error rate and latency per tool, with an alert when a tool starts failing. It works with servers built on the official Go SDK, [`github.com/modelcontextprotocol/go-sdk`](https://github.com/modelcontextprotocol/go-sdk).

```sh
go get github.com/qikdrive/spotdowntime-mcp/mcp-go
```

```go
import (
	"github.com/modelcontextprotocol/go-sdk/mcp"
	spotdowntime "github.com/qikdrive/spotdowntime-mcp/mcp-go"
)

server := mcp.NewServer(&mcp.Implementation{Name: "docs", Version: "1.0.0"}, nil)
reporter, err := spotdowntime.Instrument(server, nil) // reads SPOTDOWNTIME_MCP_KEY
if err != nil {
	log.Fatal(err)
}
defer reporter.Stop(context.Background()) // sends what's left on shutdown

mcp.AddTool(server, &mcp.Tool{Name: "search_docs"}, searchDocs)
```

Get the key from your MCP server monitor's page in Spot Downtime (**Tool calls → Set up**), and set it as `SPOTDOWNTIME_MCP_KEY` where the server runs. Calls show up on the monitor's page within a minute.

## What's sent

For each `tools/call`: the tool's name, how long it took in milliseconds, and whether it worked. A call fails when the tool returns an error, returns `IsError: true`, or panics.

Nothing else: no arguments, results, error messages, session IDs or anything about who called. Calls are sent in batches every 10 seconds from your server, never from your users.

## Options

```go
reporter, err := spotdowntime.Instrument(server, &spotdowntime.Options{
	Key:           "mcpk_…",         // default: SPOTDOWNTIME_MCP_KEY
	FlushInterval: 10 * time.Second, // how often batches are sent
	OnError:       func(err error) {}, // a batch couldn't be sent (it's dropped); default: one log line
})
```

Reporting never fails a tool call and never delays one: calls are queued in memory and sent from a background goroutine. If Spot Downtime can't be reached, batches are dropped.

Call `Instrument` once, before or after adding tools. Go 1.25 or later, go-sdk 1.x.
