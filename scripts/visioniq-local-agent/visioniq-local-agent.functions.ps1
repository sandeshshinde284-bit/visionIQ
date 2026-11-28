# Helpers of visioniq-local-agent.ps1 that decide what is safe and what a run proved. Kept apart
# so tests/test-local-agent.ps1 can check them without Claude Code, git remotes or a bucket.

function Limit([string]$text, [int]$length) {
    if ($null -eq $text) { return '' }
    if ($text.Length -le $length) { $text } else { $text.Substring(0, $length) }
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

# One entry per past fix, its files together: the service lists a fix once per matching history
# record (seen live, 117024: PR 38439 five times in a list of eight).
function Merge-SimilarFixes($fixes) {
    return @($fixes | Where-Object { $_ -and $_.fix } | Group-Object { "$($_.fix)" } | ForEach-Object {
            $first = $_.Group[0]
            [pscustomobject]@{ ticket = $first.ticket; ticket_url = $first.ticket_url; fix = $first.fix
                files = @($_.Group | ForEach-Object { @($_.files) } | Where-Object { $_ } | Select-Object -Unique) } })
}

# How a past fix changed the files it names, from this repository's history: "PR <n>" is found by
# its merge commit ("Merged PR <n>: ..."), "commit <sha>" directly. $null when it is not in the
# history here. Read by the agent, not by Claude Code, whose commands stay those of the referee.
function Get-PastFixDiff([string]$repo, [string]$fix, [string[]]$files, [int]$maxLines = 120) {
    $sha = $null
    if ($fix -match '^commit ([0-9a-fA-F]{7,40})$') { $sha = $Matches[1] }
    elseif ($fix -match '^PR ([0-9]{1,9})$') {
        $sha = @(& git -C $repo log --all -1 --format=%H --fixed-strings "--grep=Merged PR $($Matches[1]):" 2>$null)[0]
    }
    if ("$sha" -notmatch '^[0-9a-fA-F]{7,40}$') { return $null }
    # Azure DevOps names files from the repository root ("/src/a.vue"); git refuses such a path (seen
    # live, 117024: no past change was found).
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

# What one referee run proved for a set of test ids, and the exact cases that are those ids (only
# the fix's test files run in red and green, so a short id cannot reach another file's test):
#   FAIL_TARGET_SIGNATURE   every id ran, at least one failed a check and the others passed
#   PASS                    every id ran and passed
#   FAIL_DIFFERENT_SIGNATURE a failure that is not a failed check
#   INCONCLUSIVE            an id ran no case; the run's own outcome when nothing ran at all
# Ids that pass on the original code are guards of behaviour that already works (seen with a real
# result, 117024: 5 of 8 named tests failed a check, 3 guards passed, and the fix was refused).
# Green still needs every id to pass.
function Get-IdsOutcome($run, [string[]]$ids) {
    if ($run.cases.Count -eq 0) { return @{ outcome = $run.outcome; signature = $null; keys = @() } }
    $failing = @(); $passing = 0; $keys = @()
    foreach ($id in $ids) {
        $found = @(Find-TestCases $run.cases $id)
        if (-not $found) { return @{ outcome = 'INCONCLUSIVE'; signature = "No test ran for: $(Limit $id 200)"; keys = $keys } }
        $keys += @($found | ForEach-Object { $_.Key })
        $failed = @($found | Where-Object { $null -ne $_.Value })
        if ($failed) { $failing += $failed[0] } else { $passing++ }
    }
    if ($passing -eq $ids.Count) { return @{ outcome = 'PASS'; signature = $null; keys = $keys } }
    $other = @($failing | Where-Object { -not (Test-AssertionFailure $_.Value) })
    if ($other) {
        return @{ outcome = 'FAIL_DIFFERENT_SIGNATURE'; signature = (Limit "$($other[0].Key): $($other[0].Value)" 2000); keys = $keys }
    }
    $count = if ($passing) { "$($failing.Count) of $($ids.Count) named tests failed a check; $passing passed as guards. " } else { '' }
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

# A suite's changes against the original code: newly failing cases, and cases that passed before
# and are gone with the fix (found in review: a fix that stopped a test project from building
# dropped its cases and the suite said PASS). The fix's own cases ($own, exact keys from red and
# green) are judged there; a test that disappeared from one of the fix's own test classes is an
# updated existing test, which the cloud lists for an engineer.
function Get-SuiteBreaks($before, $after, [string[]]$own) {
    $ownClasses = @($own | ForEach-Object { ($_ -split ' > ', 2)[0] } | Select-Object -Unique)
    $broken = @()
    foreach ($case in $after.cases.GetEnumerator()) {
        if ($null -eq $case.Value -or $own -contains $case.Key) { continue }
        if ($before.cases.ContainsKey($case.Key) -and $null -ne $before.cases[$case.Key]) { continue }
        $broken += $case.Key
    }
    foreach ($case in $before.cases.GetEnumerator()) {
        if ($null -ne $case.Value -or $after.cases.ContainsKey($case.Key)) { continue }
        if ($ownClasses -contains ($case.Key -split ' > ', 2)[0]) { continue }
        $broken += "$($case.Key) (no longer runs with the fix)"
    }
    $already = @($after.cases.GetEnumerator() | Where-Object { $null -ne $_.Value -and $before.cases.ContainsKey($_.Key) -and $null -ne $before.cases[$_.Key] } | ForEach-Object { $_.Key })
    $outcome = if ($before.cases.Count -eq 0) { 'INCONCLUSIVE' }
        elseif ($after.cases.Count -eq 0) { 'FAIL_DIFFERENT_SIGNATURE' }
        elseif ($broken) { 'FAIL_DIFFERENT_SIGNATURE' } else { 'PASS' }
    if ($after.cases.Count -eq 0 -and $before.cases.Count -gt 0) { $broken = @('no test of the suite ran with the fix') }
    return @{ outcome = $outcome; broken = $broken; already = $already }
}

# A log as it may leave the machine: credentials in URLs, tokens and passwords masked, and cut
# to $maxBytes (found in review: build output went to the bucket as it was).
function Protect-Log([string]$path, [int]$maxBytes = 5MB) {
    if (-not (Test-Path -LiteralPath $path)) { return }
    $bytes = [IO.File]::ReadAllBytes($path)
    $cut = $bytes.Length -gt $maxBytes
    $text = [Text.Encoding]::UTF8.GetString($bytes, 0, [Math]::Min($bytes.Length, $maxBytes))
    $text = Protect-Text $text
    if ($cut) { $text += "`n[cut: the log was longer]" }
    [IO.File]::WriteAllText($path, $text, [Text.UTF8Encoding]::new($false))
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

# S5: why a listing of the bucket failed, or $null when it did not ("no tasks" is not a failure).
# gcloud's sign-in expires (seen on 28 Nov: "Reauthentication failed"); the agent then listed an
# "empty" bucket for ever, so a ticket waited an hour and ended with no fix and no sign of why.
function Get-ListingProblem([int]$exitCode, [string[]]$errors) {
    if ($exitCode -eq 0) { return $null }
    $text = ($errors -join ' ')
    if ($text -match '(?i)matched no objects') { return $null }
    if ($text -match '(?i)reauthenticat|auth tokens|gcloud auth login|credentials') { return 'signed_out' }
    if ($text -match '(?i)\b403\b|permission|AccessDenied|does not have storage') { return 'no_access' }
    return 'unreachable'
}

# S5: takes a machine-wide lock by name, or returns $null when another process holds it. A lock left
# by a process that was killed is free (Windows reports it as abandoned), so it is taken.
function Enter-MachineLock([string]$name) {
    $lock = New-Object System.Threading.Mutex($false, $name)
    $taken = $false
    try { $taken = $lock.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $taken = $true }
    if ($taken) { return $lock }
    $lock.Dispose()
    return $null
}

# S5: seconds before the agent is started again after it stopped. A run that lasted 10 minutes or
# more resets the count, so one crash costs a minute; a crash loop backs off to 10 minutes.
function Get-RestartDelay([int]$quickFailures) {
    if ($quickFailures -le 1) { return 60 }
    return [Math]::Min(600, 60 * [Math]::Pow(2, $quickFailures - 1))
}

# S5: the command line the scheduled task runs. Every value is quoted; a value with a double quote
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

# S4: Claude Code reads the whole ticket (comments, attachments, links, past pull requests) through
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

# S4: the Azure DevOps organization of a work item's address, or $null.
function Get-AdoOrganization([string]$url) {
    if ($url -match '^https://dev\.azure\.com/([A-Za-z0-9][A-Za-z0-9-]{0,49})/') { return $Matches[1] }
    if ($url -match '^https://([A-Za-z0-9][A-Za-z0-9-]{0,49})\.visualstudio\.com/') { return $Matches[1] }
    return $null
}

# S4: the MCP configuration for Claude Code. It names no token, and Claude Code's own environment
# holds none: ado-mcp.cmd decrypts the token file (Windows DPAPI, this user only) and sets it for the
# MCP server process alone (found in review: the token sat in Claude Code's environment).
function New-AdoMcpConfig([string]$organization, [string]$tokenFile, [string]$launcher) {
    if ($organization -notmatch '^[A-Za-z0-9][A-Za-z0-9-]{0,49}$') { throw "Not an Azure DevOps organization: $organization" }
    foreach ($path in $tokenFile, $launcher) {
        if (-not $path -or $path -match '[\s"&|<>^%]') { throw "Not a path the MCP launcher can take: $path" }
    }
    $server = [ordered]@{ type = 'stdio'; command = 'cmd'
        args = @('/c', $launcher, $tokenFile, $organization, $AdoMcpPackage) }
    return ([ordered]@{ mcpServers = [ordered]@{ ado = $server } } | ConvertTo-Json -Depth 6)
}

# S4: the token for the MCP server, saved encrypted for this Windows user (DPAPI) for the length of
# a Claude Code call; ado-mcp-token.ps1 reads it back.
function Save-AdoToken([string]$pat, [string]$path) {
    $secure = ConvertTo-SecureString (ConvertTo-AdoMcpToken $pat) -AsPlainText -Force
    [IO.File]::WriteAllText($path, (ConvertFrom-SecureString $secure))
}

# S4: what the Claude Code stream says (--output-format stream-json): its final result (session,
# turns, cost, answer) and how often each tool was called. Tool calls are what Claude Code did,
# not what it says it did.
function Read-ClaudeStream([string[]]$lines) {
    $meta = $null; $tools = @{}
    foreach ($line in $lines) {
        if (-not $line -or $line[0] -ne '{') { continue }
        $event = try { $line | ConvertFrom-Json } catch { $null }
        if (-not $event) { continue }
        if ($event.type -eq 'result') { $meta = $event }
        if ($event.type -eq 'assistant') {
            foreach ($block in @($event.message.content)) {
                if ($block.type -eq 'tool_use' -and $block.name) { $tools["$($block.name)"] = 1 + [int]$tools["$($block.name)"] }
            }
        }
    }
    return @{ meta = $meta; tools = $tools }
}

# S4: whether Claude Code read the ticket from Azure DevOps, from the tool calls it made.
function Get-AdoContext([bool]$available, $tools) {
    if (-not $available) { return [ordered]@{ ado = 'unavailable'; calls = @{} } }
    $calls = [ordered]@{}
    foreach ($name in @($tools.Keys | Sort-Object)) {
        if ($name -like 'mcp__ado__*') { $calls[(Limit ($name -replace '^mcp__ado__', '') 100)] = [int]$tools[$name] }
    }
    return [ordered]@{ ado = $(if ($calls.Count) { 'used' } else { 'not_used' }); calls = $calls }
}

# A9: how a named test ran in a referee run: PASS, FAIL, or NOT_RUN when no case matches it.
function Get-CaseOutcome($run, [string]$id) {
    if (-not $id) { return 'NOT_RUN' }
    $found = @(Find-TestCases $run.cases $id)
    if (-not $found) { return 'NOT_RUN' }
    if (@($found | Where-Object { $null -ne $_.Value })) { return 'FAIL' }
    return 'PASS'
}

# S5: one agent per work folder. A lock file held open while the agent runs: unlike a named lock in
# a Windows session, it also stops an agent of another session or user that shares the folder, and
# Windows releases it when the process ends, even when it is killed. $null when another holds it.
function Enter-WorkRootLock([string]$root) {
    New-Item -ItemType Directory -Force -Path $root | Out-Null
    try {
        return [IO.File]::Open((Join-Path $root 'agent.lock'), [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    } catch {
        return $null
    }
}

# S4: the server reads a PAT as base64 of "<any name>:<PAT>" (docs/GETTINGSTARTED.md, 2.11.1).
function ConvertTo-AdoMcpToken([string]$pat) {
    return [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes("visioniq:$pat"))
}

# A9: the independent reviewer's answer: the JSON object in its last message (it may come inside a
# code fence or after a sentence), or $null when there is none.
function ConvertFrom-ReviewAnswer([string]$text) {
    if (-not $text) { return $null }
    $start = $text.IndexOf('{'); $end = $text.LastIndexOf('}')
    if ($start -lt 0 -or $end -le $start) { return $null }
    $answer = try { $text.Substring($start, $end - $start + 1) | ConvertFrom-Json } catch { $null }
    if (-not $answer -or "$($answer.verdict)" -notin @('ok', 'revise')) { return $null }
    $findings = @(@($answer.findings) | Where-Object { $_ } | ForEach-Object { Limit ([string]$_) 600 } | Select-Object -First 6)
    return [pscustomobject]@{ verdict = "$($answer.verdict)"; findings = $findings }
}

# A9: the behaviours Claude Code checked its fix keeps, as VisionIQ accepts them (LocalRule in
# app/defect/local_fix.py); anything else is dropped.
function ConvertTo-ResultRules($rules) {
    return @(@($rules) | Where-Object { $_ -and $_.rule -and "$($_.holds)" -in @('confirmed', 'not_confirmed') } |
        Select-Object -First 12 | ForEach-Object {
            $rule = [ordered]@{ rule = (Limit ([string]$_.rule) 600); source = (Limit ([string]$_.source) 100)
                holds = "$($_.holds)"; reason = (Limit ([string]$_.reason) 600) }
            if ($_.test_id) { $rule.test_id = Limit ([string]$_.test_id) 300 }
            $rule })
}
