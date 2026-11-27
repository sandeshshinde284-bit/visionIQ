using System.Globalization;

namespace VisionIQ.Api.Features.RunPage;

/// <summary>
/// The run page: a page per ticket run that anyone holding its link can open, without a sign-in. It is off unless
/// both <c>RUN_PAGE_BASE_URL</c> (the public address of this service) and <c>RUN_PAGE_SECRET</c> (the key the
/// links are signed with) are set. A link stops working <c>RUN_PAGE_DAYS</c> days after its run was requested.
/// Changing the secret makes every link issued so far stop working; that is the only way to withdraw them.
/// </summary>
public sealed record RunPageOptions(Uri? BaseUrl, string? Secret, int Days)
{
    public const int DefaultDays = 14;
    public const int MinSecretLength = 32;

    public static RunPageOptions Disabled { get; } = new(null, null, DefaultDays);

    public bool Enabled => BaseUrl is not null && Secret is not null;

    public static RunPageOptions FromConfiguration(IConfiguration configuration)
    {
        ArgumentNullException.ThrowIfNull(configuration);
        var address = configuration["RUN_PAGE_BASE_URL"]?.Trim();
        var secret = configuration["RUN_PAGE_SECRET"]?.Trim();
        var days = DefaultDays;
        if (configuration["RUN_PAGE_DAYS"] is { Length: > 0 } text &&
            (!int.TryParse(text, NumberStyles.None, CultureInfo.InvariantCulture, out days) || days is < 1 or > 90))
        {
            throw new InvalidOperationException("RUN_PAGE_DAYS must be a whole number from 1 to 90.");
        }

        if (string.IsNullOrEmpty(address) && string.IsNullOrEmpty(secret))
        {
            return Disabled with { Days = days };
        }

        // Half a configuration would post links that cannot open, or serve pages nobody is given a link to.
        if (!Uri.TryCreate(address, UriKind.Absolute, out var baseUrl) ||
            (baseUrl.Scheme != Uri.UriSchemeHttps && !baseUrl.IsLoopback) ||
            !string.IsNullOrEmpty(baseUrl.Query) || !string.IsNullOrEmpty(baseUrl.Fragment))
        {
            throw new InvalidOperationException("RUN_PAGE_BASE_URL must be an https address (set together with RUN_PAGE_SECRET).");
        }

        if (secret is null || secret.Length < MinSecretLength)
        {
            throw new InvalidOperationException(
                "RUN_PAGE_SECRET must be at least " + MinSecretLength.ToString(CultureInfo.InvariantCulture) +
                " characters (set together with RUN_PAGE_BASE_URL).");
        }

        return new RunPageOptions(baseUrl, secret, days);
    }

    /// <summary>The address of a run's page, or null when the page is off.</summary>
    public Uri? Link(string tenantId, Guid runId)
    {
        if (!Enabled)
        {
            return null;
        }

        var root = BaseUrl!.AbsoluteUri.TrimEnd('/');
        return new Uri(root + "/runs/" + runId.ToString("D") + "/" + RunPageToken.Create(Secret!, tenantId, runId));
    }
}
