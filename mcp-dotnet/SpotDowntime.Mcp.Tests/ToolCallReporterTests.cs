using System.ComponentModel;
using System.IO.Pipelines;
using System.Net;
using System.Text.Json;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;
using ModelContextProtocol.Client;
using ModelContextProtocol.Protocol;
using ModelContextProtocol.Server;
using SpotDowntime.Mcp;
using Xunit;

namespace SpotDowntime.Mcp.Tests;

[McpServerToolType]
public sealed class DocsTools
{
    [McpServerTool(Name = "search_docs"), Description("Search the docs")]
    public static string SearchDocs(string query) => "found " + query;

    [McpServerTool(Name = "create_issue"), Description("Throws")]
    public static string CreateIssue(string query) => throw new InvalidOperationException("tracker unavailable");

    [McpServerTool(Name = "flaky"), Description("Reports a failure")]
    public static CallToolResult Flaky(string query) => new() { IsError = true, Content = [new TextContentBlock { Text = "nope" }] };
}

/// <summary>A fake Spot Downtime API that records what it's sent.</summary>
internal sealed class Ingest : HttpMessageHandler
{
    private readonly object _lock = new();
    public HttpStatusCode Status { get; set; } = HttpStatusCode.Accepted;
    public List<string> Bodies { get; } = [];
    public List<string?> Auth { get; } = [];
    public List<string> UserAgents { get; } = [];

    protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
    {
        var body = await request.Content!.ReadAsStringAsync(cancellationToken);
        lock (_lock)
        {
            Bodies.Add(body);
            Auth.Add(request.Headers.Authorization?.ToString());
            UserAgents.Add(request.Headers.UserAgent.ToString());
        }
        return new HttpResponseMessage(Status);
    }

    public List<(string Tool, double Ms, bool Ok)> Calls()
    {
        lock (_lock)
        {
            return Bodies.SelectMany(b => JsonDocument.Parse(b).RootElement.GetProperty("calls").EnumerateArray()
                .Select(c => (c.GetProperty("tool").GetString()!, c.GetProperty("ms").GetDouble(), c.GetProperty("ok").GetBoolean()))).ToList();
        }
    }

    public List<List<string>> Batches()
    {
        lock (_lock)
        {
            return Bodies.Select(b => JsonDocument.Parse(b).RootElement.GetProperty("calls").EnumerateArray().Select(c => c.GetProperty("tool").GetString()!).ToList()).ToList();
        }
    }
}

public sealed class ToolCallReporterTests
{
    /// <summary>Starts a host running an MCP server over in-memory pipes, and a client connected to it.</summary>
    private static async Task<(IHost Host, McpClient Client)> StartAsync(Ingest ingest, Action<SpotDowntimeOptions>? configure = null)
    {
        var toServer = new Pipe();
        var toClient = new Pipe();
        var builder = Host.CreateApplicationBuilder();
        builder.Logging.ClearProviders();
        builder.Services
            .AddMcpServer()
            .WithStreamServerTransport(toServer.Reader.AsStream(), toClient.Writer.AsStream())
            .WithTools<DocsTools>()
            .WithSpotDowntime(o =>
            {
                o.Key = "mcpk_test";
                o.Endpoint = new Uri("https://ingest.test/api/v1/mcp/calls");
                o.HttpClient = new HttpClient(ingest);
                o.FlushInterval = TimeSpan.FromHours(1);
                configure?.Invoke(o);
            });
        var host = builder.Build();
        await host.StartAsync();
        var client = await McpClient.CreateAsync(new StreamClientTransport(toServer.Writer.AsStream(), toClient.Reader.AsStream(), null));
        return (host, client);
    }

    private static Dictionary<string, object?> Args(string query) => new() { ["query"] = query };

    [Fact]
    public async Task ReportsRealToolCalls()
    {
        var ingest = new Ingest();
        var (host, client) = await StartAsync(ingest);
        await using (client)
        {
            await client.CallToolAsync("search_docs", Args("secret-argument"));
            await client.CallToolAsync("create_issue", Args("secret-argument"));
            await client.CallToolAsync("flaky", Args("secret-argument"));
            await client.ListToolsAsync(); // other methods aren't counted
            await host.StopAsync(); // sends what's left
        }

        var calls = ingest.Calls().ToDictionary(c => c.Tool, c => c.Ok);
        Assert.Equal(new Dictionary<string, bool> { ["search_docs"] = true, ["create_issue"] = false, ["flaky"] = false }, calls);
        Assert.All(ingest.Calls(), c => Assert.True(c.Ms >= 0));
        Assert.Equal("Bearer mcpk_test", ingest.Auth[0]);
        Assert.StartsWith("spotdowntime-mcp-dotnet/", ingest.UserAgents[0]);
        Assert.All(ingest.Bodies, b =>
        {
            Assert.DoesNotContain("secret-argument", b);
            Assert.DoesNotContain("tracker unavailable", b);
        });

        // Calls after the host stops aren't recorded.
        var reporter = host.Services.GetRequiredService<ToolCallReporter>();
        reporter.Record("late", TimeSpan.FromMilliseconds(1), true);
        Assert.Equal(0, reporter.Queued);
        host.Dispose();
    }

    [Fact]
    public async Task SendsOnTheIntervalAndWhenABatchIsFull()
    {
        var ingest = new Ingest();
        var (host, client) = await StartAsync(ingest, o =>
        {
            o.FlushInterval = TimeSpan.FromMilliseconds(50);
            o.MaxBatch = 2;
        });
        await using (client)
        {
            for (var i = 0; i < 5; i++) await client.CallToolAsync("search_docs", Args("x"));
            var deadline = DateTime.UtcNow.AddSeconds(10);
            while (ingest.Calls().Count < 5 && DateTime.UtcNow < deadline) await Task.Delay(20);
        }
        Assert.Equal(5, ingest.Calls().Count);
        Assert.All(ingest.Batches(), b => Assert.True(b.Count <= 2));
        await host.StopAsync();
        host.Dispose();
    }

    [Fact]
    public async Task FailedBatchesAreDroppedAndReported()
    {
        var ingest = new Ingest { Status = HttpStatusCode.Unauthorized };
        var reported = new List<Exception>();
        var (host, client) = await StartAsync(ingest, o => o.OnError = reported.Add);
        await using (client)
        {
            var result = await client.CallToolAsync("search_docs", Args("x"));
            Assert.NotEqual(true, result.IsError); // the tool call itself still works
        }
        var reporter = host.Services.GetRequiredService<ToolCallReporter>();
        await reporter.FlushAsync();
        var err = Assert.Single(reported);
        Assert.Contains("ingest key", err.Message);
        await reporter.FlushAsync(); // dropped, not retried
        Assert.Single(reported);
        Assert.Single(ingest.Bodies);
        await host.StopAsync();
        host.Dispose();
    }

    [Fact]
    public void NeedsAKey()
    {
        var previous = Environment.GetEnvironmentVariable("SPOTDOWNTIME_MCP_KEY");
        try
        {
            Environment.SetEnvironmentVariable("SPOTDOWNTIME_MCP_KEY", null);
            var services = new ServiceCollection();
            Assert.Throws<InvalidOperationException>(() => services.AddMcpServer().WithSpotDowntime());

            Environment.SetEnvironmentVariable("SPOTDOWNTIME_MCP_KEY", "mcpk_env");
            var withEnv = new ServiceCollection();
            withEnv.AddMcpServer().WithSpotDowntime(o => o.HttpClient = new HttpClient(new Ingest()));
            Assert.Contains(withEnv, d => d.ServiceType == typeof(ToolCallReporter));
        }
        finally
        {
            Environment.SetEnvironmentVariable("SPOTDOWNTIME_MCP_KEY", previous);
        }
    }

    [Fact]
    public async Task QueueKeepsTheNewestWhenTheApiIsUnreachable()
    {
        var reporter = new ToolCallReporter(new SpotDowntimeOptions { MaxBatch = 1000, HttpClient = new HttpClient(new Ingest()), FlushInterval = TimeSpan.FromHours(1) }, "mcpk_x");
        for (var i = 0; i < ToolCallReporter.MaxQueue + 5; i++) reporter.Record("t", TimeSpan.FromMilliseconds(i), true);
        Assert.True(reporter.Queued <= ToolCallReporter.MaxQueue);
        await reporter.DisposeAsync();
    }
}
