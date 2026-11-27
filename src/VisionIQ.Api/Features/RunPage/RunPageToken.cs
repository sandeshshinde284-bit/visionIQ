using System.Buffers.Text;
using System.Security.Cryptography;
using System.Text;

namespace VisionIQ.Api.Features.RunPage;

/// <summary>
/// The token in a run page link: a keyed hash of the run, so a link cannot be guessed or made for another run
/// without the service's secret. It carries no data and is not stored; it is computed again and compared.
/// </summary>
public static class RunPageToken
{
    private const string Purpose = "run-page.v1";
    private const int Bytes = 24; // 192 bits of the HMAC-SHA256 value, 32 characters in the address

    public static string Create(string secret, string tenantId, Guid runId)
    {
        ArgumentException.ThrowIfNullOrEmpty(secret);
        ArgumentNullException.ThrowIfNull(tenantId);
        var message = Encoding.UTF8.GetBytes(Purpose + "|" + tenantId + "|" + runId.ToString("D"));
        var mac = HMACSHA256.HashData(Encoding.UTF8.GetBytes(secret), message);
        return Base64Url.EncodeToString(mac.AsSpan(0, Bytes));
    }

    /// <summary>Whether <paramref name="token"/> is the token of this run. Compared in constant time.</summary>
    public static bool IsValid(string secret, string tenantId, Guid runId, string? token)
    {
        if (string.IsNullOrEmpty(token))
        {
            return false;
        }

        var expected = Encoding.ASCII.GetBytes(Create(secret, tenantId, runId));
        var given = Encoding.UTF8.GetBytes(token);
        return CryptographicOperations.FixedTimeEquals(expected, given);
    }
}
