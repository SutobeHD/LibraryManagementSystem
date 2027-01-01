"""Tests for `app/services.py`.

Focus: the file-IO error paths that Phase 1.5 stopped swallowing
(SettingsManager.load, MetadataManager.load) and the SystemGuard process
probe. Mocking strategy:
redirect class-level Path attributes via monkeypatch so we never touch
the real settings.json / metadata_mappings.json. Everywhere a real
filesystem call would still happen, we use `tmp_path`.
"""

from __future__ import annotations

import builtins
import json
import subprocess
import threading
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

# app.services transitively imports app.database -> app.live_database -> rbox.
# Skip on platforms without pyrekordbox (Linux CI runners).
pytest.importorskip("rbox", reason="pyrekordbox not installed on this platform")

from app import services
from app.services import (
    MetadataManager,
    SettingsManager,
    SystemGuard,
)

# ---------------------------------------------------------------------------
# SettingsManager
# ---------------------------------------------------------------------------


class TestSettingsManager:
    """`load()` must never raise; falls back to `cls.DEFAULT` on any error."""

    def test_load_missing_file_returns_defaults(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setattr(SettingsManager, "CONFIG", tmp_path / "missing.json")
        result = SettingsManager.load()
        assert result == SettingsManager.DEFAULT

    def test_load_malformed_json_returns_defaults(self, tmp_path: Path, monkeypatch) -> None:
        bad = tmp_path / "settings.json"
        bad.write_text("{ this is not json", encoding="utf-8")
        monkeypatch.setattr(SettingsManager, "CONFIG", bad)
        result = SettingsManager.load()
        assert result == SettingsManager.DEFAULT

    def test_load_empty_file_returns_defaults(self, tmp_path: Path, monkeypatch) -> None:
        bad = tmp_path / "settings.json"
        bad.write_text("", encoding="utf-8")
        monkeypatch.setattr(SettingsManager, "CONFIG", bad)
        result = SettingsManager.load()
        assert result == SettingsManager.DEFAULT

    def test_load_valid_json_merges_with_defaults(self, tmp_path: Path, monkeypatch) -> None:
        cfg = tmp_path / "settings.json"
        cfg.write_text('{"theme": "light", "auto_snap": false}', encoding="utf-8")
        monkeypatch.setattr(SettingsManager, "CONFIG", cfg)
        result = SettingsManager.load()
        # User keys override:
        assert result["theme"] == "light"
        assert result["auto_snap"] is False
        # Defaults still present:
        assert result["theme"] == "light"  # explicit user override survives merge
        assert "default_export_format" in result  # default key still merged in

    def test_default_contract_pins_critical_keys(self) -> None:
        """Other modules read these keys via SettingsManager.load() — if
        someone renames or removes them in DEFAULT, those callers
        suddenly fail with a KeyError or silent wrong-default behaviour."""
        d = SettingsManager.DEFAULT
        for key in (
            "theme",
            "hide_streaming",
            "artist_view_threshold",
            "last_lib_mode",
        ):
            assert key in d, f"DEFAULT lost the {key!r} key"


# ---------------------------------------------------------------------------
# MetadataManager
# ---------------------------------------------------------------------------


class TestMetadataManager:
    """`load()` returns the empty triple on missing file; add_mapping /
    get_mapped_name roundtrip cleanly."""

    @pytest.fixture
    def isolated_metadata(self, tmp_path: Path, monkeypatch):
        store = tmp_path / "metadata_mappings.json"
        monkeypatch.setattr(MetadataManager, "MAPPINGS_FILE", store)
        return store

    def test_load_missing_file_returns_empty_triple(self, isolated_metadata) -> None:
        result = MetadataManager.load()
        assert result == {"artists": {}, "labels": {}, "albums": {}}

    def test_load_malformed_json_returns_empty_triple(self, isolated_metadata) -> None:
        isolated_metadata.write_text("not json at all", encoding="utf-8")
        result = MetadataManager.load()
        assert result == {"artists": {}, "labels": {}, "albums": {}}

    def test_add_mapping_then_get_mapped_name(self, isolated_metadata) -> None:
        MetadataManager.add_mapping("artists", "DJ_x", "DJ X")
        assert MetadataManager.get_mapped_name("artists", "DJ_x") == "DJ X"

    def test_get_mapped_name_passthrough_on_miss(self, isolated_metadata) -> None:
        """Unmapped names return their input unchanged."""
        assert MetadataManager.get_mapped_name("artists", "Anonymous") == "Anonymous"

    def test_add_mapping_creates_unknown_category(self, isolated_metadata) -> None:
        """Asking for a brand-new category creates it on demand."""
        MetadataManager.add_mapping("genres", "DnB", "Drum & Bass")
        assert MetadataManager.get_mapped_name("genres", "DnB") == "Drum & Bass"

    def test_add_mapping_persists_across_load(self, isolated_metadata) -> None:
        """The whole point: written mappings survive process restart."""
        MetadataManager.add_mapping("labels", "ABC", "ABC Records")
        # Drop and reload via load():
        loaded = MetadataManager.load()
        assert loaded["labels"]["ABC"] == "ABC Records"


class TestMetadataManagerCache:
    """When the mappings cache is used and refreshed, and that it never lies.

    `get_mapped_name` runs once per track while artist/label lists are
    built, so the mappings are cached. The cache must still never disagree
    with what the file holds after a write."""

    @pytest.fixture
    def store(self, tmp_path: Path, monkeypatch) -> Path:
        path = tmp_path / "metadata_mappings.json"
        path.write_text(json.dumps({"artists": {"DJ_x": "DJ X"}}), encoding="utf-8")
        monkeypatch.setattr(MetadataManager, "MAPPINGS_FILE", path)
        return path

    def test_lookups_after_the_first_touch_no_file(self, store: Path, monkeypatch) -> None:
        # An hour-long recheck interval: the test must not depend on wall time.
        monkeypatch.setattr(MetadataManager, "_RECHECK_INTERVAL_S", 3600.0)
        assert MetadataManager.get_mapped_name("artists", "DJ_x") == "DJ X"

        opens: list[object] = []
        stats: list[object] = []
        real_open = builtins.open
        real_sig = MetadataManager._file_sig

        def counting_open(*args, **kwargs):
            opens.append(args[0] if args else None)
            return real_open(*args, **kwargs)

        def counting_sig(path):
            stats.append(path)
            return real_sig(path)

        monkeypatch.setattr(builtins, "open", counting_open)
        monkeypatch.setattr(MetadataManager, "_file_sig", staticmethod(counting_sig))
        for _ in range(1000):
            assert MetadataManager.get_mapped_name("artists", "DJ_x") == "DJ X"
            assert MetadataManager.get_mapped_name("artists", "Other") == "Other"
        assert opens == []
        assert stats == []

    def test_hand_edit_is_seen_once_the_recheck_interval_passed(
        self, store: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(MetadataManager, "_RECHECK_INTERVAL_S", 3600.0)
        assert MetadataManager.get_mapped_name("artists", "DJ_x") == "DJ X"

        store.write_text(json.dumps({"artists": {"DJ_x": "Edited By Hand"}}), encoding="utf-8")
        # Inside the interval the cached value is served.
        assert MetadataManager.get_mapped_name("artists", "DJ_x") == "DJ X"

        monkeypatch.setattr(MetadataManager, "_RECHECK_INTERVAL_S", 0.0)
        assert MetadataManager.get_mapped_name("artists", "DJ_x") == "Edited By Hand"

    def test_unchanged_file_is_not_re_read_on_recheck(self, store: Path, monkeypatch) -> None:
        monkeypatch.setattr(MetadataManager, "_RECHECK_INTERVAL_S", 0.0)
        assert MetadataManager.get_mapped_name("artists", "DJ_x") == "DJ X"

        reads: list[Path] = []
        real_read = MetadataManager._read_from_disk.__func__

        def counting_read(cls, path):
            reads.append(path)
            return real_read(cls, path)

        monkeypatch.setattr(MetadataManager, "_read_from_disk", classmethod(counting_read))
        for _ in range(20):
            assert MetadataManager.get_mapped_name("artists", "DJ_x") == "DJ X"
        assert reads == []

    def test_new_mappings_file_is_read(self, store: Path, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setattr(MetadataManager, "_RECHECK_INTERVAL_S", 3600.0)
        assert MetadataManager.get_mapped_name("artists", "DJ_x") == "DJ X"

        other = tmp_path / "other_mappings.json"
        other.write_text(json.dumps({"artists": {"DJ_x": "From Other"}}), encoding="utf-8")
        monkeypatch.setattr(MetadataManager, "MAPPINGS_FILE", other)
        assert MetadataManager.get_mapped_name("artists", "DJ_x") == "From Other"

    def test_add_mapping_is_visible_immediately_and_persisted(
        self, store: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(MetadataManager, "_RECHECK_INTERVAL_S", 3600.0)
        assert MetadataManager.get_mapped_name("artists", "Boysnoize") == "Boysnoize"

        MetadataManager.add_mapping("artists", "Boysnoize", "Boys Noize")

        assert MetadataManager.get_mapped_name("artists", "Boysnoize") == "Boys Noize"
        assert MetadataManager.get_mapped_name("artists", "DJ_x") == "DJ X"
        on_disk = json.loads(store.read_text(encoding="utf-8"))
        assert on_disk["artists"] == {"DJ_x": "DJ X", "Boysnoize": "Boys Noize"}
        assert not store.with_suffix(".json.tmp").exists()

    def test_mutating_load_result_does_not_leak_into_cache(self, store: Path) -> None:
        loaded = MetadataManager.load()
        loaded["artists"]["DJ_x"] = "Mutated"
        loaded["artists"]["Ghost"] = "Should Not Exist"

        assert MetadataManager.get_mapped_name("artists", "DJ_x") == "DJ X"
        assert MetadataManager.get_mapped_name("artists", "Ghost") == "Ghost"
        assert MetadataManager.load()["artists"] == {"DJ_x": "DJ X"}

    def test_failed_write_applies_nothing(self, store: Path, monkeypatch) -> None:
        import app.services as services

        assert MetadataManager.get_mapped_name("artists", "DJ_x") == "DJ X"
        before = store.read_text(encoding="utf-8")

        def failing_replace(src, dst):
            raise OSError("disk full")

        monkeypatch.setattr(services.os, "replace", failing_replace)
        with pytest.raises(OSError, match="disk full"):
            MetadataManager.add_mapping("artists", "Boysnoize", "Boys Noize")

        assert MetadataManager.get_mapped_name("artists", "Boysnoize") == "Boysnoize"
        assert MetadataManager.get_mapped_name("artists", "DJ_x") == "DJ X"
        assert store.read_text(encoding="utf-8") == before
        assert not store.with_suffix(".json.tmp").exists()

    def test_mappings_path_that_is_a_directory_raises_and_applies_nothing(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        as_dir = tmp_path / "metadata_mappings.json"
        as_dir.mkdir()
        monkeypatch.setattr(MetadataManager, "MAPPINGS_FILE", as_dir)

        with pytest.raises(OSError):
            MetadataManager.add_mapping("artists", "Boysnoize", "Boys Noize")

        assert MetadataManager.get_mapped_name("artists", "Boysnoize") == "Boysnoize"
        assert sorted(p.name for p in tmp_path.iterdir()) == ["metadata_mappings.json"]

    def test_non_dict_payload_reads_as_empty(self, tmp_path: Path, monkeypatch) -> None:
        path = tmp_path / "metadata_mappings.json"
        path.write_text("[1, 2, 3]", encoding="utf-8")
        monkeypatch.setattr(MetadataManager, "MAPPINGS_FILE", path)

        assert MetadataManager.load() == {"artists": {}, "labels": {}, "albums": {}}
        assert MetadataManager.get_mapped_name("artists", "Any") == "Any"

    def test_concurrent_add_mapping_loses_no_update(self, store: Path) -> None:
        def worker(n: int) -> None:
            for i in range(5):
                MetadataManager.add_mapping("labels", f"src-{n}-{i}", f"dst-{n}-{i}")

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        labels = json.loads(store.read_text(encoding="utf-8"))["labels"]
        assert len(labels) == 20
        assert MetadataManager.get_mapped_name("labels", "src-3-4") == "dst-3-4"


# ---------------------------------------------------------------------------
# SystemGuard
# ---------------------------------------------------------------------------


class TestSystemGuard:
    """`is_rekordbox_running` walks psutil — must tolerate weird per-process
    info dicts without crashing."""

    def test_returns_true_when_rekordbox_seen(self, monkeypatch) -> None:
        fake_proc = MagicMock()
        fake_proc.info = {"name": "rekordbox.exe"}
        fake_proc.pid = 1234
        monkeypatch.setattr("app.services.psutil.process_iter", lambda fields: [fake_proc])
        assert SystemGuard.is_rekordbox_running() is True

    def test_returns_false_when_no_match(self, monkeypatch) -> None:
        fake_proc = MagicMock()
        fake_proc.info = {"name": "explorer.exe"}
        fake_proc.pid = 4321
        monkeypatch.setattr("app.services.psutil.process_iter", lambda fields: [fake_proc])
        assert SystemGuard.is_rekordbox_running() is False

    def test_handles_none_name(self, monkeypatch) -> None:
        """psutil sometimes returns `name=None` for kernel-level processes.
        The walker must skip them, not AttributeError."""
        bad = MagicMock()
        bad.info = {"name": None}
        bad.pid = 1
        good = MagicMock()
        good.info = {"name": "RekordboxAgent.exe"}
        good.pid = 2
        monkeypatch.setattr("app.services.psutil.process_iter", lambda fields: [bad, good])
        assert SystemGuard.is_rekordbox_running() is True

    def test_handles_missing_name_key(self, monkeypatch) -> None:
        """If the info dict somehow lacks the 'name' key, skip the proc."""
        # A bare dict raises KeyError on ['name'] — replicate that.
        empty_proc = MagicMock()
        empty_proc.info = {}
        empty_proc.pid = 99
        monkeypatch.setattr("app.services.psutil.process_iter", lambda fields: [empty_proc])
        # Should not raise; just return False because nothing matched.
        assert SystemGuard.is_rekordbox_running() is False

    def test_returns_false_on_empty_iter(self, monkeypatch) -> None:
        monkeypatch.setattr("app.services.psutil.process_iter", lambda fields: [])
        assert SystemGuard.is_rekordbox_running() is False


# ---------------------------------------------------------------------------
# SettingsManager — atomic save
# ---------------------------------------------------------------------------


class TestSettingsAtomicSave:
    """The save path is atomic: tmp file + os.replace. A crash mid-write
    must not leave ``settings.json`` truncated."""

    def test_save_writes_complete_json(self, tmp_path: Path, monkeypatch) -> None:
        cfg = tmp_path / "settings.json"
        monkeypatch.setattr(SettingsManager, "CONFIG", cfg)
        SettingsManager.save({"theme": "dark", "auto_snap": True})
        import json

        loaded = json.loads(cfg.read_text(encoding="utf-8"))
        assert loaded["theme"] == "dark"
        assert loaded["auto_snap"] is True

    def test_save_leaves_no_tmp_files(self, tmp_path: Path, monkeypatch) -> None:
        cfg = tmp_path / "settings.json"
        monkeypatch.setattr(SettingsManager, "CONFIG", cfg)
        SettingsManager.save({"theme": "dark"})
        leftovers = [p for p in tmp_path.iterdir() if p.name != "settings.json"]
        assert leftovers == []

    def test_save_overwrites_existing_file(self, tmp_path: Path, monkeypatch) -> None:
        cfg = tmp_path / "settings.json"
        cfg.write_text('{"theme": "old"}', encoding="utf-8")
        monkeypatch.setattr(SettingsManager, "CONFIG", cfg)
        SettingsManager.save({"theme": "new"})
        import json

        assert json.loads(cfg.read_text(encoding="utf-8"))["theme"] == "new"


# ---------------------------------------------------------------------------
# LibraryTools.generate_smart_playlists — "By Artist" retired (T-11)
# ---------------------------------------------------------------------------


class _FakePlaylistDb:
    """Minimal stand-in for `app.services.db`: tracks, playlists, create, save."""

    def __init__(self, tracks: dict | None = None, playlists: list | None = None) -> None:
        self.tracks = tracks or {}
        self.playlists = playlists if playlists is not None else []
        self.saved = 0
        self._seq = 0

    def create_playlist(self, name, parent_id="ROOT", is_folder=False, tracks=None):
        self._seq += 1
        node = {
            "ID": f"pl_{self._seq}",
            "Name": name,
            "Type": "0" if is_folder else "1",
            "ParentID": parent_id,
            "Tracks": list(tracks or []),
        }
        self.playlists.append(node)
        return node

    def get_playlist_track_ids(self, pid) -> list:
        return list(next(p for p in self.playlists if p["ID"] == pid)["Tracks"])

    def add_track_to_playlist(self, pid, tid) -> bool:
        next(p for p in self.playlists if p["ID"] == pid)["Tracks"].append(tid)
        return True

    def save(self) -> None:
        self.saved += 1


def _library(n_artist: int = 6, n_label: int = 6) -> dict:
    tracks = {}
    for i in range(n_artist):
        tracks[f"a{i}"] = {"Artist": "boys noize", "Label": "Boysnoize Records"}
    for i in range(n_label):
        tracks[f"b{i}"] = {"Artist": "Boys Noize", "Label": "Boysnoize Records"}
    return tracks


class TestSmartPlaylistsRetiredArtistBranch:
    """The raw-string "By Artist" generator is gone; "By Label" is untouched."""

    def test_no_by_artist_folder_is_created(self, monkeypatch) -> None:
        from app import services

        fake = _FakePlaylistDb(tracks=_library())
        monkeypatch.setattr(services, "db", fake)

        services.LibraryTools.generate_smart_playlists(artist_threshold=1, label_threshold=1)

        names = [p["Name"] for p in fake.playlists]
        assert "By Artist" not in names
        assert "boys noize" not in names
        assert "Boys Noize" not in names

    def test_by_label_still_generated(self, monkeypatch) -> None:
        from app import services

        fake = _FakePlaylistDb(tracks=_library())
        monkeypatch.setattr(services, "db", fake)

        report = services.LibraryTools.generate_smart_playlists(label_threshold=5)

        names = [p["Name"] for p in fake.playlists]
        assert "By Label" in names
        assert "Boysnoize Records" in names
        assert report["labels_created"] == 1
        assert report["ok"] is True
        assert fake.saved == 1

    def test_label_threshold_still_filters(self, monkeypatch) -> None:
        from app import services

        fake = _FakePlaylistDb(tracks=_library(n_artist=1, n_label=1))
        monkeypatch.setattr(services, "db", fake)

        report = services.LibraryTools.generate_smart_playlists(label_threshold=5)

        assert report["labels_created"] == 0
        assert "Boysnoize Records" not in [p["Name"] for p in fake.playlists]

    def test_report_points_at_the_artist_hub(self, monkeypatch) -> None:
        from app import services

        fake = _FakePlaylistDb(tracks=_library())
        monkeypatch.setattr(services, "db", fake)

        report = services.LibraryTools.generate_smart_playlists()

        assert report["artists"]["source"] == "artist_hub"
        assert report["artists"]["endpoint"] == "/api/artists/projection/sync"

    def test_existing_by_artist_folder_is_reported_never_deleted(self, monkeypatch) -> None:
        """A user who already ran the old generator keeps their playlists."""
        from app import services

        existing = [
            {"ID": "auto", "Name": "Auto Playlists", "Type": "0", "ParentID": "ROOT"},
            {"ID": "byart", "Name": "By Artist", "Type": "0", "ParentID": "auto"},
            {"ID": "p1", "Name": "boys noize", "Type": "1", "ParentID": "byart"},
            {"ID": "p2", "Name": "Boys Noize", "Type": "1", "ParentID": "byart"},
        ]
        fake = _FakePlaylistDb(tracks=_library(), playlists=existing)
        monkeypatch.setattr(services, "db", fake)

        report = services.LibraryTools.generate_smart_playlists()

        assert report["legacy_by_artist"] == {
            "id": "byart",
            "name": "By Artist",
            "playlists": 2,
        }
        ids = [p["ID"] for p in fake.playlists]
        assert "byart" in ids and "p1" in ids and "p2" in ids

    def test_no_legacy_folder_reports_none(self, monkeypatch) -> None:
        from app import services

        fake = _FakePlaylistDb(tracks=_library())
        monkeypatch.setattr(services, "db", fake)

        assert services.LibraryTools.generate_smart_playlists()["legacy_by_artist"] is None

    def test_unreachable_auto_folder_reports_not_ok(self, monkeypatch) -> None:
        from app import services

        fake = _FakePlaylistDb(tracks=_library())
        monkeypatch.setattr(fake, "create_playlist", lambda *a, **k: None)
        monkeypatch.setattr(services, "db", fake)

        report = services.LibraryTools.generate_smart_playlists()

        assert report["ok"] is False
        assert report["labels_created"] == 0
        assert fake.saved == 0


class TestLabelPlaylistsRerun:
    """A second run reuses the label playlists (it created each one again, side by side)."""

    def test_second_run_changes_nothing(self, monkeypatch) -> None:
        from app import services

        fake = _FakePlaylistDb(tracks=_library())
        monkeypatch.setattr(services, "db", fake)

        services.LibraryTools.generate_smart_playlists(label_threshold=3)
        before = [dict(p, Tracks=list(p["Tracks"])) for p in fake.playlists]
        report = services.LibraryTools.generate_smart_playlists(label_threshold=3)

        assert fake.playlists == before
        assert report["labels_created"] == 0
        assert report["labels_unchanged"] == 1
        assert (report["labels_updated"], report["tracks_added"]) == (0, 0)
        assert report["ok"] is True

    def test_newly_labelled_track_is_added_and_nothing_removed(self, monkeypatch) -> None:
        from app import services

        fake = _FakePlaylistDb(tracks=_library(n_artist=0, n_label=4))
        monkeypatch.setattr(services, "db", fake)
        services.LibraryTools.generate_smart_playlists(label_threshold=3)
        label_pl = next(p for p in fake.playlists if p["Name"] == "Boysnoize Records")
        label_pl["Tracks"].append("hand-picked")  # the user's own addition stays

        fake.tracks["new"] = {"Artist": "X", "Label": "Boysnoize Records"}
        report = services.LibraryTools.generate_smart_playlists(label_threshold=3)

        assert [p["Name"] for p in fake.playlists].count("Boysnoize Records") == 1
        assert label_pl["Tracks"] == ["b0", "b1", "b2", "b3", "hand-picked", "new"]
        assert (report["labels_updated"], report["tracks_added"]) == (1, 1)

    def test_failed_playlist_write_is_reported(self, monkeypatch) -> None:
        from app import services

        fake = _FakePlaylistDb(tracks=_library())
        real_create = fake.create_playlist
        monkeypatch.setattr(
            fake,
            "create_playlist",
            lambda name, *a, **k: (
                None if name == "Boysnoize Records" else real_create(name, *a, **k)
            ),
        )
        monkeypatch.setattr(services, "db", fake)

        report = services.LibraryTools.generate_smart_playlists(label_threshold=3)

        assert report["ok"] is False
        assert report["labels_created"] == 0
        assert report["labels_failed"] == ["Boysnoize Records"]


class TestFfmpegTimeLimit:
    """A stuck ffmpeg ends with a typed error instead of blocking render or slice for ever."""

    @pytest.fixture
    def ffmpeg(self, tmp_path: Path, monkeypatch) -> SimpleNamespace:
        """Fake ffmpeg: `-version` answers, cut number ``hang_at`` writes a part and hangs."""
        export = tmp_path / "exports"
        export.mkdir()
        source = tmp_path / "source.wav"
        source.write_bytes(b"source")
        fake = SimpleNamespace(export=export, source=source, hang_at=0, cuts=[], timeouts=[])

        def run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            fake.timeouts.append(kwargs.get("timeout"))
            if "-version" in cmd or "-show_entries" in cmd:
                return subprocess.CompletedProcess(cmd, 0, "600.0", "")
            fake.cuts.append(kwargs.get("timeout"))
            if len(fake.cuts) - 1 == fake.hang_at:
                Path(cmd[-1]).write_bytes(b"unfinished")
                raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
            with wave.open(cmd[-1], "wb") as out:
                out.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
                out.writeframes(bytes(400))
            return subprocess.CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(services.subprocess, "run", run)
        monkeypatch.setattr(services, "EXPORT_DIR", export)
        return fake

    @staticmethod
    def _render(fake: SimpleNamespace, cuts: list[dict[str, Any]]) -> services.RenderedEdit:
        return services.AudioEngine.render_segment(
            str(fake.source), cuts, "edit.wav", row_refusal=lambda: "no row in this test"
        )

    def test_check_reports_a_stuck_ffmpeg_as_missing(self, monkeypatch, caplog) -> None:
        def hang(cmd: list[str], **kwargs: Any) -> None:
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

        monkeypatch.setattr(services.subprocess, "run", hang)
        with caplog.at_level("WARNING", logger="app.services"):
            assert services.AudioEngine.check_ffmpeg() is False
        assert "no answer within 10s" in caplog.text

    def test_render_raises_and_leaves_no_file(self, ffmpeg) -> None:
        ffmpeg.hang_at = 1  # the first segment is finished, its temp file has to go too
        with pytest.raises(RuntimeError, match="took too long"):
            self._render(ffmpeg, [{"start": 0, "end": 5}, {"start": 10, "end": 20}])
        assert len(ffmpeg.cuts) == 2
        assert list(ffmpeg.export.iterdir()) == []
        assert ffmpeg.source.read_bytes() == b"source"

    def test_render_keeps_an_older_export_of_the_same_name(self, ffmpeg) -> None:
        (ffmpeg.export / "edit.wav").write_bytes(b"older export")
        with pytest.raises(RuntimeError, match="took too long"):
            self._render(ffmpeg, [{"start": 0, "end": 5}])
        assert [f.name for f in ffmpeg.export.iterdir()] == ["edit.wav"]
        assert (ffmpeg.export / "edit.wav").read_bytes() == b"older export"

    def test_slice_raises_and_leaves_no_file(self, ffmpeg) -> None:
        with pytest.raises(RuntimeError, match="took too long"):
            services.AudioEngine.slice_audio(str(ffmpeg.source), 1.0, 3.0)
        assert list(ffmpeg.export.iterdir()) == []

    def test_a_file_that_was_there_before_is_never_removed(self, ffmpeg, monkeypatch) -> None:
        monkeypatch.setattr(services.time, "time", lambda: 1.0)
        taken = ffmpeg.export / "slice_1000.wav"
        taken.write_bytes(b"other slice")
        with pytest.raises(RuntimeError, match="took too long"):
            services.AudioEngine.slice_audio(str(ffmpeg.source), 1.0, 3.0)
        assert taken.exists()

    def test_every_call_has_a_limit_from_the_end_of_its_segment(self, ffmpeg) -> None:
        ffmpeg.hang_at = -1
        self._render(ffmpeg, [{"start": 0, "end": 5}, {"start": 595, "end": 600}])
        services.AudioEngine.slice_audio(str(ffmpeg.source), 595.0, 600.0)
        assert all(ffmpeg.timeouts)
        # same length, later end: the later one gets more time
        assert ffmpeg.cuts == [140.0, 2520.0, 2520.0]

    @pytest.mark.parametrize(
        ("end", "limit"),
        [(-5.0, 120.0), (0.0, 120.0), (60.0, 360.0), (36_000.0, 3600.0), (float("inf"), 3600.0)],
    )
    def test_limit_has_a_minimum_and_a_cap(self, end: float, limit: float) -> None:
        assert services.AudioEngine._cut_timeout(end) == limit
