// Spot Downtime middleware for MCP servers built on the official TypeScript
// SDK (@modelcontextprotocol/sdk). It times every tools/call and sends
// batches of { tool, ms, ok } to Spot Downtime, where they show on the MCP
// monitor's page with per-tool error rates and latency, and can alert.
//
// Only the tool's name, how long it took and whether it worked are sent:
// never arguments, results, error messages or anything about the caller.
// Reporting never throws into your server and never slows a tool call down.

const DEFAULT_ENDPOINT = "https://spotdowntime.com/api/v1/mcp/calls";
const WRAPPED = Symbol.for("spotdowntime.mcp.wrapped");
const MAX_QUEUE = 10_000;

/**
 * Starts reporting tool calls for an McpServer, or a low-level Server.
 * Call it once, before or after registering tools.
 *
 * @param {object} server - an McpServer or a Server from @modelcontextprotocol/sdk
 * @param {import("./index").InstrumentOptions} [options]
 * @returns {import("./index").Reporter}
 */
export function instrument(server, options = {}) {
  const key = options.key ?? globalThis.process?.env?.SPOTDOWNTIME_MCP_KEY;
  if (!key) throw new Error("@spotdowntime/mcp: pass { key } or set SPOTDOWNTIME_MCP_KEY (copy it from the MCP monitor's page)");
  const low = server?.server ?? server; // McpServer keeps the low-level Server in .server
  const handlers = low?._requestHandlers;
  if (!(handlers instanceof Map)) {
    throw new Error("@spotdowntime/mcp: this doesn't look like an MCP server from @modelcontextprotocol/sdk 1.x");
  }
  const reporter = createReporter(key, options);

  const wrap = (handler) => {
    if (typeof handler !== "function" || handler[WRAPPED]) return handler;
    const wrapped = async (request, extra) => {
      const started = performance.now();
      let ok = true;
      try {
        const result = await handler(request, extra);
        if (result && result.isError) ok = false; // the tool reported a failure
        return result;
      } catch (err) {
        ok = false;
        throw err;
      } finally {
        reporter.record(request?.params?.name, performance.now() - started, ok);
      }
    };
    wrapped[WRAPPED] = true;
    return wrapped;
  };

  // The SDK keeps one handler per method. Wrap tools/call now if it's there,
  // and whenever it's set later (McpServer sets it with the first tool).
  if (handlers.has("tools/call")) handlers.set("tools/call", wrap(handlers.get("tools/call")));
  const set = handlers.set.bind(handlers);
  handlers.set = (method, handler) => set(method, method === "tools/call" ? wrap(handler) : handler);
  return reporter.public;
}

function createReporter(key, options) {
  const endpoint = options.endpoint ?? DEFAULT_ENDPOINT;
  const interval = options.flushIntervalMs ?? 10_000;
  const maxBatch = Math.min(options.maxBatch ?? 500, 1000); // the API takes up to 1000
  const send = options.fetch ?? globalThis.fetch;
  const onError = options.onError ?? ((err) => warnOnce(`@spotdowntime/mcp: couldn't send tool calls: ${err.message ?? err}`));
  let queue = [];
  let inflight = Promise.resolve();
  let stopped = false;

  const flush = () => {
    if (queue.length === 0) return inflight;
    const batch = queue.splice(0, maxBatch);
    inflight = inflight.then(async () => {
      try {
        const res = await send(endpoint, {
          method: "POST",
          headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
          body: JSON.stringify({ calls: batch }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}${res.status === 401 ? ": check the ingest key" : ""}`);
      } catch (err) {
        onError(err); // the batch is dropped: they're statistics
      }
    });
    return queue.length > 0 ? flush() : inflight;
  };

  const timer = setInterval(flush, interval);
  timer.unref?.(); // don't keep the process alive just to report
  const onExit = () => void flush();
  globalThis.process?.once?.("beforeExit", onExit);

  return {
    record(tool, ms, ok) {
      if (stopped) return;
      queue.push({ tool: typeof tool === "string" && tool ? tool : "(unknown)", ms: Math.round(ms * 10) / 10, ok });
      if (queue.length > MAX_QUEUE) queue = queue.slice(-MAX_QUEUE); // the API is unreachable: keep the newest
      if (queue.length >= maxBatch) void flush();
    },
    public: {
      flush,
      async stop() {
        stopped = true;
        clearInterval(timer);
        globalThis.process?.off?.("beforeExit", onExit);
        await flush();
      },
    },
  };
}

let warned = false;
function warnOnce(msg) {
  if (warned) return;
  warned = true;
  console.warn(msg);
}
