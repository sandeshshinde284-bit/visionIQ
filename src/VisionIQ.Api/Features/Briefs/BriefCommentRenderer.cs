using System.Globalization;
using System.Net;
using System.Text;
using System.Text.RegularExpressions;

namespace VisionIQ.Api.Features.Briefs;

/// <summary>What a brief comment is about: the run, its result and the ticket it goes on.</summary>
public sealed record BriefTarget(
    Guid RunId, Guid ResultId, string ProjectId, string TicketId, int TicketRevision, string ResultState,
    IReadOnlyList<string> ReasonCodes);

/// <summary>
/// S13-04: turns a stored brief into the HTML comment posted on the work item. Every value from the brief is
/// HTML-encoded and only http(s) links become anchors, so text that came from tickets, commits or pages can never
/// inject markup. The comment carries the run id and status, each advice item's id for rating (BRF-06), and a
/// marker line used to recognise VisionIQ's own comment again.
/// </summary>
public static class BriefCommentRenderer
{
    /// <summary>Prefix of the marker line; the feedback parser ignores any comment that contains it.</summary>
    public const string MarkerPrefix = "visioniq-brief";

    /// <summary>ADO accepts large comments, but a ticket comment this long is no longer a brief.</summary>
    public const int MaxLength = 60_000;

    private const int MaxEvidence = 12;
    private const int MaxScope = 8;
    private const int MaxReferenceLines = 6;
    private const int MaxOtherTitle = 90;

    // The order and labels are contract-owned, not taken from the stored model document.
    private static readonly (string Code, string Title)[] EnhancementSections =
    [
        ("acceptance_criteria_gaps", "Acceptance-criteria gaps"),
        ("contracts_and_apis", "Contracts and APIs touched"),
        ("deployment_and_migration_risk", "Deployment and migration risk"),
        ("related_past_changes", "Related past changes"),
        ("do_and_dont", "Do / don't"),
        ("recommended_sequence", "Recommended sequence"),
        ("tests_to_add", "Tests to add"),
        ("reviewer_decisions", "Reviewer decisions"),
    ];

    private static readonly Dictionary<string, string> Reasons = new(StringComparer.Ordinal)
    {
        ["ticket_not_readable"] = "the ticket is not in the knowledge base under this project's access scope yet",
        ["ticket_too_vague"] = "the ticket has too little detail to match history",
        ["no_history_found"] = "no similar past work was found",
        ["weak_evidence"] = "the matching history is thin, so treat the advice with care",
        ["no_supported_advice"] = "no advice was supported by its sources",
        ["llm_budget_exhausted"] = "the analysis budget ran out before advice could be written",
        ["llm_no_allowed_provider"] = "no AI model is approved for this data",
        ["llm_refused"] = "the AI model declined to answer",
        ["llm_unavailable"] = "the AI model was unavailable",
        ["analysis_failed"] = "the analysis failed and was stopped",
        ["deep_analysis_not_implemented"] = "deep analysis is not available yet",
    };

    /// <summary>The marker that identifies the comment of one run.</summary>
    public static string Marker(Guid runId) => $"{MarkerPrefix} run={runId:D}";

    /// <summary>Renders the comment. <paramref name="brief"/> is null when the run has no stored brief.</summary>
    /// <param name="offerStarter">ENH-02: say how to ask for a starter pull request (published guidance only).</param>
    public static string Render(BriefTarget target, BriefDocument? brief, bool offerStarter = false)
    {
        ArgumentNullException.ThrowIfNull(target);
        var html = new StringBuilder();
        var status = target.ResultState switch
        {
            "PUBLISHED" => "Analysis completed",
            "PARTIAL" => "Partial analysis",
            _ => "Analysis blocked",
        };
        // ENH-01: an enhancement gets guidance in eight sections instead of a flat advice list.
        var guidance = brief is { IsEnhancementGuidance: true };
        html.Append("<h3><b>VisionIQ &middot; ").Append(guidance ? "Enhancement Guidance" : "Engineering Brief").Append("</b></h3><hr>");
        html.Append("<p>Ticket #").Append(Encode(target.TicketId)).Append(" &middot; ").Append(status);
        if (brief is not null)
        {
            html.Append(" &middot; ").Append(RiskBadge(brief.Risk.Band));
        }

        html.Append("</p>");
        if (brief is not null)
        {
            AppendFigures(html, brief);
            if (!string.IsNullOrWhiteSpace(brief.Ticket.Title))
            {
                html.Append(Section(guidance ? "Requested change" : "Reported defect"))
                    .Append("<p>").Append(Encode(brief.Ticket.Title)).Append("</p>");
            }
        }

        if (target.ReasonCodes.Count > 0)
        {
            html.Append("<p><i>").Append(status).Append(" because ")
                .Append(Encode(string.Join("; ", target.ReasonCodes.Select(Explain)))).Append(".</i></p>");
        }

        if (brief is null)
        {
            html.Append("<p>No brief is available for this run.</p>");
            AppendFooter(html, target, canRateAdvice: false);
            return Finish(html, target);
        }

        // What to act on first; the background (files, risk, evidence) after it; run details last.
        var advice = brief.Advice ?? [];
        var disputes = (brief.Disagreements ?? []).ToLookup(d => d.AdviceId, StringComparer.Ordinal);
        bool canRateAdvice;
        HashSet<string> usedEvidence;
        if (guidance)
        {
            canRateAdvice = AppendGuidance(html, brief);
            usedEvidence = EvidenceOf(advice);
        }
        else
        {
            var confirmed = advice.Where(a => !disputes.Contains(a.AdviceId)).ToList();
            AppendAdvice(html, brief, confirmed, disputes);
            canRateAdvice = advice.Count > 0;
            usedEvidence = EvidenceOf(confirmed);
        }

        AppendScope(html, brief.PredictedScope ?? []);
        AppendRisk(html, brief.Risk);
        AppendEvidence(html, brief.Evidence ?? [], usedEvidence);
        if (!guidance)
        {
            AppendDisputed(html, brief, disputes);
        }

        AppendLimits(html, brief);
        if (offerStarter && brief is { IsEnhancementGuidance: true } && target.ResultState == "PUBLISHED")
        {
            html.Append("<p><b>Want a starter pull request?</b> Reply on this ticket with a line ")
                .Append("<code>").Append(Starters.StarterCommand.Text).Append("</code>. ")
                .Append("If the change is understood well enough, VisionIQ opens a draft pull request with a scaffold to begin from. ")
                .Append("It is optional: nothing is built or tested, and the bot cannot approve or merge it.</p>");
        }

        AppendFooter(html, target, canRateAdvice);
        return Finish(html, target);
    }

    private static HashSet<string> EvidenceOf(IEnumerable<BriefAdvice> advice) =>
        advice.SelectMany(a => a.EvidenceIds ?? []).ToHashSet(StringComparer.Ordinal);

    private static void AppendRisk(StringBuilder html, BriefRisk risk)
    {
        var factors = risk.Factors ?? [];
        if (factors.Count == 0 && string.IsNullOrWhiteSpace(risk.Explanation))
        {
            return;
        }

        html.Append("<hr><br><h4><b>Risk assessment</b> &middot; ").Append(RiskBadge(risk.Band)).Append("</h4>");
        if (!string.IsNullOrWhiteSpace(risk.Explanation))
        {
            html.Append("<p><i>").Append(Encode(risk.Explanation)).Append("</i></p>");
        }

        // The explanation stands on its own when no factor was measured.
        if (factors.Count == 0)
        {
            return;
        }

        html.Append("<table><tr><th>Risk factor</th><th>Assessment</th></tr>");
        foreach (var factor in factors)
        {
            // A factor without data is never shown as a count.
            html.Append("<tr><td>").Append(Encode(factor.Label));
            if (!factor.Missing && factor.Value is not null)
            {
                AppendReferences(html, factor.References ?? []);
            }

            html.Append("</td><td>").Append(factor.Missing || factor.Value is null
                ? "<i>Not available</i>"
                : "<b>" + factor.Value.Value.ToString(CultureInfo.InvariantCulture) + "</b>").Append("</td></tr>");
        }

        html.Append("</table>");
    }

    /// <summary>
    /// A factor's references as a short list, one line per ticket: "ticket 104154: PR 37553, commit c6ce1ed1485c"
    /// rather than every "ticket -> fix" pair in one long bracket.
    /// </summary>
    private static void AppendReferences(StringBuilder html, IEnumerable<string> references)
    {
        var lines = new List<(string Key, List<string> Fixes)>();
        foreach (var reference in references.Distinct(StringComparer.Ordinal))
        {
            var split = reference.IndexOf(" -> ", StringComparison.Ordinal);
            var key = split > 0 ? reference[..split] : reference;
            var fix = split > 0 ? reference[(split + 4)..] : null;
            var line = lines.FirstOrDefault(l => l.Key == key);
            if (line.Fixes is null)
            {
                line = (key, []);
                lines.Add(line);
            }

            if (fix is not null)
            {
                line.Fixes.Add(fix);
            }
        }

        if (lines.Count == 0)
        {
            return;
        }

        html.Append("<ul>");
        foreach (var (key, fixes) in lines.Take(MaxReferenceLines))
        {
            html.Append("<li>").Append(Encode(key));
            if (fixes.Count > 0)
            {
                html.Append(": ").Append(Encode(string.Join(", ", fixes)));
            }

            html.Append("</li>");
        }

        if (lines.Count > MaxReferenceLines)
        {
            html.Append("<li>and ").Append((lines.Count - MaxReferenceLines).ToString(CultureInfo.InvariantCulture))
                .Append(" more</li>");
        }

        html.Append("</ul>");
    }

    private static void AppendAdvice(
        StringBuilder html, BriefDocument brief, List<BriefAdvice> confirmed, ILookup<string, BriefDisagreement> disputes)
    {
        if ((brief.Advice ?? []).Count == 0)
        {
            html.Append(Section("Engineering advice"))
                .Append("<p>None. VisionIQ does not guess when the history does not support advice.</p>");
            return;
        }

        if (confirmed.Count == 0)
        {
            html.Append(Section("Engineering advice"))
                .Append("<p>None confirmed. A second review questioned every item (listed below).</p>");
            return;
        }

        var evidence = (brief.Evidence ?? []).ToDictionary(e => e.Id, StringComparer.Ordinal);
        html.Append(Section("Engineering advice"));
        AppendAdviceTable(html, confirmed, evidence, disputes);
    }

    /// <summary>Advice a second review questioned: kept for transparency, apart from the advice to act on.</summary>
    private static void AppendDisputed(StringBuilder html, BriefDocument brief, ILookup<string, BriefDisagreement> disputes)
    {
        var items = (brief.Advice ?? []).Where(a => disputes.Contains(a.AdviceId)).ToList();
        if (items.Count == 0)
        {
            return;
        }

        var evidence = (brief.Evidence ?? []).ToDictionary(e => e.Id, StringComparer.Ordinal);
        html.Append(Section("Not confirmed by a second review"))
            .Append("<p><i>Shown for transparency; treat with care.</i></p>");
        AppendAdviceTable(html, items, evidence, disputes);
    }

    private static void AppendFooter(StringBuilder html, BriefTarget target, bool canRateAdvice)
    {
        html.Append("<hr><br><p>");
        if (canRateAdvice)
        {
            html.Append("<b>Was this brief useful?</b> Rate the advice by replying on this ticket, one line per item: ")
                .Append("<code>ADV-001 accepted</code>, <code>ADV-002 rejected: why</code>, ")
                .Append("<code>ADV-003 modified: what you did instead</code> or <code>ADV-004 n/a</code>. ")
                .Append("It is feedback only: VisionIQ records it to learn which advice helps. It does not create a pull request, ")
                .Append("start a run or mark the advice as correct.</p><p>");
        }

        html.Append("<small>Generated by VisionIQ &middot; run <code>").Append(target.RunId.ToString("D")).Append("</code> &middot; ticket revision ")
            .Append(target.TicketRevision.ToString(CultureInfo.InvariantCulture)).Append("</small></p>");
    }

    /// <summary>
    /// ENH-01: the eight sections of master design 8.5, numbered and in order. A section nothing supported is shown
    /// as missing: it is never filled in, and never dropped, so the engineer sees what the history does not cover.
    /// </summary>
    private static bool AppendGuidance(StringBuilder html, BriefDocument brief)
    {
        // Stored documents may be incomplete or malformed. Never let them reorder sections,
        // attach an advice item to another section, or claim unsupported advice as covered.
        var advice = (brief.Advice ?? [])
            .Where(a => !string.IsNullOrWhiteSpace(a.AdviceId))
            .GroupBy(a => a.AdviceId, StringComparer.Ordinal)
            .ToDictionary(group => group.Key, group => group.First(), StringComparer.Ordinal);
        var evidence = (brief.Evidence ?? [])
            .Where(e => !string.IsNullOrWhiteSpace(e.Id))
            .GroupBy(e => e.Id, StringComparer.Ordinal)
            .ToDictionary(group => group.Key, group => group.First(), StringComparer.Ordinal);
        var disputes = (brief.Disagreements ?? []).ToLookup(d => d.AdviceId, StringComparer.Ordinal);
        var sections = (brief.Guidance ?? [])
            .Where(s => !string.IsNullOrWhiteSpace(s.Section))
            .GroupBy(s => s.Section, StringComparer.Ordinal)
            .ToDictionary(group => group.Key, group => group.First(), StringComparer.Ordinal);
        var body = new StringBuilder();
        var covered = 0;
        for (var index = 0; index < EnhancementSections.Length; index++)
        {
            var (code, title) = EnhancementSections[index];
            sections.TryGetValue(code, out var section);
            var items = (section?.AdviceIds ?? [])
                .Distinct(StringComparer.Ordinal)
                .Where(id => advice.TryGetValue(id, out var item)
                    && string.Equals(item.Section, code, StringComparison.Ordinal)
                    && item.EvidenceIds is { Count: > 0 }
                    && item.EvidenceIds.All(evidence.ContainsKey))
                .Select(id => advice[id])
                .ToList();
            body.Append("<p><b>").Append((index + 1).ToString(CultureInfo.InvariantCulture)).Append(". ")
                .Append(Encode(title)).Append("</b>");
            if (items.Count == 0)
            {
                body.Append(" &mdash; <i>missing</i></p>");
                continue;
            }

            covered++;
            body.Append("</p><ul>");
            foreach (var item in items)
            {
                AppendItem(body, item, evidence, disputes);
            }

            body.Append("</ul>");
        }

        html.Append(Section("Guidance")).Append("<p>").Append(covered.ToString(CultureInfo.InvariantCulture))
            .Append(" of ").Append(EnhancementSections.Length.ToString(CultureInfo.InvariantCulture))
            .Append(" sections are supported by the history found.");
        if (covered < EnhancementSections.Length)
        {
            html.Append(" A section marked <i>missing</i> has no supporting evidence: VisionIQ does not fill it with a guess.");
        }

        html.Append("</p>").Append(body);
        return covered > 0;
    }

    private static void AppendItem(
        StringBuilder html, BriefAdvice item, Dictionary<string, BriefEvidence> evidence,
        ILookup<string, BriefDisagreement> disputes)
    {
        html.Append("<li><b>").Append(Encode(item.AdviceId)).Append(" &middot; ").Append(KindLabel(item.Kind))
            .Append("</b><br>").Append(Encode(item.Statement)).Append("<br>Supporting evidence: ")
            .Append(Sources(item, evidence));
        if (string.Equals(item.EvidenceState, "UNVERIFIED", StringComparison.Ordinal))
        {
            html.Append(" &middot; not yet verified");
        }

        foreach (var dispute in disputes[item.AdviceId])
        {
            html.Append("<br><i>A second review found this ").Append(Encode(dispute.Verdict)).Append(": ")
                .Append(Encode(dispute.Reason)).Append("</i>");
        }

        html.Append("</li>");
    }

    /// <summary>Advice as one table row per item: id, kind, the advice and its sources.</summary>
    private static void AppendAdviceTable(
        StringBuilder html, IEnumerable<BriefAdvice> items, Dictionary<string, BriefEvidence> evidence,
        ILookup<string, BriefDisagreement> disputes)
    {
        var rows = items.ToList();
        // Said once: repeated in every row it wrapped over three lines (seen on a real ticket).
        if (rows.Count > 0 && rows.All(item => string.Equals(item.EvidenceState, "UNVERIFIED", StringComparison.Ordinal)))
        {
            html.Append("<p><i>Historical evidence links are not yet verified. Check applicability to the current ticket.</i></p>");
        }

        // Two columns: in a column of its own the advice id wrapped ("ADV-" / "001").
        html.Append("<table><tr><th>Advice</th><th>Evidence</th></tr>");
        foreach (var item in rows)
        {
            html.Append("<tr><td><b>").Append(Encode(item.AdviceId)).Append("</b> &middot; ").Append(KindCell(item.Kind))
                .Append("<br>").Append(Encode(item.Statement));
            foreach (var dispute in disputes[item.AdviceId])
            {
                html.Append("<br><i>A second review found this ").Append(Encode(dispute.Verdict)).Append(": ")
                    .Append(Encode(dispute.Reason)).Append("</i>");
            }

            html.Append("</td><td>").Append(Sources(item, evidence));
            if (string.Equals(item.EvidenceState, "UNVERIFIED", StringComparison.Ordinal) &&
                !rows.All(other => string.Equals(other.EvidenceState, "UNVERIFIED", StringComparison.Ordinal)))
            {
                html.Append(" <small>(not yet verified)</small>");
            }

            html.Append("</td></tr>");
        }

        html.Append("</table>");
    }

    private static string Sources(BriefAdvice item, Dictionary<string, BriefEvidence> evidence) =>
        string.Join(", ", (item.EvidenceIds ?? []).Select(id =>
            evidence.TryGetValue(id, out var source) ? Link(source.Url, id) : Encode(id)));

    private static void AppendScope(StringBuilder html, IReadOnlyList<BriefScopeItem> scope)
    {
        if (scope.Count == 0)
        {
            return;
        }

        html.Append(Section("Potentially affected files"))
            .Append("<p><i>Investigation leads, not confirmed root-cause locations. Historical files were changed by past fixes of similar tickets.</i></p>")
            .Append("<table><tr><th>File</th><th>Folder</th><th>Basis</th></tr>");
        foreach (var item in scope.Take(MaxScope))
        {
            var path = item.Path.Replace('\\', '/');
            var slash = path.TrimEnd('/').LastIndexOf('/');
            var name = slash < 0 ? path : path[(slash + 1)..];
            html.Append("<tr><td><b>").Append(Encode(name)).Append("</b></td><td>");
            if (slash >= 0)
            {
                html.Append(Encode(path[..(slash == 0 ? 1 : slash)]));
            }

            html.Append("</td><td>")
                .Append(item.Basis == "named_in_ticket" ? "Named in ticket" : "Historical fix")
                .Append("</td></tr>");
        }

        html.Append("</table>");
        if (scope.Count > MaxScope)
        {
            html.Append("<p><i>Showing ").Append(MaxScope.ToString(CultureInfo.InvariantCulture))
                .Append(" of ").Append(scope.Count.ToString(CultureInfo.InvariantCulture)).Append(" files.</i></p>");
        }
    }

    private static void AppendEvidence(StringBuilder html, IReadOnlyList<BriefEvidence> evidence, HashSet<string> used)
    {
        if (evidence.Count == 0)
        {
            return;
        }

        var shown = evidence.Take(MaxEvidence).ToList();
        var primary = shown.Where(e => used.Contains(e.Id)).ToList();
        var other = shown.Where(e => !used.Contains(e.Id)).ToList();
        html.Append(Section("Supporting evidence")).Append("<ul>");
        if (primary.Count == 0)
        {
            other.ForEach(item => AppendEvidenceItem(html, item, shorten: false));
        }
        else
        {
            primary.ForEach(item => AppendEvidenceItem(html, item, shorten: false));
            if (other.Count > 0)
            {
                html.Append("</ul><p><b>Other matches</b> (found by the search, not used by the advice)</p><ul>");
                other.ForEach(item => AppendEvidenceItem(html, item, shorten: true));
            }
        }

        if (evidence.Count > MaxEvidence)
        {
            html.Append("<li>and ").Append((evidence.Count - MaxEvidence).ToString(CultureInfo.InvariantCulture))
                .Append(" more</li>");
        }

        html.Append("</ul>");
    }

    private static void AppendEvidenceItem(StringBuilder html, BriefEvidence item, bool shorten)
    {
        var title = item.Title ?? string.Empty;
        if (shorten && title.Length > MaxOtherTitle)
        {
            title = title[..(MaxOtherTitle - 1)].TrimEnd() + "\u2026";
        }

        html.Append("<li>").Append(Link(item.Url, item.Id + " \u2014 " + title))
            .Append("<br><small>").Append(Encode(EvidenceKind(item.Kind))).Append(" &middot; ")
            .Append(item.Relevance == "strong" ? "strong match" : "related").Append("</small>");
        foreach (var note in item.Notes ?? [])
        {
            html.Append("<br><i>").Append(Encode(note)).Append("</i>");
        }

        html.Append("</li>");
    }

    private static void AppendLimits(StringBuilder html, BriefDocument brief)
    {
        var limits = brief.Limitations ?? [];
        if (limits.Count == 0)
        {
            return;
        }

        html.Append(Section("Limitations")).Append("<ul>");
        foreach (var limit in limits)
        {
            html.Append("<li>").Append(Encode(limit)).Append("</li>");
        }

        html.Append("</ul>");
    }

    private static string Finish(StringBuilder html, BriefTarget target)
    {
        // Kept in the comment for VisionIQ to find, hidden from readers (Azure DevOps keeps this style).
        var marker = "<span style=\"display:none\">" + Marker(target.RunId) + " result=" + target.ResultId.ToString("D") + "</span>";
        const string note = "<p><i>(shortened)</i></p>";
        if (html.Length + marker.Length > MaxLength)
        {
            // Cut only after a complete top-level block, including a table with nested lists.
            // All block tags are renderer-owned; source text is HTML-encoded.
            var text = html.ToString(0, MaxLength - marker.Length - note.Length);
            var depth = 0;
            var cut = 0;
            foreach (Match tag in Regex.Matches(text, @"</?(?:table|ul|p|h3|h4)>", RegexOptions.CultureInvariant))
            {
                depth += tag.Value[1] == '/' ? -1 : 1;
                if (depth == 0)
                {
                    cut = tag.Index + tag.Length;
                }
            }

            html.Length = cut;
            html.Append(note);
        }

        return html.Append(marker).ToString();
    }

    // Azure DevOps drops a heading's margin, so a blank line keeps the title off the rule.
    private static string Section(string title) => "<hr><br><h4><b>" + Encode(title) + "</b></h4>";

    // "work_item_current" is the current state of a work item; readers only need the kind.
    private static string EvidenceKind(string kind) =>
        (kind.EndsWith("_current", StringComparison.Ordinal) ? kind[..^"_current".Length] : kind).Replace('_', ' ');

    private static string Explain(string reason) =>
        Reasons.TryGetValue(reason, out var text) ? text : reason.Replace('_', ' ');

    private static string KindLabel(string kind) => kind switch
    {
        "RISK" => "RISK",
        "DO" => "DO",
        "DONT" => "DON&#39;T",
        "APPROACH" => "APPROACH",
        _ => "NOTE",
    };

    private static string KindCell(string kind) => kind switch
    {
        "RISK" => "⚠️ Risk",
        "DO" => "✅ Do",
        "DONT" => "⛔ Don&#39;t",
        "APPROACH" => "\U0001F9ED Approach",
        _ => "\U0001F4DD Note",
    };

    // Azure DevOps comments keep no colours, so the band is marked with a coloured circle.
    private static string RiskBadge(string band) => band switch
    {
        "HIGH" => "\U0001F534 <b>High risk</b>",
        "MODERATE" => "\U0001F7E0 <b>Moderate risk</b>",
        "LOW" => "\U0001F7E2 <b>Low risk</b>",
        _ => "\u26AA <b>Not enough data for risk</b>",
    };

    /// <summary>Compact summary table, with labels separate from values.</summary>
    private static void AppendFigures(StringBuilder html, BriefDocument brief)
    {
        var fixes = (brief.Risk.Factors ?? []).FirstOrDefault(f => f.Code == "recent_fixes");
        var hasFixCount = fixes is { Missing: false, Value: not null };
        html.Append("<table><tr><th>Evidence items</th><th>Advice items</th>");
        if (hasFixCount)
        {
            html.Append("<th>Past defect fixes in these files</th>");
        }

        html.Append("</tr><tr><td><b>").Append((brief.Evidence ?? []).Count.ToString(CultureInfo.InvariantCulture))
            .Append("</b></td><td><b>").Append((brief.Advice ?? []).Count.ToString(CultureInfo.InvariantCulture)).Append("</b></td>");
        if (hasFixCount && fixes?.Value is { } count)
        {
            html.Append("<td><b>").Append(count.ToString(CultureInfo.InvariantCulture)).Append("</b></td>");
        }

        html.Append("</tr></table>");
    }

    /// <summary>An anchor for an http(s) URL, else just the encoded text: other schemes never become links.</summary>
    private static string Link(string? url, string text) =>
        Uri.TryCreate(url, UriKind.Absolute, out var uri) && (uri.Scheme == Uri.UriSchemeHttps || uri.Scheme == Uri.UriSchemeHttp)
            ? "<a href=\"" + Encode(uri.AbsoluteUri) + "\">" + Encode(text) + "</a>"
            : Encode(text);

    private static string Encode(string? text) => WebUtility.HtmlEncode(text ?? string.Empty);
}
