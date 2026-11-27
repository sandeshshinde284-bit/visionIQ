using Npgsql;
using VisionIQ.Api.Features.Pickup;

namespace VisionIQ.Api.Features.Briefs;

/// <summary>
/// BRF-05 composition root. The options are always registered (the event inbox reads the mode); the store,
/// publisher and worker only when <c>BRIEF_PUBLISH_MODE</c> is <c>record</c> or <c>ado</c>.
/// </summary>
public static class BriefServiceRegistration
{
    /// <param name="services">The application's services.</param>
    /// <param name="configuration">The application's configuration.</param>
    /// <param name="policy">The pickup policy, used to turn a run's project id into the ADO project name.</param>
    public static BriefPublishOptions AddBriefPublishing(
        this IServiceCollection services, IConfiguration configuration, PickupPolicy? policy)
    {
        ArgumentNullException.ThrowIfNull(services);
        var options = BriefPublishOptions.FromConfiguration(configuration);
        services.AddSingleton(options);
        var statusComments = StatusCommentsEnabled(configuration);
        if (options.Mode == BriefPublishMode.Off)
        {
            if (statusComments)
            {
                throw new InvalidOperationException("STATUS_COMMENT_ENABLED=true needs BRIEF_PUBLISH_MODE record or ado.");
            }

            return options;
        }

        services.AddSingleton<IBriefPublicationStore>(provider =>
            new PostgresBriefPublicationStore(provider.GetRequiredService<NpgsqlDataSource>()));
        if (options.Mode == BriefPublishMode.Ado)
        {
            services.AddSingleton<IBriefCommentPublisher>(_ => new AdoCommentPublisher(
                new HttpClient { Timeout = TimeSpan.FromSeconds(30) }, options.OrganizationUrl!, options.CommentToken!));
        }
        else
        {
            services.AddSingleton<IBriefCommentPublisher, RecordingCommentPublisher>();
        }

        services.AddSingleton(provider => new BriefPublisher(
            provider.GetRequiredService<IBriefPublicationStore>(),
            provider.GetRequiredService<IBriefCommentPublisher>(),
            policy,
            provider.GetRequiredService<ILogger<BriefPublisher>>(),
            // ENH-02: published enhancement guidance says how to ask for a starter pull request, when asking is
            // how one is created (not in auto mode, where it is already on its way) and it can be delivered.
            offerStarter: provider.GetService<Starters.StarterPullRequestOptions>() is { Mode: Starters.StarterPullRequestMode.OnRequest } &&
                          provider.GetService<Fixes.FixPullRequestOptions>() is { Mode: not Fixes.FixPullRequestMode.Off }));
        services.AddHostedService<BriefPublishWorker>();
        if (statusComments)
        {
            AddStatusComments(services, policy);
        }

        return options;
    }

    /// <summary>
    /// The status comment (started, brief posted, working on a fix, pull request or none): off unless
    /// <c>STATUS_COMMENT_ENABLED=true</c>. It is delivered the way the brief is (<c>BRIEF_PUBLISH_MODE</c>), and it
    /// links to the run page when that is on.
    /// </summary>
    private static bool StatusCommentsEnabled(IConfiguration configuration) =>
        (configuration["STATUS_COMMENT_ENABLED"] ?? string.Empty).Trim().ToLowerInvariant() switch
        {
            "" or "false" => false,
            "true" => true,
            _ => throw new InvalidOperationException("STATUS_COMMENT_ENABLED must be true or false."),
        };

    private static void AddStatusComments(IServiceCollection services, PickupPolicy? policy)
    {
        services.AddSingleton<IStatusCommentStore>(provider =>
            new PostgresStatusCommentStore(provider.GetRequiredService<NpgsqlDataSource>()));
        services.AddSingleton<IStatusCommentPublisher>(provider =>
            provider.GetRequiredService<IBriefCommentPublisher>() as IStatusCommentPublisher
            ?? new RecordingStatusCommentPublisher());
        services.AddSingleton(provider => new StatusCommentReconciler(
            provider.GetRequiredService<IStatusCommentStore>(),
            provider.GetRequiredService<IStatusCommentPublisher>(),
            provider.GetService<RunPage.RunPageOptions>() ?? RunPage.RunPageOptions.Disabled,
            policy,
            provider.GetRequiredService<ILogger<StatusCommentReconciler>>()));
        services.AddHostedService<StatusCommentWorker>();
    }
}
