using System.Security.Cryptography;
using System.Text.Json.Nodes;

namespace VisionIQ.Api.Features.RunPage;

/// <summary>
/// The run page: <c>GET /runs/{runId}/{token}</c> is the page, <c>.../progress</c> the data it shows. There is no
/// sign-in; the token in the address is what lets a reader in, so an unknown run, a wrong token and an expired
/// link all get the same empty 404 and tell a guesser nothing. Mapped only when the page is switched on.
/// </summary>
public static class RunPageEndpoints
{
    public static IEndpointRouteBuilder MapRunPage(this IEndpointRouteBuilder endpoints)
    {
        ArgumentNullException.ThrowIfNull(endpoints);
        // The route patterns are what the request log records, so a token never reaches the log.
        endpoints.MapGet("/runs/{runId:guid}/{token}", PageAsync).WithName("RunPage");
        endpoints.MapGet("/runs/{runId:guid}/{token}/progress", ProgressAsync).WithName("RunPageProgress");
        return endpoints;
    }

    private static async Task<IResult> PageAsync(
        Guid runId, string token, HttpContext context, IRunPageReader reader, RunPageOptions options, TimeProvider clock,
        CancellationToken cancellationToken)
    {
        if (!await IsAllowedAsync(runId, token, reader, options, clock, cancellationToken))
        {
            return Results.NotFound();
        }

        var nonce = Convert.ToBase64String(RandomNumberGenerator.GetBytes(18));
        Protect(context.Response, nonce);
        return Results.Content(RunPageHtml.Render(nonce), "text/html; charset=utf-8");
    }

    private static async Task<IResult> ProgressAsync(
        Guid runId, string token, HttpContext context, IRunPageReader reader, RunPageOptions options, TimeProvider clock,
        IManualFixBaseline baseline, CancellationToken cancellationToken)
    {
        if (!await IsAllowedAsync(runId, token, reader, options, clock, cancellationToken))
        {
            return Results.NotFound();
        }

        Protect(context.Response, null);
        var json = await reader.ReadAsync(runId, cancellationToken);
        return Results.Content(await WithBaselineAsync(json, baseline, cancellationToken), "application/json; charset=utf-8");
    }

    // The manual fix-time baseline of the ticket's project; the page shows without it when it is slow or unknown.
    private static async Task<string> WithBaselineAsync(string json, IManualFixBaseline baseline, CancellationToken cancellationToken)
    {
        if (JsonNode.Parse(json) is not JsonObject data || data["run"] is not JsonObject run ||
            run["project"]?.GetValue<string>() is not { } project || run["ticket"]?.GetValue<string>() is not { } ticket)
        {
            return json;
        }

        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        timeout.CancelAfter(TimeSpan.FromSeconds(10));
        try
        {
            data["manual"] = await baseline.ReadAsync(project, ticket, timeout.Token);
        }
        catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
        {
            return json;
        }

        return data.ToJsonString();
    }

    private static async Task<bool> IsAllowedAsync(
        Guid runId, string token, IRunPageReader reader, RunPageOptions options, TimeProvider clock,
        CancellationToken cancellationToken)
    {
        if (!options.Enabled || await reader.FindAsync(runId, cancellationToken) is not { } run)
        {
            return false;
        }

        return RunPageToken.IsValid(options.Secret!, run.TenantId, runId, token) &&
            clock.GetUtcNow() - run.RequestedAt <= TimeSpan.FromDays(options.Days);
    }

    private static void Protect(HttpResponse response, string? nonce)
    {
        var headers = response.Headers;
        headers.CacheControl = "no-store";
        headers["X-Robots-Tag"] = "noindex, nofollow";
        headers["Referrer-Policy"] = "no-referrer";
        headers.XContentTypeOptions = "nosniff";
        headers.ContentSecurityPolicy = nonce is null
            ? "default-src 'none'; frame-ancestors 'none'"
            : "default-src 'none'; style-src 'nonce-" + nonce + "'; script-src 'nonce-" + nonce + "'; " +
              "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";
    }
}
