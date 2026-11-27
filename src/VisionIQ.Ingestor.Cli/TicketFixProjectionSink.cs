using System.Globalization;
using VisionIQ.Api.Features.Evidence;
using VisionIQ.Api.Features.TicketFixes;
using VisionIQ.Ingestor.Ado;
using VisionIQ.Ingestor.Links;
using VisionIQ.Ingestor.Sync;

namespace VisionIQ.Ingestor.Cli;

/// <summary>
/// Writes immutable LRN-03 evidence first, then projects explicit LRN-04
/// source associations into PostgreSQL. No clock-proximity inference is used.
/// If either write throws, the exception propagates to the caller; the sync runners then
/// report the stream as failed and do not advance its checkpoint (m-12: that guarantee is
/// enforced by the runners, not by this class).
/// </summary>
public sealed class TicketFixProjectionSink(
    ICanonicalEvidenceSink evidence,
    ITicketFixLinkStore links,
    Uri adoOrganization) : ICanonicalEvidenceSink
{
    private readonly string sourceInstance = adoOrganization.AbsoluteUri.TrimEnd('/');

    /// <summary>
    /// Review R4-07: pull requests seen earlier in this sink's lifetime, by exact (project,
    /// repository, title), so a later "Revert '&lt;title&gt;'" pull request can be resolved to the
    /// commit(s) it reverts. A title is not a unique identifier the way a Git SHA is: when two
    /// different pull requests in the same project and repository share the exact title, neither is
    /// used as "the" original (ambiguous, so unresolved rather than guessed). Scoped to one process (a
    /// full CLI sync, or one long-lived webhook host): a revert of a pull request from before this
    /// process started, or from a run that never saw the original, is not resolved here. A persisted
    /// title index would close that gap; not implemented without a migration (see the review's open
    /// items).
    /// <para>
    /// Pull requests are projected in parallel, so this index is guarded by <see cref="titleGate"/>, and a
    /// revert is matched from both sides: when the revert is seen (against originals seen so far) and when the
    /// original is seen (against reverts seen so far). Each original/revert pair is recorded once, so the outcome
    /// does not depend on which of the two finished first.
    /// </para>
    /// </summary>
    private readonly Dictionary<(string Project, string RepositoryId, string Title), List<PullRequestRecord>> pullRequestsByTitle = new();

    /// <summary>Revert pull requests seen so far, by the (project, repository, title) of the PR they revert.</summary>
    private readonly Dictionary<(string Project, string RepositoryId, string Title), List<PullRequestRecord>> revertsByOriginalTitle = new();

    /// <summary>Original/revert pairs already recorded in this process, so a pair found from both sides is recorded once.</summary>
    private readonly HashSet<(string Project, string RepositoryId, int Original, int Revert)> recordedReverts = [];

    private readonly Lock titleGate = new();

    public Task<IReadOnlySet<string>?> FindStoredCommitIdsAsync(
        string project, string repositoryId, IReadOnlyCollection<string> commitIds, CancellationToken cancellationToken = default) =>
        evidence.FindStoredCommitIdsAsync(project, repositoryId, commitIds, cancellationToken);

    /// <summary>
    /// Archives the complete source record before persisting any links derived
    /// from that record, so each association cites an existing canonical revision.
    /// </summary>
    public async Task WriteAsync(
        string stream, string key, object record,
        CancellationToken cancellationToken = default)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(stream);
        ArgumentNullException.ThrowIfNullOrWhiteSpace(key);
        ArgumentNullException.ThrowIfNull(record);

        await evidence.WriteAsync(stream, key, record, cancellationToken).ConfigureAwait(false);

        // Timed separately from the evidence write above (Phase 2 instrumentation).
        using var timing = VisionIQ.Ingestor.Diagnostics.StageTimings.Measure("ticket_fix");
        if (stream == "work-items" && record is WorkItemRecord item)
        {
            await ProjectWorkItemAsync(item, cancellationToken).ConfigureAwait(false);
        }
        else if (stream == "pull-requests" && record is PullRequestRecord pr)
        {
            await ProjectPullRequestAsync(pr, cancellationToken).ConfigureAwait(false);
        }
        else if (stream == "commits" && record is CommitRecord commit)
        {
            await ProjectCommitAsync(commit, cancellationToken).ConfigureAwait(false);
        }
    }

    /// <summary>
    /// Projects native work-item artifact relations. The repository comes from the
    /// artifact URL's repository segment; a link without one keeps null scope.
    /// </summary>
    private async Task ProjectWorkItemAsync(
        WorkItemRecord item, CancellationToken cancellationToken)
    {
        var sourceKey = new EvidenceIdentity(
            "azure_devops", sourceInstance, item.Project, null,
            "work_item_current", item.Id.ToString(CultureInfo.InvariantCulture)).ItemKey();
        // Must match the stored revision: current work items carry derived fields (environment),
        // so their revision is content-addressed like B-9.
        var reference = "evidence:" + sourceKey + ":" + CanonicalEvidenceSink.ContentRevision(
            item.Revision.ToString(CultureInfo.InvariantCulture), item);

        var claims = new List<TicketFixClaim>();
        foreach (var link in LinkExtractor.FromWorkItem(item))
        {
            if (link.ToKind is not (EntityKind.PullRequest or EntityKind.Commit))
            {
                continue;
            }

            // B-11: the artifact URL itself states the repository ID; links without
            // that exact shape keep a null repository (never guessed from display text).
            claims.Add(new TicketFixClaim(
                sourceInstance, item.Project,
                item.Id.ToString(CultureInfo.InvariantCulture), link.ToRepositoryId,
                link.ToKind == EntityKind.PullRequest ? link.ToId : null,
                link.ToKind == EntityKind.Commit ? link.ToId : null,
                TicketFixSourceClassification.Explicit, [reference], []));
        }

        // Review R4-02: the work item's current revision is read in full or not at all
        // (AdoWorkItemReader.ParseWorkItem never returns a partial Relations list), so this is always
        // a complete snapshot of what this work item currently states -- including when claims is
        // legitimately empty (every relation was removed). ChangedDate orders revisions of this same
        // item; an out-of-order or replayed revision still records its claims as evidence but can
        // never retract what a newer revision already established (PostgresTicketFixLinkStore).
        await links.ReconcileSourceAsync(
            sourceKey, item.Revision.ToString(CultureInfo.InvariantCulture), item.ChangedDate,
            isCompleteSnapshot: true, claims, cancellationToken).ConfigureAwait(false);
    }

    /// <summary>
    /// Saves one claim per ADO-declared ticket/PR/commit association; an
    /// unrelated PR title or adjacent timestamp never creates a claim.
    /// </summary>
    private async Task ProjectPullRequestAsync(
        PullRequestRecord pr, CancellationToken cancellationToken)
    {
        // Review R4-07: a PR never matches itself (the original/revert pair needs two different IDs).
        var titleReverts = RegisterForTitleReverts(pr);
        for (var i = 0; i < titleReverts.Count; i++)
        {
            try
            {
                await RecordTitleRevertAsync(titleReverts[i].Original, titleReverts[i].Revert, cancellationToken).ConfigureAwait(false);
            }
            catch
            {
                // The pair and every pair after it were marked as recorded but were not written: forget them, so a
                // repeated write (DeadlockRetryingSink, or a later record of either PR) records them after all.
                ForgetTitleReverts(titleReverts.Skip(i));
                throw;
            }
        }

        // Review R4-03: a pull request that never merged changed nothing on the target branch, so its
        // association is never stored as proof of a fix. The relationship ADO itself declared is kept
        // (not discarded) as Unknown — associated development work, not yet a fix — because every
        // reader that treats a link as a fix already requires Explicit or Inferred (see the enum's
        // doc comment). The same claim upgrades to Explicit by itself once the PR completes.
        var completed = pr.Status.Equals("completed", StringComparison.OrdinalIgnoreCase);

        // Must match the revision the canonical sink stored (B-9 content revision).
        var revision = CanonicalEvidenceSink.ContentRevision(
            pr.Status + "@" + pr.LastActivity.UtcDateTime.ToString("O", CultureInfo.InvariantCulture), pr);
        var sourceKey = new EvidenceIdentity(
            "azure_devops", sourceInstance, pr.Project, pr.RepositoryId,
            "pull_request", pr.Id.ToString(CultureInfo.InvariantCulture)).ItemKey();
        var reference = "evidence:" + sourceKey + ":" + revision;
        var commits = FixCommitCandidates(pr);

        var claims = new List<TicketFixClaim>();
        foreach (var ticket in pr.WorkItemIds.Where(id => id > 0).Distinct())
        {
            foreach (var sha in commits.Length == 0 ? new string?[] { null } : commits)
            {
                claims.Add(new TicketFixClaim(
                    sourceInstance, pr.Project,
                    ticket.ToString(CultureInfo.InvariantCulture), pr.RepositoryId,
                    pr.Id.ToString(CultureInfo.InvariantCulture), sha,
                    completed ? TicketFixSourceClassification.Explicit : TicketFixSourceClassification.Unknown,
                    [reference], []));
            }
        }

        // Review R4-02: WorkItemIds and CommitIds -- the only two fields claims are built from -- are
        // read by AdoRepositorySource.EnrichAsync outside its gap-tolerant TryAsync calls, so a failed
        // fetch of either throws and this method is never reached with a partial list; only the
        // unrelated iterations/changed-files/threads/policies sub-fetches may report a gap. This is a
        // complete snapshot, including when claims is legitimately empty.
        // Known accepted limitation: the "/workitems" endpoint is read as a single page with no
        // continuation-token handling in AdoRepositorySource; if Azure DevOps ever caps that response
        // without signalling it, this would be treated as complete when it was not. Not independently
        // verified against a live organization.
        // Claims = linked tickets x fix commits: the size that drives the projection's database cost.
        VisionIQ.Ingestor.Diagnostics.StageTimings.Count("ticket_fix_claims", claims.Count);
        await links.ReconcileSourceAsync(
            sourceKey, revision, pr.LastActivity, isCompleteSnapshot: true, claims, cancellationToken)
            .ConfigureAwait(false);
    }

    /// <summary>
    /// Review R4-07/second-pass correction (independent review): when this pull request's title is
    /// Azure DevOps' own <c>Revert "&lt;original title&gt;"</c> and exactly one pull request with that
    /// exact title, in the same project and repository, was seen earlier in this process, with every
    /// pair of full Git SHAs between the two (the original's merge/iteration commits and this PR's
    /// own) agreeing -- record this as a <em>candidate</em>, not a confirmed, revert. A matching title
    /// and SHA format is strong circumstantial evidence, not proof that one commit's diff actually
    /// reverses the other's (unlike a <c>git revert</c>-authored "This reverts commit &lt;sha&gt;"
    /// message, which is the commit's own literal statement). A candidate is recorded as an additional,
    /// queryable evidence reference on the original ticket's own association -- visible to a human
    /// reviewer -- without calling <see cref="ITicketFixLinkStore.RecordRevertAsync"/>, which would
    /// hide the original fix with the same confidence as a literal revert. A title match alone never
    /// records anything: both sides must also agree on a real commit SHA, and an ambiguous title (more
    /// than one earlier match) resolves nothing.
    /// </summary>
    private List<(PullRequestRecord Original, PullRequestRecord Revert)> RegisterForTitleReverts(PullRequestRecord pr)
    {
        var pairs = new List<(PullRequestRecord Original, PullRequestRecord Revert)>();
        lock (titleGate)
        {
            // As before: the first record seen of each PR is the one a revert is matched against.
            AddIfAbsent(pullRequestsByTitle, (pr.Project, pr.RepositoryId, pr.Title), pr);
            var originalTitle = LinkExtractor.QuotedRevertOriginalTitle(pr.Title);
            if (originalTitle is not null)
            {
                AddIfAbsent(revertsByOriginalTitle, (pr.Project, pr.RepositoryId, originalTitle), pr);
            }

            // This PR as the revert: exactly one other PR must carry the original title (otherwise ambiguous).
            if (originalTitle is not null &&
                UniqueOriginal(pr.Project, pr.RepositoryId, originalTitle, excludeId: pr.Id) is { } original)
            {
                AddPair(original, pr);
            }

            // This PR as the original: every revert already seen that names its title, provided this PR is the
            // only one with that title.
            if (revertsByOriginalTitle.TryGetValue((pr.Project, pr.RepositoryId, pr.Title), out var reverts) &&
                UniqueOriginal(pr.Project, pr.RepositoryId, pr.Title, excludeId: null) is { } self && self.Id == pr.Id)
            {
                foreach (var revert in reverts.Where(revert => revert.Id != pr.Id))
                {
                    AddPair(pr, revert);
                }
            }
        }

        return pairs;

        void AddPair(PullRequestRecord original, PullRequestRecord revert)
        {
            if (recordedReverts.Add((original.Project, original.RepositoryId, original.Id, revert.Id)))
            {
                pairs.Add((original, revert));
            }
        }
    }

    /// <summary>Un-marks original/revert pairs whose write failed, so they can be recorded again.</summary>
    private void ForgetTitleReverts(IEnumerable<(PullRequestRecord Original, PullRequestRecord Revert)> pairs)
    {
        lock (titleGate)
        {
            foreach (var (original, revert) in pairs)
            {
                recordedReverts.Remove((original.Project, original.RepositoryId, original.Id, revert.Id));
            }
        }
    }

    /// <summary>The one PR carrying exactly this title (other than <paramref name="excludeId"/>), or null when
    /// there is none or more than one. Callers hold <see cref="titleGate"/>.</summary>
    private PullRequestRecord? UniqueOriginal(string project, string repositoryId, string title, int? excludeId)
    {
        if (!pullRequestsByTitle.TryGetValue((project, repositoryId, title), out var candidates))
        {
            return null;
        }

        var matches = candidates.Where(candidate => candidate.Id != excludeId).ToList();
        return matches.Count == 1 ? matches[0] : null;
    }

    private static void AddIfAbsent(
        Dictionary<(string Project, string RepositoryId, string Title), List<PullRequestRecord>> index,
        (string Project, string RepositoryId, string Title) key,
        PullRequestRecord pr)
    {
        if (!index.TryGetValue(key, out var list))
        {
            index[key] = list = [];
        }

        if (list.All(seen => seen.Id != pr.Id))
        {
            list.Add(pr);
        }
    }

    private async Task RecordTitleRevertAsync(PullRequestRecord original, PullRequestRecord pr, CancellationToken cancellationToken)
    {
        var shaPairs = (
            from originalSha in FixCommitCandidates(original)
            from revertSha in FixCommitCandidates(pr)
            where IsSha(originalSha) && IsSha(revertSha) &&
                !string.Equals(originalSha, revertSha, StringComparison.OrdinalIgnoreCase)
            select (originalSha, revertSha)).ToList();
        if (shaPairs.Count == 0)
        {
            return;
        }

        var revision = CanonicalEvidenceSink.ContentRevision(
            original.Status + "@" + original.LastActivity.UtcDateTime.ToString("O", CultureInfo.InvariantCulture),
            original);
        var sourceKey = new EvidenceIdentity(
            "azure_devops", sourceInstance, original.Project, original.RepositoryId,
            "pull_request", original.Id.ToString(CultureInfo.InvariantCulture)).ItemKey();
        var reference = "evidence:" + sourceKey + ":" + revision;
        var completed = original.Status.Equals("completed", StringComparison.OrdinalIgnoreCase);

        foreach (var ticket in original.WorkItemIds.Where(id => id > 0).Distinct())
        {
            foreach (var (originalSha, revertSha) in shaPairs)
            {
                var candidateEvidence = "candidate-revert:pr-title-match:pr" +
                    pr.Id.ToString(CultureInfo.InvariantCulture) + ":" + revertSha;
                var claim = new TicketFixClaim(
                    sourceInstance, original.Project,
                    ticket.ToString(CultureInfo.InvariantCulture), original.RepositoryId,
                    original.Id.ToString(CultureInfo.InvariantCulture), originalSha,
                    completed ? TicketFixSourceClassification.Explicit : TicketFixSourceClassification.Unknown,
                    [reference, candidateEvidence], []);
                // Third-pass correction, Finding #1: this is circumstantial title-match evidence, not a
                // fresh authoritative claim -- it must never resurrect an association a newer, real
                // reconciliation has already retracted.
                await links.UpsertCandidateEvidenceAsync(claim, cancellationToken).ConfigureAwait(false);
            }
        }
    }

    /// <summary>The commit(s) a pull request actually put on the target branch: its merge commit once
    /// completed, plus its iteration commits (used while still open, and as revert-SHA candidates).</summary>
    private static string[] FixCommitCandidates(PullRequestRecord pr) =>
        pr.CommitIds
            .Concat(pr.Status.Equals("completed", StringComparison.OrdinalIgnoreCase)
                && pr.MergeCommitId is not null ? [pr.MergeCommitId] : [])
            .Where(sha => !string.IsNullOrWhiteSpace(sha))
            .Distinct(StringComparer.OrdinalIgnoreCase)
            .ToArray();

    /// <summary>
    /// Stores explicit ticket references in commit messages, and marks complete
    /// SHA reverts without guessing what an abbreviated SHA means.
    /// </summary>
    private async Task ProjectCommitAsync(
        CommitRecord commit, CancellationToken cancellationToken)
    {
        var sourceKey = new EvidenceIdentity(
            "azure_devops", sourceInstance, commit.Project, commit.RepositoryId,
            "commit", commit.CommitId).ItemKey();
        var reference = "evidence:" + sourceKey + ":" + CanonicalEvidenceSink.ContentRevision(commit.CommitId, commit);

        foreach (var link in LinkExtractor.FromCommit(commit))
        {
            if (link.LinkType == "commit_mention" && link.ToKind == EntityKind.WorkItem)
            {
                // M-7: a "#1234" mention may mean "related to" or "partial work", so it is stored as
                // INFERRED (reviewable, not traversed as proof). ADO development links stay explicit,
                // and the store never downgrades an explicit association to inferred.
                var claim = new TicketFixClaim(
                    sourceInstance, commit.Project, link.ToId, commit.RepositoryId,
                    null, commit.CommitId, TicketFixSourceClassification.Inferred,
                    [reference], []);
                await links.UpsertSourceAsync(claim, cancellationToken).ConfigureAwait(false);
            }
            else if (link.LinkType == "reverts" && link.ToKind == EntityKind.Commit &&
                IsSha(link.ToId) && IsSha(commit.CommitId))
            {
                await links.RecordRevertAsync(
                    sourceInstance, commit.Project, commit.RepositoryId,
                    link.ToId, commit.CommitId, cancellationToken).ConfigureAwait(false);
            }
        }
    }

    /// <summary>Only complete Git SHA-1 object IDs can identify an exact revert target.</summary>
    private static bool IsSha(string value) =>
        value.Length == 40 && value.All(Uri.IsHexDigit);
}
