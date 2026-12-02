"""Library audit tests (underground-mainstream-classifier T7, OQ2/OQ12).

Genre coverage + cluster histogram decide genre-aware vs library-wide ECDF; the
ISRC histogram per source sizes the M2 match split. Pure — tracks are dicts.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from app import popularity_audit as pa


def _lib(genres: list[str | None], **extra: dict) -> dict[str, dict]:
    tracks = {str(i): {"Genre": g, "path": f"C:/Music/{i}.aiff"} for i, g in enumerate(genres)}
    for tid, fields in extra.items():
        tracks[tid].update(fields)
    return tracks


def test_genre_audit_coverage_ratio_basic():
    audit = pa.run_audit(_lib(["Techno", "House", None, ""]), now=1_000)
    assert (audit["total"], audit["null_count"], audit["coverage"]) == (4, 2, 0.5)
    assert audit["genre_mode"] == "hybrid"
    assert audit["genre_aware"] is True
    assert audit["generated_at"] == 1_000


def test_genre_mode_decision_rules():
    assert pa.genre_mode(0.488) == "library_only"
    assert pa.genre_mode(0.50) == "hybrid"
    assert pa.genre_mode(0.799) == "hybrid"
    assert pa.genre_mode(0.80) == "genre_default"


def test_genre_audit_parenthetical_normalisation():
    assert pa.normalize_genre("Techno (Peak Time)") == "techno"
    audit = pa.run_audit(_lib(["Techno (Peak Time)", "techno", "TECHNO "]))
    assert audit["top_genres"] == {"techno": 3}
    assert audit["distinct_genres"] == 1


def test_genre_audit_whitespace_collapse():
    assert pa.normalize_genre("  Hard   Techno ") == "hard techno"
    assert pa.normalize_genre(None) == ""


def test_isrc_histogram_per_source():
    tracks = _lib(
        ["Techno"] * 5,
        **{
            "0": {"ISRC": "USAB12345678"},
            "1": {"Comment": "https://soundcloud.com/lab/song /* BadFormat */"},
            "2": {"path": "soundcloud:tracks:123", "ISRC": "X"},
            "3": {"path": "C:/Music/SoundCloud/a.mp3"},
        },
    )
    by_source = pa.run_audit(tracks)["isrc"]["by_source"]
    assert by_source["local"] == {"tracks": 2, "isrc": 1, "pct": 50.0}
    assert by_source["soundcloud"] == {"tracks": 3, "isrc": 1, "pct": pytest.approx(33.3)}


def test_audit_emits_valid_audit_json(tmp_path):
    path = tmp_path / "popularity" / pa.AUDIT_FILENAME
    audit = pa.load_or_run_audit(_lib(["Techno", None]), path, now=5_000)
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored == audit
    assert pa.validate_audit(stored) == []
    assert pa.read_audit(path) == audit


def test_load_or_run_audit_caches_until_age_or_size_changes(tmp_path):
    path = tmp_path / pa.AUDIT_FILENAME
    first = pa.load_or_run_audit(_lib(["Techno"]), path, now=10_000)
    same = pa.load_or_run_audit(_lib(["House"]), path, now=10_000 + 3_600)
    assert same == first  # 1 h old, same size -> cached
    grown = pa.load_or_run_audit(_lib(["House", "House"]), path, now=10_000 + 3_600)
    assert grown["total"] == 2
    aged = pa.load_or_run_audit(_lib(["Trance", "Trance"]), path, now=10_000 + 90_000)
    assert aged["top_genres"] == {"trance": 2}


def test_empty_library_audit():
    audit = pa.run_audit({})
    assert (audit["total"], audit["coverage"], audit["genre_mode"]) == (0, 0.0, "library_only")
    assert audit["isrc"] == {"total": 0, "coverage": 0.0, "by_source": {}}
    assert pa.validate_audit(audit) == []


def test_clusters_ge_100_filter():
    audit = pa.run_audit(_lib(["Techno"] * 120 + ["House"] * 60 + ["Trance"] * 10))
    assert (audit["clusters_ge_100"], audit["clusters_ge_50"]) == (1, 2)
    assert audit["coverage"] == 1.0
    assert audit["genre_mode"] == "genre_default"


def test_validate_audit_rejects_malformed(tmp_path):
    good = pa.run_audit(_lib(["Techno"]))
    assert pa.validate_audit("x") == ["audit is not an object"]
    assert "missing key coverage" in pa.validate_audit(
        {k: v for k, v in good.items() if k != "coverage"}
    )
    assert pa.validate_audit({**good, "coverage": 1.5}) == ["coverage outside 0..1"]
    assert pa.validate_audit({**good, "genre_aware": 1}) == ["genre_aware has type int"]
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert pa.read_audit(broken) is None
    assert pa.read_audit(tmp_path / "missing.json") is None


# ── T8: CLI (scripts/dev/popularity_audit_cli.py) ──────────────────────────────

_XML = """<?xml version="1.0" encoding="UTF-8"?>
<DJ_PLAYLISTS Version="1.0.0">
  <PRODUCT Name="rekordbox" Version="6.8.4" Company="AlphaTheta"/>
  <COLLECTION Entries="3">
    <TRACK TrackID="1" Name="A" Artist="X" Genre="Techno (Peak Time)" ISRC="USAB12345678"
           Location="file://localhost/C:/Music/a.mp3"/>
    <TRACK TrackID="2" Name="B" Artist="Y" Genre="techno"
           Comments="https://soundcloud.com/u/b" Location="file://localhost/C:/Music/b.mp3"/>
    <TRACK TrackID="3" Name="C" Artist="Z" Genre="" Location="file://localhost/C:/Music/c.mp3"/>
  </COLLECTION>
  <PLAYLISTS><NODE Type="0" Name="ROOT" Count="0"/></PLAYLISTS>
</DJ_PLAYLISTS>
"""


def _cli():
    path = Path(__file__).resolve().parents[1] / "scripts" / "dev" / "popularity_audit_cli.py"
    spec = importlib.util.spec_from_file_location("popularity_audit_cli", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_audits_xml_export_and_writes_json(tmp_path, capsys):
    xml = tmp_path / "rekordbox.xml"
    xml.write_text(_XML, encoding="utf-8")
    out = tmp_path / "audit.json"
    assert _cli().main(["--xml", str(xml), "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "popularity audit: 3 tracks" in text
    assert "genre coverage 0.667" in text and "-> hybrid" in text
    audit = json.loads(out.read_text(encoding="utf-8"))
    assert pa.validate_audit(audit) == []
    assert audit["top_genres"] == {"techno": 2}
    assert audit["isrc"]["by_source"]["local"] == {"tracks": 2, "isrc": 1, "pct": 50.0}
    assert audit["isrc"]["by_source"]["soundcloud"]["tracks"] == 1


def test_cli_exit_1_when_library_missing(tmp_path):
    assert _cli().main(["--db", str(tmp_path / "missing.db")]) == 1
