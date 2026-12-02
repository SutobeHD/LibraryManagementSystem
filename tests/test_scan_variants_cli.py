"""scripts/scan_variants.py — the CLI half of analysis-remix-detector T-5.

Driven with a JSON track list (a real master.db needs rbox + an encrypted file);
the sidecar is a temp file.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from app import variant_detector

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "scan_variants.py"
CORPUS = Path(__file__).parent / "fixtures" / "variant_detector" / "synthetic_corpus.json"


def _cli() -> Any:
    spec = importlib.util.spec_from_file_location("scan_variants_cli", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def tracks_json(tmp_path: Path) -> Path:
    corpus = json.loads(CORPUS.read_text(encoding="utf-8"))["tracks"]
    path = tmp_path / "tracks.json"
    path.write_text(
        json.dumps(
            [{"ID": str(r["track_id"]), "Title": r["title"], "Artist": r["artist"]} for r in corpus]
        ),
        encoding="utf-8",
    )
    return path


def test_cli_scan_writes_the_sidecar(tracks_json: Path, tmp_path: Path, capsys) -> None:
    db = tmp_path / "variants.db"
    assert _cli().main(["--tracks-json", str(tracks_json), "--db", str(db), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert (report["tracks"], report["classified"], report["clusters"]) == (36, 36, 10)
    assert report["sidecar"] == str(db)
    assert variant_detector.stats(db_path=db)["total_clusters"] == 10
    assert variant_detector.get_cluster("golden hour", db_path=db)["canonical_track_id"] == "203"


def test_cli_dry_run_writes_nothing(tracks_json: Path, tmp_path: Path, capsys) -> None:
    db = tmp_path / "variants.db"
    rc = _cli().main(
        ["--tracks-json", str(tracks_json), "--db", str(db), "--dry-run", "--show", "2"]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert not db.exists()
    assert "== 'paper hearts' (4 tracks)" in out
    assert "size_histogram" in out


def test_cli_sample_is_reproducible(tracks_json: Path, capsys) -> None:
    cli = _cli()
    cli.main(["--tracks-json", str(tracks_json), "--dry-run", "--sample", "3", "--seed", "5"])
    first = capsys.readouterr().out.split("\n== ", 1)[1]
    cli.main(["--tracks-json", str(tracks_json), "--dry-run", "--sample", "3", "--seed", "5"])
    assert capsys.readouterr().out.split("\n== ", 1)[1] == first


def test_cli_missing_master_db(tmp_path: Path, capsys) -> None:
    assert _cli().main(["--master-db", str(tmp_path / "nope.db"), "--dry-run"]) == 2
    assert "master.db not found" in capsys.readouterr().err


def test_cli_missing_track_list(tmp_path: Path, capsys) -> None:
    assert _cli().main(["--tracks-json", str(tmp_path / "nope.json"), "--dry-run"]) == 2
    assert "track list not found" in capsys.readouterr().err
