// Spot Downtime middleware for MCP servers built on the official C# SDK
// (ModelContextProtocol). It times every tools/call and sends batches of
// { tool, ms, ok } to Spot Downtime, where they show on the MCP monitor's page
// with per-tool error rates and latency, and can alert.
//
// Only the tool's name, how long it took and whether it worked are sent:
// never arguments, results, error messages or anything about the caller.
// Reporting never fails a tool call and never slows one down.

using System.Collections.Concurrent;
using System.Diagnostics;
using System.Net.Http.Json;
using System.Text.Json.Serialization;
using Microsoft.Extensions.Hosting;
using ModelContextProtocol.Protocol;
using ModelContextProtocol.Server;
using SpotDowntime.Mcp;

namespace SpotDowntime.Mcp
{
    /// <summary>Settings for <c>WithSpotDowntime</c>.</summary>
    public sealed class SpotDowntimeOptions
    {
        /// <summary>The monitor's ingest key (mcpk_…). Default: the SPOTDOWNTIME_MCP_KEY environment variable.</summary>
        public string? Key { get; set; }

        /// <summary>Where batches are sent.</summary>
        public Uri Endpoint { get; set; } = new("https://spotdowntime.com/api/v1/mcp/calls");

        /// <summary>How often batches are sent. Default: 10 seconds.</summary>
        public TimeSpan FlushInterval { get; set; } = TimeSpan.FromSeconds(10);

        /// <summary>The most calls per batch, at most 1000. Default: 1000.</summary>
        public int MaxBatch { get; set; } = 1000;

        /// <summary>Sends the batches. Default: a client with a 10-second timeout.</summary>
        public HttpClient? HttpClient { get; set; }

        /// <summary>Told when a batch couldn't be sent (it's dropped). Default: one line on standard error for the first failure.</summary>
        public Action<Exception>? OnError { get; set; }
    }

    /// <summary>
    /// Collects tool calls and sends them in the background. Registered as a
    /// hosted service, so it sends what's left when the host stops.
    /// </summary>
    public sealed class ToolCallReporter : IHostedService, IAsyncDisposable
    {
        internal const int MaxQueue = 10_000; // kept while Spot Downtime can't be reached; the newest win
        private const int ApiMaxBatch = 1000;
        private static readonly string UserAgent = "spotdowntime-mcp-dotnet/" + (typeof(ToolCallReporter).Assembly.GetName().Version?.ToString(3) ?? "0");

        private readonly ConcurrentQueue<Call> _queue = new();
        private readonly HttpClient _http;
        private readonly bool _ownsHttp;
        private readonly string _key;
        private readonly Uri _endpoint;
        private readonly TimeSpan _interval;
        private readonly int _maxBatch;
        private readonly Action<Exception> _onError;
        private readonly SemaphoreSlim _kick = new(0, 1);
        private readonly CancellationTokenSource _stop = new();
        private readonly Task _loop;
        private int _stopped;

        internal ToolCallReporter(SpotDowntimeOptions options, string key)
        {
            _key = key;
            _endpoint = options.Endpoint;
            _interval = options.FlushInterval > TimeSpan.Zero ? options.FlushInterval : TimeSpan.FromSeconds(10);
            _maxBatch = Math.Clamp(options.MaxBatch, 1, ApiMaxBatch);
            _ownsHttp = options.HttpClient is null;
            _http = options.HttpClient ?? new HttpClient { Timeout = TimeSpan.FromSeconds(10) };
            if (options.OnError is { } onError)
            {
                _onError = onError;
            }
            else
            {
                var warned = 0;
                _onError = err =>
                {
                    if (Interlocked.Exchange(ref warned, 1) == 0)
                        Console.Error.WriteLine($"SpotDowntime.Mcp: couldn't send tool calls: {err.Message}");
                };
            }
            _loop = Task.Run(LoopAsync);
        }

        internal int Queued => _queue.Count;

        /// <summary>The SDK call tool filter that times each call.</summary>
        internal McpRequestHandler<CallToolRequestParams, CallToolResult> Filter(McpRequestHandler<CallToolRequestParams, CallToolResult> next) =>
            async (context, cancellationToken) =>
            {
                var started = Stopwatch.GetTimestamp();
                var ok = false;
                try
                {
                    var result = await next(context, cancellationToken).ConfigureAwait(false);
                    ok = result?.IsError != true;
                    return result!;
                }
                finally
                {
                    Record(context.Params?.Name, Stopwatch.GetElapsedTime(started), ok);
                }
            };

        internal void Record(string? tool, TimeSpan took, bool ok)
        {
            if (Volatile.Read(ref _stopped) == 1) return;
            _queue.Enqueue(new Call(string.IsNullOrEmpty(tool) ? "(unknown)" : tool, Math.Round(took.TotalMilliseconds, 1), ok));
            while (_queue.Count > MaxQueue && _queue.TryDequeue(out _)) { }
            if (_queue.Count >= _maxBatch && _kick.CurrentCount == 0)
            {
                try { _kick.Release(); } catch (SemaphoreFullException) { }
            }
        }

        private async Task LoopAsync()
        {
            while (!_stop.IsCancellationRequested)
            {
                try
                {
                    await Task.WhenAny(Task.Delay(_interval, _stop.Token), _kick.WaitAsync(_stop.Token)).ConfigureAwait(false);
                    if (_stop.IsCancellationRequested) return;
                    await FlushAsync(CancellationToken.None).ConfigureAwait(false);
                }
                catch (Exception err) when (err is not OperationCanceledException)
                {
                    _onError(err);
                }
            }
        }

        /// <summary>Sends every call collected so far. Failed batches are dropped and passed to OnError.</summary>
        public async Task FlushAsync(CancellationToken cancellationToken = default)
        {
            while (!_queue.IsEmpty)
            {
                var batch = new List<Call>(_maxBatch);
                while (batch.Count < _maxBatch && _queue.TryDequeue(out var call)) batch.Add(call);
                if (batch.Count == 0) return;
                try
                {
                    using var request = new HttpRequestMessage(HttpMethod.Post, _endpoint) { Content = JsonContent.Create(new Batch(batch)) };
                    request.Headers.Authorization = new("Bearer", _key);
                    request.Headers.UserAgent.ParseAdd(UserAgent);
                    using var response = await _http.SendAsync(request, cancellationToken).ConfigureAwait(false);
                    if (!response.IsSuccessStatusCode)
                    {
                        var hint = response.StatusCode == System.Net.HttpStatusCode.Unauthorized ? ": check the ingest key" : "";
                        throw new HttpRequestException($"HTTP {(int)response.StatusCode}{hint}", null, response.StatusCode);
                    }
                }
                catch (Exception err) when (!cancellationToken.IsCancellationRequested)
                {
                    _onError(err); // dropped: they're statistics
                }
            }
        }

        /// <inheritdoc />
        public Task StartAsync(CancellationToken cancellationToken) => Task.CompletedTask;

        /// <summary>Stops reporting and sends what's left. Calls after this aren't recorded.</summary>
        public async Task StopAsync(CancellationToken cancellationToken)
        {
            if (Interlocked.Exchange(ref _stopped, 1) == 1) return;
            _stop.Cancel();
            try { await _loop.WaitAsync(cancellationToken).ConfigureAwait(false); } catch (OperationCanceledException) { }
            await FlushAsync(cancellationToken).ConfigureAwait(false);
        }

        /// <inheritdoc />
        public async ValueTask DisposeAsync()
        {
            await StopAsync(CancellationToken.None).ConfigureAwait(false);
            if (_ownsHttp) _http.Dispose();
            _stop.Dispose();
            _kick.Dispose();
        }

        internal sealed record Call(
            [property: JsonPropertyName("tool")] string Tool,
            [property: JsonPropertyName("ms")] double Ms,
            [property: JsonPropertyName("ok")] bool Ok);

        private sealed record Batch([property: JsonPropertyName("calls")] List<Call> Calls);
    }
}

namespace Microsoft.Extensions.DependencyInjection
{
    /// <summary>Adds Spot Downtime tool call reporting to an MCP server.</summary>
    public static class SpotDowntimeMcpServerBuilderExtensions
    {
        /// <summary>
        /// Reports every tools/call (tool name, time and success) to Spot Downtime.
        /// Reads the key from SPOTDOWNTIME_MCP_KEY unless <paramref name="configure"/> sets it.
        /// </summary>
        /// <exception cref="InvalidOperationException">No key is set.</exception>
        public static IMcpServerBuilder WithSpotDowntime(this IMcpServerBuilder builder, Action<SpotDowntimeOptions>? configure = null)
        {
            ArgumentNullException.ThrowIfNull(builder);
            var options = new SpotDowntimeOptions();
            configure?.Invoke(options);
            var key = string.IsNullOrWhiteSpace(options.Key) ? Environment.GetEnvironmentVariable("SPOTDOWNTIME_MCP_KEY") : options.Key;
            if (string.IsNullOrWhiteSpace(key))
                throw new InvalidOperationException("SpotDowntime.Mcp: set SPOTDOWNTIME_MCP_KEY or options.Key (copy it from the MCP monitor's page).");

            var reporter = new ToolCallReporter(options, key.Trim());
            builder.Services.AddSingleton(reporter);
            builder.Services.AddHostedService(_ => reporter);
            return builder.WithRequestFilters(filters => filters.AddCallToolFilter(reporter.Filter));
        }
    }
}
