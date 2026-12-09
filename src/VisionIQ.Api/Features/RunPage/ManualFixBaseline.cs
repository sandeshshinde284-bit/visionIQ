using System.Collections.Concurrent;
using System.Globalization;
using System.Text.Json;
using System.Text.Json.Nodes;
using VisionIQ.Ingestor.Ado;

namespace VisionIQ.Api.Features.RunPage;

/// <summary>How long a project's bugs took by hand: the run page's "VisionIQ vs manual" card.</summary>
public interface IManualFixBaseline
{
    /// <summary>The baseline for the ticket's project (its area path when it has enough bugs); null when unknown.</summary>
    Task<JsonObject?> ReadAsync(string project, string ticket, CancellationToken cancellationToken);
}

/// <summary>
/// A measured baseline from RUN_PAGE_MANUAL_BASELINE, e.g.
/// <c>pr_hours:70;pr_bugs:70;resolved_hours:96.7;resolved_bugs:89;measured:2026-09-02..2026-12-01</c>:
/// median hours from Active to the first pull request and to Resolved, how many bugs each, and when.
/// </summary>
public sealed class StaticManualFixBaseline(JsonObject baseline) : IManualFixBaseline
{
    public Task<JsonObject?> ReadAsync(string project, string ticket, CancellationToken cancellationToken) =>
        Task.FromResult<JsonObject?>(baseline.DeepClone() as JsonObject);

    /// <summary>The baseline the setting describes; null when it lacks the medians or a value is not a number.</summary>
    public static JsonObject? Parse(string? setting)
    {
        if (string.IsNullOrWhiteSpace(setting))
        {
            return null;
        }

        var values = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (var part in setting.Split(';', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries))
        {
            var pair = part.Split(':', 2, StringSplitOptions.TrimEntries);
            if (pair.Length == 2)
            {
                values[pair[0]] = pair[1];
            }
        }

        static double? Number(Dictionary<string, string> values, string key) =>
            values.TryGetValue(key, out var text) && double.TryParse(text, NumberStyles.Float, CultureInfo.InvariantCulture, out var n) && n >= 0
                ? n
                : null;

        var resolved = Number(values, "resolved_hours");
        var pr = Number(values, "pr_hours");
        if (resolved is null && pr is null)
        {
            return null;
        }

        return new JsonObject
        {
            ["scope"] = "static",
            ["measured"] = values.TryGetValue("measured", out var measured) ? measured : null,
            ["median_ms"] = resolved is { } r ? (long)(r * 3_600_000) : null,
            ["bugs"] = Number(values, "resolved_bugs") is { } rb ? (int)rb : null,
            ["pr_median_ms"] = pr is { } p ? (long)(p * 3_600_000) : null,
            ["pr_bugs"] = Number(values, "pr_bugs") is { } pb ? (int)pb : null,
        };
    }
}

/// <summary>No Azure DevOps access configured: no baseline.</summary>
public sealed class NoManualFixBaseline : IManualFixBaseline
{
    public Task<JsonObject?> ReadAsync(string project, string ticket, CancellationToken cancellationToken) =>
        Task.FromResult<JsonObject?>(null);
}

/// <summary>
/// Bugs of the project resolved in the last <see cref="Days"/> days, from Activated Date to Resolved Date, as
/// Azure DevOps records them. The ticket's area path is used when it has at least <see cref="MinAreaBugs"/> such
/// bugs, else the whole project. Kept for a day per project and area.
/// </summary>
public sealed partial class AdoManualFixBaseline(
    AdoClient client, TimeProvider clock, Pickup.PickupPolicy? policy, ILogger<AdoManualFixBaseline> logger) : IManualFixBaseline
{
    public const int Days = 90;
    public const int MinAreaBugs = 10;
    public const int MaxBugs = 500;
    private const int BatchSize = 200;
    private const string Activated = "Microsoft.VSTS.Common.ActivatedDate";
    private const string Resolved = "Microsoft.VSTS.Common.ResolvedDate";
    private static readonly TimeSpan KeepFor = TimeSpan.FromHours(24);
    private readonly ConcurrentDictionary<string, (DateTimeOffset At, JsonObject? Value)> cache = new(StringComparer.Ordinal);

    public async Task<JsonObject?> ReadAsync(string project, string ticket, CancellationToken cancellationToken)
    {
        try
        {
            var area = int.TryParse(ticket, NumberStyles.None, CultureInfo.InvariantCulture, out var id)
                ? await AreaAsync(project, id, cancellationToken)
                : null;
            var key = project + "|" + area;
            if (cache.TryGetValue(key, out var kept) && clock.GetUtcNow() - kept.At < KeepFor)
            {
                return kept.Value?.DeepClone() as JsonObject;
            }

            var types = policy?.Projects.FirstOrDefault(p =>
                    string.Equals(p.Project, project, StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(p.ProjectId, project, StringComparison.OrdinalIgnoreCase))?.DefectTypes is { Count: > 0 } named
                ? named
                : ["Bug"];
            var since = clock.GetUtcNow().AddDays(-Days);
            JsonObject? value = null;
            if (area is not null)
            {
                var spans = await SpansAsync(project, types, since, area, cancellationToken);
                value = spans.Count >= MinAreaBugs ? Summarise(spans, "area", area) : null;
            }

            value ??= Summarise(await SpansAsync(project, types, since, null, cancellationToken), "project", null);
            cache[key] = (clock.GetUtcNow(), value);
            return value?.DeepClone() as JsonObject;
        }
        catch (Exception error) when (error is not OperationCanceledException)
        {
            LogNotRead(logger, project, error.GetType().Name);
            return null;
        }
    }

    /// <summary>
    /// A measured baseline when RUN_PAGE_MANUAL_BASELINE is set; else the live reader when ADO_ORG_URL and
    /// ADO_READ_PAT are set; otherwise no baseline.
    /// </summary>
    public static IManualFixBaseline Create(IConfiguration configuration, IServiceProvider services, Pickup.PickupPolicy? policy)
    {
        if (StaticManualFixBaseline.Parse(configuration["RUN_PAGE_MANUAL_BASELINE"]) is { } measured)
        {
            return new StaticManualFixBaseline(measured);
        }

        if (!Uri.TryCreate(configuration["ADO_ORG_URL"], UriKind.Absolute, out var organization) ||
            organization.Scheme != Uri.UriSchemeHttps || string.IsNullOrWhiteSpace(configuration["ADO_READ_PAT"]))
        {
            return new NoManualFixBaseline();
        }

        var options = new AdoOptions
        {
            OrganizationUrl = organization,
            Projects = policy?.Projects.Select(p => p.Project).ToList() ?? [],
            PersonalAccessToken = configuration["ADO_READ_PAT"]!,
        };
        return new AdoManualFixBaseline(
            new AdoClient(new HttpClient { Timeout = TimeSpan.FromSeconds(30) }, options),
            services.GetRequiredService<TimeProvider>(),
            policy,
            services.GetRequiredService<ILogger<AdoManualFixBaseline>>());
    }

    /// <summary>WIQL for the project's bugs resolved since the given day, within an area path when one is given.</summary>
    public static string BuildWiql(IReadOnlyCollection<string> types, DateTimeOffset since, string? area) =>
        "SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project" +
        " AND [System.WorkItemType] IN (" + string.Join(", ", types.Select(Quote)) + ")" +
        " AND [" + Resolved + "] >= " + Quote(since.UtcDateTime.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture)) +
        (area is null ? string.Empty : " AND [System.AreaPath] UNDER " + Quote(area)) +
        " ORDER BY [" + Resolved + "] DESC";

    /// <summary>Median and mean of the times, with how many bugs and where from; null when there are none.</summary>
    public static JsonObject? Summarise(IReadOnlyList<TimeSpan> spans, string scope, string? area)
    {
        if (spans.Count == 0)
        {
            return null;
        }

        var sorted = spans.Select(span => span.TotalMilliseconds).Order().ToList();
        var middle = sorted.Count / 2;
        var median = sorted.Count % 2 == 1 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
        return new JsonObject
        {
            ["scope"] = scope,
            ["area"] = area,
            ["days"] = Days,
            ["bugs"] = sorted.Count,
            ["median_ms"] = (long)median,
            ["mean_ms"] = (long)sorted.Average(),
        };
    }

    private async Task<string?> AreaAsync(string project, int id, CancellationToken cancellationToken)
    {
        var uri = client.BuildUri(project, "_apis/wit/workitems/" + id.ToString(CultureInfo.InvariantCulture), [new("fields", "System.AreaPath")]);
        using var response = await client.GetAsync(uri, cancellationToken);
        return response.Root.TryGetProperty("fields", out var fields) && fields.TryGetProperty("System.AreaPath", out var path) &&
            path.ValueKind == JsonValueKind.String
            ? path.GetString()
            : null;
    }

    private async Task<List<TimeSpan>> SpansAsync(
        string project, IReadOnlyCollection<string> types, DateTimeOffset since, string? area, CancellationToken cancellationToken)
    {
        var query = client.BuildUri(project, "_apis/wit/wiql", [new("$top", MaxBugs.ToString(CultureInfo.InvariantCulture))]);
        List<int> ids;
        using (var response = await client.PostJsonAsync(query, new { query = BuildWiql(types, since, area) }, cancellationToken))
        {
            ids = response.Root.TryGetProperty("workItems", out var items) && items.ValueKind == JsonValueKind.Array
                ? [.. items.EnumerateArray().Select(item => item.TryGetProperty("id", out var value) && value.TryGetInt32(out var n) ? n : 0).Where(n => n > 0)]
                : [];
        }

        var spans = new List<TimeSpan>();
        foreach (var batch in ids.Chunk(BatchSize))
        {
            var uri = client.BuildUri(project, "_apis/wit/workitemsbatch");
            using var response = await client.PostJsonAsync(uri, new { ids = batch, fields = new[] { Activated, Resolved } }, cancellationToken);
            if (!response.Root.TryGetProperty("value", out var values) || values.ValueKind != JsonValueKind.Array)
            {
                continue;
            }

            foreach (var item in values.EnumerateArray())
            {
                if (item.TryGetProperty("fields", out var fields) && Date(fields, Activated) is { } start &&
                    Date(fields, Resolved) is { } end && end > start)
                {
                    spans.Add(end - start);
                }
            }
        }

        return spans;
    }

    private static DateTimeOffset? Date(JsonElement fields, string name) =>
        fields.TryGetProperty(name, out var value) && value.ValueKind == JsonValueKind.String &&
        DateTimeOffset.TryParse(value.GetString(), CultureInfo.InvariantCulture, DateTimeStyles.AssumeUniversal, out var at)
            ? at
            : null;

    [LoggerMessage(Level = LogLevel.Warning, Message = "Manual fix-time baseline for {Project} not read: {Error}")]
    private static partial void LogNotRead(ILogger logger, string project, string error);

    private static string Quote(string value) => "'" + value.Replace("'", "''", StringComparison.Ordinal) + "'";
}
