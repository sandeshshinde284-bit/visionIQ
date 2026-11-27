using System.Collections.Concurrent;
using System.Globalization;
using System.Text.Json.Nodes;
using Npgsql;

namespace VisionIQ.Api.Features.RunPage;

/// <summary>What the run page needs to know about a run before it shows anything.</summary>
public sealed record RunPageHeader(Guid RunId, string TenantId, DateTimeOffset RequestedAt);

/// <summary>Reads what a run page shows.</summary>
public interface IRunPageReader
{
    /// <summary>The run a page is keyed on: the brief run a pickup created. Null for any other id.</summary>
    Task<RunPageHeader?> FindAsync(Guid runId, CancellationToken cancellationToken);

    /// <summary>The journey of the ticket as JSON: the run, its stages in order, and where it stands.</summary>
    Task<string> ReadAsync(Guid runId, CancellationToken cancellationToken);
}

/// <summary>
/// The journey of one picked-up ticket, for the run page. It is two runs (the brief run, then the fix run that
/// follows it) and it is put together from what is already recorded: the API's own tables say when the ticket
/// was picked up, when the request and the results crossed between the services, and when the comment and the
/// pull request were delivered; <c>knowledge.run_progress</c> says what Intelligence did in between. Ids, times,
/// counts, file names and outcomes only: no ticket text, no source code and no diff are read here.
/// </summary>
public sealed class PostgresRunPageReader(NpgsqlDataSource dataSource, TimeProvider? clock = null) : IRunPageReader
{
    // Many viewers of one run cost one read: the page asks every few seconds.
    private static readonly TimeSpan CacheFor = TimeSpan.FromSeconds(2);
    private readonly ConcurrentDictionary<Guid, (DateTimeOffset At, string Json)> cache = new();
    private readonly TimeProvider clock = clock ?? TimeProvider.System;

    public async Task<RunPageHeader?> FindAsync(Guid runId, CancellationToken cancellationToken)
    {
        await using var command = dataSource.CreateCommand(
            "SELECT tenant_id, requested_at FROM workflow.analysis_runs WHERE run_id = $1 AND analysis_mode = 'brief'");
        command.Parameters.Add(new NpgsqlParameter { Value = runId });
        await using var reader = await command.ExecuteReaderAsync(cancellationToken);
        return await reader.ReadAsync(cancellationToken)
            ? new RunPageHeader(runId, reader.GetString(0), reader.GetFieldValue<DateTimeOffset>(1))
            : null;
    }

    public async Task<string> ReadAsync(Guid runId, CancellationToken cancellationToken)
    {
        var now = clock.GetUtcNow();
        if (cache.TryGetValue(runId, out var kept) && now - kept.At < CacheFor)
        {
            return kept.Json;
        }

        var json = (await BuildAsync(runId, cancellationToken)).ToJsonString();
        cache[runId] = (now, json);
        foreach (var stale in cache.Where(entry => now - entry.Value.At > TimeSpan.FromMinutes(1)).Select(entry => entry.Key).ToList())
        {
            cache.TryRemove(stale, out _);
        }

        return json;
    }

    private async Task<JsonObject> BuildAsync(Guid runId, CancellationToken cancellationToken)
    {
        var stages = new List<(DateTimeOffset At, int Order, JsonObject Row)>();
        Guid? fixRun = null;
        string? briefDelivery = null;
        string? pullRequest = null;
        string? fixRunStatus = null;
        string briefRunStatus;
        var run = new JsonObject();
        await using (var command = dataSource.CreateCommand(
            // The fix run is a run of its own, created when the brief was answered (FixRunStarter).
            "SELECT b.project_id, b.ticket_id, b.ticket_kind, b.requested_at, b.status, b.completed_at, b.trigger_source, " +
            "       (SELECT min(p.received_at) FROM workflow.ticket_pickups p WHERE p.run_id = b.run_id), " +
            "       (SELECT min(o.published_at) FROM workflow.event_outbox o " +
            "         WHERE o.event_type = 'analysis.requested' AND o.payload ->> 'run_id' = b.run_id::text), " +
            "       bp.status, bp.published_at, bp.time_to_brief_ms, " +
            "       f.run_id, f.requested_at, f.status, f.completed_at, " +
            "       (SELECT min(o.published_at) FROM workflow.event_outbox o " +
            "         WHERE o.event_type = 'analysis.requested' AND o.payload ->> 'run_id' = f.run_id::text), " +
            "       pr.status, pr.published_at, pr.pull_request_id, pr.reason, pr.created_at " +
            "FROM workflow.analysis_runs b " +
            "LEFT JOIN workflow.brief_publications bp ON bp.run_id = b.run_id " +
            "LEFT JOIN workflow.analysis_runs f " +
            "  ON f.tenant_id = b.tenant_id AND f.project_id = b.project_id AND f.ticket_id = b.ticket_id " +
            " AND f.ticket_revision = b.ticket_revision AND f.analysis_mode = 'deep' " +
            " AND f.policy_revision = left(b.policy_revision, 60) || '.fix' " +
            "LEFT JOIN workflow.fix_pull_requests pr ON pr.run_id = f.run_id " +
            "WHERE b.run_id = $1 AND b.analysis_mode = 'brief'"))
        {
            command.Parameters.Add(new NpgsqlParameter { Value = runId });
            await using var reader = await command.ExecuteReaderAsync(cancellationToken);
            if (!await reader.ReadAsync(cancellationToken))
            {
                return new JsonObject { ["stages"] = new JsonArray(), ["finished"] = true };
            }

            run["project"] = reader.GetString(0);
            run["ticket"] = reader.GetString(1);
            run["kind"] = Text(reader, 2);
            var requested = reader.GetFieldValue<DateTimeOffset>(3);
            run["requested_at"] = Iso(requested);
            briefRunStatus = reader.GetString(4);

            Add(stages, Time(reader, 7) ?? requested, 0, "picked_up", "api", "brief", new JsonObject { ["trigger"] = Text(reader, 6) });
            if (Time(reader, 8) is { } sent)
            {
                Add(stages, sent, 1, "request_sent", "pubsub", "brief");
            }

            if (Time(reader, 5) is { } briefDone)
            {
                Add(stages, briefDone, 2, "result_received", "pubsub", "brief");
            }

            briefDelivery = Text(reader, 9);
            if (Time(reader, 10) is { } posted)
            {
                Add(stages, posted, 3, "brief_comment_posted", "api", "brief", new JsonObject
                {
                    ["time_to_brief_ms"] = reader.IsDBNull(11) ? null : reader.GetInt64(11),
                });
            }

            if (!reader.IsDBNull(12))
            {
                fixRun = reader.GetGuid(12);
                fixRunStatus = reader.GetString(14);
                if (Time(reader, 16) is { } fixSent)
                {
                    Add(stages, fixSent, 1, "request_sent", "pubsub", "fix");
                }

                if (Time(reader, 15) is { } fixDone)
                {
                    Add(stages, fixDone, 2, "result_received", "pubsub", "fix");
                }

                pullRequest = Text(reader, 17);
                if (pullRequest == "published" && Time(reader, 18) is { } opened)
                {
                    Add(stages, opened, 3, "pull_request_opened", "api", "fix", new JsonObject { ["pull_request"] = Text(reader, 19) });
                }
                else if (pullRequest is "skipped" or "failed" && Time(reader, 21) is { } decided)
                {
                    Add(stages, decided, 3, "no_pull_request", "api", "fix", new JsonObject { ["reason"] = Text(reader, 20) }, "failed");
                }
            }
        }

        await using (var command = dataSource.CreateCommand(
            "SELECT run_id, attempt, seq, stage, component, status, at, payload::text " +
            "FROM knowledge.run_progress WHERE run_id = $1 OR run_id = $2 ORDER BY at, attempt, seq"))
        {
            command.Parameters.Add(new NpgsqlParameter { Value = runId });
            command.Parameters.Add(new NpgsqlParameter { Value = (object?)fixRun ?? DBNull.Value, NpgsqlDbType = NpgsqlTypes.NpgsqlDbType.Uuid });
            await using var reader = await command.ExecuteReaderAsync(cancellationToken);
            while (await reader.ReadAsync(cancellationToken))
            {
                var facts = JsonNode.Parse(reader.GetString(7)) as JsonObject ?? [];
                var row = new JsonObject
                {
                    ["run"] = reader.GetGuid(0) == runId ? "brief" : "fix",
                    ["attempt"] = reader.GetInt32(1),
                    ["seq"] = reader.GetInt32(2),
                    ["stage"] = reader.GetString(3),
                    ["component"] = reader.GetString(4),
                    ["status"] = reader.GetString(5),
                    ["at"] = Iso(reader.GetFieldValue<DateTimeOffset>(6)),
                    ["facts"] = facts,
                };
                // After the API's own stage of the same instant: the request is sent before it is worked on.
                stages.Add((reader.GetFieldValue<DateTimeOffset>(6), 10 + reader.GetInt32(2), row));
            }
        }

        // Finished: the brief is answered and delivered, and the fix run, when there is one, has its outcome.
        var finished = briefRunStatus == "completed" &&
            (fixRun is null
                ? briefDelivery is "published" or "failed" or null
                : fixRunStatus == "completed" && pullRequest is "published" or "skipped" or "failed" or null);
        var ordered = new JsonArray();
        foreach (var (_, _, row) in stages.OrderBy(s => s.At).ThenBy(s => s.Order))
        {
            ordered.Add(row);
        }

        return new JsonObject
        {
            ["run"] = run,
            ["has_fix_run"] = fixRun is not null,
            ["finished"] = finished,
            ["now"] = Iso(clock.GetUtcNow()),
            ["stages"] = ordered,
        };
    }

    private static void Add(
        List<(DateTimeOffset, int, JsonObject)> stages, DateTimeOffset at, int order, string stage, string component, string run,
        JsonObject? facts = null, string status = "done") =>
        stages.Add((at, order, new JsonObject
        {
            ["run"] = run,
            ["attempt"] = 1,
            ["seq"] = 0,
            ["stage"] = stage,
            ["component"] = component,
            ["status"] = status,
            ["at"] = Iso(at),
            ["facts"] = facts ?? [],
        }));

    private static string Iso(DateTimeOffset at) => at.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ", CultureInfo.InvariantCulture);

    private static string? Text(NpgsqlDataReader reader, int column) => reader.IsDBNull(column) ? null : reader.GetString(column);

    private static DateTimeOffset? Time(NpgsqlDataReader reader, int column) =>
        reader.IsDBNull(column) ? null : reader.GetFieldValue<DateTimeOffset>(column);
}
