"""
LibraryManagementSystem -- ANLZ Binary File Writer
==========================================
Writes Rekordbox-compatible ANLZ binary files (.DAT, .EXT, .2EX)
so our analysis results can be injected directly into a Rekordbox library
without Rekordbox needing to re-analyze the track.

File formats (all big-endian):
  .DAT  — PPTH, PVBR, PQTZ, PWAV, PWV2, PCOB×2
  .EXT  — PPTH, PWV3, PCOB×2, PCO2×2, PQT2, PWV5, PWV4, PSSI
  .2EX  — PPTH, PWV7, PWV6, PWVC

References:
  - crate.io/rekordbox ANLZ format docs
  - Reverse-engineered from real Rekordbox 7.x ANLZ files
"""

import logging
import os
import re
import shutil
import struct
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
PMAI_MAGIC = b"PMAI"
PMAI_HEADER_LEN = 28  # Fixed file header size


# ---------------------------------------------------------------------------
# Low-level tag builders (all return bytes)
# ---------------------------------------------------------------------------


def _build_file_header(total_file_len: int) -> bytes:
    """
    PMAI file header (28 bytes).
    Layout: magic(4) + hdr_len(4) + file_len(4) + version(4) + flags(4) + flags2(4) + pad(4)
    Matches real Rekordbox 7.x files.
    """
    return struct.pack(
        ">4sIIIIII",
        PMAI_MAGIC,
        PMAI_HEADER_LEN,
        total_file_len,
        1,  # version
        0x00010000,  # flags (observed in real files)
        0x00010000,  # flags2
        0,  # padding
    )


def _build_ppth(track_path: str) -> bytes:
    """
    PPTH — Path tag. Stores the track file path as UTF-16BE.
    Layout: tag(4) + hdr_len(4) + total_len(4) + path_len(4) + path_data
    """
    # Rekordbox uses forward slashes and UTF-16BE with null terminator.
    # rbox validates: (string_len + 1) * 2 == path_len_field
    path_normalized = track_path.replace("\\", "/")
    # Encode with null terminator (rbox expects it)
    path_bytes = (path_normalized + "\0").encode("utf-16-be")
    path_len = len(path_bytes)

    hdr_len = 16
    total_len = hdr_len + path_len

    buf = struct.pack(
        ">4sIII",
        b"PPTH",
        hdr_len,
        total_len,
        path_len,
    )
    buf += path_bytes
    return buf


def _build_pvbr(pvbr_data: list[int]) -> bytes:
    """
    PVBR — VBR index.
    Layout: tag(4) + hdr_len(4) + total_len(4) + u1(4) + idx(400*4) + u2(4)

    total_len is 1620, not 1616: the reference struct closes with a trailing
    u32 after the 400 index entries, and every PVBR tag in a real Rekordbox
    export carries it. Omitting it made readers log a len_tag mismatch.
    """
    hdr_len = 16
    data_len = 400 * 4 + 4  # idx entries + trailing u2
    total_len = hdr_len + data_len

    buf = struct.pack(
        ">4sIII",
        b"PVBR",
        hdr_len,
        total_len,
        0,  # u1
    )
    # VBR entries as big-endian u32 (millisecond offsets)
    for i in range(400):
        val = pvbr_data[i] if i < len(pvbr_data) else 0
        buf += struct.pack(">I", val)
    buf += struct.pack(">I", 0)  # u2
    return buf


def _build_pqtz(beats: list[dict[str, Any]]) -> bytes:
    """
    PQTZ — Quantized beat grid.
    Header (24 bytes): tag(4) + hdr_len(4) + total_len(4) + reserved(4) + reserved(4) + entry_count(4)
    Entries (8 bytes each): beat_number(u16) + tempo(u16) + time_ms(u32)
    """
    entry_count = len(beats)
    hdr_len = 24
    total_len = hdr_len + entry_count * 8

    buf = struct.pack(
        ">4sIIIII",
        b"PQTZ",
        hdr_len,
        total_len,
        0,  # reserved
        0x00080000,  # flags (rbox validates u2 == 0x80000)
        entry_count,
    )
    for b in beats:
        beat_num = b.get("beat_number", 1)
        tempo = b.get("tempo", 12800)  # BPM × 100
        time_ms = b.get("time_ms", 0)
        buf += struct.pack(">HHI", beat_num, tempo, time_ms)
    return buf


def _build_pwav(waveform_data: list[int]) -> bytes:
    """
    PWAV — Monochrome waveform preview (400 entries, 1 byte each).
    Header (20 bytes): tag(4) + hdr_len(4) + total_len(4) + entry_count(4) + entry_size_and_reserved(4)
    """
    entries = (
        waveform_data[:400]
        if len(waveform_data) >= 400
        else waveform_data + [0] * (400 - len(waveform_data))
    )
    hdr_len = 20
    total_len = hdr_len + 400

    buf = struct.pack(
        ">4sIIIHH",
        b"PWAV",
        hdr_len,
        total_len,
        400,  # entry count
        1,  # bytes per entry
        0,  # reserved
    )
    # Clamp to 0..255 like PWV4/6/7 — bytes() raises on out-of-range; for valid
    # waveform values this is the identity, so produced bytes are unchanged.
    buf += bytes(max(0, min(255, v)) for v in entries)
    return buf


def _build_pwv2(waveform_data: list[int]) -> bytes:
    """
    PWV2 — Tiny waveform preview (100 entries, 1 byte each).
    Payload = height only, bits 3-0 (1..15), no whiteness bits: Nexus-era
    firmware rejects the whole preview (incl. PWAV) when any byte is > 15.
    """
    entries = (
        waveform_data[:100]
        if len(waveform_data) >= 100
        else waveform_data + [0] * (100 - len(waveform_data))
    )
    hdr_len = 20
    total_len = hdr_len + 100

    buf = struct.pack(
        ">4sIIIHH",
        b"PWV2",
        hdr_len,
        total_len,
        100,  # entry count
        1,  # bytes per entry
        0,  # reserved
    )
    buf += bytes(max(0, min(15, v)) for v in entries)
    return buf


def _build_pcpt_entry(cue: dict[str, Any]) -> bytes:
    """
    PCPT — single cue point entry inside a PCOB list.
    Layout (56 bytes total):
        magic(4)='PCPT' + hdr_len(4)=0x1C + total_len(4)=0x38
        + hot_cue(4) + status(4) + const(4)=0x00010000
        + order_first(2) + order_last(2) + type(1) + pad(1) + const(2)=1000
        + time_ms(4) + loop_time_ms(4) + 16 bytes padding
    """
    hot_cue = cue.get("number", 0)
    is_hot = cue.get("type", "hot_cue") == "hot_cue"
    # Rekordbox cue numbering: 0 = memory, 1..8 = hot A..H
    cue_num = (hot_cue + 1) if is_hot else 0

    is_loop = cue.get("loop_len_ms", 0) > 0
    cue_type_byte = 2 if is_loop else 1
    time_ms = int(cue.get("time_ms", 0))
    loop_end = (time_ms + int(cue.get("loop_len_ms", 0))) if is_loop else 0xFFFFFFFF

    buf = struct.pack(
        ">4sII",
        b"PCPT",
        0x1C,  # header_length
        0x38,  # total_length
    )
    buf += struct.pack(
        ">III",
        cue_num,  # hot_cue (0=memory, 1..8=hot)
        4 if is_hot else 0,  # status: 4=active hot cue, 0=loaded memory
        0x00010000,  # const — "seems to always be 0x10000" (crate-digger cue_entry)
    )
    buf += struct.pack(
        ">HHBxH",
        0xFFFF,  # order_first
        0xFFFF,  # order_last
        cue_type_byte,  # 1=cue, 2=loop
        1000,  # const — crate-digger cue_entry always 1000 (was zero-padded)
    )
    buf += struct.pack(
        ">II",
        time_ms,
        loop_end & 0xFFFFFFFF,
    )
    buf += b"\x00" * 16  # trailing padding
    return buf


def _build_pcob(cue_type: int, cues: list[dict[str, Any]] | None = None) -> bytes:
    """
    PCOB — Cue list container.
    cue_type: 0 = memory cues, 1 = hot cues
    Header (24 bytes): tag(4) + hdr_len(4) + total_len(4) + cue_list_type(4)
                     + unknown(2) + len_cues(2) + memory_count(4)

    Field order is load-bearing and was wrong until 2026-08-22: the entry
    count belongs in ``len_cues``, the SECOND u16. Writing it into
    ``unknown`` left ``len_cues`` at 0 for every hot-cue list, so a
    conformant reader parsed zero entries no matter how many PCPT records
    followed. Memory lists happened to survive because the old code wrote
    the count into both slots when cue_type == 0. rbox additionally
    asserts ``unknown == 0`` and refused the whole file.
    """
    cues = cues or []
    if cue_type == 1:
        # Hot cue list — only hot_cue entries (Rekordbox: max 8)
        entries = [c for c in cues if c.get("type", "hot_cue") == "hot_cue"][:8]
    else:
        # Memory cue list
        entries = [c for c in cues if c.get("type", "hot_cue") == "memory_cue"]

    entry_data = b"".join(_build_pcpt_entry(c) for c in entries)
    entry_count = len(entries)
    hdr_len = 24
    total_len = hdr_len + len(entry_data)

    buf = struct.pack(
        ">4sIIIHHI",
        b"PCOB",
        hdr_len,
        total_len,
        cue_type,
        0,  # unknown — 0 in every real export; rbox hard-asserts this
        entry_count,  # len_cues — drives the reader's entry Array
        0xFFFFFFFF,  # memory_count sentinel, as seen in real exports
    )
    buf += entry_data
    return buf


def _build_pcp2_entry(cue: dict[str, Any]) -> bytes:
    """
    PCP2 — extended cue entry (used inside PCO2 in .EXT).
    Includes RGB color + comment (UTF-16BE NUL-terminated).
    """
    hot_cue = cue.get("number", 0)
    is_hot = cue.get("type", "hot_cue") == "hot_cue"
    cue_num = (hot_cue + 1) if is_hot else 0
    is_loop = cue.get("loop_len_ms", 0) > 0
    time_ms = int(cue.get("time_ms", 0))
    loop_end = (time_ms + int(cue.get("loop_len_ms", 0))) if is_loop else 0xFFFFFFFF

    name = cue.get("name", "") or ""
    name_bytes = (name + "\0").encode("utf-16-be")

    color_id = int(cue.get("color_id", 0)) & 0xFF
    rgb = cue.get("color_rgb", (0, 0, 0))
    r, g, b = (int(x) & 0xFF for x in rgb)

    cue_type_byte = 2 if is_loop else 1
    loop_numerator = int(cue.get("loop_numerator", 0)) & 0xFFFF
    loop_denominator = int(cue.get("loop_denominator", 0)) & 0xFFFF

    # Reference field order (crate-digger / pyrekordbox AnlzCuePoint2). The
    # previous layout put color_id+RGB directly after loop_time and packed the
    # loop fraction as two u32 — both wrong, which is why fixing only PCO2's
    # count made readers fail inside the comment field instead.
    body = struct.pack(
        ">IBxH",
        cue_num,  # hot_cue (0 = memory, 1..8 = hot A..H)
        cue_type_byte,  # 1 = cue, 2 = loop
        1000,  # const — same 0x03E8 the PCPT entry carries
    )
    body += struct.pack(
        ">II",
        time_ms,
        loop_end & 0xFFFFFFFF,
    )
    body += struct.pack(">B7x", color_id)
    body += struct.pack(">HH", loop_numerator, loop_denominator)
    body += struct.pack(">I", len(name_bytes))
    body += name_bytes
    body += struct.pack(">BBBB", color_id, r, g, b)  # color_code + explicit RGB

    hdr_len = 0x10
    # total_len counts the 12-byte tag prefix + body; the reader derives its
    # trailing padding as len_entry - 48 - len_comment, so an inflated value
    # (the old hdr_len + len(body)) desynchronised every following entry.
    total_len = 12 + len(body)
    return struct.pack(">4sII", b"PCP2", hdr_len, total_len) + body


def _build_pco2(cue_type: int, cues: list[dict[str, Any]] | None = None) -> bytes:
    """
    PCO2 — Extended cue list (used in .EXT). Carries color + comment per cue.
    Header (20 bytes): tag(4) + hdr_len(4) + total_len(4) + cue_list_type(4)
                     + len_cues(2) + unknown(2)

    Reader divergence, verified 2026-08-22: pyrekordbox parses memory-cue
    entries here (hot_cue == 0) fine, rbox/rekordcrate refuses them — its
    ExtendedCue models hot_cue as an enum with no 0 variant. We keep emitting
    them (dropping them would lose memory-cue colours + names, and
    crate-digger's layout allows them). Safe for us because our own read-back
    path, app/anlz_safe.py, only ever opens the .DAT — never the .EXT.
    A scan of 9,718 real Rekordbox ANLZ files found no populated PCO2 tag at
    all, so real exports cannot settle the question either way.
    """
    cues = cues or []
    if cue_type == 1:
        entries = [c for c in cues if c.get("type", "hot_cue") == "hot_cue"][:8]
    else:
        entries = [c for c in cues if c.get("type", "hot_cue") == "memory_cue"]

    entry_data = b"".join(_build_pcp2_entry(c) for c in entries)
    hdr_len = 20
    total_len = hdr_len + len(entry_data)

    buf = struct.pack(
        ">4sIIIHH",
        b"PCO2",
        hdr_len,
        total_len,
        cue_type,
        len(entries),  # len_cues (u16) — a u32 here put 0 in the count slot
        0,  # unknown
    )
    buf += entry_data
    return buf


def _build_pwv3(waveform_data: list[int], fps: int = 150) -> bytes:
    """
    PWV3 — Monochrome waveform detail (1 byte per entry, 150 entries/sec).
    Header (24 bytes): tag(4) + hdr_len(4) + total_len(4) + entry_size(4) + entry_count(4) + fps(2) + reserved(2)
    """
    entry_count = len(waveform_data)
    hdr_len = 24
    total_len = hdr_len + entry_count

    buf = struct.pack(
        ">4sIIIIHH",
        b"PWV3",
        hdr_len,
        total_len,
        1,  # 1 byte per entry
        entry_count,
        fps,
        0,  # reserved
    )
    # Clamp to 0..255 (see PWAV) — identity for valid values, byte-unchanged.
    buf += bytes(max(0, min(255, v)) for v in waveform_data)
    return buf


def _build_pwv5(waveform_u16: list[int], fps: int = 150) -> bytes:
    """
    PWV5 — Color waveform detail (2 bytes per entry, 150 entries/sec).
    Packed as u16: R(3)=low | G(3)=mid | B(3)=high | H(5) | reserved(2)
    """
    entry_count = len(waveform_u16)
    hdr_len = 24
    total_len = hdr_len + entry_count * 2

    # rbox validates the last 4 header bytes as u32 == 0x00960305
    # This encodes fps (0x0096=150) + format flags (0x0305)
    buf = struct.pack(
        ">4sIIIII",
        b"PWV5",
        hdr_len,
        total_len,
        2,  # 2 bytes per entry
        entry_count,
        0x00960305,  # fps + color-detail flags (rbox-validated)
    )
    for val in waveform_u16:
        buf += struct.pack(">H", val & 0xFFFF)
    return buf


def _build_pwv4(color_preview: list[list[int]]) -> bytes:
    """
    PWV4 — Color waveform preview (1200 entries, 6 bytes each).
    Each entry: [level, 0, 0, R=low, G=mid, B=high], every byte 7-bit (0..127).
    """
    entry_count = len(color_preview)
    if entry_count == 0:
        entry_count = 1200
        color_preview = [[0, 0, 0, 0, 0, 0]] * 1200

    hdr_len = 24
    total_len = hdr_len + entry_count * 6

    buf = struct.pack(
        ">4sIIIIHH",
        b"PWV4",
        hdr_len,
        total_len,
        6,  # 6 bytes per entry
        entry_count,
        0,  # no fps for preview
        0,
    )
    for entry in color_preview:
        for val in entry[:6]:
            buf += struct.pack("B", max(0, min(127, val)))
    return buf


def _build_pwv6(hd_preview: list[list[int]]) -> bytes:
    """
    PWV6 — 3-band waveform preview (3 bytes per entry, ~1200 entries).
    rbox identifies this as Waveform3BandPreview: [low, mid, high] per entry, 0..127.
    Header is 20 bytes: entry_size(4) + entry_count(4), no fps trailer (unlike PWV7).
    """
    entry_count = len(hd_preview)
    hdr_len = 20
    total_len = hdr_len + entry_count * 3

    buf = struct.pack(
        ">4sIIII",
        b"PWV6",
        hdr_len,  # rbox asserts header_size == 20
        total_len,
        3,  # 3 bytes per entry (rbox asserts len_entry_bytes == 3)
        entry_count,
    )
    for entry in hd_preview:
        for val in entry[:3]:
            buf += struct.pack("B", max(0, min(127, val)))
    return buf


def _build_pwv7(hd_detail: list[list[int]], fps: int = 150) -> bytes:
    """
    PWV7 — 3-band waveform detail (3 bytes per entry, 150/sec).
    rbox identifies this as Waveform3BandDetail: [low, mid, high] per entry, 0..127.
    """
    entry_count = len(hd_detail)
    hdr_len = 24
    total_len = hdr_len + entry_count * 3

    buf = struct.pack(
        ">4sIIIIHH",
        b"PWV7",
        hdr_len,
        total_len,
        3,  # 3 bytes per entry (rbox asserts len_entry_bytes == 3)
        entry_count,
        fps,
        0,
    )
    for entry in hd_detail:
        for val in entry[:3]:
            buf += struct.pack("B", max(0, min(127, val)))
    return buf


def _build_pwvc() -> bytes:
    """
    PWVC — Waveform color metadata tag (.2EX).
    Minimal 20-byte tag observed in real files. Content appears to be
    a 6-byte color definition (likely default waveform color: blue/purple).
    """
    hdr_len = 14
    total_len = 20
    buf = struct.pack(
        ">4sIII",
        b"PWVC",
        hdr_len,
        total_len,
        0,
    )
    buf += b"\x00" * (total_len - 16)
    return buf


# Rekordbox phrase "kind" ids are interpreted RELATIVE to the track mood bank
# (Deep-Symmetry crate-digger rekordbox_anlz.ksy). An id valid in one bank is
# invalid in another, so a phrase id must be drawn from the chosen mood's
# vocabulary — otherwise Rekordbox / CDJ show a blank or wrong phrase label.
#   high (1): intro=1, up=2, down=3, chorus=5, outro=6
#   mid  (2): intro=1, verse_1..6=2..7, bridge=8, chorus=9, outro=10
#   low  (3): intro=1, verse_1..2c=2..7, bridge=8, chorus=9, outro=10
# Our internal labels (Intro/Verse/Up/Down/Drop/Chorus/Bridge/Outro) are mapped
# to the nearest valid id within the bank (e.g. a "Drop" is the high-energy
# chorus; high mood has no verse/bridge, so those fall back to up/down).
_PSSI_PHRASE_ID: dict[int, dict[str, int]] = {
    1: {  # high
        "Intro": 1,
        "Up": 2,
        "Verse": 2,
        "Down": 3,
        "Bridge": 3,
        "Drop": 5,
        "Chorus": 5,
        "Outro": 6,
    },
    2: {  # mid
        "Intro": 1,
        "Verse": 2,
        "Up": 2,
        "Down": 3,
        "Bridge": 8,
        "Drop": 9,
        "Chorus": 9,
        "Outro": 10,
    },
    3: {  # low
        "Intro": 1,
        "Verse": 2,
        "Up": 2,
        "Down": 3,
        "Bridge": 8,
        "Drop": 9,
        "Chorus": 9,
        "Outro": 10,
    },
}


def _pssi_phrase_id(label: str, mood_val: int) -> int:
    """Map an internal phrase label to a valid Rekordbox kind id for the mood bank."""
    bank = _PSSI_PHRASE_ID.get(mood_val, _PSSI_PHRASE_ID[2])
    return bank.get(label, 1)  # default to Intro (id 1, valid in every bank)


def _build_pssi(
    phrases: list[dict[str, Any]],
    bpm: float,
    duration_ms: int,
) -> bytes:
    """
    PSSI — Song Structure (Phrase Analysis).

    Header (32 bytes):
        tag(4)='PSSI' + hdr_len(4)=32 + total_len(4) + entry_size(4)=24
        + entry_count(2) + mood(2) + bank(2) + end_beat(2) + reserved(8)

    Entry (24 bytes total):
        index(2) + start_beat(2) + phrase_id(2) + reserved(2)   = 8
        + fill(1) + fill_beat(1) + reserved(2)                  = 4
        + bank(2) + reserved(2)                                 = 4
        + end_beat(4) + reserved(4)                             = 8

    Beat-count anchoring (NOT ms): phrase position = ms * bpm / 60000.
    """
    if not phrases or bpm <= 0:
        return b""

    entry_count = len(phrases)
    entry_size = 24
    hdr_len = 32
    total_len = hdr_len + entry_count * entry_size

    # Mood = most common across track
    mood_map = {"high": 1, "mid": 2, "low": 3}
    mood_counts: dict[str, int] = {}
    for p in phrases:
        m = p.get("mood", "mid")
        mood_counts[m] = mood_counts.get(m, 0) + 1
    dominant_mood = max(mood_counts, key=mood_counts.get) if mood_counts else "mid"
    mood_val = mood_map.get(dominant_mood, 2)

    end_beat_total = round((duration_ms / 1000.0) * (bpm / 60.0))

    buf = struct.pack(
        ">4sIII",
        b"PSSI",
        hdr_len,
        total_len,
        entry_size,
    )
    buf += struct.pack(
        ">HHHH",
        entry_count,
        mood_val,
        0,  # bank (reserved)
        end_beat_total & 0xFFFF,
    )
    buf += b"\x00" * 8  # reserved padding (header is 32 bytes)

    def ms_to_beat(ms: int) -> int:
        return max(0, round((ms / 1000.0) * (bpm / 60.0)))

    for i, phrase in enumerate(phrases):
        start_beat = ms_to_beat(phrase.get("start_ms", 0))
        end_beat = ms_to_beat(phrase.get("end_ms", phrase.get("start_ms", 0)))
        # Bank-correct id: derive from the label within the chosen mood bank,
        # not the engine's raw id (which may be invalid for this bank).
        phrase_id = _pssi_phrase_id(str(phrase.get("label", "")), mood_val)
        fill_val = int(phrase.get("fill", 0))

        # Entry layout: 24 bytes total
        buf += struct.pack(
            ">HHHH",
            (i + 1) & 0xFFFF,  # phrase index (1-based)
            start_beat & 0xFFFF,  # start_beat (u16)
            phrase_id & 0xFFFF,  # phrase_id
            0,  # reserved
        )  # +8
        buf += struct.pack(
            ">BBH",
            fill_val & 0xFF,  # fill flag
            0,  # fill_beat
            0,  # reserved
        )  # +4 (=12)
        buf += struct.pack(
            ">HH",
            0,  # bank
            0,  # reserved
        )  # +4 (=16)
        buf += struct.pack(
            ">II",
            end_beat & 0xFFFFFFFF,  # end_beat (u32)
            0,  # trailing reserved
        )  # +8 (=24)

    return buf


def _build_pqt2(beats: list[dict[str, Any]], bpm: float) -> bytes:
    """
    PQT2 — Extended beat grid (used in .EXT for CDJ-3000 / Rekordbox 7+).

    Compact 2-byte-per-beat format that CDJ-3000 prefers for fast loading:
        Header (56 bytes): tag(4) + hdr_len(4) + total_len(4)
                          + 4 reserved + 4 flags=0x01000002 + 4 reserved
                          + 2 first_anchor + 2 first_tempo
                          + 4 first_time_ms + 2 last_anchor + 2 last_tempo
                          + 4 last_time_ms + 4 entry_count + 12 padding
        Entry (2 bytes):  beat_number(1) + tempo_offset_signed_byte(1)

    Tempo offset: actual_tempo = base_tempo + (offset * 100). For stable
    tracks all entries are 0; for variable BPM the offset records local
    deviation in 0.01 BPM steps (range ±1.27 BPM per beat).
    """
    if not beats:
        return b""

    base_tempo_int = round(bpm * 100)  # BPM × 100
    first_beat_time = beats[0].get("time_ms", 0)
    last_beat_time = beats[-1].get("time_ms", 0)

    hdr_len = 56
    total_len = hdr_len + len(beats) * 2

    buf = struct.pack(">4sII", b"PQT2", hdr_len, total_len)
    buf += struct.pack(">I", 0)  # reserved
    buf += struct.pack(">I", 0x01000002)  # observed flags
    buf += struct.pack(">I", 0)  # reserved
    buf += struct.pack(">HH", 1, base_tempo_int & 0xFFFF)  # first anchor: beat 1, tempo
    buf += struct.pack(">I", first_beat_time)
    buf += struct.pack(">HH", 1, base_tempo_int & 0xFFFF)  # last anchor
    buf += struct.pack(">I", last_beat_time)
    buf += struct.pack(">I", len(beats))
    buf += b"\x00" * 12  # padding to 56-byte header

    for b in beats:
        beat_num = b.get("beat_number", 1) & 0xFF
        local_tempo = b.get("tempo", base_tempo_int)
        offset = local_tempo - base_tempo_int
        # Saturate to signed byte range -- variable-BPM beyond ±1.27 BPM
        # per beat is unrealistic (would mean tempo drift > 76 BPM/min).
        offset = max(-127, min(127, offset))
        buf += struct.pack(">Bb", beat_num, offset)

    return buf


# ---------------------------------------------------------------------------
# High-level file builders
# ---------------------------------------------------------------------------


def build_dat(
    track_path: str,
    beats: list[dict[str, Any]],
    pvbr: list[int],
    pwav: list[int],
    pwv2: list[int],
    hot_cues: list[dict[str, Any]] | None = None,
    memory_cues: list[dict[str, Any]] | None = None,
) -> bytes:
    """
    Build a complete .DAT ANLZ file.

    Args:
        track_path: Original audio file path
        beats: PQTZ beat grid entries [{beat_number, tempo, time_ms}, ...]
        pvbr: VBR index (400 ms offsets)
        pwav: Monochrome preview waveform (400 bytes)
        pwv2: Tiny preview waveform (100 bytes)
        hot_cues: Optional list of auto-generated hot cues (PCOB type=1)
        memory_cues: Optional list of auto-generated memory cues (PCOB type=0)

    Returns:
        Complete .DAT file as bytes
    """
    tags = b""
    tags += _build_ppth(track_path)
    tags += _build_pvbr(pvbr)
    tags += _build_pqtz(beats)
    tags += _build_pwav(pwav)
    tags += _build_pwv2(pwv2)
    tags += _build_pcob(1, hot_cues)  # hot cues
    tags += _build_pcob(0, memory_cues)  # memory cues

    total_len = PMAI_HEADER_LEN + len(tags)
    header = _build_file_header(total_len)
    return header + tags


def build_ext(
    track_path: str,
    beats: list[dict[str, Any]],
    pwv3: list[int],
    pwv5: list[int],
    pwv4: list[list[int]],
    phrases: list[dict[str, Any]] | None = None,
    duration_ms: int = 0,
    hot_cues: list[dict[str, Any]] | None = None,
    memory_cues: list[dict[str, Any]] | None = None,
    bpm: float = 0.0,
) -> bytes:
    """
    Build a complete .EXT ANLZ file.

    Tag order observed in real Rekordbox 7.x .EXT files:
      PPTH → PWV3 → PCOB(hot) → PCOB(mem) → PCO2(hot) → PCO2(mem)
      → PQT2 (extended grid, CDJ-3000) → PWV5 → PWV4 → PSSI (phrase struct)
    """
    tags = b""
    tags += _build_ppth(track_path)
    tags += _build_pwv3(pwv3)
    tags += _build_pcob(1, hot_cues)
    tags += _build_pcob(0, memory_cues)
    tags += _build_pco2(1, hot_cues)
    tags += _build_pco2(0, memory_cues)
    if beats and bpm > 0:
        tags += _build_pqt2(beats, bpm)
    tags += _build_pwv5(pwv5)
    tags += _build_pwv4(pwv4)
    if phrases and bpm > 0:
        tags += _build_pssi(phrases, bpm, duration_ms)

    total_len = PMAI_HEADER_LEN + len(tags)
    header = _build_file_header(total_len)
    return header + tags


def build_2ex(
    track_path: str,
    pwv7: list[list[int]],
    pwv6: list[list[int]],
) -> bytes:
    """
    Build a complete .2EX ANLZ file (CDJ-3000 HD waveforms).
    """
    tags = b""
    tags += _build_ppth(track_path)
    tags += _build_pwv7(pwv7)
    tags += _build_pwv6(pwv6)
    tags += _build_pwvc()

    total_len = PMAI_HEADER_LEN + len(tags)
    header = _build_file_header(total_len)
    return header + tags


# ---------------------------------------------------------------------------
# Public API: write analysis results to ANLZ files
# ---------------------------------------------------------------------------

_DEFAULT_BACKUP_KEEP = 3
_ANLZ_EXTS = ("DAT", "EXT", "2EX")

# `<file>.bak-YYYYmmdd-HHMMSS`, plus `-NNNNNN` when that second is already taken. The
# plain form is the older one; both sort correctly together as strings.
_BACKUP_NAME = re.compile(r"(?P<file>.+)\.bak-(?P<stamp>(?P<second>\d{8}-\d{6})(?:-(?P<n>\d{6}))?)")

# os.replace attempts. On Windows a scanner or a reader can hold the target for a moment.
_REPLACE_ATTEMPTS = 5
_REPLACE_BACKOFF_S = 0.05

# Held across read -> backup -> swap, so two writers in this process can neither pick the
# same backup name nor share a temp file.
_anlz_files_lock = threading.RLock()


class AnlzBackupError(OSError):
    """The backup of an existing ANLZ file failed; the file was not touched."""


def _list_backups(anlz_dir: str | Path) -> dict[str, list[tuple[str, Path]]]:
    """``{file name: [(stamp, backup path), ...]}``, oldest first. Foreign names are left out."""
    found: dict[str, list[tuple[str, Path]]] = {}
    for path in Path(anlz_dir).iterdir():
        if match := _BACKUP_NAME.fullmatch(path.name):
            found.setdefault(match["file"], []).append((match["stamp"], path))
    for entries in found.values():
        entries.sort()
    return found


def _next_backup_stamp(taken: list[str]) -> str:
    """The current second, or a stamp right behind the newest of ``taken``.

    Never sorts before an existing backup, also when the clock was set back (DST ends,
    wrong PC clock): otherwise a later backup would pass as the oldest one and the real
    original would be pruned.
    """
    now = datetime.now().strftime("%Y%m%d-%H%M%S")
    newest = max(taken, default="")
    if now > newest:
        return now
    second, count = newest[:15], newest[16:]
    return f"{second}-{int(count or 0) + 1:06d}"


def _tmp_path(target: Path) -> Path:
    return target.with_name(target.name + ".tmp")


def _write_tmp(target: Path, data: bytes) -> Path:
    """Write ``data`` beside ``target`` and flush it to the disk; removed again on error."""
    tmp = _tmp_path(target)
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        _unlink_quietly(tmp)
        raise
    return tmp


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as e:
        logger.warning("ANLZ cleanup of %s failed: %s", path, e)


def _swap_in(tmp: Path, target: Path) -> None:
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            os.replace(tmp, target)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(_REPLACE_BACKOFF_S * 2**attempt)


def _copy_to_backup(src: Path, dst: Path) -> None:
    """Exact copy of ``src`` (bytes and mtime) under a name that must still be free."""
    tmp = _write_tmp(src, src.read_bytes())
    try:
        shutil.copystat(src, tmp)
        if dst.exists():
            raise FileExistsError(f"backup {dst.name} already exists")
        os.rename(tmp, dst)
    finally:
        _unlink_quietly(tmp)


def _backup_existing_anlz(anlz_dir: str, basename: str) -> list[str]:
    """
    Copy existing .DAT/.EXT/.2EX to timestamped .bak files, all under one stamp.

    Protects user-edited cues from being silently overwritten by a fresh
    analysis. Caller can roll back from these backups if needed.
    Returns list of backup paths created. Raises AnlzBackupError when one copy
    fails; the copies already made by this call are removed again then.
    """
    created: list[Path] = []
    src = Path(anlz_dir)
    try:
        sources = [Path(anlz_dir) / f"{basename}.{ext}" for ext in _ANLZ_EXTS]
        existing = _list_backups(anlz_dir)
        stamp = _next_backup_stamp([s for p in sources for s, _ in existing.get(p.name, [])])
        for src in sources:
            if not src.exists():
                continue
            dst = src.with_name(f"{src.name}.bak-{stamp}")
            _copy_to_backup(src, dst)
            created.append(dst)
    except OSError as e:
        for path in created:
            _unlink_quietly(path)
        logger.error("ANLZ backup failed for %s, nothing is written: %s", src, e)
        raise AnlzBackupError(f"Backup of {src.name} failed, nothing was changed: {e}") from e
    return [str(path) for path in created]


def _prune_anlz_backups(anlz_dir: str, keep: int = _DEFAULT_BACKUP_KEEP) -> int:
    """
    Keep the oldest backup of each ANLZ file (the state before our first write)
    plus the `keep` most recent ones. Returns the number of files removed.
    """
    removed = 0
    for entries in _list_backups(anlz_dir).values():
        later = entries[1:]
        for _, stale in later[: max(len(later) - keep, 0)]:
            try:
                stale.unlink()
                removed += 1
            except OSError as e:
                logger.warning("ANLZ backup prune failed for %s: %s", stale, e)
    return removed


def _replace_all(files: dict[Path, bytes]) -> None:
    """Swap every file in, or leave all of them as they were and raise OSError.

    All temp files are on the disk before the first swap, so a full disk or a crash
    while writing cannot hurt an existing file.
    """
    done: list[Path] = []
    before: dict[Path, bytes | None] = {}
    try:
        for target, data in files.items():
            before[target] = target.read_bytes() if target.exists() else None
            if before[target] is not None and not os.access(target, os.W_OK):
                raise PermissionError(f"ANLZ file is read-only: {target}")
            _write_tmp(target, data)
        for target in files:
            _swap_in(_tmp_path(target), target)
            done.append(target)
    except OSError:
        for target in done:
            _put_back(target, before[target])
        raise
    finally:
        for target in files:
            _unlink_quietly(_tmp_path(target))


def _put_back(target: Path, data: bytes | None) -> None:
    try:
        if data is None:
            target.unlink(missing_ok=True)
        else:
            _swap_in(_write_tmp(target, data), target)
    except OSError as e:
        logger.error("ANLZ rollback of %s failed, its backup holds the old state: %s", target, e)


def _drop_if_unchanged(backup: Path) -> None:
    """Remove a backup its file still equals: retries of a failing write must not push
    the useful backups out of the newest ones."""
    try:
        if backup.read_bytes() == Path(str(backup).rsplit(".bak-", 1)[0]).read_bytes():
            backup.unlink()
    except OSError as e:
        logger.warning("ANLZ backup %s kept after a failed write: %s", backup, e)


def _backup_and_replace(anlz_dir: str, basename: str, files: dict[Path, bytes]) -> list[str]:
    """Back up the track's ANLZ files, swap `files` in, then prune. Returns the backup paths."""
    with _anlz_files_lock:
        backups = _backup_existing_anlz(anlz_dir, basename)
        try:
            _replace_all(files)
        except OSError:
            for path in backups:
                _drop_if_unchanged(Path(path))
            raise
        _prune_anlz_backups(anlz_dir)
    return backups


def write_anlz_files(
    anlz_dir: str,
    track_path: str,
    analysis_result: dict[str, Any],
    filename_base: str = "ANLZ0000",
    backup_existing: bool = True,
) -> dict[str, str]:
    """
    Write all three ANLZ files (.DAT, .EXT, .2EX) from AnalysisEngine output.

    Args:
        anlz_dir: Directory to write ANLZ files into (e.g., PIONEER/USBANLZ/xxx/yyy/)
        track_path: Original audio file path (stored in PPTH tag)
        analysis_result: Full output from AnalysisEngine.analyze_sync() or run_full_analysis()
        filename_base: Base filename without extension (default: ANLZ0000)
        backup_existing: Copy existing files to `.bak-*` first; no backup, no write

    Returns:
        Dict with paths of written files: {"dat": path, "ext": path, "2ex": path}.
        A file whose content could not be built is logged and missing from it.

    Raises:
        AnlzBackupError: A backup failed; no file was changed.
        OSError: Writing failed; every file is back in its old state.
    """
    os.makedirs(anlz_dir, exist_ok=True)

    beats = analysis_result.get("beats", [])
    waveform = analysis_result.get("waveform", {})
    phrases = analysis_result.get("phrases", [])
    pvbr = analysis_result.get("pvbr", [0] * 400)
    duration_ms = int(analysis_result.get("duration", 0) * 1000)
    hot_cues = analysis_result.get("hot_cues", [])
    memory_cues = analysis_result.get("memory_cues", [])
    bpm = float(analysis_result.get("bpm", 0.0))

    built: dict[str, bytes] = {}

    # --- .DAT ---
    try:
        built["dat"] = build_dat(
            track_path=track_path,
            beats=beats,
            pvbr=pvbr,
            pwav=waveform.get("pwav", [0] * 400),
            pwv2=waveform.get("pwv2", [0] * 100),
            hot_cues=hot_cues,
            memory_cues=memory_cues,
        )
    except Exception as e:
        logger.error(f"Failed to build .DAT: {e}", exc_info=True)

    # --- .EXT ---
    try:
        built["ext"] = build_ext(
            track_path=track_path,
            beats=beats,
            pwv3=waveform.get("pwv3", []),
            pwv5=waveform.get("pwv5", []),
            pwv4=waveform.get("pwv4", []),
            phrases=phrases,
            duration_ms=duration_ms,
            hot_cues=hot_cues,
            memory_cues=memory_cues,
            bpm=bpm,
        )
    except Exception as e:
        logger.error(f"Failed to build .EXT: {e}", exc_info=True)

    # --- .2EX ---
    try:
        pwv7 = waveform.get("pwv7", [])
        pwv6 = waveform.get("pwv6", [])
        if pwv7 and pwv6:
            built["2ex"] = build_2ex(
                track_path=track_path,
                pwv7=pwv7,
                pwv6=pwv6,
            )
    except Exception as e:
        logger.error(f"Failed to build .2EX: {e}", exc_info=True)

    files = {Path(anlz_dir) / f"{filename_base}.{key.upper()}": data for key, data in built.items()}
    if files and backup_existing:
        backups = _backup_and_replace(anlz_dir, filename_base, files)
        if backups:
            logger.info(f"Backed up {len(backups)} existing ANLZ file(s) before write")
    elif files:
        with _anlz_files_lock:
            _replace_all(files)
    for path, data in files.items():
        logger.info(f"Wrote {path.suffix}: {path} ({len(data)} bytes)")
    return dict(zip(built, map(str, files), strict=True))
