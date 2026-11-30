"""MYSETTING saves round-trip every option and keep what they do not change (PC test 2026-11-28).

- Play Mode "continue" (pyrekordbox member `continue_`) failed the build, so
  MYSETTING.DAT was silently not written while the route answered "ok".
- One bad value ("banana") also dropped the whole file, again with "ok".
- A save rebuilt each file from pyrekordbox defaults, which zeroed the bytes rekordbox
  7.1.4 writes but pyrekordbox does not model (MYSETTING2 body 5-6, DJMMYSETTING
  body 25-29) and every field a partial body left out.

Sticks are folders under `tmp_path`.
"""

from __future__ import annotations

import asyncio
import struct
from pathlib import Path

import httpx
import pytest

from app import usb_manager
from app import usb_mysettings as ms
from app.main import app

pytest.importorskip("pyrekordbox")
from pyrekordbox.mysettings.file import compute_checksum

FILES = ("MYSETTING", "MYSETTING2", "DJMMYSETTING")
# Bytes rekordbox 7.1.4 wrote into its own files at body offsets pyrekordbox pads.
RB7_EXTRA = {"MYSETTING2": {5: 0x80, 6: 0x80}, "DJMMYSETTING": {25: 0x80, 26: 0x82, 27: 0x84}}


def _rb7_like(pioneer: Path) -> dict[str, bytes]:
    pioneer.mkdir(parents=True, exist_ok=True)
    out = {}
    for fid in FILES:
        cls = ms._file_class(fid)
        buf = bytearray(cls().build())
        for off, val in RB7_EXTRA.get(fid, {}).items():
            buf[104 + off] = val
        struct.pack_into("<H", buf, len(buf) - 4, compute_checksum(bytes(buf), cls.struct))
        (pioneer / ms._file_filename(fid)).write_bytes(bytes(buf))
        out[fid] = bytes(buf)
    return out


def _diff(a: bytes, b: bytes) -> list[int]:
    return [i for i in range(len(a)) if a[i] != b[i]]


def test_every_offered_option_round_trips(tmp_path: Path) -> None:
    schema = ms.get_schema()["files"]
    checked = 0
    for fid in FILES:
        for field in schema[fid]["fields"]:
            assert field["default"] in {o["value"] for o in field["options"]}, field["key"]
            for opt in field["options"]:
                written = ms.write_settings(tmp_path, {fid: {field["key"]: opt["value"]}})
                assert fid in written, (fid, field["key"], opt["value"])
                assert ms.read_settings(tmp_path)[fid][field["key"]] == opt["value"]
                checked += 1
    assert checked >= 150


def test_play_mode_continue_is_written(tmp_path: Path) -> None:
    ms.write_settings(tmp_path, {"MYSETTING": {"play_mode": "continue"}})
    assert ms.read_settings(tmp_path)["MYSETTING"]["play_mode"] == "continue"


def test_unchanged_save_keeps_the_file_byte_for_byte(tmp_path: Path) -> None:
    before = _rb7_like(tmp_path / "PIONEER")
    ms.write_settings(tmp_path, ms.read_settings(tmp_path))
    for fid in FILES:
        assert (tmp_path / "PIONEER" / ms._file_filename(fid)).read_bytes() == before[fid], fid


def test_one_change_touches_its_byte_and_the_crc_only(tmp_path: Path) -> None:
    before = _rb7_like(tmp_path / "PIONEER")
    ms.write_settings(tmp_path, {"MYSETTING2": {"waveform": "phase_meter"}})
    after = (tmp_path / "PIONEER" / "MYSETTING2.DAT").read_bytes()
    assert _diff(before["MYSETTING2"], after) == [104 + 10, 144, 145]
    for fid in ("MYSETTING", "DJMMYSETTING"):
        assert (tmp_path / "PIONEER" / ms._file_filename(fid)).read_bytes() == before[fid]


def test_partial_body_keeps_the_other_fields_on_the_stick(tmp_path: Path) -> None:
    ms.write_settings(tmp_path, {"MYSETTING": {"sync": "on", "tempo_range": "wide"}})
    ms.write_settings(tmp_path, {"MYSETTING": {"auto_cue": "off"}})
    got = ms.read_settings(tmp_path)["MYSETTING"]
    assert (got["sync"], got["tempo_range"], got["auto_cue"]) == ("on", "wide", "off")


def test_a_file_with_a_wrong_crc_is_not_patched(tmp_path: Path) -> None:
    before = _rb7_like(tmp_path / "PIONEER")
    path = tmp_path / "PIONEER" / "MYSETTING2.DAT"
    bad = bytearray(before["MYSETTING2"])
    bad[-4] ^= 0xFF
    path.write_bytes(bytes(bad))
    ms.write_settings(tmp_path, {"MYSETTING2": {"waveform": "phase_meter"}})
    data = path.read_bytes()
    assert data[104 + 5 : 104 + 7] == b"\x00\x00"  # rebuilt from defaults
    assert struct.unpack_from("<H", data, len(data) - 4)[0] == compute_checksum(
        data, ms._file_class("MYSETTING2").struct
    )


def test_invalid_values_names_every_problem(tmp_path: Path) -> None:
    problems = ms.invalid_values(
        tmp_path,
        {
            "MYSETTING": {"auto_cue": "banana", "play_mode": "continue", "nope": "on"},
            "OTHER": {"x": "y"},
        },
    )
    assert problems == [
        "MYSETTING.auto_cue: 'banana' is not an option",
        "MYSETTING.nope: unknown setting",
        "OTHER: unknown settings file",
    ]


def test_an_unknown_code_on_the_stick_can_be_posted_back(tmp_path: Path) -> None:
    pioneer = tmp_path / "PIONEER"
    _rb7_like(pioneer)
    path = pioneer / "MYSETTING.DAT"
    buf = bytearray(path.read_bytes())
    buf[104 + 36] = 0xFF  # tempo_range: a code no option has
    struct.pack_into("<H", buf, len(buf) - 4, compute_checksum(bytes(buf), ms.MySettingFile.struct))
    path.write_bytes(bytes(buf))
    values = ms.read_settings(tmp_path)
    assert values["MYSETTING"]["tempo_range"] == "255"
    values["MYSETTING"]["sync"] = "on"
    assert ms.invalid_values(tmp_path, values) == []
    ms.write_settings(tmp_path, values)
    after = path.read_bytes()
    assert after[104 + 36] == 0xFF
    assert ms.read_settings(tmp_path)["MYSETTING"]["sync"] == "on"


@pytest.fixture
def stick(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(usb_manager, "PROFILES_FILE", tmp_path / "usb_profiles.json")
    monkeypatch.setattr(usb_manager.UsbDetector, "scan", classmethod(lambda cls: []))
    root = tmp_path / "stick"
    root.mkdir()
    usb_manager.UsbProfileManager.save_profile({"device_id": "s1", "drive": str(root)})
    return root


def _post(headers: dict[str, str], values: dict) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.post(
                "/api/usb/mysettings", json={"device_id": "s1", "values": values}, headers=headers
            )

    return asyncio.run(_go())


def test_route_refuses_a_bad_value_and_writes_nothing(stick: Path, auth_token) -> None:
    r = _post(auth_token, {"MYSETTING": {"sync": "on", "auto_cue": "banana"}})
    assert r.status_code == 422
    assert "auto_cue" in r.json()["detail"]
    assert not (stick / "PIONEER" / "MYSETTING.DAT").exists()


def test_route_writes_play_mode_continue(stick: Path, auth_token) -> None:
    r = _post(auth_token, {"MYSETTING": {"play_mode": "continue"}})
    assert r.status_code == 200, r.text
    assert set(r.json()["written"]) == set(FILES)
    assert ms.read_settings(stick)["MYSETTING"]["play_mode"] == "continue"
