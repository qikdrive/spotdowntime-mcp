export interface InstrumentOptions {
  /** The MCP monitor's ingest key (mcpk_…). Defaults to the SPOTDOWNTIME_MCP_KEY environment variable. */
  key?: string;
  /** Where batches go. Defaults to https://spotdowntime.com/api/v1/mcp/calls. */
  endpoint?: string;
  /** How often to send what's been recorded, in milliseconds. Defaults to 10 seconds. */
  flushIntervalMs?: number;
  /** Send early once this many calls are waiting (at most 1000). Defaults to 1000. */
  maxBatch?: number;
  /** A fetch to send with, for tests or proxies. Defaults to the global fetch. */
  fetch?: typeof fetch;
  /** Called when a batch can't be sent; it's dropped. Defaults to one console warning. */
  onError?: (err: unknown) => void;
}

export interface Reporter {
  /** Sends what's been recorded now. */
  flush(): Promise<void>;
  /** Stops recording and sends what's left, e.g. on shutdown. */
  stop(): Promise<void>;
}

/** Starts reporting every tools/call of an McpServer (or low-level Server) to Spot Downtime. */
export function instrument(server: object, options?: InstrumentOptions): Reporter;
