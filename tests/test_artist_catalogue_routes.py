"""Artist-Hub SoundCloud route tests — binding, catalogue, batch download (T-13/T-15).

The contracts under test, all of them things this feature has previously got wrong:

* every **mutation** is behind ``Depends(require_session)`` (threat T3), and a rejected
  call writes no link row.
* an artist with no SoundCloud binding is still catalogued **by name** (owner decision
  2026-09-08 — search needs no URN), and the payload says ``link_missing`` instead of
  pretending to a bound account.
* no token, no cache ⇒ ``not_connected``, with no bucket keys at all. Never an empty
  success, never a fabricated count.
* every one of the three sources (uploads / search / reposts) reports its own status,
  and only ``ok`` entitles anyone to say nothing is missing from what it supplies — with
  the budget skip told apart from the full-ceiling one, because only the first is worth
  retrying.
* a forced ``refresh=true`` records what it measured in ``sync_state``: a complete fetch
  clears the background pass's marker instead of letting it outlive the truncation.
* ``download-missing`` hands back a job id and refuses a second concurrent run with 409.
* the per-run cap (``ARTIST_DOWNLOAD_MAX_TRACKS``) is refused, not silently trimmed.
* the auto-queue path may only pick what the identity layer marked
  ``auto_queue_allowed`` (role ``primary``/``remixer`` at high/medium confidence); a
  review-bucket row has to be named explicitly (threat T11). And no queued download
  inherits ``sc_aggressive_mode`` (ToU guardrail).

**No network, no real credentials, no real library.** ``sc_api.get_user_tracks`` /
``search_tracks_many`` / ``get_user_reposts`` / ``resolve_user`` and
``sc_downloader.download_track`` are replaced per test; an autouse
fixture pins ``soundcloud_auth.get_access_token`` to ``None`` so a test that forgets to opt
in reads "signed out" instead of the developer's real OAuth token. The sidecar is a throwaway file
in a tmp dir and the ``db`` facade is a stub, exactly as in ``tests/test_artist_routes.py``.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import httpx
import pytest

from app import auth, main
from app import soundcloud_api as sc_api
from app.artist_store import catalogue as artist_catalogue
from app.artist_store import identity, registry, schema
from app.artist_store import sync as artist_sync
from app.main import app

ARTIST_URN = "soundcloud:users:4242"
OTHER_URN = "soundcloud:users:9999"
ARTIST_NAME = "Boys Noize"
FAKE_TOKEN = "not-a-real-oauth-token-only-lives-in-this-process"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _request(
    method: str,
    url: str,
    *,
    json: Any = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.request(method, url, json=json, headers=headers)

    return asyncio.run(_go())


def _sc_track(
    number: int,
    title: str,
    *,
    uploader_urn: str = ARTIST_URN,
    uploader_name: str = ARTIST_NAME,
    **over: Any,
) -> dict[str, Any]:
    """One track in the shape ``soundcloud_api.get_user_tracks`` returns."""
    return {
        "sc_id": f"soundcloud:tracks:{number}",
        "title": title,
        "permalink_url": f"https://soundcloud.com/{uploader_name}/{number}",
        "duration_ms": 300_000,
        "uploader_urn": uploader_urn,
        "uploader_name": uploader_name,
        "genre": "techno",
        "tag_list": "",
        "access": "playable",
        "streamable": True,
        "sharing": "public",
        "downloadable": True,
        "created_at": "2026-01-01T00:00:00Z",
        "artwork_url": "",
        **over,
    }


OWN_TRACK = _sc_track(101, "Overdrive")
OWN_TRACK_2 = _sc_track(102, "Kill The Beat")
#: Their own remix of someone else's track — THEIR music, so it is auto-queueable.
THEIR_REMIX = _sc_track(
    201,
    "Someone Else — Track (Boys Noize Remix)",
    uploader_urn=OTHER_URN,
    uploader_name="Someone Else",
)
#: Their track remixed by somebody else — review bucket, never queued for the user.
FOREIGN_REMIX = _sc_track(
    202,
    "Boys Noize - Overdrive (Erol Alkan Remix)",
    uploader_urn=OTHER_URN,
    uploader_name="Some Label",
)
#: Nothing credits this artist — review bucket.
UNCERTAIN_TRACK = _sc_track(203, "Some Other Track", uploader_urn=OTHER_URN, uploader_name="Nobody")
CATALOGUE = [OWN_TRACK, OWN_TRACK_2, THEIR_REMIX, FOREIGN_REMIX, UNCERTAIN_TRACK]

#: What the auto-queue path is allowed to pick out of ``CATALOGUE`` with an empty library.
AUTO_QUEUE_IDS = ["101", "102", "201"]


def _empty_search(*_a: Any, **_kw: Any) -> sc_api.SCSearchResult:
    """Search ran and found nothing new — distinct from search never running."""
    return sc_api.SCSearchResult([], queries_run=(ARTIST_NAME,))


class _LibraryDB:
    """Stand-in for the ``db`` facade: ``loaded``, ``artists`` and ``tracks``."""

    def __init__(self, tracks: dict[str, dict[str, Any]] | None = None, loaded: bool = True):
        self.loaded = loaded
        self.artists = [{"id": "art_0", "name": ARTIST_NAME, "track_count": 3, "Artwork": ""}]
        self.tracks = tracks or {}


_WIPE = (
    "DELETE FROM favourites; DELETE FROM catalogue_cache; DELETE FROM projection; "
    "DELETE FROM sync_state; DELETE FROM links; DELETE FROM aliases; "
    "DELETE FROM collections; "
    "DELETE FROM store_meta WHERE key = 'legacy_sc_links_migrated';"
)


def _close_thread_conn() -> None:
    conn = getattr(schema._local, "conn", None)
    if conn is not None:
        conn.close()
        del schema._local.conn


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module", autouse=True)
def _store_file(tmp_path_factory):
    """One throwaway ``artists.db`` for the module — see ``tests/test_artist_routes.py``."""
    mp = pytest.MonkeyPatch()
    db_file = tmp_path_factory.mktemp("artist_catalogue_routes") / "artists.db"
    mp.setattr(schema, "_db_path", lambda: db_file)
    mp.setattr(schema, "_initialised", False)
    _close_thread_conn()
    schema.init_db()
    yield
    _close_thread_conn()
    mp.undo()


@pytest.fixture(autouse=True)
def _clean_store():
    conn = schema._ensure_schema()
    with schema._write_lock:
        conn.executescript(_WIPE)
        conn.commit()
    registry._legacy_migration_done = False
    main._artist_jobs.clear()
    # Process-wide, so a forced refresh in one test would otherwise sit out the next.
    main._artist_forced_refresh_at.clear()
    yield


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """No library, no keyring, no SoundCloud, no downloader — every escape hatch closed.

    The token getter defaults to ``None`` on purpose: a test that forgets to opt into a
    token must read "signed out", never the developer's real OAuth token — and it is
    patched on ``soundcloud_auth``, the module the routes now go through, so no test can
    reach the real keyring (or trigger a real refresh POST).
    """
    monkeypatch.setattr(main, "db", _LibraryDB())
    monkeypatch.setattr(auth, "paired_token_valid", lambda _token: False)
    monkeypatch.setattr(main.sc_auth, "get_access_token", lambda **_kw: None)
    monkeypatch.setattr(main.keyring, "get_password", lambda _service, _user: None)

    def _no_fetch(*_a: Any, **_kw: Any):
        raise AssertionError("a test made a real SoundCloud call")

    monkeypatch.setattr(main.sc_api, "get_user_tracks", _no_fetch)
    monkeypatch.setattr(main.sc_api, "get_user_reposts", _no_fetch)
    monkeypatch.setattr(main.sc_api, "search_tracks", _no_fetch)
    monkeypatch.setattr(main.sc_api, "search_tracks_many", _no_fetch)
    monkeypatch.setattr(main.sc_api, "resolve_user", _no_fetch)
    monkeypatch.setattr(main.sc_downloader, "download_track", _no_fetch)


@pytest.fixture(autouse=True)
def _own_download_registry(tmp_path, monkeypatch):
    """The catalogue reads the download registry (T-30) — never the developer's own."""
    from app import download_registry

    monkeypatch.setattr(download_registry, "_REGISTRY_DB", tmp_path / "download_registry.db")
    return download_registry


@pytest.fixture
def signed_in(monkeypatch):
    monkeypatch.setattr(main.sc_auth, "get_access_token", lambda **_kw: FAKE_TOKEN)


@pytest.fixture
def collection_id() -> str:
    return schema.create_collection(ARTIST_NAME, schema.KIND_ARTIST)


@pytest.fixture
def linked(collection_id: str) -> str:
    schema.set_link(
        collection_id, registry.PROVIDER_SOUNDCLOUD, ARTIST_URN, "https://soundcloud.com/bnr", 1.0
    )
    return collection_id


@pytest.fixture
def fetched(monkeypatch, linked: str, signed_in, auth_token) -> str:
    """A linked artist whose catalogue is already in the TTL cache."""
    monkeypatch.setattr(
        main.sc_api,
        "get_user_tracks",
        lambda _urn, _token, **_kw: sc_api.SCResultList(list(CATALOGUE)),
    )
    # The route fetches own uploads AND search AND reposts. A fixture that stubbed only
    # the first would make "nothing missing" look true for two sources that were never
    # queried — the exact fabrication this feature keeps shipping.
    monkeypatch.setattr(main.sc_api, "search_tracks_many", _empty_search)
    monkeypatch.setattr(
        main.sc_api, "get_user_reposts", lambda _urn, _token, **_kw: sc_api.SCResultList([])
    )
    res = _request("GET", f"/api/artists/{linked}/catalogue", headers=auth_token)
    assert res.json()["status"] == "ok"
    return linked


@pytest.fixture
def downloads(monkeypatch) -> list[dict[str, Any]]:
    """Record every ``download_track`` call and complete it immediately."""
    calls: list[dict[str, Any]] = []

    def _stub(**kwargs: Any) -> str:
        calls.append(kwargs)
        task_id = f"task-{len(calls)}"
        callback = kwargs.get("on_complete")
        if callback is not None:
            callback(task_id, True, f"C:/music/SoundCloud/{task_id}.wav")
        return task_id

    monkeypatch.setattr(main.sc_downloader, "download_track", _stub)
    return calls


_BUCKET_KEYS = set(artist_catalogue.BUCKET_KEYS)


def _assert_no_buckets(body: dict[str, Any]) -> None:
    """A non-catalogue answer must not carry a bucket key, empty or otherwise."""
    assert _BUCKET_KEYS.isdisjoint(body), f"typed state leaked bucket keys: {sorted(body)}"
    assert body["detail"]


# ---------------------------------------------------------------------------
# Auth — threat T3
# ---------------------------------------------------------------------------

_MUTATIONS = [
    ("POST", "/api/artists/{cid}/link", {"url_or_permalink": "https://soundcloud.com/bnr"}),
    ("DELETE", "/api/artists/{cid}/link", None),
    ("POST", "/api/artists/{cid}/download-missing", {"auto_queue": True}),
    ("POST", "/api/artist/soundcloud", {"artist_name": ARTIST_NAME, "link": "bnr"}),
]

#: GETs that fetch live on the user's OAuth token and write the answer to the sidecar.
#: A read by shape only — gated like a mutation, and pinned here so nobody reopens them.
_SIDE_EFFECTING_READS = [
    ("GET", "/api/artists/{cid}/catalogue", None),
    ("GET", "/api/artists/{cid}/catalogue?refresh=true", None),
    ("GET", "/api/artists/discover", None),
]

_GATED = _MUTATIONS + _SIDE_EFFECTING_READS


@pytest.mark.parametrize(("method", "url", "body"), _GATED)
def test_gated_routes_require_session(method, url, body, collection_id) -> None:
    assert _request(method, url.format(cid=collection_id), json=body).status_code == 401


@pytest.mark.parametrize(("method", "url", "body"), _GATED)
def test_gated_routes_reject_wrong_bearer(method, url, body, collection_id) -> None:
    headers = {"Authorization": "Bearer not-the-session-token"}
    res = _request(method, url.format(cid=collection_id), json=body, headers=headers)
    assert res.status_code == 401


def test_rejected_mutation_writes_no_link(collection_id, auth_token) -> None:
    for method, url, body in _MUTATIONS:
        _request(method, url.format(cid=collection_id), json=body)

    assert schema.get_link(collection_id, registry.PROVIDER_SOUNDCLOUD) is None


def test_catalogue_read_with_a_session_is_served(linked: str, auth_token) -> None:
    res = _request("GET", f"/api/artists/{linked}/catalogue", headers=auth_token)

    assert res.status_code == 200


def test_a_gated_read_reaches_no_further_than_the_gate(linked: str) -> None:
    """401 before the route body, so a rejected call spends nothing and caches nothing."""
    assert _request("GET", f"/api/artists/{linked}/catalogue?refresh=true").status_code == 401
    assert schema.get_catalogue_cache(linked) is None


# ---------------------------------------------------------------------------
# GET catalogue — the typed states
# ---------------------------------------------------------------------------


def test_unlinked_and_signed_out_says_not_connected_not_empty(
    collection_id: str, auth_token
) -> None:
    """No account AND no login: nothing was queried, so nothing may be listed."""
    body = _request("GET", f"/api/artists/{collection_id}/catalogue", headers=auth_token).json()

    assert body["status"] == "not_connected"
    assert body["collection_id"] == collection_id
    _assert_no_buckets(body)


def test_unlinked_artist_is_catalogued_by_name_and_flagged(
    monkeypatch, collection_id: str, signed_in, auth_token
) -> None:
    """Owner decision 2026-09-08: linking stays manual, but a name is enough to search."""
    seen: dict[str, Any] = {}

    def _search(queries, _token, **kwargs: Any):
        seen["queries"] = list(queries)
        return sc_api.SCSearchResult(
            [_sc_track(301, "Overdrive", uploader_urn=OTHER_URN, uploader_name=ARTIST_NAME)],
            queries_run=(ARTIST_NAME,),
        )

    monkeypatch.setattr(main.sc_api, "search_tracks_many", _search)
    body = _request("GET", f"/api/artists/{collection_id}/catalogue", headers=auth_token).json()

    assert body["status"] == "ok"
    assert body["link_missing"] is True
    assert body["link_state"] == "missing"
    assert body["linked"] is False
    assert seen["queries"] == [ARTIST_NAME]
    # No uploader signal without a link, so nothing may claim "high".
    theirs = body[artist_catalogue.BUCKET_THEIR_TRACKS]
    assert [t["title"] for t in theirs] == ["Overdrive"]
    assert theirs[0]["confidence"] == "medium"
    # Neither account-bound source could run — say so, never imply they came back empty.
    assert body["sources"] == {"uploads": "not_queried", "search": "ok", "reposts": "not_queried"}


def test_unknown_collection_is_404(auth_token) -> None:
    assert (
        _request("GET", "/api/artists/a_deadbeef/catalogue", headers=auth_token).status_code == 404
    )


def test_missing_credentials_return_not_connected(linked: str, auth_token) -> None:
    """No token and nothing cached — say so, never hand back an empty catalogue."""
    body = _request("GET", f"/api/artists/{linked}/catalogue", headers=auth_token).json()

    assert body["status"] == "not_connected"
    assert "not connected" in body["detail"].lower()
    _assert_no_buckets(body)


def test_expired_session_returns_not_connected(
    monkeypatch, linked: str, signed_in, auth_token
) -> None:
    def _expired(*_a: Any, **_kw: Any):
        raise sc_api.AuthExpiredError("token rejected")

    monkeypatch.setattr(main.sc_api, "get_user_tracks", _expired)
    body = _request("GET", f"/api/artists/{linked}/catalogue", headers=auth_token).json()

    assert body["status"] == "not_connected"
    _assert_no_buckets(body)


def test_deleted_soundcloud_account_returns_artist_gone(
    monkeypatch, linked: str, signed_in, auth_token
) -> None:
    """A dead artist 404s legitimately — that is not a "please log in again"."""

    def _gone(*_a: Any, **_kw: Any):
        raise sc_api.NotFoundError("gone")

    monkeypatch.setattr(main.sc_api, "get_user_tracks", _gone)
    body = _request("GET", f"/api/artists/{linked}/catalogue", headers=auth_token).json()

    assert body["status"] == "artist_gone"
    _assert_no_buckets(body)


def test_a_track_this_app_downloaded_counts_as_owned_by_identity(
    fetched: str, auth_token, monkeypatch, _own_download_registry
) -> None:
    """T-30: the registry's sc_track_id -> local id link beats any title drift."""
    reg = _own_download_registry
    reg.init_registry()
    reg.register_download(sc_track_id="101", title="Starter", artist=ARTIST_NAME)
    reg.update_analysis(sc_track_id="101", local_track_id="555")
    renamed = {"555": {"ID": "555", "Title": "Renamed On The Way In", "Artist": ARTIST_NAME}}
    monkeypatch.setattr(main, "db", _LibraryDB(tracks=renamed))

    body = _request("GET", f"/api/artists/{fetched}/catalogue", headers=auth_token).json()

    row = next(t for t in body["their_tracks"] if t["sc_id"] == OWN_TRACK["sc_id"])
    assert (row["in_library"], row["local_track_id"], row["match_method"]) == (
        True,
        "555",
        "downloaded",
    )
    other = next(t for t in body["their_tracks"] if t["sc_id"] == OWN_TRACK_2["sc_id"])
    assert other["in_library"] is False


def test_catalogue_splits_into_role_buckets_and_reports_the_budget(
    fetched: str, auth_token
) -> None:
    body = _request("GET", f"/api/artists/{fetched}/catalogue", headers=auth_token).json()

    assert body["status"] == "ok"
    assert [t["sc_id"] for t in body["their_tracks"]] == [OWN_TRACK["sc_id"], OWN_TRACK_2["sc_id"]]
    assert [t["sc_id"] for t in body["their_remixes"]] == [THEIR_REMIX["sc_id"]]
    assert [t["sc_id"] for t in body["remixed_by_others"]] == [FOREIGN_REMIX["sc_id"]]
    assert [t["sc_id"] for t in body["uncertain"]] == [UNCERTAIN_TRACK["sc_id"]]
    assert body["link_missing"] is False
    assert body["from_cache"] is True  # the fixture already warmed it
    assert body["call_budget"] == main.ARTIST_CATALOGUE_CALL_BUDGET
    assert body["calls_used"] == 0


def test_catalogue_fetch_carries_a_call_budget(
    monkeypatch, linked: str, signed_in, auth_token
) -> None:
    seen: dict[str, Any] = {}

    def _fetch(urn: str, token: str, **kwargs: Any):
        seen["urn"] = urn
        seen["budget"] = kwargs.get("budget")
        return sc_api.SCResultList(list(CATALOGUE))

    monkeypatch.setattr(main.sc_api, "get_user_tracks", _fetch)
    monkeypatch.setattr(main.sc_api, "search_tracks_many", _empty_search)
    monkeypatch.setattr(main.sc_api, "get_user_reposts", lambda *_a, **_kw: sc_api.SCResultList([]))
    body = _request("GET", f"/api/artists/{linked}/catalogue", headers=auth_token).json()

    assert seen["urn"] == ARTIST_URN
    assert isinstance(seen["budget"], sc_api.CallBudget)
    assert seen["budget"].limit == main.ARTIST_CATALOGUE_CALL_BUDGET
    assert body["from_cache"] is False


class TestForcedRefreshCooldown:
    """``refresh=true`` skips the TTL cache and spends a whole budget — once per window.

    The session gate stops a foreign caller; this stops an authenticated one, i.e. a UI
    that retries in a loop. The second read still answers, from cache, with the same
    payload — a cooldown must degrade, never fail.
    """

    @staticmethod
    def _live_sources(monkeypatch) -> list[str]:
        fetched_urns: list[str] = []

        def _own(urn: str, _token: str, **_kw: Any):
            fetched_urns.append(urn)
            return sc_api.SCResultList(list(CATALOGUE))

        monkeypatch.setattr(main.sc_api, "get_user_tracks", _own)
        monkeypatch.setattr(main.sc_api, "search_tracks_many", _empty_search)
        monkeypatch.setattr(
            main.sc_api, "get_user_reposts", lambda *_a, **_kw: sc_api.SCResultList([])
        )
        return fetched_urns

    def test_a_second_forced_refresh_in_the_window_reads_the_cache(
        self, monkeypatch, linked: str, signed_in, auth_token
    ) -> None:
        urns = self._live_sources(monkeypatch)
        url = f"/api/artists/{linked}/catalogue?refresh=true"

        first = _request("GET", url, headers=auth_token).json()
        second = _request("GET", url, headers=auth_token).json()

        assert first["from_cache"] is False
        assert second["status"] == "ok"
        assert second["from_cache"] is True
        assert urns == [ARTIST_URN], "the second forced refresh spent a second live fetch"

    def test_the_window_expires(self, monkeypatch, linked: str, signed_in, auth_token) -> None:
        urns = self._live_sources(monkeypatch)
        monkeypatch.setattr(main, "ARTIST_CATALOGUE_REFRESH_COOLDOWN_S", 0.0)
        url = f"/api/artists/{linked}/catalogue?refresh=true"

        _request("GET", url, headers=auth_token)
        second = _request("GET", url, headers=auth_token).json()

        assert second["from_cache"] is False
        assert urns == [ARTIST_URN, ARTIST_URN]

    def test_a_signed_out_read_does_not_burn_the_window(
        self, monkeypatch, linked: str, auth_token
    ) -> None:
        """Nothing was spendable, so the first refresh that CAN fetch must still fetch."""
        url = f"/api/artists/{linked}/catalogue?refresh=true"
        assert _request("GET", url, headers=auth_token).json()["status"] == "not_connected"
        assert (
            linked not in main._artist_forced_refresh_at
        ), "a read that could not fetch stamped the window"

        urns = self._live_sources(monkeypatch)
        monkeypatch.setattr(main.sc_auth, "get_access_token", lambda **_kw: FAKE_TOKEN)
        body = _request("GET", url, headers=auth_token).json()

        assert body["from_cache"] is False
        assert urns == [ARTIST_URN]


def test_truncated_fetch_is_reported_not_hidden(
    monkeypatch, linked: str, signed_in, auth_token
) -> None:
    monkeypatch.setattr(
        main.sc_api,
        "get_user_tracks",
        lambda *_a, **_kw: sc_api.SCResultList(
            list(CATALOGUE), truncated=True, stop_reason="budget"
        ),
    )
    monkeypatch.setattr(main.sc_api, "search_tracks_many", _empty_search)
    monkeypatch.setattr(main.sc_api, "get_user_reposts", lambda *_a, **_kw: sc_api.SCResultList([]))
    body = _request("GET", f"/api/artists/{linked}/catalogue", headers=auth_token).json()

    assert body["truncated"] is True


# ---------------------------------------------------------------------------
# Binding
# ---------------------------------------------------------------------------


def test_link_stores_urn_permalink_and_confidence(
    monkeypatch, collection_id: str, signed_in, auth_token
) -> None:
    monkeypatch.setattr(
        main.sc_api,
        "resolve_user",
        lambda *_a, **_kw: {
            "urn": ARTIST_URN,
            "username": ARTIST_NAME,
            "permalink_url": "https://soundcloud.com/boysnoize",
            "track_count": 3,
            "followers_count": 1,
            "avatar_url": "",
        },
    )
    res = _request(
        "POST",
        f"/api/artists/{collection_id}/link",
        json={"url_or_permalink": "https://soundcloud.com/boysnoize"},
        headers=auth_token,
    )

    assert res.status_code == 200
    stored = schema.get_link(collection_id, registry.PROVIDER_SOUNDCLOUD)
    assert stored["remote_id"] == ARTIST_URN
    assert stored["permalink"] == "https://soundcloud.com/boysnoize"
    assert stored["confidence"] == pytest.approx(1.0)  # exact name match


def test_link_without_a_token_is_refused(collection_id: str, auth_token) -> None:
    res = _request(
        "POST",
        f"/api/artists/{collection_id}/link",
        json={"url_or_permalink": "bnr"},
        headers=auth_token,
    )

    assert res.status_code == 400
    assert "not connected" in res.json()["detail"].lower()
    assert schema.get_link(collection_id, registry.PROVIDER_SOUNDCLOUD) is None


def test_link_refuses_an_unresolvable_profile(
    monkeypatch, collection_id: str, signed_in, auth_token
) -> None:
    monkeypatch.setattr(main.sc_api, "resolve_user", lambda *_a, **_kw: None)
    res = _request(
        "POST",
        f"/api/artists/{collection_id}/link",
        json={"url_or_permalink": "https://soundcloud.com/ghost"},
        headers=auth_token,
    )

    assert res.status_code == 404
    assert schema.get_link(collection_id, registry.PROVIDER_SOUNDCLOUD) is None


def test_unlink_removes_the_binding(linked: str, auth_token) -> None:
    res = _request("DELETE", f"/api/artists/{linked}/link", headers=auth_token)

    assert res.status_code == 200
    assert res.json()["removed"] is True
    assert schema.get_link(linked, registry.PROVIDER_SOUNDCLOUD) is None
    assert schema.get_collection(linked) is not None  # collection survives


def test_legacy_json_links_migrate_once_and_stay_unresolved(monkeypatch, auth_token) -> None:
    """``app_data.json`` held a URL but no URN — import it, flag it, never claim it works."""
    from app import sidecar

    monkeypatch.setattr(
        sidecar.storage, "data", {"artists": {ARTIST_NAME: {"soundcloud": "sc.com/bnr"}}}
    )
    cid = schema.collection_id_for(ARTIST_NAME, schema.KIND_ARTIST)

    body = _request("GET", f"/api/artists/{cid}/catalogue", headers=auth_token).json()

    # Signed out, so nothing was fetched — but the imported row is still only a
    # bookmark, and the next signed-in read must not treat it as a bound account.
    assert body["status"] == "not_connected"
    _assert_no_buckets(body)
    link = registry.get_provider_link(cid)
    assert link["permalink"] == "sc.com/bnr"
    assert link["resolved"] is False
    assert registry.migrate_legacy_artist_links()["already_done"] is True


# ---------------------------------------------------------------------------
# Batch download
# ---------------------------------------------------------------------------


def test_download_missing_returns_a_job_id(fetched: str, downloads, auth_token) -> None:
    res = _request(
        "POST",
        f"/api/artists/{fetched}/download-missing",
        json={"auto_queue": True},
        headers=auth_token,
    )

    assert res.status_code == 200
    data = res.json()["data"]
    assert data["total"] == len(AUTO_QUEUE_IDS)
    status = _request("GET", f"/api/artists/download/status?job_id={data['job_id']}")
    assert status.status_code == 200
    job = status.json()["data"]
    assert job["status"] == "done"
    assert job["succeeded"] == len(AUTO_QUEUE_IDS)
    assert job["percent"] == 100.0


def test_download_status_404s_on_an_unknown_job() -> None:
    assert _request("GET", "/api/artists/download/status?job_id=nope").status_code == 404


def test_a_registry_skip_is_reported_as_skipped_not_downloaded(
    fetched: str, auth_token, monkeypatch
) -> None:
    """PC test 2026-11-29: a second run of the same track hit the registry gate (no
    file, ``on_complete(id, True, None)``) and the job still said "1 downloaded"."""

    def _already(**kwargs: Any) -> str:
        kwargs["on_complete"]("task-dup", True, None)
        return "task-dup"

    monkeypatch.setattr(main.sc_downloader, "download_track", _already)
    res = _request(
        "POST",
        f"/api/artists/{fetched}/download-missing",
        json={"auto_queue": True},
        headers=auth_token,
    )
    job = _request("GET", f"/api/artists/download/status?job_id={res.json()['data']['job_id']}")
    data = job.json()["data"]

    assert (data["succeeded"], data["skipped"], data["failed"]) == (0, len(AUTO_QUEUE_IDS), 0)
    assert {e["error"] for e in data["errors"]} == {"already downloaded"}


def test_batch_never_inherits_aggressive_mode(fetched: str, downloads, auth_token) -> None:
    _request(
        "POST",
        f"/api/artists/{fetched}/download-missing",
        json={"auto_queue": True},
        headers=auth_token,
    )

    assert downloads
    assert all(call["allow_aggressive"] is False for call in downloads)


def test_auto_queue_takes_their_music_and_nothing_from_the_review_buckets(
    fetched: str, downloads, auth_token
) -> None:
    """Their tracks AND their own remixes; never a foreign remix, a feature or a maybe (T11)."""
    _request(
        "POST",
        f"/api/artists/{fetched}/download-missing",
        json={"auto_queue": True},
        headers=auth_token,
    )

    assert [call["sc_track_id"] for call in downloads] == AUTO_QUEUE_IDS


@pytest.mark.parametrize("track", [FOREIGN_REMIX, UNCERTAIN_TRACK])
def test_a_review_bucket_track_must_be_requested_explicitly(
    track, fetched: str, downloads, auth_token
) -> None:
    """Refused for the server to pick, accepted when the user points at the row."""
    body = _request("GET", f"/api/artists/{fetched}/catalogue", headers=auth_token).json()
    row = next(
        t
        for bucket in artist_catalogue.BUCKET_KEYS
        for t in body[bucket]
        if t["sc_id"] == track["sc_id"]
    )
    assert row["auto_queue_allowed"] is False

    res = _request(
        "POST",
        f"/api/artists/{fetched}/download-missing",
        json={"sc_ids": [track["sc_id"]]},
        headers=auth_token,
    )

    assert res.status_code == 200
    assert res.json()["data"]["total"] == 1
    assert [call["sc_track_id"] for call in downloads] == [track["sc_id"].rsplit(":", 1)[-1]]


def test_auto_queue_and_explicit_ids_are_mutually_exclusive(
    fetched: str, downloads, auth_token
) -> None:
    res = _request(
        "POST",
        f"/api/artists/{fetched}/download-missing",
        json={"auto_queue": True, "sc_ids": [OWN_TRACK["sc_id"]]},
        headers=auth_token,
    )

    assert res.status_code == 400
    assert downloads == []


def test_unknown_track_ids_are_refused_not_skipped(fetched: str, downloads, auth_token) -> None:
    res = _request(
        "POST",
        f"/api/artists/{fetched}/download-missing",
        json={"sc_ids": ["soundcloud:tracks:999999"]},
        headers=auth_token,
    )

    assert res.status_code == 400
    assert downloads == []


def test_download_without_a_fetched_catalogue_is_409(linked: str, downloads, auth_token) -> None:
    """The job reads the cache only — it must never open its own SoundCloud session."""
    res = _request(
        "POST",
        f"/api/artists/{linked}/download-missing",
        json={"auto_queue": True},
        headers=auth_token,
    )

    assert res.status_code == 409
    assert downloads == []


def test_download_for_an_unlinked_artist_is_409(collection_id: str, downloads, auth_token) -> None:
    res = _request(
        "POST",
        f"/api/artists/{collection_id}/download-missing",
        json={"auto_queue": True},
        headers=auth_token,
    )

    assert res.status_code == 409
    assert downloads == []


def test_per_run_cap_is_refused_not_trimmed(
    monkeypatch, linked: str, signed_in, downloads, auth_token
) -> None:
    over_cap = main.ARTIST_DOWNLOAD_MAX_TRACKS + 1
    big = [_sc_track(1000 + i, f"Track {i}") for i in range(over_cap)]
    monkeypatch.setattr(main.sc_api, "get_user_tracks", lambda *_a, **_kw: sc_api.SCResultList(big))
    monkeypatch.setattr(main.sc_api, "search_tracks_many", _empty_search)
    monkeypatch.setattr(main.sc_api, "get_user_reposts", lambda *_a, **_kw: sc_api.SCResultList([]))
    assert (
        _request("GET", f"/api/artists/{linked}/catalogue", headers=auth_token).json()["status"]
        == "ok"
    )

    res = _request(
        "POST",
        f"/api/artists/{linked}/download-missing",
        json={"auto_queue": True},
        headers=auth_token,
    )

    assert res.status_code == 400
    assert str(main.ARTIST_DOWNLOAD_MAX_TRACKS) in res.json()["detail"]
    assert downloads == []


def test_second_concurrent_run_is_409(monkeypatch, fetched: str, auth_token) -> None:
    """A real second start while the first job is mid-flight, not a simulated lock."""
    gate = threading.Event()
    calls: list[dict[str, Any]] = []

    def _stub(**kwargs: Any) -> str:
        calls.append(kwargs)

        def _finish() -> None:
            gate.wait(10)
            kwargs["on_complete"](f"task-{len(calls)}", True, "C:/music/SoundCloud/t.wav")

        threading.Thread(target=_finish, daemon=True).start()
        return f"task-{len(calls)}"

    monkeypatch.setattr(main.sc_downloader, "download_track", _stub)
    url = f"/api/artists/{fetched}/download-missing"

    async def _go() -> tuple[httpx.Response, httpx.Response]:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            first = asyncio.create_task(ac.post(url, json={"auto_queue": True}, headers=auth_token))
            for _ in range(100):  # let the first request acquire the single-flight lock
                await asyncio.sleep(0.02)
                if calls:
                    break
            second = await ac.post(url, json={"auto_queue": True}, headers=auth_token)
            gate.set()
            return await first, second

    first_res, second_res = asyncio.run(_go())

    assert first_res.status_code == 200
    assert second_res.status_code == 409
    assert "already running" in second_res.json()["detail"]


def test_lock_is_released_so_the_next_run_starts(fetched: str, downloads, auth_token) -> None:
    url = f"/api/artists/{fetched}/download-missing"
    first = _request("POST", url, json={"auto_queue": True}, headers=auth_token)
    second = _request("POST", url, json={"auto_queue": True}, headers=auth_token)

    assert first.status_code == 200
    assert second.status_code == 200
    assert main._artist_download_lock.locked() is False


# ---------------------------------------------------------------------------
# ToU guardrail: aggressive_mode stops at the downloader boundary
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.status_code = 200
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._payload


@pytest.fixture
def snipped_only_track(monkeypatch):
    """A track SoundCloud exposes to this account as a 30 s preview only.

    Plus `sc_aggressive_mode = true`, i.e. the hidden per-track opt-in is ON. All HTTP is
    replaced; nothing here reaches SoundCloud.
    """
    from app import services, soundcloud_api
    from app import soundcloud_downloader as sc_dl

    metadata = {
        "media": {
            "transcodings": [
                {
                    "snipped": True,
                    "quality": "sq",
                    "url": "https://api-v2.soundcloud.com/media/x/stream/progressive",
                    "format": {"protocol": "progressive", "mime_type": "audio/mpeg"},
                }
            ]
        },
        "track_authorization": "ta",
    }

    def _fake_get(url: str, **_kw: Any) -> _FakeResponse:
        if "/media/" in url:
            return _FakeResponse({"url": "https://cf-media.sndcdn.com/signed.mp3"})
        return _FakeResponse(metadata)

    monkeypatch.setattr(sc_dl.requests, "get", _fake_get)
    monkeypatch.setattr(soundcloud_api, "get_sc_client_id", lambda: "test-client-id")
    monkeypatch.setattr(
        services.SettingsManager, "load", staticmethod(lambda: {"sc_aggressive_mode": True})
    )
    return sc_dl


def test_aggressive_mode_still_applies_to_a_hand_picked_track(snipped_only_track) -> None:
    """Control case: with the opt-in on, the single-track path does accept the preview."""
    source = snipped_only_track._resolve_stream_via_transcodings("101", None)

    assert source is not None


def test_batch_path_refuses_the_preview_aggressive_mode_would_accept(snipped_only_track) -> None:
    """`allow_aggressive=False` makes the setting unreachable — a batch never inherits it."""
    source = snipped_only_track._resolve_stream_via_transcodings(
        "101", None, allow_aggressive=False
    )

    assert source is None


class TestEverySourceReportsItsOwnStatus:
    """Regression, twice shipped: a bucket nobody queried was rendered as "nothing missing".

    ``/users/{urn}/tracks`` is own-uploads-only, and most of a label-signed artist's
    catalogue is uploaded by labels, promo channels and DJs — so the search source is
    where the majority lives. Each of the three sources therefore carries its own
    ``ok`` / ``failed`` / ``skipped_budget`` / ``not_queried``, and only ``ok`` entitles
    anyone to speak about absence.
    """

    def test_all_three_sources_run_in_budget_order(
        self, monkeypatch, linked, signed_in, auth_token
    ) -> None:
        calls: list[str] = []

        def _own(_urn, _token, **_kw):
            calls.append("uploads")
            return sc_api.SCResultList(list(CATALOGUE))

        def _search(_queries, _token, **_kw):
            calls.append("search")
            return sc_api.SCSearchResult([], queries_run=(ARTIST_NAME,))

        def _reposts(_urn, _token, **_kw):
            calls.append("reposts")
            return sc_api.SCResultList([])

        monkeypatch.setattr(main.sc_api, "get_user_tracks", _own)
        monkeypatch.setattr(main.sc_api, "search_tracks_many", _search)
        monkeypatch.setattr(main.sc_api, "get_user_reposts", _reposts)

        body = _request("GET", f"/api/artists/{linked}/catalogue", headers=auth_token).json()

        assert calls == ["uploads", "search", "reposts"]
        assert body["sources"] == {"uploads": "ok", "search": "ok", "reposts": "ok"}

    def test_search_runs_for_the_canonical_name_and_every_alias_on_one_budget(
        self, monkeypatch, linked, signed_in, auth_token
    ) -> None:
        schema.add_alias(linked, "Boysnoize")
        schema.add_alias(linked, "BNR")
        seen: dict[str, Any] = {}

        def _own(_urn, _token, **kwargs: Any):
            seen["upload_budget"] = kwargs.get("budget")
            return sc_api.SCResultList([OWN_TRACK])

        def _search(queries, _token, **kwargs: Any):
            seen["queries"] = list(queries)
            seen["search_budget"] = kwargs.get("budget")
            return sc_api.SCSearchResult([], queries_run=tuple(queries))

        monkeypatch.setattr(main.sc_api, "get_user_tracks", _own)
        monkeypatch.setattr(main.sc_api, "search_tracks_many", _search)
        monkeypatch.setattr(
            main.sc_api, "get_user_reposts", lambda *_a, **_kw: sc_api.SCResultList([])
        )

        body = _request("GET", f"/api/artists/{linked}/catalogue", headers=auth_token).json()

        expected = list(registry.artist_names(linked))
        assert set(expected) == {ARTIST_NAME, "Boysnoize", "BNR"}
        assert seen["queries"] == expected, "every spelling the artist answers to is searched"
        assert body["search_names"] == expected
        # ONE budget across all three sources — not one cap per source.
        assert isinstance(seen["search_budget"], sc_api.CallBudget)
        assert seen["search_budget"] is seen["upload_budget"]

    def test_a_track_in_both_uploads_and_search_is_listed_once(
        self, monkeypatch, linked, signed_in, auth_token
    ) -> None:
        monkeypatch.setattr(
            main.sc_api, "get_user_tracks", lambda *_a, **_kw: sc_api.SCResultList([OWN_TRACK])
        )
        monkeypatch.setattr(
            main.sc_api,
            "search_tracks_many",
            lambda *_a, **_kw: sc_api.SCSearchResult(
                [dict(OWN_TRACK), OWN_TRACK_2], queries_run=(ARTIST_NAME,)
            ),
        )
        monkeypatch.setattr(
            main.sc_api, "get_user_reposts", lambda *_a, **_kw: sc_api.SCResultList([])
        )

        body = _request("GET", f"/api/artists/{linked}/catalogue", headers=auth_token).json()

        ids = [t["sc_id"] for bucket in artist_catalogue.BUCKET_KEYS for t in body[bucket]]
        assert ids.count(OWN_TRACK["sc_id"]) == 1
        assert sorted(ids) == sorted([OWN_TRACK["sc_id"], OWN_TRACK_2["sc_id"]])
        # The uploads sighting wins, so the URN signal is not lost to the search copy.
        theirs = body[artist_catalogue.BUCKET_THEIR_TRACKS]
        assert next(t for t in theirs if t["sc_id"] == OWN_TRACK["sc_id"])["confidence"] == "high"

    def test_a_search_failure_does_not_sink_the_catalogue(
        self, monkeypatch, linked, signed_in, auth_token
    ) -> None:
        def _boom(*_a: Any, **_kw: Any):
            raise RuntimeError("search endpoint exploded")

        monkeypatch.setattr(
            main.sc_api, "get_user_tracks", lambda *_a, **_kw: sc_api.SCResultList(list(CATALOGUE))
        )
        monkeypatch.setattr(main.sc_api, "search_tracks_many", _boom)
        monkeypatch.setattr(
            main.sc_api, "get_user_reposts", lambda *_a, **_kw: sc_api.SCResultList([])
        )

        body = _request("GET", f"/api/artists/{linked}/catalogue", headers=auth_token).json()

        assert body["status"] == "ok"
        assert body["sources"]["search"] == "failed"
        assert body["sources"]["uploads"] == "ok"
        assert body[artist_catalogue.BUCKET_THEIR_TRACKS], "own uploads must still be reported"

    def test_a_reposts_failure_does_not_sink_the_catalogue(
        self, monkeypatch, linked, signed_in, auth_token
    ) -> None:
        """Own uploads are the half that matters — a reposts error must degrade, not fail."""

        def _boom(_urn, _token, **_kw):
            raise RuntimeError("reposts endpoint exploded")

        monkeypatch.setattr(
            main.sc_api, "get_user_tracks", lambda *_a, **_kw: sc_api.SCResultList(list(CATALOGUE))
        )
        monkeypatch.setattr(main.sc_api, "search_tracks_many", _empty_search)
        monkeypatch.setattr(main.sc_api, "get_user_reposts", _boom)

        body = _request("GET", f"/api/artists/{linked}/catalogue", headers=auth_token).json()

        assert body["status"] == "ok"
        assert body["sources"]["reposts"] == "failed"
        assert body[artist_catalogue.BUCKET_THEIR_TRACKS]

    def test_an_alias_the_budget_never_reached_is_reported_as_skipped(
        self, monkeypatch, linked, signed_in, auth_token
    ) -> None:
        """A name that was never searched is a bucket nobody looked in — say which."""
        monkeypatch.setattr(
            main.sc_api, "get_user_tracks", lambda *_a, **_kw: sc_api.SCResultList([OWN_TRACK])
        )
        monkeypatch.setattr(
            main.sc_api,
            "search_tracks_many",
            lambda *_a, **_kw: sc_api.SCSearchResult(
                [],
                truncated=True,
                stop_reason="budget",
                queries_run=(ARTIST_NAME,),
                queries_skipped=("BOYS NOIZE",),
            ),
        )
        monkeypatch.setattr(
            main.sc_api, "get_user_reposts", lambda *_a, **_kw: sc_api.SCResultList([])
        )

        body = _request("GET", f"/api/artists/{linked}/catalogue", headers=auth_token).json()

        assert body["sources"]["search"] == "skipped_budget"
        assert body["search_queries_run"] == [ARTIST_NAME]
        assert body["search_queries_skipped"] == ["BOYS NOIZE"]

    def test_a_cached_read_claims_nothing_about_any_source(self, fetched, auth_token) -> None:
        """A cache hit fetched nothing, so it may not assert anything about any source."""
        body = _request("GET", f"/api/artists/{fetched}/catalogue", headers=auth_token).json()

        assert body["from_cache"] is True
        assert body["sources"] == {
            "uploads": "not_queried",
            "search": "not_queried",
            "reposts": "not_queried",
        }

    def test_a_full_track_ceiling_is_not_reported_as_a_budget_skip(
        self, monkeypatch, linked, signed_in, auth_token
    ) -> None:
        """Both skips used to be ``skipped_budget`` — one of them is not about the budget.

        With the per-artist ceiling full there is nowhere to put more tracks, so the next
        run skips the source again however much budget it has. Calling that a budget skip
        told every consumer a retry would fix it.
        """
        monkeypatch.setattr(artist_catalogue, "MAX_CATALOGUE_TRACKS", 1)
        seen: dict[str, Any] = {}

        def _own(_urn, _token, **kwargs: Any):
            seen["budget"] = kwargs.get("budget")
            return sc_api.SCResultList([OWN_TRACK])

        monkeypatch.setattr(main.sc_api, "get_user_tracks", _own)

        body = _request("GET", f"/api/artists/{linked}/catalogue", headers=auth_token).json()

        # `_no_fetch` guards search and reposts: reaching either would fail the test.
        assert body["sources"]["search"] == main.ARTIST_SOURCE_SKIPPED_TRACK_CAP
        assert body["sources"]["reposts"] == main.ARTIST_SOURCE_SKIPPED_TRACK_CAP
        assert main.ARTIST_SOURCE_SKIPPED_TRACK_CAP != main.ARTIST_SOURCE_SKIPPED_BUDGET
        # The ceiling did it, not the cap: the budget is barely touched.
        assert seen["budget"].exhausted is False

    def test_a_budget_cut_outranks_a_cap_an_earlier_source_hit(
        self, monkeypatch, linked, signed_in, auth_token
    ) -> None:
        """First-wins let own uploads' permanent cap hide search's retryable budget cut.

        The merged ``stop_reason`` is what the background pass reads to decide whether a
        refetch can bring more back, so the actionable cause has to win — the same rule
        ``sc_api.search_tracks_many`` already applies across its own pages.
        """
        monkeypatch.setattr(
            main.sc_api,
            "get_user_tracks",
            lambda *_a, **_kw: sc_api.SCResultList(
                [OWN_TRACK], truncated=True, stop_reason="max_items"
            ),
        )
        monkeypatch.setattr(
            main.sc_api,
            "search_tracks_many",
            lambda *_a, **_kw: sc_api.SCSearchResult(
                [OWN_TRACK_2],
                truncated=True,
                stop_reason=artist_sync.BUDGET_STOP_REASON,
                queries_run=(ARTIST_NAME,),
            ),
        )
        monkeypatch.setattr(
            main.sc_api, "get_user_reposts", lambda *_a, **_kw: sc_api.SCResultList([])
        )

        body = _request("GET", f"/api/artists/{linked}/catalogue", headers=auth_token).json()

        assert body["truncated"] is True
        assert body["stop_reason"] == artist_sync.BUDGET_STOP_REASON


class TestAForcedRefreshRecordsWhatItMeasured:
    """``refresh=true`` replaces the cached catalogue, so it owns ``sync_state`` too.

    While this path wrote nothing, a ``partial:`` marker from the background pass
    outlived the truncation it described: the user pressed Update, got a complete
    catalogue, and the Hub kept rendering "(partial)" until the next background pass
    happened to look.
    """

    def _complete(self, monkeypatch) -> None:
        monkeypatch.setattr(
            main.sc_api, "get_user_tracks", lambda *_a, **_kw: sc_api.SCResultList(list(CATALOGUE))
        )
        monkeypatch.setattr(main.sc_api, "search_tracks_many", _empty_search)
        monkeypatch.setattr(
            main.sc_api, "get_user_reposts", lambda *_a, **_kw: sc_api.SCResultList([])
        )

    def test_a_complete_refresh_clears_a_stale_partial_marker(
        self, monkeypatch, linked, signed_in, auth_token
    ) -> None:
        schema.record_sync(
            linked, error=artist_sync._partial_marker(1, artist_sync.CAUSE_BUDGET_SPENT)
        )
        self._complete(monkeypatch)

        body = _request(
            "GET", f"/api/artists/{linked}/catalogue?refresh=true", headers=auth_token
        ).json()

        assert (body["status"], body["from_cache"], body["truncated"]) == ("ok", False, False)
        state = schema.get_sync_state(linked)
        assert state["last_error"] is None
        assert state["last_sync_at"]

    def test_a_truncated_refresh_writes_the_cap_the_fetch_measured(
        self, monkeypatch, linked, signed_in, auth_token
    ) -> None:
        monkeypatch.setattr(
            main.sc_api,
            "get_user_tracks",
            lambda *_a, **_kw: sc_api.SCResultList(
                list(CATALOGUE), truncated=True, stop_reason="max_items"
            ),
        )
        monkeypatch.setattr(main.sc_api, "search_tracks_many", _empty_search)
        monkeypatch.setattr(
            main.sc_api, "get_user_reposts", lambda *_a, **_kw: sc_api.SCResultList([])
        )

        body = _request(
            "GET", f"/api/artists/{linked}/catalogue?refresh=true", headers=auth_token
        ).json()

        assert body["truncated"] is True
        marker = schema.get_sync_state(linked)["last_error"]
        assert marker.startswith(artist_sync.CAPPED_PREFIX)
        assert artist_sync.CAUSE_BY_STOP_REASON["max_items"] in marker

    def test_a_budget_cut_refresh_leaves_the_background_counter_alone(
        self, monkeypatch, linked, signed_in, auth_token
    ) -> None:
        """``partial:`` counts *background passes*; a button press is not one of them."""
        marker = artist_sync._partial_marker(2, artist_sync.CAUSE_BUDGET_SPENT)
        schema.record_sync(linked, error=marker)
        monkeypatch.setattr(
            main.sc_api,
            "get_user_tracks",
            lambda *_a, **_kw: sc_api.SCResultList(
                list(CATALOGUE), truncated=True, stop_reason=artist_sync.BUDGET_STOP_REASON
            ),
        )
        monkeypatch.setattr(main.sc_api, "search_tracks_many", _empty_search)
        monkeypatch.setattr(
            main.sc_api, "get_user_reposts", lambda *_a, **_kw: sc_api.SCResultList([])
        )

        _request("GET", f"/api/artists/{linked}/catalogue?refresh=true", headers=auth_token)

        assert schema.get_sync_state(linked)["last_error"] == marker

    def test_a_refresh_served_from_cache_records_nothing(
        self, monkeypatch, linked, signed_in, auth_token
    ) -> None:
        """The cooldown turns the second press into a cache read — no truth changed."""
        self._complete(monkeypatch)
        first = _request(
            "GET", f"/api/artists/{linked}/catalogue?refresh=true", headers=auth_token
        ).json()
        assert first["from_cache"] is False
        marker = artist_sync.CAPPED_PREFIX + artist_sync.CAUSE_UNKNOWN
        schema.record_sync(linked, error=marker)

        second = _request(
            "GET", f"/api/artists/{linked}/catalogue?refresh=true", headers=auth_token
        ).json()

        assert second["from_cache"] is True
        assert schema.get_sync_state(linked)["last_error"] == marker


# ---------------------------------------------------------------------------
# Manual role pins — the user overrules the classifier
# ---------------------------------------------------------------------------


class TestRolePin:
    """``POST /api/artists/{id}/tracks/{sc_urn}/role`` — the manual half of identification."""

    def test_pin_requires_a_session(self, fetched: str) -> None:
        res = _request(
            "POST",
            f"/api/artists/{fetched}/tracks/{UNCERTAIN_TRACK['sc_id']}/role",
            json={"role": "primary"},
        )

        assert res.status_code == 401
        assert schema.get_identity_overrides(fetched) == {}

    def test_a_pin_persists_and_wins_on_the_next_pass(self, fetched: str, auth_token) -> None:
        before = _request("GET", f"/api/artists/{fetched}/catalogue", headers=auth_token).json()
        assert [t["sc_id"] for t in before["uncertain"]] == [UNCERTAIN_TRACK["sc_id"]]

        res = _request(
            "POST",
            f"/api/artists/{fetched}/tracks/{UNCERTAIN_TRACK['sc_id']}/role",
            json={"role": "primary"},
            headers=auth_token,
        )
        assert res.status_code == 200
        assert res.json()["identity"]["user_override"] == "primary"

        after = _request("GET", f"/api/artists/{fetched}/catalogue", headers=auth_token).json()
        pinned = next(t for t in after["their_tracks"] if t["sc_id"] == UNCERTAIN_TRACK["sc_id"])
        assert pinned["identity_source"] == "user_override"
        assert pinned["classifier_role"] == "uncertain"
        assert after["uncertain"] == []

    def test_a_pin_can_be_cleared(self, fetched: str, auth_token) -> None:
        url = f"/api/artists/{fetched}/tracks/{UNCERTAIN_TRACK['sc_id']}/role"
        _request("POST", url, json={"role": "primary"}, headers=auth_token)

        res = _request("POST", url, json={"role": None}, headers=auth_token)

        assert res.status_code == 200
        assert schema.get_identity_overrides(fetched) == {}
        body = _request("GET", f"/api/artists/{fetched}/catalogue", headers=auth_token).json()
        assert [t["sc_id"] for t in body["uncertain"]] == [UNCERTAIN_TRACK["sc_id"]]

    def test_an_unknown_role_is_refused(self, fetched: str, auth_token) -> None:
        res = _request(
            "POST",
            f"/api/artists/{fetched}/tracks/{UNCERTAIN_TRACK['sc_id']}/role",
            json={"role": "definitely-theirs"},
            headers=auth_token,
        )

        assert res.status_code == 400
        assert schema.get_identity_overrides(fetched) == {}

    def test_a_track_nobody_fetched_cannot_be_pinned(self, fetched: str, auth_token) -> None:
        """No invented identity row: the catalogue has to have seen the track first."""
        res = _request(
            "POST",
            f"/api/artists/{fetched}/tracks/soundcloud:tracks:999999/role",
            json={"role": "primary"},
            headers=auth_token,
        )

        assert res.status_code == 404

    def test_pinning_a_review_row_makes_it_auto_queueable(
        self, fetched: str, downloads, auth_token
    ) -> None:
        _request(
            "POST",
            f"/api/artists/{fetched}/tracks/{FOREIGN_REMIX['sc_id']}/role",
            json={"role": "primary"},
            headers=auth_token,
        )

        _request(
            "POST",
            f"/api/artists/{fetched}/download-missing",
            json={"auto_queue": True},
            headers=auth_token,
        )

        assert sorted(call["sc_track_id"] for call in downloads) == sorted([*AUTO_QUEUE_IDS, "202"])


class TestIdentityTable:
    """``GET /api/artists/{id}/identities`` — what the local artist→track table holds."""

    def test_browsing_fills_the_table(self, fetched: str) -> None:
        body = _request("GET", f"/api/artists/{fetched}/identities").json()

        assert body["status"] == "ok"
        assert body["total"] == len(CATALOGUE)
        by_urn = {row["sc_urn"]: row for row in body["identities"]}
        assert by_urn[OWN_TRACK["sc_id"]]["role"] == "primary"
        assert by_urn[OWN_TRACK["sc_id"]]["confidence"] == "high"
        assert by_urn[THEIR_REMIX["sc_id"]]["role"] == "remixer"
        assert by_urn[UNCERTAIN_TRACK["sc_id"]]["role"] == "uncertain"
        assert all(row["user_override"] is None for row in body["identities"])

    def test_an_artist_nobody_opened_has_an_empty_table_not_an_error(
        self, collection_id: str
    ) -> None:
        body = _request("GET", f"/api/artists/{collection_id}/identities").json()

        assert body["total"] == 0
        assert body["identities"] == []

    def test_unknown_collection_is_404(self) -> None:
        assert _request("GET", "/api/artists/a_deadbeef/identities").status_code == 404


def test_the_auto_queue_rule_is_the_identity_module_s(fetched: str, auth_token) -> None:
    """One definition of "may the server queue this", not a second copy in the route."""
    body = _request("GET", f"/api/artists/{fetched}/catalogue", headers=auth_token).json()

    for bucket in artist_catalogue.BUCKET_KEYS:
        for track in body[bucket]:
            expected = track["in_library"] is False and identity.auto_queue_eligible(
                track["role"], track["confidence"]
            )
            assert track["auto_queue_allowed"] is expected, track["title"]
