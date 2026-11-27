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
    string? BriefRunStatus = null);

/// <summary>Where a ticket's analysis is, as the status comment says it.</summary>
public sealed partial record StatusStage(string Kind, string? Detail = null)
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
    public string Key => Detail is null ? Kind : Kind + ":" + Detail;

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
                    snapshot.PullRequestId is { } id && SafeDetail().IsMatch(id) ? id : null),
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
/// Renders the status comment: one short comment per ticket that says where VisionIQ's work on it is and, when the
/// run page is on, links to it. Only fixed sentences, the pull request number and the link go in; nothing from the
/// ticket or a model.
/// </summary>
public static class StatusCommentRenderer
{
    /// <summary>
    /// The marker that identifies the status comment of a ticket. It starts with the brief's prefix, so VisionIQ
    /// never reads its own comment back as a rating, a starter request or history, and it is not the marker of any
    /// run's brief, so the brief publisher never mistakes it for a brief.
    /// </summary>
    public static string Marker(string projectId, string ticketId) =>
        $"{BriefCommentRenderer.MarkerPrefix} status={projectId}/{ticketId}";

    public static string Render(StatusSnapshot snapshot, StatusStage stage, Uri? runPage)
    {
        ArgumentNullException.ThrowIfNull(snapshot);
        ArgumentNullException.ThrowIfNull(stage);
        var defect = string.Equals(snapshot.TicketKind, "defect", StringComparison.Ordinal);
        var html = new StringBuilder();
        html.Append("<div><b>VisionIQ</b> &middot; ").Append(Encode(Headline(stage))).Append("</div>");
        html.Append("<ul>");
        Step(html, "Ticket picked up", Done);
        Step(html, "Brief: risks, advice and evidence", stage.Kind switch
        {
            StatusStage.Started => Working,
            StatusStage.BriefFailed => "could not be posted",
            StatusStage.BriefFinished => "finished; nothing was posted",
            _ => "posted on this ticket",
        });
        if (defect || snapshot.FixRunId is not null)
        {
            Step(html, "Fix: a test that shows the defect, then a change that makes it pass", stage.Kind switch
            {
                StatusStage.Started or StatusStage.BriefPosted => "next",
                StatusStage.BriefFailed or StatusStage.BriefFinished => "not started",
                StatusStage.FixFinished => "finished; no pull request was prepared",
                StatusStage.FixRunning => Working,
                StatusStage.DefectReproduced => "defect shown by a failing test; writing the change",
                StatusStage.PullRequest => stage.Detail is null
                    ? "draft pull request opened"
                    : "draft pull request " + stage.Detail + " opened",
                StatusStage.PullRequestFailed => "prepared, but the pull request could not be opened",
                _ => "ended without a pull request; the reason is in VisionIQ's fix comment on this ticket",
            });
        }

        html.Append("</ul>");
        if (runPage is not null)
        {
            html.Append("<p><a href=\"").Append(Encode(runPage.AbsoluteUri)).Append("\">Follow this run step by step</a></p>");
        }

        html.Append("<p><small>").Append(Encode(Marker(snapshot.ProjectId, snapshot.TicketId))).Append("</small></p>");
        return html.ToString();
    }

    private const string Done = "done";
    private const string Working = "in progress";

    private static string Headline(StatusStage stage) =>
        stage.Kind switch
        {
            StatusStage.Started => "Analysis started",
            StatusStage.BriefPosted => "Brief posted",
            StatusStage.BriefFailed => "Brief not posted",
            StatusStage.FixRunning => "Working on a fix",
            StatusStage.DefectReproduced => "Defect reproduced",
            StatusStage.PullRequest => "Draft pull request opened",
            StatusStage.PullRequestFailed => "Pull request not opened",
            StatusStage.FixFinished => "Fix run finished",
            StatusStage.BriefFinished => "Analysis finished",
            _ => "Finished without a pull request",
        };

    private static void Step(StringBuilder html, string what, string state) =>
        html.Append("<li>").Append(Encode(what)).Append(": <b>").Append(Encode(state)).Append("</b></li>");

    private static string Encode(string? text) => WebUtility.HtmlEncode(text ?? string.Empty);
}
