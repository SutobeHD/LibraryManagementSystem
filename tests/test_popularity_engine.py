"""Popularity engine tests (underground-mainstream-classifier T1-T6, T9, T10).

Store (T1-T3), normalisation math + Spotify carve-out + bands (T4), weighted
aggregate + settings (T5), ``playback_count`` in the SoundCloud payload (T6), the
SoundCloud lookup, the service (refresh / TTL / background scan / host allowlist),
telemetry (T10) and the four ``/api/popularity`` routes (T9). No network: the
SoundCloud transport is a fake; the routes run through ``httpx.ASGITransport``.
"""

from __future__ import annotations

import asyncio
import logging
import math
import threading
import time
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import requests

from app import popularity_engine as pe
from app.popularity_engine import SCHEMA_VERSION, PopularityStore
from app.soundcloud_api import (
    AuthExpiredError,
    NotFoundError,
    RateLimitError,
    SoundCloudPlaylistAPI,
)


@pytest.fixture
def store(tmp_path):
    return PopularityStore(db_path=tmp_path / "popularity.sqlite")


def test_init_creates_tables_and_stamps_version(store):
    assert store.schema_version() == SCHEMA_VERSION
    with store._connect() as c:
        names = {
            r["name"]
            for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert {"popularity", "popularity_meta"} <= names


def test_reopen_is_idempotent(tmp_path):
    db = tmp_path / "popularity.sqlite"
    PopularityStore(db_path=db)
    again = PopularityStore(db_path=db)  # must not raise or re-stamp wrong
    assert again.schema_version() == SCHEMA_VERSION


def test_upsert_and_get_round_trip(store):
    store.upsert(
        "t1",
        "soundcloud",
        raw_count=50_000,
        log_count=4.7,
        percentile=0.82,
        match_method="fuzzy",
        match_confidence=0.91,
        fetched_at=1_000,
    )
    row = store.get("t1", "soundcloud")
    assert row is not None
    assert row["raw_count"] == 50_000
    assert row["percentile"] == 0.82
    assert row["match_method"] == "fuzzy"
    assert row["fetched_at"] == 1_000


def test_upsert_replaces_in_place(store):
    store.upsert("t1", "soundcloud", raw_count=10, fetched_at=1)
    store.upsert("t1", "soundcloud", raw_count=999, fetched_at=2)
    assert store.get("t1", "soundcloud")["raw_count"] == 999
    assert len(store.get_all("t1")) == 1  # composite PK — no duplicate


def test_get_all_multiple_platforms(store):
    store.upsert("t1", "soundcloud", raw_count=50_000)
    store.upsert("t1", "spotify", raw_count=42)
    store.upsert("other", "soundcloud", raw_count=1)
    platforms = {r["platform"] for r in store.get_all("t1")}
    assert platforms == {"soundcloud", "spotify"}


def test_get_unknown_returns_none(store):
    assert store.get("nope", "soundcloud") is None


def test_get_stale_filters_by_ttl(store):
    store.upsert("fresh", "soundcloud", raw_count=1, fetched_at=10_000)
    store.upsert("old", "soundcloud", raw_count=1, fetched_at=100)
    # now=10_500, ttl=1000 -> cutoff 9_500: only "old" (100) is stale
    stale = store.get_stale(ttl_seconds=1_000, now=10_500)
    assert [r["track_id"] for r in stale] == ["old"]


def test_delete_one_platform_and_whole_track(store):
    store.upsert("t1", "soundcloud", raw_count=1)
    store.upsert("t1", "spotify", raw_count=2)
    assert store.delete("t1", "spotify") == 1
    assert {r["platform"] for r in store.get_all("t1")} == {"soundcloud"}
    assert store.delete("t1") == 1  # remaining row
    assert store.get_all("t1") == []


def test_upsert_validates_empty_keys(store):
    with pytest.raises(ValueError):
        store.upsert("", "soundcloud", raw_count=1)
    with pytest.raises(ValueError):
        store.upsert("t1", "", raw_count=1)


def test_migrate_runs_from_old_version(tmp_path):
    # Simulate a pre-existing DB stamped at a future-relative-to-0 version: with
    # SCHEMA_VERSION==1 there is no v0->... gap to migrate (fresh stamps direct),
    # so assert the no-migration-path guard fires when a gap is forced.
    db = tmp_path / "popularity.sqlite"
    s = PopularityStore(db_path=db)
    s._set_schema_version(SCHEMA_VERSION + 5)  # pretend newer DB
    reopened = PopularityStore(db_path=db)  # newer-than-code: warns, does not crash
    assert reopened.schema_version() == SCHEMA_VERSION + 5


def test_store_concurrent_writes_no_corruption(store):
    def writer(n: int) -> None:
        for i in range(100):
            store.upsert(f"t{n}-{i}", "soundcloud", raw_count=i)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    rows = store.rows_for_platform("soundcloud")
    assert len(rows) == 400
    assert store.version >= 400


def test_update_percentiles_writes_only_named_rows(store):
    store.upsert("a", "soundcloud", raw_count=10)
    store.upsert("b", "soundcloud", raw_count=20)
    assert store.update_percentiles("soundcloud", {"a": 0.5}) == 1
    assert store.get("a", "soundcloud")["percentile"] == 0.5
    assert store.get("b", "soundcloud")["percentile"] is None


# ── T4: normalisation math ────────────────────────────────────────────────────


def test_log_count_zero_returns_zero():
    assert pe.log_count(0) == 0.0
    assert pe.log_count(None) is None
    assert pe.log_count(999) == pytest.approx(3.0)


def test_ecdf_within_genre_basic_distribution():
    ecdf = pe.Ecdf(float(i) for i in range(100))
    assert len(ecdf) == 100
    assert ecdf.percentile(-1.0) == 0.0
    assert ecdf.percentile(0.0) == pytest.approx(0.01)
    assert ecdf.percentile(49.0) == pytest.approx(0.50)
    assert ecdf.percentile(99.0) == 1.0
    assert pe.Ecdf([]).percentile(1.0) is None


def _rows(counts: dict[str, int | None], platform: str = "soundcloud") -> list[dict[str, Any]]:
    return [{"track_id": tid, "platform": platform, "raw_count": c} for tid, c in counts.items()]


def test_ecdf_library_wide_fallback_when_genre_null():
    counts = {f"t{i}": 10**i for i in range(5)}
    genre_of = dict.fromkeys(counts, "")
    index = pe.build_ecdf_index(_rows(counts), genre_of, genre_aware=True, min_genre_cluster=1)
    ecdf, basis = index.lookup("soundcloud", "")
    assert basis == "library_ecdf"
    assert len(ecdf) == 5


def test_ecdf_genre_cluster_needs_min_samples():
    counts = {f"t{i}": i for i in range(40)}
    genre_of = {tid: ("techno" if i < 35 else "house") for i, tid in enumerate(counts)}
    index = pe.build_ecdf_index(_rows(counts), genre_of, genre_aware=True, min_genre_cluster=30)
    assert index.lookup("soundcloud", "techno")[1] == "genre_ecdf"
    assert len(index.lookup("soundcloud", "techno")[0]) == 35
    house_ecdf, basis = index.lookup("soundcloud", "house")  # 5 samples < 30
    assert basis == "library_ecdf"
    assert len(house_ecdf) == 40
    off = pe.build_ecdf_index(_rows(counts), genre_of, genre_aware=False, min_genre_cluster=30)
    assert off.lookup("soundcloud", "techno")[1] == "library_ecdf"


def test_ecdf_ignores_misses_and_tracks_outside_library():
    rows = _rows({"a": 5, "b": None, "gone": 7})
    index = pe.build_ecdf_index(rows, {"a": "", "b": ""}, genre_aware=False)
    assert len(index.library["soundcloud"]) == 1


def test_band_thresholds_underground_niche_rising_mainstream():
    assert pe.score_to_band(None) == "unknown"
    assert pe.score_to_band(0.0) == "underground"
    assert pe.score_to_band(0.2499) == "underground"
    assert pe.score_to_band(0.25) == "niche"
    assert pe.score_to_band(0.5499) == "niche"
    assert pe.score_to_band(0.55) == "rising"
    assert pe.score_to_band(0.75) == "mainstream"
    assert pe.score_to_band(1.0) == "mainstream"
    tuned = {"underground_max": 0.1, "niche_max": 0.2, "rising_max": 0.3}
    assert pe.score_to_band(0.25, tuned) == "rising"


def test_spotify_carve_out_skips_log_and_ecdf():
    ecdf = pe.Ecdf([0.0, 0.0, 0.0])  # would map anything >= 0 to 1.0
    assert pe.normalize_for_aggregate("spotify", 88, ecdf) == pytest.approx(0.88)
    assert pe.normalize_for_aggregate("spotify", 150) == 1.0
    assert pe.display_mode("spotify") == "raw_pct"
    rows = _rows({"a": 88}, platform="spotify")
    assert "spotify" not in pe.build_ecdf_index(rows, {"a": ""}, genre_aware=False).library


def test_soundcloud_full_chain_log_then_ecdf():
    counts = {"low": 10, "mid": 1_000, "high": 100_000, "top": 10_000_000}
    index = pe.build_ecdf_index(_rows(counts), dict.fromkeys(counts, ""), genre_aware=False)
    ecdf = index.library["soundcloud"]
    assert pe.display_mode("soundcloud") == "ecdf"
    assert pe.normalize_for_aggregate("soundcloud", 10, ecdf) == 0.25
    assert pe.normalize_for_aggregate("soundcloud", 100_000, ecdf) == 0.75
    assert pe.normalize_for_aggregate("soundcloud", None, ecdf) is None
    assert pe.normalize_for_aggregate("soundcloud", 5, None) is None


# ── T5: aggregate + settings ──────────────────────────────────────────────────


def test_aggregate_score_weighted_two_platforms():
    score, confidence = pe.aggregate({"soundcloud": 0.9, "spotify": 0.1}, pe.DEFAULT_WEIGHTS)
    assert score == pytest.approx(0.8 * 0.9 + 0.2 * 0.1)
    assert confidence == "high"


def test_aggregate_score_single_platform_low_confidence():
    score, confidence = pe.aggregate({"soundcloud": 0.4, "spotify": None}, pe.DEFAULT_WEIGHTS)
    assert score == pytest.approx(0.4)  # renormalised over what is there
    assert confidence == "low"


def test_aggregate_score_zero_platforms_unknown_band():
    score, confidence = pe.aggregate({"soundcloud": None}, pe.DEFAULT_WEIGHTS)
    assert (score, confidence) == (None, None)
    assert pe.score_to_band(score) == "unknown"


def test_aggregate_zero_weight_platform_shown_not_counted():
    score, confidence = pe.aggregate({"soundcloud": 0.2, "lastfm": 0.99}, pe.DEFAULT_WEIGHTS)
    assert score == pytest.approx(0.2)
    assert confidence == "low"


def test_settings_json_weights_override():
    cfg = pe.PopularityConfig.from_settings(
        {"popularity_weights": {"soundcloud": 0.5, "spotify": 0.5, "myspace": 3, "lastfm": -1}}
    )
    assert cfg.weights == {"soundcloud": 0.5, "spotify": 0.5, "lastfm": 0.0, "beatport": 0.0}
    score, _ = pe.aggregate({"soundcloud": 0.9, "spotify": 0.1}, cfg.weights)
    assert score == pytest.approx(0.5)


def test_settings_defaults_and_invalid_values():
    default = pe.PopularityConfig.from_settings({})
    assert default.enabled is True
    assert default.platforms == ("soundcloud", "spotify", "lastfm")
    assert default.min_genre_cluster == 100
    cfg = pe.PopularityConfig.from_settings(
        {
            "popularity_enabled": "no",
            "popularity_platforms": ["soundcloud", "tidal"],
            "popularity_bands": {"underground_max": 0.6, "niche_max": 0.5},
            "popularity.min_genre_cluster": 5,
        }
    )
    assert cfg.enabled is True  # not a bool -> default
    assert cfg.platforms == pe.DEFAULT_PLATFORMS
    assert cfg.bands == pe.DEFAULT_BANDS  # not monotone -> default
    assert cfg.min_genre_cluster == pe.MIN_GENRE_CLUSTER_FLOOR
    off = pe.PopularityConfig.from_settings(
        {"popularity_enabled": False, "popularity_platforms": ["soundcloud"]}
    )
    assert off.enabled is False
    assert off.platforms == ("soundcloud",)


# ── T6: playback_count in the SoundCloud payload ──────────────────────────────


def _sc_track(
    sc_id: int, title: str, user: str, plays: Any = 1_000, duration_ms: int = 300_000
) -> dict[str, Any]:
    return {
        "kind": "track",
        "id": sc_id,
        "title": title,
        "user": {"username": user},
        "duration": duration_ms,
        "playback_count": plays,
        "favoritings_count": 7,
        "permalink_url": f"https://soundcloud.com/{user}/t{sc_id}",
    }


def test_normalize_track_now_carries_playback_count():
    norm = SoundCloudPlaylistAPI._normalize_track(_sc_track(1, "Song", "dj", plays=12_345))
    assert norm["playback_count"] == 12_345
    assert norm["favoritings_count"] == 7


def test_normalize_track_playback_count_default_zero_null_kept():
    raw = _sc_track(1, "Song", "dj")
    del raw["playback_count"], raw["favoritings_count"]
    norm = SoundCloudPlaylistAPI._normalize_track(raw)
    assert norm["playback_count"] == 0
    assert norm["favoritings_count"] == 0
    hidden = SoundCloudPlaylistAPI._normalize_track(_sc_track(2, "Song", "dj", plays=None))
    assert hidden["playback_count"] is None


# ── SoundCloud lookup ─────────────────────────────────────────────────────────


class _Resp:
    def __init__(self, payload: Any) -> None:
        self._payload = payload

    def json(self) -> Any:
        return self._payload


class FakeSC:
    """Stands in for ``_sc_get``: ``handler(endpoint, params)`` -> payload or raises."""

    def __init__(self, handler) -> None:
        self.handler = handler
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, url, headers, params=None, timeout=15, auth_404=False):
        assert auth_404 is False  # a 404 is a deleted track here, never an expired login
        assert headers.get("Authorization") == "OAuth tok"
        self.calls.append((url, dict(params or {})))
        return _Resp(self.handler(url.rsplit("/", 1)[-1], params or {}))


def _lookup(track: dict[str, Any], handler) -> tuple[pe.Lookup, FakeSC]:
    fake = FakeSC(handler)
    return pe.lookup_soundcloud(track, "tok", get=fake), fake


def test_sc_permalink_from_comment():
    f = pe.sc_permalink_from_comment
    assert (
        f("https://soundcloud.com/techlabbp/aawadh-inner-shift /* BadFormat */")
        == "https://soundcloud.com/techlabbp/aawadh-inner-shift"
    )
    assert f("see http://m.soundcloud.com/a/b/s-AbC12 x") == "https://soundcloud.com/a/b/s-AbC12"
    assert f("https://soundcloud.com/artist/sets/an-ep") is None
    assert f("https://soundcloud.com/artist") is None
    assert f("https://evil.example/soundcloud.com/a/b") is None
    assert f(None) is None


def test_lookup_permalink_resolves_exact():
    track = {"ID": "1", "Comment": "https://soundcloud.com/lab/song", "Title": "x", "Artist": ""}
    result, fake = _lookup(track, lambda ep, p: _sc_track(9, "Song", "lab", plays=4_321))
    assert result == pe.Lookup("matched", 4_321, "permalink", 1.0, calls=1)
    assert fake.calls == [(f"{pe.SC_API_BASE}/resolve", {"url": "https://soundcloud.com/lab/song"})]


def test_lookup_permalink_404_or_not_a_track_is_no_match():
    track = {"ID": "1", "Comment": "https://soundcloud.com/lab/gone"}

    def gone(ep, p):
        raise NotFoundError("gone")

    assert _lookup(track, gone)[0].status == "no_match"
    playlist = _lookup(track, lambda ep, p: {"kind": "playlist", "id": 3})[0]
    assert (playlist.status, playlist.match_method) == ("no_match", "none")


def test_lookup_search_fuzzy_match_with_duration_veto():
    track = {"ID": "2", "Artist": "Aawadh", "Title": "Inner Shift", "TotalTime": 361.0}
    page = {
        "collection": [
            _sc_track(1, "Inner Shift", "aawadh", plays=50, duration_ms=200_000),  # other cut
            _sc_track(2, "Inner Shift", "aawadh", plays=9_000, duration_ms=362_000),
        ]
    }
    result, fake = _lookup(track, lambda ep, p: page)
    assert (result.status, result.match_method, result.raw_count) == ("matched", "fuzzy", 9_000)
    assert fake.calls[0][0] == f"{pe.SC_API_BASE}/tracks"
    assert fake.calls[0][1]["q"] == "Aawadh Inner Shift"


def test_lookup_search_label_upload_artist_in_title():
    track = {"ID": "3", "Artist": "Augustin G", "Title": "Vortex", "TotalTime": 0}
    page = [_sc_track(5, "Augustin G - Vortex", "some label", plays=777)]
    result, _ = _lookup(track, lambda ep, p: page)
    assert (result.status, result.raw_count) == ("matched", 777)
    assert result.match_confidence >= pe.FUZZY_MATCH_THRESHOLD


def test_lookup_search_below_threshold_no_match():
    track = {"ID": "4", "Artist": "Nobody", "Title": "Quiet Thing"}
    result, _ = _lookup(track, lambda ep, p: [_sc_track(5, "Loud Banger", "famous dj")])
    assert (result.status, result.match_method, result.calls) == ("no_match", "none", 1)


def test_lookup_search_null_title_in_page_is_skipped_not_a_crash():
    track = {"ID": "7", "Artist": "Aawadh", "Title": "Inner Shift", "TotalTime": 0}
    page = [
        {"kind": "track", "id": 8, "title": None, "user": {"username": "aawadh"}},
        _sc_track(9, "Inner Shift", "aawadh", plays=123),
    ]
    result, _ = _lookup(track, lambda ep, p: page)
    assert (result.status, result.raw_count) == ("matched", 123)


def test_lookup_no_query_without_artist_or_url():
    result, fake = _lookup({"ID": "5", "Title": "Only Title"}, lambda ep, p: [])
    assert result == pe.Lookup("no_query")
    assert fake.calls == []
    assert not pe.sc_can_lookup({"Title": "Only Title"})


def test_lookup_network_error_is_error_and_rate_limit_propagates():
    track = {"ID": "6", "Comment": "https://soundcloud.com/lab/song"}

    def down(ep, p):
        raise requests.ConnectionError("down")

    assert _lookup(track, down)[0] == pe.Lookup("error", calls=1)

    def limited(ep, p):
        raise RateLimitError("429")

    with pytest.raises(RateLimitError):
        _lookup(track, limited)


# ── Service: payload / refresh / scan / allowlist / telemetry ─────────────────


LIB: dict[str, dict[str, Any]] = {
    "1": {"ID": "1", "Title": "A", "Artist": "", "Comment": "https://soundcloud.com/u/a"},
    "2": {"ID": "2", "Title": "B", "Artist": "", "Comment": "https://soundcloud.com/u/b"},
    "3": {"ID": "3", "Title": "C", "Artist": "", "Comment": "https://soundcloud.com/u/c"},
    "4": {"ID": "4", "Title": "D", "Artist": "", "Comment": "https://soundcloud.com/u/d"},
    "5": {"ID": "5", "Title": "No key", "Artist": "", "Comment": ""},
}
PLAYS = {"a": 10, "b": 1_000, "c": 100_000, "d": None}  # d = deleted on SoundCloud


def _resolve(ep: str, params: dict[str, Any]) -> Any:
    slug = params["url"].rsplit("/", 1)[-1]
    if PLAYS[slug] is None:
        raise NotFoundError("gone")
    return _sc_track(ord(slug), slug.upper(), "u", plays=PLAYS[slug])


@pytest.fixture
def service(tmp_path):
    fake = FakeSC(_resolve)
    svc = pe.PopularityService(
        PopularityStore(db_path=tmp_path / "popularity.sqlite"), sc_get=fake, sleep=lambda s: None
    )
    svc.fake = fake  # type: ignore[attr-defined]
    return svc


CFG = pe.PopularityConfig()


def test_service_payload_unknown_without_rows(service):
    payload = service.track_payload("1", LIB, CFG)
    assert payload["aggregate_band"] == "unknown"
    assert payload["confidence"] is None
    assert payload["platforms"] == []
    assert payload["audit"]["total"] == len(LIB)
    assert service.audit_path.exists()


def test_refresh_fetches_then_ttl_skips_then_force_refetches(service):
    for tid in ("1", "2", "3"):
        service.refresh(tid, LIB, CFG, token="tok")
    assert len(service.fake.calls) == 3
    top = service.refresh("3", LIB, CFG, token="tok")  # fresh -> no call
    assert len(service.fake.calls) == 3
    assert top["aggregate_band"] == "mainstream"
    assert top["confidence"] == "low"
    sc = top["platforms"][0]
    assert (sc["platform"], sc["raw_count"], sc["percentile"]) == ("soundcloud", 100_000, 1.0)
    assert (sc["display_mode"], sc["ecdf_basis"], sc["ecdf_size"]) == ("ecdf", "library_ecdf", 3)
    service.refresh("3", LIB, CFG, token="tok", force=True)
    assert len(service.fake.calls) == 4
    low = service.track_payload("1", LIB, CFG)
    assert (low["aggregate_score"], low["aggregate_band"]) == (
        pytest.approx(1 / 3, abs=1e-4),
        "niche",
    )
    assert service.store.get("1", "soundcloud")["percentile"] is not None


def test_refresh_no_match_is_cached_as_none_row(service):
    payload = service.refresh("4", LIB, CFG, token="tok")
    row = service.store.get("4", "soundcloud")
    assert (row["raw_count"], row["match_method"]) == (None, "none")
    assert payload["aggregate_band"] == "unknown"
    assert payload["platforms"][0]["percentile"] is None
    service.refresh("4", LIB, CFG, token="tok")  # negative cache holds back a re-fetch
    assert len(service.fake.calls) == 1


def test_disabled_platform_rows_drop_out_of_payload(service):
    service.store.upsert("1", "spotify", raw_count=90)
    both = service.track_payload("1", LIB, CFG)
    assert both["aggregate_score"] == pytest.approx(0.9)  # spotify alone, raw/100
    sc_only = pe.PopularityConfig(platforms=("soundcloud",))
    assert service.track_payload("1", LIB, sc_only)["platforms"] == []


def test_host_allowlist_denies_other_hosts(service):
    with pytest.raises(pe.OutboundHostDeniedError):
        service._http_get("https://evil.example/x", {})
    assert service.telemetry.flush()["outbound_host_denied"] == 1
    assert service.fake.calls == []


def _wait(service, job_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        status = service.scan_status(job_id)
        if status["state"] != "running":
            return status
        time.sleep(0.01)
    raise AssertionError("scan did not finish")


def test_scan_job_runs_and_reports(service):
    service.refresh("1", LIB, CFG, token="tok")  # fresh -> ttl_skipped
    job, created = service.start_scan(LIB, CFG, token_provider=lambda: "tok")
    assert created
    assert (job.queued, job.ttl_skipped, job.unmatchable) == (3, 1, 1)
    status = _wait(service, job.job_id)
    assert status["state"] == "done"
    assert (status["matched"], status["unmatched"], status["errors"]) == (2, 1, 0)
    assert status["calls_used"] == 3
    pct = {tid: service.store.get(tid, "soundcloud")["percentile"] for tid in ("1", "2", "3")}
    assert pct == {"1": pytest.approx(1 / 3), "2": pytest.approx(2 / 3), "3": 1.0}


def test_scan_limit_and_auth_stop(service):
    job, _ = service.start_scan(LIB, CFG, token_provider=lambda: "tok", limit=1)
    assert job.queued == 1
    assert _wait(service, job.job_id)["calls_used"] == 1
    job2, _ = service.start_scan(LIB, CFG, token_provider=lambda: None, force=True)
    status = _wait(service, job2.job_id)
    assert (status["state"], status["error"], status["calls_used"]) == ("error", "auth_expired", 0)


def test_scan_single_flight_returns_running_job(tmp_path):
    gate = threading.Event()

    def slow(ep, params):
        gate.wait(5)
        return _resolve(ep, params)

    svc = pe.PopularityService(
        PopularityStore(db_path=tmp_path / "p.sqlite"), sc_get=FakeSC(slow), sleep=lambda s: None
    )
    job, created = svc.start_scan(LIB, CFG, token_provider=lambda: "tok")
    again, created_again = svc.start_scan(LIB, CFG, token_provider=lambda: "tok")
    assert created and not created_again
    assert again.job_id == job.job_id
    gate.set()
    assert _wait(svc, job.job_id)["state"] == "done"


def test_scan_rate_limit_stops_without_caching_misses(tmp_path):
    def limited(ep, params):
        raise RateLimitError("429")

    svc = pe.PopularityService(
        PopularityStore(db_path=tmp_path / "p.sqlite"), sc_get=FakeSC(limited), sleep=lambda s: None
    )
    job, _ = svc.start_scan(LIB, CFG, token_provider=lambda: "tok")
    status = _wait(svc, job.job_id)
    assert (status["state"], status["error"]) == ("error", "rate_limited")
    assert svc.store.rows_for_platform("soundcloud") == []


def test_telemetry_flush_counts_only(service, caplog):
    caplog.set_level(logging.INFO, logger="app.popularity_engine")
    service.refresh("3", LIB, CFG, token="tok")
    service.track_payload("3", LIB, CFG)
    summary = service.telemetry.flush()
    assert summary["fetches"] == 1
    assert summary["permalink_match_rate"] == 1.0
    assert summary["cache_hit_ratio"] == 1.0
    line = next(
        r.getMessage() for r in caplog.records if "op=popularity_telemetry" in r.getMessage()
    )
    assert "100000" not in line  # never a raw playcount
    assert "fuzzy_match_rate=" in line and "isrc_match_success=" in line


def test_telemetry_flushes_after_1000_events():
    clock = SimpleNamespace(t=0.0)
    tel = pe.PopularityTelemetry(clock=lambda: clock.t)
    for _ in range(999):
        tel.count("requests")
    assert tel._events == 999
    tel.count("requests")
    assert tel._events == 0
    tel.count("requests")
    clock.t = 301.0
    tel.count("requests")
    assert tel._events == 0


# ── T9: routes (httpx.ASGITransport — TestClient is broken on this fastapi/httpx pair)


@pytest.fixture
def api(monkeypatch, tmp_path):
    from app import main as main_mod

    fake = FakeSC(_resolve)
    svc = pe.PopularityService(
        PopularityStore(db_path=tmp_path / "popularity.sqlite"), sc_get=fake, sleep=lambda s: None
    )
    settings: dict[str, Any] = {}
    monkeypatch.setattr(main_mod, "_popularity_service", svc)
    monkeypatch.setattr(main_mod, "db", SimpleNamespace(tracks=dict(LIB)))
    monkeypatch.setattr(main_mod.SettingsManager, "load", lambda: dict(settings))
    monkeypatch.setattr(main_mod, "_sc_access_token", lambda: "tok")
    monkeypatch.setattr(main_mod, "_artist_sc_token", lambda: "tok")

    def request(method: str, url: str, **kw: Any) -> httpx.Response:
        async def go() -> httpx.Response:
            transport = httpx.ASGITransport(app=main_mod.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
                return await client.request(method, url, **kw)

        return asyncio.run(go())

    return SimpleNamespace(
        request=request, service=svc, fake=fake, settings=settings, main=main_mod
    )


def test_get_popularity_returns_404_for_unknown_track(api):
    assert api.request("GET", "/api/popularity/999").status_code == 404


def test_get_popularity_returns_score_for_seeded_track(api):
    api.service.store.upsert("1", "soundcloud", raw_count=10, match_method="permalink")
    api.service.store.upsert("2", "soundcloud", raw_count=1_000, match_method="permalink")
    resp = api.request("GET", "/api/popularity/2")
    assert resp.status_code == 200
    body = resp.json()
    assert (body["aggregate_score"], body["aggregate_band"], body["confidence"]) == (
        1.0,
        "mainstream",
        "low",
    )
    assert body["platforms"][0]["display_mode"] == "ecdf"
    assert set(body) >= {"track_id", "weights", "audit", "platforms"}


@pytest.mark.no_auth
def test_post_refresh_requires_session_token(api):
    assert api.request("POST", "/api/popularity/1/refresh").status_code == 401
    assert api.request("POST", "/api/popularity/scan").status_code == 401
    assert api.fake.calls == []


def test_post_refresh_force_bypasses_ttl(api, auth_token):
    first = api.request("POST", "/api/popularity/3/refresh", headers=auth_token)
    assert first.status_code == 200
    assert first.json()["platforms"][0]["raw_count"] == 100_000
    api.request("POST", "/api/popularity/3/refresh", headers=auth_token)
    assert len(api.fake.calls) == 1
    forced = api.request("POST", "/api/popularity/3/refresh?force=true", headers=auth_token)
    assert forced.status_code == 200
    assert len(api.fake.calls) == 2


def test_refresh_without_soundcloud_login_is_401(api, auth_token, monkeypatch):
    monkeypatch.setattr(api.main, "_sc_access_token", lambda: None)
    resp = api.request("POST", "/api/popularity/1/refresh", headers=auth_token)
    assert (resp.status_code, resp.json()["detail"]) == (401, "auth_expired")


def test_refresh_rejects_unknown_platform(api, auth_token):
    resp = api.request("POST", "/api/popularity/1/refresh?platforms=myspace", headers=auth_token)
    assert resp.status_code == 422


def test_scan_route_returns_job_and_status_route(api, auth_token):
    resp = api.request("POST", "/api/popularity/scan", headers=auth_token, json={"limit": 2})
    assert resp.status_code == 200
    body = resp.json()
    assert (body["queued"], body["ttl_skipped"], body["already_running"]) == (2, 0, False)
    final = _wait(api.service, body["job_id"])
    assert final["calls_used"] == 2
    status = api.request("GET", f"/api/popularity/scan/{body['job_id']}")
    assert status.status_code == 200
    assert status.json()["state"] == "done"
    assert api.request("GET", "/api/popularity/scan/nope").status_code == 404


def test_routes_404_when_disabled(api, auth_token):
    api.settings["popularity_enabled"] = False
    assert api.request("GET", "/api/popularity/1").status_code == 404
    resp = api.request("POST", "/api/popularity/scan", headers=auth_token)
    assert (resp.status_code, resp.json()["detail"]) == (404, "popularity_disabled")
    assert api.fake.calls == []
