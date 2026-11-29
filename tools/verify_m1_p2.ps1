# Milestone M1-P2 exit gate.
# Runs the offline suites that exist for render_catalog, python_motion, and
# crime_scene_2k. Pass counts are copied from runner output. A required
# piece that is not on this checkout is recorded, and the process exits
# non-zero while that piece is missing. No paid provider call is made.

$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $false

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root
$env:TC_ROOT = $Root

$ReportPath = Join-Path $Root "artifacts/milestones/M1_P2_EXIT_CHECK.md"
$LogDir = Join-Path $Root "artifacts/milestones"
$VitestConfig = Join-Path $LogDir ".m1-p2-vitest.config.mjs"
$Utf8 = New-Object System.Text.UTF8Encoding $false

function Write-Utf8 {
    param([string]$Path, [string]$Text)
    $parent = Split-Path $Path -Parent
    if ($parent) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
    [System.IO.File]::WriteAllText($Path, $Text, $Utf8)
}

function Remove-Ansi {
    param([string]$Text)
    if (-not $Text) { return "" }
    return [regex]::Replace($Text, "$([char]27)\[[0-9;]*[A-Za-z]", "")
}

function ConvertTo-RelativePosix {
    param(
        [Parameter(Mandatory = $true)][string]$RootPath,
        [Parameter(Mandatory = $true)][string]$Raw
    )
    if ([string]::IsNullOrWhiteSpace($Raw)) { throw "empty path" }
    $root = ($RootPath -replace '\\', '/').TrimEnd('/')
    $text = ($Raw -replace '\\', '/').Trim()
    if ($text -match '(^|/)\.\.(/|$)') { throw "path traversal: $Raw" }
    $prefix = $root + "/"
    if ($text.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        $text = $text.Substring($prefix.Length)
    } elseif ($text.Equals($root, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "path is the repo root: $Raw"
    }
    while ($text.StartsWith("./")) { $text = $text.Substring(2) }
    if ($text -match '^[A-Za-z]:/' -or $text.StartsWith("/")) {
        throw "path is outside the repo root: $Raw"
    }
    if ($text.Contains("\") -or $text -match '^[A-Za-z]:') { throw "path is not posix: $Raw" }
    if ([string]::IsNullOrWhiteSpace($text)) { throw "empty relative path: $Raw" }
    return $text
}

function Assert-PathNormalization {
    $windows = ConvertTo-RelativePosix "C:\work\repo" "C:\work\repo\packages\crime_scene_2k\out\scene_grade_manifest.json"
    $posix = ConvertTo-RelativePosix "C:/work/repo" "C:/work/repo/packages/crime_scene_2k/out/scene_grade_manifest.json"
    if ($windows -ne $posix) { throw "windows and posix absolutes diverged: $windows vs $posix" }
    if ($windows -ne "packages/crime_scene_2k/out/scene_grade_manifest.json") {
        throw "unexpected relative path: $windows"
    }
    $slashes = ConvertTo-RelativePosix "/work/repo" "packages/render_catalog/out/scene_grade_manifest.json"
    $backslashes = ConvertTo-RelativePosix "/work/repo" "packages\render_catalog\out\scene_grade_manifest.json"
    if ($slashes -ne $backslashes) { throw "slash forms diverged: $slashes vs $backslashes" }
    if ($slashes -ne "packages/render_catalog/out/scene_grade_manifest.json") {
        throw "unexpected catalog path: $slashes"
    }
    $own = ConvertTo-RelativePosix $Root (Join-Path $Root "tools/verify_m1_p2.ps1")
    if ($own -ne "tools/verify_m1_p2.ps1") { throw "repo path did not normalize: $own" }
    $rejected = $false
    try { ConvertTo-RelativePosix $Root "../outside.json" | Out-Null } catch { $rejected = $true }
    if (-not $rejected) { throw "traversal was accepted" }
}

function Find-Chrome {
    $candidates = @(
        $env:CHROME_PATH,
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/local/bin/google-chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser"
    )
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath $candidate)) { return $candidate }
    }
    return $null
}

function Invoke-Captured {
    param([string]$File, [string[]]$Arguments)
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    $output = & $File @Arguments 2>&1 | Out-String
    $code = $LASTEXITCODE
    $watch.Stop()
    if ($null -eq $code) { $code = 1 }
    return [pscustomobject]@{
        ExitCode = [int]$code
        Seconds = $watch.Elapsed.TotalSeconds.ToString("0.00", [Globalization.CultureInfo]::InvariantCulture)
        Output = Remove-Ansi $output
    }
}

function Get-SummaryLine {
    param([string]$Text, [string]$Kind)
    $lines = @($Text -split "`r?`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    for ($index = $lines.Length - 1; $index -ge 0; $index--) {
        $line = $lines[$index]
        if ($Kind -eq "pytest" -and $line -match '\d+\s+passed') { return $line }
        if ($Kind -eq "vitest" -and $line -match '^Tests\s+') { return $line }
    }
    return $null
}

function Get-PassRate {
    param([string]$Line)
    if (-not $Line) { return $null }
    $passed = $null
    $failed = 0
    $errors = 0
    if ($Line -match '(\d+)\s+passed') { $passed = [int]$Matches[1] } else { return $null }
    if ($Line -match '(\d+)\s+failed') { $failed = [int]$Matches[1] }
    if ($Line -match '(\d+)\s+errors?') { $errors = [int]$Matches[1] }
    $total = $null
    if ($Line -match '\((\d+)\)\s*$') { $total = [int]$Matches[1] }
    if ($null -eq $total) { $total = $passed + $failed + $errors }
    if ($total -le 0) { return $null }
    return "$passed/$total"
}

function Get-FailureLines {
    param([string]$Text)
    $hits = New-Object System.Collections.Generic.List[string]
    foreach ($line in ($Text -split "`r?`n")) {
        $trim = $line.Trim()
        if ($trim -match '^(FAILED|ERROR|FAIL)\b' -or $trim -match 'AssertionError|ZERO_SPEND_GUARD') {
            $hits.Add($trim)
            if ($hits.Count -ge 30) { break }
        }
    }
    return $hits
}

function Save-Log {
    param([string]$Name, [string]$Text)
    $relative = "artifacts/milestones/$Name.log"
    Write-Utf8 (Join-Path $Root $relative) ($Text.TrimEnd() + "`n")
    return (ConvertTo-RelativePosix $Root (Join-Path $Root $relative))
}

$paid = $env:ALLOW_PAID_SANDBOX -eq "1"
foreach ($key in @("GEMINI_API_KEY", "DEEPSEEK_API_KEY", "ELEVENLABS_API_KEY")) {
    Remove-Item "Env:$key" -ErrorAction SilentlyContinue
}

$sha = "unknown"
try { $sha = (& git rev-parse HEAD).Trim() } catch { $sha = "unknown" }

$nodeTests = New-Object System.Collections.Generic.List[string]
$renderTests = Join-Path $Root "packages/render_catalog/tests"
if (Test-Path -LiteralPath $renderTests) {
    Get-ChildItem -Path $renderTests -Recurse -File | Where-Object { $_.Name -match '\.test\.tsx?$' } | ForEach-Object {
        $body = [System.IO.File]::ReadAllText($_.FullName)
        if ($body -match 'node:test') {
            $nodeTests.Add((ConvertTo-RelativePosix $Root $_.FullName))
        }
    }
}
$env:TC_NODE_TEST_FILES = ($nodeTests -join ",")

$pathNote = "ok"
try { Assert-PathNormalization } catch { $pathNote = $_.Exception.Message }

$chrome = Find-Chrome
if ($chrome) { $env:CHROME_PATH = $chrome }

$required = @("fixtures/ep_golden_01.json")
$missing = New-Object System.Collections.Generic.List[string]
$fixtureHash = $null
foreach ($relative in $required) {
    $full = Join-Path $Root ($relative -replace '/', [IO.Path]::DirectorySeparatorChar)
    if (Test-Path -LiteralPath $full) {
        $fixtureHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $full).Hash.ToLowerInvariant()
    } else {
        $missing.Add($relative)
    }
}

$packRelative = "fixtures/golden_manifests/ep_golden_01_20min/pack.json"
$packPresent = Test-Path -LiteralPath (Join-Path $Root ($packRelative -replace '/', [IO.Path]::DirectorySeparatorChar))

$suiteSpecs = @(
    @{ Name = "python_motion"; Dir = "packages/python_motion/tests"; Kind = "pytest" },
    @{ Name = "crime_scene_2k"; Dir = "packages/crime_scene_2k/tests"; Kind = "pytest" },
    @{ Name = "render_catalog"; Dir = "packages/render_catalog/tests"; Kind = "vitest" }
)

$results = New-Object System.Collections.Generic.List[object]
$suiteFailed = $false

if ($paid) {
    $suiteFailed = $true
} else {
    foreach ($spec in $suiteSpecs) {
        $dirFull = Join-Path $Root ($spec.Dir -replace '/', [IO.Path]::DirectorySeparatorChar)
        if (-not (Test-Path -LiteralPath $dirFull)) {
            $missing.Add($spec.Dir)
            $results.Add([pscustomobject]@{
                Name = $spec.Name
                Kind = $spec.Kind
                Command = $null
                ExitCode = $null
                Seconds = $null
                Summary = $null
                PassRate = $null
                Log = $null
                Failures = @()
                Note = "test directory is not on this checkout"
            })
            $suiteFailed = $true
            continue
        }
        try {
            if ($spec.Kind -eq "pytest") {
                $command = "python3 -m pytest $($spec.Dir) -q --tb=line"
                $run = Invoke-Captured "python3" @("-m", "pytest", $spec.Dir, "-q", "--tb=line")
            } else {
                $config = @'
import { defineConfig } from "vitest/config";

const paidSandbox =
  process.argv.includes("--live-sandbox") && process.env.ALLOW_PAID_SANDBOX === "1";
if (!paidSandbox) {
  delete process.env.GEMINI_API_KEY;
  delete process.env.DEEPSEEK_API_KEY;
  delete process.env.ELEVENLABS_API_KEY;
}
if (paidSandbox) throw new Error("ALLOW_PAID_SANDBOX is set; this gate does not run a live sandbox");

const root = process.env.TC_ROOT;
if (!root) throw new Error("TC_ROOT is not set");

export default defineConfig({
  root,
  test: {
    environment: "node",
    setupFiles: ["./scripts/vitest.setup.mjs"],
    include: [
      "packages/render_catalog/tests/**/*.test.ts",
      "packages/render_catalog/tests/**/*.test.tsx",
    ],
    exclude: [
      "**/node_modules/**",
      "**/dist/**",
      ...(process.env.TC_NODE_TEST_FILES || "").split(",").filter(Boolean),
    ],
    fileParallelism: false,
    watch: false,
    passWithNoTests: false,
  },
});
'@
                Write-Utf8 $VitestConfig $config
                $command = "pnpm exec vitest run --config artifacts/milestones/.m1-p2-vitest.config.mjs"
                $run = Invoke-Captured "pnpm" @("exec", "vitest", "run", "--config", $VitestConfig)
            }
            $summary = Get-SummaryLine $run.Output $spec.Kind
            $log = Save-Log ("m1-p2-" + $spec.Name) $run.Output
            $results.Add([pscustomobject]@{
                Name = $spec.Name
                Kind = $spec.Kind
                Command = $command
                ExitCode = $run.ExitCode
                Seconds = $run.Seconds
                Summary = $summary
                PassRate = Get-PassRate $summary
                Log = $log
                Failures = @(Get-FailureLines $run.Output)
                Note = $null
            })
            if ($run.ExitCode -ne 0) { $suiteFailed = $true }
        } catch {
            $suiteFailed = $true
            $results.Add([pscustomobject]@{
                Name = $spec.Name
                Kind = $spec.Kind
                Command = $null
                ExitCode = 1
                Seconds = $null
                Summary = $null
                PassRate = $null
                Log = $null
                Failures = @($_.Exception.Message)
                Note = "the runner did not start"
            })
        } finally {
            if (Test-Path -LiteralPath $VitestConfig) { Remove-Item -LiteralPath $VitestConfig -Force }
        }
    }
    if (-not $paid -and $nodeTests.Count -gt 0) {
        $nodeArgs = @("--experimental-strip-types", "--test") + @($nodeTests)
        $command = "node --experimental-strip-types --test " + ($nodeTests -join " ")
        try {
            $run = Invoke-Captured "node" $nodeArgs
            $nodeLines = @($run.Output -split "`r?`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ -match '^# (tests|pass|fail) ' })
            $summary = if ($nodeLines.Count -gt 0) { $nodeLines -join "; " } else { $null }
            $loader = $run.Output -match 'ERR_UNKNOWN_FILE_EXTENSION'
            $log = Save-Log "m1-p2-render_catalog-node-test" $run.Output
            $results.Add([pscustomobject]@{
                Name = "render_catalog node:test"
                Kind = "node"
                Command = $command
                ExitCode = $run.ExitCode
                Seconds = $run.Seconds
                Summary = $summary
                PassRate = $null
                Log = $log
                Failures = @(Get-FailureLines $run.Output)
                Note = $(if ($loader) { "These files import node:test. Node refused .tsx (ERR_UNKNOWN_FILE_EXTENSION), so the assertions did not run. @tc/render_catalog has no test script on main. The # pass / # fail lines are a loader failure, not an assertion pass rate." } else { $null })
            })
            if ($run.ExitCode -ne 0) { $suiteFailed = $true }
        } catch {
            $suiteFailed = $true
            $results.Add([pscustomobject]@{
                Name = "render_catalog node:test"
                Kind = "node"
                Command = $command
                ExitCode = 1
                Seconds = $null
                Summary = $null
                PassRate = $null
                Log = $null
                Failures = @($_.Exception.Message)
                Note = "node --test did not start"
            })
        }
    }
}

$packageDrift = New-Object System.Collections.Generic.List[string]
$porcelain = & git status --porcelain -- packages
foreach ($line in ($porcelain -split "`r?`n")) {
    if ($line -match '^(..)\s+(.+)$') { $packageDrift.Add($Matches[2].Trim()) }
}
if ($packageDrift.Count -gt 0) {
    & git checkout -- @($packageDrift.ToArray())
}

$recordedAt = [DateTime]::UtcNow.ToString("yyyy-MM-ddTHH:mm:ssZ")
$lines = New-Object System.Collections.Generic.List[string]
$lines.Add("# M1-P2 exit check")
$lines.Add("")
$lines.Add("Milestone M1-P2 is not signed off from this run unless every required piece is on the checkout and every offline suite exits 0. Pass counts below are copied from runner summaries. A summary that was not printed is left blank.")
$lines.Add("")
$lines.Add("- Checkout: ``$sha``")
$lines.Add("- Recorded at: ``$recordedAt`` (UTC)")
$lines.Add("- Spend: zero. ``ALLOW_PAID_SANDBOX`` was not used to place a call. Vitest was not started with ``--live-sandbox``. Pytest kept the repo ``zero_spend_guard`` addopts.")
$lines.Add("")
$lines.Add("## Required pieces")
$lines.Add("")
$lines.Add("| Piece | On this checkout |")
$lines.Add("| --- | --- |")
foreach ($relative in $required) {
    $state = "present"
    if ($missing -contains $relative) { $state = "missing" }
    $lines.Add("| ``$relative`` | $state |")
}
$lines.Add("")
if ($missing -contains "fixtures/ep_golden_01.json") {
    $lines.Add("``fixtures/ep_golden_01.json`` is not on this checkout. No sha256 was computed. The integrated compile of ``@tc/render_catalog``, ``python_motion``, and ``crime_scene_2k`` against that file was not run, so that compile has no pass count and no timing.")
} elseif ($fixtureHash) {
    $lines.Add("``fixtures/ep_golden_01.json`` sha256: ``$fixtureHash``.")
}
$lines.Add("")
if ($packPresent) {
    $lines.Add("``$packRelative`` is on this checkout. It is a golden pack, not ``fixtures/ep_golden_01.json``, and it is not checksummed here as the required fixture.")
    $lines.Add("")
}
$lines.Add("## Path normalization")
$lines.Add("")
if ($pathNote -eq "ok") {
    $lines.Add("Windows and POSIX forms of one repo path normalize to the same relative POSIX path. A ``..`` segment is rejected. This check lives in ``tools/verify_m1_p2.ps1`` and does not assign a package pass count.")
} else {
    $lines.Add("Path normalization failed: $pathNote")
}
$lines.Add("")
$lines.Add("## Offline suites")
$lines.Add("")
if ($paid) {
    $lines.Add("Suites were not started because ``ALLOW_PAID_SANDBOX`` was ``1``. This gate does not place a paid call, and it records no pass count for a skipped suite.")
    $lines.Add("")
}
if ($chrome) {
    $chromePosix = $chrome -replace '\\', '/'
    $lines.Add("Chrome binary used for the render catalog bench, when that bench asks for one: ``$chromePosix``.")
} else {
    $lines.Add("No Chrome or Chromium binary was found. The render catalog SLA bench looks for Chrome itself; this gate does not invent a timing for that bench.")
}
$lines.Add("")
foreach ($result in $results) {
    $lines.Add("### $($result.Name)")
    $lines.Add("")
    if ($result.Note) { $lines.Add($result.Note); $lines.Add("") }
    if ($result.Command) { $lines.Add("- Command: ``$($result.Command)``") }
    if ($null -ne $result.ExitCode) { $lines.Add("- Exit: $($result.ExitCode)") }
    if ($result.Seconds) { $lines.Add("- Wall time: $($result.Seconds)s") }
    if ($result.Summary) {
        $lines.Add("- Runner summary: ``$($result.Summary)``")
    } else {
        $lines.Add("- Runner summary: not printed")
    }
    if ($result.PassRate) {
        $lines.Add("- Pass rate: $($result.PassRate) (from the runner summary)")
    } else {
        $lines.Add("- Pass rate: not reported by the runner")
    }
    if ($result.Log) { $lines.Add("- Log: ``$($result.Log)``") }
    if ($result.Failures.Count -gt 0) {
        $lines.Add("")
        $lines.Add("Failure lines from the runner:")
        $lines.Add("")
        foreach ($failure in $result.Failures) { $lines.Add("- $failure") }
    }
    $lines.Add("")
}
if ($packageDrift.Count -gt 0) {
    $lines.Add("## Package source touched by the suites")
    $lines.Add("")
    $lines.Add("A suite rewrote tracked package files. The gate restored them from HEAD. Package source is not an owned file for this task, and a suite that edits it is not a clean golden compile.")
    $lines.Add("")
    foreach ($path in $packageDrift) { $lines.Add("- ``$path``") }
    $lines.Add("")
}
$lines.Add("## Result")
$lines.Add("")
$reasons = New-Object System.Collections.Generic.List[string]
if ($paid) { $reasons.Add("ALLOW_PAID_SANDBOX=1, so no suite was run") }
foreach ($item in $missing) { $reasons.Add("$item is not on this checkout") }
if ($pathNote -ne "ok") { $reasons.Add("POSIX path normalization failed") }
if ($packageDrift.Count -gt 0) { $reasons.Add("a suite rewrote package source and the gate restored it") }
foreach ($result in $results) {
    if ($null -ne $result.ExitCode -and $result.ExitCode -ne 0) {
        $reasons.Add("$($result.Name) exited $($result.ExitCode)")
    }
}
if ($reasons.Count -eq 0) {
    $lines.Add("Required pieces are present and every offline suite exited 0.")
    $exitCode = 0
} else {
    $lines.Add("Exit non-zero.")
    foreach ($reason in $reasons) { $lines.Add("- $reason") }
    $exitCode = 1
}
$lines.Add("")
$lines.Add("TC-Task-ID: 152")
$lines.Add("TC-Track: Part 2")
$lines.Add("TC-Never-Merge: true")
$lines.Add("")
Write-Utf8 $ReportPath (($lines -join "`n"))
exit $exitCode
