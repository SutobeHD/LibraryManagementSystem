# --- Local Release Build + Publish Script ---
# Builds Tauri app locally (Windows) and uploads to GitHub Release.
# Faster + more reliable than CI for solo-dev workflows.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File scripts/local-release.ps1 -Tag v0.0.6Alpha
#
# Requirements:
#   - gh CLI authenticated (gh auth login)
#   - Node.js 20+, Rust stable, Python 3.11
#   - src-tauri/binaries/RB_Backend-x86_64-pc-windows-msvc.exe, newer than the backend code
#     (build: see $backendBuildHint). File times decide: a fresh checkout, or the first
#     __pycache__ folder created in a source folder after the build, asks for a new build.
#     Do not edit the backend during its build: such an edit is older than the binary and passes.
#
# -DryRun checks and shows what would happen: no build, no file, no tag, no release.
# -SkipBuild publishes the newest installers already in the bundle folders. They are compared
#   with the backend binary only, not with frontend/ or src-tauri/.
#
# Builds: Windows .msi + .exe (NSIS), neither is code-signed
# Other platforms: still need GitHub Actions CI
#
# Keep this file ASCII: Windows PowerShell 5.1 reads it as ANSI, where the last byte
# of a UTF-8 dash is a closing quote and the script no longer parses.

param(
    [Parameter(Mandatory=$true)]
    [string]$Tag,
    [switch]$Prerelease = $true,
    [switch]$SkipBuild = $false,
    [switch]$DryRun = $false
)

$ErrorActionPreference = "Stop"
$gh = "C:\Program Files\GitHub CLI\gh.exe"
$repo = "SutobeHD/LibraryManagementSystem"

function Write-Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Write-OK($msg)   { Write-Host "    [OK] $msg" -ForegroundColor Green }
function Write-Err($msg)  { Write-Host "    [ERR] $msg" -ForegroundColor Red }

# Runs a native command and returns its output, stderr included. Under "Stop", Windows
# PowerShell 5.1 ends the script at the first redirected stderr line, even after success
# (git push reports its progress there). The caller checks $LASTEXITCODE.
function Invoke-Native([scriptblock]$Command) {
    $ErrorActionPreference = "Continue"
    & $Command 2>&1 | ForEach-Object { "$_" }
}

$backendBuildHint = "pyinstaller --clean backend.spec; Copy-Item dist\RB_Backend.exe src-tauri\binaries\RB_Backend-x86_64-pc-windows-msvc.exe"

# Newest file or folder the sidecar is built from. Folders count because deleting or
# moving a module changes only the time of its folder. Throws when a source is missing.
function Get-NewestBackendSource([string]$Root) {
    $items = foreach ($name in "app", "backend_entry.py", "backend.spec", "requirements.txt") {
        $path = Join-Path $Root $name
        Get-Item -LiteralPath $path -Force -ErrorAction Stop
        if ($name -eq "app") {
            Get-ChildItem -LiteralPath $path -Recurse -Force -ErrorAction Stop |
                Where-Object { $_.FullName -notmatch '[\\/]__pycache__([\\/]|$)' }
        }
    }
    $items | Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1
}

# Why this sidecar must not be released, or nothing when it is newer than all its sources.
# A real one is about 180 MB; CI and dev checkouts put an empty file there so that Tauri compiles.
function Get-SidecarProblem([string]$Root, [string]$Sidecar) {
    if (-not (Test-Path -LiteralPath $Sidecar -PathType Leaf)) { return "Backend binary missing: $Sidecar" }
    $exe = Get-Item -LiteralPath $Sidecar -Force
    if ($exe.Length -lt 1MB) { return "Backend binary is only a placeholder ($($exe.Length) bytes): $Sidecar" }
    $source = Get-NewestBackendSource $Root
    if ($exe.LastWriteTimeUtc -gt $source.LastWriteTimeUtc) { return }
    $format = "yyyy-MM-dd HH:mm:ss"
    "Backend binary is older than the code: $($exe.Name) is from $($exe.LastWriteTime.ToString($format)), " +
        "$($source.FullName) from $($source.LastWriteTime.ToString($format))"
}

function Get-NewestInstaller([string]$Dir, [string]$Filter) {
    Get-ChildItem -Path $Dir -Filter $Filter -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1
}

# Why the newest installer in a bundle folder must not be released, or nothing when it is
# newer than the sidecar it has to contain.
function Get-InstallerProblem([string]$Dir, [string]$Filter, [string]$Sidecar) {
    $installer = Get-NewestInstaller $Dir $Filter
    if (-not $installer) { return "No $Filter found in $Dir" }
    $exe = Get-Item -LiteralPath $Sidecar -Force
    if ($installer.LastWriteTimeUtc -gt $exe.LastWriteTimeUtc) { return }
    $format = "yyyy-MM-dd HH:mm:ss"
    "Installer is older than the backend binary: $($installer.Name) is from " +
        "$($installer.LastWriteTime.ToString($format)), $($exe.Name) from $($exe.LastWriteTime.ToString($format))"
}

# --- 1. Verify environment ---
Write-Step "Verifying environment"
if (-not (Test-Path $gh)) { Write-Err "gh CLI not found at $gh"; exit 1 }
Invoke-Native { & $gh auth status } | Out-Null
if ($LASTEXITCODE -ne 0) { Write-Err "gh not authenticated. Run: gh auth login"; exit 1 }
$backendExe = "src-tauri\binaries\RB_Backend-x86_64-pc-windows-msvc.exe"
$problem = Get-SidecarProblem "." $backendExe
if ($problem) {
    Write-Err $problem
    Write-Host "    Build it with: $backendBuildHint" -ForegroundColor Yellow
    exit 1
}
Write-OK "Environment OK"

# --- 2. Build (unless skipped) ---
if ($DryRun -and -not $SkipBuild) {
    Write-Step "Build"
    Write-Host "    [DryRun] would build the frontend and the installers" -ForegroundColor Yellow
} elseif (-not $SkipBuild) {
    Write-Step "Frontend build"
    npm run build
    if ($LASTEXITCODE -ne 0) { Write-Err "Frontend build failed"; exit 1 }
    Write-OK "Frontend built"

    Write-Step "Tauri build (Rust release + bundle)"
    npm run tauri build
    if ($LASTEXITCODE -ne 0) { Write-Err "Tauri build failed"; exit 1 }
    Write-OK "Tauri built"
}

# --- 3. Locate artifacts ---
Write-Step "Locating build artifacts"
$msiDir = "src-tauri\target\release\bundle\msi"
$nsisDir = "src-tauri\target\release\bundle\nsis"

$problems = @(
    Get-InstallerProblem $msiDir "*.msi" $backendExe
    Get-InstallerProblem $nsisDir "*.exe" $backendExe
)
if ($problems) {
    if ($DryRun -and -not $SkipBuild) {
        $problems | ForEach-Object { Write-Host "    [DryRun] $_" -ForegroundColor Yellow }
        Write-Host "    [DryRun] the real run builds new installers, then tags $Tag and creates the release" -ForegroundColor Yellow
        exit 0
    }
    $problems | ForEach-Object { Write-Err $_ }
    Write-Host "    Run again without -SkipBuild to build the installers." -ForegroundColor Yellow
    exit 1
}
$msiFile = Get-NewestInstaller $msiDir "*.msi"
$exeFile = Get-NewestInstaller $nsisDir "*.exe"
Write-OK "MSI: $($msiFile.Name) ($('{0:N1}' -f ($msiFile.Length/1MB)) MB)"
Write-OK "EXE: $($exeFile.Name) ($('{0:N1}' -f ($exeFile.Length/1MB)) MB)"

# --- 4. Generate SHA256 checksums ---
Write-Step "Generating SHA256SUMS"
$sumsPath = "src-tauri\target\release\bundle\SHA256SUMS.txt"
if ($DryRun) {
    Write-Host "    [DryRun] would write $sumsPath" -ForegroundColor Yellow
} else {
    $msiHash = (Get-FileHash $msiFile.FullName -Algorithm SHA256).Hash.ToLower()
    $exeHash = (Get-FileHash $exeFile.FullName -Algorithm SHA256).Hash.ToLower()
    @(
        "$msiHash  $($msiFile.Name)",
        "$exeHash  $($exeFile.Name)"
    ) | Set-Content -Path $sumsPath -Encoding utf8
    Write-OK "SHA256SUMS written"
}

# --- 5. Create/update tag ---
Write-Step "Tagging $Tag"
if ($DryRun) {
    Write-Host "    [DryRun] would create and push tag $Tag" -ForegroundColor Yellow
} else {
    Invoke-Native { git tag -d $Tag } | Out-Null  # delete local if exists
    git tag -a $Tag -m "Release $Tag - Local Windows build"
    if ($LASTEXITCODE -ne 0) { Write-Err "Tag creation failed"; exit 1 }
    $pushOutput = Invoke-Native { git push origin $Tag }
    if ($LASTEXITCODE -ne 0) {
        Write-Err "Tag push failed:"
        Write-Host $pushOutput
        Write-Host "    Possibly a Repository Ruleset blocks tag creation." -ForegroundColor Yellow
        Write-Host "    Check: https://github.com/$repo/settings/rules" -ForegroundColor Yellow
        exit 1
    }
    Write-OK "Tag $Tag pushed"
}

# --- 6. Create GitHub release ---
Write-Step "Creating GitHub release $Tag"
$releaseNotes = @"
## Music Library Manager - $Tag

**Local Windows build** (CI multi-platform builds in progress separately).

### Downloads
- ``$($msiFile.Name)`` - Windows MSI installer (not code-signed)
- ``$($exeFile.Name)`` - Windows NSIS installer (not code-signed)
- ``SHA256SUMS.txt`` - Verify integrity

### First-time install
SmartScreen warning is expected (the installers are not signed). Click **More info**, then **Run anyway**.

### Verify
``````powershell
Get-FileHash <download> -Algorithm SHA256
# Compare against SHA256SUMS.txt
``````

See [Wiki](https://github.com/$repo/wiki) for details.
"@

$preFlag = ""
if ($Prerelease) { $preFlag = "--prerelease" }

if ($DryRun) {
    Write-Host "    [DryRun] would create release with:" -ForegroundColor Yellow
    Write-Host "    Files: $($msiFile.FullName), $($exeFile.FullName), $sumsPath"
} else {
    & $gh release create $Tag `
        --repo $repo `
        --title "Release $Tag" `
        --notes $releaseNotes `
        $preFlag `
        $msiFile.FullName `
        $exeFile.FullName `
        $sumsPath
    if ($LASTEXITCODE -ne 0) { Write-Err "Release creation failed"; exit 1 }
    Write-OK "Release $Tag created + assets uploaded"
}

# --- 7. Done ---
Write-Step "Release complete"
Write-Host "    URL: https://github.com/$repo/releases/tag/$Tag" -ForegroundColor Green
Write-Host "    Run scripts\local-release.ps1 with -Tag <new> to release again." -ForegroundColor Cyan
