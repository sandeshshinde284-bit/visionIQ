using Microsoft.Extensions.Logging.Abstractions;
using Npgsql;
using VisionIQ.Api.Configuration;
using VisionIQ.Api.Features.Briefs;
using VisionIQ.Api.Features.RunPage;
using static VisionIQ.Api.Tests.PickupTestData;

namespace VisionIQ.Api.Tests;

/// <summary>
/// The status comment on disposable PostgreSQL (after <c>python -m db.manage all</c>): its stage is read from the
/// brief run, the brief's delivery, the fix run that follows and that run's pull request, and the comment is
/// rewritten once per change. Nothing here contacts Azure DevOps: delivery runs in record mode.
/// Needs DB_API_PASSWORD.
/// </summary>
public sealed class StatusCommentDatabaseIntegrationTests
{
    private const string Flag = "VISIONIQ_BRIEF_DB_INTEGRATION";
    private const string Trace = "0af7651916cd43dd8448eb211c80319c";
    private const string Sha = "1e80ea285ec61abbbecec0c03cdf1a6d1a7ec5e8";

    [DatabaseFact(Flag)]
    public async Task One_comment_follows_the_brief_run_and_the_fix_run_after_it()
    {
        await using var api = NpgsqlDataSource.Create(Connection());
        var tenant = "status-test-" + Guid.NewGuid().ToString("N");
        var ticket = Random.Shared.Next(100_000, int.MaxValue).ToString(System.Globalization.CultureInfo.InvariantCulture);
        var (briefRun, fixRun) = (Guid.NewGuid(), Guid.NewGuid());
        var store = new PostgresStatusCommentStore(api);
        var reconciler = new StatusCommentReconciler(
            store, new RecordingStatusCommentPublisher(), RunPageOptions.Disabled, Policy,
            NullLogger<StatusCommentReconciler>.Instance);

        await InsertRunAsync(api, briefRun, tenant, ticket, "brief", "policy-1");
        await reconciler.ReconcileAsync();
        Assert.Equal("started", (await ReadAsync(api, briefRun)).Stage);

        await ExecuteAsync(
            api,
            "INSERT INTO workflow.brief_publications (run_id, result_id, result_state, status, mode, picked_up_at, published_at) " +
            "VALUES ($1, $2, 'PUBLISHED', 'published', 'record', now(), now())",
            briefRun, Guid.NewGuid());
        await reconciler.ReconcileAsync();
        Assert.Equal("brief_posted", (await ReadAsync(api, briefRun)).Stage);

        // The fix run is a run of its own: same ticket revision, the brief's policy revision plus ".fix".
        await InsertRunAsync(api, fixRun, tenant, ticket, "deep", "policy-1.fix");
        await reconciler.ReconcileAsync();
        Assert.Equal("fix_running", (await ReadAsync(api, briefRun)).Stage);

        await ExecuteAsync(
            api,
            "INSERT INTO workflow.fix_pull_requests (run_id, result_id, result_state, status, mode, pull_request_id, " +
            "verified_head_sha, published_at) VALUES ($1, $2, 'PARTIAL', 'published', 'record', '38805', '" + Sha + "', now())",
            fixRun, Guid.NewGuid());
        await reconciler.ReconcileAsync();
        var final = await ReadAsync(api, briefRun);
        Assert.Equal(("pull_request:38805", "record", "recorded", 0), (final.Stage, final.Mode, final.CommentId, final.Attempts));
        Assert.Contains("Draft pull request 38805 is ready", final.Body, StringComparison.Ordinal);
        Assert.Contains(StatusCommentRenderer.Marker("payments-core", ticket, briefRun), final.Body, StringComparison.Ordinal);

        // Nothing changed: the comment is not written again, and the fix run has no comment of its own.
        var before = final.UpdatedAt;
        await reconciler.ReconcileAsync();
        Assert.Equal(before, (await ReadAsync(api, briefRun)).UpdatedAt);
        Assert.Equal(0L, await CountAsync(api, fixRun));
    }

    [DatabaseFact(Flag)]
    public async Task A_comment_held_by_one_worker_is_not_given_to_another()
    {
        await using var api = NpgsqlDataSource.Create(Connection());
        var run = Guid.NewGuid();
        await InsertRunAsync(
            api, run, "status-test-" + Guid.NewGuid().ToString("N"),
            Random.Shared.Next(100_000, int.MaxValue).ToString(System.Globalization.CultureInfo.InvariantCulture), "brief", "policy-1");
        var store = new PostgresStatusCommentStore(api);

        Assert.Equal(1, await store.ClaimAsync(run, TimeSpan.FromMinutes(2), null, default));
        Assert.Null(await store.ClaimAsync(run, TimeSpan.FromMinutes(2), null, default));

        // A failed write is retried after its delay, and counts as a further attempt.
        await store.DeferAsync(run, TimeSpan.Zero, "ado_http_503", default);
        Assert.Equal(2, await store.ClaimAsync(run, TimeSpan.FromMinutes(2), null, default));

        // Once a stage is written, a worker still holding the older reading does not get the comment.
        await store.MarkPublishedAsync(run, BriefPublishMode.Record, "recorded", "brief_posted", "<p>x</p>", default);
        Assert.Null(await store.ClaimAsync(run, TimeSpan.FromMinutes(2), "started", default));
        Assert.Equal(1, await store.ClaimAsync(run, TimeSpan.FromMinutes(2), "brief_posted", default));
    }

    private static async Task InsertRunAsync(NpgsqlDataSource api, Guid runId, string tenant, string ticket, string mode, string policyRevision)
    {
        await using var command = api.CreateCommand(
            "INSERT INTO workflow.analysis_runs (run_id, tenant_id, project_id, ticket_id, ticket_revision, repository_id, " +
            "base_commit_sha, analysis_mode, trace_id, trigger_source, ticket_kind, policy_revision) " +
            "VALUES ($1, $2, 'payments-core', $3, 7, 'payments-api', '" + Sha + "', $4, '" + Trace + "', 'ado_webhook', 'defect', $5)");
        command.Parameters.Add(new NpgsqlParameter { Value = runId });
        command.Parameters.Add(new NpgsqlParameter { Value = tenant });
        command.Parameters.Add(new NpgsqlParameter { Value = ticket });
        command.Parameters.Add(new NpgsqlParameter { Value = mode });
        command.Parameters.Add(new NpgsqlParameter { Value = policyRevision });
        await command.ExecuteNonQueryAsync();
    }

    private static async Task ExecuteAsync(NpgsqlDataSource api, string sql, Guid first, Guid second)
    {
        await using var command = api.CreateCommand(sql);
        command.Parameters.Add(new NpgsqlParameter { Value = first });
        command.Parameters.Add(new NpgsqlParameter { Value = second });
        await command.ExecuteNonQueryAsync();
    }

    private static async Task<(string Stage, string Mode, string CommentId, int Attempts, string Body, DateTime UpdatedAt)> ReadAsync(
        NpgsqlDataSource api, Guid runId)
    {
        await using var command = api.CreateCommand(
            "SELECT published_stage, mode, comment_id, attempt_count, comment_body, updated_at " +
            "FROM workflow.status_comments WHERE run_id = $1");
        command.Parameters.Add(new NpgsqlParameter { Value = runId });
        await using var reader = await command.ExecuteReaderAsync();
        Assert.True(await reader.ReadAsync());
        return (reader.GetString(0), reader.GetString(1), reader.GetString(2), reader.GetInt32(3), reader.GetString(4), reader.GetDateTime(5));
    }

    private static async Task<long> CountAsync(NpgsqlDataSource api, Guid runId)
    {
        await using var command = api.CreateCommand("SELECT count(*) FROM workflow.status_comments WHERE run_id = $1");
        command.Parameters.Add(new NpgsqlParameter { Value = runId });
        return (long)(await command.ExecuteScalarAsync())!;
    }

    private static string Connection()
    {
        var password = Environment.GetEnvironmentVariable("DB_API_PASSWORD");
        Assert.False(string.IsNullOrWhiteSpace(password), "DB_API_PASSWORD is required for this test");
        return new DatabaseOptions(
            Environment.GetEnvironmentVariable("DB_HOST") ?? "127.0.0.1",
            int.TryParse(Environment.GetEnvironmentVariable("DB_PORT"), out var port) ? port : 5432,
            Environment.GetEnvironmentVariable("DB_NAME") ?? "visioniq",
            Environment.GetEnvironmentVariable("DB_API_USER") ?? "visioniq_api",
            password!,
            "disable").CreateConnectionStringBuilder().ConnectionString;
    }
}
