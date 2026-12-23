"""Every data file the backend opens next to its own code must be bundled by backend.spec.

PyInstaller only follows Python imports. A file reached through ``Path(__file__).parent / ...``
is missing in the packaged sidecar unless the spec lists it in ``datas`` under the same relative
folder; the dev server never notices. Read statically: no PyInstaller, no import of the app.

``python tests/test_backend_spec_datas.py`` prints the list.
"""

from __future__ import annotations

import ast
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "backend.spec"
CODE_SUFFIXES = {".py", ".pyc", ".pyi"}
# Left over by SQLite when a tool opened the template in a checkout; never committed.
SCRATCH_SUFFIXES = ("-wal", "-shm", "-journal")
# app/data/covers held imported covers before they moved to %APPDATA% (user data, git-ignored).
USER_DATA_DIRS = (PurePosixPath("app/data/covers"),)


def spec_datas(text: str) -> dict[str, str]:
    """``{source: destination folder}`` of the literal ``datas`` entries in the spec."""
    out: dict[str, str] = {}
    for node in ast.walk(ast.parse(text)):
        if not (
            isinstance(node, ast.AugAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "datas"
            and isinstance(node.value, ast.List)
        ):
            continue
        for src, dest in ast.literal_eval(node.value):
            out[PurePosixPath(src).as_posix()] = PurePosixPath(dest).as_posix()
    return out


def _resolve(node: ast.AST, module: Path) -> Path | None:
    """Value of a path expression built from ``__file__``, or None when it is something else."""
    if isinstance(node, ast.Name):
        return module if node.id == "__file__" else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = _resolve(node.left, module)
        part = node.right.value if isinstance(node.right, ast.Constant) else None
        return left / part if left is not None and isinstance(part, str) else None
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        base = _resolve(node.value, module)
        return base.parent if base is not None else None
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Attribute) and node.func.attr in {"resolve", "absolute"}:
            return _resolve(node.func.value, module)
        name = getattr(node.func, "attr", getattr(node.func, "id", ""))
        if name in {"Path", "abspath", "realpath", "dirname"} and len(node.args) == 1:
            base = _resolve(node.args[0], module)
            return base.parent if base is not None and name == "dirname" else base
    return None


def opened_by_path(root: Path = ROOT) -> dict[str, list[str]]:
    """``{data file: modules}`` for existing files named by a ``__file__`` expression under app/."""
    out: dict[str, list[str]] = {}
    for module in sorted((root / "app").rglob("*.py")):
        for node in ast.walk(ast.parse(module.read_text(encoding="utf-8"))):
            target = _resolve(node, module) if isinstance(node, ast.BinOp) else None
            if target is None or target.suffix in CODE_SUFFIXES or not target.is_file():
                continue
            rel = target.relative_to(root).as_posix()
            users = out.setdefault(rel, [])
            name = module.relative_to(root).as_posix()
            if name not in users:
                users.append(name)
    return out


def data_files(root: Path = ROOT) -> set[str]:
    """Every non-code file under app/, whether or not a path expression was recognised."""
    out: set[str] = set()
    for path in (root / "app").rglob("*"):
        rel = PurePosixPath(path.relative_to(root).as_posix())
        if (
            path.is_file()
            and path.suffix not in CODE_SUFFIXES
            and not path.name.endswith(SCRATCH_SUFFIXES)
            and "__pycache__" not in rel.parts
            and not any(rel.is_relative_to(d) for d in USER_DATA_DIRS)
        ):
            out.add(rel.as_posix())
    return out


def test_scan_finds_the_known_files():
    """Guards the scanner itself: an empty scan would make the next test pass for nothing."""
    found = opened_by_path()
    assert found["app/data/genre_atlas.json"] == ["app/genre_atlas.py"]
    assert "app/usb_one_library.py" in found["app/templates/exportLibrary_template.db"]


def test_every_runtime_data_file_is_bundled():
    datas = spec_datas(SPEC.read_text(encoding="utf-8"))
    missing = sorted((set(opened_by_path()) | data_files()) - set(datas))
    assert not missing, f"backend.spec does not bundle: {missing}"


def test_bundled_files_exist_and_keep_their_folder():
    for src, dest in spec_datas(SPEC.read_text(encoding="utf-8")).items():
        assert (ROOT / src).is_file(), f"backend.spec bundles a missing file: {src}"
        assert dest == PurePosixPath(src).parent.as_posix(), f"{src} lands in {dest}"


if __name__ == "__main__":
    bundled = spec_datas(SPEC.read_text(encoding="utf-8"))
    opened = opened_by_path()
    for name in sorted(set(opened) | data_files()):
        state = "bundled" if name in bundled else "MISSING"
        print(
            f"{state}  {name}  <- {', '.join(opened.get(name, [])) or '(no path expression found)'}"
        )
