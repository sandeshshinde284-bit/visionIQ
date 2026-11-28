using System.Text.Json.Nodes;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Logging.Abstractions;
using Microsoft.Extensions.Logging.Console;
using Microsoft.Extensions.Options;
using VisionIQ.Api.Logging;

namespace VisionIQ.Api.Tests;

public sealed class CloudJsonConsoleFormatterTests
{
    [Theory]
    [InlineData(LogLevel.Trace, "DEBUG")]
    [InlineData(LogLevel.Debug, "DEBUG")]
    [InlineData(LogLevel.Information, "INFO")]
    [InlineData(LogLevel.Warning, "WARNING")]
    [InlineData(LogLevel.Error, "ERROR")]
    [InlineData(LogLevel.Critical, "CRITICAL")]
    public void Every_line_carries_the_severity_cloud_logging_reads(LogLevel level, string severity)
    {
        var line = Write(level, [new("RunId", "run-1"), new("{OriginalFormat}", "Fix answered {RunId}")]);

        Assert.Equal(severity, (string?)line["severity"]);
    }

    [Fact]
    public void The_fields_add_json_console_wrote_are_kept()
    {
        var line = Write(
            LogLevel.Warning,
            [new("Attempts", 3), new("Retried", true), new("{OriginalFormat}", "Gave up after {Attempts}")],
            new InvalidOperationException("boom"));

        Assert.Equal("Warning", (string?)line["LogLevel"]);
        Assert.Equal(7, (int?)line["EventId"]);
        Assert.Equal("VisionIQ.Test", (string?)line["Category"]);
        Assert.Equal("formatted", (string?)line["Message"]);
        Assert.Equal(3, (int?)line["State"]!["Attempts"]);
        Assert.True((bool?)line["State"]!["Retried"]);
        Assert.Contains("boom", (string?)line["Exception"], StringComparison.Ordinal);
        Assert.NotNull(line["Timestamp"]);
    }

    [Fact]
    public void Scopes_are_written_when_asked_for()
    {
        var scopes = new LoggerExternalScopeProvider();
        using var _ = scopes.Push(new Dictionary<string, object?> { ["TraceId"] = "abc" });

        var line = Write(LogLevel.Information, [new("{OriginalFormat}", "hello")], scopes: scopes);

        Assert.Equal("abc", (string?)line["Scopes"]![0]!["TraceId"]);
    }

    private static JsonNode Write(
        LogLevel level,
        List<KeyValuePair<string, object?>> state,
        Exception? exception = null,
        IExternalScopeProvider? scopes = null)
    {
        using var formatter = new CloudJsonConsoleFormatter(new Fixed(new JsonConsoleFormatterOptions
        {
            IncludeScopes = true,
            UseUtcTimestamp = true,
            TimestampFormat = "O",
        }));
        using var output = new StringWriter();
        var entry = new LogEntry<List<KeyValuePair<string, object?>>>(
            level, "VisionIQ.Test", new EventId(7), state, exception, (_, _) => "formatted");

        formatter.Write(in entry, scopes, output);

        return JsonNode.Parse(output.ToString())!;
    }

    private sealed class Fixed(JsonConsoleFormatterOptions value) : IOptionsMonitor<JsonConsoleFormatterOptions>
    {
        public JsonConsoleFormatterOptions CurrentValue => value;

        public JsonConsoleFormatterOptions Get(string? name) => value;

        public IDisposable? OnChange(Action<JsonConsoleFormatterOptions, string?> listener) => null;
    }
}
