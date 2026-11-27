using System.Globalization;
using System.Text.Json;

namespace VisionIQ.Api.Features.Briefs;

/// <summary>Puts the status comment on a ticket, or replaces the text of the one already there.</summary>
public interface IStatusCommentPublisher
{
    BriefPublishMode Mode { get; }

    /// <param name="project">The ADO project the work item belongs to.</param>
    /// <param name="workItemId">The work item to comment on.</param>
    /// <param name="html">The comment body.</param>
    /// <param name="marker">The ticket's status marker, already inside <paramref name="html"/>.</param>
    /// <param name="knownCommentId">The comment this run's status was written to before, if any.</param>
    /// <returns>The id of the comment that now carries <paramref name="html"/>.</returns>
    Task<string> UpsertAsync(
        string project, int workItemId, string html, string marker, string? knownCommentId, CancellationToken cancellationToken);
}

/// <summary><c>BRIEF_PUBLISH_MODE=record</c>: nothing leaves the service; the worker stores the rendered comment.</summary>
public sealed class RecordingStatusCommentPublisher : IStatusCommentPublisher
{
    public const string CommentId = "recorded";

    public BriefPublishMode Mode => BriefPublishMode.Record;

    public Task<string> UpsertAsync(
        string project, int workItemId, string html, string marker, string? knownCommentId, CancellationToken cancellationToken) =>
        Task.FromResult(knownCommentId ?? CommentId);
}

/// <summary>
/// The status comment through the Azure DevOps REST API, with the same token and the same limits as the brief
/// comment: it adds a comment or replaces the text of a comment that carries VisionIQ's status marker for this
/// ticket, and touches nothing else on the work item.
/// </summary>
public sealed partial class AdoCommentPublisher : IStatusCommentPublisher
{
    public async Task<string> UpsertAsync(
        string project, int workItemId, string html, string marker, string? knownCommentId, CancellationToken cancellationToken)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(project);
        ArgumentException.ThrowIfNullOrWhiteSpace(html);
        ArgumentException.ThrowIfNullOrWhiteSpace(marker);
        var comments = root + "/" + Uri.EscapeDataString(project) + "/_apis/wit/workItems/" +
            workItemId.ToString(CultureInfo.InvariantCulture) + "/comments";

        if (knownCommentId is not null && await ReplaceAsync(comments, knownCommentId, html, cancellationToken))
        {
            return knownCommentId;
        }

        // No comment known for this run, or it is gone: an earlier run of the same ticket may have left one.
        var listUri = new Uri(
            comments + "?$top=" + CommentsToCheck.ToString(CultureInfo.InvariantCulture) + "&order=desc&api-version=" + ApiVersion);
        string? existing = null;
        using (var listed = await SendAsync(HttpMethod.Get, listUri, null, cancellationToken))
        {
            if (listed.RootElement.TryGetProperty("comments", out var list) && list.ValueKind == JsonValueKind.Array)
            {
                foreach (var comment in list.EnumerateArray())
                {
                    if (comment.TryGetProperty("text", out var text) && text.ValueKind == JsonValueKind.String &&
                        CommentId(comment) is { } id && id != knownCommentId &&
                        text.GetString()!.Contains(marker, StringComparison.Ordinal))
                    {
                        existing = id; // newest first
                        break;
                    }
                }
            }
        }

        if (existing is not null && await ReplaceAsync(comments, existing, html, cancellationToken))
        {
            return existing;
        }

        using var created = await SendAsync(
            HttpMethod.Post, new Uri(comments + "?api-version=" + ApiVersion), new { text = html }, cancellationToken);
        return CommentId(created.RootElement) ?? throw new BriefPublishException("comment_id_missing", permanent: false);
    }

    /// <summary>False when the comment is gone or is not the bot's own: the caller then posts a new one.</summary>
    private async Task<bool> ReplaceAsync(string comments, string commentId, string html, CancellationToken cancellationToken)
    {
        try
        {
            using var updated = await SendAsync(
                HttpMethod.Patch,
                new Uri(comments + "/" + Uri.EscapeDataString(commentId) + "?api-version=" + ApiVersion),
                new { text = html },
                cancellationToken);
            return true;
        }
        catch (BriefPublishException error) when (error.Reason is "ado_comment_not_permitted" or "ado_work_item_not_found")
        {
            return false;
        }
    }
}
