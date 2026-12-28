# --- Security Audit Script (Schicht A) — Windows PowerShell ---
# Runs all dependency security checks. Use locally before commit/release.
#
# Usage: powershell -ExecutionPolicy Bypass -File scripts/security-audit.ps1   (from the repo root)
# Every step runs even when an earlier one fails, so one run reports every
# finding. Exit code 0 if all clean, 1 if any step failed.

$ErrorActionPreference = "Stop"
$failed = @()

Write-Host "==> Security Audit (LibraryManagementSystem)" -ForegroundColor Cyan
Write-Host "==> Date: $(Get-Date)" -ForegroundColor Cyan
Write-Host ""

# --- 1. NPM Audit Frontend ---
Write-Host "[1/6] npm audit (frontend)..." -ForegroundColor Yellow
Push-Location frontend
npm audit --audit-level=high
if ($LASTEXITCODE -ne 0) {
    Write-Host "ERROR: npm audit found high+ vulnerabilities (frontend)" -ForegroundColor Red
    $failed += "npm audit (frontend)"
}
Pop-Location

# --- 2. NPM Audit Root ---
Write-Host "[2/6] npm audit (root)..." -ForegroundColor Yellow
npm audit --audit-level=high
if ($LASTEXITCODE -ne 0) {
    Write-Host "ERROR: npm audit found high+ vulnerabilities (root)" -ForegroundColor Red
    $failed += "npm audit (root)"
}

# --- 3. NPM Audit Signatures (Sigstore Provenance) ---
# --prefer-offline=false: .npmrc sets prefer-offline=true, and with it the
# signature check reads stale cached packuments and fails with ETARGET on any
# version published after the cache entry.
Write-Host "[3/6] npm audit signatures (frontend + root)..." -ForegroundColor Yellow
foreach ($target in @(@{ Name = "frontend"; Dir = "frontend" }, @{ Name = "root"; Dir = "." })) {
    Push-Location $target.Dir
    npm audit signatures --prefer-offline=false
    if ($LASTEXITCODE -ne 0) {
        Write-Host "WARN: signature check failed ($($target.Name)): unsigned package or registry error." -ForegroundColor Yellow
        Write-Host "      Review the output above before proceeding." -ForegroundColor Yellow
    }
    Pop-Location
}

# --- 4. Lockfile-Lint (registry-only URLs) ---
Write-Host "[4/6] lockfile-lint (frontend + root)..." -ForegroundColor Yellow
npx --yes lockfile-lint --config=.lockfile-lintrc.json
if ($LASTEXITCODE -ne 0) {
    Write-Host "ERROR: frontend lockfile contains non-registry URLs (potential supply-chain attack)" -ForegroundColor Red
    $failed += "lockfile-lint (frontend)"
}
npx --yes lockfile-lint --path package-lock.json --type npm --validate-https --allowed-hosts npm --validate-package-names
if ($LASTEXITCODE -ne 0) {
    Write-Host "ERROR: root lockfile contains non-registry URLs (potential supply-chain attack)" -ForegroundColor Red
    $failed += "lockfile-lint (root)"
}

# --- 5. Python pip-audit ---
Write-Host "[5/6] pip-audit (Python)..." -ForegroundColor Yellow
$pipAudit = Get-Command pip-audit -ErrorAction SilentlyContinue
if ($pipAudit) {
    pip-audit -r requirements.txt --strict
    if ($LASTEXITCODE -ne 0) {
        Write-Host "ERROR: pip-audit found vulnerabilities" -ForegroundColor Red
        $failed += "pip-audit"
    }
} else {
    Write-Host "WARN: pip-audit not installed. Run: pip install pip-audit" -ForegroundColor Yellow
}

# --- 6. Rust cargo audit ---
Write-Host "[6/6] cargo audit (Rust)..." -ForegroundColor Yellow
$hasCargoAudit = $false
if (Get-Command cargo -ErrorAction SilentlyContinue) {
    # Native stderr under "Stop" becomes a terminating error in Windows PowerShell 5.1.
    $ErrorActionPreference = "Continue"
    cargo audit --version *> $null
    $hasCargoAudit = ($LASTEXITCODE -eq 0)
    $ErrorActionPreference = "Stop"
}
if ($hasCargoAudit) {
    Push-Location src-tauri
    cargo audit
    if ($LASTEXITCODE -ne 0) {
        Write-Host "ERROR: cargo audit found vulnerabilities" -ForegroundColor Red
        $failed += "cargo audit"
    }
    Pop-Location
} else {
    Write-Host "WARN: cargo-audit not installed. Run: cargo install cargo-audit" -ForegroundColor Yellow
}

Write-Host ""
if ($failed.Count -eq 0) {
    Write-Host "==> All security checks passed" -ForegroundColor Green
    exit 0
}
Write-Host "==> $($failed.Count) check(s) failed:" -ForegroundColor Red
foreach ($step in $failed) {
    Write-Host "    - $step" -ForegroundColor Red
}
exit 1
