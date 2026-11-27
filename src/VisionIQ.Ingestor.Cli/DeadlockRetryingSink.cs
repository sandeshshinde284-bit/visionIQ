using System.Security.Cryptography;
using Microsoft.Extensions.Logging;
using Npgsql;
using VisionIQ.Ingestor.Diagnostics;
using VisionIQ.Ingestor.Logging;
using VisionIQ.Ingestor.Sync;

namespace VisionIQ.Ingestor.Cli;

/// <summary>
/// Retries a canonical write that PostgreSQL aborted only because it lost a lock race: a deadlock (SQLSTATE 40P01)
/// or a serialization failure (40001). Both are transient by definition: PostgreSQL rolled the whole statement back
/// and the same write succeeds once the other transaction has finished. Without this, one such abort failed the
/// whole stream ("Unexpected PostgresException: 40P01") and its checkpoint did not advance, so the job exited 2 on
/// every run while records were written concurrently (INGESTION_EVIDENCE_CONCURRENCY).
/// <para>
/// Safe because every canonical write is idempotent (identical content is a no-op; see
/// <see cref="CanonicalEvidenceSink.ContentRevision"/>) and a link or projection is an upsert. Only these two
/// SQLSTATEs are retried; every other failure, and a deadlock that persists after the last attempt, still reaches
/// the runner unchanged. The retry wraps the whole sink chain, so a retried write repeats the chain from the top.
/// </para>
/// </summary>
public sealed class DeadlockRetryingSink : ICanonicalEvidenceSink
{
    /// <summary>Attempts per record, including the first.</summary>
    public const int DefaultMaxAttempts = 5;

    private const string DeadlockDetected = "40P01";
    private const string SerializationFailure = "40001";
    private static readonly TimeSpan BaseDelay = TimeSpan.FromMilliseconds(200);

    private readonly ICanonicalEvidenceSink inner;
    private readonly ILogger? logger;
    private readonly int maxAttempts;
    private readonly Func<TimeSpan, CancellationToken, Task> wait;

    /// <param name="inner">The sink chain to protect.</param>
    /// <param name="logger">Optional: a retry is logged as a warning (SQLSTATE and counts only, never record content).</param>
    /// <param name="maxAttempts">Attempts per record, including the first; at least 1.</param>
    /// <param name="delay">Replaces the real pause between attempts (tests).</param>
    public DeadlockRetryingSink(
        ICanonicalEvidenceSink inner,
        ILogger? logger = null,
        int maxAttempts = DefaultMaxAttempts,
        Func<TimeSpan, CancellationToken, Task>? delay = null)
    {
        ArgumentNullException.ThrowIfNull(inner);
        ArgumentOutOfRangeException.ThrowIfLessThan(maxAttempts, 1);
        this.inner = inner;
        this.logger = logger;
        this.maxAttempts = maxAttempts;
        wait = delay ?? Task.Delay;
    }

    public Task FlushAsync(CancellationToken cancellationToken = default) => inner.FlushAsync(cancellationToken);

    public Task<IReadOnlySet<string>?> FindStoredCommitIdsAsync(
        string project, string repositoryId, IReadOnlyCollection<string> commitIds, CancellationToken cancellationToken = default) =>
        inner.FindStoredCommitIdsAsync(project, repositoryId, commitIds, cancellationToken);

    public async Task WriteAsync(string stream, string key, object record, CancellationToken cancellationToken = default)
    {
        for (var attempt = 1; ; attempt++)
        {
            try
            {
                await inner.WriteAsync(stream, key, record, cancellationToken).ConfigureAwait(false);
                return;
            }
            catch (Exception error) when (attempt < maxAttempts
                && !cancellationToken.IsCancellationRequested
                && TryGetRetryableSqlState(error, out var sqlState))
            {
                var pause = Backoff(attempt);
                if (logger is not null)
                {
                    IngestionLog.WriteRetried(logger, stream, sqlState, ExceptionOrigin.Find(error) ?? "unknown", attempt, pause.TotalMilliseconds);
                }

                await wait(pause, cancellationToken).ConfigureAwait(false);
            }
        }
    }

    /// <summary>Exponential back-off (200 ms, 400 ms, 800 ms, ...) plus up to 200 ms of jitter, so two writers that
    /// just collided do not retry in lock step and collide again.</summary>
    private static TimeSpan Backoff(int attempt) =>
        TimeSpan.FromMilliseconds(BaseDelay.TotalMilliseconds * Math.Pow(2, attempt - 1) + RandomNumberGenerator.GetInt32(0, 200));

    /// <summary>True when <paramref name="error"/>, or anything it wraps, is a PostgreSQL deadlock or serialization failure.</summary>
    internal static bool TryGetRetryableSqlState(Exception? error, out string sqlState)
    {
        sqlState = string.Empty;
        switch (error)
        {
            case null:
                return false;
            case PostgresException { SqlState: DeadlockDetected or SerializationFailure } postgres:
                sqlState = postgres.SqlState;
                return true;
            case AggregateException aggregate:
                foreach (var child in aggregate.InnerExceptions)
                {
                    if (TryGetRetryableSqlState(child, out sqlState))
                    {
                        return true;
                    }
                }

                return false;
            default:
                return TryGetRetryableSqlState(error.InnerException, out sqlState);
        }
    }
}
