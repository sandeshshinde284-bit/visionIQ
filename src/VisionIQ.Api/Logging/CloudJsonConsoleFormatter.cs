using System.Buffers;
using System.Globalization;
using System.Text;
using System.Text.Json;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Logging.Abstractions;
using Microsoft.Extensions.Logging.Console;
using Microsoft.Extensions.Options;

namespace VisionIQ.Api.Logging;

/// <summary>
/// JSON lines with the fields AddJsonConsole writes (Timestamp, EventId, LogLevel, Category, Message, State,
/// Scopes, Exception) plus "severity". Cloud Logging reads a line's level from "severity" only: without it every
/// .NET line was DEFAULT, and a filter or alert on WARNING or ERROR found nothing (P4). The Python services
/// write the same field (app/logging_config.py).
/// </summary>
public sealed class CloudJsonConsoleFormatter : ConsoleFormatter, IDisposable
{
    public const string FormatterName = "cloud-json";

    private readonly IDisposable? _reload;
    private JsonConsoleFormatterOptions _options;

    public CloudJsonConsoleFormatter(IOptionsMonitor<JsonConsoleFormatterOptions> options)
        : base(FormatterName)
    {
        ArgumentNullException.ThrowIfNull(options);
        _options = options.CurrentValue;
        _reload = options.OnChange(changed => _options = changed);
    }

    /// <summary>The Cloud Logging severity of a .NET log level.</summary>
    public static string Severity(LogLevel level) => level switch
    {
        LogLevel.Trace or LogLevel.Debug => "DEBUG",
        LogLevel.Information => "INFO",
        LogLevel.Warning => "WARNING",
        LogLevel.Error => "ERROR",
        LogLevel.Critical => "CRITICAL",
        _ => "DEFAULT",
    };

    public override void Write<TState>(in LogEntry<TState> logEntry, IExternalScopeProvider? scopeProvider, TextWriter textWriter)
    {
        ArgumentNullException.ThrowIfNull(textWriter);
        var message = logEntry.Formatter?.Invoke(logEntry.State, logEntry.Exception);
        if (logEntry.Exception is null && message is null)
        {
            return;
        }

        var options = _options;
        var buffer = new ArrayBufferWriter<byte>();
        using (var writer = new Utf8JsonWriter(buffer, options.JsonWriterOptions))
        {
            writer.WriteStartObject();
            if (options.TimestampFormat is { } format)
            {
                var now = options.UseUtcTimestamp ? DateTimeOffset.UtcNow : DateTimeOffset.Now;
                writer.WriteString("Timestamp", now.ToString(format, CultureInfo.InvariantCulture));
            }

            writer.WriteString("severity", Severity(logEntry.LogLevel));
            writer.WriteNumber("EventId", logEntry.EventId.Id);
            writer.WriteString("LogLevel", logEntry.LogLevel.ToString());
            writer.WriteString("Category", logEntry.Category);
            writer.WriteString("Message", message);
            if (logEntry.Exception is not null)
            {
                writer.WriteString("Exception", logEntry.Exception.ToString());
            }

            if (logEntry.State is IReadOnlyList<KeyValuePair<string, object?>> state)
            {
                writer.WriteStartObject("State");
                writer.WriteString("Message", logEntry.State.ToString());
                foreach (var (key, value) in state)
                {
                    WriteItem(writer, key, value);
                }

                writer.WriteEndObject();
            }

            if (options.IncludeScopes && scopeProvider is not null)
            {
                writer.WriteStartArray("Scopes");
                scopeProvider.ForEachScope(static (scope, json) => WriteScope(json, scope), writer);
                writer.WriteEndArray();
            }

            writer.WriteEndObject();
        }

        textWriter.Write(Encoding.UTF8.GetString(buffer.WrittenSpan));
        textWriter.Write(Environment.NewLine);
    }

    public void Dispose() => _reload?.Dispose();

    private static void WriteScope(Utf8JsonWriter writer, object? scope)
    {
        if (scope is IEnumerable<KeyValuePair<string, object?>> pairs)
        {
            writer.WriteStartObject();
            writer.WriteString("Message", scope.ToString());
            foreach (var (key, value) in pairs)
            {
                WriteItem(writer, key, value);
            }

            writer.WriteEndObject();
            return;
        }

        writer.WriteStringValue(Convert.ToString(scope, CultureInfo.InvariantCulture));
    }

    private static void WriteItem(Utf8JsonWriter writer, string key, object? value)
    {
        switch (value)
        {
            case null:
                writer.WriteNull(key);
                break;
            case bool flag:
                writer.WriteBoolean(key, flag);
                break;
            case int number:
                writer.WriteNumber(key, number);
                break;
            case long number:
                writer.WriteNumber(key, number);
                break;
            case double number:
                writer.WriteNumber(key, number);
                break;
            case decimal number:
                writer.WriteNumber(key, number);
                break;
            default:
                writer.WriteString(key, Convert.ToString(value, CultureInfo.InvariantCulture));
                break;
        }
    }
}

public static class CloudJsonConsoleLogging
{
    /// <summary>Console logging as JSON lines that carry a Cloud Logging "severity".</summary>
    public static ILoggingBuilder AddCloudJsonConsole(this ILoggingBuilder logging, Action<JsonConsoleFormatterOptions> configure)
    {
        ArgumentNullException.ThrowIfNull(logging);
        logging.AddConsole(options => options.FormatterName = CloudJsonConsoleFormatter.FormatterName);
        logging.AddConsoleFormatter<CloudJsonConsoleFormatter, JsonConsoleFormatterOptions>(configure);
        return logging;
    }
}
