"""The Schicht-A audit entry points must run every check and report all of them.

Two defects made the audit report nothing beyond its first finding:

* ``scripts/security-audit.{sh,ps1}`` exited at step 1 when the frontend had a
  high advisory, so the root audit, the signature check, lockfile-lint and
  pip-audit never ran.
* ``npm audit signatures`` runs under the repo's ``.npmrc`` (``prefer-offline=true``)
  and then reads stale cached packuments: ETARGET "No matching version found for
  axios@1.16.0" on a version the registry has. ``--prefer-offline=false`` fixes it.
  ``npm run audit`` also skipped the signature check whenever the audit failed.

The bash script is executed against stub ``npm``/``npx``/``pip-audit``/``cargo``
binaries, so nothing reaches the network or the real dependency trees.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SH = ROOT / "scripts" / "security-audit.sh"
PS1 = ROOT / "scripts" / "security-audit.ps1"

STEPS = [f"[{i}/6]" for i in range(1, 7)]


def _signature_calls(text: str) -> list[str]:
    return [
        line
        for line in text.splitlines()
        if "npm audit signatures" in line and "echo" not in line and "Write-Host" not in line
    ]


@pytest.mark.parametrize("script", [SH, PS1], ids=["sh", "ps1"])
def test_signature_check_bypasses_prefer_offline(script: Path) -> None:
    calls = _signature_calls(script.read_text(encoding="utf-8"))
    assert calls, "no signature check left"
    for call in calls:
        assert "--prefer-offline=false" in call, call


def test_ps1_exits_only_after_the_summary() -> None:
    text = PS1.read_text(encoding="utf-8")
    exits = [m.start() for m in re.finditer(r"^\s*exit [01]\s*$", text, re.MULTILINE)]
    assert len(exits) == 2, "one exit 0 + one exit 1, both after the last step"
    assert min(exits) > text.index("[6/6]")


def test_npm_run_audit_runs_signatures_first_and_covers_frontend() -> None:
    script = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["scripts"]["audit"]
    parts = [p.strip() for p in script.split("&&")]
    assert parts[0] == "npm audit signatures --prefer-offline=false"
    assert "npm audit signatures --prefer-offline=false --prefix frontend" in parts
    assert "npm audit --audit-level=high --prefix frontend" in parts
    assert "npm audit --audit-level=high" in parts
    first_audit = next(i for i, p in enumerate(parts) if "--audit-level" in p)
    assert all("signatures" in p for p in parts[:first_audit])


def _bash() -> str | None:
    found = shutil.which("bash")
    # C:\Windows\System32\bash.exe is the WSL launcher: Linux paths, wrong tree.
    if not found or "system32" in found.lower():
        return None
    return found


_STUB = """#!/usr/bin/env bash
echo "$(basename "$0") $* @$(basename "$PWD")" >> "$STUB_LOG"
{body}
"""


def _write_stub(bindir: Path, name: str, body: str) -> None:
    path = bindir / name
    path.write_text(_STUB.format(body=body), encoding="utf-8", newline="\n")
    path.chmod(0o755)


def _run_sh(tmp_path: Path, rc: int) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    bash = _bash()
    if bash is None:
        pytest.skip("no POSIX bash on PATH")
    repo = tmp_path / "repo"
    for sub in ("frontend", "src-tauri"):
        (repo / sub).mkdir(parents=True)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("npm", "npx", "pip-audit"):
        _write_stub(bindir, name, f"exit {rc}")
    # `cargo audit --version` must succeed so the script takes the installed branch.
    _write_stub(bindir, "cargo", f'[ "$2" = "--version" ] && exit 0\nexit {rc}')
    log = tmp_path / "calls.log"
    env = {
        "PATH": os.pathsep.join([str(bindir), str(Path(bash).parent)]),
        "STUB_LOG": str(log),
        "HOME": str(tmp_path),
    }
    if os.name == "nt":
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", r"C:\Windows")
    proc = subprocess.run(
        [bash, str(SH)],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return proc, calls


def test_sh_runs_every_step_and_lists_every_failure(tmp_path: Path) -> None:
    proc, calls = _run_sh(tmp_path, rc=1)
    out = proc.stdout
    assert proc.returncode == 1, out + proc.stderr
    for step in STEPS:
        assert step in out, f"{step} never ran:\n{out}"
    assert "==> 6 check(s) failed:" in out
    for failed in (
        "npm audit (frontend)",
        "npm audit (root)",
        "lockfile-lint (frontend)",
        "lockfile-lint (root)",
        "pip-audit",
        "cargo audit",
    ):
        assert f"    - {failed}" in out
    # The signature check only warns, it never fails the run.
    assert "WARN: signature check failed (frontend)" in out
    assert "WARN: signature check failed (root)" in out
    assert "npm audit signatures --prefer-offline=false @frontend" in calls
    assert "npm audit signatures --prefer-offline=false @repo" in calls
    assert "npm audit --audit-level=high @frontend" in calls
    assert "npm audit --audit-level=high @repo" in calls
    assert "cargo audit @src-tauri" in calls


def test_sh_passes_when_every_check_is_clean(tmp_path: Path) -> None:
    proc, calls = _run_sh(tmp_path, rc=0)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "==> All security checks passed" in proc.stdout
    assert "failed" not in proc.stdout
    assert len([c for c in calls if c.startswith("npx --yes lockfile-lint")]) == 2
