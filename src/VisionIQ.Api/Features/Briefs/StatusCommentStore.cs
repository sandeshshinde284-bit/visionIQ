using Npgsql;
using NpgsqlTypes;

namespace VisionIQ.Api.Features.Briefs;

/// <summary>What the status comment worker needs from the database.</summary>
public interface IStatusCommentStore
{
    /// <summary>Recent pickups whose status comment is free to be worked on (not leased, not deferred).</summary>
    Task<IReadOnlyList<StatusSnapshot>> ReadAsync(TimeSpan window, int limit, CancellationToken cancellationToken);

    /// <summary>
    /// Takes the pickup's comment for <paramref name="lease"/>. Null when another worker holds it, or has written
    /// it since <paramref name="publishedStage"/> was read: a stale reading must never overwrite a newer stage.
    /// </summary>
    Task<int?> ClaimAsync(Guid runId, TimeSpan lease, string? publishedStage, CancellationToken cancellationToken);

    Task MarkPublishedAsync(
        Guid runId, BriefPublishMode mode, string commentId, string stage, string? commentBody,
        CancellationToken cancellationToken);

    /// <summary>Leaves the comment alone for <paramref name="delay"/> after a failure.</summary>
    Task DeferAsync(Guid runId, TimeSpan delay, string reason, CancellationToken cancellationToken);
}

/// <summary>
/// The status comments in <c>workflow.status_comments</c>, one row per brief run. Nothing is queued: the stage a
/// comment should show is read from the tables that already record it (the runs, the brief's delivery, the pull
/// request), so a stage can never be lost between two writes.
/// </summary>
public sealed class PostgresStatusCommentStore(NpgsqlDataSource dataSource) : IStatusCommentStore
{
    public async Task<IReadOnlyList<StatusSnapshot>> ReadAsync(TimeSpan window, int limit, CancellationToken cancellationToken)
    {
        // The fix run is a run of its own, started when the brief was answered: same ticket revision, and the
        // brief's policy revision plus ".fix" (FixRunStarter.FixPolicyRevision, which keeps 64 characters).
        await using var command = dataSource.CreateCommand(
            "SELECT b.run_id, b.tenant_id, b.project_id, b.ticket_id, b.ticket_kind, bp.status, " +
            "       f.run_id, f.status, pr.status, pr.pull_request_id, s.comment_id, s.published_stage, " +
            // The defect is reproduced when the run's own progress says its test failed for the right reason.
            "       f.run_id IS NOT NULL AND EXISTS (SELECT 1 FROM knowledge.run_progress g " +
            "         WHERE g.run_id = f.run_id AND g.stage = 'test_checked' AND g.status = 'done'), " +
            "       b.status, " +
            // Items to check in the fix's draft (report.ATTENTION in Intelligence).
            "       (SELECT count(*)::int FROM knowledge.fix_runs fr, jsonb_array_elements_text(fr.document -> 'limitations') l " +
            "         WHERE fr.run_id = f.run_id AND l LIKE 'Check before merging:%') " +
            "FROM workflow.analysis_runs b " +
            "LEFT JOIN workflow.brief_publications bp ON bp.run_id = b.run_id " +
            "LEFT JOIN workflow.analysis_runs f " +
            "  ON f.tenant_id = b.tenant_id AND f.project_id = b.project_id AND f.ticket_id = b.ticket_id " +
            " AND f.ticket_revision = b.ticket_revision AND f.analysis_mode = 'deep' " +
            " AND f.policy_revision = left(b.policy_revision, 60) || '.fix' " +
            "LEFT JOIN workflow.fix_pull_requests pr ON pr.run_id = f.run_id " +
            "LEFT JOIN workflow.status_comments s ON s.run_id = b.run_id " +
            "WHERE b.analysis_mode = 'brief' AND b.requested_at > now() - $1 " +
            "  AND (s.run_id IS NULL OR s.available_at <= now()) " +
            "ORDER BY b.requested_at LIMIT $2");
        command.Parameters.Add(new NpgsqlParameter { Value = window });
        command.Parameters.Add(new NpgsqlParameter { Value = limit });
        var snapshots = new List<StatusSnapshot>();
        await using var reader = await command.ExecuteReaderAsync(cancellationToken);
        while (await reader.ReadAsync(cancellationToken))
        {
            snapshots.Add(new StatusSnapshot(
                reader.GetGuid(0),
                reader.GetString(1),
                reader.GetString(2),
                reader.GetString(3),
                Text(reader, 4),
                Text(reader, 5),
                reader.IsDBNull(6) ? null : reader.GetGuid(6),
                Text(reader, 7),
                Text(reader, 8),
                Text(reader, 9),
                Text(reader, 10),
                Text(reader, 11),
                reader.GetBoolean(12),
                Text(reader, 13),
                reader.GetInt32(14)));
        }

        return snapshots;
    }

    public async Task<int?> ClaimAsync(Guid runId, TimeSpan lease, string? publishedStage, CancellationToken cancellationToken)
    {
        await using var command = dataSource.CreateCommand(
            "INSERT INTO workflow.status_comments AS s (run_id, available_at, attempt_count) " +
            "VALUES ($1, now() + $2, 1) " +
            "ON CONFLICT (run_id) DO UPDATE " +
            "SET available_at = now() + $2, attempt_count = s.attempt_count + 1, updated_at = now() " +
            "WHERE s.available_at <= now() AND s.published_stage IS NOT DISTINCT FROM $3 " +
            "RETURNING s.attempt_count");
        command.Parameters.Add(new NpgsqlParameter { Value = runId });
        command.Parameters.Add(new NpgsqlParameter { Value = lease });
        command.Parameters.Add(new NpgsqlParameter { Value = (object?)publishedStage ?? DBNull.Value, NpgsqlDbType = NpgsqlDbType.Text });
        return await command.ExecuteScalarAsync(cancellationToken) is int attempt ? attempt : null;
    }

    public async Task MarkPublishedAsync(
        Guid runId, BriefPublishMode mode, string commentId, string stage, string? commentBody,
        CancellationToken cancellationToken)
    {
        await using var command = dataSource.CreateCommand(
            "UPDATE workflow.status_comments SET mode = $2, comment_id = $3, published_stage = $4, comment_body = $5, " +
            "reason = NULL, attempt_count = 0, available_at = now(), updated_at = now() WHERE run_id = $1");
        command.Parameters.Add(new NpgsqlParameter { Value = runId });
        command.Parameters.Add(new NpgsqlParameter { Value = mode == BriefPublishMode.Ado ? "ado" : "record" });
        command.Parameters.Add(new NpgsqlParameter { Value = commentId });
        command.Parameters.Add(new NpgsqlParameter { Value = stage });
        command.Parameters.Add(new NpgsqlParameter { Value = (object?)commentBody ?? DBNull.Value, NpgsqlDbType = NpgsqlDbType.Text });
        await command.ExecuteNonQueryAsync(cancellationToken);
    }

    public async Task DeferAsync(Guid runId, TimeSpan delay, string reason, CancellationToken cancellationToken)
    {
        await using var command = dataSource.CreateCommand(
            "UPDATE workflow.status_comments SET available_at = now() + $2, reason = $3, updated_at = now() WHERE run_id = $1");
        command.Parameters.Add(new NpgsqlParameter { Value = runId });
        command.Parameters.Add(new NpgsqlParameter { Value = delay });
        command.Parameters.Add(new NpgsqlParameter { Value = reason });
        await command.ExecuteNonQueryAsync(cancellationToken);
    }

    private static string? Text(NpgsqlDataReader reader, int column) => reader.IsDBNull(column) ? null : reader.GetString(column);
}
