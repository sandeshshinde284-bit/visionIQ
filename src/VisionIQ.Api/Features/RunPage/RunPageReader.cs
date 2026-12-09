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
/// pull request were delivered; <c>knowledge.run_progress</c> says what Intelligence did in between. Once the fix
/// run has its result, the page also gets its outcome (<see cref="Outcome"/>): the same text the pull request
/// shows. No source code and no diff are read here.
/// </summary>
public sealed class PostgresRunPageReader(
    NpgsqlDataSource dataSource, TimeProvider? clock = null, Pickup.PickupPolicy? policy = null) : IRunPageReader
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
        string? pullRequestId = null;
        string? pullRequestReason = null;
        string? targetBranch = null;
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
            "       pr.status, pr.published_at, pr.pull_request_id, pr.reason, pr.created_at, f.target_branch " +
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
                pullRequestId = Text(reader, 19);
                pullRequestReason = Text(reader, 20);
                targetBranch = Text(reader, 22);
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

        JsonObject? outcome = null;
        if (fixRun is { } fixRunId)
        {
            // Only what the page shows: the document also holds every changed file's content, which is never read here.
            await using var command = dataSource.CreateCommand(
                "SELECT jsonb_build_object(" +
                "  'verdict', d -> 'verdict', 'state', d -> 'state', 'reason_codes', d -> 'reason_codes', " +
                "  'limitations', d -> 'limitations', 'base_sha', d -> 'base_sha', 'repository_id', d -> 'repository_id', " +
                "  'ticket', jsonb_build_object('title', d -> 'ticket' -> 'title'), " +
                "  'reproduction', jsonb_build_object(" +
                "    'reproducibility', d -> 'reproduction' -> 'reproducibility', " +
                "    'test', jsonb_build_object('test_id', d -> 'reproduction' -> 'test' -> 'test_id', 'path', d -> 'reproduction' -> 'test' -> 'path'), " +
                "    'evidence', jsonb_build_object('failure_signature', d -> 'reproduction' -> 'evidence' -> 'failure_signature')), " +
                "  'patch', jsonb_build_object(" +
                "    'cause', d -> 'patch' -> 'cause', 'summary', d -> 'patch' -> 'summary', 'branch', d -> 'patch' -> 'branch', " +
                "    'files', (SELECT jsonb_agg(jsonb_build_object('path', f.v -> 'path', 'added_lines', f.v -> 'added_lines', 'removed_lines', f.v -> 'removed_lines')) " +
                "              FROM jsonb_array_elements(CASE WHEN jsonb_typeof(d -> 'patch' -> 'files') = 'array' THEN d -> 'patch' -> 'files' ELSE '[]'::jsonb END) AS f(v))))::text " +
                "FROM (SELECT document AS d FROM knowledge.fix_runs WHERE run_id = $1) r");
            command.Parameters.Add(new NpgsqlParameter { Value = fixRunId });
            try
            {
                if (await command.ExecuteScalarAsync(cancellationToken) is string document &&
                    JsonNode.Parse(document) is JsonObject fix)
                {
                    outcome = Outcome(
                        fix, targetBranch, pullRequest, pullRequestId, pullRequestReason,
                        pullRequest == "published" && pullRequestId is not null ? PullRequestLink(run["project"]?.GetValue<string>(), fix, pullRequestId) : null);
                }
            }
            catch (PostgresException)
            {
                // The page still shows the run's steps; only the outcome is left out.
                outcome = null;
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
            ["outcome"] = outcome,
            ["finished"] = finished,
            ["now"] = Iso(clock.GetUtcNow()),
            ["stages"] = ordered,
        };
    }

    // Lines of the result's limitations that describe the run rather than something a reviewer checks.
    private static readonly string[] NotChecks =
    [
        "Commands ran on the local runner", "No candidate reached this step", "Claude Code read from Azure DevOps",
        "The tests and the fix were written by", "Tests near the change:", "Second-pass review: no blocking findings.",
        "Second-pass review: not made.",
    ];

    // What a reviewer must act on first: items to check, risks, the review's advice, gaps in the test.
    private static readonly string[] CheckOrder =
    [
        "Check before merging:", "Warning:", "Review advice (", "Not covered by the new test",
    ];

    private static int CheckRank(string line)
    {
        var rank = Array.FindIndex(CheckOrder, prefix => line.StartsWith(prefix, StringComparison.Ordinal));
        return rank < 0 ? CheckOrder.Length : rank;
    }

    /// <summary>
    /// What the fix run concluded, as the page shows it: the verdict and its reasons, the cause and the change in
    /// words, the reproduction test, the files changed, what a reviewer must check, and where the change is. The
    /// same text the pull request carries; the page writes it with textContent only.
    /// </summary>
    public static JsonObject Outcome(
        JsonObject fix, string? targetBranch, string? pullRequest, string? pullRequestId, string? pullRequestReason, Uri? pullRequestUrl)
    {
        var patch = fix["patch"] as JsonObject;
        var reproduction = fix["reproduction"] as JsonObject;
        var test = reproduction?["test"] as JsonObject;
        var files = new JsonArray();
        foreach (var file in (patch?["files"] as JsonArray ?? []).OfType<JsonObject>().Take(8))
        {
            files.Add(new JsonObject
            {
                ["path"] = Short(file["path"], 300),
                ["added"] = Number(file["added_lines"]),
                ["removed"] = Number(file["removed_lines"]),
            });
        }

        var checks = new JsonArray();
        foreach (var line in (fix["limitations"] as JsonArray ?? []).Select(item => Short(item, 700)).OfType<string>()
                     .Where(line => !NotChecks.Any(prefix => line.StartsWith(prefix, StringComparison.Ordinal))).Distinct()
                     .OrderBy(CheckRank).Take(10))
        {
            checks.Add(line);
        }

        var reasons = new JsonArray();
        foreach (var code in (fix["reason_codes"] as JsonArray ?? []).Select(item => Short(item, 80)).OfType<string>().Take(10))
        {
            reasons.Add(code);
        }

        var testId = Short(test?["test_id"], 300);
        return new JsonObject
        {
            ["verdict"] = Short(fix["verdict"], 40),
            ["state"] = Short(fix["state"], 40),
            ["reproducibility"] = Short(reproduction?["reproducibility"], 40),
            ["reasons"] = reasons,
            ["title"] = Short((fix["ticket"] as JsonObject)?["title"], 300),
            ["cause"] = Sentences(Short(patch?["cause"], 4000), 700),
            ["change"] = Sentences(Short(patch?["summary"], 4000), 500),
            ["test"] = testId is null ? null : testId[(testId.LastIndexOf(" > ", StringComparison.Ordinal) is var at and >= 0 ? at + 3 : 0)..],
            ["test_file"] = Short(test?["path"], 300)?.Split('/').Last(),
            ["failure"] = Sentences(Short((reproduction?["evidence"] as JsonObject)?["failure_signature"], 4000), 200),
            ["files"] = files,
            ["checks"] = checks,
            ["branch"] = Short(patch?["branch"], 200),
            ["base"] = Short(fix["base_sha"], 64),
            ["target"] = targetBranch,
            ["pull_request"] = pullRequest == "published" ? pullRequestId : null,
            ["pull_request_url"] = pullRequestUrl?.AbsoluteUri,
            ["pull_request_problem"] = pullRequest == "failed" ? pullRequestReason : null,
        };
    }

    /// <summary>The pull request in Azure DevOps, from the pickup policy's organization; null without one.</summary>
    private Uri? PullRequestLink(string? projectId, JsonObject fix, string pullRequestId)
    {
        if (policy?.OrganizationUrl is not { } organization || projectId is null || Short(fix["repository_id"], 200) is not { } repository ||
            !int.TryParse(pullRequestId, NumberStyles.None, CultureInfo.InvariantCulture, out _))
        {
            return null;
        }

        var project = Fixes.FixPullRequestPublisher.ProjectName(policy, projectId);
        return new Uri(organization.AbsoluteUri.TrimEnd('/') + "/" + Uri.EscapeDataString(project) + "/_git/" +
            Uri.EscapeDataString(repository) + "/pullrequest/" + pullRequestId);
    }

    private static int? Number(JsonNode? node) => node is JsonValue value && value.TryGetValue<int>(out var number) ? number : null;

    private static string? Short(JsonNode? node, int limit) =>
        node is JsonValue value && value.TryGetValue<string>(out var text) && text.Length > 0
            ? (text.Length <= limit ? text : text[..limit])
            : null;

    // Whole sentences: text over the limit ends at its last full stop, or with "...".
    private static string? Sentences(string? text, int limit)
    {
        if (text is null)
        {
            return null;
        }

        text = string.Join(' ', text.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries));
        if (text.Length <= limit)
        {
            return text;
        }

        var cut = text[..limit];
        var stop = cut.LastIndexOf(". ", StringComparison.Ordinal);
        return stop > 0 ? cut[..(stop + 1)] : cut.TrimEnd(',', ';', ':', ' ') + "...";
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
