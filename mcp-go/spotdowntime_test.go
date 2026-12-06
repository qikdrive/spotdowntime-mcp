package spotdowntime

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

// ingest is a fake Spot Downtime API that records what it's sent.
type ingest struct {
	mu      sync.Mutex
	batches [][]call
	auth    []string
	bodies  []string
	status  int
}

func (in *ingest) handler(w http.ResponseWriter, r *http.Request) {
	raw, _ := io.ReadAll(r.Body)
	var b struct {
		Calls []call `json:"calls"`
	}
	_ = json.Unmarshal(raw, &b)
	in.mu.Lock()
	in.batches = append(in.batches, b.Calls)
	in.auth = append(in.auth, r.Header.Get("Authorization"))
	in.bodies = append(in.bodies, string(raw))
	status := in.status
	in.mu.Unlock()
	if status == 0 {
		status = http.StatusAccepted
	}
	w.WriteHeader(status)
}

func (in *ingest) calls() []call {
	in.mu.Lock()
	defer in.mu.Unlock()
	var all []call
	for _, b := range in.batches {
		all = append(all, b...)
	}
	return all
}

type searchIn struct {
	Query string `json:"query"`
}

// connect runs a server with three tools and returns a client session to it.
func connect(t *testing.T, server *mcp.Server) *mcp.ClientSession {
	t.Helper()
	ctx := context.Background()
	mcp.AddTool(server, &mcp.Tool{Name: "search_docs"}, func(ctx context.Context, req *mcp.CallToolRequest, in searchIn) (*mcp.CallToolResult, any, error) {
		return &mcp.CallToolResult{Content: []mcp.Content{&mcp.TextContent{Text: "found " + in.Query}}}, nil, nil
	})
	mcp.AddTool(server, &mcp.Tool{Name: "create_issue"}, func(ctx context.Context, req *mcp.CallToolRequest, in searchIn) (*mcp.CallToolResult, any, error) {
		return nil, nil, errors.New("tracker unavailable")
	})
	mcp.AddTool(server, &mcp.Tool{Name: "flaky"}, func(ctx context.Context, req *mcp.CallToolRequest, in searchIn) (*mcp.CallToolResult, any, error) {
		return &mcp.CallToolResult{IsError: true, Content: []mcp.Content{&mcp.TextContent{Text: "nope"}}}, nil, nil
	})
	st, ct := mcp.NewInMemoryTransports()
	if _, err := server.Connect(ctx, st, nil); err != nil {
		t.Fatal(err)
	}
	client := mcp.NewClient(&mcp.Implementation{Name: "test-client", Version: "1.0.0"}, nil)
	cs, err := client.Connect(ctx, ct, nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { cs.Close() })
	return cs
}

func TestReportsRealToolCalls(t *testing.T) {
	in := &ingest{}
	api := httptest.NewServer(http.HandlerFunc(in.handler))
	defer api.Close()

	server := mcp.NewServer(&mcp.Implementation{Name: "docs", Version: "1.0.0"}, nil)
	r, err := Instrument(server, &Options{Key: "mcpk_test", Endpoint: api.URL, FlushInterval: time.Hour})
	if err != nil {
		t.Fatal(err)
	}
	cs := connect(t, server)
	ctx := context.Background()
	for _, name := range []string{"search_docs", "create_issue", "flaky"} {
		if _, err := cs.CallTool(ctx, &mcp.CallToolParams{Name: name, Arguments: map[string]any{"query": "secret-argument"}}); err != nil {
			t.Fatalf("%s: %v", name, err)
		}
	}
	// Other methods aren't counted.
	if _, err := cs.ListTools(ctx, nil); err != nil {
		t.Fatal(err)
	}
	if err := r.Stop(ctx); err != nil {
		t.Fatal(err)
	}

	got := map[string]bool{}
	for _, c := range in.calls() {
		got[c.Tool] = c.OK
		if c.Ms < 0 {
			t.Errorf("%s took %v ms", c.Tool, c.Ms)
		}
	}
	want := map[string]bool{"search_docs": true, "create_issue": false, "flaky": false}
	if len(got) != len(want) {
		t.Fatalf("calls = %+v, want %v", in.calls(), want)
	}
	for tool, ok := range want {
		if g, seen := got[tool]; !seen || g != ok {
			t.Errorf("%s: ok = %v (seen %v), want %v", tool, g, seen, ok)
		}
	}
	if in.auth[0] != "Bearer mcpk_test" {
		t.Errorf("Authorization = %q", in.auth[0])
	}
	for _, b := range in.bodies {
		if strings.Contains(b, "secret-argument") || strings.Contains(b, "tracker unavailable") {
			t.Errorf("arguments or error text were sent: %s", b)
		}
	}
	// Calls after Stop aren't recorded.
	if _, err := cs.CallTool(ctx, &mcp.CallToolParams{Name: "search_docs", Arguments: map[string]any{"query": "x"}}); err != nil {
		t.Fatal(err)
	}
	if err := r.Flush(ctx); err != nil {
		t.Fatal(err)
	}
	if n := len(in.calls()); n != 3 {
		t.Errorf("%d calls after Stop, want 3", n)
	}
}

func TestSendsOnTheIntervalAndWhenABatchIsFull(t *testing.T) {
	in := &ingest{}
	api := httptest.NewServer(http.HandlerFunc(in.handler))
	defer api.Close()

	server := mcp.NewServer(&mcp.Implementation{Name: "docs", Version: "1.0.0"}, nil)
	r, err := Instrument(server, &Options{Key: "mcpk_test", Endpoint: api.URL, FlushInterval: 50 * time.Millisecond, MaxBatch: 2})
	if err != nil {
		t.Fatal(err)
	}
	defer r.Stop(context.Background())
	cs := connect(t, server)
	for range 5 {
		if _, err := cs.CallTool(context.Background(), &mcp.CallToolParams{Name: "search_docs", Arguments: map[string]any{"query": "x"}}); err != nil {
			t.Fatal(err)
		}
	}
	deadline := time.Now().Add(5 * time.Second)
	for len(in.calls()) < 5 && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	if n := len(in.calls()); n != 5 {
		t.Fatalf("%d calls sent, want 5", n)
	}
	in.mu.Lock()
	defer in.mu.Unlock()
	for _, b := range in.batches {
		if len(b) > 2 {
			t.Errorf("batch of %d, MaxBatch is 2", len(b))
		}
	}
}

func TestFailedBatchesAreDroppedAndReported(t *testing.T) {
	in := &ingest{status: http.StatusUnauthorized}
	api := httptest.NewServer(http.HandlerFunc(in.handler))
	defer api.Close()

	var reported []error
	server := mcp.NewServer(&mcp.Implementation{Name: "docs", Version: "1.0.0"}, nil)
	r, err := Instrument(server, &Options{
		Key: "mcpk_wrong", Endpoint: api.URL, FlushInterval: time.Hour,
		OnError: func(err error) { reported = append(reported, err) },
	})
	if err != nil {
		t.Fatal(err)
	}
	cs := connect(t, server)
	res, err := cs.CallTool(context.Background(), &mcp.CallToolParams{Name: "search_docs", Arguments: map[string]any{"query": "x"}})
	if err != nil || res.IsError {
		t.Fatalf("the tool call itself must still work: %v %+v", err, res)
	}
	if err := r.Flush(context.Background()); err == nil || !strings.Contains(err.Error(), "ingest key") {
		t.Fatalf("Flush error = %v", err)
	}
	if len(reported) != 1 {
		t.Fatalf("OnError called %d times", len(reported))
	}
	// Dropped, not retried.
	if err := r.Flush(context.Background()); err != nil {
		t.Fatalf("second Flush = %v, want nothing left to send", err)
	}
	_ = r.Stop(context.Background())
}

func TestNeedsAKey(t *testing.T) {
	t.Setenv("SPOTDOWNTIME_MCP_KEY", "")
	server := mcp.NewServer(&mcp.Implementation{Name: "docs", Version: "1.0.0"}, nil)
	if _, err := Instrument(server, nil); err == nil {
		t.Fatal("no error without a key")
	}
	t.Setenv("SPOTDOWNTIME_MCP_KEY", "mcpk_env")
	r, err := Instrument(server, nil)
	if err != nil {
		t.Fatal(err)
	}
	if r.key != "mcpk_env" || r.endpoint != DefaultEndpoint {
		t.Errorf("key %q endpoint %q", r.key, r.endpoint)
	}
	_ = r.Stop(context.Background())
}

func TestQueueKeepsTheNewestWhenTheAPIIsUnreachable(t *testing.T) {
	r := &Reporter{maxBatch: apiMaxBatch * 100, kick: make(chan struct{}, 1)}
	for i := range maxQueue + 5 {
		r.record("t", time.Duration(i)*time.Millisecond, true)
	}
	if len(r.queue) > maxQueue || len(r.queue) < maxQueue*9/10 {
		t.Fatalf("queue %d, want between %d and %d", len(r.queue), maxQueue*9/10, maxQueue)
	}
	if r.queue[len(r.queue)-1].Ms != float64(maxQueue+4) {
		t.Errorf("newest call dropped: %v", r.queue[len(r.queue)-1])
	}
}
