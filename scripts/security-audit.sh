#!/usr/bin/env bash
# --- Security Audit Script (Schicht A) ---
# Runs all dependency security checks. Use locally before commit/release.
#
# Usage: bash scripts/security-audit.sh   (from the repo root)
# Every step runs even when an earlier one fails, so one run reports every
# finding. Exit code 0 if all clean, 1 if any step failed.

FAILED=()

echo "==> Security Audit (LibraryManagementSystem)"
echo "==> Date: $(date)"
echo ""

# --- 1. NPM Audit (Frontend) ---
echo "[1/6] npm audit (frontend)..."
(cd frontend && npm audit --audit-level=high) || {
    echo "ERROR: npm audit found high+ vulnerabilities (frontend)"
    FAILED+=("npm audit (frontend)")
}

# --- 2. NPM Audit (Root) ---
echo "[2/6] npm audit (root)..."
npm audit --audit-level=high || {
    echo "ERROR: npm audit found high+ vulnerabilities (root)"
    FAILED+=("npm audit (root)")
}

# --- 3. NPM Audit Signatures (Sigstore Provenance Check) ---
# --prefer-offline=false: .npmrc sets prefer-offline=true, and with it the
# signature check reads stale cached packuments and fails with ETARGET on any
# version published after the cache entry.
echo "[3/6] npm audit signatures (frontend + root)..."
(cd frontend && npm audit signatures --prefer-offline=false) || {
    echo "WARN: signature check failed (frontend): unsigned package or registry error."
    echo "      Review the output above before proceeding."
}
npm audit signatures --prefer-offline=false || {
    echo "WARN: signature check failed (root): unsigned package or registry error."
    echo "      Review the output above before proceeding."
}

# --- 4. Lockfile-Lint (verify registry-only URLs) ---
echo "[4/6] lockfile-lint (frontend + root)..."
npx --yes lockfile-lint --config=.lockfile-lintrc.json || {
    echo "ERROR: frontend lockfile contains non-registry URLs (potential supply-chain attack)"
    FAILED+=("lockfile-lint (frontend)")
}
npx --yes lockfile-lint --path package-lock.json --type npm --validate-https \
    --allowed-hosts npm --validate-package-names || {
    echo "ERROR: root lockfile contains non-registry URLs (potential supply-chain attack)"
    FAILED+=("lockfile-lint (root)")
}

# --- 5. Python pip-audit ---
echo "[5/6] pip-audit (Python)..."
if command -v pip-audit &> /dev/null; then
    pip-audit -r requirements.txt --strict || {
        echo "ERROR: pip-audit found vulnerabilities"
        FAILED+=("pip-audit")
    }
else
    echo "WARN: pip-audit not installed. Run: pip install pip-audit"
fi

# --- 6. Rust cargo audit ---
echo "[6/6] cargo audit (Rust)..."
if cargo audit --version &> /dev/null; then
    (cd src-tauri && cargo audit) || {
        echo "ERROR: cargo audit found vulnerabilities"
        FAILED+=("cargo audit")
    }
else
    echo "WARN: cargo-audit not installed. Run: cargo install cargo-audit"
fi

echo ""
if [ ${#FAILED[@]} -eq 0 ]; then
    echo "==> All security checks passed"
    exit 0
fi
echo "==> ${#FAILED[@]} check(s) failed:"
for step in "${FAILED[@]}"; do
    echo "    - $step"
done
exit 1
