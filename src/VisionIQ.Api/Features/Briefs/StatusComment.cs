using System.Globalization;
using System.Net;
using System.Text;
using System.Text.RegularExpressions;

namespace VisionIQ.Api.Features.Briefs;

/// <summary>
/// What the workflow tables say about one pickup: its brief run, the brief's delivery, the fix run that followed
/// (a separate run, created when the brief was answered) and that run's pull request, next to what the status
/// comment on the ticket shows now.
/// </summary>
public sealed record StatusSnapshot(
    Guid RunId,
    string TenantId,
    string ProjectId,
    string TicketId,
    string? TicketKind,
    string? BriefStatus,
    Guid? FixRunId,
    string? FixRunStatus,
    string? PullRequestStatus,
    string? PullRequestId,
    string? CommentId,
    string? PublishedStage,
    bool DefectReproduced = false,
    string? BriefRunStatus = null,
    int ToCheck = 0);

/// <summary>Where a ticket's analysis is; <paramref name="ToCheck"/>: items the draft asks the engineer to check.</summary>
public sealed partial record StatusStage(string Kind, string? Detail = null, int ToCheck = 0)
{
    public const string Started = "started";
    public const string BriefPosted = "brief_posted";
    public const string BriefFailed = "brief_failed";
    public const string FixRunning = "fix_running";
    public const string DefectReproduced = "defect_reproduced";
    public const string PullRequest = "pull_request";
    public const string NoPullRequest = "no_pull_request";
    public const string PullRequestFailed = "pull_request_failed";
    public const string FixFinished = "fix_finished";
    public const string BriefFinished = "brief_finished";

    [GeneratedRegex(@"^[0-9A-Za-z_.-]{1,100}$", RegexOptions.CultureInvariant)]
    private static partial Regex SafeDetail();

    /// <summary>The value stored as <c>published_stage</c>; a change in it is what triggers an update.</summary>
    // One colon at most (the published_stage rule): the count follows the detail after a dot.
    public string Key
    {
        get
        {
            var check = ToCheck > 0 ? "check" + ToCheck.ToString(CultureInfo.InvariantCulture) : null;
            return Detail is null
                ? (check is null ? Kind : Kind + ":" + check)
                : Kind + ":" + Detail + (check is null ? "" : "." + check);
        }
    }

    /// <summary>The stage the workflow tables show. The furthest step reached wins.</summary>
    public static StatusStage From(StatusSnapshot snapshot)
    {
        ArgumentNullException.ThrowIfNull(snapshot);
        if (snapshot.FixRunId is not null)
        {
            return snapshot.PullRequestStatus switch
            {
                "published" => new StatusStage(
                    PullRequest,
                    snapshot.PullRequestId is { } id && SafeDetail().IsMatch(id) ? id : null,
                    Math.Max(0, snapshot.ToCheck)),
                "skipped" => new StatusStage(NoPullRequest),
                "failed" => new StatusStage(PullRequestFailed),
                // Answered, and no pull request delivery was queued for it (FIX_PR_MODE=off): it has ended.
                null when snapshot.FixRunStatus == "completed" => new StatusStage(FixFinished),
                // No delivery row yet (the run is still working) or the pull request is still being opened.
                // Known only from the run's progress records; without them the comment stays at "working".
                _ => new StatusStage(snapshot.DefectReproduced ? DefectReproduced : FixRunning),
            };
        }

        return snapshot.BriefStatus switch
        {
            "published" => new StatusStage(BriefPosted),
            "failed" => new StatusStage(BriefFailed),
            // Answered, and no comment was queued for it (the pipeline is switched off): it has ended.
            null when snapshot.BriefRunStatus == "completed" => new StatusStage(BriefFinished),
            _ => new StatusStage(Started),
        };
    }
}

/// <summary>
/// Renders the status comment: one short comment per run that says where VisionIQ's work on it is and, when the
/// run page is on, links to it. Only fixed sentences, the pull request number and the link go in; nothing from the
/// ticket or a model.
/// </summary>
public static class StatusCommentRenderer
{
    /// <summary>
    /// The marker that identifies the status comment of one run: a later run of the ticket posts its own, so an
    /// earlier run's outcome stays readable. It starts with the brief's prefix, so VisionIQ never reads its own
    /// comment back as a rating, a starter request or history, and it is not the marker of any run's brief, so the
    /// brief publisher never mistakes it for a brief.
    /// </summary>
    public static string Marker(string projectId, string ticketId, Guid runId) =>
        $"{BriefCommentRenderer.MarkerPrefix} status={projectId}/{ticketId} run={runId:D}";

    public static string Render(StatusSnapshot snapshot, StatusStage stage, Uri? runPage)
    {
        ArgumentNullException.ThrowIfNull(snapshot);
        ArgumentNullException.ThrowIfNull(stage);
        var defect = string.Equals(snapshot.TicketKind, "defect", StringComparison.Ordinal);
        var fixes = defect || snapshot.FixRunId is not null;
        var html = new StringBuilder();
        // Use native rich-text elements rather than a table, custom fonts or CSS layout:
        // Azure DevOps controls the comment's typography and may remove inline styling.
        html.Append("<p><strong>VisionIQ &middot; ").Append(Encode(Headline(stage))).Append("</strong></p>");
        html.Append("<p>").Append(Encode(Sentence(stage, fixes))).Append("</p>");
        if (stage.Kind == StatusStage.PullRequest && stage.ToCheck > 0)
        {
            html.Append("<p><strong>\u26a0\ufe0f ").Append(stage.ToCheck.ToString(CultureInfo.InvariantCulture))
                .Append(stage.ToCheck == 1 ? " item needs" : " items need")
                .Append(" your attention before merging.</strong> They are listed at the top of the pull request.</p>");
        }
        html.Append("<p>");
        var first = true;
        foreach (var (step, status) in Steps(stage, fixes))
        {
            if (!first)
            {
                html.Append("<br>");
            }

            html.Append("<strong>").Append(Encode(step)).Append("</strong> &mdash; ").Append(Encode(status));
            first = false;
        }

        html.Append("</p>");
        if (runPage is not null)
        {
            html.Append("<p><a href=\"").Append(Encode(runPage.AbsoluteUri)).Append("\">▶ Track live execution</a></p>");
        }

        // Kept for VisionIQ to find the comment again, hidden from readers.
        html.Append("<span style=\"display:none\">").Append(Encode(Marker(snapshot.ProjectId, snapshot.TicketId, snapshot.RunId))).Append("</span>");
        return html.ToString();
    }

    private static string Headline(StatusStage stage) =>
        stage.Kind switch
        {
            StatusStage.Started => "Analysis started",
            StatusStage.BriefPosted => "Brief posted",
            StatusStage.BriefFailed => "Brief not posted",
            StatusStage.FixRunning => "Fix in progress",
            StatusStage.DefectReproduced => "Defect reproduced",
            StatusStage.PullRequest => stage.ToCheck > 0
                ? "Draft pull request ready for review (\u26a0\ufe0f " + stage.ToCheck.ToString(CultureInfo.InvariantCulture) + " to check)"
                : "Draft pull request ready for review",
            StatusStage.PullRequestFailed => "Pull request not opened",
            StatusStage.FixFinished => "Fix run finished",
            StatusStage.BriefFinished => "Analysis finished",
            _ => "Finished without a pull request",
        };

    // What is happening now, in one sentence.
    private static string Sentence(StatusStage stage, bool fixes) =>
        stage.Kind switch
        {
            StatusStage.Started => "VisionIQ has picked up this " + (fixes ? "defect" : "ticket") +
                " and started investigating the reported behaviour, relevant engineering history and source code.",
            StatusStage.BriefPosted => fixes
                ? "The engineering brief is posted on this ticket. Fix preparation is pending."
                : "The engineering brief is posted on this ticket.",
            StatusStage.BriefFailed => "VisionIQ could not post the engineering brief for this ticket.",
            StatusStage.FixRunning => "VisionIQ is investigating the root cause, preparing a fix and checking the affected scenarios.",
            StatusStage.DefectReproduced => "A failing test now shows the defect. Fix and verification are in progress.",
            StatusStage.PullRequest => stage.Detail is null
                ? "A draft pull request is ready for an engineer to review; VisionIQ cannot approve or merge it."
                : "Draft pull request " + stage.Detail + " is ready for an engineer to review; VisionIQ cannot approve or merge it.",
            StatusStage.PullRequestFailed => "A fix was prepared, but the pull request could not be opened.",
            StatusStage.FixFinished => "The fix run finished without preparing a pull request.",
            StatusStage.BriefFinished => "The analysis finished without posting a brief.",
            _ => "The fix run ended without a pull request; the reason is in VisionIQ's fix comment on this ticket.",
        };

    private const string Done = "✅ ";
    private const string Working = "⏳ ";
    private const string Failed = "❌ ";
    private const string Skipped = "➖ ";
    private const string Pending = "○ Pending";

    // One line per step; a ticket without a fix shows the brief only.
    private static IEnumerable<(string Step, string Status)> Steps(StatusStage stage, bool fixes)
    {
        var (brief, fix, pullRequest) = stage.Kind switch
        {
            StatusStage.Started => (Working + "In progress", Pending, Pending),
            StatusStage.BriefPosted => (Done + "Posted", Pending, Pending),
            StatusStage.BriefFailed => (Failed + "Not posted", Skipped + "Not started", Skipped + "Not opened"),
            StatusStage.BriefFinished => (Skipped + "Not posted", Skipped + "Not started", Skipped + "Not opened"),
            StatusStage.FixRunning => (Done + "Posted", Working + "In progress", Pending),
            StatusStage.DefectReproduced => (Done + "Posted", Working + "Defect reproduced; checks in progress", Pending),
            StatusStage.PullRequest => (Done + "Posted", Done + "Candidate prepared", Done + (stage.Detail is null ? "Draft opened" : "Draft " + stage.Detail)),
            StatusStage.PullRequestFailed => (Done + "Posted", Done + "Prepared", Failed + "Not opened"),
            StatusStage.FixFinished => (Done + "Posted", Done + "Finished", Skipped + "Not requested"),
            _ => (Done + "Posted", Skipped + "Run ended", Skipped + "Not opened"),
        };

        yield return ("Engineering brief", brief);
        if (fixes)
        {
            yield return ("Fix and verification", fix);
            yield return ("Draft pull request", pullRequest);
        }
    }

    private static string Encode(string? text) => WebUtility.HtmlEncode(text ?? string.Empty);
}
