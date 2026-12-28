"""Local release script and Release workflow: no stale backend, and texts that match the files.

The functions of ``scripts/local-release.ps1`` are taken out of the script by the PowerShell
parser and run on temp files. The whole script runs with a stand-in for ``gh`` in a temp git
repository whose ``origin`` is a folder.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "local-release.ps1"
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
SIDECAR = "src-tauri/binaries/RB_Backend-x86_64-pc-windows-msvc.exe"
BUNDLE = "src-tauri/target/release/bundle"
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
TAG = "v9.9.9Test"
T0 = 1_700_000_000

needs_powershell = pytest.mark.skipif(POWERSHELL is None, reason="needs PowerShell")
windows_only = pytest.mark.skipif(
    shutil.which("powershell") is None, reason="the release script is for Windows PowerShell"
)

# Loads the function definitions of the script without running it; a parse error ends with exit 3.
LOAD_FUNCTIONS = """
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:LMS_SCRIPT, [ref]$null, [ref]$errors)
if ($errors) { $errors | ForEach-Object { "$_" }; exit 3 }
$ast.FindAll({ $args[0] -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true) |
    ForEach-Object { . ([scriptblock]::Create($_.Extent.Text)) }
"""


def run_powershell(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    assert POWERSHELL is not None
    return subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", *args],
        cwd=cwd,
        env={**os.environ, "LMS_SCRIPT": str(SCRIPT)},
        capture_output=True,
        text=True,
        errors="replace",
        timeout=120,
    )


def call(command: str, cwd: Path) -> str:
    result = run_powershell("-Command", LOAD_FUNCTIONS + command, cwd=cwd)
    assert result.returncode == 0, result.stdout + result.stderr
    return " ".join(result.stdout.split())


def put(root: Path, rel: str, age: int) -> Path:
    """A file at ``T0 + age`` seconds. Folder times are set by ``settle``."""
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(rel, encoding="utf-8")
    if rel == SIDECAR:
        os.truncate(path, 1024 * 1024)  # the smallest size that is no placeholder
    os.utime(path, (T0 + age, T0 + age))
    return path


def settle(root: Path) -> None:
    """Creating files gave the folders the current time: set them back to ``T0``."""
    for folder in [root / "app", *(p for p in (root / "app").rglob("*") if p.is_dir())]:
        os.utime(folder, (T0, T0))


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """Backend sources at T0, sidecar 100 s later, installers 200 s later."""
    root = tmp_path / "tree"
    for rel in ("app/main.py", "app/data/genre_atlas.json", "backend_entry.py", "backend.spec"):
        put(root, rel, 0)
    put(root, "requirements.txt", 0)
    put(root, SIDECAR, 100)
    put(root, f"{BUNDLE}/msi/App_0.2.0_x64.msi", 200)
    put(root, f"{BUNDLE}/nsis/App_0.2.0_x64-setup.exe", 200)
    settle(root)
    return root


# --- the texts ---


def test_script_is_ascii():
    """Windows PowerShell 5.1 reads a file without BOM as ANSI: a UTF-8 dash ended a string there."""
    assert SCRIPT.read_bytes().isascii()


def test_script_does_not_claim_a_signature():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "Microsoft default" not in text
    claims = [line for line in text.splitlines() if re.search(r"\bsigned\b", line)]
    assert claims
    assert [line for line in claims if not re.search(r"\bnot (code-)?signed|neither", line)] == []


def test_workflow_offers_only_the_linux_files_it_builds():
    text = WORKFLOW.read_text(encoding="utf-8")
    match = re.search(r"--bundles ([\w,]+)", text)
    assert match is not None
    built = set(match.group(1).split(","))
    header = text[: text.index("\nname: Release")]
    body = text[text.index("releaseBody: |") : text.index("releaseDraft:")]
    header_line = next(line for line in header.splitlines() if "Linux (x64)" in line)
    download_line = next(
        line for line in body.splitlines() if line.strip().startswith("- **Linux**")
    )
    known = {"deb": ".deb", "rpm": ".rpm", "appimage": ".AppImage"}
    for line in (header_line, download_line):
        offered = {kind for kind, suffix in known.items() if suffix in line}
        assert offered == built, line
    assert ("AppImage" in body) == ("appimage" in built)


def test_workflow_calls_every_installer_unsigned():
    text = WORKFLOW.read_text(encoding="utf-8")
    body = text[text.index("### Downloads") : text.index("### First-time install")]
    downloads = [line for line in body.splitlines() if line.strip().startswith("- **")]
    assert len(downloads) == 3
    assert [line for line in downloads if "unsigned" not in line] == []


# --- the freshness functions ---


@needs_powershell
def test_fresh_sidecar_passes(tree: Path):
    assert call(f"Get-SidecarProblem . {SIDECAR}", tree) == ""


@needs_powershell
@pytest.mark.parametrize(
    ("rel", "age"),
    [
        ("app/main.py", 5000),
        ("app/data/genre_atlas.json", 5000),
        ("app/new/deep/module.py", 5000),
        ("backend_entry.py", 5000),
        ("backend.spec", 5000),
        ("requirements.txt", 5000),
        ("app/main.py", 100),  # the time of the sidecar itself is no proof
    ],
)
def test_newer_source_is_refused_with_both_dates(tree: Path, rel: str, age: int):
    put(tree, rel, age)
    settle(tree)
    dates, problem = call(
        f"$f = 'yyyy-MM-dd HH:mm:ss'; (Get-Item {SIDECAR}).LastWriteTime.ToString($f);"
        f" (Get-Item {rel}).LastWriteTime.ToString($f); '|';"
        f" Get-SidecarProblem . {SIDECAR} | Out-String -Width 4000",
        tree,
    ).split("|")
    assert "older than the code" in problem
    assert Path(rel).name in problem
    assert dates[:19] in problem
    assert dates.strip()[-19:] in problem


@needs_powershell
def test_deleted_module_is_noticed(tree: Path):
    put(tree, "app/data/gone.py", 0).unlink()
    os.utime(tree / "app", (T0, T0))
    assert "older than the code" in call(f"Get-SidecarProblem . {SIDECAR}", tree)


@needs_powershell
def test_bytecode_cache_does_not_count(tree: Path):
    """Only the files in ``__pycache__`` are ignored. Creating that folder also changes the time
    of ``app/``, which does count and is set back here."""
    put(tree, "app/__pycache__/main.cpython-311.pyc", 5000)
    os.utime(tree / "app", (T0, T0))
    assert call(f"Get-SidecarProblem . {SIDECAR}", tree) == ""


@needs_powershell
@pytest.mark.parametrize("size", [0, 1024 * 1024 - 1])
def test_fresh_placeholder_is_refused(tree: Path, size: int):
    """CI and dev checkouts put an empty file there so that Tauri compiles."""
    os.truncate(put(tree, SIDECAR, 100), size)
    os.utime(tree / SIDECAR, (T0 + 100, T0 + 100))
    problem = call(f"Get-SidecarProblem . {SIDECAR} | Out-String -Width 4000", tree)
    assert f"only a placeholder ({size} bytes)" in problem


@needs_powershell
def test_missing_source_or_sidecar_is_no_pass(tree: Path):
    (tree / SIDECAR).unlink()
    assert "missing" in call(f"Get-SidecarProblem . {SIDECAR}", tree)
    put(tree, SIDECAR, 100)
    (tree / "backend.spec").unlink()
    command = f"try {{ Get-SidecarProblem . {SIDECAR}; 'passed' }} catch {{ \"refused: $_\" }}"
    output = call(command, tree)
    assert output.startswith("refused:")
    assert "backend.spec" in output


@needs_powershell
def test_newest_installer_is_taken_and_an_old_one_refused(tree: Path):
    folder = f"{BUNDLE}/msi"
    check = f"Get-InstallerProblem {folder} *.msi {SIDECAR} | Out-String -Width 4000"
    put(tree, f"{folder}/App_0.1.0_x64.msi", 50)  # first by name, older than the sidecar
    assert call(f"(Get-NewestInstaller {folder} *.msi).Name", tree) == "App_0.2.0_x64.msi"
    assert call(check, tree) == ""
    (tree / folder / "App_0.2.0_x64.msi").unlink()
    assert "Installer is older than the backend binary: App_0.1.0_x64.msi" in call(check, tree)
    (tree / folder / "App_0.1.0_x64.msi").unlink()
    assert "No *.msi found" in call(check, tree)


# --- the whole script ---


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True, timeout=60
    ).stdout.strip()


@pytest.fixture
def release(tree: Path, tmp_path: Path):
    """Runs a copy of the script in ``tree``; returns exit code, output and the ``gh`` calls."""
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    git(tree, "init", "-q")
    git(tree, "config", "user.name", "Test")
    git(tree, "config", "user.email", "test@example.invalid")
    git(tree, "commit", "-q", "--allow-empty", "-m", "start", "--no-verify")
    git(tree, "remote", "add", "origin", str(origin))

    log = tmp_path / "gh.log"
    fake_gh = tmp_path / "gh.cmd"
    fake_gh.write_text(f'@echo %1 %2 %3>>"{log}"\n@exit /b 0\n', encoding="utf-8")
    text, hits = re.subn(
        r'(?m)^\$gh = ".*"', lambda _: f'$gh = "{fake_gh}"', SCRIPT.read_text(encoding="utf-8")
    )
    assert hits == 1
    script = tmp_path / "local-release.ps1"
    script.write_text(text, encoding="utf-8")

    def run(*args: str) -> tuple[int, str, str]:
        log.write_text("", encoding="utf-8")
        result = run_powershell(
            "-ExecutionPolicy", "Bypass", "-File", str(script), "-Tag", TAG, *args, cwd=tree
        )
        return result.returncode, result.stdout + result.stderr, log.read_text(encoding="utf-8")

    return run


def snapshot(root: Path) -> dict[str, int]:
    return {p.relative_to(root).as_posix(): p.stat().st_mtime_ns for p in root.rglob("*")}


@windows_only
@pytest.mark.parametrize("args", [("-DryRun",), ("-DryRun", "-SkipBuild")])
def test_dry_run_changes_nothing(release, tree: Path, args: tuple[str, ...]):
    git(tree, "tag", TAG)  # the old script deleted and re-created an existing tag
    before = snapshot(tree)
    code, output, gh_calls = release(*args)
    assert code == 0, output
    assert "would create release" in output
    assert "App_0.2.0_x64.msi" in output
    assert snapshot(tree) == before
    assert gh_calls.split() == ["auth", "status"]
    assert git(tree, "ls-remote", "--tags", "origin") == ""


@windows_only
def test_stale_sidecar_stops_before_anything_happens(release, tree: Path):
    put(tree, "app/main.py", 5000)
    settle(tree)
    before = snapshot(tree)
    for args in ((), ("-SkipBuild",), ("-DryRun",)):
        code, output, gh_calls = release(*args)
        assert code == 1, output
        assert "pyinstaller --clean backend.spec" in output
        assert gh_calls.split() == ["auth", "status"]
        assert snapshot(tree) == before


@windows_only
def test_placeholder_sidecar_stops_before_anything_happens(release, tree: Path):
    os.truncate(tree / SIDECAR, 0)
    os.utime(tree / SIDECAR, (T0 + 100, T0 + 100))
    before = snapshot(tree)
    for args in ((), ("-SkipBuild",), ("-DryRun",)):
        code, output, gh_calls = release(*args)
        assert code == 1, output
        assert "only a placeholder (0 bytes)" in output
        assert "pyinstaller --clean backend.spec" in output
        assert gh_calls.split() == ["auth", "status"]
        assert snapshot(tree) == before


@windows_only
def test_old_installer_is_not_published(release, tree: Path):
    put(tree, SIDECAR, 300)
    before = snapshot(tree)
    code, output, gh_calls = release("-SkipBuild")
    assert code == 1, output
    assert output.count("Installer is older") == 2
    assert gh_calls.split() == ["auth", "status"]
    code, output, _ = release("-DryRun")  # here the real run would build them first
    assert code == 0, output
    assert "would build" in output
    assert snapshot(tree) == before


@windows_only
def test_release_run_reaches_the_upload(release, tree: Path):
    """git reports to stderr when the tag is new and on every push: that must not end the script."""
    code, output, gh_calls = release("-SkipBuild")
    assert code == 0, output
    assert TAG in git(tree, "ls-remote", "--tags", "origin")
    assert "release create" in gh_calls
    sums = (tree / BUNDLE / "SHA256SUMS.txt").read_text(encoding="utf-8-sig")
    assert "App_0.2.0_x64.msi" in sums
    assert "App_0.2.0_x64-setup.exe" in sums
