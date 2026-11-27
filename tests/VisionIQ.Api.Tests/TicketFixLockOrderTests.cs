using VisionIQ.Api.Features.TicketFixes;

namespace VisionIQ.Api.Tests;

/// <summary>
/// ReconcileSourceAsync locks link rows and per-commit advisory locks claim by claim. Two work items sharing two commits
/// listed in opposite order locked them crosswise and deadlocked (40P01); every caller must now lock in one order.
/// </summary>
public sealed class TicketFixLockOrderTests
{
    private const string Org = "https://dev.azure.com/contoso";
    private static readonly string ShaA = new('a', 40);
    private static readonly string ShaB = new('b', 40);

    private static TicketFixClaim Claim(string ticket, string? repository, string? sha) =>
        new(Org, "Project", ticket, repository, "7", sha, TicketFixSourceClassification.Explicit, ["ref"], []);

    [Fact]
    public void Two_sources_with_the_same_claims_in_opposite_order_lock_in_the_same_order()
    {
        var first = new[] { Claim("1", "repo", ShaA), Claim("1", "repo", ShaB), Claim("2", "repo", ShaA) };
        var second = first.Reverse().ToArray();

        var a = PostgresTicketFixLinkStore.InLockOrder(first).Select(claim => claim.AssociationKey()).ToList();
        var b = PostgresTicketFixLinkStore.InLockOrder(second).Select(claim => claim.AssociationKey()).ToList();

        Assert.Equal(a, b);
    }

    [Fact]
    public void Claims_of_one_commit_are_locked_together_and_claims_without_a_commit_come_first()
    {
        var claims = new[]
        {
            Claim("1", "repo", ShaB),
            Claim("2", null, null), // no commit scope: takes no advisory lock
            Claim("3", "repo", ShaA),
            Claim("4", "repo", ShaB),
            Claim("5", "repo", ShaA),
        };

        var ordered = PostgresTicketFixLinkStore.InLockOrder(claims);

        Assert.Null(ordered[0].CommitSha);
        var commits = ordered.Skip(1).Select(claim => claim.CommitSha).ToList();
        // Each commit's claims are adjacent, so its advisory lock is taken once and never interleaved with another's.
        Assert.Equal(2, commits.Distinct().Count());
        Assert.Equal(commits.Distinct().Count(), commits.Select((sha, i) => (sha, i))
            .Count(entry => entry.i == 0 || commits[entry.i - 1] != entry.sha));
    }

    [Fact]
    public void Ordering_keeps_every_claim()
    {
        var claims = new[] { Claim("1", "repo", ShaA), Claim("1", "repo", ShaA), Claim("2", null, null) };

        Assert.Equal(3, PostgresTicketFixLinkStore.InLockOrder(claims).Count);
    }
}
