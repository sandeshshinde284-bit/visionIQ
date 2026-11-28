using System.Net;
using System.Text;
using VisionIQ.Api.Features.Briefs;

namespace VisionIQ.Api.Features.Fixes;

/// <summary>
/// The comment left on the ticket when a fix run ends without a pull request (blocked, stopped for review, or not
/// confirmed), so the people on the ticket know what happened and what is left for an engineer. It carries the
/// brief's marker, so VisionIQ never reads its own comment back as history or as a rating.
/// </summary>
public static class FixNoPullRequestComment
{
    // Matches MAX_LIMITATIONS in the fix pipeline; long enough for a full review finding.
    private const int MaxLimitations = 12;
    private const int MaxLimitationChars = 1600;

    // The reason codes of a stored result, in words a reader on the ticket understands.
    private static readonly Dictionary<string, string> Reasons = new(StringComparer.Ordinal)
    {
        ["reproduction_test_invalid"] = "no test that reproduces the defect could be written within the rules",
        ["reproduction_unavailable"] = "the defect cannot be reproduced by an automated test in the sandbox",
        ["reproduction_not_red"] = "the test passed on the current code, so the defect was not shown",
        ["reproduction_different_failure"] = "the test failed, but not for the predicted reason",
        ["reproduction_environment_error"] = "the test could not run in the sandbox",
        ["fix_needs_engineer_review"] = "the proposed change needs an engineer's review before it may be applied",
        ["fix_budget_exhausted"] = "no attempt passed every check within the attempts allowed",
        ["regression_failed"] = "the change broke existing tests that passed before",
        ["candidate_test_failed"] = "the new test still fails with the change",
        ["llm_unavailable"] = "no model answer was available",
        ["request_timeout"] = "the model did not answer in time",
        ["scope_not_resolved"] = "no source file could be tied to the ticket",
        ["local_fix_unavailable"] = "no developer's machine produced a usable fix, and the cloud fixer is off",
        ["local_fix_held"] = "a developer's machine produced a fix, and VisionIQ's second-pass review held it for an engineer",
    };

    private const string LocalFixUnavailable = "local_fix_unavailable";
    private const string LocalFixHeld = "local_fix_held";

    /// <summary>The comment's HTML for a stored fix result that has no pull-request draft.</summary>
    public static string Render(FixDocument fix, Guid runId)
    {
        ArgumentNullException.ThrowIfNull(fix);
        var html = new StringBuilder();
        html.Append("<h3>VisionIQ | No pull request &middot; ")
            .Append(Encode(Label(fix))).Append("</h3>");
        html.Append("<p>").Append(Encode(Headline(fix))).Append("</p>");
        var reasons = (fix.ReasonCodes ?? []).Distinct(StringComparer.Ordinal)
            .Select(code => Reasons.TryGetValue(code, out var said) ? said : code.Replace('_', ' '))
            .ToList();
        if (reasons.Count > 0)
        {
            html.Append("<p><b>Why</b></p><ul>");
            foreach (var reason in reasons)
            {
                html.Append("<li>").Append(Encode(reason)).Append("</li>");
            }

            html.Append("</ul>");
        }

        var all = (fix.Limitations ?? []).Where(text => !string.IsNullOrWhiteSpace(text)).ToList();
        var limits = all.Take(MaxLimitations).ToList();
        if (limits.Count > 0)
        {
            html.Append("<p><b>For the engineer</b></p><ul>");
            foreach (var limit in limits)
            {
                var text = limit.Length > MaxLimitationChars ? limit[..MaxLimitationChars] + "…" : limit;
                html.Append("<li>").Append(Encode(text)).Append("</li>");
            }

            if (all.Count > limits.Count)
            {
                html.Append("<li>").Append(Encode($"And {all.Count - limits.Count} more, in the run's report.")).Append("</li>");
            }

            html.Append("</ul>");
        }

        html.Append("<p><small>The run's full report is in the VisionIQ report for this ticket. Run <code>")
            .Append(runId.ToString("D")).Append("</code></small></p><span style=\"display:none\">").Append(Encode(Marker(runId)))
            .Append("</span>");
        return html.ToString();
    }

    /// <summary>The marker a retry uses to find a comment it already posted.</summary>
    public static string Marker(Guid runId) => $"{BriefCommentRenderer.MarkerPrefix} fix-run={runId:D}";

    private static string Headline(FixDocument fix)
    {
        if ((fix.ReasonCodes ?? []).Contains(LocalFixHeld, StringComparer.Ordinal))
        {
            return "A developer's machine proposed a fix, but VisionIQ's second-pass review found problems with it, so it was held for an engineer and no pull request was opened.";
        }

        if ((fix.ReasonCodes ?? []).Contains(LocalFixUnavailable, StringComparer.Ordinal))
        {
            return "No developer's machine produced a fix VisionIQ could use, so no pull request was opened. An engineer needs to look at it.";
        }

        return fix.Verdict switch
        {
            "NEEDS_REVIEW" => "VisionIQ reproduced the defect, but its proposed change needs an engineer's review before it may be applied, so no pull request was opened.",
            "BLOCKED" => "VisionIQ could not prove the defect with a test, so it did not propose a fix. An engineer needs to look at it.",
            "FAIL" => "VisionIQ's proposed changes did not pass its checks, so no pull request was opened.",
            _ => "VisionIQ could not confirm a fix, so no pull request was opened.",
        };
    }

    private static string Label(FixDocument fix) =>
        (fix.ReasonCodes ?? []).Contains(LocalFixHeld, StringComparer.Ordinal) ? "Held for an engineer" : fix.Verdict switch
        {
            "NEEDS_REVIEW" => "Needs an engineer's review",
            "BLOCKED" => "Blocked",
            "FAIL" => "Checks failed",
            _ => "Not confirmed",
        };

    private static string Encode(string? text) => WebUtility.HtmlEncode(text ?? string.Empty);
}
