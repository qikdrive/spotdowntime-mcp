// Package spotdowntime is Spot Downtime's middleware for MCP servers built on
// the official Go SDK (github.com/modelcontextprotocol/go-sdk). It times every
// tools/call and sends batches of {tool, ms, ok} to Spot Downtime, where they
// show on the MCP monitor's page with per-tool error rates and latency, and
// can alert.
//
// Only the tool's name, how long it took and whether it worked are sent:
// never arguments, results, error messages or anything about the caller.
// Reporting never fails a tool call and never slows one down.
//
//	server := mcp.NewServer(&mcp.Implementation{Name: "docs", Version: "1.0.0"}, nil)
//	reporter, err := spotdowntime.Instrument(server, nil) // reads SPOTDOWNTIME_MCP_KEY
//	if err != nil {
//		log.Fatal(err)
//	}
//	defer reporter.Stop(context.Background())
package spotdowntime

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"math"
	"net/http"
	"os"
	"sync"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

// DefaultEndpoint is where tool calls are sent unless Options.Endpoint says otherwise.
const DefaultEndpoint = "https://spotdowntime.com/api/v1/mcp/calls"

const (
	maxQueue        = 10_000 // calls kept while Spot Downtime can't be reached; the newest win
	apiMaxBatch     = 1000   // the most the API takes in one batch
	defaultMaxBatch = 1000
	defaultInterval = 10 * time.Second
)

// Options configures Instrument. A nil *Options uses every default.
type Options struct {
	// Key is the monitor's ingest key (mcpk_…). Default: the SPOTDOWNTIME_MCP_KEY
	// environment variable.
	Key string
	// Endpoint is where batches go. Default: DefaultEndpoint.
	Endpoint string
	// FlushInterval is how often batches are sent. Default: 10 seconds.
	FlushInterval time.Duration
	// MaxBatch is the most calls per batch, at most 1000. Default: 1000.
	MaxBatch int
	// HTTPClient sends the batches. Default: a client with a 10-second timeout.
	HTTPClient *http.Client
	// OnError is told when a batch couldn't be sent (it's dropped). Default:
	// one log line for the first failure.
	OnError func(error)
}

// Reporter collects tool calls and sends them in the background. Call Stop on
// shutdown to send what's left.
type Reporter struct {
	key      string
	endpoint string
	client   *http.Client
	maxBatch int
	onError  func(error)

	mu      sync.Mutex
	queue   []call
	stopped bool

	kick     chan struct{}
	stop     chan struct{}
	done     chan struct{}
	stopOnce sync.Once
}

type call struct {
	Tool string  `json:"tool"`
	Ms   float64 `json:"ms"`
	OK   bool    `json:"ok"`
}

// Instrument starts reporting the server's tool calls. Call it once, before or
// after adding tools. The only error is a missing key.
func Instrument(server *mcp.Server, opts *Options) (*Reporter, error) {
	if server == nil {
		return nil, errors.New("spotdowntime: Instrument needs an *mcp.Server")
	}
	if opts == nil {
		opts = &Options{}
	}
	key := opts.Key
	if key == "" {
		key = os.Getenv("SPOTDOWNTIME_MCP_KEY")
	}
	if key == "" {
		return nil, errors.New("spotdowntime: set Options.Key or SPOTDOWNTIME_MCP_KEY (copy it from the MCP monitor's page)")
	}
	r := &Reporter{
		key:      key,
		endpoint: opts.Endpoint,
		client:   opts.HTTPClient,
		maxBatch: opts.MaxBatch,
		onError:  opts.OnError,
		kick:     make(chan struct{}, 1),
		stop:     make(chan struct{}),
		done:     make(chan struct{}),
	}
	if r.endpoint == "" {
		r.endpoint = DefaultEndpoint
	}
	if r.client == nil {
		r.client = &http.Client{Timeout: 10 * time.Second}
	}
	if r.maxBatch <= 0 {
		r.maxBatch = defaultMaxBatch
	}
	r.maxBatch = min(r.maxBatch, apiMaxBatch)
	if r.onError == nil {
		var once sync.Once
		r.onError = func(err error) {
			once.Do(func() { log.Printf("spotdowntime: couldn't send tool calls: %v", err) })
		}
	}
	interval := opts.FlushInterval
	if interval <= 0 {
		interval = defaultInterval
	}
	server.AddReceivingMiddleware(r.middleware)
	go r.loop(interval)
	return r, nil
}

// middleware times tools/call and passes every other method straight through.
func (r *Reporter) middleware(next mcp.MethodHandler) mcp.MethodHandler {
	return func(ctx context.Context, method string, req mcp.Request) (mcp.Result, error) {
		if method != "tools/call" {
			return next(ctx, method, req)
		}
		name := toolName(req)
		start := time.Now()
		ok := false
		// Deferred so a panicking tool still counts, as a failure.
		defer func() { r.record(name, time.Since(start), ok) }()
		res, err := next(ctx, method, req)
		ok = err == nil && !isErrorResult(res)
		return res, err
	}
}

func toolName(req mcp.Request) string {
	if req == nil {
		return "(unknown)"
	}
	switch p := req.GetParams().(type) {
	case *mcp.CallToolParamsRaw:
		if p != nil && p.Name != "" {
			return p.Name
		}
	case *mcp.CallToolParams:
		if p != nil && p.Name != "" {
			return p.Name
		}
	}
	return "(unknown)"
}

// isErrorResult reports a tool that returned a failure (IsError) rather than
// a protocol error. The SDK turns a typed tool handler's error into one.
func isErrorResult(res mcp.Result) bool {
	cr, ok := res.(*mcp.CallToolResult)
	return ok && cr != nil && cr.IsError
}

func (r *Reporter) record(tool string, took time.Duration, ok bool) {
	ms := math.Round(float64(took.Microseconds())/100) / 10
	r.mu.Lock()
	if r.stopped {
		r.mu.Unlock()
		return
	}
	r.queue = append(r.queue, call{Tool: tool, Ms: ms, OK: ok})
	if len(r.queue) > maxQueue {
		// Drop the oldest tenth at once, so a full queue costs one copy per
		// thousand calls rather than one per call.
		r.queue = append(r.queue[:0:0], r.queue[len(r.queue)-maxQueue*9/10:]...)
	}
	full := len(r.queue) >= r.maxBatch
	r.mu.Unlock()
	if full {
		select {
		case r.kick <- struct{}{}:
		default:
		}
	}
}

func (r *Reporter) loop(interval time.Duration) {
	defer close(r.done)
	t := time.NewTicker(interval)
	defer t.Stop()
	for {
		select {
		case <-t.C:
			_ = r.Flush(context.Background())
		case <-r.kick:
			_ = r.Flush(context.Background())
		case <-r.stop:
			return
		}
	}
}

// Flush sends every call collected so far, in batches. Failed batches are
// dropped and reported to OnError; the error returned is the last one.
func (r *Reporter) Flush(ctx context.Context) error {
	var last error
	for {
		r.mu.Lock()
		n := min(len(r.queue), r.maxBatch)
		batch := append([]call(nil), r.queue[:n]...)
		r.queue = r.queue[n:]
		r.mu.Unlock()
		if n == 0 {
			return last
		}
		if err := r.send(ctx, batch); err != nil {
			r.onError(err)
			last = err
		}
	}
}

func (r *Reporter) send(ctx context.Context, batch []call) error {
	body, err := json.Marshal(map[string][]call{"calls": batch})
	if err != nil {
		return err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, r.endpoint, bytes.NewReader(body))
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+r.key)
	req.Header.Set("Content-Type", "application/json")
	res, err := r.client.Do(req)
	if err != nil {
		return err
	}
	defer res.Body.Close()
	_, _ = io.Copy(io.Discard, io.LimitReader(res.Body, 64<<10))
	if res.StatusCode < 200 || res.StatusCode > 299 {
		if res.StatusCode == http.StatusUnauthorized {
			return fmt.Errorf("HTTP %d: check the ingest key", res.StatusCode)
		}
		return fmt.Errorf("HTTP %d", res.StatusCode)
	}
	return nil
}

// Stop stops reporting and sends what's left, waiting until ctx is done at
// the longest. Calls made after Stop aren't recorded. Safe to call more than once.
func (r *Reporter) Stop(ctx context.Context) error {
	first := false
	r.stopOnce.Do(func() {
		first = true
		r.mu.Lock()
		r.stopped = true
		r.mu.Unlock()
		close(r.stop)
	})
	if !first {
		return nil
	}
	select {
	case <-r.done:
	case <-ctx.Done():
		return ctx.Err()
	}
	return r.Flush(ctx)
}
