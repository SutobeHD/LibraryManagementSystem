"""Extended finder: scoring, library index, store, SoundCloud run and routes. No network."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import requests

from app import soundcloud_api as sc
from app import soundcloud_auth as sc_auth
from app.database import RekordboxXMLDB, db
from app.extended_finder import finder, scoring, store, titles
from app.extended_finder.library import LibraryIndex
from app.external_track_match import Candidate


def _track(
    tid: str, title: str, artist: str, length: float | None, bpm: float = 140
) -> dict[str, Any]:
    return {"ID": tid, "Title": title, "Artist": artist, "TotalTime": length, "BPM": bpm}


def _sc(sc_id: str, title: str, uploader: str, length: float) -> dict[str, Any]:
    return {
        "sc_id": sc_id,
        "title": title,
        "uploader_name": uploader,
        "duration_ms": int(length * 1000),
        "permalink_url": f"https://soundcloud.com/x/{sc_id}",
    }


def _score(
    title: str,
    artist: str,
    length: float | None,
    *,
    mine: tuple[str, str, float | None] = ("Song", "Nova", 200.0),
    source: str = "library",
) -> scoring.Score:
    own = _track("1", mine[0], mine[1], mine[2])
    return scoring.score_candidate(Candidate(source, "2", title, artist, length), own)


# --- scoring ------------------------------------------------------------------


@pytest.mark.parametrize(
    "title",
    [
        "Song (Extended Mix)",
        "Song [Extended Version]",
        "Song - Extended Mix",
        "Song Extended Mix",
        "Song (Long Version)",
        'Song (12" Mix)',
        "Song (Club Mix)",
        "Nova - Song (Extended Mix)",
        "Song (Extended Mix) [Free DL]",
        "Song (feat. Mira) (Extended Mix)",
        "Song feat. Mira (Extended Mix)",
        "Premiere: Nova - Song (Extended Mix)",
        "Song (Extended Mix) FREE DOWNLOAD",
        "Song (Extended Mix) FREE DL",
        "Song (Extended Mix) *Free DL*",
        "Song (Extended Mix) - OUT NOW",
        "Song (Extended Mix) OUT NOW!",
        "Song Extended Mix FREE DL",
        "Song (Extended Mix - Free Download)",
        "Song (Official Extended Mix)",
        "Song (Extended Mix - Out Now on Kobalt Records)",
        "Song (Extended Mix 2024)",
        "Song (Extended Mix) [NVR012]",
    ],
)
def test_extended_of_a_radio_edit_is_high(title: str) -> None:
    hit = _score(title, "Nova", 380.0, mine=("Song (Radio Edit)", "Nova", 200.0))
    assert hit.band == "high"
    assert hit.gain_s == 180.0
    assert "3:00 longer" in hit.reason and "named as a long version" in hit.reason


def test_longer_file_without_a_version_name_is_medium() -> None:
    assert _score("Song", "Nova", 380.0).band == "medium"


def test_original_mix_counts_less_than_extended() -> None:
    assert _score("Song (Original Mix)", "Nova", 380.0).score < 1.0


@pytest.mark.parametrize(
    ("title", "part"),
    [
        ("Song (Kobalt Remix)", "someone else"),
        ("Song (Kobalt Extended Remix)", "someone else"),
        ("Song (Trance Edit)", "someone else"),
        ("Song (Extended Remix)", "someone else"),
        ("Song - Kobalt Remix", "someone else"),
        ("Song (Live)", "live"),
        ("Song (Live at Arena)", "live"),
        ("Song (Live Version)", "live"),
        ("Song (Live FREE DL)", "live"),
        ("Song [Live - Free Download]", "live"),
        ("Song - Live FREE DL", "live"),
        ("Song (Official Live Video)", "live"),
        ("Song (Live Premiere)", "live"),
        ("Song (Live @ Nordhalle Free DL)", "live"),
        ("Song (Kobalt Live Free DL)", "live"),
        ("Song (Live - Out Now)", "live"),
        ("Song (Sped Up)", "sped up"),
        ("Song (slowed + reverb)", "sped up"),
        ("Song (Nightcore)", "sped up"),
        ("Song (Extended Instrumental Mix)", "instrumental"),
        ("Song (Kobalt Remix Free Download)", "someone else"),
        ("Song [Kobalt Remix FREE DL]", "someone else"),
        ("Song - Kobalt Remix FREE DL", "someone else"),
        ("Song (Kobalt Remix free download link)", "someone else"),
        ("Song (Official Kobalt Remix)", "someone else"),
        ("Song (Out Now on Nova - Kobalt Remix)", "someone else"),
        ("Song (Premiere: Kobalt Remix)", "someone else"),
        ("Song (Remix 2024)", "someone else"),
        ("Song (Bootleg 2024)", "someone else"),
        ("Song (VIP 2024)", "vip"),
        ("Song (Instrumental 2020)", "instrumental"),
        ("Song (Dub 99)", "dub"),
        ("Song (Radio Edit)", "short version"),
        ("Another Song Entirely", "Another song"),
    ],
)
def test_other_versions_are_no_hit(title: str, part: str) -> None:
    hit = _score(title, "Nova", 380.0)
    assert hit.band is None
    assert part in hit.reason


@pytest.mark.parametrize(
    "own",
    [
        "Song (Kobalt Remix - Free DL)",
        "Song (Remix 2024)",
        "Song (Official Dub)",
        "Song (Live FREE DL)",
        "Song (Official Live Video)",
    ],
)
def test_the_original_is_no_hit_for_a_remix(own: str) -> None:
    assert _score("Song (Extended Mix)", "Nova", 380.0, mine=(own, "Nova", 200.0)).band is None


@pytest.mark.parametrize("title", ["Song [Free DL]", "Song (Official Video)", "Song (Mix 2024)"])
def test_noise_alone_is_the_same_song(title: str) -> None:
    assert _score(title, "Nova", 380.0).band == "medium"


def test_live_in_the_song_name_is_no_live_version() -> None:
    mine = ("Live Forever", "Nova", 200.0)
    for title in ("Live Forever (Official Video)", "Nova - Live Forever [Free DL]"):
        assert _score(title, "Nova", 380.0, mine=mine).band == "medium"


@pytest.mark.parametrize("word", ["Remix", "Live", "Dub", "VIP", "Cover", "Kobalt Edit"])
def test_version_word_without_brackets_on_a_long_title(word: str) -> None:
    long_title = "Never Gonna Leave You Alone Tonight"
    mine = (long_title, "Nova", 200.0)
    assert _score(f"{long_title} {word}", "Nova", 380.0, mine=mine).band is None
    assert (
        _score(long_title, "Nova", 380.0, mine=(f"{long_title} {word}", "Nova", 200.0)).band is None
    )
    assert _score("Never Gonna Leave You Alone Tonigth", "Nova", 380.0, mine=mine).band == "medium"


def test_remixes_of_two_years_differ_and_a_year_is_no_maker() -> None:
    mine = ("Song (Remix 2023)", "Nova", 200.0)
    assert _score("Song (Extended Remix 2024)", "Nova", 380.0, mine=mine).band is None
    assert _score("Song (Extended Remix 2023)", "Nova", 380.0, mine=mine).band == "medium"


def test_same_remix_longer_is_a_hit() -> None:
    mine = ("Song (Kobalt Remix)", "Nova", 200.0)
    assert _score("Song (Kobalt Extended Remix)", "Nova", 380.0, mine=mine).band == "high"
    assert _score("Song (Extended Mix)", "Nova", 380.0, mine=mine).band is None


def test_edit_without_a_maker_is_never_high() -> None:
    hit = _score(
        "Song (Extended Trance Edit)", "Nova", 380.0, mine=("Song (Trance Edit)", "Nova", 200.0)
    )
    assert hit.band == "medium"


@pytest.mark.parametrize(
    ("mine", "theirs"),
    [
        (("Für Dich", "Jörg Müller", 200.0), ("Fuer Dich (Extended Mix)", "Joerg Mueller")),
        (("Straße", "Måne", 200.0), ("Strasse (Extended Mix)", "Mane")),
        (("Déjà Vu", "Røst", 200.0), ("Deja Vu (Extended Mix)", "Rost")),
        (("You & Me", "A & B", 200.0), ("You and Me (Extended Mix)", "A, B")),
    ],
)
def test_umlauts_and_accents(mine: tuple[str, str, float], theirs: tuple[str, str]) -> None:
    assert _score(theirs[0], theirs[1], 380.0, mine=mine).band == "high"


def test_other_artist_with_the_same_title_is_no_hit() -> None:
    assert _score("Song (Extended Mix)", "Kobalt", 380.0).band is None


def test_unknown_artist_is_low_at_best_without_a_name() -> None:
    assert _score("Song", "", 380.0).band == "low"
    assert _score("Unknown", "", 380.0, mine=("Unknown", "Nova", 200.0)).band is None


@pytest.mark.parametrize(
    ("path", "band"),
    [
        ("C:\\\\Music\\\\Nova - Song.aiff", "medium"),
        ("/music/Song - Nova; Mira.flac", "medium"),
        ("/music/Kobalt - Song.aiff", None),
        ("/music/Song.aiff", "low"),
        ("/music/Nova - Other.aiff", "low"),
        ("", "low"),
    ],
)
def test_file_name_stands_in_for_a_missing_artist_tag(path: str, band: str | None) -> None:
    tracks = [_track("1", "Song", "Nova", 200.0), {**_track("2", "Song", "", 380.0), "path": path}]
    hits = LibraryIndex(tracks).longer_versions(tracks[0])
    assert [h.score.band for h in hits] == ([band] if band else [])


def test_glued_artist_names_agree() -> None:
    mine = ("Song", "Funk Nova Mira Kobalt", 200.0)
    assert _score("Song", "Mira Kobalt, Funk Nova", 380.0, mine=mine).band == "medium"
    assert _score("Song", "Mira", 380.0, mine=mine).band is None
    assert not titles.names_agree({"torvald k"}, {"belamond e"}), "same length is not the same name"


def test_artist_inside_the_title_is_recognised() -> None:
    assert _score("Nova Song", "", 380.0).band == "medium"


@pytest.mark.parametrize("length", [None, 0.0, float("nan")])
def test_missing_length(length: float | None) -> None:
    assert _score("Song", "Nova", length).band is None
    named = _score("Song (Extended Mix)", "Nova", length)
    assert named.band == "medium" and "length unknown" in named.reason
    assert _score("Song (Extended Mix)", "Nova", 380.0, mine=("Song", "Nova", length)).band


@pytest.mark.parametrize("length", [200.0, 215.0, 150.0, 1300.0])
def test_not_longer_or_a_set(length: float) -> None:
    assert _score("Song (Extended Mix)", "Nova", length).band is None


@pytest.mark.parametrize(
    ("own", "other"),
    [
        ("Chapter Number 1", "Chapter Number 2"),
        ("Theme (Part 10)", "Theme (Part 11)"),
        ("Theme (Vol 10)", "Theme (Vol 11) (Extended Mix)"),
        ("Theme (Vol. 10)", "Theme [Vol. 11]"),
        ("Theme - Pt.10", "Theme - Pt.11"),
        ("Theme", "Theme (Part 10)"),
        ("Nova - Studio 54", "Nova - Area 51"),
        ("Get Out Now", "Get (Extended Mix)"),
    ],
)
def test_other_numbers_are_another_song(own: str, other: str) -> None:
    assert _score(other, "Nova", 380.0, mine=(own, "Nova", 200.0)).band is None


def test_the_same_number_is_the_same_song() -> None:
    for own in ("Theme (Part 10)", "Nova - Studio 54"):
        hit = _score(f"{own} (Extended Mix)", "Nova", 380.0, mine=(own, "Nova", 200.0))
        assert hit.band == "high"


#: Notes behind the title, without brackets.
TAILS = [
    "FREE DL",
    "*Free Download*",
    "*OUT NOW*",
    "Official Video",
    "Premiere",
    "Live",
    "Live FREE DL",
    "Official Live Video",
    "sped up",
]


@pytest.mark.parametrize("tail", TAILS)
def test_a_shared_note_does_not_make_two_songs_one(tail: str) -> None:
    own = (f"Nova - Song {tail}", "Nova", 200.0)
    other = _score(f"Nova - Other Tune (Extended Mix) {tail}", "Nova", 380.0, mine=own)
    assert other.band is None, other
    same = _score(f"Nova - Song (Extended Mix) {tail}", "Nova", 380.0, mine=own)
    assert same.band == "high", same


@pytest.mark.parametrize("tail", ["FREE DL", "*Free Download*", "Official Video"])
def test_release_noise_keeps_two_songs_apart_without_an_artist_tag(tail: str) -> None:
    own = (f"Nova - Song {tail}", "", 200.0)
    assert _score(f"Nova - Other Tune (Extended Mix) {tail}", "", 380.0, mine=own).band is None


@pytest.mark.parametrize(
    ("title", "band"),
    [
        ("Nova - Song (Extended Mix) FREE DL", "high"),
        ("Nova - Song (Extended Mix) *Free Download*", "high"),
        ("Nova - Song (Extended Mix) Official Audio", "high"),
        ("Nova - Song Extended Mix", "high"),
        ("Nova - Song Extended Mix FREE DL", "high"),
        ("Nova - Song - Extended Mix FREE DL", "high"),
        ("Nova - Song FREE DL", "medium"),
        ("Nova - Song Official Video", "medium"),
        ("Nova - Song Live FREE DL", None),
        ("Nova - Song Kobalt Remix FREE DL", None),
        ("Nova - Other Tune Extended Mix", None),
    ],
)
def test_song_behind_the_artist_name_is_found(title: str, band: str | None) -> None:
    assert _score(title, "Nova", 380.0).band == band


@pytest.mark.parametrize(
    ("own", "other"),
    [
        ("Studio 54 FREE DL", "Area 51 FREE DL"),
        ("1999", "2001"),
        ("With You", "With Me"),
    ],
)
def test_song_names_that_look_like_a_note(own: str, other: str) -> None:
    mine = (f"Nova - {own}", "Nova", 200.0)
    assert _score(f"Nova - {other}", "Nova", 380.0, mine=mine).band is None
    assert _score(f"Nova - {own}", "Nova", 380.0, mine=mine).band == "medium"


def test_version_note_in_the_artist_field() -> None:
    assert _score("Song", "Nova, Extended Mix", 380.0).band == "high"
    assert _score("Song", "Nova, Kobalt Rework", 380.0).band is None
    assert _score("Song", "Nova, Kobalt Rework FREE DL", 380.0).band is None


def test_upload_by_someone_else_is_not_high() -> None:
    own = _score("Nova - Song (Extended Mix)", "Nova", 380.0, source="soundcloud")
    other = _score("Nova - Song (Extended Mix)", "MusicFan99", 380.0, source="soundcloud")
    assert (own.band, other.band) == ("high", "medium")


def test_odd_tags_never_raise() -> None:
    for text in ("", "()", " - ", "((", "- - -", "\u0000", "(Remix)", "Premiere:"):
        titles.parse(text, text)
        _score(text, text, 1.0, mine=(text, text, 1.0))


def test_weights_file(tmp_path: Path) -> None:
    path = tmp_path / "w.json"
    assert scoring.load_weights(path) == scoring.DEFAULT_WEIGHTS
    assert scoring.DEFAULT_WEIGHTS.calibrated is False
    path.write_text(json.dumps({"artist": 0.5, "calibrated": True}), encoding="utf-8")
    assert scoring.load_weights(path).artist == 0.5
    for bad in ("{", "[]", '{"nope": 1}', '{"artist": "x"}', '{"band_low": 0.9}', '{"title": NaN}'):
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(scoring.WeightsError):
            scoring.load_weights(path)


# --- library index ------------------------------------------------------------

LIBRARY = [
    _track("1", "Song", "Nova", 200.0),
    _track("2", "Song (Extended Mix)", "Nova", 380.0),
    _track("3", "Song (Extended Mix)", "Nova", 381.0),
    _track("4", "Song (Kobalt Remix)", "Nova", 400.0),
    _track("5", "Lonely", "Mira", 180.0),
    _track("6", "Song (Live)", "Nova", 500.0),
]


def test_library_hit_with_copies_collapsed() -> None:
    hits = LibraryIndex(LIBRARY).longer_versions(LIBRARY[0])
    assert [(h.candidate.source_id, h.copies) for h in hits] == [("3", 1)]
    assert LibraryIndex(LIBRARY).longer_versions(LIBRARY[1]) == []


def test_owned_needs_the_same_length() -> None:
    index = LibraryIndex(LIBRARY)
    hit = Candidate("soundcloud", "9", "Nova - Song (Extended Mix)", "Fan", 379.0)
    assert index.owned(hit) == "2"
    assert index.owned(Candidate("soundcloud", "9", hit.title, "Fan", 300.0)) is None


# --- SoundCloud run -----------------------------------------------------------


@pytest.fixture
def cloud(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[dict[str, Any]]:
    """Own store, a fake login and a fake search that records every query."""
    monkeypatch.setenv(store.ENV_DB_PATH, str(tmp_path / "s.db"))
    monkeypatch.setattr(finder, "CALL_PAUSE_S", 0.0)
    monkeypatch.setattr(finder, "scanner", finder.Scanner())
    state: dict[str, Any] = {"token": "t", "queries": [], "answer": []}

    def search(query: str, token: str, *, max_items: int, budget: sc.CallBudget) -> list[dict]:
        assert token == "t"
        budget.try_spend()
        state["queries"].append(query)
        answer = state["answer"]
        if callable(answer):
            answer = answer(query)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(sc, "search_tracks", search)
    monkeypatch.setattr(sc_auth, "get_access_token", lambda **_: state["token"])
    monkeypatch.setattr(
        sc_auth, "token_status", lambda: {"authenticated": state["token"] is not None}
    )
    yield state
    finder.scanner.stop()
    finder.scanner.wait()
    store.close()


def _scan(tracks: list[dict[str, Any]] = LIBRARY, **kwargs: Any) -> dict[str, Any]:
    finder.scanner.start(tracks, **kwargs)
    finder.scanner.wait()
    job = finder.scanner.job()
    assert job is not None
    return job


def _hits(track_id: str, **kwargs: Any) -> list[dict[str, Any]]:
    return finder.overview(LIBRARY, track_id=track_id, **kwargs)[0]["hits"]


def test_whole_library_run_asks_only_for_short_tracks_without_a_long_one(cloud: dict) -> None:
    job = _scan()
    assert cloud["queries"] == ["mira lonely"]
    assert (job["state"], job["total"], job["calls"], job["soundcloud"]) == ("done", 1, 1, "ok")


def test_hit_is_stored_with_source_length_and_reason(cloud: dict) -> None:
    cloud["answer"] = [
        _sc("70", "Lonely (Extended Mix)", "Mira", 330.0),
        _sc("71", "Lonely (Kobalt Remix)", "Kobalt", 330.0),
        _sc("72", "Lonely (sped up)", "Mira", 330.0),
        _sc("73", "Lonely", "Mira", 180.0),
    ]
    assert _scan()["found_tracks"] == 1
    (hit,) = _hits("5")
    assert (hit["source"], hit["source_id"], hit["band"]) == ("soundcloud", "70", "high")
    assert hit["longer_by_s"] == 150.0 and "2:30 longer" in hit["reason"]
    assert hit["url"] == "https://soundcloud.com/x/70" and hit["in_library_id"] is None


def test_library_hits_come_first_and_owned_uploads_are_not_repeated(cloud: dict) -> None:
    cloud["answer"] = [
        _sc("80", "Song (Extended Mix)", "Nova", 380.0),
        _sc("81", "Song (Extended Mix)", "Nova", 450.0),
    ]
    _scan(track_ids=["1"])
    assert [(h["source"], h["source_id"]) for h in _hits("1")] == [
        ("library", "3"),
        ("soundcloud", "81"),
    ]


def test_answers_are_cached_also_empty_ones(cloud: dict) -> None:
    _scan()
    assert _scan()["cached"] == 1
    assert len(cloud["queries"]) == 1
    _scan(force=True)
    assert len(cloud["queries"]) == 2


def test_cache_ends_and_a_new_title_is_searched_again(
    cloud: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scan()
    _scan([_track("5", "Lonely Night", "Mira", 180.0)])
    assert cloud["queries"] == ["mira lonely", "mira lonely night"]
    later = store._now() + store.TTL_EMPTY
    monkeypatch.setattr(store, "_now", lambda: later)
    _scan([_track("5", "Lonely Night", "Mira", 180.0)])
    assert len(cloud["queries"]) == 3


def test_retagged_track_loses_its_old_hits(cloud: dict) -> None:
    cloud["answer"] = [_sc("70", "Lonely (Extended Mix)", "Mira", 330.0)]
    _scan()
    renamed = [_track("5", "Something Else", "Mira", 180.0)]
    assert finder.overview(renamed) == []


SHORT = [_track(str(i), f"Tune {word}", "Mira", 180.0) for i, word in enumerate("abcdef")]


@pytest.mark.parametrize(
    ("answer", "state", "calls"),
    [
        (sc.AuthExpiredError("x"), "login_expired", 1),
        (sc.RateLimitError("x"), "rate_limited", 1),
        (requests.ConnectionError("x"), "unreachable", finder.MAX_FAILURES),
    ],
)
def test_soundcloud_trouble_ends_only_its_part(
    cloud: dict, answer: Exception, state: str, calls: int
) -> None:
    cloud["answer"] = answer
    job = _scan(SHORT)
    assert (job["state"], job["soundcloud"], job["done"]) == ("done", state, len(SHORT))
    assert len(cloud["queries"]) == calls and job["note"]
    assert store.fresh_searches("soundcloud") == {}, "a failed search is no empty answer"


def test_one_failed_search_does_not_stop_the_run(cloud: dict) -> None:
    cloud["answer"] = lambda q: requests.Timeout("x") if q.endswith(" b") else []
    job = _scan(SHORT)
    assert (job["failed"], job["calls"], job["soundcloud"]) == (1, len(SHORT), "ok")


def test_call_limit_and_going_on(cloud: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(finder, "MAX_CALLS", 4)
    first = _scan(SHORT)
    assert (first["calls"], first["not_searched"], first["soundcloud"]) == (4, 2, "call_limit")
    second = _scan(SHORT)
    assert (second["calls"], second["cached"], second["soundcloud"]) == (2, 4, "ok")


def test_not_logged_in_gives_library_hits_and_a_note(cloud: dict) -> None:
    cloud["token"] = None
    job = _scan(track_ids=["1"])
    assert cloud["queries"] == []
    assert job["soundcloud"] == "not_logged_in" and "Only your own library" in job["note"]
    assert [h["source"] for h in _hits("1")] == ["library"]
    assert finder.soundcloud_state()["state"] == "not_logged_in"


def test_foreign_links_are_dropped() -> None:
    for url in (
        "http://soundcloud.com/a",
        "https://soundcloud.com.evil.io/a",
        "javascript:x",
        None,
    ):
        assert finder.soundcloud_candidate({"sc_id": 1, "permalink_url": url}).url == ""


def test_store_from_a_newer_app_is_left_alone(cloud: dict) -> None:
    store.decisions()
    store._run([("UPDATE schema_meta SET version = ?", (store.SCHEMA_VERSION + 1,))])
    store.close()
    with pytest.raises(store.StoreError):
        store.decisions()


# --- routes -------------------------------------------------------------------


def _call(method: str, url: str, headers: dict[str, str] | None = None, **kwargs: Any) -> Any:
    from app.main import app

    async def go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            return await client.request(method, url, headers=headers, **kwargs)

    return asyncio.run(go())


@pytest.fixture
def library(monkeypatch: pytest.MonkeyPatch, cloud: dict) -> dict[str, Any]:
    monkeypatch.setattr(type(db), "tracks", {t["ID"]: t for t in LIBRARY}, raising=False)
    return cloud


@pytest.mark.parametrize("name", ["scan", "stop", "dismiss", "accept"])
def test_changing_routes_need_the_session(library: dict, name: str) -> None:
    body = {"track_id": "1", "source": "library", "source_id": "2"}
    assert _call("POST", f"/api/extended/{name}", json=body).status_code == 401
    assert store.decisions() == {} and library["queries"] == []


def test_list_scan_and_job(library: dict, auth_token: dict[str, str]) -> None:
    library["answer"] = [_sc("70", "Lonely (Extended Mix)", "Mira", 330.0)]
    before = _call("GET", "/api/extended/candidates", auth_token).json()
    assert [i["track"]["id"] for i in before["items"]] == ["1"]
    assert before["calibrated"] is False and library["queries"] == []

    started = _call("POST", "/api/extended/scan", auth_token, json={}).json()
    finder.scanner.wait()
    job = _call("GET", f"/api/extended/jobs/{started['job_id']}", auth_token).json()
    assert (job["state"], job["found_tracks"], job["counts"]) == ("done", 1, {"high": 1})
    after = _call("GET", "/api/extended/candidates?band=high&limit=1&offset=1", auth_token).json()
    assert after["total"] == 2 and after["items"][0]["track"]["id"] == "5"


def test_badges_show_the_best_band_without_dismissed_or_low(
    library: dict, auth_token: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    extra = [
        _track("7", "Tide", "Mira", 200.0),
        _track("8", "Tide", "Mira", 380.0),
        _track("9", "Ember", "Mira", 200.0),
        _track("10", "Ember", "", 380.0),
    ]
    monkeypatch.setattr(type(db), "tracks", {t["ID"]: t for t in [*LIBRARY, *extra]}, raising=False)

    def read() -> Any:
        return _call("GET", "/api/extended/badges", auth_token).json()["badges"]

    ember = finder.overview(list(db.tracks.values()), track_id="9")[0]["hits"]
    assert [hit["band"] for hit in ember] == ["low"]
    assert read() == {"1": "high", "7": "medium"}
    body = {"track_id": "7", "source": "library", "source_id": "8"}
    _call("POST", "/api/extended/dismiss", auth_token, json=body)
    assert read() == {"1": "high"} and library["queries"] == []

    # A doubtful version the user confirmed counts, until it is taken back.
    body = {"track_id": "9", "source": "library", "source_id": "10"}
    _call("POST", "/api/extended/accept", auth_token, json=body)
    assert read() == {"1": "high", "9": "confirmed"}
    _call("POST", "/api/extended/accept", auth_token, json={**body, "undo": True})
    assert read() == {"1": "high"}


def test_xml_library_is_searched_and_a_removed_version_loses_its_mark(
    cloud: dict, auth_token: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """XML tracks carry `id`, not `ID`."""
    rows = [("1", "Alpha Song", 200), ("2", "Alpha Song (Extended Mix)", 300), ("3", "Tide", 210)]
    tracks = "".join(
        f'<TRACK TrackID="{i}" Name="{name}" Artist="Mira" TotalTime="{length}" '
        f'Location="file://localhost/C:/m/{i}.mp3"/>'
        for i, name, length in rows
    )
    source = tmp_path / "lib.xml"
    source.write_text(
        f'<DJ_PLAYLISTS Version="1.0.0"><COLLECTION Entries="3">{tracks}</COLLECTION>'
        '<PLAYLISTS><NODE Type="0" Name="ROOT" Count="0"/></PLAYLISTS></DJ_PLAYLISTS>',
        encoding="utf-8",
    )
    xml = RekordboxXMLDB()
    assert xml.load_xml(str(source))
    monkeypatch.setattr(type(db), "tracks", xml.tracks, raising=False)

    def get(name: str) -> Any:
        return _call("GET", f"/api/extended/{name}", auth_token).json()

    [item] = get("candidates")["items"]
    assert item["track"]["id"] == "1"
    assert [(h["source_id"], h["band"]) for h in item["hits"]] == [("2", "high")]
    assert get("badges") == {"badges": {"1": "high"}}
    assert get("candidates?track_id=3")["items"][0]["hits"] == []

    body = {"track_id": "1", "source": "library", "source_id": "2"}
    assert _call("POST", "/api/extended/accept", auth_token, json=body).status_code == 200
    assert get("badges") == {"badges": {"1": "confirmed"}}
    scan = _call("POST", "/api/extended/scan", auth_token, json={"track_ids": ["3"]})
    finder.scanner.wait()
    assert scan.status_code == 200 and len(cloud["queries"]) == 1

    del xml.tracks["2"]
    assert get("badges") == {"badges": {}} and get("candidates")["total"] == 0
    assert all("ID" not in t for t in xml.tracks.values())  # the library itself stays as it is


def test_status_is_the_last_job_without_its_id(library: dict, auth_token: dict) -> None:
    assert _call("GET", "/api/extended/status", auth_token).json() == {"job": None}
    started = _call("POST", "/api/extended/scan", auth_token, json={"track_ids": ["5"]}).json()
    finder.scanner.wait()
    job = _call("GET", "/api/extended/status", auth_token).json()["job"]
    assert (job["job_id"], job["state"], job["total"]) == (started["job_id"], "done", 1)


def test_unknown_ids_are_404_and_bad_bodies_422(library: dict, auth_token: dict) -> None:
    body = {"track_id": "99", "source": "library", "source_id": "2"}
    assert _call("POST", "/api/extended/dismiss", auth_token, json=body).status_code == 404
    assert _call("GET", "/api/extended/candidates?track_id=99", auth_token).status_code == 404
    assert _call("GET", "/api/extended/jobs/nope", auth_token).status_code == 404
    scan = {"track_ids": ["1", "99"]}
    assert _call("POST", "/api/extended/scan", auth_token, json=scan).status_code == 404
    body = {"track_id": "1", "source": "youtube", "source_id": "2"}
    assert _call("POST", "/api/extended/accept", auth_token, json=body).status_code == 422


def test_dismiss_survives_a_new_scan_and_can_be_undone(library: dict, auth_token: dict) -> None:
    library["answer"] = [_sc("70", "Lonely (Extended Mix)", "Mira", 330.0)]
    _scan()
    body = {"track_id": "5", "source": "soundcloud", "source_id": "70"}
    assert _call("POST", "/api/extended/dismiss", auth_token, json=body).status_code == 200
    _scan(force=True)
    assert _hits("5") == []
    assert _hits("5", include_dismissed=True)[0]["decision"] == "dismissed"
    _call("POST", "/api/extended/dismiss", auth_token, json={**body, "undo": True})
    assert _hits("5")[0]["decision"] is None


def test_accept_only_marks(
    library: dict, auth_token: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_network(*_: Any, **__: Any) -> None:
        raise AssertionError("accept must not go online")

    monkeypatch.setattr(requests.Session, "request", no_network)
    body = {"track_id": "1", "source": "library", "source_id": "3"}
    answer = _call("POST", "/api/extended/accept", auth_token, json=body)
    assert answer.json()["decision"] == "accepted"
    assert _hits("1")[0]["decision"] == "accepted" and library["queries"] == []


@pytest.mark.parametrize("name", ["accept", "dismiss"])
def test_only_a_current_hit_can_be_decided(library: dict, auth_token: dict, name: str) -> None:
    library["answer"] = [_sc("70", "Lonely (Extended Mix)", "Mira", 330.0)]
    _scan()
    url = f"/api/extended/{name}"
    for tid, source, source_id in [
        ("1", "library", "99"),  # unknown
        ("1", "library", "1"),  # the track itself
        ("1", "library", "4"),  # in the library, but a remix
        ("5", "soundcloud", "71"),  # never found
        ("1", "soundcloud", "70"),  # hit of another track
    ]:
        body = {"track_id": tid, "source": source, "source_id": source_id}
        assert _call("POST", url, auth_token, json=body).status_code == 404, body
        undo = _call("POST", url, auth_token, json={**body, "undo": True})
        assert undo.status_code == 200 and undo.json()["decision"] is None
    assert store.decisions() == {}
    for tid, source, source_id in [
        ("1", "library", "2"),
        ("1", "library", "3"),
        ("5", "soundcloud", "70"),
    ]:
        body = {"track_id": tid, "source": source, "source_id": source_id}
        assert _call("POST", url, auth_token, json=body).status_code == 200, body
    assert len(store.decisions()) == 3


def test_second_scan_is_refused(library: dict, auth_token: dict) -> None:
    import threading

    gate = threading.Event()
    library["answer"] = lambda _q: gate.wait(30) and []
    try:
        assert _call("POST", "/api/extended/scan", auth_token, json={}).status_code == 200
        assert _call("POST", "/api/extended/scan", auth_token, json={}).status_code == 409
    finally:
        gate.set()
