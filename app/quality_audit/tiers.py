"""Paper tier, spectral tier, final tier, flags and the re-format plan action.

Thresholds, tier names and flag semantics are the user's (confirmed 2026-10-24,
memory "Quality Tiers"); do not re-derive them:

====  =============  ============================================  =======================
Tier  Name           Paper (codec / bitrate)                       Spectrum (cutoff)
====  =============  ============================================  =======================
A     Verlustfrei    PCM/FLAC/ALAC, >= 44.1 kHz, no lossy source   >= 20.5 kHz @44.1k,
                                                                   >= 21 kHz @48k, no hard
                                                                   edge
B     Club-tauglich  MP3 >= 240 (or LAME -V 0), AAC >= 192,        >= 19 kHz
                     Opus >= 128
C     Notspielbar    MP3 160-224, AAC 112-160, Opus 80-112         17-19 kHz
D     Unspielbar     MP3 <= 128, AAC <= 96, Opus < 80              <= 17 kHz
====  =============  ============================================  =======================

Worse of paper and spectrum wins. Defects force D: sample rate < 44.1 kHz, mono,
file missing, undecodable, truncated (decodes > 2 s shorter than Rekordbox's length).
A lossless container whose lossy original is known is rated like that original.

The spectrum rates a file only through a hard lowpass edge (user decision A1,
2026-11-08, ``docs/LIBRARY_ANALYSIS_HANDOVER.md`` §5). Without one, a band that
reaches the A line is A, and a band that ends below it rates nothing: that
roll-off is flagged ``check`` and never lowers the tier.

Flags: ``converted`` (konvertiert) = lossless container holding lossy audio (known
original beside it, or a hard lowpass edge below the A line); ``inflated``
(aufgeblasen) = the spectrum carries less than the paper claims, with lossy
evidence; ``check`` (prüfen) = cutoff near a boundary that decides the tier,
a roll-off without a hard edge below the paper tier, or another doubt ->
spectrogram + override.

The kbps boundaries carry the tolerance of the 2026-10-24 count (``tier_count.py``):
VBR averages land a few kbps off the nominal rate (AAC 192 VBR ~ 186-190).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .probe import ProbeInfo, is_lossless_codec

if TYPE_CHECKING:
    from .spectrum import ProfileAnalysis

TIERS = ("A", "B", "C", "D")
RANK = {t: i for i, t in enumerate(TIERS)}

FLAG_CONVERTED = "converted"  # konvertiert
FLAG_INFLATED = "inflated"  # aufgeblasen
FLAG_CHECK = "check"  # prüfen
FLAG_UPSAMPLED = "upsampled"  # hi-res rate carrying 44.1/48 kHz content (info)
FLAG_CLIPPED = "clipped"  # >= CLIP_FLAG_RATIO of samples in full-scale runs (info)
FLAG_DEFECT = "defect"  # forced D by a defect
FLAG_OVERRIDE = "override"  # the user set the tier
FLAGS = (
    FLAG_CONVERTED,
    FLAG_INFLATED,
    FLAG_CHECK,
    FLAG_UPSAMPLED,
    FLAG_CLIPPED,
    FLAG_DEFECT,
    FLAG_OVERRIDE,
)

# Reason codes (machine side of Verdict.reasons; the text is for people).
R_MISSING = "missing"
R_UNDECODABLE = "undecodable"
R_SAMPLE_RATE = "sample_rate"
R_MONO = "mono"
R_NO_AUDIO = "no_audio"
R_TRUNCATED = "truncated"
R_LONGER = "longer_than_rekordbox"
R_DECODE_ERRORS = "decode_errors"
R_DUAL_MONO = "dual_mono"
R_UNMEASURABLE = "unmeasurable"
R_SHORT = "short"
R_HARD_EDGE = "hard_edge"
R_EDGE_NEAR_A = "edge_near_a"
R_NATURAL = "natural_rolloff"
R_BOUNDARY = "boundary"
R_EXT_MISMATCH = "ext_mismatch"
DEFECT_CODES = frozenset({R_MISSING, R_UNDECODABLE, R_SAMPLE_RATE, R_MONO, R_NO_AUDIO, R_TRUNCATED})

# (B at or above, C at or above) in kbps; below the C value is D.
LOSSY_KBPS: dict[str, tuple[int, int]] = {
    "mp3": (240, 150),
    "aac": (186, 108),
    "opus": (124, 78),
}
_FAMILY = {
    "mp3": "mp3",
    "mp2": "mp3",
    "mp1": "mp3",
    "aac": "aac",
    "aac_latm": "aac",
    "vorbis": "aac",
    "opus": "opus",
}
#: LAME presets that count as B regardless of the average bitrate (user: "VBR V0" is B).
B_LAME_PRESETS = ("-V 0", "-V0", "--preset extreme", "--preset insane")

MIN_SAMPLE_RATE = 44100
MIN_BITS_LOSSLESS = 16

#: Spectral boundaries (Hz).
CUT_D_MAX = 17000  # cutoff <= this is D
CUT_B_MIN = 19000  # cutoff >= this is B (between: C)
CUT_A_MIN_44K = 20500
CUT_A_MIN_48K = 21000
#: A hard edge this close above the A line still blocks A ("no hard edge").
HARD_EDGE_A_BLOCK_HZ = 500
#: "prüfen" when the cutoff is this close to a boundary and the other side of it
#: would change the final tier.
BOUNDARY_CHECK_HZ = 300

TRUNCATED_TOLERANCE_S = 2.0
#: Below this many profile frames (~10 s at 44.1 kHz) the measurement is "short".
MIN_RELIABLE_FRAMES = 100
CLIP_FLAG_RATIO = 0.001
#: side/mid energy below this (dB) = left and right carry the same signal.
DUAL_MONO_DB = -60.0
UPSAMPLED_MIN_RATE = 88200
UPSAMPLED_MAX_CUTOFF_HZ = 24500
#: Size-estimated m4a bitrate at or above this is ALAC, not AAC.
ALAC_MIN_KBPS = 500

#: Extensions -> codecs a file with that extension may legitimately hold.
_EXT_CODECS: dict[str, tuple[str, ...]] = {
    ".mp3": ("mp3",),
    ".m4a": ("aac", "alac"),
    ".mp4": ("aac", "alac"),
    ".aac": ("aac",),
    ".flac": ("flac",),
    ".ogg": ("vorbis", "opus", "flac"),
    ".opus": ("opus",),
    ".wma": ("wmav1", "wmav2", "wmapro", "wmalossless"),
}
_PCM_EXTS = (".wav", ".aif", ".aiff")
_AAC_EXTS = (".m4a", ".mp4", ".aac")


def worse(a: str | None, b: str | None) -> str | None:
    if a is None:
        return b
    if b is None:
        return a
    return a if RANK[a] >= RANK[b] else b


def a_threshold(sample_rate: int | None) -> int:
    return CUT_A_MIN_48K if (sample_rate or 0) >= 48000 else CUT_A_MIN_44K


def lossy_tier(codec: str | None, kbps: int | None, encoder_settings: str | None = None) -> str:
    """Paper tier of a lossy stream from codec family + average bitrate."""
    family = _FAMILY.get((codec or "").lower(), "mp3")
    if family == "mp3" and encoder_settings and any(p in encoder_settings for p in B_LAME_PRESETS):
        return "B"
    b_min, c_min = LOSSY_KBPS[family]
    k = kbps or 0
    if k >= b_min:
        return "B"
    if k >= c_min:
        return "C"
    return "D"


@dataclass(frozen=True)
class Rating:
    tier: str | None
    reasons: tuple[str, ...] = ()
    codes: tuple[str, ...] = ()

    @property
    def defect(self) -> bool:
        return any(c in DEFECT_CODES for c in self.codes)


def paper_rating(
    *,
    exists: bool,
    probe: ProbeInfo | None,
    source: ProbeInfo | None = None,
    encoder_settings: str | None = None,
) -> Rating:
    """Paper tier from what the file declares (+ its known lossy original)."""
    if not exists:
        return Rating("D", ("file missing",), (R_MISSING,))
    if probe is None or probe.error or not probe.codec:
        detail = (probe.error if probe else None) or "no audio stream"
        return Rating("D", (f"undecodable ({detail[:80]})",), (R_UNDECODABLE,))
    reasons: list[str] = []
    codes: list[str] = []
    if probe.sample_rate and probe.sample_rate < MIN_SAMPLE_RATE:
        reasons.append(f"sample rate {probe.sample_rate} Hz")
        codes.append(R_SAMPLE_RATE)
    if probe.channels == 1:
        reasons.append("mono")
        codes.append(R_MONO)
    if codes:
        return Rating("D", tuple(reasons), tuple(codes))
    codec = probe.codec.lower()
    if is_lossless_codec(codec):
        if source is not None and source.codec and not is_lossless_codec(source.codec):
            kbps = source.bitrate_kbps
            text = f"lossless container, lossy original {source.codec} {kbps or '?'}k"
            return Rating(lossy_tier(source.codec, kbps), (text,))
        if probe.bits and probe.bits < MIN_BITS_LOSSLESS:
            return Rating("C", (f"lossless {probe.bits} bit",))
        return Rating("A", (f"lossless {codec}",))
    tier = lossy_tier(codec, probe.bitrate_kbps, encoder_settings)
    label = f"{codec} {probe.bitrate_kbps or '?'}k"
    if encoder_settings and tier == "B" and (probe.bitrate_kbps or 0) < LOSSY_KBPS["mp3"][0]:
        label += f" ({encoder_settings})"
    return Rating(tier, (label,))


def cap_by_origin(paper: Rating, codec: str, kbps: int | None) -> Rating:
    """``paper`` limited by the lossy file the audio once was (``origins.py``).

    Also for a lossy file: an MP3 320 made from an AIFF that came from an MP3 128 carries
    no more than the MP3 128 did.
    """
    tier = lossy_tier(codec, kbps)
    if paper.defect or paper.tier is None or RANK[paper.tier] >= RANK[tier]:
        return paper
    head = "lossless container" if paper.tier == "A" else paper.reasons[0]
    return Rating(tier, (f"{head}, lossy original {codec} {kbps or '?'}k",))


def provisional_paper(
    *,
    ext: str,
    exists: bool,
    rb_bitrate: int,
    rb_sample_rate: int,
    size_kbps: int | None,
) -> Rating:
    """Paper tier before a file is probed: Rekordbox fields + file size, no ffprobe.

    Rekordbox's bitrate is wrong for AAC (it stores the PCM rate, 1411/1536) and
    for some VBR MP3s (32), so m4a always and implausible MP3 values fall back to
    size / length.
    """
    if not exists:
        return Rating("D", ("file missing",), (R_MISSING,))
    if rb_sample_rate and rb_sample_rate < MIN_SAMPLE_RATE:
        return Rating("D", (f"sample rate {rb_sample_rate} Hz",), (R_SAMPLE_RATE,))
    ext = ext.lower()
    if ext in _PCM_EXTS or ext == ".flac":
        return Rating("A", ("lossless (not probed yet)",))
    if ext in _AAC_EXTS:
        if size_kbps and size_kbps >= ALAC_MIN_KBPS:
            return Rating("A", ("ALAC (by size, not probed yet)",))
        return Rating(lossy_tier("aac", size_kbps), (f"aac ~{size_kbps or '?'}k (by size)",))
    if ext == ".opus":
        return Rating(lossy_tier("opus", size_kbps), (f"opus ~{size_kbps or '?'}k (by size)",))
    if ext == ".ogg":
        return Rating(lossy_tier("vorbis", size_kbps), (f"ogg ~{size_kbps or '?'}k (by size)",))
    kbps = rb_bitrate if rb_bitrate >= 64 else size_kbps
    return Rating(lossy_tier("mp3", kbps), (f"{ext.lstrip('.') or 'audio'} {kbps or '?'}k",))


@dataclass(frozen=True)
class SpectralRating:
    tier: str | None
    cutoff_hz: float | None
    alt_tier: str | None = None  # tier across the nearest boundary within BOUNDARY_CHECK_HZ
    boundary_hz: int | None = None
    #: No hard edge and a cutoff under the A line: the tier that cutoff would give.
    #: It rates nothing (decision A1); judge() flags it when it is below the paper tier.
    rolloff_tier: str | None = None


def spectral_rating(analysis: ProfileAnalysis | None, sample_rate: int | None) -> SpectralRating:
    if analysis is None or analysis.cutoff_hz is None:
        return SpectralRating(None, None)
    cut = float(analysis.cutoff_hz)
    a_min = a_threshold(sample_rate)
    hard_blocks_a = analysis.hard_edge and cut < a_min + HARD_EDGE_A_BLOCK_HZ

    def tier_of(c: float) -> str:
        if c <= CUT_D_MAX:
            return "D"
        if c < CUT_B_MIN:
            return "C"
        if c < a_min or hard_blocks_a:
            return "B"
        return "A"

    if not analysis.hard_edge:
        # A and "no tier" both leave the paper tier in charge: without a hard edge
        # the A line decides nothing, so there is no boundary to check either.
        if cut >= a_min:
            return SpectralRating("A", cut)
        return SpectralRating(None, cut, rolloff_tier=tier_of(cut))

    tier = tier_of(cut)
    # D is "<= 17000"; B and A are ">= boundary". Probe one Hz across each line.
    crossings = (
        (CUT_D_MAX, CUT_D_MAX + 1 if cut <= CUT_D_MAX else CUT_D_MAX),
        (CUT_B_MIN, CUT_B_MIN if cut < CUT_B_MIN else CUT_B_MIN - 1),
        (a_min, a_min if cut < a_min else a_min - 1),
    )
    for b, probe_hz in crossings:
        if abs(cut - b) <= BOUNDARY_CHECK_HZ:
            other = tier_of(probe_hz)
            if other != tier:
                return SpectralRating(tier, cut, other, b)
    return SpectralRating(tier, cut)


@dataclass(frozen=True)
class Measurement:
    """What one decode pass measured."""

    decoded_s: float
    error_lines: int = 0
    frames_profile: int = 0
    clip_ratio: float = 0.0
    side_ratio_db: float | None = None
    sample_rate: int | None = None


@dataclass
class Verdict:
    tier: str | None
    paper: Rating
    spectral: SpectralRating
    flags: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    codes: list[str] = field(default_factory=list)
    override: dict[str, Any] | None = None

    def add(self, code: str, text: str) -> None:
        self.codes.append(code)
        self.reasons.append(text)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier,
            "paper_tier": self.paper.tier,
            "paper_reasons": list(self.paper.reasons),
            "spectral_tier": self.spectral.tier,
            "cutoff_hz": self.spectral.cutoff_hz,
            "flags": list(self.flags),
            "reasons": list(self.reasons),
            "codes": list(self.codes),
            "override": self.override,
        }


def _ext_mismatch(ext: str, codec: str | None) -> bool:
    if not codec:
        return False
    ext = ext.lower()
    c = codec.lower()
    if ext in _PCM_EXTS:
        return not c.startswith("pcm_")
    allowed = _EXT_CODECS.get(ext)
    return allowed is not None and c not in allowed


def judge(
    *,
    ext: str,
    paper: Rating,
    probe: ProbeInfo | None,
    analysis: ProfileAnalysis | None,
    measurement: Measurement | None,
    has_source: bool,
    rb_length_s: float | None,
    override_tier: str | None = None,
    override_note: str = "",
) -> Verdict:
    """Final tier + flags for one track (rules in the module docstring)."""
    sample_rate = (measurement.sample_rate if measurement else None) or (
        probe.sample_rate if probe else None
    )
    spectral = (
        spectral_rating(analysis, sample_rate)
        if measurement is not None
        else SpectralRating(None, None)
    )
    v = Verdict(tier=worse(paper.tier, spectral.tier), paper=paper, spectral=spectral)
    flags: set[str] = set()
    lossless = probe is not None and not probe.error and is_lossless_codec(probe.codec)
    a_min = a_threshold(sample_rate)

    if paper.defect:
        flags.add(FLAG_DEFECT)
        for code, text in zip(paper.codes, paper.reasons, strict=False):
            v.add(code, text)

    if measurement is not None and not paper.defect:
        decoded = measurement.decoded_s
        if decoded <= 0.0:
            v.add(R_NO_AUDIO, "decodes to no audio")
        elif rb_length_s and decoded < rb_length_s - TRUNCATED_TOLERANCE_S:
            v.add(
                R_TRUNCATED,
                f"truncated: decodes to {decoded:.0f} s, Rekordbox length {rb_length_s:.0f} s",
            )
        elif rb_length_s and decoded > rb_length_s + TRUNCATED_TOLERANCE_S:
            v.add(R_LONGER, f"decodes to {decoded:.0f} s, Rekordbox length {rb_length_s:.0f} s")
        if any(c in DEFECT_CODES for c in v.codes):
            flags.add(FLAG_DEFECT)
            v.tier = "D"
        if measurement.error_lines:
            v.add(
                R_DECODE_ERRORS, f"ffmpeg reported {measurement.error_lines} decode error line(s)"
            )
        if measurement.clip_ratio >= CLIP_FLAG_RATIO:
            flags.add(FLAG_CLIPPED)
        if measurement.side_ratio_db is not None and measurement.side_ratio_db < DUAL_MONO_DB:
            v.add(R_DUAL_MONO, "left and right channel carry the same signal")
        if FLAG_DEFECT not in flags:
            if analysis is None or analysis.cutoff_hz is None:
                v.add(R_UNMEASURABLE, "no measurable audio above the silence gate")
            elif measurement.frames_profile < MIN_RELIABLE_FRAMES:
                v.add(R_SHORT, "short file: spectrum measured on few frames")

    if (
        measurement is not None
        and analysis is not None
        and analysis.cutoff_hz is not None
        and FLAG_DEFECT not in flags
    ):
        cut = analysis.cutoff_hz
        lossy_edge = analysis.hard_edge and cut <= a_min
        if lossless:
            if has_source or lossy_edge:
                flags.add(FLAG_CONVERTED)
                if not has_source:
                    v.add(R_HARD_EDGE, f"hard lowpass edge at {cut / 1000:.2f} kHz")
            elif analysis.hard_edge and cut < a_min + HARD_EDGE_A_BLOCK_HZ:
                v.add(
                    R_EDGE_NEAR_A,
                    f"hard edge at {cut / 1000:.2f} kHz just above the A line: "
                    "encoder lowpass or resampler",
                )
        # A spectral tier needs a hard edge. Below the paper tier it is lossy evidence,
        # except for a lossless file whose edge sits just above the A line (R_EDGE_NEAR_A).
        if (
            spectral.tier is not None
            and paper.tier is not None
            and RANK[spectral.tier] > RANK[paper.tier]
            and (not lossless or has_source or lossy_edge)
        ):
            flags.add(FLAG_INFLATED)
        if (
            spectral.rolloff_tier is not None
            and paper.tier is not None
            and RANK[spectral.rolloff_tier] > RANK[paper.tier]
        ):
            v.add(
                R_NATURAL,
                f"audio rolls off at {cut / 1000:.2f} kHz without a hard edge: not rated "
                "(band-limited master or smeared lossy source)",
            )
        if spectral.alt_tier is not None and spectral.boundary_hz is not None:
            alt_final = worse(paper.tier, spectral.alt_tier)
            if alt_final != v.tier:
                v.add(
                    R_BOUNDARY,
                    f"cutoff {cut / 1000:.2f} kHz within {BOUNDARY_CHECK_HZ} Hz of the "
                    f"{spectral.boundary_hz / 1000:g} kHz line ({v.tier} vs {alt_final})",
                )
        if (sample_rate or 0) >= UPSAMPLED_MIN_RATE and cut <= UPSAMPLED_MAX_CUTOFF_HZ:
            flags.add(FLAG_UPSAMPLED)

    if probe is not None and _ext_mismatch(ext, probe.codec):
        v.add(R_EXT_MISMATCH, f"extension {ext} holds {probe.codec}")

    check_codes = {
        R_LONGER,
        R_DECODE_ERRORS,
        R_DUAL_MONO,
        R_UNMEASURABLE,
        R_SHORT,
        R_EDGE_NEAR_A,
        R_NATURAL,
        R_BOUNDARY,
        R_EXT_MISMATCH,
    }
    if FLAG_DEFECT not in flags and any(c in check_codes for c in v.codes):
        flags.add(FLAG_CHECK)

    if override_tier in RANK:
        v.override = {"tier": override_tier, "note": override_note, "auto_tier": v.tier}
        v.tier = override_tier
        flags.add(FLAG_OVERRIDE)

    v.flags = [f for f in FLAGS if f in flags]
    return v


ACTION_UPGRADE = "upgrade"


def plan_action(v: Verdict) -> tuple[str, str] | None:
    """Re-format plan entry for a C/D track: (action, reason); None for A/B/no tier.

    Every C/D verdict now rests on the paper, a hard edge, a defect or the user's
    override, so each one is an upgrade. The "keep" action (a band-limited master
    rated C/D by its roll-off) went with decision A1: such a file is A + ``check``.
    """
    if v.tier not in ("C", "D"):
        return None
    if v.override is not None:
        note = v.override.get("note") or ""
        return ACTION_UPGRADE, f"set to {v.tier} by you" + (f": {note}" if note else "")
    if FLAG_DEFECT in v.flags:
        if R_MISSING in v.codes:
            return ACTION_UPGRADE, "file missing - relocate it or get it again"
        reason = next(
            (r for c, r in zip(v.codes, v.reasons, strict=False) if c in DEFECT_CODES), ""
        )
        return ACTION_UPGRADE, f"defect: {reason or 'unplayable'} - get a clean copy"
    if FLAG_INFLATED in v.flags or FLAG_CONVERTED in v.flags:
        cut = v.spectral.cutoff_hz
        cut_txt = f" (audio ends at {cut / 1000:.1f} kHz)" if cut else ""
        return ACTION_UPGRADE, f"lossy source{cut_txt} - find a lossless or 320k original"
    paper = v.paper.reasons[0] if v.paper.reasons else "low quality"
    return ACTION_UPGRADE, f"{paper} - find a lossless or 320k copy"


def file_ext(path: str) -> str:
    return Path(path).suffix.lower()
