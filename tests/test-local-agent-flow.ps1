<#
  End-to-end checks of the local agent's fix flow: the real agent in -TaskFile mode, a local git
  repository as the origin, a fake Claude Code and a fake test runner. Each scenario is one task.
  Run: powershell -NoProfile -ExecutionPolicy Bypass -File tests\test-local-agent-flow.ps1
#>
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$failures = New-Object System.Collections.Generic.List[string]
function Check([bool]$condition, [string]$name) {
    if ($condition) { Write-Host "ok   $name" } else { Write-Host "FAIL $name"; $failures.Add($name) }
}

$temp = Join-Path ([IO.Path]::GetTempPath()) ("viq-flow-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
$savedGlobal = $env:GIT_CONFIG_GLOBAL
try {
    # The agent's scripts beside a fake test runner (the agent finds it at ..\defect-runner).
    $agentDir = Join-Path $temp 'agent'; $runnerDir = Join-Path $temp 'defect-runner'
    $null = New-Item -ItemType Directory -Force $agentDir, $runnerDir
    Copy-Item (Join-Path $root 'scripts\visioniq-local-agent\*') $agentDir -Recurse

    # The app's state is one word in src/app.txt: bug (original), half, good, regress, nobuild.
    Set-Content -Path (Join-Path $runnerDir 'run-tests.ps1') -Encoding UTF8 -Value @'
param($Mode, $TestPath, $TestPaths, $ChangedPaths, $Only, $Reach, $Report, [switch]$Plan)
$state = if (Test-Path 'src/app.txt') { (Get-Content -Raw 'src/app.txt').Trim() } else { 'missing' }
if ($Mode -eq 'affected' -and $Plan) { 'dotnet test Other.Tests/Other.Tests.csproj'; exit 0 }
$case = { param($class, $name, $pass) "<testcase classname='$class' name='$name'>$(if (-not $pass) { '<failure message="expected true"/>' })</testcase>" }
if ($Mode -eq 'affected') {
    if ($state -eq 'nobuild') { 'src/App.cs(4,1): error CS1002: ; expected'; Set-Content -Path $Report -Value '<testsuites/>'; exit 1 }
    $xml = (& $case 'Other' 'keeps' ($state -ne 'regress')) + (& $case 'Other' 'stays' $true)
    Set-Content -Path $Report -Value "<testsuites><testsuite target='Other.Tests/Other.Tests.csproj'>$xml</testsuite></testsuites>"
    exit $(if ($state -eq 'regress') { 1 } else { 0 })
}
$pass = $state -in 'good', 'regress', 'nobuild'
Set-Content -Path $Report -Value "<testsuites><testsuite>$(& $case 'App' 'works' $pass)</testsuite></testsuites>"
exit $(if ($pass) { 0 } else { 1 })
'@

    # Fake Claude Code: its edits depend on the call kind and the scenario; calls are logged.
    $claude = Join-Path $temp 'claude.ps1'
    Set-Content -Path $claude -Encoding UTF8 -Value @'
$prompt = @($input) -join "`n"
if ($args -contains '--version') { '9.9.9 (Claude Code)'; exit 0 }
$scenario = $env:FLOW_SCENARIO
$kind = if ($prompt -match 'You are a strict reviewer') { 'review' } elseif ($prompt -match 'automatic test check \(no AI\) ran your tests') { 'correct' }
    elseif ($prompt -match 'second-pass review of your change left') { 'revise' } else { 'fix' }
Add-Content -Path $env:FLOW_CALLS -Value $kind
Add-Content -Path "$($env:FLOW_CALLS).args" -Value "$kind|$($args -join ' ')"
$count = @(Get-Content $env:FLOW_CALLS | Where-Object { $_ -eq $kind }).Count
$summary = { param([bool]$withTests = $true)
    $tests = if ($withTests) { @(@{ path = 'tests/app.test.txt'; test_ids = @('App > works'); direct = $true; reason = 'shows the defect' }) } else { @() }
    $value = @{ status = 'fixed'; cause = 'The app reads the wrong state (src/app.txt:1).'; summary = 'Read the right state.'; scenarios = @('the reported case')
        tests = $tests; rules = @(); impact = @{ callers = @('src/app.txt:1, the only reader'); cases = @('no other case reaches it (src/app.txt:1)'); changed = 'the state read' } }
    [IO.File]::WriteAllText((Join-Path (Get-Location) 'visioniq-fix.json'), ($value | ConvertTo-Json -Depth 6)) }
$write = { param($state) Set-Content -Path 'src/app.txt' -Value $state -NoNewline }
if ($kind -eq 'review') {
    $verdict = if ($scenario -eq 'revise-invalid' -and $count -eq 1) {
        '{"verdict":"revise","impact_check":"The impact analysis matches the code: one reader, no other case.","findings":[{"id":"F1","severity":"blocking","category":"correctness","text":"src/app.txt:1 reads the wrong state; read the right one"}]}' }
    else { '{"verdict":"ok","impact_check":"The impact analysis matches the code: one reader, no other case.","findings":[]}' }
    (@{ type = 'result'; subtype = 'success'; is_error = $false; num_turns = 2; session_id = "review-$count"; result = $verdict } | ConvertTo-Json -Compress)
    exit 0
}
switch ("$kind/$scenario") {
    { $_ -like 'fix/*' } {
        $null = New-Item -ItemType Directory -Force 'tests'
        Set-Content -Path 'tests/app.test.txt' -Value 'App > works'
        & $write $(switch ($scenario) { 'build' { 'nobuild' } 'revise-invalid' { 'good' } default { 'half' } })
        & $summary
    }
    'revise/revise-invalid' { & $write 'worse'; & $summary $false }
    'correct/correct-pass' { & $write 'good'; & $summary }
    'correct/build' { & $write 'good'; & $summary }
    'correct/correct-regress' { & $write 'regress'; & $summary }
    'correct/correct-nosummary' { & $write 'worse' }
    'correct/correct-invalid' { & $write 'worse'; & $summary $false }
}
(@{ type = 'result'; subtype = 'success'; is_error = $false; num_turns = 3; session_id = "fix-session-$count"; result = 'done' } | ConvertTo-Json -Compress)
'@

    $origin = Join-Path $temp 'origin'
    $null = New-Item -ItemType Directory -Force (Join-Path $origin 'src')
    Set-Content -Path (Join-Path $origin 'src\app.txt') -Value 'bug' -NoNewline
    & git -C $origin init --quiet -b main 2>&1 | Out-Null
    & git -C $origin add -A
    & git -C $origin -c user.email=t@example.invalid -c user.name=t commit --quiet -m start 2>&1 | Out-Null
    $sha = (& git -C $origin rev-parse HEAD).Trim()
    $source = 'https://dev.azure.com/flow-org/flow-project/_git/flowrepo'
    $gitConfig = Join-Path $temp 'gitconfig'
    Set-Content -Path $gitConfig -Value "[url `"$($origin -replace '\\', '/')`"]`n`tinsteadOf = $source`n[safe]`n`tdirectory = *"
    $env:GIT_CONFIG_GLOBAL = $gitConfig

    $runScenario = {
        param([string]$scenario, [int]$revisions = 0, [string]$checks = '')
        $run = [guid]::NewGuid().ToString()
        $work = Join-Path $temp "work-$scenario"
        $calls = Join-Path $temp "calls-$scenario.txt"
        $task = [ordered]@{ run_id = $run; base_sha = $sha; deadline_epoch = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() + 3600
            quality_policy = 'fix-quality-v2'
            repository = @{ id = 'flowrepo'; source = $source }
            ticket = @{ id = '4711'; project = 'Flow'; title = 'The app reads the wrong state'; url = ''; text = 'The app shows the wrong state.' }
            rules = @{ writable_paths = @('src/**', 'tests/**'); new_test_paths = @('tests/**') }
            knowledge = @{ similar_fixes = @(); lessons = @(); brief = @{ risk = @{ band = 'LOW'; explanation = 'x' }; advice = @(); predicted_files = @() } }
            agent = @{ model = 'sonnet'; correction_model = 'opus'; review_model = 'sonnet'; max_turns = 10; referee_reserve_minutes = 5; max_revisions = $revisions; max_corrections = 1
                test_scope = 'affected'; test_reach = 'direct'; baseline_reuse_hours = 0 } }
        $taskFile = Join-Path $temp "task-$scenario.json"
        [IO.File]::WriteAllText($taskFile, ($task | ConvertTo-Json -Depth 8))
        $env:FLOW_SCENARIO = $scenario; $env:FLOW_CALLS = $calls
        $log = Join-Path $temp "agent-$scenario.log"
        & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $agentDir 'visioniq-local-agent.ps1') -Bucket 'flow-bucket' `
            -TaskFile $taskFile -Claude $claude -WorkRoot $work *> $log
        $out = Join-Path $temp "$run-result.json"
        $result = if (Test-Path $out) { Get-Content -Raw $out | ConvertFrom-Json } else { $null }
        return @{ result = $result; calls = @(Get-Content $calls -ErrorAction SilentlyContinue); args = @(Get-Content "$calls.args" -ErrorAction SilentlyContinue); log = (Get-Content -Raw $log -ErrorAction SilentlyContinue)
            logs = (Join-Path $work "$($run.Substring(0, 8))\logs") }
    }

    $pass = & $runScenario 'correct-pass'
    $r = $pass.result
    Check ($r -and $r.status -eq 'fixed' -and $r.correction.rounds -eq 1 -and $r.tests[0].green.outcome -eq 'PASS') 'a fix whose green fails is corrected and checked again'
    Check ((@($r.changes | Where-Object { $_.path -eq 'src/app.txt' })[0].content) -eq 'good') 'the corrected code is what is sent'
    Check ($r.correction.review -eq 'after' -and @($pass.calls | Where-Object { $_ -eq 'review' }).Count -eq 2) 'the review sees the corrected code'
    $fixCall = @($pass.args | Where-Object { $_ -like 'fix|*' })[0]
    $correctCall = @($pass.args | Where-Object { $_ -like 'correct|*' })[0]
    Check ($fixCall -match '--model sonnet' -and $correctCall -match '--resume fix-session-1' -and $correctCall -match '--model opus') 'the correction resumes the fix''s session with the stronger model'
    if (-not $r) { Write-Host $pass.log }

    $build = & $runScenario 'build'
    $r = $build.result
    Check ($r -and $r.correction.rounds -eq 1 -and (($r.correction.found -join ' ') -match 'Build error with the fix: .*CS1002') -and $r.suite.outcome -eq 'PASS') 'a build error with the fix is corrected'

    $regress = & $runScenario 'correct-regress'
    $r = $regress.result
    Check ($r -and $r.suite.outcome -ne 'PASS' -and @($r.suite.broken) -contains 'Other > keeps' -and -not @($r.suite.flaky)) 'a regression the correction brings is reported as broken, not flaky'

    $none = & $runScenario 'correct-nosummary'
    $r = $none.result
    Check ($r -and $r.status -eq 'fixed' -and $r.tests[0].green.outcome -ne 'PASS' -and (@($r.changes | Where-Object { $_.path -eq 'src/app.txt' })[0].content) -eq 'half') 'a correction with no result leaves the checked fix as the result'
    Check ((Test-Path (Join-Path $none.logs 'candidate.diff')) -and ((Get-Content -Raw (Join-Path $none.logs 'candidate.diff')) -match '\+half')) 'the kept diff is the fix that was checked'

    $invalid = & $runScenario 'correct-invalid'
    $r = $invalid.result
    Check ($r -and $r.status -eq 'failed' -and $r.detail -match 'named no test' -and $r.detail -match 'correction is undone') 'an unusable correction is undone and the reason given'

    $revised = & $runScenario 'revise-invalid' 1
    $r = $revised.result
    Check ($r -and $r.status -eq 'fixed' -and $r.correction.before_revision -and $r.tests[0].green.outcome -eq 'PASS') 'an unusable revision falls back to the fix before it'
} finally {
    $env:GIT_CONFIG_GLOBAL = $savedGlobal
    Remove-Item Env:FLOW_SCENARIO, Env:FLOW_CALLS -ErrorAction SilentlyContinue
    Get-ChildItem -Path $temp -Directory -Filter 'work-*' -ErrorAction SilentlyContinue | ForEach-Object {
        Get-ChildItem -Path $_.FullName -Directory -Filter 'repo-*' | ForEach-Object { & git -C $_.FullName worktree prune 2>$null | Out-Null } }
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $temp
}
if ($failures.Count) { throw "$($failures.Count) check(s) failed." }
Write-Host 'PASS: local agent flow (correction, build error, regression, recovery)'
