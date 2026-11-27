using VisionIQ.Ingestor.Diagnostics;

namespace VisionIQ.Ingestor.Tests;

public sealed class ExceptionOriginTests
{
    private static async Task FailingStoreCallAsync()
    {
        await Task.Yield();
        throw new InvalidOperationException("40P01: deadlock detected");
    }

    [Fact]
    public async Task An_async_failure_names_the_method_that_threw_it()
    {
        var error = await Assert.ThrowsAsync<InvalidOperationException>(FailingStoreCallAsync);

        Assert.Equal("ExceptionOriginTests.FailingStoreCallAsync", ExceptionOrigin.Find(error));
        Assert.Equal(" at ExceptionOriginTests.FailingStoreCallAsync", ExceptionOrigin.Suffix(error));
    }

    [Fact]
    public async Task A_wrapped_failure_names_where_the_inner_one_was_thrown()
    {
        var inner = await Assert.ThrowsAsync<InvalidOperationException>(FailingStoreCallAsync);

        Assert.Equal("ExceptionOriginTests.FailingStoreCallAsync",
            ExceptionOrigin.Find(new AggregateException(new InvalidOperationException("wrapper", inner))));
    }

    [Fact]
    public void An_exception_that_was_never_thrown_has_no_origin()
    {
        Assert.Null(ExceptionOrigin.Find(new InvalidOperationException("not thrown")));
        Assert.Equal(string.Empty, ExceptionOrigin.Suffix(null));
    }

    [Fact]
    public void Only_names_are_returned_never_the_message()
    {
        try
        {
            throw new InvalidOperationException("secret ticket text");
        }
        catch (InvalidOperationException error)
        {
            var origin = ExceptionOrigin.Find(error);
            Assert.NotNull(origin);
            Assert.DoesNotContain("secret", origin, StringComparison.Ordinal);
        }
    }
}
