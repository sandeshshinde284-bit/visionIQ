using System.Net;
using System.Security.Cryptography;
using System.Text.Json.Nodes;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Mvc.Testing;
using Microsoft.AspNetCore.TestHost;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.DependencyInjection.Extensions;
using Microsoft.Extensions.Hosting;
using VisionIQ.Api.Features.RunPage;

namespace VisionIQ.Api.Tests;

/// <summary>
/// The run page is open to whoever holds its link and to nobody else: the token in the address is the only key,
/// a wrong, unknown or expired link is an empty 404 like any other missing page, and the page never loads or
/// runs anything from outside itself.
/// </summary>
public sealed class RunPageEndpointTests(WebApplicationFactory<Program> factory)
    : IClassFixture<WebApplicationFactory<Program>>
{
    // A fresh key each run: no key-shaped literal in the repository for scanners to flag.
    private static readonly string SigningKey = Convert.ToHexString(RandomNumberGenerator.GetBytes(32));
    private const string Tenant = "tenant-a";
    private static readonly Guid Run = Guid.Parse("11111111-2222-3333-4444-555555555555");
    private static readonly Guid Other = Guid.Parse("99999999-2222-3333-4444-555555555555");
    private static readonly DateTimeOffset Now = new(2026, 11, 27, 10, 0, 0, TimeSpan.Zero);

    [Fact]
    public async Task The_link_opens_the_page_and_its_data()
    {
        var reader = new FakeReader(new RunPageHeader(Run, Tenant, Now.AddMinutes(-5)));
        using var client = CreateClient(reader);
        var link = "/runs/" + Run.ToString("D") + "/" + RunPageToken.Create(SigningKey, Tenant, Run);

        var page = await client.GetAsync(link);
        var data = await client.GetAsync(link + "/progress");

        Assert.Equal(HttpStatusCode.OK, page.StatusCode);
        Assert.Equal("text/html", page.Content.Headers.ContentType!.MediaType);
        Assert.Contains("What happened, step by step", await page.Content.ReadAsStringAsync(), StringComparison.Ordinal);
        Assert.Equal(HttpStatusCode.OK, data.StatusCode);
        Assert.Equal("4711", JsonNode.Parse(await data.Content.ReadAsStringAsync())!["run"]!["ticket"]!.GetValue<string>());
    }

    [Fact]
    public void A_held_fix_and_the_machines_own_test_runs_are_shown()
    {
        var html = RunPageHtml.Render("n0nce");

        Assert.Contains("case \"fix_held\"", html, StringComparison.Ordinal);
        Assert.Contains("\"The fix was held for an engineer\"", html, StringComparison.Ordinal);
        Assert.Contains("case \"machine_fix_started\"", html, StringComparison.Ordinal);
        Assert.Contains("min so far", html, StringComparison.Ordinal);
        Assert.Contains("Start the VisionIQ agent on a developer machine", html, StringComparison.Ordinal);
        Assert.Contains("local_fix_held:", html, StringComparison.Ordinal);
        Assert.Contains("Reported by the automatic test check on the developer machine (no AI); VisionIQ did not run it again.", html, StringComparison.Ordinal);
        Assert.Contains("case \"no_machine_listening\"", html, StringComparison.Ordinal);
        Assert.Contains("is the agent running and signed in to gcloud?", html, StringComparison.Ordinal);
        Assert.Contains("case \"machine_busy\"", html, StringComparison.Ordinal);
    }

    [Fact]
    public void The_outcome_carries_the_fix_in_words_and_what_to_check()
    {
        var fix = System.Text.Json.Nodes.JsonNode.Parse("""
            {"verdict": "INCONCLUSIVE", "reason_codes": ["local_proof_unchecked"], "base_sha": "1e80ea285ec61abbbecec0c03cdf1a6d1a7ec5e8",
             "patch": {"cause": "Seats are copied to both legs.", "summary": "Only the chosen leg is reserved.", "branch": "visioniq/fix/1-a",
                       "files": [{"path": "src/A.cs", "added_lines": 12, "removed_lines": 0}]},
             "reproduction": {"test": {"test_id": "Suite.Tests > Only_outward", "path": "tests/SeatTests.cs"},
                              "evidence": {"failure_signature": "2 of 9 failed. Assert.Single() Failure: two items"}},
             "limitations": ["Commands ran on the local runner (x).", "Not covered by the new test: real RARS."]}
            """)!.AsObject();

        var outcome = PostgresRunPageReader.Outcome(fix, "MAIN_copy", "published", "38935", null, null);

        Assert.Equal("Only_outward", outcome["test"]!.GetValue<string>());
        Assert.Equal("SeatTests.cs", outcome["test_file"]!.GetValue<string>());
        Assert.Equal("Not covered by the new test: real RARS.", Assert.Single(outcome["checks"]!.AsArray())!.GetValue<string>());
        Assert.Equal(("MAIN_copy", "38935", 12), (outcome["target"]!.GetValue<string>(), outcome["pull_request"]!.GetValue<string>(), outcome["files"]![0]!["added"]!.GetValue<int>()));
    }

    [Fact]
    public async Task The_page_is_not_cached_indexed_or_framed_and_runs_only_its_own_script()
    {
        var reader = new FakeReader(new RunPageHeader(Run, Tenant, Now));
        using var client = CreateClient(reader);

        var page = await client.GetAsync("/runs/" + Run.ToString("D") + "/" + RunPageToken.Create(SigningKey, Tenant, Run));

        Assert.Equal("no-store", page.Headers.CacheControl!.ToString());
        Assert.Equal("noindex, nofollow", Assert.Single(page.Headers.GetValues("X-Robots-Tag")));
        Assert.Equal("no-referrer", Assert.Single(page.Headers.GetValues("Referrer-Policy")));
        var policy = Assert.Single(page.Headers.GetValues("Content-Security-Policy"));
        Assert.Contains("default-src 'none'", policy, StringComparison.Ordinal);
        Assert.Contains("frame-ancestors 'none'", policy, StringComparison.Ordinal);
        Assert.DoesNotContain("unsafe-inline", policy, StringComparison.Ordinal);

        // The nonce in the policy is the one on the page's own style and script, and nothing is fetched from outside.
        var html = await page.Content.ReadAsStringAsync();
        var nonce = policy.Split("script-src 'nonce-")[1].Split('\'')[0];
        Assert.Contains("<script nonce=\"" + nonce + "\">", html, StringComparison.Ordinal);
        Assert.Contains("<style nonce=\"" + nonce + "\">", html, StringComparison.Ordinal);
        Assert.DoesNotContain("__NONCE__", html, StringComparison.Ordinal);
        Assert.DoesNotContain("src=\"http", html, StringComparison.Ordinal);
        Assert.DoesNotContain("href=\"http", html, StringComparison.Ordinal);
        Assert.DoesNotContain("innerHTML", html, StringComparison.Ordinal);
    }

    [Fact]
    public async Task Each_page_gets_a_nonce_of_its_own()
    {
        var reader = new FakeReader(new RunPageHeader(Run, Tenant, Now));
        using var client = CreateClient(reader);
        var link = "/runs/" + Run.ToString("D") + "/" + RunPageToken.Create(SigningKey, Tenant, Run);

        var first = Assert.Single((await client.GetAsync(link)).Headers.GetValues("Content-Security-Policy"));
        var second = Assert.Single((await client.GetAsync(link)).Headers.GetValues("Content-Security-Policy"));

        Assert.NotEqual(first, second);
    }

    [Theory]
    [InlineData("wrong-token")]
    [InlineData("other-run")]
    [InlineData("unknown-run")]
    [InlineData("expired")]
    public async Task A_link_that_is_wrong_unknown_or_expired_is_an_empty_404_and_reads_nothing(string kind)
    {
        var requested = kind == "expired" ? Now.AddDays(-15) : Now;
        var reader = new FakeReader(new RunPageHeader(Run, Tenant, requested));
        using var client = CreateClient(reader);
        var good = RunPageToken.Create(SigningKey, Tenant, Run);
        var link = kind switch
        {
            "wrong-token" => "/runs/" + Run.ToString("D") + "/" + good[..^1] + (good[^1] == 'A' ? 'B' : 'A'),
            "other-run" => "/runs/" + Run.ToString("D") + "/" + RunPageToken.Create(SigningKey, Tenant, Other),
            "unknown-run" => "/runs/" + Other.ToString("D") + "/" + RunPageToken.Create(SigningKey, Tenant, Other),
            _ => "/runs/" + Run.ToString("D") + "/" + good,
        };

        foreach (var path in new[] { link, link + "/progress" })
        {
            var response = await client.GetAsync(path);

            Assert.Equal(HttpStatusCode.NotFound, response.StatusCode);
            Assert.Equal(string.Empty, await response.Content.ReadAsStringAsync());
        }

        Assert.Equal(0, reader.Reads);
    }

    [Fact]
    public async Task With_the_page_switched_off_the_address_does_not_exist()
    {
        var reader = new FakeReader(new RunPageHeader(Run, Tenant, Now));
        using var client = CreateClient(reader, enabled: false);

        var response = await client.GetAsync("/runs/" + Run.ToString("D") + "/" + RunPageToken.Create(SigningKey, Tenant, Run));

        Assert.Equal(HttpStatusCode.NotFound, response.StatusCode);
        Assert.Equal(0, reader.Finds); // not even looked up: the route is not mapped
    }

    private HttpClient CreateClient(FakeReader reader, bool enabled = true) =>
        factory.WithWebHostBuilder(builder =>
        {
            builder.UseEnvironment("Testing");
            builder.UseSetting("DB_API_USER", "visioniq_api");
            builder.UseSetting("DB_API_PASSWORD", "test-only-api-password");
            if (enabled)
            {
                // UseSetting: Program.cs reads these while starting up to decide whether to map the page.
                builder.UseSetting("RUN_PAGE_BASE_URL", "https://visioniq.example");
                builder.UseSetting("RUN_PAGE_SECRET", SigningKey);
            }

            builder.ConfigureTestServices(services =>
            {
                services.RemoveAll<IRunPageReader>();
                services.AddSingleton<IRunPageReader>(reader);
                services.RemoveAll<TimeProvider>();
                services.AddSingleton<TimeProvider>(new FixedClock(Now));
                services.RemoveAll<IHostedService>();
            });
        }).CreateClient();

    private sealed class FixedClock(DateTimeOffset now) : TimeProvider
    {
        public override DateTimeOffset GetUtcNow() => now;
    }

    private sealed class FakeReader(RunPageHeader known) : IRunPageReader
    {
        public int Finds { get; private set; }

        public int Reads { get; private set; }

        public Task<RunPageHeader?> FindAsync(Guid runId, CancellationToken cancellationToken)
        {
            Finds++;
            return Task.FromResult(runId == known.RunId ? known : null);
        }

        public Task<string> ReadAsync(Guid runId, CancellationToken cancellationToken)
        {
            Reads++;
            return Task.FromResult("""{"run":{"ticket":"4711"},"finished":false,"stages":[]}""");
        }
    }
}
