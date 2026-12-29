"""Quality-audit routes find library rows that carry ``id`` (XML mode) as well as ``ID``."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from app.quality_audit import routes

LIVE: dict[str, Any] = {"ID": "7", "Title": "live"}
XML: dict[str, Any] = {"id": "8", "Title": "xml"}
NO_ID: dict[str, Any] = {"Title": "no id"}


def test_track_lookup_in_a_row_list_reads_both_id_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes, "db", SimpleNamespace(tracks=[NO_ID, LIVE, XML]))
    assert routes._track("7") is LIVE
    assert routes._track("8") is XML
    for unknown in ("9", "None"):  # a row without an id never matches
        with pytest.raises(HTTPException) as err:
            routes._track(unknown)
        assert err.value.status_code == 404


def test_track_lookup_in_a_dict_finds_an_xml_row(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes, "db", SimpleNamespace(tracks={"8": XML}))
    assert routes._track("8") is XML
