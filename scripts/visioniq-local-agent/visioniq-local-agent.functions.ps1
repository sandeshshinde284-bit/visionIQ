# Helpers of visioniq-local-agent.ps1 that decide what is safe and what a run proved. Kept apart
# so tests/test-local-agent.ps1 can check them without Claude Code, git remotes or a bucket.

function Limit([string]$text, [int]$length) {
    if ($null -eq $text) { return '' }
    if ($text.Length -le $length) { $text } else { $text.Substring(0, $length) }
}

# What a kept result of the suite on the original code holds; raised when that changes, so older
# kept results are never reused (format 1 recorded wrong durations).
$SuiteCacheFormat = 2
# Minutes a correction after the test check needs at least, beyond the test check's reserve.
$MinCorrectionMinutes = 8

# Why the service is sure to refuse the fix from red and green alone, or '' when it may take it.
# The same rules as the service's check of the machine's claims (app/defect/pipeline.py): the main
# test (the first added, else the first changed) and every added test fail a check on the original
# code; every other changed test fails there; every test passes with the fix.
function Get-RedGreenRefusal($tests) {
    $all = @($tests | Where-Object { $_ })
    if (-not $all) { return '' }
    $added = @($all | Where-Object { $_.change -eq 'added' })
    $main = if ($added) { $added[0] } else { $all[0] }
    foreach ($test in $all) {
        $red = "$($test.red.outcome)"
        if ([object]::ReferenceEquals($test, $main) -or $test.change -eq 'added') {
            if ($red -ne 'FAIL_TARGET_SIGNATURE') { return "the test $($test.path) did not fail on the original code because of the defect ($red)" }
        } elseif ($red -notin 'FAIL_TARGET_SIGNATURE', 'FAIL_DIFFERENT_SIGNATURE') {
            return "the changed test $($test.path) did not fail on the original code ($red)"
        }
        if ("$($test.green.outcome)" -ne 'PASS') { return "the test $($test.path) does not pass with the fix ($($test.green.outcome))" }
    }
    return ''
}

# A whole number the task sets, within its bounds; the fallback when it names none or another.
function Get-TaskSetting($value, [int]$min, [int]$max, [int]$fallback) {
    if ("$value" -match '^[0-9]{1,6}$' -and [int]"$value" -ge $min -and [int]"$value" -le $max) { return [int]"$value" }
    return $fallback
}

# A fix task as VisionIQ writes it, or why it is not one. Found in review: base_sha went to
# `git fetch` unchecked, so a task with '--upload-pack=...' ran a command on the laptop.
function Test-TaskShape($task) {
    if (-not $task) { return 'the task could not be read' }
    if ("$($task.run_id)" -notmatch '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$') { return 'run_id is not a run id' }
    if ("$($task.base_sha)" -cnotmatch '^[0-9a-f]{40}$') { return 'base_sha is not a commit id' }
    if ("$($task.repository.id)" -notmatch '^[A-Za-z0-9._-]{1,100}$') { return 'repository.id is not a repository id' }
    if ("$($task.deadline_epoch)" -notmatch '^[0-9]{1,12}$') { return 'deadline_epoch is not a time' }
    return $null
}

# Whether a path named by Claude Code is a plain path inside $root (the same rule as the cloud's
# is_safe_path). Found in review: '..\..\.ssh\id_rsa' passed and the file was uploaded.
function Test-SafePath([string]$path, [string]$root) {
    if ([string]::IsNullOrWhiteSpace($path) -or $path.Length -gt 300) { return $false }
    if ($path -match '[:*?"<>|\x00-\x1f]' -or $path -match '^[\\/]' -or $path.StartsWith('-')) { return $false }
    $parts = $path -split '[\\/]'
    if (@($parts | Where-Object { $_ -eq '..' -or $_ -eq '.' -or $_ -eq '' }).Count) { return $false }
    $full = [IO.Path]::GetFullPath((Join-Path $root $path))
    $base = [IO.Path]::GetFullPath($root).TrimEnd('\', '/') + [IO.Path]::DirectorySeparatorChar
    return $full.StartsWith($base, [StringComparison]::OrdinalIgnoreCase)
}

# Text from the task (the ticket, the brief) as data inside the prompt's tags: found in review, a
# ticket could close </ticket> or break out of the title attribute and give Claude Code orders.
function ConvertTo-PromptText([string]$text) {
    if ($null -eq $text) { return '' }
    return [Security.SecurityElement]::Escape($text)
}

# One entry per past fix, with all its files.
function Merge-SimilarFixes($fixes) {
    return @($fixes | Where-Object { $_ -and $_.fix } | Group-Object { "$($_.fix)" } | ForEach-Object {
            $first = $_.Group[0]
            [pscustomobject]@{ ticket = $first.ticket; ticket_url = $first.ticket_url; fix = $first.fix
                files = @($_.Group | ForEach-Object { @($_.files) } | Where-Object { $_ } | Select-Object -Unique) } })
}

# The commit that carries a past fix in the base commit's history: "PR <n>" by its merge commit
# ("Merged PR <n>: ..."), "commit <sha>" directly. $null when the base's history does not have it:
# for a defect, a fix made after the base would be the answer.
function Resolve-PastFixCommit([string]$repo, [string]$fix, [string]$base) {
    if ("$base" -notmatch '^[0-9a-fA-F]{7,64}$') { return $null }
    $sha = $null
    if ($fix -match '^commit ([0-9a-fA-F]{7,40})$') {
        & git -C $repo merge-base --is-ancestor $Matches[1] $base 2>$null
        if ($LASTEXITCODE -eq 0) { $sha = $Matches[1] }
    } elseif ($fix -match '^PR ([0-9]{1,9})$') {
        $sha = @(& git -C $repo log $base -1 --format=%H --fixed-strings "--grep=Merged PR $($Matches[1]):" 2>$null)[0]
    }
    if ("$sha" -notmatch '^[0-9a-fA-F]{7,40}$') { return $null }
    return "$sha"
}

# A past fix's change to the files it names; $null when the base's history does not have it.
function Get-PastFixDiff([string]$repo, [string]$fix, [string[]]$files, [string]$base, [int]$maxLines = 120) {
    $sha = Resolve-PastFixCommit $repo $fix $base
    if (-not $sha) { return $null }
    # Azure DevOps names files from the repository root ("/src/a.vue"); git refuses such a path (seen
    # live: no past change was found).
    $paths = @($files | ForEach-Object { "$_".Replace('\', '/').TrimStart('/') } | Where-Object { $_ -and $_ -notmatch '^-' } | Select-Object -Unique)
    if (-not $paths) { return $null }
    $lines = @(& git -C $repo show --no-color --diff-merges=first-parent --format='%h %s' $sha -- @paths 2>$null)
    if ($LASTEXITCODE -ne 0 -or $lines.Count -lt 2) { return $null }
    $text = ($lines | Select-Object -First $maxLines) -join "`n"
    if ($lines.Count -gt $maxLines) { $text += "`n[cut: the change is longer]" }
    return $text
}

# What changed in a worktree: @{ path; status } with status added, modified, deleted or renamed.
# -z keeps unusual file names exact (found in review: quoted names were dropped).
function Get-GitChanges([string]$tree) {
    $raw = (& git -C $tree status --porcelain=v1 -z --untracked-files=all) -join "`n"
    return ConvertFrom-GitStatus $raw
}

function ConvertFrom-GitStatus([string]$raw) {
    $entries = @($raw -split "`0" | Where-Object { $_ -ne '' })
    $changes = @()
    for ($i = 0; $i -lt $entries.Count; $i++) {
        $entry = $entries[$i].TrimStart("`n")
        if ($entry.Length -lt 4) { continue }
        $code = $entry.Substring(0, 2); $path = $entry.Substring(3) -replace '\\', '/'
        $status = if ($code -eq '??' -or $code[0] -eq 'A') { 'added' }
            elseif ($code -match 'D') { 'deleted' }
            elseif ($code -match '[RC]') { $i++; 'renamed' }  # the next entry is the old name
            else { 'modified' }
        $changes += [pscustomobject]@{ path = $path; status = $status }
    }
    return $changes
}

# The cases (name => failure message, or $null when it passed) that a test id names. A test id
# is "Class > test name" as run-tests.ps1 writes it, or the test name alone. Found in review:
# cases were picked by the file name, so any failure in the file counted as the defect.
function Find-TestCases($cases, [string]$id) {
    $id = $id.Trim()
    # Exact; the test name alone; or "Class > test" where .NET reports "Namespace.Class > test"
    # (found in review: short .NET ids never matched).
    return @($cases.GetEnumerator() | Where-Object { $_.Key -eq $id -or $_.Key.EndsWith(" > $id") -or $_.Key.EndsWith(".$id") })
}

# Whether a failure message reads as a failed check rather than a crash, a missing method or a
# timeout (found in review: any failure counted as the defect). Unsure means "not the defect": the
# cloud fixer then gets its turn, which is the safe side.
function Test-AssertionFailure([string]$message) {
    if ([string]::IsNullOrWhiteSpace($message)) { return $false }
    # Found in review: "error TS1005: ';' expected.", a timeout "expected done() to be called" and
    # "reading 'should'" all counted as failed checks. A build error, a timeout or a crash is not one,
    # whatever words it contains.
    $notACheck = '(?i)\berror (TS|CS|BC|FS)\d{3,5}\b|\b(SyntaxError|ReferenceError|TypeError|RangeError|NullReferenceException|' +
        'InvalidCastException|IndexOutOfRangeException|KeyNotFoundException|FileNotFoundException|MissingMethodException|' +
        'TypeLoadException|ModuleNotFoundError|ImportError|AttributeError|NameError|StackOverflow\w*)\b|' +
        '\btimed? ?out\b|\bTimeout\b|\bexceeded timeout\b|Cannot find module|Cannot read propert|is not a function|is not defined|' +
        'Object reference not set|\bcompil(e|ation) (error|failed)\b|\bbuild failed\b'
    if ($message -match $notACheck) { return $false }
    return $message -match '(?i)\b(assert\w*|expect(ed)?|should|AssertionError|to(Be|Equal|StrictEqual|Contain|Have\w*|Match\w*|Throw\w*)|but (was|got|received)|received:|actual:)\b|Assert\.'
}

# The value a skipped case has in a run's cases. A skipped test is neither passed nor failed:
# found in review, it was read as passed, so a skipped test could count as green or as proof that
# a behaviour still holds.
$SkippedCase = '<skipped>'

# The cases of a JUnit report (as run-tests.ps1 writes it): name => $null (passed), the failure
# message, or $SkippedCase.
function Read-Cases([string]$report) {
    $cases = @{}
    if (-not (Test-Path $report)) { return $cases }
    [xml]$xml = Get-Content -Raw -Encoding UTF8 $report
    foreach ($case in $xml.SelectNodes('//testcase')) {
        $key = "$($case.classname) > $($case.name)"
        $failure = $case.SelectSingleNode('failure|error')
        $cases[$key] = if ($failure) { [string]$failure.GetAttribute('message') }
            elseif ($case.SelectSingleNode('skipped')) { $SkippedCase } else { $null }
    }
    return $cases
}

# Build errors with the fix that the original code's test log does not have.
function Get-NewBuildErrors([string]$fixLog, [string]$baseLog, [string]$work) {
    $read = { param($path) if (Test-Path $path) { @(Select-String -LiteralPath $path -Pattern 'error (CS|TS|MSB)\d+' | ForEach-Object {
                ($_.Line.Trim() -replace [regex]::Escape((Join-Path $work 'fix')), '' -replace [regex]::Escape((Join-Path $work 'base')), '' -replace '\s*\[[^\]]*\]\s*$', '') }) } else { @() } }
    $base = @(& $read $baseLog)
    return @(& $read $fixLog | Where-Object { $base -notcontains $_ } | Select-Object -Unique -First 15)
}

# Adds one Claude Code call's tokens (input, output and cached) and cost to $spent[$kind].
function Add-ClaudeUsage($spent, [string]$kind, $meta) {
    if (-not $spent.ContainsKey($kind)) { $spent[$kind] = @{ tokens = [int64]0; cached = [int64]0; cents = [int64]0 } }
    if (-not $meta -or -not $meta.usage) { return }
    $u = $meta.usage
    $spent[$kind].tokens += [int64]$u.input_tokens + [int64]$u.output_tokens + [int64]$u.cache_creation_input_tokens + [int64]$u.cache_read_input_tokens
    $spent[$kind].cached += [int64]$u.cache_read_input_tokens
    $spent[$kind].cents += [int64][Math]::Round([double]$meta.total_cost_usd * 100)
}

# The tokens (all and read from cache) and cost of the given kinds of call since $sent[$group] was last taken.
function Get-UsageSince($spent, $sent, [string]$group, [string[]]$kinds) {
    $tokens = [int64]0; $cached = [int64]0; $cents = [int64]0
    foreach ($kind in $kinds) {
        if ($spent.ContainsKey($kind)) { $tokens += $spent[$kind].tokens; $cached += [int64]$spent[$kind].cached; $cents += $spent[$kind].cents }
    }
    $before = if ($sent.ContainsKey($group)) { $sent[$group] } else { @{ tokens = [int64]0; cached = [int64]0; cents = [int64]0 } }
    $sent[$group] = @{ tokens = $tokens; cached = $cached; cents = $cents }
    return @{ tokens = $tokens - $before.tokens; cached_tokens = $cached - [int64]$before.cached; cost_cents = $cents - $before.cents }
}

# Each case's target (test project, or npm:<folder>), as run-tests.ps1 marks its <testsuite>.
function Read-CaseTargets([string]$report) {
    $targets = @{}
    if (-not (Test-Path $report)) { return $targets }
    [xml]$xml = Get-Content -Raw -Encoding UTF8 $report
    foreach ($suite in $xml.SelectNodes('//testsuite[@target]')) {
        foreach ($case in $suite.SelectNodes('.//testcase')) { $targets["$($case.classname) > $($case.name)"] = $suite.GetAttribute('target') }
    }
    return $targets
}

# What one referee run proved for a set of test ids, and the exact cases that are those ids (only
# the fix's test files run in red and green, so a short id cannot reach another file's test):
#   FAIL_TARGET_SIGNATURE   every id ran, at least one failed a check and the others passed
#   PASS                    every id ran and passed, and the test run itself ended well
#   FAIL_DIFFERENT_SIGNATURE a failure that is not a failed check
#   INCONCLUSIVE            an id ran no case or was skipped; or every id passed but the test run
#                           exited with an error; the run's own outcome when nothing ran
# Ids that pass on the original code are guards of behaviour that already works.
# Green still needs every id to pass.
function Get-IdsOutcome($run, [string[]]$ids) {
    if ($run.cases.Count -eq 0) { return @{ outcome = $run.outcome; signature = $null; keys = @() } }
    $failing = @(); $passing = 0; $keys = @()
    foreach ($id in $ids) {
        $found = @(Find-TestCases $run.cases $id)
        if (-not $found) { return @{ outcome = 'INCONCLUSIVE'; signature = "No test ran for: $(Limit $id 200)"; keys = $keys } }
        $keys += @($found | ForEach-Object { $_.Key })
        if (@($found | Where-Object { $_.Value -eq $SkippedCase })) {
            return @{ outcome = 'INCONCLUSIVE'; signature = "Skipped, so not run: $(Limit $id 200)"; keys = $keys }
        }
        $failed = @($found | Where-Object { $null -ne $_.Value })
        if ($failed) { $failing += $failed[0] } else { $passing++ }
    }
    if ($passing -eq $ids.Count) {
        if ($run.outcome -eq 'ENVIRONMENT_ERROR') {
            return @{ outcome = 'INCONCLUSIVE'; signature = 'The named tests passed, but the test run exited with an error.'; keys = $keys }
        }
        return @{ outcome = 'PASS'; signature = $null; keys = $keys }
    }
    $other = @($failing | Where-Object { -not (Test-AssertionFailure $_.Value) })
    if ($other) {
        return @{ outcome = 'FAIL_DIFFERENT_SIGNATURE'; signature = (Limit "$($other[0].Key): $($other[0].Value)" 2000); keys = $keys }
    }
    $count = if ($passing) { "$($failing.Count) of $($ids.Count) new tests fail on the original code, showing the defect; the other $passing pass and guard behaviour that must not change. " } else { '' }
    return @{ outcome = 'FAIL_TARGET_SIGNATURE'; signature = (Limit "$count$($failing[0].Key): $($failing[0].Value)" 2000); keys = $keys }
}

# The test ids Claude Code expected to fail on the original code (not in its guard ids) that passed
# there: the scenario they name may not be reproduced. A warning, not a refusal; with no labels at
# all ($guards $null) nothing is expected.
function Get-UnprovedBugTests($run, [string[]]$ids, $guards) {
    if ($null -eq $guards -or $run.cases.Count -eq 0) { return @() }
    # By the cases they resolve to, so a short and a full name of one test match.
    $guardKeys = @($guards | Where-Object { $_ } | ForEach-Object { Find-TestCases $run.cases "$_" } | ForEach-Object { $_.Key })
    $unproved = @()
    foreach ($id in $ids) {
        $found = @(Find-TestCases $run.cases $id)
        if (-not $found -or @($found | Where-Object { $guardKeys -contains $_.Key })) { continue }
        if (-not @($found | Where-Object { $null -ne $_.Value })) { $unproved += $id }
    }
    return $unproved
}

# A case's test method: its key without a trailing argument list ("Class > Test(adults: 2, ...)").
function Get-CaseMethod([string]$key) {
    $at = $key.LastIndexOf(' > ')
    $name = if ($at -ge 0) { $key.Substring($at + 3) } else { $key }
    $open = $name.IndexOf('(')
    if ($open -le 0 -or -not $name.EndsWith(')')) { return $key }
    return $key.Substring(0, $key.Length - $name.Length + $open).TrimEnd()
}

# A run's cases by test method: failing when any case failed (its first message), skipped when every
# case was skipped, otherwise passed ($null).
function Group-CasesByMethod($cases) {
    $methods = @{}
    foreach ($case in $cases.GetEnumerator()) {
        $method = Get-CaseMethod $case.Key
        $value = $case.Value
        if (-not $methods.ContainsKey($method)) { $methods[$method] = $value; continue }
        $current = $methods[$method]
        if ($null -ne $current -and $current -ne $SkippedCase) { continue }       # failing stays failing
        if ($null -ne $value -and $value -ne $SkippedCase) { $methods[$method] = $value; continue }
        if ($null -eq $value) { $methods[$method] = $null }                          # one passed: not all skipped
    }
    return $methods
}

# A suite's changes against the original code: newly failing cases, cases that passed before and
# are gone with the fix (found in review: a fix that stopped a test project from building dropped
# its cases and the suite said PASS), and cases that passed before and are skipped with the fix.
# A case skipped in both runs changes nothing. The fix's own cases ($own, exact keys from red
# and green) are judged there; a test that disappeared from one of the fix's own test classes may
# be an updated existing test, so it is listed apart ("removed") for an engineer. A run that exited with an error
# though no case failed proves nothing: the outcome is then at best INCONCLUSIVE.
# Compared case by case; only a case whose exact name is missing from the other run is matched by
# its test method: a parameterized test's name carries its arguments, and generated ones
# (AutoFixture) differ on every run. Found on a replay of a real ticket: 84 tests were "broken" that
# only had new random names. Found in review: comparing every test by method hid new breaks (one
# case of two newly failing, a case dropped), so renamed cases are matched by count per method.
function Get-SuiteBreaks($before, $after, [string[]]$own) {
    $failing = { param($value) $null -ne $value -and $value -ne $SkippedCase }
    $ownClasses = @($own | ForEach-Object { ($_ -split ' > ', 2)[0] } | Select-Object -Unique)
    $beforeMethods = Group-CasesByMethod $before.cases
    $afterMethods = Group-CasesByMethod $after.cases
    $broken = New-Object System.Collections.Generic.List[string]
    $already = New-Object System.Collections.Generic.List[string]
    $renamedIn = @{}  # method -> cases of the fix's run whose exact name is not in the original's
    foreach ($case in $after.cases.GetEnumerator()) {
        if ($own -contains $case.Key) { continue }
        if ($before.cases.ContainsKey($case.Key)) {
            $was = $before.cases[$case.Key]
            if ($null -eq $case.Value) { continue }
            if ($case.Value -eq $SkippedCase) {
                if ($null -eq $was) { $broken.Add("$($case.Key) (skipped with the fix)") }
                continue
            }
            if (& $failing $was) { $already.Add($case.Key) } else { $broken.Add($case.Key) }
            continue
        }
        $method = Get-CaseMethod $case.Key
        $renamedIn[$method] = 1 + [int]$renamedIn[$method]
        if ($null -eq $case.Value) { continue }
        $known = $beforeMethods.ContainsKey($method)
        $was = if ($known) { $beforeMethods[$method] } else { $null }
        if ($case.Value -eq $SkippedCase) {
            if ($known -and $null -eq $was) { $broken.Add("$method (skipped with the fix)") }
            continue
        }
        if ($known -and (& $failing $was)) { $already.Add($method) } else { $broken.Add($case.Key) }
    }
    # Cases that passed before and whose exact name is gone: renamed when the method has as many new
    # names in the fix's run, dropped otherwise.
    $gone = @{}; $removed = New-Object System.Collections.Generic.List[string]
    foreach ($case in $before.cases.GetEnumerator()) {
        if ($null -ne $case.Value -or $after.cases.ContainsKey($case.Key)) { continue }
        if ($own -contains $case.Key) { continue }
        if ($ownClasses -contains ($case.Key -split ' > ', 2)[0]) { $removed.Add($case.Key); continue }
        $method = Get-CaseMethod $case.Key
        $gone[$method] = 1 + [int]$gone[$method]
    }
    foreach ($method in @($gone.Keys | Sort-Object)) {
        $missing = $gone[$method] - [int]$renamedIn[$method]
        if ($missing -gt 0) {
            # The whole method, when none of its cases runs with the fix; else how many cases.
            $broken.Add($(if (-not $afterMethods.ContainsKey($method)) { "$method (no longer runs with the fix)" } else { "$method ($missing case(s) no longer run with the fix)" }))
        }
    }
    $broken = @($broken | Select-Object -Unique); $already = @($already | Select-Object -Unique)
    $outcome = if ($before.cases.Count -eq 0) { 'INCONCLUSIVE' }
        elseif ($after.cases.Count -eq 0) { 'FAIL_DIFFERENT_SIGNATURE' }
        elseif ($broken) { 'FAIL_DIFFERENT_SIGNATURE' }
        elseif ($before.outcome -eq 'ENVIRONMENT_ERROR' -or $after.outcome -eq 'ENVIRONMENT_ERROR') { 'INCONCLUSIVE' }
        else { 'PASS' }
    if ($after.cases.Count -eq 0 -and $before.cases.Count -gt 0) { $broken = @('no test of the suite ran with the fix') }
    return @{ outcome = $outcome; broken = $broken; already = $already; removed = @($removed | Select-Object -Unique) }
}

# A log as it may leave the machine: credentials in URLs, tokens and passwords masked, and cut
# to $maxBytes (found in review: build output went to the bucket as it was).
function Protect-Log([string]$path, [int]$maxBytes = 5MB) {
    if (-not (Test-Path -LiteralPath $path)) { return }
    $bytes = [IO.File]::ReadAllBytes($path)
    $cut = $bytes.Length -gt $maxBytes
    $text = ConvertFrom-LogBytes $bytes $maxBytes
    $text = Protect-Text $text
    if ($cut) { $text += "`n[cut: the log was longer]" }
    [IO.File]::WriteAllText($path, $text, [Text.UTF8Encoding]::new($false))
}

# A log's text in its own encoding: read as UTF-8, a UTF-16 log hides every credential from masking.
function ConvertFrom-LogBytes([byte[]]$bytes, [int]$maxBytes) {
    $count = [Math]::Min($bytes.Length, $maxBytes)
    if ($count -ge 2 -and $bytes[0] -eq 0xFF -and $bytes[1] -eq 0xFE) { return [Text.Encoding]::Unicode.GetString($bytes, 2, ($count - 2) -band -2) }
    if ($count -ge 2 -and $bytes[0] -eq 0xFE -and $bytes[1] -eq 0xFF) { return [Text.Encoding]::BigEndianUnicode.GetString($bytes, 2, ($count - 2) -band -2) }
    if ($count -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) { return [Text.Encoding]::UTF8.GetString($bytes, 3, $count - 3) }
    # UTF-16 without a byte order mark: most odd bytes are zero in Latin text.
    $sample = [Math]::Min($count, 4096) -band -2
    $zeros = 0
    for ($i = 1; $i -lt $sample; $i += 2) { if ($bytes[$i] -eq 0) { $zeros++ } }
    if ($sample -ge 4 -and $zeros -gt ($sample / 4)) { return [Text.Encoding]::Unicode.GetString($bytes, 0, $count -band -2) }
    return [Text.Encoding]::UTF8.GetString($bytes, 0, $count)
}

# Credentials masked in text. Found in review: GITHUB_TOKEN=, DB_PASSWORD=, "password": "x", a token
# as a URL's user, "Authorization: token x" and bare token formats all went through.
function Protect-Text([string]$text) {
    # A URL's user part, with or without a password: https://user:pat@host, https://ghp_x@host.
    $text = $text -replace '(?i)\b(https?://)[^/\s@]+@', '$1***@'
    # A key that names a secret, also inside a longer name (GITHUB_TOKEN, DB_PASSWORD, AZURE_DEVOPS_EXT_PAT)
    # and with quotes around it (JSON, YAML): the value after = or : is masked.
    $keys = 'password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|client[_-]?secret|pat|connection[_-]?string|credentials?'
    $text = $text -replace ("(?i)\b([A-Za-z0-9_.-]*(?:$keys))([""']?\s*[=:]\s*[""']?)[^\s""',;}]+"), '$1$2***'
    # Authorization headers, whatever the scheme.
    $text = $text -replace '(?i)\b(authorization\s*:\s*)(\S+\s+)?\S+', '$1***'
    $text = $text -replace '(?i)\b(bearer|basic|token)\s+[A-Za-z0-9._~+/=-]{8,}', '$1 ***'
    # Token formats that need no name around them.
    $formats = @(
        '\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}', '\bgithub_pat_[A-Za-z0-9_]{20,}', '\bglpat-[A-Za-z0-9_-]{20,}',
        '\bAKIA[0-9A-Z]{16}\b', '\bAIza[0-9A-Za-z_-]{35}\b', '\bxox[abprs]-[A-Za-z0-9-]{10,}',
        '\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}',
        '\b[a-z0-9]{52}\b'  # an Azure DevOps personal access token
    )
    foreach ($format in $formats) { $text = $text -creplace $format, '***' }
    return $text
}

# Why a listing of the bucket failed, or $null when it did not ("no tasks" is not a failure).
# gcloud's sign-in expires (seen on 28 Nov: "Reauthentication failed"); the agent then listed an
# "empty" bucket for ever, so a ticket waited an hour and ended with no fix and no sign of why.
function Get-ListingProblem([int]$exitCode, [string[]]$errors) {
    if ($exitCode -eq 0) { return $null }
    $text = ($errors -join ' ')
    if ($text -match '(?i)matched no objects') { return $null }
    # Not the bare word "credentials": a gcloud warning carrying it was read as signed out (review).
    if ($text -match '(?i)reauthenticat|auth tokens|gcloud auth login|no credentialed accounts') { return 'signed_out' }
    if ($text -match '(?i)\b403\b|permission|AccessDenied|does not have storage') { return 'no_access' }
    return 'unreachable'
}

# Takes a lock by name in this Windows session ("Local\..."), or returns $null when another process
# holds it. A lock left by a process that was killed is free (Windows reports it as abandoned), so
# it is taken. Across sessions, the agent locks its work folder instead (Enter-WorkRootLock).
function Enter-SessionLock([string]$name) {
    $lock = New-Object System.Threading.Mutex($false, $name)
    $taken = $false
    try { $taken = $lock.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $taken = $true }
    if ($taken) { return $lock }
    $lock.Dispose()
    return $null
}

# Seconds before the agent is started again after it stopped. A run that lasted 10 minutes or
# more resets the count, so one crash costs a minute; a crash loop backs off to 10 minutes.
function Get-RestartDelay([int]$quickFailures) {
    if ($quickFailures -le 1) { return 60 }
    return [Math]::Min(600, 60 * [Math]::Pow(2, $quickFailures - 1))
}

# The command line the scheduled task runs. Every value is quoted; a value with a double quote
# or a line break is refused, as it could end the quoting and add arguments.
function ConvertTo-TaskArguments([string]$script, $values) {
    $parts = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-File', "`"$script`"")
    foreach ($key in $values.Keys) {
        $value = [string]$values[$key]
        if ($key -notmatch '^[A-Za-z]+$') { throw "Not a parameter name: $key" }
        if ($value -match '["\r\n]' -or $value -eq '') { throw "The value of -$key cannot be used in a scheduled task." }
        # Backslashes before the closing quote are doubled: "C:\logs\" would otherwise escape it.
        $value = $value -replace '(\\+)$', '$1$1'
        $parts += "-$key"
        $parts += "`"$value`""
    }
    return ($parts -join ' ')
}

# Claude Code reads the whole ticket (comments, attachments, links, past pull requests) through
# Microsoft's Azure DevOps MCP server, read-only. The version is pinned: tool names change between
# releases, and the allow-list below must match them.
$AdoMcpPackage = '@azure-devops/mcp@2.11.1'
# The only Azure DevOps tools Claude Code may call. The token is read-only too: two locks.
$AdoReadTools = @('mcp__ado__wit_work_item', 'mcp__ado__wit_work_item_attachment',
    'mcp__ado__repo_pull_request', 'mcp__ado__repo_pull_request_thread')
# The same server's tools that write, refused by name as well.
$AdoWriteTools = @('mcp__ado__wit_work_item_write', 'mcp__ado__wit_work_item_comment_write',
    'mcp__ado__wit_work_item_link_write', 'mcp__ado__wit_work_item_attachment_upload',
    'mcp__ado__wit_work_item_attachment_link', 'mcp__ado__wit_backlog', 'mcp__ado__wit_query',
    'mcp__ado__repo_file_write', 'mcp__ado__repo_pull_request_write',
    'mcp__ado__repo_pull_request_thread_write', 'mcp__ado__repo_create_branch')

# The Azure DevOps organization of a work item's address, or $null.
function Get-AdoOrganization([string]$url) {
    if ($url -match '^https://dev\.azure\.com/([A-Za-z0-9][A-Za-z0-9-]{0,49})/') { return $Matches[1] }
    if ($url -match '^https://([A-Za-z0-9][A-Za-z0-9-]{0,49})\.visualstudio\.com/') { return $Matches[1] }
    return $null
}

# The MCP configuration for Claude Code. It names no token, and Claude Code's own environment
# holds none: ado-mcp.cmd decrypts the token file (Windows DPAPI, this user only) and sets it for the
# MCP server process alone (found in review: the token sat in Claude Code's environment).
function New-AdoMcpConfig([string]$organization, [string]$tokenFile, [string]$launcher) {
    if ($organization -notmatch '^[A-Za-z0-9][A-Za-z0-9-]{0,49}$') { throw "Not an Azure DevOps organization: $organization" }
    foreach ($path in $tokenFile, $launcher) {
        if (-not $path -or $path -match '[\s"&|<>^%]') { throw "Not a path the MCP launcher can take: $path" }
    }
    $server = [ordered]@{ type = 'stdio'; command = 'cmd'
        args = @('/c', $launcher, $tokenFile, $organization, $AdoMcpPackage, $VisionIqCommentMarker) }
    return ([ordered]@{ mcpServers = [ordered]@{ ado = $server } } | ConvertTo-Json -Depth 6)
}

# The token for the MCP server, saved encrypted for this Windows user (DPAPI) for the length of
# a Claude Code call; ado-mcp-token.ps1 reads it back.
function Save-AdoToken([string]$pat, [string]$path) {
    $secure = ConvertTo-SecureString (ConvertTo-AdoMcpToken $pat) -AsPlainText -Force
    [IO.File]::WriteAllText($path, (ConvertFrom-SecureString $secure))
}

# What the Claude Code stream says (--output-format stream-json): its final result (session,
# turns, cost, answer), how often each tool was called, which calls failed, and the Azure DevOps
# work items and pull requests that calls which succeeded asked for. Tool calls and their results
# are what Claude Code did, not what it says it did (found in review: a failed call counted as the
# ticket read).
function Read-ClaudeStream([string[]]$lines) {
    $meta = $null; $tools = @{}; $ok = @{}; $failed = @{}; $calls = @{}; $items = New-Object System.Collections.Generic.List[string]
    foreach ($line in $lines) {
        if (-not $line -or $line[0] -ne '{') { continue }
        $event = try { $line | ConvertFrom-Json } catch { $null }
        if (-not $event) { continue }
        if ($event.type -eq 'result') { $meta = $event }
        foreach ($block in @($event.message.content)) {
            if ($event.type -eq 'assistant' -and $block.type -eq 'tool_use' -and $block.name) {
                $name = "$($block.name)"
                $tools[$name] = 1 + [int]$tools[$name]
                if ($block.id) { $calls["$($block.id)"] = $block }
            }
            if ($event.type -eq 'user' -and $block.type -eq 'tool_result' -and $calls.ContainsKey("$($block.tool_use_id)")) {
                $call = $calls["$($block.tool_use_id)"]; $name = "$($call.name)"
                if ($block.is_error -eq $true) { $failed[$name] = 1 + [int]$failed[$name]; continue }
                $ok[$name] = 1 + [int]$ok[$name]
                foreach ($item in @(Get-AdoItems $name $call.input)) { if (-not $items.Contains($item)) { $items.Add($item) } }
            }
        }
    }
    return @{ meta = $meta; tools = $tools; ok = $ok; failed = $failed; items = @($items | Select-Object -First 30) }
}

# The work items and pull requests an Azure DevOps tool call asked for, as "work_item:<id>" or
# "pull_request:<id>" (ids only; nothing the call returned).
function Get-AdoItems([string]$name, $request) {
    if ($null -eq $request -or $name -notlike 'mcp__ado__*') { return @() }
    $kind = if ($name -like 'mcp__ado__repo_pull_request*') { 'pull_request' } else { 'work_item' }
    $keys = if ($kind -eq 'pull_request') { '^(pullRequestId|pullRequestIds|id)$' } else { '^(id|ids|workItemId|workItemIds)$' }
    return @($request.PSObject.Properties | Where-Object { $_.Name -match $keys } | ForEach-Object { @($_.Value) } |
        ForEach-Object { "$_" } | Where-Object { $_ -match '^\d{1,10}$' } | ForEach-Object { "${kind}:$_" } | Select-Object -Unique)
}

# Whether Claude Code read the ticket from Azure DevOps, from the calls it made and how they
# ended: "used" only when at least one succeeded.
function Get-AdoContext([bool]$available, $read) {
    if (-not $available) { return [ordered]@{ ado = 'unavailable'; calls = @{}; failed = @{}; items = @() } }
    $pick = { param($counts) $out = [ordered]@{}
        foreach ($name in @($counts.Keys | Sort-Object)) { if ($name -like 'mcp__ado__*') { $out[(Limit ($name -replace '^mcp__ado__', '') 100)] = [int]$counts[$name] } }
        $out }
    $calls = & $pick $read.ok; $failed = & $pick $read.failed
    return [ordered]@{ ado = $(if ($calls.Count) { 'used' } else { 'not_used' }); calls = $calls; failed = $failed
        items = @(@($read.items) | Where-Object { $_ -match '^(work_item|pull_request):\d{1,10}$' } | Select-Object -First 30) }
}

# How a named test ran in a referee run: PASS; FAIL; SKIPPED (never a pass); NOT_RUN when
# no case matches it; ERROR when it passed but the test run itself exited with an error (its
# result is not trusted).
function Get-CaseOutcome($run, [string]$id) {
    if (-not $id) { return 'NOT_RUN' }
    $found = @(Find-TestCases $run.cases $id)
    if (-not $found) { return 'NOT_RUN' }
    if (@($found | Where-Object { $_.Value -eq $SkippedCase })) { return 'SKIPPED' }
    if (@($found | Where-Object { $null -ne $_.Value })) { return 'FAIL' }
    if ($run.outcome -eq 'ENVIRONMENT_ERROR') { return 'ERROR' }
    return 'PASS'
}

# One agent per work folder. A lock file held open while the agent runs: unlike a named lock in
# a Windows session, it also stops an agent of another session or user that shares the folder, and
# Windows releases it when the process ends, even when it is killed. $null when another holds it.
function Enter-WorkRootLock([string]$root) {
    New-Item -ItemType Directory -Force -Path $root | Out-Null
    try {
        return [IO.File]::Open((Join-Path $root 'agent.lock'), [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    } catch [System.UnauthorizedAccessException] {
        # Not "in use": this user may not write there (a folder another user created). Said as it
        # is, rather than waited on for ever.
        throw "This Windows user cannot write to $root; give it access, or start the agent with another -WorkRoot."
    } catch {
        return $null
    }
}

# The server reads a PAT as base64 of "<any name>:<PAT>" (docs/GETTINGSTARTED.md, 2.11.1).
function ConvertTo-AdoMcpToken([string]$pat) {
    return [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes("visioniq:$pat"))
}

# The JSON objects written whole in a text, outermost only, in order: each { with its matching },
# braces inside strings not counted.
function Get-JsonObjects([string]$text) {
    $objects = New-Object System.Collections.Generic.List[string]
    $depth = 0; $start = -1; $inString = $false; $escaped = $false
    for ($i = 0; $i -lt $text.Length; $i++) {
        $c = $text[$i]
        if ($inString) {
            if ($escaped) { $escaped = $false } elseif ($c -eq '\') { $escaped = $true } elseif ($c -eq '"') { $inString = $false }
            continue
        }
        if ($c -eq '"' -and $depth -gt 0) { $inString = $true }
        elseif ($c -eq '{') { if ($depth -eq 0) { $start = $i }; $depth++ }
        elseif ($c -eq '}' -and $depth -gt 0) { $depth--; if ($depth -eq 0) { $objects.Add($text.Substring($start, $i - $start + 1)) } }
    }
    return $objects
}

# The second-pass reviewer's answer: the last JSON object in its last message that has a verdict
# (it may come inside a code fence, after a sentence, after a code snippet or before a closing
# remark: found in review, those were read as no answer and held a good fix), or $null.
function ConvertFrom-ReviewAnswer([string]$text) {
    if (-not $text) { return $null }
    $answer = $null
    $objects = @(Get-JsonObjects $text)
    for ($i = $objects.Count - 1; $i -ge 0 -and -not $answer; $i--) {
        $candidate = try { $objects[$i] | ConvertFrom-Json } catch { $null }
        if ($candidate -and "$($candidate.verdict)" -in @('ok', 'revise')) { $answer = $candidate }
    }
    if (-not $answer) { return $null }
    if ($answer.PSObject.Properties.Name -notcontains 'findings' -or $answer.findings -isnot [array]) { return $null }
    if ("$($answer.impact_check)".Trim().Length -lt $MinImpactCheckChars) { return $null }
    # A finding with no text (empty, null, or an object without "text") makes the whole answer
    # unreadable: dropping it could drop a blocker (found in review).
    foreach ($item in @($answer.findings)) {
        $said = if ($item -is [string]) { $item } elseif ($item) { "$($item.text)" } else { '' }
        if (-not $said.Trim()) { return $null }
    }
    # A finding as sent, normalised: a plain line (an older answer) or a value not known is kept,
    # and blocks (Test-FindingBlocks). None is cut here: blocking findings are never dropped.
    $findings = @(@($answer.findings) | ForEach-Object {
            $item = if ($_ -is [string]) { [pscustomobject]@{ text = $_ } } else { $_ }
            $status = "$($item.status)".ToLower()
            [ordered]@{
                id = $(if ("$($item.id)" -match '^F\d{1,3}$') { "$($item.id)" } else { '' })
                severity = "$($item.severity)".ToLower(); category = "$($item.category)".ToLower()
                status = $(if ($status -in 'open', 'resolved', 'withdrawn') { $status } else { 'open' })
                text = (Limit ([string]$item.text) $MaxFindingChars)
                resolution = (Limit ([string]$item.resolution) $MaxFindingChars) }
        })
    # Found in review: "revise" with no findings counted as a clean review. Asking for changes
    # without naming them is a blocking finding.
    if ("$($answer.verdict)" -eq 'revise' -and -not @($findings | Where-Object { $_.status -eq 'open' }).Count) {
        $findings += [ordered]@{ id = ''; severity = 'blocking'; category = 'incomplete'; status = 'open'; text = 'The reviewer asked for changes without naming them.'; resolution = '' }
    }
    return [pscustomobject]@{ verdict = "$($answer.verdict)"; findings = $findings; impact_check = (Limit ([string]$answer.impact_check) 600) }
}

# Why a review gave no answer, from Claude Code's own end state: @{ code; text }. The code goes
# with the progress step; the text to the result, the ticket and the agent's log.
function Get-ReviewFailure($answer, [bool]$timedOut, [int]$turns) {
    if ($timedOut) { return @{ code = 'timeout'; text = 'the review ran out of time before the test check' } }
    if ("$($answer.subtype)" -eq 'error_max_turns') { return @{ code = 'max_turns'; text = "the review used all its $turns turns before it answered" } }
    if (-not $answer) { return @{ code = 'no_answer'; text = 'the reviewer ended without an answer' } }
    if ($answer.is_error) { return @{ code = 'error'; text = "the review ended with an error ($(Limit "$($answer.subtype)" 60))" } }
    return @{ code = 'unreadable'; text = 'the reviewer gave no readable answer' }
}

# Whether an open finding holds the fix: all do but advice of an advisory kind. A missing or
# unknown severity or kind blocks (the service judges the same way: blocks in local_fix.py).
function Test-FindingBlocks($finding) {
    return -not ("$($finding.severity)" -eq 'advisory' -and $AdvisoryCategories -contains "$($finding.category)")
}

# The findings of one fix across its review rounds, by id. A later review closes an earlier finding
# only with the evidence in "resolution": "resolved" (the code now handles it), or "withdrawn"
# when the fix disputed it; without that it stays open. It may reopen one. A finding it does not
# mention stays as it was, so a review that forgets or contradicts an earlier one cannot clear it,
# and a blocking finding never becomes advice. A new finding starts open with the next id, as does
# one without a known id or whose id this answer already used.
function Update-FindingLedger($ledger, $answer, [int]$round) {
    $entries = @($ledger | Where-Object { $_ })
    $next = 1 + (@($entries | ForEach-Object { [int]"$($_.id)".Substring(1) }) + 0 | Measure-Object -Maximum).Maximum
    $used = @{}
    foreach ($found in @($answer.findings)) {
        $known = if ($found.id -and -not $used.ContainsKey($found.id)) { $entries | Where-Object { $_.id -eq $found.id } | Select-Object -First 1 }
        if ($found.id) { $used[$found.id] = $true }
        if ($known) {
            if ($found.status -eq 'open') { $known.status = 'open' }
            elseif ($known.status -eq 'open' -and "$($found.resolution)".Trim().Length -ge $MinResolutionChars -and
                ($found.status -eq 'resolved' -or $known.response -eq 'disputed')) {
                $known.status = $found.status; $known.resolution = $found.resolution
            }
            if (-not (Test-FindingBlocks $known) -and (Test-FindingBlocks $found)) { $known.severity = $found.severity; $known.category = $found.category }
            continue
        }
        $entries += [ordered]@{ id = "F$next"; severity = $found.severity; category = $found.category; status = 'open'
            text = $found.text; round = $round; response = ''; evidence = ''; resolution = '' }
        $next++
    }
    # Open blocking findings first, then open advice, then closed ones: the order they are kept in.
    $open = @($entries | Where-Object { $_.status -eq 'open' })
    return @(@($open | Where-Object { Test-FindingBlocks $_ }) + @($open | Where-Object { -not (Test-FindingBlocks $_) }) +
        @($entries | Where-Object { $_.status -ne 'open' }))
}

# The fix's answer to each finding it was sent back with, from visioniq-fix.json "responses".
function Set-FindingResponses($ledger, $responses) {
    foreach ($response in @($responses | Where-Object { $_ })) {
        $entry = @($ledger) | Where-Object { $_.id -eq "$($response.id)" } | Select-Object -First 1
        if (-not $entry) { continue }
        $answer = "$($response.answer)".ToLower()
        $entry.response = $(if ($answer -in 'accepted', 'disputed') { $answer } else { '' })
        $entry.evidence = Limit ([string]$response.detail) $MaxFindingChars
    }
    return @($ledger)
}

# The findings as the result sends them (LocalFinding in app/defect/local_fix.py), in the ledger's
# order: open blocking findings come first, so a cut never drops one before advice or closed ones.
function ConvertTo-ResultFindings($ledger) {
    return @(@($ledger) | Where-Object { $_ } | Select-Object -First $MaxReviewFindings | ForEach-Object {
            [ordered]@{ id = $_.id; severity = (Limit $_.severity 100); category = (Limit $_.category 100); status = $_.status
                text = $_.text; response = $_.response; evidence = $_.evidence; resolution = $_.resolution } })
}

# What the fix found before changing code (LocalImpact in app/defect/local_fix.py).
function ConvertTo-ResultImpact($impact) {
    if (-not $impact) { return $null }
    return [ordered]@{
        callers = @(@($impact.callers) | Where-Object { $_ } | Select-Object -First 12 | ForEach-Object { Limit ([string]$_) 600 })
        cases = @(@($impact.cases) | Where-Object { $_ } | Select-Object -First 12 | ForEach-Object { Limit ([string]$_) 600 })
        changed = (Limit ([string]$impact.changed) 600) }
}

# The behaviours Claude Code checked its fix keeps, as VisionIQ accepts them (LocalRule in
# app/defect/local_fix.py); anything else is dropped. Rules about the brief's advice come first, so
# the 12 kept never drop one (found in review: a risk named only by a 13th rule held the fix).
function ConvertTo-ResultRules($rules) {
    $valid = @(@($rules) | Where-Object { $_ -and $_.rule -and "$($_.holds)" -in @('confirmed', 'not_confirmed') })
    $advice = @($valid | Where-Object { "$($_.source)" -match '(?<![\w-])ADV-\d+' })
    $others = @($valid | Where-Object { "$($_.source)" -notmatch '(?<![\w-])ADV-\d+' })
    return @(@($advice) + @($others) | Select-Object -First 12 | ForEach-Object {
            $rule = [ordered]@{ rule = (Limit ([string]$_.rule) 600); source = (Limit ([string]$_.source) 100)
                holds = "$($_.holds)"; reason = (Limit ([string]$_.reason) 600) }
            if ($_.test_id) { $rule.test_id = Limit ([string]$_.test_id) 300 }
            $rule })
}

# The fix-quality policy this agent follows: the service's QUALITY_POLICY (app/defect/local_fix.py).
$SupportedQualityPolicy = 'fix-quality-v2'

# The task's repository address, used only when it is an Azure DevOps https address of the task's
# own repository: the task comes from a bucket, and the agent runs the code it fetches.
function Get-TaskSource($task) {
    $source = "$($task.repository.source)"
    $pattern = '^https://(dev\.azure\.com/[A-Za-z0-9-]+|[A-Za-z0-9-]+\.visualstudio\.com)/[^\s@?#]+/_git/([^/\s@?#]+)$'
    if ($source -notmatch $pattern) { return $null }
    if ([Uri]::UnescapeDataString($Matches[2]) -ne "$($task.repository.id)") { return $null }
    return $source
}

# Marker on every comment VisionIQ posts (BriefCommentRenderer.MarkerPrefix).
$VisionIqCommentMarker = 'visioniq-brief'

# This machine's agent id, kept in the work folder so it survives restarts.
function Get-AgentId([string]$workRoot) {
    $file = Join-Path $workRoot 'agent-id.txt'
    $id = if (Test-Path $file) { (Get-Content -Raw $file).Trim() } else { '' }
    if ($id -notmatch '^[0-9a-f]{32}$') {
        $id = [guid]::NewGuid().ToString('N')
        [IO.File]::WriteAllText($file, $id)
    }
    return $id
}

# The heartbeat's content: idle, or busy with a task (the cloud reads "state").
# The task's steps so far, as the service reads fix-progress/<run>.json (local_fix.machine_steps).
function New-ProgressDocument([string]$run, $steps) {
    return ([ordered]@{ run_id = $run; steps = @($steps) } | ConvertTo-Json -Depth 5 -Compress)
}

function New-Heartbeat([string]$state, [string]$run, [string]$agentId = '') {
    $beat = [ordered]@{ agent_id = $agentId; state = $state; checked_at = [DateTimeOffset]::UtcNow.ToString('o') }
    if ($run) { $beat.run_id = $run }
    return ($beat | ConvertTo-Json -Compress)
}

# Each agent's heartbeat object: <prefix><agent id>.json (HEARTBEAT_PREFIX in app/defect/local_fix.py).
$HeartbeatPrefix = 'fix-agents/'

# Same as MAX_FINDING_CHARS in app/defect/local_fix.py.
$MaxFindingChars = 1500
# Findings kept across the review rounds of one fix (the service's MAX_REVIEW_FINDINGS).
$MaxReviewFindings = 12
# The only kinds of finding that may be advice (the service's ADVISORY_CATEGORIES).
$AdvisoryCategories = @('style', 'maintainability', 'test_quality', 'scope')
# Shortest reviewer's check of the impact analysis, and shortest evidence for closing a finding
# (the service's MIN_IMPACT_CHECK_CHARS and MIN_RESOLUTION_CHARS).
$MinImpactCheckChars = 20
$MinResolutionChars = 15

# Whether a task asks for the fix-quality policy. Only then does the agent run the second-pass
# review and send the result fields that go with it: a service that does not ask cannot read them
# yet (found in review: there was no safe order to update the agent and the service).
function Test-QualityRequested($task) {
    return -not [string]::IsNullOrWhiteSpace("$($task.quality_policy)")
}

# Where the read-only Azure DevOps token is kept for this Windows user: a file encrypted with DPAPI
# (set-ado-token.ps1), not an environment variable that every program the user starts can read.
function Get-AdoTokenPath {
    return (Join-Path $env:LOCALAPPDATA 'VisionIQ\ado-read-token.dpapi')
}

# The token from that file, or '' when there is none or it cannot be decrypted.
function Read-AdoTokenFile([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return '' }
    try {
        $secure = Get-Content -Raw -LiteralPath $path | ConvertTo-SecureString
        $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
        try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer) }
        finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
    } catch { return '' }
}

# Files an Azure DevOps attachment download may have left in the worktree (the MCP tool can save
# into a folder; found in review: they would be taken as part of the fix). Only new files of these
# kinds; a fix does not add screenshots or office documents.
function Get-DownloadedFiles($changes) {
    $kinds = '(?i)\.(png|jpe?g|gif|bmp|tiff?|webp|pdf|zip|7z|rar|docx?|xlsx?|pptx?|msg|eml)$'
    return @($changes | Where-Object { $_.status -eq 'added' -and "$($_.path)" -match $kinds } | ForEach-Object { $_.path })
}
