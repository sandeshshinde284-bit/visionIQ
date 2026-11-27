using Npgsql;
using VisionIQ.Ingestor.Cli;
using VisionIQ.Ingestor.Sync;

namespace VisionIQ.Ingestor.Tests;

public sealed class DeadlockRetryingSinkTests
{
    private static PostgresException Postgres(string sqlState) =>
        new("test failure", "ERROR", "ERROR", sqlState);

    [Fact]
    public async Task A_deadlock_is_retried_until_the_write_succeeds()
    {
        var inner = new FlakySink(failures: [Postgres("40P01"), Postgres("40P01")]);
        var pauses = new List<TimeSpan>();
        var sink = new DeadlockRetryingSink(inner, delay: (pause, _) => { pauses.Add(pause); return Task.CompletedTask; });

        await sink.WriteAsync("work-items", "k", new object());

        Assert.Equal(3, inner.Calls);
        Assert.Equal(2, pauses.Count);
        Assert.True(pauses[1] > pauses[0], "the pause grows with each attempt");
    }

    [Fact]
    public async Task A_serialization_failure_is_retried()
    {
        var inner = new FlakySink(failures: [Postgres("40001")]);
        var sink = new DeadlockRetryingSink(inner, delay: (_, _) => Task.CompletedTask);

        await sink.WriteAsync("work-items", "k", new object());

        Assert.Equal(2, inner.Calls);
    }

    [Fact]
    public async Task A_deadlock_wrapped_in_another_exception_is_still_retried()
    {
        var inner = new FlakySink(failures: [new InvalidOperationException("wrapper", Postgres("40P01")),
            new AggregateException(Postgres("40P01"))]);
        var sink = new DeadlockRetryingSink(inner, delay: (_, _) => Task.CompletedTask);

        await sink.WriteAsync("work-items", "k", new object());

        Assert.Equal(3, inner.Calls);
    }

    [Fact]
    public async Task Any_other_failure_is_not_retried()
    {
        var unique = Postgres("23505");
        var inner = new FlakySink(failures: [unique]);
        var sink = new DeadlockRetryingSink(inner, delay: (_, _) => Task.CompletedTask);

        var thrown = await Assert.ThrowsAsync<PostgresException>(() => sink.WriteAsync("work-items", "k", new object()));

        Assert.Same(unique, thrown);
        Assert.Equal(1, inner.Calls);
    }

    [Fact]
    public async Task A_deadlock_that_never_clears_is_rethrown_after_the_last_attempt()
    {
        var inner = new FlakySink(failures: Enumerable.Repeat<Exception>(Postgres("40P01"), 10).ToList());
        var sink = new DeadlockRetryingSink(inner, maxAttempts: 3, delay: (_, _) => Task.CompletedTask);

        var thrown = await Assert.ThrowsAsync<PostgresException>(() => sink.WriteAsync("work-items", "k", new object()));

        Assert.Equal("40P01", thrown.SqlState);
        Assert.Equal(3, inner.Calls);
    }

    [Fact]
    public async Task A_cancelled_write_is_not_retried()
    {
        using var cancellation = new CancellationTokenSource();
        await cancellation.CancelAsync();
        var inner = new FlakySink(failures: [Postgres("40P01")]);
        var sink = new DeadlockRetryingSink(inner, delay: (_, _) => Task.CompletedTask);

        await Assert.ThrowsAsync<PostgresException>(() => sink.WriteAsync("work-items", "k", new object(), cancellation.Token));

        Assert.Equal(1, inner.Calls);
    }

    [Fact]
    public async Task Flush_and_the_stored_commit_lookup_reach_the_wrapped_sink()
    {
        var inner = new FlakySink(failures: []);
        var sink = new DeadlockRetryingSink(inner);

        await sink.FlushAsync();
        var stored = await sink.FindStoredCommitIdsAsync("project", "repo", ["abc"]);

        Assert.Equal(1, inner.Flushes);
        Assert.Equal(new HashSet<string> { "abc" }, stored);
    }

    [Fact]
    public void At_least_one_attempt_is_required()
    {
        Assert.Throws<ArgumentOutOfRangeException>(() => new DeadlockRetryingSink(new FlakySink(failures: []), maxAttempts: 0));
    }

    private sealed class FlakySink(IReadOnlyList<Exception> failures) : ICanonicalEvidenceSink
    {
        public int Calls { get; private set; }

        public int Flushes { get; private set; }

        public Task WriteAsync(string stream, string key, object record, CancellationToken cancellationToken = default)
        {
            var call = Calls++;
            return call < failures.Count ? Task.FromException(failures[call]) : Task.CompletedTask;
        }

        public Task FlushAsync(CancellationToken cancellationToken = default)
        {
            Flushes++;
            return Task.CompletedTask;
        }

        public Task<IReadOnlySet<string>?> FindStoredCommitIdsAsync(
            string project, string repositoryId, IReadOnlyCollection<string> commitIds, CancellationToken cancellationToken = default) =>
            Task.FromResult<IReadOnlySet<string>?>(commitIds.ToHashSet(StringComparer.Ordinal));
    }
}
