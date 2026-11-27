using System.Diagnostics;

namespace VisionIQ.Ingestor.Diagnostics;

/// <summary>
/// Names the VisionIQ method an exception was thrown from, for example "PostgresTicketFixLinkStore.ReconcileSourceAsync".
/// A database error such as a deadlock otherwise reports only "40P01: deadlock detected", with no hint of which of the
/// many stores in a sink chain hit it. Only type and method names are returned: never the message, arguments or data.
/// </summary>
public static class ExceptionOrigin
{
    private const string OwnNamespace = "VisionIQ.";

    /// <summary>
    /// The innermost VisionIQ method on the stack of <paramref name="error"/> or of the exceptions it wraps (the innermost
    /// wrapped exception first, since that is where the failure happened); null when there is none.
    /// </summary>
    public static string? Find(Exception? error)
    {
        foreach (var exception in InnermostFirst(error))
        {
            foreach (var frame in new StackTrace(exception, fNeedFileInfo: false).GetFrames())
            {
                if (Describe(frame) is { } origin)
                {
                    return origin;
                }
            }
        }

        return null;
    }

    /// <summary>" at Type.Method" for appending to a failure reason, or an empty string.</summary>
    public static string Suffix(Exception? error) => Find(error) is { } origin ? " at " + origin : string.Empty;

    private static List<Exception> InnermostFirst(Exception? error)
    {
        var chain = new List<Exception>();
        for (var current = error; current is not null && chain.Count < 32;)
        {
            chain.Add(current);
            current = current is AggregateException { InnerExceptions.Count: > 0 } aggregate
                ? aggregate.InnerExceptions[0]
                : current.InnerException;
        }

        chain.Reverse();
        return chain;
    }

    private static string? Describe(StackFrame frame)
    {
        var method = frame.GetMethod();
        var type = method?.DeclaringType;
        if (method is null || type is null)
        {
            return null;
        }

        var name = method.Name;
        // Async methods, iterators and lambdas run in compiler-generated nested types such as
        // "<ReconcileSourceAsync>d__17": report the method that the developer wrote, on its real type.
        while (type.Name.StartsWith('<') && type.DeclaringType is { } owner)
        {
            var end = type.Name.IndexOf('>', StringComparison.Ordinal);
            if (end > 1)
            {
                name = type.Name[1..end];
            }

            type = owner;
        }

        return type.Namespace?.StartsWith(OwnNamespace, StringComparison.Ordinal) == true
            ? type.Name + "." + name
            : null;
    }
}
