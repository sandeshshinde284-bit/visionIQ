using VisionIQ.Api.Features.RunPage;

namespace VisionIQ.Api.Tests;

public sealed class ManualFixBaselineTests
{
    [Fact]
    public void The_query_asks_for_the_projects_bugs_resolved_since_the_day_within_the_area()
    {
        var wiql = AdoManualFixBaseline.BuildWiql(["Bug", "Defect"], new DateTimeOffset(2026, 9, 2, 10, 0, 0, TimeSpan.Zero), "Kiosk\\Rail's");

        Assert.Contains("[System.TeamProject] = @project", wiql, StringComparison.Ordinal);
        Assert.Contains("[System.WorkItemType] IN ('Bug', 'Defect')", wiql, StringComparison.Ordinal);
        Assert.Contains("[Microsoft.VSTS.Common.ResolvedDate] >= '2026-09-02'", wiql, StringComparison.Ordinal);
        Assert.Contains("[System.AreaPath] UNDER 'Kiosk\\Rail''s'", wiql, StringComparison.Ordinal);
        Assert.DoesNotContain("AreaPath", AdoManualFixBaseline.BuildWiql(["Bug"], DateTimeOffset.UnixEpoch, null), StringComparison.Ordinal);
    }

    [Fact]
    public void The_baseline_is_the_median_and_mean_of_activated_to_resolved()
    {
        var spans = new[] { TimeSpan.FromDays(1), TimeSpan.FromDays(3), TimeSpan.FromDays(2), TimeSpan.FromDays(10) };

        var baseline = AdoManualFixBaseline.Summarise(spans, "area", "Kiosk\\Rail")!;

        Assert.Equal(4, baseline["bugs"]!.GetValue<int>());
        Assert.Equal((long)TimeSpan.FromDays(2.5).TotalMilliseconds, baseline["median_ms"]!.GetValue<long>());
        Assert.Equal((long)TimeSpan.FromDays(4).TotalMilliseconds, baseline["mean_ms"]!.GetValue<long>());
        Assert.Equal(("area", "Kiosk\\Rail", AdoManualFixBaseline.Days),
            (baseline["scope"]!.GetValue<string>(), baseline["area"]!.GetValue<string>(), baseline["days"]!.GetValue<int>()));
        Assert.Null(AdoManualFixBaseline.Summarise([], "project", null));
    }

    [Fact]
    public async Task A_measured_baseline_from_the_setting_is_shown_as_it_is()
    {
        var measured = StaticManualFixBaseline.Parse("pr_hours:70;pr_bugs:70;resolved_hours:96.7;resolved_bugs:89;measured:2026-09-02..2026-12-01")!;
        var shown = await new StaticManualFixBaseline(measured).ReadAsync("Project", "1", CancellationToken.None);

        Assert.Equal(70L * 3_600_000, shown!["pr_median_ms"]!.GetValue<long>());
        Assert.Equal((long)(96.7 * 3_600_000), shown["median_ms"]!.GetValue<long>());
        Assert.Equal((70, 89), (shown["pr_bugs"]!.GetValue<int>(), shown["bugs"]!.GetValue<int>()));
        Assert.Equal(("static", "2026-09-02..2026-12-01"), (shown["scope"]!.GetValue<string>(), shown["measured"]!.GetValue<string>()));
        Assert.Null(StaticManualFixBaseline.Parse("pr_bugs:70"));
        Assert.Null(StaticManualFixBaseline.Parse(""));
    }

    [Fact]
    public async Task Without_azure_devops_access_there_is_no_baseline()
    {
        Assert.Null(await new NoManualFixBaseline().ReadAsync("Project", "117280", CancellationToken.None));
    }

    [Fact]
    public void The_run_page_has_the_comparison_card_and_the_total_tokens()
    {
        var html = RunPageHtml.Render("nonce");

        Assert.Contains("VisionIQ vs manual", html, StringComparison.Ordinal);
        Assert.Contains("active to first pull request", html, StringComparison.Ordinal);
        Assert.Contains("var allTokens = tokens + machineTokens", html, StringComparison.Ordinal);
        Assert.Contains("read from cache", html, StringComparison.Ordinal);
        // The proof's tile helper is the page's only one: the card has its own.
        Assert.DoesNotContain("var tile =", html, StringComparison.Ordinal);
        Assert.Contains("var manualTile = function", html, StringComparison.Ordinal);
    }
}
