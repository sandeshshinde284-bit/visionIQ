using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using VisionIQ.Api.Features.Pickup;

namespace VisionIQ.Api.Features.Fixes;

/// <summary>
/// S11-14: opens the draft pull request of each fix result exactly once. A row is claimed with a lease, the
/// stored result is read, and only a result that carries a pull-request draft is delivered: a blocked, failed or
/// review-stopped fix is skipped with a reason. A failed call is retried with backoff; a permanent failure (no
/// permission, repository gone, a pushed tree that differs from the tested one) ends as <c>failed</c>.
/// Nothing here approves or completes a pull request.
/// </summary>
public sealed class FixPullRequestPublisher(
    IFixPullRequestStore store, IFixPullRequestPublisher pullRequests, PickupPolicy? policy,
    ILogger<FixPullRequestPublisher> logger, Briefs.IBriefCommentPublisher? comments = null,
    RunPage.RunPageOptions? runPage = null)
{
    public const int MaxAttempts = 8;
    private const int MaxDescriptionWithLink = 3850;
    // One delivery makes about ten calls to Azure DevOps, each with its own timeout: the lease must outlast
    // all of them, or a second instance would start the same delivery.
    private static readonly TimeSpan Lease = TimeSpan.FromMinutes(15);

    /// <summary>Delivers due results; returns how many were claimed.</summary>
    public async Task<int> ProcessPendingAsync(int batchSize = 10, CancellationToken cancellationToken = default)
    {
        // One row per claim: its lease then always outlasts its own calls to Azure DevOps.
        var delivered = 0;
        while (delivered < batchSize)
        {
            var claimed = await store.ClaimAsync(1, Lease, cancellationToken);
            if (claimed.Count == 0)
            {
                break;
            }

            await PublishAsync(claimed[0], cancellationToken);
            delivered++;
        }

        return delivered;
    }

    /// <summary>Seconds to wait after a failed attempt: 15 s doubling to 15 minutes.</summary>
    public static int RetryDelaySeconds(int attempt) => (int)Math.Min(900, 15 * Math.Pow(2, Math.Max(0, attempt - 1)));

    /// <summary>
    /// The description with the run page linked above the checks: the same page the ticket's status comment links,
    /// with the whole run on it.
    /// </summary>
    internal static string WithRunPage(string description, Uri page)
    {
        var link = "**[▶ Track live execution: the VisionIQ run page](" + page.AbsoluteUri + ")**\n\n";
        // Azure DevOps refuses a description over 4000 characters, and the pushed-commit line is added after this.
        // A result written before the limit made room for the link is opened without it.
        if (description.Length + link.Length > MaxDescriptionWithLink)
        {
            return description;
        }

        var at = description.IndexOf("### At a glance", StringComparison.Ordinal);
        return at < 0 ? link + description : description[..at] + link + description[at..];
    }

    /// <summary>The ADO project name of a run: runs carry the pickup policy's project id.</summary>
    internal static string ProjectName(PickupPolicy? policy, string projectId) =>
        policy?.Projects.FirstOrDefault(p => string.Equals(p.ProjectId, projectId, StringComparison.Ordinal))?.Project ?? projectId;

    private async Task PublishAsync(PendingFixPullRequest pending, CancellationToken cancellationToken)
    {
        FixLog.Delivering(logger, pending.RunId, pending.ProjectId, pending.TicketId, pending.Attempt);
        var fix = pending.FixJson is null ? null : FixDocument.Parse(pending.FixJson);
        if (fix is null)
        {
            await FailAsync(pending.RunId, "fix_result_unreadable", cancellationToken);
            return;
        }

        if (fix.PullRequest is not { } draft)
        {
            // Not verified, blocked or stopped for review: there is nothing to offer for review.
            await store.SkipAsync(pending.RunId, "no_draft_pull_request", cancellationToken);
            FixLog.Skipped(logger, pending.RunId, fix.Verdict);
            await ExplainOnTicketAsync(pending, fix, cancellationToken);
            return;
        }

        if (!draft.IsDraft)
        {
            await FailAsync(pending.RunId, "pull_request_not_draft", cancellationToken);
            return;
        }

        if (fix.CommitFiles() is not { } files)
        {
            await FailAsync(pending.RunId, "candidate_files_missing", cancellationToken);
            return;
        }

        // The stored result says where to push. Before the only write this service makes to a repository, that
        // is checked against what the API itself recorded for the run: same ticket, repository and baseline.
        // (The store already joins the result to the run by both ids.)
        if (!string.Equals(draft.WorkItemId, pending.TicketId, StringComparison.Ordinal) ||
            (pending.RepositoryId is not null && !string.Equals(fix.RepositoryId, pending.RepositoryId, StringComparison.Ordinal)) ||
            (pending.BaseSha is not null && !string.Equals(draft.BaseSha, pending.BaseSha, StringComparison.OrdinalIgnoreCase)))
        {
            await FailAsync(pending.RunId, "fix_result_does_not_match_run", cancellationToken);
            return;
        }

        // Only the branch saved on the run at pickup. Older runs have none and are held, never guessed.
        if (pending.TargetBranch is not { } expectedBranch)
        {
            FixLog.TargetBranchUnknown(logger, pending.RunId);
            await FailAsync(pending.RunId, "target_branch_unknown", cancellationToken);
            return;
        }

        if (!string.Equals(draft.TargetBranch, expectedBranch, StringComparison.Ordinal))
        {
            FixLog.TargetBranchMismatch(logger, pending.RunId, draft.TargetBranch, expectedBranch);
            await FailAsync(pending.RunId, "target_branch_mismatch", cancellationToken);
            return;
        }

        // ENH-02: a starter has no reproduction test and no sandbox results. That is acceptable for an
        // enhancement's run only: a result that calls itself a starter on a defect's run (or a fix on an
        // enhancement's) is not what the API asked for and is never pushed.
        if (pending.TicketKind is not null &&
            fix.IsStarter != string.Equals(pending.TicketKind, Events.AnalysisRequestedV1.Enhancement, StringComparison.Ordinal))
        {
            await FailAsync(pending.RunId, "fix_result_does_not_match_run", cancellationToken);
            return;
        }

        // The pilot list is applied again here: narrowing it also stops deliveries that were already queued.
        if (policy?.AllowedWorkItemIds is not null &&
            !(int.TryParse(pending.TicketId, System.Globalization.NumberStyles.None, System.Globalization.CultureInfo.InvariantCulture, out var workItem) &&
              policy.IsWorkItemAllowed(workItem)))
        {
            await store.SkipAsync(pending.RunId, "work_item_not_allowlisted", cancellationToken);
            FixLog.Skipped(logger, pending.RunId, "not on the pilot list");
            return;
        }

        var project = ProjectName(policy, pending.ProjectId);
        if (pending is { TenantId: { } tenant, BriefRunId: { } briefRun } && runPage?.Link(tenant, briefRun) is { } page)
        {
            draft = draft with { Description = WithRunPage(draft.Description, page) };
            fix = fix with { PullRequest = draft };
        }

        try
        {
            var opened = await pullRequests.PublishAsync(project, fix, pending.Attempt > 1, cancellationToken);
            // The sandbox results are about the candidate's content; they are shown against the commit that
            // now carries that content on the pull request.
            var checks = FixGates.Checks(FixGates.ForPushedCommit(FixGates.For(fix), opened.HeadSha), opened.HeadSha);
            await pullRequests.PostChecksAsync(project, fix.RepositoryId, opened.PullRequestId, checks, cancellationToken);
            var request = JsonSerializer.Serialize(
                new
                {
                    project,
                    repository_id = fix.RepositoryId,
                    draft.SourceBranch,
                    draft.TargetBranch,
                    draft.BaseSha,
                    draft.WorkItemId,
                    draft.Title,
                    draft.Description,
                    is_draft = true,
                    files = files.Select(file => new
                    {
                        file.Path,
                        file.Change,
                        sha256 = Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(file.Content))),
                    }),
                    checks,
                },
                PostgresFixPullRequestStore.Json);
            await store.MarkPublishedAsync(
                pending.RunId,
                new FixPullRequestRecord(
                    pullRequests.Mode,
                    fix.RepositoryId,
                    draft.SourceBranch,
                    opened,
                    checks,
                    Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(request))),
                    pullRequests.Mode == FixPullRequestMode.Record ? request : null),
                cancellationToken);
            FixLog.Published(logger, pending.RunId, pending.ProjectId, pending.TicketId, pullRequests.Mode, opened.PullRequestId, checks.Count);
        }
        catch (FixPublishException error) when (error.Permanent || pending.Attempt >= MaxAttempts)
        {
            await FailAsync(pending.RunId, error.Permanent ? error.Reason : "publish_attempts_exhausted", cancellationToken);
        }
        catch (FixPublishException error)
        {
            await DeferAsync(pending, error.Reason, cancellationToken);
        }
        catch (Exception error) when (error is not OperationCanceledException)
        {
            // Anything unexpected is retried and capped like any other failure, and never stops the rest of
            // the batch. Type only: provider messages can include connection details.
            if (pending.Attempt >= MaxAttempts)
            {
                await FailAsync(pending.RunId, "publish_attempts_exhausted", cancellationToken);
                return;
            }

            await DeferAsync(pending, error.GetType().Name, cancellationToken);
        }
    }

    /// <summary>
    /// Seen live (tickets 117278 and 117279): a run ended without a pull request and the ticket said nothing, so
    /// nobody knew why. The comment is best effort: a failure to post it never changes the run's outcome.
    /// </summary>
    private async Task ExplainOnTicketAsync(PendingFixPullRequest pending, FixDocument fix, CancellationToken cancellationToken)
    {
        if (comments is null || fix.IsStarter ||
            !int.TryParse(pending.TicketId, System.Globalization.NumberStyles.None, System.Globalization.CultureInfo.InvariantCulture, out var workItem) ||
            (policy is not null && !policy.IsWorkItemAllowed(workItem)))
        {
            return;
        }

        try
        {
            await comments.PublishAsync(
                ProjectName(policy, pending.ProjectId), workItem, FixNoPullRequestComment.Render(fix, pending.RunId),
                FixNoPullRequestComment.Marker(pending.RunId), pending.Attempt > 1, cancellationToken);
            FixLog.Explained(logger, pending.RunId, fix.Verdict);
        }
        catch (Exception error) when (error is not OperationCanceledException)
        {
            // Type only: provider messages can include connection details.
            FixLog.ExplainFailed(logger, pending.RunId, error.GetType().Name);
        }
    }

    private async Task FailAsync(Guid runId, string reason, CancellationToken cancellationToken)
    {
        await store.FailAsync(runId, reason, cancellationToken);
        FixLog.PublishFailed(logger, runId, reason);
    }

    private async Task DeferAsync(PendingFixPullRequest pending, string reason, CancellationToken cancellationToken)
    {
        var delay = RetryDelaySeconds(pending.Attempt);
        await store.DeferAsync(pending.RunId, TimeSpan.FromSeconds(delay), cancellationToken);
        FixLog.PublishDeferred(logger, pending.RunId, reason, pending.Attempt, delay);
    }
}

/// <summary>
/// S11-17: a new commit on a pull request VisionIQ opened invalidates the earlier results. The checks are posted
/// again for the new head, where every sandbox result is stale and therefore pending, never green. If the head
/// returns to the verified commit, the results apply again.
/// </summary>
public sealed class FixPullRequestHeadWatcher(
    IFixPullRequestStore store, IFixPullRequestPublisher pullRequests, PickupPolicy? policy,
    ILogger<FixPullRequestHeadWatcher> logger)
{
    public const string UnknownPullRequest = "not_a_visioniq_pull_request";
    public const string Unchanged = "head_unchanged";
    public const string Invalidated = "checks_invalidated";
    public const string Restored = "checks_restored";
    public const string Completed = "outcome_completed";
    public const string Abandoned = "outcome_abandoned";
    public const string Reopened = "outcome_reopened";
    public const string OutcomeUnchanged = "outcome_unchanged";
    public const string Deleted = "outcome_deleted";

    /// <summary>
    /// Applies a "pull request updated" delivery; returns a fixed outcome code. <paramref name="current"/> is true
    /// when <paramref name="update"/> was just read from Azure DevOps (the sweep), not taken from a delivery.
    /// </summary>
    public async Task<string> OnUpdatedAsync(PullRequestUpdate update, CancellationToken cancellationToken, bool current = false)
    {
        ArgumentNullException.ThrowIfNull(update);
        var opened = await store.FindOpenedAsync(
            update.PullRequestId, [update.RepositoryId, update.RepositoryName], cancellationToken);
        if (opened is null)
        {
            FixLog.HeadUpdateIgnored(logger, update.PullRequestId, UnknownPullRequest);
            return UnknownPullRequest;
        }

        // Deliveries can arrive late, twice or out of order (found in review: a late "active" after an abandon
        // cleared the recorded outcome), so the status is the one Azure DevOps reports now, as the head below is.
        if (!current && update.Status is "completed" or "abandoned" or "active")
        {
            try
            {
                var reading = FixPullRequestPublisher.ProjectName(policy, opened.ProjectId);
                var now = await pullRequests.StateAsync(reading, opened.RepositoryId, opened.PullRequestId, cancellationToken);
                if (now is not null)
                {
                    update = update with { Status = now.Status, ClosedAt = now.ClosedAt, HeadSha = now.HeadSha };
                }
            }
            catch (Exception error) when (error is not OperationCanceledException)
            {
                // The delivery's own status is used; the sweep reads the current one again within minutes.
                FixLog.OutcomeCheckFailed(logger, opened.RunId, opened.PullRequestId, error.GetType().Name);
            }
        }

        // Learning from outcomes: a person completed or abandoned the pull request (HG-01). Its checks no longer
        // matter; what is kept is the end and the head at that moment, which shows whether people changed the fix.
        if (update.Status is "completed" or "abandoned")
        {
            var closedAt = update.ClosedAt ?? DateTimeOffset.UtcNow;
            var ended = await store.MarkOutcomeAsync(opened.RunId, update.Status, closedAt, update.HeadSha, cancellationToken);
            var code = !ended ? OutcomeUnchanged : update.Status == "completed" ? Completed : Abandoned;
            var changedByPeople = !string.Equals(opened.VerifiedHeadSha, update.HeadSha, StringComparison.OrdinalIgnoreCase);
            FixLog.OutcomeRecorded(logger, opened.RunId, opened.PullRequestId, code, changedByPeople);
            return code;
        }

        // An abandoned pull request can be reactivated; a completed one cannot.
        var reopened = update.Status == "active" &&
            await store.MarkOutcomeAsync(opened.RunId, null, null, null, cancellationToken);
        if (reopened)
        {
            FixLog.OutcomeRecorded(logger, opened.RunId, opened.PullRequestId, Reopened, false);
        }

        // The delivery only says that something changed. Deliveries can arrive late, twice or out of order, so
        // the head is the one Azure DevOps reports now, not the one in the body.
        var project = FixPullRequestPublisher.ProjectName(policy, opened.ProjectId);
        var head = await pullRequests.CurrentHeadAsync(project, opened.RepositoryId, opened.PullRequestId, cancellationToken)
            ?? update.HeadSha;
        if (string.Equals(opened.CurrentHeadSha, head, StringComparison.OrdinalIgnoreCase))
        {
            FixLog.HeadUpdateIgnored(logger, update.PullRequestId, Unchanged);
            return reopened ? Reopened : Unchanged;
        }

        // A result that cannot be read gives no gates, and then every check is posted as pending.
        var fix = opened.FixJson is null ? null : FixDocument.Parse(opened.FixJson);
        var gates = FixGates.ForPushedCommit(fix is null ? [] : FixGates.For(fix), opened.VerifiedHeadSha);
        var checks = FixGates.Checks(gates, head);
        await pullRequests.PostChecksAsync(project, opened.RepositoryId, opened.PullRequestId, checks, cancellationToken);
        await store.MarkHeadAsync(opened.RunId, head, checks, cancellationToken);
        var restored = string.Equals(opened.VerifiedHeadSha, head, StringComparison.OrdinalIgnoreCase);
        FixLog.HeadChanged(logger, opened.RunId, opened.PullRequestId, restored ? Restored : Invalidated);
        return restored ? Restored : Invalidated;
    }

    /// <summary>
    /// Asks Azure DevOps how each open VisionIQ pull request stands and records the ones people completed or
    /// abandoned, through the same path as a delivery. It needs no service hook, so outcomes are learned even
    /// where none may be created. Read-only towards Azure DevOps. Returns how many ends it recorded.
    /// </summary>
    public async Task<int> SweepOutcomesAsync(int limit, CancellationToken cancellationToken)
    {
        var recorded = 0;
        foreach (var opened in await store.ListOpenAsync(limit, cancellationToken))
        {
            // One pull request Azure DevOps cannot answer for (deleted: 404) must not stop the sweep, or the
            // same one would be asked first again at every sweep and nothing after it ever learned (found in
            // review).
            try
            {
                var project = FixPullRequestPublisher.ProjectName(policy, opened.ProjectId);
                var state = await pullRequests.StateAsync(project, opened.RepositoryId, opened.PullRequestId, cancellationToken);
                if (state is { Status: "completed" or "abandoned" } &&
                    await OnUpdatedAsync(state, cancellationToken, current: true) is Completed or Abandoned)
                {
                    recorded++;
                }
            }
            catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
            {
                throw;
            }
            catch (FixPublishException error) when (error.Reason == "ado_repository_not_found")
            {
                // The pull request no longer exists: nobody merged it. Recorded once as ended, so it is not asked
                // about again at every sweep (found in review: a warning every ten minutes, for ever).
                if (await store.MarkOutcomeAsync(opened.RunId, "abandoned", DateTimeOffset.UtcNow, opened.CurrentHeadSha, cancellationToken))
                {
                    FixLog.OutcomeRecorded(logger, opened.RunId, opened.PullRequestId, Deleted, false);
                    recorded++;
                }
            }
            catch (Exception error)
            {
                // Type only: provider messages can include connection details.
                FixLog.OutcomeCheckFailed(logger, opened.RunId, opened.PullRequestId, error.GetType().Name);
            }
        }

        return recorded;
    }
}

/// <summary>Runs <see cref="FixPullRequestPublisher"/> continuously.</summary>
public sealed class FixPullRequestWorker(
    FixPullRequestPublisher publisher, FixPullRequestOptions options, ILogger<FixPullRequestWorker> logger,
    FixPullRequestHeadWatcher? watcher = null)
    : BackgroundService
{
    /// <summary>How often open pull requests are asked how they stand (learning from outcomes).</summary>
    public static readonly TimeSpan OutcomeSweepInterval = TimeSpan.FromMinutes(10);

    public const int OutcomeSweepBatch = 50;

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        FixLog.Enabled(logger, options.Mode);
        var nextSweep = DateTimeOffset.UtcNow;
        while (!stoppingToken.IsCancellationRequested)
        {
            var claimed = 0;
            try
            {
                claimed = await publisher.ProcessPendingAsync(cancellationToken: stoppingToken);
                if (watcher is not null && options.Mode == FixPullRequestMode.Ado && DateTimeOffset.UtcNow >= nextSweep)
                {
                    nextSweep = DateTimeOffset.UtcNow + OutcomeSweepInterval;
                    await watcher.SweepOutcomesAsync(OutcomeSweepBatch, stoppingToken);
                }
            }
            catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested)
            {
                break;
            }
            catch (Exception error)
            {
                // Type only: provider messages can include connection details.
                FixLog.WorkerFailed(logger, error.GetType().Name);
            }

            if (claimed == 0 && !await PickupWorker.DelayAsync(options.WorkerInterval, stoppingToken))
            {
                break;
            }
        }
    }
}

/// <summary>Source-generated fix delivery log messages. Ids and fixed codes only; no code or ticket text.</summary>
internal static partial class FixLog
{
    [LoggerMessage(EventId = 640, Level = LogLevel.Information, Message = "Fix pull requests on (mode {Mode})")]
    public static partial void Enabled(ILogger logger, FixPullRequestMode mode);

    [LoggerMessage(EventId = 641, Level = LogLevel.Information, Message = "Draft pull request {PullRequestId} for run {RunId} ({ProjectId} #{TicketId}) opened via {Mode} with {CheckCount} checks")]
    public static partial void Published(
        ILogger logger, Guid runId, string projectId, string ticketId, FixPullRequestMode mode, string pullRequestId, int checkCount);

    [LoggerMessage(EventId = 642, Level = LogLevel.Warning, Message = "Pull request for run {RunId} not opened ({Reason}), attempt {Attempt}; retrying in {DelaySeconds} s")]
    public static partial void PublishDeferred(ILogger logger, Guid runId, string reason, int attempt, int delaySeconds);

    [LoggerMessage(EventId = 643, Level = LogLevel.Error, Message = "Pull request for run {RunId} could not be opened: {Reason}")]
    public static partial void PublishFailed(ILogger logger, Guid runId, string reason);

    [LoggerMessage(EventId = 644, Level = LogLevel.Error, Message = "Fix pull request worker failed ({ErrorType})")]
    public static partial void WorkerFailed(ILogger logger, string errorType);

    [LoggerMessage(EventId = 645, Level = LogLevel.Information, Message = "No pull request for run {RunId}: the fix result is {Verdict}")]
    public static partial void Skipped(ILogger logger, Guid runId, string verdict);

    [LoggerMessage(EventId = 646, Level = LogLevel.Information, Message = "Pull request {PullRequestId} of run {RunId} has a new head: {Outcome}")]
    public static partial void HeadChanged(ILogger logger, Guid runId, string pullRequestId, string outcome);

    [LoggerMessage(EventId = 647, Level = LogLevel.Information, Message = "Fix run {FixRunId} requested after the brief of run {BriefRunId}")]
    public static partial void FixRunRequested(ILogger logger, Guid fixRunId, Guid briefRunId);

    [LoggerMessage(EventId = 648, Level = LogLevel.Error, Message = "Pull request update could not be applied ({ErrorType}); ADO will retry")]
    public static partial void HeadUpdateFailed(ILogger logger, string errorType);

    [LoggerMessage(EventId = 669, Level = LogLevel.Information, Message = "Run {RunId} ended without a pull request ({Verdict}); the ticket was told why")]
    public static partial void Explained(ILogger logger, Guid runId, string verdict);

    [LoggerMessage(EventId = 670, Level = LogLevel.Warning, Message = "Run {RunId} ended without a pull request; the ticket comment could not be posted ({ErrorType})")]
    public static partial void ExplainFailed(ILogger logger, Guid runId, string errorType);

    [LoggerMessage(EventId = 649, Level = LogLevel.Debug, Message = "Delivering the fix result of run {RunId} ({ProjectId} #{TicketId}), attempt {Attempt}")]
    public static partial void Delivering(ILogger logger, Guid runId, string projectId, string ticketId, int attempt);

    [LoggerMessage(EventId = 650, Level = LogLevel.Information, Message = "Fix result {ResultId} of run {RunId} ({ResultState}) queued for a draft pull request")]
    public static partial void Queued(ILogger logger, Guid resultId, Guid runId, string resultState);

    [LoggerMessage(EventId = 651, Level = LogLevel.Information, Message = "Branch {Branch} pushed to {RepositoryId} from {BaseSha}: commit {HeadSha}, {FileCount} file(s)")]
    public static partial void BranchPushed(ILogger logger, string branch, string repositoryId, string baseSha, string headSha, int fileCount);

    [LoggerMessage(EventId = 652, Level = LogLevel.Information, Message = "Retry found pull request {PullRequestId} already open in {RepositoryId}; no second one is opened")]
    public static partial void PullRequestFound(ILogger logger, string pullRequestId, string repositoryId);

    [LoggerMessage(EventId = 653, Level = LogLevel.Information, Message = "Retry found branch {Branch} already pushed at {HeadSha}; no second commit is made")]
    public static partial void BranchReused(ILogger logger, string branch, string headSha);

    [LoggerMessage(EventId = 690, Level = LogLevel.Warning, Message = "Run {RunId}: pull request target {TargetBranch} is not the run's branch {RunBranch}; not opened")]
    public static partial void TargetBranchMismatch(ILogger logger, Guid runId, string targetBranch, string runBranch);

    [LoggerMessage(EventId = 693, Level = LogLevel.Warning, Message = "Run {RunId}: no target branch was saved at pickup (a run from before it was); not opened")]
    public static partial void TargetBranchUnknown(ILogger logger, Guid runId);

    [LoggerMessage(EventId = 691, Level = LogLevel.Information, Message = "Target branch {TargetBranch} moved from base {BaseSha} to {HeadSha}; the base is still in its history")]
    public static partial void TargetAdvanced(ILogger logger, string targetBranch, string baseSha, string headSha);

    [LoggerMessage(EventId = 692, Level = LogLevel.Warning, Message = "Target branch {TargetBranch} check failed: {Reason}")]
    public static partial void TargetRefused(ILogger logger, string targetBranch, string reason);

    [LoggerMessage(EventId = 654, Level = LogLevel.Debug, Message = "Pushed commit {HeadSha} has the tested tree {TreeSha}")]
    public static partial void TreeVerified(ILogger logger, string headSha, string treeSha);

    [LoggerMessage(EventId = 655, Level = LogLevel.Error, Message = "Pushed commit {HeadSha} does not have the tested tree {TreeSha}; no pull request is opened")]
    public static partial void TreeMismatch(ILogger logger, string headSha, string treeSha);

    [LoggerMessage(EventId = 656, Level = LogLevel.Information, Message = "Draft pull request {PullRequestId} created in {RepositoryId} for work item {WorkItemId}")]
    public static partial void PullRequestCreated(ILogger logger, string pullRequestId, string repositoryId, string workItemId);

    [LoggerMessage(EventId = 657, Level = LogLevel.Debug, Message = "Pull request {PullRequestId} status {CheckName}: {State}")]
    public static partial void StatusPosted(ILogger logger, string pullRequestId, string checkName, string state);

    [LoggerMessage(EventId = 658, Level = LogLevel.Warning, Message = "Azure DevOps {Method} {Operation} failed: {Reason}")]
    public static partial void AdoCallFailed(ILogger logger, string method, string operation, string reason);

    [LoggerMessage(EventId = 668, Level = LogLevel.Warning, Message = "Azure DevOps refused {Method} {Operation} with HTTP {Status}, error type {ErrorType}")]
    public static partial void AdoRequestRejected(ILogger logger, string method, string operation, int status, string errorType);

    [LoggerMessage(EventId = 659, Level = LogLevel.Debug, Message = "Pull request {PullRequestId} update ignored: {Outcome}")]
    public static partial void HeadUpdateIgnored(ILogger logger, string pullRequestId, string outcome);

    [LoggerMessage(EventId = 661, Level = LogLevel.Error, Message = "Pull request update could not be applied ({Reason}); it is not retried")]
    public static partial void HeadUpdateRejected(ILogger logger, string reason);

    [LoggerMessage(EventId = 660, Level = LogLevel.Debug, Message = "No fix run after the brief of run {BriefRunId}: not a picked-up defect, or one already exists")]
    public static partial void NoFixRun(ILogger logger, Guid briefRunId);

    [LoggerMessage(EventId = 671, Level = LogLevel.Information, Message = "Pull request {PullRequestId} of run {RunId}: {Outcome} (changed by people: {ChangedByPeople})")]
    public static partial void OutcomeRecorded(ILogger logger, Guid runId, string pullRequestId, string outcome, bool changedByPeople);

    [LoggerMessage(EventId = 672, Level = LogLevel.Warning, Message = "Pull request {PullRequestId} of run {RunId}: its state could not be read ({ErrorType}); the sweep goes on")]
    public static partial void OutcomeCheckFailed(ILogger logger, Guid runId, string pullRequestId, string errorType);
}
