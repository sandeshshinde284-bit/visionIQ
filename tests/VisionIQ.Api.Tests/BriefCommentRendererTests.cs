using System.Text.Json;
using System.Text.Json.Nodes;
using Json.Schema;
using VisionIQ.Api.Features.Briefs;
using static VisionIQ.Api.Tests.BriefTestData;

namespace VisionIQ.Api.Tests;

/// <summary>S13-04: the ticket comment shows status, risk, advice ids and sources, and never trusts brief text.</summary>
public sealed class BriefCommentRendererTests
{
    // The shared brief contract, loaded once: the schema library does not allow one schema id to be registered twice.
    private static readonly JsonSchema BriefSchema = JsonSchema.FromText(File.ReadAllText(
        Path.Combine(EventContractTests.ContractsDirectory, "..", "briefs", "brief.v1.schema.json")));

    private static string Render(string state = "PUBLISHED", params string[] reasons) =>
        BriefCommentRenderer.Render(Target(state, reasons), BriefDocument.Parse(Brief(state).ToJsonString()));

    [Fact]
    public void The_test_brief_is_a_valid_version_1_brief()
    {
        // Parity with Intelligence: the document these tests render must match the shared schema.
        var result = BriefSchema.Evaluate(JsonDocument.Parse(Brief().ToJsonString()).RootElement);

        Assert.True(result.IsValid);
    }

    [Fact]
    public void The_comment_carries_the_run_id_the_status_and_the_risk_band()
    {
        var html = Render();

        Assert.Contains("<b>VisionIQ brief</b> &middot; Published &middot; Risk: <b>Moderate</b>", html, StringComparison.Ordinal);
        Assert.Contains("Run <code>7c9e6679-7425-40de-944b-e07fc1f90ae7</code> &middot; ticket revision 7", html, StringComparison.Ordinal);
        Assert.Contains("2 defect fix(es) changed these files in the last 90 days", html, StringComparison.Ordinal);
        Assert.EndsWith(
            "<p><small>visioniq-brief run=7c9e6679-7425-40de-944b-e07fc1f90ae7 result=3f2504e0-4f89-41d3-9a0c-0305e82c3301</small></p>",
            html,
            StringComparison.Ordinal);
    }

    [Fact]
    public void Every_advice_item_shows_its_id_kind_and_a_link_to_its_source()
    {
        var html = Render();

        Assert.Contains(
            "<li><b>ADV-001</b> [Approach] Make the payment retry idempotent before changing the printer. <i>Source: " +
            "<a href=\"https://dev.azure.com/contoso/Payments%20Core/_workitems/edit/101\">E1</a></i></li>",
            html,
            StringComparison.Ordinal);
        Assert.Contains("<b>ADV-002</b> [Don&#39;t]", html, StringComparison.Ordinal);
        Assert.Contains("A second review found this conflicting: E2 only says the fix was merged.", html, StringComparison.Ordinal);
        Assert.Contains("<code>ADV-001 accepted</code>", html, StringComparison.Ordinal); // how to rate, inside ADO
    }

    [Fact]
    public void Risk_factors_show_their_counts_and_missing_data_is_not_shown_as_zero()
    {
        var html = Render();

        Assert.Contains(
            "<li>Defect fixes that changed these files in the last 90 days: <b>2</b>" +
            "<ul><li>ticket 101: PR 201</li><li>ticket 102: PR 202 (reverted)</li></ul></li>",
            html,
            StringComparison.Ordinal);
        // Missing data is never a count: it is listed once, as not available.
        Assert.Contains("<li><i>Not available:</i> Areas flagged by the latest hotspot sweep</li>", html, StringComparison.Ordinal);
        Assert.DoesNotContain("<b>no data</b>", html, StringComparison.Ordinal);
    }

    [Fact]
    public void Text_from_tickets_and_commits_cannot_inject_markup_or_script_links()
    {
        var html = Render();

        Assert.DoesNotContain("<script>", html, StringComparison.OrdinalIgnoreCase);
        Assert.Contains("Duplicate receipt &lt;script&gt;alert(1)&lt;/script&gt;", html, StringComparison.Ordinal);
        Assert.Contains("fix &lt;b&gt;as is&lt;/b&gt;", html, StringComparison.Ordinal);
        Assert.DoesNotContain("javascript:", html, StringComparison.OrdinalIgnoreCase); // not a link, and not echoed
        Assert.Contains("<li>E3 &mdash; Commit 9f1c2ab: raise printer timeout", html, StringComparison.Ordinal);
    }

    [Fact]
    public void Scope_evidence_notes_and_limits_are_listed()
    {
        var html = Render();

        Assert.Contains("<code>RetryPolicy.cs</code> (named in the ticket)", html, StringComparison.Ordinal);
        Assert.Contains("<code>/src/Kiosk/ReceiptPrinter.cs</code> (changed by past fixes of similar tickets)", html, StringComparison.Ordinal);
        Assert.Contains("(work item current, strong match)<br><i>A fix linked to this ticket was later reverted.</i>", html, StringComparison.Ordinal);
        Assert.Contains("<b>Limits of this brief</b>", html, StringComparison.Ordinal);
        Assert.Contains("It was treated as data and not followed.", html, StringComparison.Ordinal);
    }

    [Theory]
    [InlineData("PARTIAL", "weak_evidence", "Partial because the matching history is thin, so treat the advice with care.")]
    [InlineData("PARTIAL", "llm_budget_exhausted", "Partial because the analysis budget ran out before advice could be written.")]
    [InlineData("BLOCKED", "some_new_reason", "Blocked because some new reason.")]
    public void Partial_and_blocked_briefs_say_why(string state, string reason, string expected)
    {
        var html = Render(state, reason);

        Assert.Contains("&middot; " + (state == "PARTIAL" ? "Partial" : "Blocked"), html, StringComparison.Ordinal);
        Assert.Contains("<p><i>" + expected + "</i></p>", html, StringComparison.Ordinal);
    }

    [Fact]
    public void A_brief_without_advice_says_so_and_offers_nothing_to_rate()
    {
        var brief = Brief("PARTIAL");
        brief["advice"] = new System.Text.Json.Nodes.JsonArray();

        var html = BriefCommentRenderer.Render(
            Target("PARTIAL", "no_supported_advice"), BriefDocument.Parse(brief.ToJsonString()));

        Assert.Contains("<b>Advice</b>: none. VisionIQ does not guess", html, StringComparison.Ordinal);
        Assert.DoesNotContain("Rate the advice", html, StringComparison.Ordinal);
        Assert.Contains("no advice was supported by its sources", html, StringComparison.Ordinal);
    }

    [Fact]
    public void A_run_without_a_stored_brief_still_gets_its_status_and_marker()
    {
        var html = BriefCommentRenderer.Render(Target("BLOCKED", "ticket_not_readable"), null);

        Assert.Contains("&middot; Blocked</div>", html, StringComparison.Ordinal);
        Assert.Contains("Run <code>" + RunId.ToString("D") + "</code>", html, StringComparison.Ordinal);
        Assert.Contains("No brief is available for this run.", html, StringComparison.Ordinal);
        Assert.Contains(BriefCommentRenderer.Marker(RunId), html, StringComparison.Ordinal);
    }

    [Theory]
    [InlineData("{}")]
    [InlineData("not json")]
    [InlineData("""{"schema_version": 2, "state": "PUBLISHED", "ticket": {"project": "p", "id": "1", "revision": 1}, "risk": {"band": "LOW", "explanation": "x"}}""")]
    [InlineData("""{"schema_version": 1, "state": "PUBLISHED", "ticket": {"project": "p", "id": "1", "revision": 1}}""")]
    public void A_brief_this_service_cannot_read_is_not_rendered(string json)
    {
        Assert.Null(BriefDocument.Parse(json));
    }

    // ---- ENH-01: enhancement guidance (master design 8.5) ---------------------------------------------------

    private static readonly (string Code, string Title)[] Sections =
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

    /// <summary>The test brief as an enhancement: ADV-001 in "related past changes", ADV-002 in "do / don't".</summary>
    private static JsonObject Guidance(bool withAdvice = true)
    {
        var brief = Brief();
        brief["kind"] = "enhancement";
        var placed = new Dictionary<string, string>(StringComparer.Ordinal);
        if (withAdvice)
        {
            placed["related_past_changes"] = "ADV-001";
            placed["do_and_dont"] = "ADV-002";
            brief["advice"]![0]!["section"] = "related_past_changes";
            brief["advice"]![1]!["section"] = "do_and_dont";
        }
        else
        {
            brief["advice"] = new JsonArray();
            brief["disagreements"] = new JsonArray();
        }

        var sections = new JsonArray();
        foreach (var (code, title) in Sections)
        {
            var ids = new JsonArray();
            if (placed.TryGetValue(code, out var id))
            {
                ids.Add(id);
            }

            sections.Add(new JsonObject
            {
                ["section"] = code,
                ["title"] = title,
                ["status"] = ids.Count > 0 ? "covered" : "missing",
                ["advice_ids"] = ids,
            });
        }

        brief["guidance"] = sections;
        return brief;
    }

    private static string RenderGuidance(JsonObject brief, string state = "PUBLISHED", params string[] reasons) =>
        BriefCommentRenderer.Render(Target(state, reasons), BriefDocument.Parse(brief.ToJsonString()));

    [Fact]
    public void The_enhancement_test_brief_is_a_valid_version_1_brief()
    {
        var result = BriefSchema.Evaluate(JsonDocument.Parse(Guidance().ToJsonString()).RootElement);

        Assert.True(result.IsValid);
    }

    [Fact]
    public void An_enhancement_gets_guidance_in_eight_numbered_sections()
    {
        var html = RenderGuidance(Guidance());

        Assert.Contains("<b>VisionIQ enhancement guidance</b> &middot; Published &middot; Risk: <b>Moderate</b>", html, StringComparison.Ordinal);
        Assert.Contains("<b>Guidance</b> &mdash; 2 of 8 sections are supported by the history found.", html, StringComparison.Ordinal);
        // Each item keeps its advice id, kind and source link, under the section it belongs to.
        Assert.Contains("<p><b>4. Related past changes</b></p><ul><li><b>ADV-001</b> [Approach] ", html, StringComparison.Ordinal);
        Assert.Contains("<p><b>5. Do / don&#39;t</b></p><ul><li><b>ADV-002</b> [Don&#39;t] ", html, StringComparison.Ordinal);
        Assert.Contains("A second review found this conflicting", html, StringComparison.Ordinal);
        Assert.DoesNotContain("<p><b>Advice</b></p>", html, StringComparison.Ordinal);
        Assert.Contains("Rate the advice", html, StringComparison.Ordinal);
    }

    [Fact]
    public void A_section_nothing_supports_is_shown_as_missing_and_never_dropped()
    {
        var html = RenderGuidance(Guidance());

        foreach (var (number, title) in new[]
                 {
                     (1, "Acceptance-criteria gaps"), (2, "Contracts and APIs touched"),
                     (3, "Deployment and migration risk"), (6, "Recommended sequence"), (7, "Tests to add"),
                     (8, "Reviewer decisions"),
                 })
        {
            Assert.Contains($"<p><b>{number}. {title}</b> &mdash; <i>missing</i></p>", html, StringComparison.Ordinal);
        }

        Assert.Contains("VisionIQ does not fill it with a guess", html, StringComparison.Ordinal);
    }

    [Fact]
    public void Guidance_with_nothing_supported_lists_all_eight_as_missing_and_offers_nothing_to_rate()
    {
        var html = RenderGuidance(Guidance(withAdvice: false), "PARTIAL", "no_supported_advice");

        Assert.Contains("<b>Guidance</b> &mdash; 0 of 8 sections are supported by the history found.", html, StringComparison.Ordinal);
        Assert.Equal(8, html.Split("&mdash; <i>missing</i></p>", StringSplitOptions.None).Length - 1);
        Assert.DoesNotContain("Rate the advice", html, StringComparison.Ordinal);
    }

    [Fact]
    public void An_advice_id_a_section_names_but_the_brief_does_not_have_is_not_shown()
    {
        var brief = Guidance();
        brief["guidance"]![0]!["advice_ids"] = new JsonArray("ADV-099");
        brief["guidance"]![0]!["status"] = "covered";

        var html = RenderGuidance(brief);

        Assert.Contains("<p><b>1. Acceptance-criteria gaps</b> &mdash; <i>missing</i></p>", html, StringComparison.Ordinal);
        Assert.DoesNotContain("ADV-099", html, StringComparison.Ordinal);
    }

    [Fact]
    public void Malformed_enhancement_guidance_is_rendered_in_canonical_order_without_unsupported_advice()
    {
        var brief = Guidance();
        // Reverse and rename the persisted sections. Stored labels must never define the ADO output.
        var reversed = brief["guidance"]!.AsArray().Reverse()
            .Select(section =>
            {
                var copy = section!.DeepClone();
                copy["title"] = "Wrong title";
                return copy;
            }).ToArray();
        brief["guidance"] = new JsonArray(reversed);
        // Put an item in a section to which it does not belong.
        brief["guidance"]![0]!["advice_ids"] = new JsonArray("ADV-001");
        // Duplicate a section and an advice id: renderer must not throw.
        brief["guidance"]!.AsArray().Add(brief["guidance"]![0]!.DeepClone());

        var html = RenderGuidance(brief);

        Assert.Contains("<b>Guidance</b> &mdash; 2 of 8 sections", html, StringComparison.Ordinal);
        Assert.True(html.IndexOf("1. Acceptance-criteria gaps", StringComparison.Ordinal)
            < html.IndexOf("8. Reviewer decisions", StringComparison.Ordinal));
        Assert.Contains("4. Related past changes", html, StringComparison.Ordinal);
        Assert.DoesNotContain("Wrong title", html, StringComparison.Ordinal);
        Assert.Equal(1, html.Split("ADV-001</b>", StringSplitOptions.None).Length - 1);
    }

    [Fact]
    public void Missing_guidance_on_an_enhancement_does_not_fall_back_to_defect_advice()
    {
        var brief = Guidance();
        brief.Remove("guidance");

        var html = RenderGuidance(brief);

        Assert.Contains("VisionIQ enhancement guidance", html, StringComparison.Ordinal);
        Assert.Contains("0 of 8 sections", html, StringComparison.Ordinal);
        Assert.DoesNotContain("<p><b>Advice</b></p>", html, StringComparison.Ordinal);
        Assert.DoesNotContain("Rate the advice", html, StringComparison.Ordinal);
    }

    [Fact]
    public void An_item_referenced_in_the_wrong_section_is_not_rendered_as_supported()
    {
        var brief = Guidance();
        brief["guidance"]![0]!["advice_ids"] = new JsonArray("ADV-001");
        var html = RenderGuidance(brief);

        Assert.Contains("1. Acceptance-criteria gaps</b> &mdash; <i>missing</i>", html, StringComparison.Ordinal);
        Assert.Equal(1, html.Split("ADV-001</b>", StringSplitOptions.None).Length - 1);
    }

    [Fact]
    public void A_defect_brief_is_rendered_as_before_when_it_states_its_kind()
    {
        var brief = Brief();
        brief["kind"] = "defect";
        brief["guidance"] = new JsonArray();

        var html = RenderGuidance(brief);

        Assert.Contains("<b>VisionIQ brief</b> &middot; Published", html, StringComparison.Ordinal);
        Assert.Contains("<p><b>Advice</b></p><ul>", html, StringComparison.Ordinal);
        Assert.DoesNotContain("enhancement guidance", html, StringComparison.Ordinal);
    }

    [Fact]
    public void A_newer_brief_with_extra_fields_still_renders()
    {
        var brief = Brief();
        brief["a_field_added_later"] = "ignored";

        Assert.NotNull(BriefDocument.Parse(brief.ToJsonString()));
    }

    // ---- Layout: what to act on first, background after it, run details last ------------------------------------

    [Fact]
    public void The_comment_opens_with_a_one_sentence_summary_then_the_advice()
    {
        var html = Render();

        var summary = html.IndexOf(
            "<p><i>2 defect fix(es) changed these files in the last 90 days, 1 of them later reverted.</i></p>", StringComparison.Ordinal);
        Assert.True(summary > 0);
        Assert.True(summary < html.IndexOf("<p><b>Advice</b></p>", StringComparison.Ordinal));
    }

    [Fact]
    public void Sections_come_in_reading_order_and_run_details_are_last()
    {
        var html = Render();

        string[] order =
        [
            "<p><b>Advice</b></p>",
            "<b>Likely affected files</b>",
            "<b>Why the risk is Moderate</b>",
            "<b>Evidence used by the advice</b>",
            "<b>Other matches</b>",
            "<b>Not confirmed by a second review</b>",
            "<b>Limits of this brief</b>",
            "<b>Rate the advice</b>",
            "Run <code>",
        ];
        var positions = order.Select(text => html.IndexOf(text, StringComparison.Ordinal)).ToList();
        Assert.DoesNotContain(-1, positions);
        Assert.Equal(positions.OrderBy(p => p), positions);
    }

    [Fact]
    public void Advice_a_second_review_questioned_is_listed_apart_from_the_advice_to_act_on()
    {
        var html = Render();

        var advice = html.IndexOf("<p><b>Advice</b></p>", StringComparison.Ordinal);
        var disputed = html.IndexOf("<b>Not confirmed by a second review</b>", StringComparison.Ordinal);
        Assert.Equal(1, html.Split("<b>ADV-002</b>", StringSplitOptions.None).Length - 1);
        Assert.True(html.IndexOf("<b>ADV-002</b>", StringComparison.Ordinal) > disputed);
        Assert.True(html.IndexOf("<b>ADV-001</b>", StringComparison.Ordinal) is var first && first > advice && first < disputed);
    }

    [Fact]
    public void Evidence_the_advice_uses_comes_first_and_other_matches_are_shortened()
    {
        var brief = Brief();
        brief["evidence"]![2]!["title"] = "Commit 9f1c2ab: " + new string('a', 150);

        var html = RenderGuidance(brief);

        var used = html.IndexOf("<b>Evidence used by the advice</b>", StringComparison.Ordinal);
        var other = html.IndexOf("<b>Other matches</b>", StringComparison.Ordinal);
        Assert.True(used < html.IndexOf(">E1</a> &mdash;", StringComparison.Ordinal));
        Assert.True(html.IndexOf(">E1</a> &mdash;", StringComparison.Ordinal) < other);
        Assert.True(other < html.IndexOf(">E2</a> &mdash;", StringComparison.Ordinal));
        Assert.Contains("\u2026 (", html, StringComparison.Ordinal);
        Assert.DoesNotContain(new string('a', 150), html, StringComparison.Ordinal);
    }

    [Fact]
    public void A_reference_repeated_in_the_risk_factors_is_shown_once()
    {
        var brief = Brief();
        brief["risk"]!["factors"]![0]!["references"] = new JsonArray("ticket 101 -> PR 201", "ticket 101 -> PR 201", "ticket 101 -> PR 201");

        var html = RenderGuidance(brief);

        Assert.Contains("<b>2</b><ul><li>ticket 101: PR 201</li></ul></li>", html, StringComparison.Ordinal);
    }

    [Fact]
    public void Risk_references_are_grouped_per_ticket_and_capped()
    {
        var brief = Brief();
        var references = new JsonArray("ticket 101 -> PR 201", "ticket 101 -> commit abc123");
        for (var i = 2; i <= 8; i++)
        {
            references.Add($"ticket 10{i} -> PR 20{i}");
        }

        brief["risk"]!["factors"]![0]!["references"] = references;

        var html = RenderGuidance(brief);

        Assert.Contains("<li>ticket 101: PR 201, commit abc123</li>", html, StringComparison.Ordinal);
        Assert.Contains("<li>and 2 more</li>", html, StringComparison.Ordinal);
        Assert.DoesNotContain("ticket 108", html, StringComparison.Ordinal);
    }

    [Fact]
    public void Without_any_confirmed_advice_the_comment_says_so_and_still_lists_the_questioned_items()
    {
        var brief = Brief();
        brief["disagreements"]!.AsArray().Add(new JsonObject
        {
            ["advice_id"] = "ADV-001",
            ["drafted_by"] = "gemini",
            ["reviewed_by"] = "claude",
            ["verdict"] = "unsupported",
            ["reason"] = "E1 does not mention idempotency.",
        });

        var html = RenderGuidance(brief);

        Assert.Contains("<p><b>Advice</b>: none confirmed.", html, StringComparison.Ordinal);
        Assert.Contains("A second review found this unsupported: E1 does not mention idempotency.", html, StringComparison.Ordinal);
        Assert.Contains("<b>Rate the advice</b>", html, StringComparison.Ordinal);
    }
}
