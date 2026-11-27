using System.Text.Json;
using Npgsql;
using VisionIQ.Api.Configuration;

namespace VisionIQ.Api.Features.Graph;

/// <summary>
/// Rebuildable LRN-04 -> LRN-07 projection. Resolves relationships only where
/// both endpoints have already been archived as canonical evidence. Re-running
/// after late-arriving source history fills earlier gaps without duplicates.
/// </summary>
public sealed class TicketFixGraphMaterializer : IAsyncDisposable
{
    /// <summary>Rows per bulk lookup when <c>GRAPH_BATCH_SIZE</c> is not set.</summary>
    public const int DefaultBatchSize = 5000;

    private readonly NpgsqlDataSource source;
    private readonly IRelationshipGraphStore graph;
    private readonly int batchSize;

    /// <summary>Accept read-only source lookups and a separately validated graph writer.</summary>
    public TicketFixGraphMaterializer(
        DatabaseOptions options, IRelationshipGraphStore graph, int batchSize = DefaultBatchSize)
    {
        ArgumentNullException.ThrowIfNull(options);
        ArgumentOutOfRangeException.ThrowIfLessThan(batchSize, 1);
        this.graph = graph ?? throw new ArgumentNullException(nameof(graph));
        this.batchSize = batchSize;
        var builder = new NpgsqlConnectionStringBuilder
        {
            Host = options.Host,
            Port = options.Port,
            Database = options.Name,
            Username = options.User,
            Password = options.Password,
            Timeout = 10,
        };
        builder["SSL Mode"] = options.SslMode;
        source = NpgsqlDataSource.Create(builder.ConnectionString);
    }

    /// <summary>
    /// Project explicit source links for a single approved ADO organization.
    /// Disputed or reverted associations remain stored, but graph traversal
    /// checks their live LRN-04 verdict before returning the relationship.
    /// </summary>
    /// <remarks>
    /// Every run re-projects all links. Lookups are read in bulk, and an assertion already stored
    /// with the same content is not written again: only new assertions go through
    /// <see cref="IRelationshipGraphStore.SaveAsync"/>.
    /// </remarks>
    public async Task<int> ReconcileAsync(
        string sourceInstance, CancellationToken cancellationToken = default)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(sourceInstance);
        failedAssociations.Clear();
        var links = await LoadLinksAsync(sourceInstance, cancellationToken);
        var items = await LoadCanonicalItemsAsync(sourceInstance, cancellationToken);
        var revisionTimes = await LoadRevisionTimesAsync(
            links.SelectMany(link => link.Refs).Distinct(StringComparer.Ordinal).ToList(),
            cancellationToken);

        var planned = new List<(string Association, List<GraphAssertion> Assertions)>();
        foreach (var link in links)
        {
            try
            {
                planned.Add((link.AssociationKey, BuildAssertions(link, items, revisionTimes)));
            }
            catch (Exception error) when (error is not OperationCanceledException)
            {
                failedAssociations.Add($"{link.AssociationKey}: {SafeFailureCategory(error)}");
            }
        }

        var stored = await LoadStoredHashesAsync(
            planned.SelectMany(plan => plan.Assertions)
                .Select(assertion => assertion.AssertionKey())
                .Distinct(StringComparer.Ordinal)
                .ToList(),
            cancellationToken);

        var completed = 0;
        foreach (var (association, assertions) in planned)
        {
            try
            {
                foreach (var assertion in assertions)
                {
                    if (stored.TryGetValue(assertion.AssertionKey(), out var hash))
                    {
                        if (!string.Equals(hash, assertion.ContentHash(), StringComparison.Ordinal))
                        {
                            throw new InvalidOperationException("Immutable graph assertion revision conflict.");
                        }
                    }
                    else
                    {
                        await graph.SaveAsync(assertion, cancellationToken);
                    }

                    completed++;
                }
            }
            catch (Exception error) when (error is not OperationCanceledException || !cancellationToken.IsCancellationRequested)
            {
                // M-1: one bad association (e.g. an immutable-content conflict) must not stop the rest.
                failedAssociations.Add($"{association}: {SafeFailureCategory(error)}");
            }
        }

        return completed;
    }

    // Only stable diagnostic categories are recorded; exception text can contain source details.
    private static string SafeFailureCategory(Exception error)
    {
        if (error is InvalidOperationException)
        {
            return error.Message switch
            {
                "Graph node identity collision." => "graph_node_identity_collision",
                "Immutable graph assertion revision conflict." => "immutable_graph_assertion_conflict",
                _ => "invalid_operation",
            };
        }

        return error is PostgresException ? "postgres_error" : "projection_error";
    }

    private readonly List<string> failedAssociations = [];

    /// <summary>Associations that failed in the last <see cref="ReconcileAsync"/> run, with the error type only.</summary>
    public IReadOnlyList<string> FailedAssociations => failedAssociations;

    private sealed record LinkRow(
        string AssociationKey, string Project, string TicketId, string? Repository,
        string? PullRequestId, string? CommitSha, string[] Refs);

    private async Task<List<LinkRow>> LoadLinksAsync(string sourceInstance, CancellationToken cancellationToken)
    {
        await using var connection = await source.OpenConnectionAsync(cancellationToken);
        await using var command = new NpgsqlCommand("""
            SELECT association_key, project_id, ticket_id, repository_id,
                   pull_request_id, commit_sha, source_evidence_refs::text
            FROM evidence.ticket_fix_links
            WHERE source_instance = @source AND source_classification = 'explicit'
            ORDER BY association_key
            """, connection);
        command.Parameters.AddWithValue("source", sourceInstance);
        await using var rows = await command.ExecuteReaderAsync(cancellationToken);
        var links = new List<LinkRow>();
        while (await rows.ReadAsync(cancellationToken))
        {
            links.Add(new LinkRow(
                rows.GetString(0), rows.GetString(1), rows.GetString(2),
                rows.IsDBNull(3) ? null : rows.GetString(3),
                rows.IsDBNull(4) ? null : rows.GetString(4),
                rows.IsDBNull(5) ? null : rows.GetString(5),
                JsonSerializer.Deserialize<string[]>(rows.GetString(6)) ?? []));
        }

        return links;
    }

    /// <summary>The assertions one link projects, resolved from the in-memory lookups.</summary>
    private static List<GraphAssertion> BuildAssertions(
        LinkRow link,
        Dictionary<(string Project, string? Repository, string Kind, string Id), string> items,
        Dictionary<(string ItemKey, string Revision), DateTimeOffset> revisionTimes)
    {
        var assertions = new List<GraphAssertion>();
        // Resolve by exact source identity. A ticket-only artifact reference
        // may lack repository scope: never guess its PR/commit repository.
        if (link.Repository is null)
        {
            return assertions;
        }

        string? Find(string? repository, string kind, string id) =>
            items.TryGetValue((link.Project, repository, kind, id), out var key) ? key : null;

        var ticket = Find(null, "work_item_current", link.TicketId) ?? Find(null, "work_item", link.TicketId);
        var pr = link.PullRequestId is null ? null : Find(link.Repository, "pull_request", link.PullRequestId);
        var commit = link.CommitSha is null ? null : Find(link.Repository, "commit", link.CommitSha);
        if (ticket is null)
        {
            return assertions;
        }

        foreach (var evidenceRef in link.Refs.Distinct(StringComparer.Ordinal))
        {
            if (!TryParseReference(evidenceRef, out var itemKey, out var revision) ||
                !revisionTimes.TryGetValue((itemKey, revision), out var assertedAt))
            {
                continue;
            }

            var ticketNode = new GraphNode(ticket, GraphNodeKind.WorkItem, link.TicketId);
            var prNode = pr is null ? null : new GraphNode(pr, GraphNodeKind.PullRequest, link.PullRequestId!);
            var commitNode = commit is null ? null : new GraphNode(commit, GraphNodeKind.Commit, link.CommitSha!);

            if (prNode is not null)
            {
                assertions.Add(new GraphAssertion(
                    ticketNode, prNode, GraphRelationKind.TicketPr,
                    itemKey, revision, GraphClassification.Explicit,
                    GraphAssertionState.Active, assertedAt, link.AssociationKey));
            }

            if (prNode is not null && commitNode is not null)
            {
                assertions.Add(new GraphAssertion(
                    prNode, commitNode, GraphRelationKind.PrCommit,
                    itemKey, revision, GraphClassification.Explicit,
                    GraphAssertionState.Active, assertedAt, link.AssociationKey));
            }
            else if (prNode is null && commitNode is not null)
            {
                assertions.Add(new GraphAssertion(
                    ticketNode, commitNode, GraphRelationKind.TicketCommit,
                    itemKey, revision, GraphClassification.Explicit,
                    GraphAssertionState.Active, assertedAt, link.AssociationKey));
            }
        }

        return assertions;
    }

    /// <summary>Exact, canonical provider-native identities of this organization, read once.</summary>
    private async Task<Dictionary<(string Project, string? Repository, string Kind, string Id), string>>
        LoadCanonicalItemsAsync(string instance, CancellationToken cancellationToken)
    {
        await using var connection = await source.OpenConnectionAsync(cancellationToken);
        await using var command = new NpgsqlCommand("""
            SELECT project_id, repository_id, kind, external_id, item_key
            FROM evidence.source_items
            WHERE provider = 'azure_devops' AND source_instance = @source
              AND kind IN ('work_item_current', 'work_item', 'pull_request', 'commit')
              AND latest_revision_id IS NOT NULL
            """, connection);
        command.Parameters.AddWithValue("source", instance);
        await using var rows = await command.ExecuteReaderAsync(cancellationToken);
        var items = new Dictionary<(string Project, string? Repository, string Kind, string Id), string>();
        while (await rows.ReadAsync(cancellationToken))
        {
            items.TryAdd(
                (rows.GetString(0), rows.IsDBNull(1) ? null : rows.GetString(1), rows.GetString(2), rows.GetString(3)),
                rows.GetString(4));
        }

        return items;
    }

    /// <summary>Trusted source revision timestamps (not the ingestion clock) for the given references.</summary>
    private async Task<Dictionary<(string ItemKey, string Revision), DateTimeOffset>> LoadRevisionTimesAsync(
        List<string> references, CancellationToken cancellationToken)
    {
        var wanted = new List<(string ItemKey, string Revision)>();
        foreach (var reference in references)
        {
            if (TryParseReference(reference, out var itemKey, out var revision))
            {
                wanted.Add((itemKey, revision));
            }
        }

        var times = new Dictionary<(string ItemKey, string Revision), DateTimeOffset>();
        await using var connection = await source.OpenConnectionAsync(cancellationToken);
        foreach (var batch in wanted.Chunk(batchSize))
        {
            await using var command = new NpgsqlCommand("""
                SELECT r.item_key, r.provider_revision_id, r.source_updated_at
                FROM evidence.source_revisions AS r
                JOIN unnest(@keys, @revisions) AS wanted(item_key, revision)
                  ON r.item_key = wanted.item_key AND r.provider_revision_id = wanted.revision
                """, connection);
            command.Parameters.AddWithValue("keys", batch.Select(entry => entry.ItemKey).ToArray());
            command.Parameters.AddWithValue("revisions", batch.Select(entry => entry.Revision).ToArray());
            await using var rows = await command.ExecuteReaderAsync(cancellationToken);
            while (await rows.ReadAsync(cancellationToken))
            {
                DateTimeOffset? time = rows.GetValue(2) switch
                {
                    DateTimeOffset value => value,
                    DateTime timestamp => new DateTimeOffset(DateTime.SpecifyKind(timestamp, DateTimeKind.Utc)),
                    _ => null,
                };
                if (time is { } found)
                {
                    times[(rows.GetString(0), rows.GetString(1))] = found;
                }
            }
        }

        return times;
    }

    /// <summary>Content hashes of the assertions already stored, by assertion key.</summary>
    private async Task<Dictionary<string, string>> LoadStoredHashesAsync(
        List<string> assertionKeys, CancellationToken cancellationToken)
    {
        var stored = new Dictionary<string, string>(StringComparer.Ordinal);
        await using var connection = await source.OpenConnectionAsync(cancellationToken);
        foreach (var batch in assertionKeys.Chunk(batchSize))
        {
            await using var command = new NpgsqlCommand("""
                SELECT assertion_key, content_sha256 FROM evidence.graph_assertions
                WHERE assertion_key = ANY(@keys)
                """, connection);
            command.Parameters.AddWithValue("keys", batch);
            await using var rows = await command.ExecuteReaderAsync(cancellationToken);
            while (await rows.ReadAsync(cancellationToken))
            {
                stored[rows.GetString(0)] = rows.GetString(1);
            }
        }

        return stored;
    }

    /// <summary>Parse canonical source evidence references without splitting ISO timestamps.</summary>
    private static bool TryParseReference(
        string value, out string itemKey, out string revision)
    {
        itemKey = revision = string.Empty;
        if (!value.StartsWith("evidence:", StringComparison.Ordinal) ||
            value.Length < 9 + 64 + 2 || value[73] != ':')
        {
            return false;
        }

        itemKey = value.Substring(9, 64);
        revision = value[74..];
        return itemKey.All(c => c is >= '0' and <= '9' or >= 'a' and <= 'f') &&
               !string.IsNullOrWhiteSpace(revision) && revision.Length <= 512;
    }

    /// <summary>Dispose the pooled canonical source evidence reader.</summary>
    public ValueTask DisposeAsync() => source.DisposeAsync();
}
