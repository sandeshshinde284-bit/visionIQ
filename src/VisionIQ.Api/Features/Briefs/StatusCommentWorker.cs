using System.Globalization;
using VisionIQ.Api.Features.Pickup;
using VisionIQ.Api.Features.RunPage;

namespace VisionIQ.Api.Features.Briefs;

/// <summary>
/// Keeps one status comment per picked-up ticket in step with what VisionIQ is doing: started, brief posted,
/// working on a fix, pull request opened or not. The people on the ticket see that something is happening from
/// the moment of pickup, and where to follow it. It compares the stage the workflow tables show with the stage the
/// comment shows and rewrites the comment only when they differ, so a run causes a handful of updates at most.
/// </summary>
public sealed class StatusCommentReconciler(
    IStatusCommentStore store, IStatusCommentPublisher comments, RunPageOptions runPage, PickupPolicy? policy,
    ILogger<StatusCommentReconciler> logger)
{
    public const int MaxAttempts = 8;

    /// <summary>A pickup older than this is left as it is: its comment already shows how it ended.</summary>
    public static readonly TimeSpan Window = TimeSpan.FromHours(24);

    private static readonly TimeSpan Lease = TimeSpan.FromMinutes(2);

    // After a failure that a retry cannot mend (no permission, ticket gone) or too many attempts.
    private static readonly TimeSpan GiveUpFor = TimeSpan.FromHours(6);

    /// <summary>Brings every comment that is behind up to date; returns how many were written.</summary>
    public async Task<int> ReconcileAsync(int limit = 500, CancellationToken cancellationToken = default)
    {
        var written = 0;
        foreach (var snapshot in await store.ReadAsync(Window, limit, cancellationToken))
        {
            var stage = StatusStage.From(snapshot);
            if (string.Equals(stage.Key, snapshot.PublishedStage, StringComparison.Ordinal))
            {
                continue;
            }

            if (await store.ClaimAsync(snapshot.RunId, Lease, snapshot.PublishedStage, cancellationToken) is not { } attempt)
            {
                continue; // another instance is writing it, or has written it since this reading
            }

            if (await WriteAsync(snapshot, stage, attempt, cancellationToken))
            {
                written++;
            }
        }

        return written;
    }

    private async Task<bool> WriteAsync(StatusSnapshot snapshot, StatusStage stage, int attempt, CancellationToken cancellationToken)
    {
        if (!int.TryParse(snapshot.TicketId, NumberStyles.None, CultureInfo.InvariantCulture, out var workItemId) || workItemId <= 0)
        {
            await store.DeferAsync(snapshot.RunId, GiveUpFor, "ticket_id_not_a_work_item", cancellationToken);
            return false;
        }

        // Runs carry the policy's project id; ADO is addressed by the project's name.
        var project = policy?.Projects.FirstOrDefault(p => string.Equals(p.ProjectId, snapshot.ProjectId, StringComparison.Ordinal))?.Project
            ?? snapshot.ProjectId;
        try
        {
            var html = StatusCommentRenderer.Render(snapshot, stage, runPage.Link(snapshot.TenantId, snapshot.RunId));
            // A row written in record mode holds no real comment id.
            var known = comments.Mode == BriefPublishMode.Ado && snapshot.CommentId == RecordingStatusCommentPublisher.CommentId
                ? null
                : snapshot.CommentId;
            var commentId = await comments.UpsertAsync(
                project, workItemId, html, StatusCommentRenderer.Marker(snapshot.ProjectId, snapshot.TicketId, snapshot.RunId),
                known, cancellationToken);
            await store.MarkPublishedAsync(
                snapshot.RunId, comments.Mode, commentId, stage.Key,
                comments.Mode == BriefPublishMode.Record ? html : null, cancellationToken);
            StatusCommentLog.Written(logger, snapshot.RunId, snapshot.ProjectId, snapshot.TicketId, stage.Kind, comments.Mode);
            return true;
        }
        catch (BriefPublishException error)
        {
            await FailedAsync(snapshot.RunId, error.Reason, error.Permanent, attempt, cancellationToken);
        }
        catch (Exception error) when (error is not OperationCanceledException)
        {
            // Type only: provider messages can include connection details.
            await FailedAsync(snapshot.RunId, error.GetType().Name, false, attempt, cancellationToken);
        }

        return false;
    }

    private async Task FailedAsync(Guid runId, string reason, bool permanent, int attempt, CancellationToken cancellationToken)
    {
        // A status comment is a courtesy: a failure never touches the run, the brief or the pull request.
        var giveUp = permanent || attempt >= MaxAttempts;
        var delay = giveUp ? GiveUpFor : TimeSpan.FromSeconds(BriefPublisher.RetryDelaySeconds(attempt));
        await store.DeferAsync(runId, delay, Safe(reason), cancellationToken);
        StatusCommentLog.NotWritten(logger, runId, reason, attempt, (int)delay.TotalSeconds);
    }

    // The reason column takes letters, digits and underscores only.
    private static string Safe(string reason)
    {
        var kept = new string(reason.Where(c => char.IsAsciiLetterOrDigit(c) || c == '_').Take(64).ToArray());
        return kept.Length == 0 ? "unknown" : kept;
    }
}

/// <summary>Runs <see cref="StatusCommentReconciler"/> continuously.</summary>
public sealed class StatusCommentWorker(
    StatusCommentReconciler reconciler, BriefPublishOptions options, ILogger<StatusCommentWorker> logger)
    : BackgroundService
{
    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        StatusCommentLog.Enabled(logger, options.Mode);
        while (!stoppingToken.IsCancellationRequested)
        {
            try
            {
                await reconciler.ReconcileAsync(cancellationToken: stoppingToken);
            }
            catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested)
            {
                break;
            }
            catch (Exception error)
            {
                // Type only: provider messages can include connection details.
                StatusCommentLog.WorkerFailed(logger, error.GetType().Name);
            }

            if (!await PickupWorker.DelayAsync(options.WorkerInterval, stoppingToken))
            {
                break;
            }
        }
    }
}

/// <summary>Status comment log messages: run, project, ticket id and fixed codes only.</summary>
internal static partial class StatusCommentLog
{
    [LoggerMessage(EventId = 630, Level = LogLevel.Information, Message = "Status comments on (mode {Mode})")]
    public static partial void Enabled(ILogger logger, BriefPublishMode mode);

    [LoggerMessage(EventId = 631, Level = LogLevel.Information, Message = "Status comment for run {RunId} ({ProjectId} #{TicketId}) now says {Stage} via {Mode}")]
    public static partial void Written(ILogger logger, Guid runId, string projectId, string ticketId, string stage, BriefPublishMode mode);

    [LoggerMessage(EventId = 632, Level = LogLevel.Warning, Message = "Status comment for run {RunId} not written ({Reason}), attempt {Attempt}; next try in {DelaySeconds} s")]
    public static partial void NotWritten(ILogger logger, Guid runId, string reason, int attempt, int delaySeconds);

    [LoggerMessage(EventId = 633, Level = LogLevel.Error, Message = "Status comment worker failed ({ErrorType})")]
    public static partial void WorkerFailed(ILogger logger, string errorType);
}
