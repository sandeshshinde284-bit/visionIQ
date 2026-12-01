using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.Logging.Abstractions;
using VisionIQ.Api.Features.Briefs;
using VisionIQ.Api.Features.Feedback;
using VisionIQ.Api.Features.RunPage;

namespace VisionIQ.Api.Tests;

/// <summary>
/// The status comment: one comment per run that follows the execution (started, brief posted, working on a fix,
/// pull request or none) and is rewritten only when the stage changes. Everything here uses fakes; no test
/// contacts a real ADO organization.
/// </summary>
public sealed class StatusCommentTests
{
    // A fresh key each run: no key-shaped literal in the repository for scanners to flag.
    private static readonly string SigningKey = Convert.ToHexString(RandomNumberGenerator.GetBytes(32));
    private static readonly Guid Run = Guid.Parse("11111111-2222-3333-4444-555555555555");
    private static readonly Guid FixRun = Guid.Parse("99999999-2222-3333-4444-555555555555");

    // ---- The stage, from what the workflow tables show ---------------------------------------------

    [Theory]
    [InlineData(null, false, null, null, "started")]
    [InlineData("pending", false, null, null, "started")]
    [InlineData("published", false, null, null, "brief_posted")]
    [InlineData("failed", false, null, null, "brief_failed")]
    [InlineData("published", true, null, null, "fix_running")]
    [InlineData("published", true, "pending", null, "fix_running")]
    [InlineData("published", true, "published", "38805", "pull_request:38805")]
    [InlineData("published", true, "skipped", null, "no_pull_request")]
    [InlineData("published", true, "failed", null, "pull_request_failed")]
    public void The_stage_is_the_furthest_step_the_run_has_reached(
        string? brief, bool fixRun, string? pullRequest, string? pullRequestId, string expected)
    {
        var stage = StatusStage.From(Snapshot(brief, fixRun, pullRequest, pullRequestId));

        Assert.Equal(expected, stage.Key);
    }

    [Fact]
    public void A_run_that_ended_with_nothing_more_to_deliver_is_shown_as_finished()
    {
        // FIX_PR_MODE=off: the fix run is answered and no pull request delivery is ever queued for it.
        var fixEnded = Snapshot("published", true, null, null) with { FixRunStatus = "completed", DefectReproduced = true };
        // The pipeline is switched off: the brief run is answered and no comment is queued for it.
        var briefEnded = Snapshot(null, false, null, null) with { BriefRunStatus = "completed" };

        Assert.Equal("fix_finished", StatusStage.From(fixEnded).Key);
        Assert.Contains("Fix run finished", StatusCommentRenderer.Render(fixEnded, StatusStage.From(fixEnded), null), StringComparison.Ordinal);
        Assert.Equal("brief_finished", StatusStage.From(briefEnded).Key);
        Assert.Contains("Analysis finished", StatusCommentRenderer.Render(briefEnded, StatusStage.From(briefEnded), null), StringComparison.Ordinal);
    }

    [Fact]
    public void A_reproduced_defect_is_a_stage_of_its_own_until_the_run_has_its_outcome()
    {
        var working = Snapshot("published", true, null, null) with { DefectReproduced = true };
        var opened = Snapshot("published", true, "published", "38805") with { DefectReproduced = true };

        Assert.Equal("defect_reproduced", StatusStage.From(working).Key);
        Assert.Contains(
            "A failing test now shows the defect.", StatusCommentRenderer.Render(working, StatusStage.From(working), null),
            StringComparison.Ordinal);
        Assert.Equal("pull_request:38805", StatusStage.From(opened).Key);
    }

    [Fact]
    public void A_draft_with_items_to_check_says_how_many_at_the_top()
    {
        var snapshot = Snapshot("published", true, "published", "38805") with { ToCheck = 2 };
        var stage = StatusStage.From(snapshot);

        var html = StatusCommentRenderer.Render(snapshot, stage, null);

        // A new count is a new stage, so the comment is written again.
        Assert.Equal("pull_request:38805.check2", stage.Key);
        // The stored stage's rule (status_comments.published_stage) allows one colon.
        Assert.Matches("^[a-z_]{1,32}(:[0-9A-Za-z_.-]{1,100})?$", stage.Key);
        Assert.StartsWith("<p><strong>VisionIQ &middot; Draft pull request ready for review (⚠️ 2 to check)</strong></p>", html, StringComparison.Ordinal);
        Assert.Contains("<p><strong>⚠️ 2 items need your attention before merging.</strong>", html, StringComparison.Ordinal);
        Assert.Equal("pull_request:38805", StatusStage.From(snapshot with { ToCheck = 0 }).Key);
    }

    [Fact]
    public void A_pull_request_id_that_is_not_a_plain_id_is_left_out_of_the_stage()
    {
        var stage = StatusStage.From(Snapshot("published", true, "published", "38805 <b>x</b>"));

        Assert.Equal("pull_request", stage.Key);
    }

    // ---- The comment text ----------------------------------------------------------------------------

    [Fact]
    public void The_comment_says_the_stage_links_the_run_page_and_carries_the_ticket_marker()
    {
        var snapshot = Snapshot("published", true, "published", "38805");
        var page = new Uri("https://visioniq.example/runs/" + Run.ToString("D") + "/token");

        var html = StatusCommentRenderer.Render(snapshot, StatusStage.From(snapshot), page);

        Assert.Contains("Draft pull request 38805 is ready for an engineer to review;", html, StringComparison.Ordinal);
        Assert.Contains("<strong>Draft pull request</strong> &mdash; ✅ Draft 38805", html, StringComparison.Ordinal);
        Assert.Contains("<strong>Fix and verification</strong> &mdash; ✅ Candidate prepared", html, StringComparison.Ordinal);
        Assert.DoesNotContain("<table", html, StringComparison.Ordinal);
        Assert.Contains(">▶ Track live execution</a>", html, StringComparison.Ordinal);
        Assert.Contains("href=\"" + page.AbsoluteUri + "\"", html, StringComparison.Ordinal);
        Assert.Contains("<span style=\"display:none\">visioniq-brief status=payments-core/4711 run=" + Run.ToString("D") + "</span>", html, StringComparison.Ordinal);
        Assert.StartsWith("<p><strong>VisionIQ &middot; Draft pull request ready for review</strong></p>", html, StringComparison.Ordinal);
    }

    [Theory]
    [InlineData(StatusStage.Started, "Analysis started", "⏳ In progress", "○ Pending")]
    [InlineData(StatusStage.BriefPosted, "Brief posted", "✅ Posted", "○ Pending")]
    [InlineData(StatusStage.FixRunning, "Fix in progress", "✅ Posted", "⏳ In progress")]
    [InlineData(StatusStage.DefectReproduced, "Defect reproduced", "✅ Posted", "⏳ Defect reproduced; checks in progress")]
    public void Active_status_comments_have_a_compact_layout_and_only_claim_the_known_stage(
        string kind, string headline, string brief, string fix)
    {
        var snapshot = Snapshot(null, false, null, null);
        var html = StatusCommentRenderer.Render(snapshot, new StatusStage(kind), null);

        Assert.StartsWith("<p><strong>VisionIQ &middot; " + headline + "</strong></p>", html, StringComparison.Ordinal);
        Assert.Contains("<strong>Engineering brief</strong> &mdash; " + brief + "<br>", html, StringComparison.Ordinal);
        Assert.Contains("<strong>Fix and verification</strong> &mdash; " + fix + "<br>", html, StringComparison.Ordinal);
        Assert.Contains("<strong>Draft pull request</strong> &mdash; ○ Pending", html, StringComparison.Ordinal);
        Assert.DoesNotContain("<table", html, StringComparison.Ordinal);
        Assert.DoesNotContain("<hr", html, StringComparison.Ordinal);
        Assert.Contains(Marker, html, StringComparison.Ordinal);
    }

    [Fact]
    public void Without_a_run_page_the_comment_has_no_link()
    {
        var snapshot = Snapshot(null, false, null, null);

        var html = StatusCommentRenderer.Render(snapshot, StatusStage.From(snapshot), null);

        Assert.Contains("Analysis started", html, StringComparison.Ordinal);
        Assert.DoesNotContain("<a ", html, StringComparison.Ordinal);
    }

    [Fact]
    public void An_enhancement_ticket_shows_no_fix_step()
    {
        var snapshot = Snapshot("published", false, null, null) with { TicketKind = "enhancement" };

        var html = StatusCommentRenderer.Render(snapshot, StatusStage.From(snapshot), null);

        Assert.Contains("The engineering brief is posted on this ticket.</p>", html, StringComparison.Ordinal);
        Assert.DoesNotContain("preparing a fix", html, StringComparison.Ordinal);
        Assert.DoesNotContain("Fix and verification", html, StringComparison.Ordinal);
        Assert.DoesNotContain("Draft pull request", html, StringComparison.Ordinal);
    }

    [Fact]
    public void The_status_comment_is_never_read_back_as_a_rating_or_taken_for_a_brief()
    {
        var snapshot = Snapshot("published", false, null, null);
        var html = StatusCommentRenderer.Render(snapshot, StatusStage.From(snapshot), null) + " ADV-001 accepted";

        // It carries the brief prefix, which the feedback parser skips...
        Assert.Empty(AdviceFeedbackParser.Parse(html));
        // ...but not the marker of any run's brief, which the brief publisher looks for.
        Assert.DoesNotContain("visioniq-brief run=", html, StringComparison.Ordinal);
    }

    // ---- Azure DevOps: update in place ---------------------------------------------------------------

    [Fact]
    public async Task The_known_comment_is_replaced_without_looking_for_another()
    {
        var handler = new FakeHandler(Reply("""{"id": 81}"""));

        var id = await Ado(handler).UpsertAsync("Payments Core", 4711, "<p>now</p>", Marker, "81", default);

        Assert.Equal("81", id);
        var sent = Assert.Single(handler.Requests);
        Assert.Equal(HttpMethod.Patch, sent.Method);
        Assert.EndsWith("/workItems/4711/comments/81?api-version=7.1-preview.4", sent.Uri, StringComparison.Ordinal);
        Assert.Equal("<p>now</p>", JsonNode.Parse(sent.Body!)!["text"]!.GetValue<string>());
    }

    [Fact]
    public async Task A_new_run_of_the_ticket_posts_its_own_status_comment_and_leaves_the_earlier_one()
    {
        var earlier = StatusCommentRenderer.Marker("payments-core", "4711", FixRun);
        var handler = new FakeHandler(
            Reply($$"""
                {"comments": [
                  {"id": 90, "text": "ADV-001 accepted"},
                  {"id": 85, "text": "<p>brief</p><p><small>visioniq-brief run={{Run}} result={{Run}}</small></p>"},
                  {"id": 81, "text": "<div>VisionIQ</div><p><small>{{earlier}}</small></p>"}
                ]}
                """),
            Reply("""{"id": 82}"""));

        var id = await Ado(handler).UpsertAsync("Payments Core", 4711, "<p>now</p>", Marker, null, default);

        Assert.Equal("82", id); // not the earlier run's comment, the brief or the engineer's reply
        Assert.Equal([HttpMethod.Get, HttpMethod.Post], handler.Requests.Select(r => r.Method));
    }

    [Fact]
    public async Task With_no_status_comment_on_the_ticket_one_is_posted()
    {
        var handler = new FakeHandler(Reply("""{"comments": []}"""), Reply("""{"id": 82}"""));

        var id = await Ado(handler).UpsertAsync("Payments Core", 4711, "<p>now</p>", Marker, null, default);

        Assert.Equal("82", id);
        Assert.Equal([HttpMethod.Get, HttpMethod.Post], handler.Requests.Select(r => r.Method));
    }

    [Fact]
    public async Task A_known_comment_that_is_gone_is_replaced_by_a_new_one()
    {
        var handler = new FakeHandler(
            Reply("{}", HttpStatusCode.NotFound),
            Reply("""{"comments": []}"""),
            Reply("""{"id": 83}"""));

        var id = await Ado(handler).UpsertAsync("Payments Core", 4711, "<p>now</p>", Marker, "81", default);

        Assert.Equal("83", id);
        Assert.Equal([HttpMethod.Patch, HttpMethod.Get, HttpMethod.Post], handler.Requests.Select(r => r.Method));
    }

    // ---- The worker ---------------------------------------------------------------------------------

    [Fact]
    public async Task A_comment_is_written_when_the_stage_changed_and_left_alone_when_it_did_not()
    {
        var store = new FakeStore(
            Snapshot(null, false, null, null),
            Snapshot("published", false, null, null) with { RunId = FixRun, TicketId = "4712", PublishedStage = "brief_posted" });
        var comments = new FakeComments(BriefPublishMode.Ado);

        Assert.Equal(1, await Reconciler(store, comments).ReconcileAsync());

        var upsert = Assert.Single(comments.Upserts);
        Assert.Equal(("Payments Core", 4711, (string?)null), (upsert.Project, upsert.WorkItemId, upsert.KnownCommentId));
        var published = Assert.Single(store.Published);
        Assert.Equal((Run, "started", "c-1", (string?)null), (published.RunId, published.Stage, published.CommentId, published.Body));
    }

    [Fact]
    public async Task The_link_in_the_comment_opens_that_run_and_no_other()
    {
        var store = new FakeStore(Snapshot(null, false, null, null));
        var comments = new FakeComments(BriefPublishMode.Ado);
        var page = new RunPageOptions(new Uri("https://visioniq.example/"), SigningKey, 14);

        await Reconciler(store, comments, page).ReconcileAsync();

        var token = RunPageToken.Create(SigningKey, "tenant-a", Run);
        Assert.Contains("https://visioniq.example/runs/" + Run.ToString("D") + "/" + token, comments.Upserts[0].Html, StringComparison.Ordinal);
        Assert.True(RunPageToken.IsValid(SigningKey, "tenant-a", Run, token));
        Assert.False(RunPageToken.IsValid(SigningKey, "tenant-a", FixRun, token));
        Assert.False(RunPageToken.IsValid(SigningKey, "tenant-b", Run, token));
        Assert.False(RunPageToken.IsValid(SigningKey + "x", "tenant-a", Run, token));
        Assert.False(RunPageToken.IsValid(SigningKey, "tenant-a", Run, null));
    }

    [Fact]
    public async Task In_record_mode_the_comment_is_kept_and_nothing_is_sent()
    {
        var store = new FakeStore(Snapshot(null, false, null, null));

        await new StatusCommentReconciler(
            store, new RecordingStatusCommentPublisher(), RunPageOptions.Disabled, PickupTestData.Policy,
            NullLogger<StatusCommentReconciler>.Instance).ReconcileAsync();

        var published = Assert.Single(store.Published);
        Assert.Equal("recorded", published.CommentId);
        Assert.Contains("Analysis started", published.Body!, StringComparison.Ordinal);
    }

    [Fact]
    public async Task The_claim_names_the_stage_that_was_read_so_a_stale_reading_cannot_overwrite_a_newer_one()
    {
        var store = new FakeStore(Snapshot("published", false, null, null) with { PublishedStage = "started", CommentId = "81" });

        await Reconciler(store, new FakeComments(BriefPublishMode.Ado)).ReconcileAsync();

        Assert.Equal((Run, "started"), Assert.Single(store.Claims));
    }

    [Fact]
    public async Task A_comment_id_kept_in_record_mode_is_not_sent_to_azure_devops()
    {
        var store = new FakeStore(Snapshot("published", false, null, null) with { PublishedStage = "started", CommentId = "recorded" });
        var comments = new FakeComments(BriefPublishMode.Ado);

        await Reconciler(store, comments).ReconcileAsync();

        Assert.Null(Assert.Single(comments.Upserts).KnownCommentId);
    }

    [Fact]
    public void Status_comments_need_brief_publishing_and_a_true_or_false_switch()
    {
        var services = new Microsoft.Extensions.DependencyInjection.ServiceCollection();

        Assert.Throws<InvalidOperationException>(() => services.AddBriefPublishing(
            Configuration(("STATUS_COMMENT_ENABLED", "true")), PickupTestData.Policy));
        Assert.Throws<InvalidOperationException>(() => services.AddBriefPublishing(
            Configuration(("STATUS_COMMENT_ENABLED", "yes"), ("BRIEF_PUBLISH_MODE", "record")), PickupTestData.Policy));

        services.AddBriefPublishing(
            Configuration(("STATUS_COMMENT_ENABLED", "true"), ("BRIEF_PUBLISH_MODE", "record")), PickupTestData.Policy);
        Assert.Contains(services, s => s.ServiceType == typeof(IStatusCommentStore));

        var off = new Microsoft.Extensions.DependencyInjection.ServiceCollection();
        off.AddBriefPublishing(Configuration(("BRIEF_PUBLISH_MODE", "record")), PickupTestData.Policy);
        Assert.DoesNotContain(off, s => s.ServiceType == typeof(IStatusCommentStore));
    }

    [Fact]
    public async Task A_comment_another_instance_is_writing_is_skipped()
    {
        var store = new FakeStore(Snapshot(null, false, null, null)) { Claimable = false };
        var comments = new FakeComments(BriefPublishMode.Ado);

        Assert.Equal(0, await Reconciler(store, comments).ReconcileAsync());
        Assert.Empty(comments.Upserts);
    }

    [Fact]
    public async Task A_failed_write_is_retried_later_and_a_refused_one_is_left_for_hours()
    {
        var store = new FakeStore(
            Snapshot(null, false, null, null),
            Snapshot(null, false, null, null) with { RunId = FixRun, TicketId = "4712" });
        var comments = new FakeComments(BriefPublishMode.Ado)
        {
            Failures =
            {
                [4711] = new BriefPublishException("ado_http_503", permanent: false),
                [4712] = new BriefPublishException("ado_comment_not_permitted", permanent: true),
            },
        };

        Assert.Equal(0, await Reconciler(store, comments).ReconcileAsync());

        Assert.Empty(store.Published);
        Assert.Equal(TimeSpan.FromSeconds(15), store.Deferred.Single(d => d.RunId == Run).Delay);
        Assert.True(store.Deferred.Single(d => d.RunId == FixRun).Delay >= TimeSpan.FromHours(1));
        Assert.All(store.Deferred, d => Assert.Matches("^[A-Za-z_0-9]{1,64}$", d.Reason));
    }

    [Fact]
    public async Task A_ticket_id_that_is_not_a_work_item_gets_no_comment()
    {
        var store = new FakeStore(Snapshot(null, false, null, null) with { TicketId = "DEV-12" });
        var comments = new FakeComments(BriefPublishMode.Ado);

        Assert.Equal(0, await Reconciler(store, comments).ReconcileAsync());

        Assert.Empty(comments.Upserts);
        Assert.Equal("ticket_id_not_a_work_item", Assert.Single(store.Deferred).Reason);
    }

    // ---- Configuration ------------------------------------------------------------------------------

    [Fact]
    public void The_run_page_is_off_unless_its_address_and_secret_are_both_set()
    {
        Assert.False(RunPageOptions.FromConfiguration(Configuration()).Enabled);
        Assert.Null(RunPageOptions.FromConfiguration(Configuration()).Link("tenant-a", Run));
        Assert.True(RunPageOptions.FromConfiguration(Configuration(
            ("RUN_PAGE_BASE_URL", "https://visioniq.example"), ("RUN_PAGE_SECRET", SigningKey))).Enabled);
        Assert.Throws<InvalidOperationException>(() => RunPageOptions.FromConfiguration(Configuration(
            ("RUN_PAGE_BASE_URL", "https://visioniq.example"))));
        Assert.Throws<InvalidOperationException>(() => RunPageOptions.FromConfiguration(Configuration(
            ("RUN_PAGE_BASE_URL", "http://visioniq.example"), ("RUN_PAGE_SECRET", SigningKey))));
        Assert.Throws<InvalidOperationException>(() => RunPageOptions.FromConfiguration(Configuration(
            ("RUN_PAGE_BASE_URL", "https://visioniq.example"), ("RUN_PAGE_SECRET", "too-short"))));
    }

    // ---- Helpers ------------------------------------------------------------------------------------

    private static string Marker => StatusCommentRenderer.Marker("payments-core", "4711", Run);

    private static StatusSnapshot Snapshot(string? brief, bool fixRun, string? pullRequest, string? pullRequestId) =>
        new(Run, "tenant-a", "payments-core", "4711", "defect", brief, fixRun ? FixRun : null,
            fixRun ? "requested" : null, pullRequest, pullRequestId, null, null);

    private static StatusCommentReconciler Reconciler(FakeStore store, FakeComments comments, RunPageOptions? page = null) =>
        new(store, comments, page ?? RunPageOptions.Disabled, PickupTestData.Policy, NullLogger<StatusCommentReconciler>.Instance);

    private static IConfiguration Configuration(params (string Key, string Value)[] values) =>
        new ConfigurationBuilder()
            .AddInMemoryCollection(values.Select(v => new KeyValuePair<string, string?>(v.Key, v.Value)))
            .Build();

    private static AdoCommentPublisher Ado(FakeHandler handler) =>
        new(new HttpClient(handler), new Uri("https://dev.azure.com/contoso/"), "bot-comment-token");

    private static HttpResponseMessage Reply(string json, HttpStatusCode status = HttpStatusCode.OK) =>
        new(status) { Content = new StringContent(json, Encoding.UTF8, "application/json") };

    private sealed record Upsert(string Project, int WorkItemId, string Html, string Marker, string? KnownCommentId);

    private sealed class FakeComments(BriefPublishMode mode) : IStatusCommentPublisher
    {
        public List<Upsert> Upserts { get; } = [];

        public Dictionary<int, Exception> Failures { get; } = [];

        public BriefPublishMode Mode => mode;

        public Task<string> UpsertAsync(
            string project, int workItemId, string html, string marker, string? knownCommentId, CancellationToken cancellationToken)
        {
            if (Failures.TryGetValue(workItemId, out var error))
            {
                throw error;
            }

            Upserts.Add(new Upsert(project, workItemId, html, marker, knownCommentId));
            return Task.FromResult(knownCommentId ?? "c-" + Upserts.Count.ToString(System.Globalization.CultureInfo.InvariantCulture));
        }
    }

    private sealed class FakeStore(params StatusSnapshot[] snapshots) : IStatusCommentStore
    {
        public bool Claimable { get; init; } = true;

        public List<(Guid RunId, string Stage, string CommentId, string? Body)> Published { get; } = [];

        public List<(Guid RunId, TimeSpan Delay, string Reason)> Deferred { get; } = [];

        public Task<IReadOnlyList<StatusSnapshot>> ReadAsync(TimeSpan window, int limit, CancellationToken cancellationToken) =>
            Task.FromResult<IReadOnlyList<StatusSnapshot>>(snapshots);

        public List<(Guid RunId, string? PublishedStage)> Claims { get; } = [];

        public Task<int?> ClaimAsync(Guid runId, TimeSpan lease, string? publishedStage, CancellationToken cancellationToken)
        {
            Claims.Add((runId, publishedStage));
            return Task.FromResult<int?>(Claimable ? 1 : null);
        }

        public Task MarkPublishedAsync(
            Guid runId, BriefPublishMode mode, string commentId, string stage, string? commentBody,
            CancellationToken cancellationToken)
        {
            Published.Add((runId, stage, commentId, commentBody));
            return Task.CompletedTask;
        }

        public Task DeferAsync(Guid runId, TimeSpan delay, string reason, CancellationToken cancellationToken)
        {
            Deferred.Add((runId, delay, reason));
            return Task.CompletedTask;
        }
    }

    private sealed record Sent(HttpMethod Method, string Uri, string? Body);

    private sealed class FakeHandler(params object[] replies) : HttpMessageHandler
    {
        private readonly Queue<object> replies = new(replies);

        public List<Sent> Requests { get; } = [];

        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
        {
            Requests.Add(new Sent(
                request.Method,
                request.RequestUri!.AbsoluteUri,
                request.Content is null ? null : await request.Content.ReadAsStringAsync(cancellationToken)));
            return (HttpResponseMessage)replies.Dequeue();
        }
    }
}
