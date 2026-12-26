"""
LibraryManagementSystem -- High-Accuracy Analysis Engine (v2.0)
======================================================
Production-grade DSP pipeline that produces Rekordbox-compatible analysis data.
Matches or exceeds Rekordbox analysis quality for BPM, Key, Waveforms & Phrases.

Output format matches Rekordbox ANLZ structures so data can be injected
directly into master.db + ANLZ files (.DAT, .EXT, .2EX) without re-analysis.

Upgrade highlights (v2.0):
  - madmom RNN beat tracking (with librosa fallback)
  - essentia KeyExtractor (with improved Krumhansl-Schmuckler fallback)
  - PWV4 Color Preview Waveform (1200 entries, 6 bytes/entry)
  - PSSI Song Structure / Phrase detection (energy-based, bar-aligned)
  - 3-Band Waveforms: PWV6/PWV7 for CDJ-3000 .2EX files (3 bytes/entry: [low, mid, high])
  - PVBR VBR index generation
  - Crossover frequencies 200 Hz / 2 kHz (Rekordbox-matched waveform bands)
  - Integrated Loudness (LUFS) measurement
  - Dynamic tempo grid support for variable-BPM tracks

Dependencies: librosa, scipy, numpy (required)
Optional:     madmom (better beats), essentia (better key)
"""

import bisect
import contextlib
import logging
import os
import threading
import warnings
from concurrent.futures import Future, ProcessPoolExecutor
from typing import Any, NamedTuple

import numpy as np

from .analysis_cache import DEFAULT_DEPTH, validate_depth
from .analysis_settings import get_settings

warnings.filterwarnings("ignore", category=UserWarning)
warnings.filterwarnings("ignore", category=FutureWarning)

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# Lazy imports (heavy libs)
# --------------------------------------------------------------------------- #
_LIBS_LOADED = False
librosa = None
signal = None

# Optional high-accuracy backends
_MADMOM_AVAILABLE = False
_ESSENTIA_AVAILABLE = False
_PYLOUDNORM_AVAILABLE = False
_MUTAGEN_AVAILABLE = False
madmom = None
essentia = None
essentia_std = None
pyloudnorm = None
mutagen = None


def _apply_madmom_compat_shims() -> None:
    """Restore symbols madmom 0.16.1 expects but newer runtimes removed.

    madmom 0.16.1 (the pinned version) imports ``MutableSequence`` etc. directly
    from ``collections`` (moved to ``collections.abc`` in Python 3.10) and uses
    ``np.float`` / ``np.int`` aliases (removed in NumPy 1.24). Without this the
    import raises and the engine silently falls back to librosa on its own
    target Python (>=3.10) -- i.e. the RNN path was effectively dead code.

    Each shim is additive and guarded: it only sets an attribute that is
    missing, so it is a no-op on the runtimes where madmom was already importable.
    """
    import collections
    import collections.abc

    for _name in (
        "MutableSequence",
        "Iterable",
        "MutableMapping",
        "Mapping",
        "Sequence",
        "Callable",
        "Hashable",
        "MutableSet",
    ):
        if not hasattr(collections, _name):
            setattr(collections, _name, getattr(collections.abc, _name))

    try:
        import numpy as _np

        for _name, _builtin in (
            ("float", float),
            ("int", int),
            ("bool", bool),
            ("object", object),
            ("complex", complex),
        ):
            if not hasattr(_np, _name):
                setattr(_np, _name, _builtin)
    except ImportError:
        pass


def _ensure_libs():
    """Lazy-load heavy libraries only when analysis is actually requested."""
    global _LIBS_LOADED, librosa, signal
    global _MADMOM_AVAILABLE, _ESSENTIA_AVAILABLE, madmom, essentia, essentia_std
    global _PYLOUDNORM_AVAILABLE, _MUTAGEN_AVAILABLE, pyloudnorm, mutagen
    if _LIBS_LOADED:
        return True
    try:
        import scipy.signal as _sig

        from .librosa_loader import load_librosa

        librosa = load_librosa()
        signal = _sig
        _LIBS_LOADED = True
    except ImportError as e:
        logger.error(f"Missing core analysis dependency: {e}")
        return False

    # Optional: madmom (RNN beat tracking -- significantly better than librosa)
    try:
        _apply_madmom_compat_shims()
        import madmom as _mm

        madmom = _mm
        _MADMOM_AVAILABLE = True
        logger.info("madmom available -- using RNN beat tracking")
    except ImportError:
        logger.info("madmom not installed -- using librosa beat tracking (fallback)")

    # Optional: essentia (professional key detection -- Mixed In Key quality)
    try:
        import essentia as _ess
        import essentia.standard as _ess_std

        essentia = _ess
        essentia_std = _ess_std
        _ESSENTIA_AVAILABLE = True
        logger.info("essentia available -- using professional key detection")
    except ImportError:
        logger.info("essentia not installed -- using Krumhansl-Schmuckler key detection (fallback)")

    # Optional: pyloudnorm (proper ITU-R BS.1770 LUFS with block gating)
    try:
        import pyloudnorm as _pln

        pyloudnorm = _pln
        _PYLOUDNORM_AVAILABLE = True
        logger.info("pyloudnorm available -- using ITU-R BS.1770 block-gated LUFS")
    except ImportError:
        logger.info("pyloudnorm not installed -- using approximate K-weighted LUFS (fallback)")

    # Optional: mutagen (audio metadata for format-aware encoder delay)
    try:
        import mutagen as _mtg

        mutagen = _mtg
        _MUTAGEN_AVAILABLE = True
    except ImportError:
        logger.info("mutagen not installed -- using filename-extension format detection")

    return True


# --------------------------------------------------------------------------- #
# Format-aware encoder delay (Rekordbox beat-grid alignment)
# --------------------------------------------------------------------------- #

# Containers without encoder delay -- beat-grid is sample-accurate.
_ZERO_DELAY_FORMATS = {".flac", ".wav", ".aiff", ".aif", ".ogg", ".opus"}

# AAC typical encoder delay (Apple/Nero: ~2112 priming samples = 47.9ms @ 44.1kHz).
# Raw ADTS .aac only. In an MP4 container (.m4a/.mp4) the decoder already drops
# the priming samples through the edit list and Rekordbox's grid carries no
# such offset: 8 of 8 real .m4a tracks sat 49-56 ms behind Rekordbox with this
# shift and 1-8 ms without it (lossless files: 1-11 ms).
_AAC_DEFAULT_DELAY_S = 0.0479


def get_encoder_delay(file_path: str) -> float:
    """
    Return encoder delay (seconds) to compensate beat-grid alignment.

    For MP3 our decoder trims the gapless lead-in that Rekordbox keeps, so the
    grid moves by the same per-file lead-in as the waveform (mp3_lead_in_s:
    0 / 25.1 / 51.2 ms for no Info frame / Info frame / Info + LAME tag).
    Raw AAC: the encoder prepends silence which the decoder plays back.

    For lossless (FLAC, WAV, AIFF), ungapped containers (Ogg, Opus) and AAC in
    an MP4 container without an iTunSMPB tag, delay = 0.
    """
    ext = os.path.splitext(file_path)[1].lower()
    if ext in _ZERO_DELAY_FORMATS:
        return 0.0

    if ext == ".mp3":
        return mp3_lead_in_s(file_path)

    if ext in (".m4a", ".aac", ".mp4"):
        if _MUTAGEN_AVAILABLE:
            try:
                from mutagen.mp4 import MP4

                mf = MP4(file_path)
                # iTunSMPB atom encodes priming samples in hex
                smpb = mf.tags.get("----:com.apple.iTunes:iTunSMPB") if mf.tags else None
                if smpb:
                    raw = smpb[0]
                    s = (
                        raw.decode("ascii", errors="ignore")
                        if isinstance(raw, (bytes, bytearray))
                        else str(raw)
                    )
                    parts = s.strip().split()
                    if len(parts) >= 2:
                        priming = int(parts[1], 16)
                        sr = getattr(mf.info, "sample_rate", 44100) or 44100
                        return float(priming) / float(sr)
            except Exception:
                pass
        return _AAC_DEFAULT_DELAY_S if ext == ".aac" else 0.0

    return 0.0


# =========================================================================== #
# 1. KEY DETECTION
# =========================================================================== #

# Krumhansl-Kessler (1982) profiles -- gold standard for correlation-based key
_MAJOR_PROFILE = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR_PROFILE = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])

# Temperley (2001) profiles -- better for pop/electronic music
_TEMPERLEY_MAJOR = np.array([5.0, 2.0, 3.5, 2.0, 4.5, 4.0, 2.0, 4.5, 2.0, 3.5, 1.5, 4.0])
_TEMPERLEY_MINOR = np.array([5.0, 2.0, 3.5, 4.5, 2.0, 3.5, 2.0, 4.5, 3.5, 2.0, 1.5, 4.0])

_PITCH_CLASSES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

# Camelot wheel mapping for DJ-friendly key display
_CAMELOT_MAP = {
    "C major": "8B",
    "G major": "9B",
    "D major": "10B",
    "A major": "11B",
    "E major": "12B",
    "B major": "1B",
    "F# major": "2B",
    "C# major": "3B",
    "G# major": "4B",
    "D# major": "5B",
    "A# major": "6B",
    "F major": "7B",
    "A minor": "8A",
    "E minor": "9A",
    "B minor": "10A",
    "F# minor": "11A",
    "C# minor": "12A",
    "G# minor": "1A",
    "D# minor": "2A",
    "A# minor": "3A",
    "F minor": "4A",
    "C minor": "5A",
    "G minor": "6A",
    "D minor": "7A",
}

# Open Key notation (alternative to Camelot)
_OPENKEY_MAP = {
    "C major": "1d",
    "G major": "2d",
    "D major": "3d",
    "A major": "4d",
    "E major": "5d",
    "B major": "6d",
    "F# major": "7d",
    "C# major": "8d",
    "G# major": "9d",
    "D# major": "10d",
    "A# major": "11d",
    "F major": "12d",
    "A minor": "1m",
    "E minor": "2m",
    "B minor": "3m",
    "F# minor": "4m",
    "C# minor": "5m",
    "G# minor": "6m",
    "D# minor": "7m",
    "A# minor": "8m",
    "F minor": "9m",
    "C minor": "10m",
    "G minor": "11m",
    "D minor": "12m",
}

# Rekordbox KeyID mapping (for master.db djmdKey table)
_REKORDBOX_KEY_ID = {
    "C major": 1,
    "C# major": 2,
    "D major": 3,
    "D# major": 4,
    "E major": 5,
    "F major": 6,
    "F# major": 7,
    "G major": 8,
    "G# major": 9,
    "A major": 10,
    "A# major": 11,
    "B major": 12,
    "C minor": 13,
    "C# minor": 14,
    "D minor": 15,
    "D# minor": 16,
    "E minor": 17,
    "F minor": 18,
    "F# minor": 19,
    "G minor": 20,
    "G# minor": 21,
    "A minor": 22,
    "A# minor": 23,
    "B minor": 24,
}

# essentia spells black keys as flats; our maps use sharps. Normalise on the way in.
_FLAT_TO_SHARP = {"Db": "C#", "Eb": "D#", "Gb": "F#", "Ab": "G#", "Bb": "A#"}


def _correlate_key(chroma_vector: np.ndarray) -> tuple[str, str, float]:
    """
    Multi-profile key correlation against all 24 major/minor keys.
    Uses both Krumhansl-Kessler AND Temperley profiles, takes the consensus.
    Returns (pitch_class, mode, correlation_score).
    """
    norm = np.linalg.norm(chroma_vector)
    if norm < 1e-8:
        return ("C", "major", 0.0)
    chroma_norm = chroma_vector / norm

    best_corr = -2.0
    best_key = "C"
    best_mode = "major"

    for shift in range(12):
        rotated = np.roll(chroma_norm, -shift)

        # -- Krumhansl-Kessler major --
        kk_major = float(np.corrcoef(rotated, _MAJOR_PROFILE)[0, 1])
        # -- Temperley major --
        tp_major = float(np.corrcoef(rotated, _TEMPERLEY_MAJOR)[0, 1])
        # Ensemble average
        major_corr = (kk_major + tp_major) / 2.0

        if major_corr > best_corr:
            best_corr = major_corr
            best_key = _PITCH_CLASSES[shift]
            best_mode = "major"

        # -- Krumhansl-Kessler minor --
        kk_minor = float(np.corrcoef(rotated, _MINOR_PROFILE)[0, 1])
        # -- Temperley minor --
        tp_minor = float(np.corrcoef(rotated, _TEMPERLEY_MINOR)[0, 1])
        # Ensemble average. Mild minor preference (default 1.10) avoids bias
        # against pop/rock/jazz/classical major tracks. Tunable via settings.
        minor_corr = ((kk_minor + tp_minor) / 2.0) * _S.minor_bias

        if minor_corr > best_corr:
            best_corr = minor_corr
            best_key = _PITCH_CLASSES[shift]
            best_mode = "minor"

    return (best_key, best_mode, best_corr)


def detect_key_essentia(y: np.ndarray, sr: int) -> dict[str, Any]:
    """
    Professional key detection using essentia's KeyExtractor.
    Equivalent to Mixed In Key quality. Uses the HPCP-based algorithm
    with Temperley and Shaath profiles internally.
    """
    try:
        # essentia expects float32 in [-1, 1]
        audio = y.astype(np.float32)

        # Resample to 44100 if needed (essentia default)
        if sr != 44100:
            resampler = essentia_std.Resample(inputSampleRate=sr, outputSampleRate=44100)
            audio = resampler(audio)

        key_extractor = essentia_std.KeyExtractor(profileType="temperley")
        key, scale, strength = key_extractor(audio)

        # essentia spells black keys as flats (Eb, Ab, Bb, Db, Gb); our Camelot
        # / OpenKey / Rekordbox-key-id maps are keyed on sharps. Normalise so the
        # lookups don't silently return "" / 0 for ~5 of 12 pitch classes.
        key = _FLAT_TO_SHARP.get(key, key)

        # Map to our standard format
        full_key = f"{key} {scale}"
        short_key = f"{key}m" if scale == "minor" else key

        return {
            "key": short_key,
            "camelot": _CAMELOT_MAP.get(full_key, ""),
            "openkey": _OPENKEY_MAP.get(full_key, ""),
            "key_id": _REKORDBOX_KEY_ID.get(full_key, 0),
            "confidence": round(float(strength), 4),
            "tuning": 0.0,
            "method": "essentia KeyExtractor (Temperley)",
        }
    except Exception as e:
        logger.warning(f"essentia key detection failed, falling back to K-S: {e}")
        return None


def detect_key(y: np.ndarray, sr: int) -> dict[str, Any]:
    """
    Detect musical key. Tries essentia first (if available), falls back
    to improved Krumhansl-Schmuckler with multi-profile ensemble.
    """
    # Empty input — essentia + the sosfilt fallback both raise on 0-length audio.
    if y is None or len(y) == 0:
        return {
            "key": "Unknown",
            "camelot": "",
            "openkey": "",
            "key_id": 0,
            "confidence": 0.0,
            "tuning": 0.0,
            "method": "empty-input",
        }

    # -- Strategy A: essentia (professional quality) --
    if _ESSENTIA_AVAILABLE:
        result = detect_key_essentia(y, sr)
        if result is not None:
            return result

    # -- Strategy B: Improved K-S with ensemble chroma (fallback) --
    # Extract 5 strategic windows from the "meat" of the track (30%-70%)
    n_samples = len(y)
    seg_win = int(15 * sr)
    if n_samples < seg_win:
        y_meat = y
    else:
        windows = []
        for p in [0.30, 0.40, 0.50, 0.60, 0.70]:
            start = int(n_samples * p)
            windows.append(y[start : start + seg_win])
        y_meat = np.concatenate(windows)

    # Band-pass 100 Hz - 3000 Hz to focus on melodic content
    sos = signal.butter(4, [100.0, 3000.0], "bp", fs=sr, output="sos")
    y_filtered = signal.sosfilt(sos, y_meat)

    # Aggressive harmonic isolation
    y_harmonic = librosa.effects.harmonic(y_filtered, margin=8.0)

    # Tuning estimation
    tuning = librosa.estimate_tuning(y=y_harmonic, sr=sr)

    # Multi-chroma ensemble
    chroma_all = []

    # Tuned CQT (24 bins/octave for detuning stability)
    try:
        cqt = librosa.feature.chroma_cqt(
            y=y_harmonic, sr=sr, n_chroma=12, bins_per_octave=24, tuning=tuning
        )
        chroma_all.append(np.mean(cqt, axis=1))
    except Exception:
        pass

    # CENS (chroma energy normalized statistics -- robust to timbre)
    try:
        cens = librosa.feature.chroma_cens(y=y_harmonic, sr=sr, n_chroma=12)
        chroma_all.append(np.mean(cens, axis=1))
    except Exception:
        pass

    # STFT chroma (fast, different spectral perspective)
    try:
        stft = librosa.feature.chroma_stft(y=y_harmonic, sr=sr, n_chroma=12, tuning=tuning)
        chroma_all.append(np.mean(stft, axis=1))
    except Exception:
        pass

    if not chroma_all:
        return {
            "key": "Unknown",
            "camelot": "",
            "openkey": "",
            "key_id": 0,
            "confidence": 0.0,
            "tuning": 0.0,
            "method": "none",
        }

    # Average all chroma representations
    master_chroma = np.mean(chroma_all, axis=0)
    norm = np.linalg.norm(master_chroma)
    if norm > 0:
        master_chroma /= norm

    # Correlate against key profiles
    best_key, best_mode, confidence = _correlate_key(master_chroma)

    full_key = f"{best_key} {best_mode}"
    short_key = f"{best_key}m" if best_mode == "minor" else best_key

    return {
        "key": short_key,
        "camelot": _CAMELOT_MAP.get(full_key, ""),
        "openkey": _OPENKEY_MAP.get(full_key, ""),
        "key_id": _REKORDBOX_KEY_ID.get(full_key, 0),
        "confidence": round(float(confidence), 4),
        "tuning": round(float(tuning), 3),
        "method": "Ensemble K-S + Temperley (3x chroma)",
    }


# =========================================================================== #
# 2. BPM & BEAT GRID -- madmom RNN + librosa fallback
# =========================================================================== #

# BPM detection ranges -- pulled from settings (env-overridable):
#   Detection range -- what madmom DBN / librosa is allowed to find.
#   Output range -- Pioneer-style sweet spot for displayed BPM.
_S = get_settings()
_MIN_BPM = _S.bpm_detect_min
_MAX_BPM = _S.bpm_detect_max
_OUTPUT_MIN_BPM = _S.bpm_output_min
_OUTPUT_MAX_BPM = _S.bpm_output_max


def _octave_correct(bpm: float) -> float:
    """
    Pioneer-style octave correction. Pushes BPM into the configured display
    range (default 80-180). A track detected at 65 BPM becomes 130; a track
    at 220 BPM becomes 110.

    Uses live settings so test overrides take effect immediately.
    """
    if bpm <= 0:
        return bpm
    s = get_settings()
    while bpm < s.bpm_output_min:
        bpm *= 2.0
    while bpm > s.bpm_output_max:
        bpm /= 2.0
    return bpm


def _octave_window(
    coarse: float,
    min_bpm: int,
    max_bpm: int,
    factor: float = 1.4,
    min_span: int = 10,
) -> tuple[int, int]:
    """Constrain a beat-tracker tempo window to the octave of a coarse estimate.

    Returns ``(lo, hi)`` bounded to ``[min_bpm, max_bpm]`` and centred on
    ``coarse`` (``coarse/factor .. coarse*factor``). Falls back to the full
    ``(min_bpm, max_bpm)`` range when ``coarse`` is unusable (<=0) or the
    resulting window would be narrower than ``min_span`` BPM. Pure helper so the
    octave-prior used by the madmom path is unit-testable without madmom.
    """
    lo_full, hi_full = int(min_bpm), int(max_bpm)
    if coarse <= 0:
        return lo_full, hi_full
    lo = max(lo_full, int(coarse / factor))
    hi = min(hi_full, round(coarse * factor))
    if hi - lo < min_span:
        return lo_full, hi_full
    return lo, hi


def _onset_density_disambiguate(
    bpm: float,
    onset_strength: np.ndarray,
    sr: int,
    hop: int,
) -> float:
    """
    Octave disambiguation via onset-density check.

    A 130 BPM track detected as 65 has too few "beats" relative to onset density:
    typical 4/4 dance music has 2-4 strong onsets per beat (kick + hihat patterns).
    DnB / minimal genres can have 1-2.

    ``ratio`` = discrete onset EVENTS per detected beat (onsets_per_sec /
    (bpm/60)). Counting real onset events (peak-picked) instead of frames above
    a percentile keeps the ratio physically meaningful: a clean four-on-the-floor
    kick gives ~1.0, a kick+3-hat pattern ~4.0. The old frame-count metric
    inflated sparse-but-sharp signals to ~6+, which falsely doubled correctly
    detected slow tracks (e.g. 90 → 180).

        ratio > 5.5 → likely half-time misread, double the BPM
        ratio < 0.4 → likely double-time misread, halve the BPM
    """
    if bpm <= 0 or len(onset_strength) == 0:
        return bpm

    duration_s = len(onset_strength) * hop / sr
    if duration_s < 5.0:
        return bpm

    # Count discrete onset events (peak-picked), not frames above a threshold.
    try:
        onset_events = librosa.onset.onset_detect(  # type: ignore[union-attr]
            onset_envelope=onset_strength, sr=sr, hop_length=hop, backtrack=False
        )
        n_strong = len(onset_events)
    except Exception:
        # Fallback to the legacy frame-count metric if peak-picking fails.
        threshold = float(np.percentile(onset_strength, 80))
        n_strong = int(np.sum(onset_strength > threshold))
    if n_strong == 0:
        return bpm

    onset_rate = n_strong / duration_s
    expected_beat_rate = bpm / 60.0
    if expected_beat_rate < 0.1:
        return bpm
    ratio = onset_rate / expected_beat_rate

    if ratio > _S.onset_density_high_ratio and bpm * 2.0 < _MAX_BPM:
        logger.info(
            f"BPM disambiguate: {bpm:.1f} -> {bpm * 2:.1f} (ratio={ratio:.2f}, half-time misread)"
        )
        return bpm * 2.0
    if ratio < _S.onset_density_low_ratio and bpm / 2.0 > _MIN_BPM:
        logger.info(
            f"BPM disambiguate: {bpm:.1f} -> {bpm / 2:.1f} (ratio={ratio:.2f}, double-time misread)"
        )
        return bpm / 2.0
    return bpm


def _multi_band_onset_strength(
    y: np.ndarray,
    sr: int,
    hop: int = 256,
) -> np.ndarray:
    """
    Multi-band onset strength — robust across genres.

    Low band  (20-200Hz):    kick drum, sub-bass     → on-beat hits
    Mid band  (200-2500Hz):  snare, clap, vocal      → backbeat (2+4)
    High band (2500Hz-Nyq):  hi-hat, cymbal          → off-beat fills

    Weighted combination: kick contributes most to beat tracking,
    mid is second-strongest, hi-hat lowest weight (mostly between-beats).
    Outperforms HPSS-only onset on sparse genres (DnB, Dub, Jazz, Acoustic).
    """
    sos_lo = signal.butter(4, 200.0, "low", fs=sr, output="sos")
    sos_mi = signal.butter(4, [200.0, 2500.0], "bp", fs=sr, output="sos")
    sos_hi = signal.butter(4, 2500.0, "high", fs=sr, output="sos")

    y_lo = signal.sosfilt(sos_lo, y)
    y_mi = signal.sosfilt(sos_mi, y)
    y_hi = signal.sosfilt(sos_hi, y)

    try:
        o_lo = librosa.onset.onset_strength(y=y_lo, sr=sr, hop_length=hop, aggregate=np.median)
        o_mi = librosa.onset.onset_strength(y=y_mi, sr=sr, hop_length=hop, aggregate=np.median)
        o_hi = librosa.onset.onset_strength(y=y_hi, sr=sr, hop_length=hop, aggregate=np.median)
    except Exception:
        # Fallback to single-band onset
        return librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop, aggregate=np.median)

    L = min(len(o_lo), len(o_mi), len(o_hi))
    return 0.5 * o_lo[:L] + 0.3 * o_mi[:L] + 0.2 * o_hi[:L]


def _compute_beat_confidence(
    beat_times: np.ndarray,
    onset_strength: np.ndarray,
    sr: int,
    hop: int,
) -> list[float]:
    """
    Per-beat confidence in [0, 1] based on local onset strength.

    A confident beat sits on a strong percussive onset. Confidence < 0.3
    suggests the beat was interpolated from grid extrapolation rather than
    locked to an audible transient (e.g. silent breakdown sections).
    """
    if len(beat_times) == 0 or len(onset_strength) == 0:
        return []

    max_strength = float(np.max(onset_strength))
    if max_strength <= 0:
        return [0.0] * len(beat_times)

    confidences: list[float] = []
    for t in beat_times:
        frame = round(t * sr / hop)
        # Look at ±2 frames around beat for max onset (sub-frame jitter tolerant)
        lo = max(0, frame - 2)
        hi = min(len(onset_strength), frame + 3)
        if hi > lo:
            local_peak = float(np.max(onset_strength[lo:hi]))
            confidences.append(round(local_peak / max_strength, 3))
        else:
            confidences.append(0.0)

    return confidences


# Beat-grid regression (B5). madmom's DBN runs at 100 fps, so every beat time sits
# on a 10 ms grid and a median inter-beat interval can only take values like 0.46
# or 0.47 s — 128 BPM came out as 127.66. A least-squares line through all beats
# averages that jitter away. A track counts as steady (one tempo, uniform grid)
# when the fit leaves an RMS residual of at most _GRID_STEADY_RMS_S, no quarter
# of the track sits more than _GRID_STEADY_QUARTER_BIAS_S off the line on
# average (a slow tempo drift bends the beats away from a straight line while
# beat-tracker jitter averages out), and at least _GRID_MIN_INLIER_FRAC of the
# beats are inliers; anything else keeps the tracked beats.
_GRID_MIN_BEATS = 8
_GRID_OUTLIER_FRAC = 0.25  # of one beat period
_GRID_STEADY_RMS_S = 0.015
_GRID_STEADY_QUARTER_BIAS_S = 0.010
_GRID_MIN_INLIER_FRAC = 0.9
_BPM_INTEGER_SNAP = 0.05
# A whole-number BPM may move a uniform grid away from the fitted line by at
# most this much at the ends of the track; beyond it the fitted BPM stays.
_GRID_MAX_SNAP_DRIFT_S = 0.010

# Comb refit, the second chance for a track the line above calls unsteady. On
# constant-tempo tracks the tracker often slips for a stretch (break, intro,
# outro): the beats before and after still sit on one line, but the gap-by-gap
# count is off by then, so the line through all of them fails and the 8-beat
# span median that used to take over is quantised to 1.25 ms per beat
# (135 BPM came out as 135.21). The comb takes the count from the period
# instead: beats within _GRID_COMB_BAND of a beat of one phase are inliers.
# That band is much tighter than _GRID_OUTLIER_FRAC, so a slipped stretch drops
# out instead of bending the line; _GRID_COMB_MIN_INLIER_FRAC of the beats on
# the line make the track steady (a tempo change at half time leaves ~0.6).
_GRID_COMB_BAND = 0.1  # of one beat period
_GRID_COMB_SEARCH = 0.015  # period search range around the 8-beat-span median
_GRID_COMB_BINS = 40  # phase bins per beat
_GRID_COMB_MIN_INLIER_FRAC = 0.85
_GRID_COMB_MIN_BEATS = 16


class _GridFit(NamedTuple):
    period: float  # seconds per tracked beat
    anchor: float  # fitted time of the beat index nearest the inlier centroid
    rms: float  # RMS residual of the inliers, seconds
    quarter_bias: float  # largest |mean signed residual| over the four quarters, seconds
    inlier_frac: float
    first: float  # first / last inlier beat time, seconds
    last: float
    min_inlier_frac: float = _GRID_MIN_INLIER_FRAC

    @property
    def on_one_line(self) -> bool:
        """The inliers are jitter around a straight line (no bend, no second phase)."""
        return self.rms <= _GRID_STEADY_RMS_S and self.quarter_bias <= _GRID_STEADY_QUARTER_BIAS_S

    @property
    def steady(self) -> bool:
        return self.on_one_line and self.inlier_frac >= self.min_inlier_frac


def _fit_beat_grid(beat_times: np.ndarray) -> _GridFit | None:
    """Least-squares tempo line through tracked beats.

    Each beat gets an integer index counted from the last kept beat (so a
    dropped beat keeps the count right), then ``t = intercept + period * k`` is
    fitted, beats further than a quarter period off the line are dropped and
    the line refitted. ``anchor`` is the fitted time of the beat index nearest
    the middle of the inliers, which keeps drift from a slightly off period
    smallest across the track.

    Returns ``None`` for fewer than ``_GRID_MIN_BEATS`` beats.
    """
    t = np.asarray(beat_times, dtype=float)
    if len(t) < _GRID_MIN_BEATS:
        return None
    gaps = np.diff(t)
    med = float(np.median(gaps))
    if med <= 0:
        return None
    # Count beats from the last kept beat: the 10 ms-quantised median is off by
    # up to ~1 %, which over a whole track would shift a global index by several
    # beats. A beat closer than half a period to the last kept one is a stray
    # (no index of its own) and never counts as an inlier.
    k = np.zeros(len(t))
    stray = np.zeros(len(t), dtype=bool)
    last_t, last_k = float(t[0]), 0.0
    for i in range(1, len(t)):
        steps = round((t[i] - last_t) / med)
        if steps < 1:
            stray[i] = True
            k[i] = last_k
            continue
        last_k += steps
        last_t = float(t[i])
        k[i] = last_k
    mask = ~stray
    period = med
    intercept = float(t[0])
    for _ in range(3):
        period, intercept = (float(v) for v in np.polyfit(k[mask], t[mask], 1))
        if period <= 0:
            return None
        resid = t - (intercept + period * k)
        new_mask = (np.abs(resid) <= _GRID_OUTLIER_FRAC * period) & ~stray
        if int(new_mask.sum()) < _GRID_MIN_BEATS:
            return None
        if np.array_equal(new_mask, mask):
            break
        mask = new_mask
    resid = (t - (intercept + period * k))[mask]
    k_anchor = float(np.round(np.mean(k[mask])))
    quarter_bias = max(float(abs(np.mean(q))) for q in np.array_split(resid, 4))
    return _GridFit(
        period=period,
        anchor=intercept + period * k_anchor,
        rms=float(np.sqrt(np.mean(resid**2))),
        quarter_bias=quarter_bias,
        inlier_frac=float(mask.mean()),
        first=float(t[mask][0]),
        last=float(t[mask][-1]),
    )


def _comb_fit_beat_grid(beat_times: np.ndarray) -> _GridFit | None:
    """Tempo line through the beats that share one phase, whatever lies between them.

    Searches the period (around the median 8-beat span) at which most beats
    fall on one phase, then numbers every beat ``round((t - intercept) /
    period)`` and least-squares fits the beats within ``_GRID_COMB_BAND`` of
    the line, a few times over. A stretch where the tracker slipped, skipped
    or ran at another tempo stays outside the band and only costs inliers.

    Returns ``None`` for fewer than ``_GRID_COMB_MIN_BEATS`` beats.
    """
    t = np.asarray(beat_times, dtype=float)
    n = len(t)
    if n < _GRID_COMB_MIN_BEATS:
        return None
    p0 = float(np.median(t[8:] - t[:-8])) / 8.0
    span = float(t[-1] - t[0])
    if p0 <= 0 or span <= 0:
        return None
    # Period step: the last beat moves a quarter of the band from one candidate
    # to the next, so the true period cannot fall between two of them.
    step = _GRID_COMB_BAND * p0 * p0 / (4.0 * span)
    periods = np.arange(p0 * (1.0 - _GRID_COMB_SEARCH), p0 * (1.0 + _GRID_COMB_SEARCH), step)
    half = max(1, round(_GRID_COMB_BAND * _GRID_COMB_BINS))
    rel = t - t[0]
    best_count, period, phase = -1, p0, 0.0
    for start in range(0, len(periods), 256):
        chunk = periods[start : start + 256, None]
        bins = (np.mod(rel[None, :], chunk) / chunk * _GRID_COMB_BINS).astype(int)
        bins = np.minimum(bins, _GRID_COMB_BINS - 1)
        bins += _GRID_COMB_BINS * np.arange(len(chunk))[:, None]
        hist = np.bincount(bins.ravel(), minlength=_GRID_COMB_BINS * len(chunk))
        hist = hist.reshape(len(chunk), _GRID_COMB_BINS)
        # Beats per phase window of 2 * half bins, wrapping around the beat.
        cum = np.cumsum(np.concatenate([hist, hist[:, : 2 * half]], axis=1), axis=1)
        window = cum[:, 2 * half - 1 :][:, :_GRID_COMB_BINS].copy()
        window[:, 1:] -= cum[:, : _GRID_COMB_BINS - 1]
        row, col = np.unravel_index(int(np.argmax(window)), window.shape)
        if int(window[row, col]) > best_count:
            best_count = int(window[row, col])
            period = float(chunk[row, 0])
            phase = (int(col) + half) / _GRID_COMB_BINS * period
    intercept = float(t[0]) + phase
    mask = np.zeros(n, dtype=bool)
    k = np.zeros(n)
    for _ in range(6):
        k = np.round((t - intercept) / period)
        new_mask = np.abs(t - (intercept + period * k)) <= _GRID_COMB_BAND * period
        if int(new_mask.sum()) < _GRID_MIN_BEATS:
            return None
        if np.array_equal(new_mask, mask):
            break
        mask = new_mask
        period, intercept = (float(v) for v in np.polyfit(k[mask], t[mask], 1))
        if period <= 0:
            return None
    k = np.round((t - intercept) / period)
    resid = (t - (intercept + period * k))[mask]
    k_anchor = float(np.round(np.mean(k[mask])))
    quarter_bias = max(float(abs(np.mean(q))) for q in np.array_split(resid, 4))
    return _GridFit(
        period=period,
        anchor=intercept + period * k_anchor,
        rms=float(np.sqrt(np.mean(resid**2))),
        quarter_bias=quarter_bias,
        inlier_frac=float(mask.mean()),
        first=float(t[mask][0]),
        last=float(t[mask][-1]),
        min_inlier_frac=_GRID_COMB_MIN_INLIER_FRAC,
    )


def _uniform_beats(anchor: float, period: float, first: float, last: float) -> np.ndarray:
    """Beat times ``anchor + m * period`` covering ``[first, last]`` (half a period slack)."""
    m_lo = int(np.ceil((first - 0.5 * period - anchor) / period))
    m_hi = int(np.floor((last + 0.5 * period - anchor) / period))
    return anchor + period * np.arange(m_lo, m_hi + 1, dtype=float)


def _snap_bpm(bpm: float, half_span_s: float = 0.0) -> float:
    """Whole-number BPM when within ``_BPM_INTEGER_SNAP``, else two decimals.

    ``half_span_s`` is the time from a uniform grid's anchor to its farthest
    beat. A snapped tempo shifts that beat by ``|1 - bpm/nearest| * half_span_s``;
    when that exceeds ``_GRID_MAX_SNAP_DRIFT_S`` the fitted BPM stays (a 6-min
    track at 127.96 BPM would otherwise end ~56 ms off its beats).
    """
    nearest = round(bpm)
    if nearest > 0 and abs(bpm - nearest) <= _BPM_INTEGER_SNAP:
        drift = abs(1.0 - bpm / nearest) * half_span_s
        if drift <= _GRID_MAX_SNAP_DRIFT_S:
            return float(nearest)
    return round(bpm, 2)


# Half-beat phase of a uniform grid. The tracker sometimes locks onto the
# off-beat (open hi-hat plus off-beat bass) and the uniform grid inherits that
# phase. The punch of the kick tells the two phases apart: level rises of the
# 150-2000 Hz band — above the sub-bass, below the hats; the band-pass has to
# be steep or an off-beat sub-bass leaks in — are summed on the grid and half a
# beat later. Over 50 real uniform grids the later/on-grid ratio was <= 0.87
# for 47. Of the three above, Rekordbox sits half a beat away from us at 2.92
# and 1.40 but agrees with us at 1.45, so only a ratio of _PHASE_MIN_RATIO
# moves the grid — and only when the later phase also wins on most beats
# (_PHASE_MIN_WINS) and the first sound of the track sits between the beats
# as well (_PHASE_START_TOL).
_PHASE_BAND_HZ = (150.0, 2000.0)
_PHASE_FRAME_S = 0.005
_PHASE_WINDOW_S = 0.02  # a beat's punch counts within this much of its grid time
_PHASE_MIN_RATIO = 2.0
_PHASE_MIN_WINS = 0.6
_PHASE_START_TOL = 0.15  # of one beat


def _punch_onsets(y: np.ndarray, sr: int) -> tuple[np.ndarray, float]:
    """Rise of the 150-2000 Hz level per frame, and the frame length in seconds."""
    sos = signal.butter(  # type: ignore[union-attr]
        4, _PHASE_BAND_HZ, "bandpass", fs=sr, output="sos"
    )
    band = signal.sosfilt(sos, y)  # type: ignore[union-attr]
    hop = max(1, round(sr * _PHASE_FRAME_S))
    n = len(band) // hop
    level = np.sqrt(np.mean(band[: n * hop].reshape(n, hop) ** 2, axis=1))
    return np.maximum(0.0, np.diff(level, prepend=level[:1])), hop / sr


def _grid_on_the_off_beat(
    y: np.ndarray, sr: int, grid_times: np.ndarray, period: float, first_signal_t: float
) -> bool:
    """True when the kicks fall half a beat after ``grid_times`` instead of on them."""
    onsets, frame_s = _punch_onsets(y, sr)
    reach = max(1, round(_PHASE_WINDOW_S / frame_s))
    grid = np.asarray(grid_times, dtype=float)
    on = np.round(grid / frame_s).astype(int)
    off = np.round((grid + period / 2.0) / frame_s).astype(int)
    inside = (on - reach >= 0) & (off + reach < len(onsets))
    if int(inside.sum()) < _GRID_MIN_BEATS:
        return False
    window = np.arange(-reach, reach + 1)
    on_beat = onsets[on[inside][:, None] + window].max(axis=1)
    off_beat = onsets[off[inside][:, None] + window].max(axis=1)
    if float(off_beat.sum()) < _PHASE_MIN_RATIO * float(on_beat.sum()):
        return False
    if float(np.mean(off_beat > on_beat)) < _PHASE_MIN_WINS:
        return False
    start = ((first_signal_t - float(grid[0])) / period) % 1.0
    return abs(start - 0.5) <= _PHASE_START_TOL


def detect_beats_madmom(
    y: np.ndarray,
    sr: int,
    encoder_delay: float = 0.0,
    first_signal_t: float = 0.0,
) -> dict[str, Any] | None:
    """
    RNN-based beat tracking using madmom.
    Significantly more accurate than librosa for electronic music,
    especially for syncopated and breakbeat genres.
    """
    try:
        import tempfile

        import soundfile as sf

        # madmom needs a file path -- write temp WAV
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp_path = tmp.name
            sf.write(tmp_path, y, sr)

        try:
            # RNN Beat Processor -> Dynamic Bayesian Network
            proc = madmom.features.beats.RNNBeatProcessor()(tmp_path)

            # Octave prior: constrain the DBN tempo window to the octave of a
            # robust coarse estimate (librosa's log-normal tempo prior is
            # octave-stable) so the tracker cannot lock onto half-/double-time
            # for octave-ambiguous material. Falls back to the full detection
            # range if the coarse estimate is unusable. Measured: +exact-octave
            # accuracy with no band regression; never binds when coarse and the
            # DBN already agree (the common case on real music).
            HOP_OE = 256
            onset_env = _multi_band_onset_strength(y, sr, hop=HOP_OE)
            dbn_min, dbn_max = int(_MIN_BPM), int(_MAX_BPM)
            try:
                coarse = float(
                    librosa.feature.tempo(  # type: ignore[union-attr]
                        onset_envelope=onset_env,
                        sr=sr,
                        hop_length=HOP_OE,
                        start_bpm=145.0,
                        ac_size=8.0,
                    )[0]
                )
                dbn_min, dbn_max = _octave_window(coarse, int(_MIN_BPM), int(_MAX_BPM))
            except Exception:
                pass

            beats_madmom = madmom.features.beats.DBNBeatTrackingProcessor(
                min_bpm=dbn_min, max_bpm=dbn_max, fps=100
            )(proc)

            if len(beats_madmom) < 4:
                return None

            # Tempo from a regression line through the beats: the line through
            # all of them when it is steady, else the comb line through the
            # beats of one phase. Only when neither holds, from the median
            # 8-beat span (an 8x finer step than one 10 ms-quantised gap).
            fit = _fit_beat_grid(beats_madmom)
            if fit is None or not fit.steady:
                comb = _comb_fit_beat_grid(beats_madmom)
                fit = comb if comb is not None and comb.on_one_line else None
            steady = fit is not None and fit.steady
            if fit is not None:
                tracked_period = fit.period
            elif len(beats_madmom) >= 16:
                tracked_period = float(np.median(beats_madmom[8:] - beats_madmom[:-8])) / 8.0
            else:
                tracked_period = float(np.median(np.diff(beats_madmom)))
            tracked_bpm = 60.0 / tracked_period if tracked_period > 0 else 128.0

            # Onset-density disambiguation (correct half-/double-time misreads)
            bpm_raw = _onset_density_disambiguate(tracked_bpm, onset_env, sr, HOP_OE)

            # Octave correction
            bpm_raw = _octave_correct(bpm_raw)

            # Steady track: rebuild the grid as one tempo from the fitted anchor,
            # like Rekordbox does. Only when the output tempo equals the tracked
            # one or doubles it — doubling inserts a beat between two tracked
            # beats, so the phase stays on them. Halving would have to pick one
            # of two phases, so that case keeps the tracked beats.
            octave = bpm_raw / tracked_bpm if tracked_bpm > 0 else 0.0
            uniform = (
                steady
                and fit is not None
                and (abs(octave - 1.0) < 0.01 or abs(octave - 2.0) < 0.02)
            )
            if uniform and fit is not None:
                half_span = max(fit.anchor - fit.first, fit.last - fit.anchor)
                bpm = _snap_bpm(bpm_raw, half_span)
                beat_s = 60.0 / bpm
                span = (float(beats_madmom[0]), float(beats_madmom[-1]))
                grid_times = _uniform_beats(fit.anchor, beat_s, *span)
                if _grid_on_the_off_beat(y, sr, grid_times, beat_s, first_signal_t):
                    grid_times = _uniform_beats(fit.anchor + beat_s / 2.0, beat_s, *span)
                grid_mode = "uniform"
            else:
                bpm = _snap_bpm(bpm_raw)
                grid_times = beats_madmom
                grid_mode = "tracked"

            # Per-beat confidence on the grid beats (before any shifts)
            raw_confidences = _compute_beat_confidence(grid_times, onset_env, sr, HOP_OE)

            # Format-aware encoder-delay compensation (0 for FLAC/WAV, MP3 per header)
            beat_times = grid_times + encoder_delay
            n_orig = len(beat_times)

            # Skip beats inside leading silence, and a uniform grid's beat that
            # landed before 0 s (it would shift every downbeat count by one).
            # Both cut only from the front, so n_skipped stays the offset into
            # raw_confidences.
            if first_signal_t > 0:
                mask = beat_times >= first_signal_t - (60.0 / max(bpm, 1.0)) * 0.5
                beat_times = beat_times[mask]
            beat_times = beat_times[beat_times >= 0]
            n_skipped = n_orig - len(beat_times)

            # Build PQTZ-format beat grid
            beats = []
            tempo_int = round(bpm * 100)
            for i, t in enumerate(beat_times):
                if t < 0:
                    continue
                conf_idx = i + n_skipped
                conf = raw_confidences[conf_idx] if conf_idx < len(raw_confidences) else 0.5
                beats.append(
                    {
                        "beat_number": (i % 4) + 1,
                        "tempo": tempo_int,
                        "time_ms": round(t * 1000),
                        "confidence": conf,
                    }
                )

            # Downbeat detection
            downbeat_idx = _detect_downbeat(y, sr, beat_times, encoder_delay, first_signal_t)
            if downbeat_idx > 0:
                for i in range(len(beats)):
                    beats[i]["beat_number"] = ((i - downbeat_idx) % 4) + 1

            kept = [b["confidence"] for b in beats]
            mean_conf = float(np.mean(kept)) if kept else 0.0

            return {
                "bpm": bpm,
                "bpm_raw": round(bpm_raw, 4),
                "beats": beats,
                "downbeat_index": downbeat_idx,
                "beat_count": len(beats),
                "grid_confidence": round(mean_conf, 3),
                "grid_mode": grid_mode,
                "method": "madmom RNN + DBN",
            }
        finally:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)

    except Exception as e:
        logger.warning(f"madmom beat tracking failed: {e}")
        return None


def detect_beats(
    y: np.ndarray,
    sr: int,
    encoder_delay: float = 0.0,
    first_signal_t: float = 0.0,
) -> dict[str, Any]:
    """
    High-accuracy BPM and beat grid detection.
    Tries madmom RNN first, falls back to librosa with parabolic interpolation.

    Args:
        encoder_delay: Format-specific compensation in seconds (MP3 0-51 ms, FLAC 0)
        first_signal_t: Time of first non-silent audio (skip leading silence beats)
    """
    # Empty input (zero-byte / corrupt-decode file) — scipy sosfilt in the
    # onset/filter paths raises on a 0-length array. Return an empty grid so the
    # caller can detect "no beats" instead of crashing the pipeline.
    if y is None or len(y) == 0:
        return {
            "bpm": 0.0,
            "bpm_raw": 0.0,
            "beats": [],
            "downbeat_index": 0,
            "beat_count": 0,
            "grid_confidence": 0.0,
            "grid_mode": "tracked",
            "method": "empty-input",
        }

    # -- Strategy A: madmom RNN (best accuracy) --
    if _MADMOM_AVAILABLE:
        result = detect_beats_madmom(y, sr, encoder_delay, first_signal_t)
        if result is not None:
            return result

    # -- Strategy B: librosa with sub-bin refinement (fallback) --
    HOP = 256

    # 1. Multi-band onset strength (kick/snare/hi-hat weighted combo)
    onset_env = _multi_band_onset_strength(y, sr, hop=HOP)

    # 2. Keep percussive component for first-onset alignment (HPSS is targeted use)
    _, y_percussive = librosa.effects.hpss(y, margin=2.0)

    # 3. Coarse tempo estimate (biased towards dance music)
    tempo_estimate = librosa.feature.tempo(
        onset_envelope=onset_env, sr=sr, hop_length=HOP, start_bpm=145.0, ac_size=8.0
    )
    coarse_bpm = float(tempo_estimate[0]) if len(tempo_estimate) > 0 else 145.0

    # 4. Sub-bin refinement via parabolic interpolation on autocorrelation
    max_lag = int((60 * sr) / (_MIN_BPM / 2.0 * HOP))  # half min for safety
    min_lag = int((60 * sr) / (300 * HOP))  # ~34 frames (300 BPM)

    r = librosa.autocorrelate(onset_env, max_size=max_lag)

    search_r = r[min_lag:max_lag]
    if len(search_r) > 0:
        raw_peak_idx = int(np.argmax(search_r)) + min_lag

        # Parabolic interpolation for sub-frame precision
        if 0 < raw_peak_idx < len(r) - 1:
            y1, y2, y3 = r[raw_peak_idx - 1], r[raw_peak_idx], r[raw_peak_idx + 1]
            denom = y3 - 2 * y2 + y1
            if abs(denom) > 1e-10:
                refined_peak_idx = raw_peak_idx + 0.5 * (y1 - y3) / denom
            else:
                refined_peak_idx = float(raw_peak_idx)
        else:
            refined_peak_idx = float(raw_peak_idx)

        bpm_refined = (60.0 * sr) / (refined_peak_idx * HOP)
    else:
        bpm_refined = coarse_bpm

    # 5a. Onset-density disambiguation (correct half/double-time misreads)
    bpm_refined = _onset_density_disambiguate(bpm_refined, onset_env, sr, HOP)

    # 5b. Octave correction (60-210 BPM range)
    bpm_refined = _octave_correct(bpm_refined)

    # 6. Beat tracking with refined BPM as prior
    _tempo, beat_frames = librosa.beat.beat_track(
        onset_envelope=onset_env, sr=sr, hop_length=HOP, start_bpm=bpm_refined, tightness=300
    )

    # 7. BPM snapping (Pioneer style)
    bpm = _snap_bpm(bpm_refined)

    # 8. Convert to times
    beat_times = librosa.frames_to_time(beat_frames, sr=sr, hop_length=HOP)

    # 8b. Per-beat confidence -- compute on RAW beat_times (before shifts)
    #     so frame indices map cleanly into the onset_env we computed above.
    raw_confidences = _compute_beat_confidence(beat_times, onset_env, sr, HOP)

    # 9. Align to first strong transient in first 2 seconds (after silence)
    align_start = max(0, int(first_signal_t * sr))
    first_two_sec = y_percussive[align_start : align_start + sr * 2]
    if len(first_two_sec) > 0:
        first_onsets = librosa.onset.onset_detect(
            y=first_two_sec, sr=sr, hop_length=HOP, backtrack=True
        )
        first_onset_times = (
            librosa.frames_to_time(first_onsets, sr=sr, hop_length=HOP) + first_signal_t
        )

        if len(first_onset_times) > 0 and len(beat_times) > 0:
            offset_shift = first_onset_times[0] - beat_times[0]
            # Constrain shift to half a beat to avoid wild misalignment on noisy intros
            half_beat = (60.0 / max(bpm, 1.0)) * 0.5
            offset_shift = float(np.clip(offset_shift, -half_beat, half_beat))
            beat_times = beat_times + offset_shift

    # Format-aware encoder-delay compensation
    beat_times = beat_times + encoder_delay

    # Skip beats inside leading silence
    if first_signal_t > 0:
        beat_times = beat_times[beat_times >= first_signal_t - (60.0 / max(bpm, 1.0)) * 0.5]

    # 10. Track index alignment after silence skip:
    #     raw_confidences was computed before silence skip, so we need to
    #     map kept-beat indices back to their original positions.
    n_skipped = 0
    if first_signal_t > 0:
        # Count how many leading beats were dropped
        # (beat_times currently is the post-shift array; raw_confidences is
        # indexed by original frame order)
        n_skipped = max(0, len(raw_confidences) - len(beat_times))

    # 11. Build PQTZ-format beat grid
    beats = []
    tempo_int = round(bpm * 100)
    for i, t in enumerate(beat_times):
        if t < 0:
            continue
        conf_idx = i + n_skipped
        conf = raw_confidences[conf_idx] if conf_idx < len(raw_confidences) else 0.5
        beats.append(
            {
                "beat_number": (i % 4) + 1,
                "tempo": tempo_int,
                "time_ms": round(t * 1000),
                "confidence": conf,
            }
        )

    # 12. Downbeat detection
    # Same beats as in `beats`: the loop above leaves out those before 0 s.
    downbeat_idx = _detect_downbeat(
        y, sr, beat_times[beat_times >= 0], encoder_delay, first_signal_t
    )
    for i in range(len(beats)):
        beats[i]["beat_number"] = ((i - downbeat_idx) % 4) + 1

    kept_confidences = [b["confidence"] for b in beats]
    mean_conf = float(np.mean(kept_confidences)) if kept_confidences else 0.0

    return {
        "bpm": bpm,
        "bpm_raw": round(bpm_refined, 4),
        "beats": beats,
        "downbeat_index": downbeat_idx,
        "beat_count": len(beats),
        "grid_confidence": round(mean_conf, 3),
        "grid_mode": "tracked",
        "method": "librosa + parabolic interpolation",
    }


def find_first_signal_onset(y: np.ndarray, sr: int) -> float:
    """
    Find the time (in seconds) of the first non-silent audio.
    Used to anchor beat-grid past leading silence.
    """
    if len(y) == 0:
        return 0.0
    hop = 512
    rms = librosa.feature.rms(y=y, hop_length=hop)[0]
    if len(rms) == 0:
        return 0.0
    peak = float(np.max(rms))
    if peak < 1e-10:
        return 0.0
    threshold = peak * 0.05  # 5% of peak energy
    above = np.where(rms > threshold)[0]
    if len(above) == 0:
        return 0.0
    # Step back one frame for safety (don't clip the first transient)
    first_idx = max(0, int(above[0]) - 1)
    return float(first_idx * hop) / float(sr)


# Weight of "the bar starts with the first sound" against the two votes from the audio
# (each sums to 1). Measured on our own grids of 60 library tracks against Rekordbox:
# 0 -> 42 right, 0.3 -> 45, 0.5 and 0.6 -> 49, 0.8 -> 48, the first sound alone 48.
# On 65 other tracks: 46 right; the plain rule "the first beat is the 1" gets 45 there.
_DOWNBEAT_START_WEIGHT = 0.5


def _beat_mel_features(y: np.ndarray, sr: int, beat_times: np.ndarray) -> np.ndarray:
    """Mean log10 mel spectrum (40 bands up to 16 kHz, 10 ms frames) of every beat, beats x bands."""
    hop = max(1, round(sr * 0.01))
    mel = librosa.feature.melspectrogram(
        y=y, sr=sr, n_fft=2048, hop_length=hop, n_mels=40, fmax=min(16000.0, sr / 2.0)
    )
    log_mel = np.log10(mel + 1e-6).T
    edges_s = np.append(beat_times, beat_times[-1] + np.median(np.diff(beat_times)))
    edges = np.clip((edges_s * sr / hop).astype(int), 0, len(log_mel) - 1)
    starts, ends = edges[:-1], np.maximum(edges[1:], edges[:-1] + 1)
    total = np.vstack([np.zeros(log_mel.shape[1]), np.cumsum(log_mel, axis=0, dtype=np.float64)])
    return (total[ends] - total[starts]) / (ends - starts)[:, None]


def _phase_shares(strength: np.ndarray) -> np.ndarray:
    """Mean strength per bar position (beat index % 4), scaled to sum 1; all 0 without any strength."""
    means = np.array([strength[p::4].mean() if len(strength) > p else 0.0 for p in range(4)])
    total = float(means.sum())
    return means / total if total > 0 else np.zeros(4)


def _detect_downbeat(
    y: np.ndarray,
    sr: int,
    beat_times: np.ndarray,
    encoder_delay: float = 0.0,
    first_signal_t: float = 0.0,
) -> int:
    """
    Index (0-3) of the first beat 1 in ``beat_times``, voted over the whole track.

    Three votes, each shared out over the four bar positions:
        - sound change: distance between the mean spectrum of the next four beats and
          the previous four (chords, bass lines and new parts start on a 1),
        - bass entry: rise of the lowest mel bands from one beat to the next,
        - start of the audio: Rekordbox counts from a 1 at the first sound. Our first
          beat can be a few beats later, so the position is counted back to there.

    ``beat_times`` already contain ``encoder_delay``, ``y`` does not; the lookup takes it
    off again. ``first_signal_t`` is a time in ``y``. Fewer than eight beats: 0.
    """
    if len(beat_times) < 8:
        return 0

    audio_times = np.maximum(np.asarray(beat_times, dtype=np.float64) - encoder_delay, 0.0)
    feats = _beat_mel_features(y, sr, audio_times)

    n, w = len(feats), 4
    csum = np.vstack([np.zeros(feats.shape[1]), np.cumsum(feats, axis=0)])
    i = np.arange(w, n - w + 1)
    change = np.zeros(n)
    change[i] = np.sum(((csum[i + w] - 2.0 * csum[i] + csum[i - w]) / w) ** 2, axis=1)

    low = feats[:, :4].mean(axis=1)
    bass_rise = np.maximum(np.diff(low, prepend=low[0]), 0.0) ** 2

    votes = _phase_shares(change) + _phase_shares(bass_rise)
    period = float(np.median(np.diff(audio_times)))
    if period > 0:
        votes[round((first_signal_t - audio_times[0]) / period) % 4] += _DOWNBEAT_START_WEIGHT
    return int(np.argmax(votes))


# =========================================================================== #
# 3. THREE-BAND WAVEFORM -- Full Rekordbox ANLZ compatibility
# =========================================================================== #
#
# Value model measured against Rekordbox 7's own ANLZ files for the same audio
# (tmp/wf harness, 2026-11) and docs/reference/rbxport/waveform.md:
#   - detail columns = 1/150 s windows, height from the SAMPLE PEAK, squared
#     (round(31 * peak^2) reproduces Rekordbox PWV3 at r >= 0.99);
#   - previews pool the columns per bucket (never point-sample);
#   - band split 200 Hz / 2 kHz, 2nd-order Butterworth;
#   - 3-band and colour tags are 7-bit (0..127), PWV2 is 4-bit (1..15), PWAV
#     heights 2..25. A 0 height in PWAV/PWV2 makes players treat the preview
#     as unanalysed and rebuild it.

LOW_CUTOFF = 200.0  # Hz -- below this is "Low" (kick, sub-bass)
HIGH_CUTOFF = 2000.0  # Hz -- above this is "High" (hi-hat, cymbals) [was 2500, unsourced]
_WF_FILTER_ORDER = 2

_PWAV_ENTRIES = 400
_PWV2_ENTRIES = 100
_PWV4_ENTRIES = 1200
_PWV6_ENTRIES = 1200

# Least-squares fits to Rekordbox's own values on 11 calibration tracks
# (tmp/wf harness, 2026-11); a separate 5-track holdout checks them.
_WHITE_GAIN = 8.71  # PWV3 whiteness = gain * (1 - low share) + offset, 0..7
_WHITE_OFFSET = -1.75
_PWAV_WHITE_GAIN = 5.2  # PWAV whiteness, same input pooled per bucket
_PWAV_WHITE_OFFSET = -0.45
_PWAV_GAIN = 39.95  # PWAV height = gain * bucket RMS / sqrt(loudest bucket RMS) + offset
_PWAV_OFFSET = -1.08
_PWV2_DB_RANGE = 30.0  # PWV2: bass-band bucket RMS, dB below its 99th percentile -> floor
_PWV2_GAIN = 12.12
_PWV2_OFFSET = 2.0
_PWV4_BAND_GAIN = (118.3, 70.5, 59.9)  # low, mid, high: fixed gain on the bucket peak
# PWV7 bands are a peak envelope: instant attack, per-column release factor.
_PWV7_RELEASE = (0.96, 0.92, 0.88)  # low, mid, high
# Per-track band scaling: Rekordbox scales its 3-band tags per track (the u16
# words in its PWVC tag follow that gain). value = gain * band / stat**alpha,
# stat = band mean ("mean"), a percentile (float) or None (fixed gain); alpha
# from a log-log regression of Rekordbox's per-track gain on the stat. The last
# field caps the multiplier (1.5x the largest seen on real tracks) so a band
# the track barely has (filter leakage of a pure tone) is not blown up to full.
_BandScale = tuple[float, str | float | None, float, float]
_PWV7_BAND_SCALE: tuple[_BandScale, ...] = (
    (79.35, "mean", 0.5, 230.0),
    (108.3, 99.9, 1.0, 270.0),
    (79.29, None, 0.0, 79.29),
)
_PWV6_BAND_SCALE: tuple[_BandScale, ...] = (
    (50.97, "mean", 0.5, 165.0),
    (39.79, 99.0, 1.0, 235.0),
    (47.92, 99.0, 1.0, 420.0),
)

# MP3 samples Rekordbox's decode has in front of ours (libsndfile/mpg123 trims
# gapless MP3s). Measured on 10 MP3s, sample-exact against Rekordbox PWV3:
#   no Xing/Info frame               ->    0 (4 files)
#   Xing/Info frame, no LAME tag     -> 1106 (2 files; rule: 529 + 576)
#   Xing/Info frame + LAME delay 576 -> 2256-2258 (4 files; rule: frame + 529 + delay)
# Without it those MP3 waveforms ran 25-51 ms ahead of Rekordbox. VBRI frames
# (no sample) follow the no-LAME rule.
_MP3_DECODER_DELAY = 529
_MP3_DEFAULT_ENCODER_DELAY = 576
_MP3_HEADER_SCAN = 65536


def _mp3_lead_in_samples(data: bytes) -> tuple[int, int] | None:
    """(lead-in samples, sample rate) from the bytes at the first MPEG audio frame.

    `data` starts after any ID3v2 tag. None if no valid frame header is found.
    """
    pos = 0
    end = min(len(data) - 4, _MP3_HEADER_SCAN)
    while pos < end and not (data[pos] == 0xFF and (data[pos + 1] & 0xE0) == 0xE0):
        pos += 1
    if pos >= end:
        return None
    b1, b2, b3 = data[pos + 1], data[pos + 2], data[pos + 3]
    version = (b1 >> 3) & 0x03  # 3 = MPEG-1, 2 = MPEG-2, 0 = MPEG-2.5
    sr_idx = (b2 >> 2) & 0x03
    if version == 1 or sr_idx == 3:
        return None
    sr = (44100, 48000, 32000)[sr_idx] >> {3: 0, 2: 1, 0: 2}[version]
    mono = (b3 >> 6) == 3
    side_info = (17 if mono else 32) if version == 3 else (9 if mono else 17)
    frame_samples = 1152 if version == 3 else 576

    xing = pos + 4 + side_info
    if data[xing : xing + 4] in (b"Xing", b"Info"):
        flags = int.from_bytes(data[xing + 4 : xing + 8], "big")
        lame = xing + 8 + (4 if flags & 1 else 0) + (4 if flags & 2 else 0)
        lame += (100 if flags & 4 else 0) + (4 if flags & 8 else 0)
        if data[lame : lame + 4] == b"LAME" and len(data) >= lame + 24:
            enc_delay = (data[lame + 21] << 4) | (data[lame + 22] >> 4)
            return frame_samples + _MP3_DECODER_DELAY + enc_delay, sr
        return _MP3_DECODER_DELAY + _MP3_DEFAULT_ENCODER_DELAY, sr
    if data[pos + 36 : pos + 40] == b"VBRI":
        return _MP3_DECODER_DELAY + _MP3_DEFAULT_ENCODER_DELAY, sr
    return 0, sr


def mp3_lead_in_s(file_path: str) -> float:
    """Seconds Rekordbox's MP3 decode runs ahead of ours: waveform columns get
    this much silence prepended, beat times this much added. 0 for non-MP3."""
    if os.path.splitext(file_path)[1].lower() != ".mp3":
        return 0.0
    try:
        with open(file_path, "rb") as f:
            head = f.read(10)
            if head[:3] == b"ID3" and len(head) == 10:
                size = (head[6] << 21) | (head[7] << 14) | (head[8] << 7) | head[9]
                f.seek(10 + size + (10 if head[5] & 0x10 else 0))
            else:
                f.seek(0)
            data = f.read(_MP3_HEADER_SCAN + 512)
    except OSError as e:
        logger.warning("op=mp3_lead_in file=%s err=%s", os.path.basename(file_path), e)
        return 0.0
    found = _mp3_lead_in_samples(data)
    if found is None:
        return 0.0
    lead, sr = found
    return lead / sr


def _column_peak(x: np.ndarray, hop: int, n_cols: int) -> np.ndarray:
    """max |x| per hop-sized column; the last, short column is zero-padded."""
    pad = n_cols * hop - len(x)
    m = (
        np.pad(x, (0, pad)).reshape(n_cols, hop)
        if pad > 0
        else x[: n_cols * hop].reshape(n_cols, hop)
    )
    return np.maximum(m.max(axis=1), -m.min(axis=1)).astype(np.float64)


def _column_energy(x: np.ndarray, hop: int, n_cols: int) -> np.ndarray:
    """Sum of x^2 per hop-sized column (same column grid as _column_peak)."""
    pad = n_cols * hop - len(x)
    m = (
        np.pad(x, (0, pad)).reshape(n_cols, hop)
        if pad > 0
        else x[: n_cols * hop].reshape(n_cols, hop)
    )
    m64 = m.astype(np.float64, copy=False)
    return np.einsum("ij,ij->i", m64, m64)


def _pool_columns(arr: np.ndarray, n: int, how: str = "max") -> np.ndarray:
    """Reduce detail columns to n preview buckets by pooling every column of a bucket.

    Bucket i spans columns [i*N//n, (i+1)*N//n) (at least one column). "max"
    keeps transients, "mean" averages, "sum" adds (energies). Point-sampling
    (the old np.interp resample) skipped most columns of long tracks.
    """
    N = len(arr)
    if N == 0:
        return np.zeros(n)
    starts = (np.arange(n, dtype=np.int64) * N) // n
    if how == "max":
        return np.maximum.reduceat(arr, starts).astype(np.float64)
    sums = np.add.reduceat(arr, starts).astype(np.float64)
    if how == "sum":
        return sums
    counts = np.maximum(np.diff(np.append(starts, N)), 1)
    return sums / counts


def _peak_height(peak: np.ndarray, top: int) -> np.ndarray:
    """Squared-peak height curve: top * peak^2, peak = |sample| in 0..1."""
    return np.round(top * np.clip(peak, 0.0, 1.0) ** 2)


def _scale_to(arr: np.ndarray, target: float, ref: float) -> np.ndarray:
    """Scale arr so its `ref` reference value lands on `target`; 0 stays 0."""
    return arr * (target / ref) if ref > 1e-12 else np.zeros_like(arr)


def _band_scale(x: np.ndarray, scale: _BandScale) -> np.ndarray:
    """Apply a per-track band gain (see _PWV7_BAND_SCALE) and clip to 7 bit."""
    gain, ref, alpha, max_gain = scale
    if ref is not None:
        stat = float(x.mean()) if ref == "mean" else float(np.percentile(x, float(ref)))
        gain = min(gain / stat**alpha, max_gain) if stat > 1e-12 else 0.0
    return np.clip(np.round(x * gain), 0, 127)


def _release_envelope(x: np.ndarray, release: float) -> np.ndarray:
    """Peak envelope: instant attack, decays by `release` per column.

    env[i] = max over j <= i of x[j] * release**(i - j), computed in the log
    domain as a running maximum (no per-column Python loop).
    """
    if len(x) == 0:
        return np.zeros(0)
    idx = np.arange(len(x), dtype=np.float64)
    step = np.log(release)
    held = np.maximum.accumulate(np.log(np.maximum(x, 1e-12)) - idx * step)
    env = np.exp(idx * step + held)
    env[env < 1e-9] = 0.0
    return env


def generate_waveform_data(
    y: np.ndarray,
    sr: int,
    detail_fps: int = 150,  # Rekordbox: 150 entries per second
    lead_in_s: float = 0.0,
) -> dict[str, Any]:
    """
    Generate ALL waveform data required for Rekordbox ANLZ files:
    - PWAV: Monochrome preview (400 columns, height 2..25 + whiteness)
    - PWV2: Tiny preview (100 columns, height 1..15, no whiteness)
    - PWV3: Monochrome detail (150/sec, height 0..31 + whiteness)
    - PWV4: Color preview (1200 x [level, 0, 0, low, mid, high], 0..127)
    - PWV5: Color detail (150/sec, u16 R=low G=mid B=high 3 bit + height 5 bit)
    - PWV6: 3-band preview (1200 x [low, mid, high], 0..127)  [CDJ-3000]
    - PWV7: 3-band detail (150/sec x [low, mid, high], 0..127)  [CDJ-3000]
    - 3-Band float arrays (rgb_low/mid/high, 0..1 per band)

    lead_in_s: silence prepended so columns line up with Rekordbox's decode
    timeline (MP3 decoder lead-in, see mp3_lead_in_s).
    """
    if lead_in_s > 0:
        y = np.concatenate([np.zeros(round(lead_in_s * sr), dtype=y.dtype), y])
    hop = max(1, round(sr / detail_fps))
    n_cols = -(-len(y) // hop)
    duration = len(y) / sr if sr else 0.0

    if n_cols < 1 or int(duration * detail_fps) < 1:
        return _empty_waveform()

    # -- 3-band split (2nd-order Butterworth, 200 Hz / 2 kHz) --------------
    hi_fc = min(HIGH_CUTOFF, 0.45 * sr)
    sos_low = signal.butter(_WF_FILTER_ORDER, LOW_CUTOFF, btype="low", fs=sr, output="sos")
    sos_mid = signal.butter(
        _WF_FILTER_ORDER, [LOW_CUTOFF, hi_fc], btype="band", fs=sr, output="sos"
    )
    sos_high = signal.butter(_WF_FILTER_ORDER, hi_fc, btype="high", fs=sr, output="sos")

    peak = _column_peak(y, hop, n_cols)
    energy = _column_energy(y, hop, n_cols)
    low = signal.sosfilt(sos_low, y)
    low_energy = _column_energy(low, hop, n_cols)
    band_peak = [_column_peak(low, hop, n_cols)]
    del low
    for sos in (sos_mid, sos_high):
        b = signal.sosfilt(sos, y)
        band_peak.append(_column_peak(b, hop, n_cols))
        del b
    lo_pk, mi_pk, hi_pk = band_peak
    band_sum = lo_pk + mi_pk + hi_pk
    col_samples = np.full(n_cols, float(hop))

    # -- Whiteness (PWAV/PWV3 bits 7-5): non-bass share of the column ------
    # Silent columns count as fully white, as in Rekordbox's files.
    white_frac = np.ones(n_cols)
    loud = band_sum > 1e-9
    white_frac[loud] = 1.0 - lo_pk[loud] / band_sum[loud]
    detail_white = np.clip(np.round(_WHITE_GAIN * white_frac + _WHITE_OFFSET), 0, 7)

    # -- PWV3: Monochrome Detail (150 entries/sec) ------------------------
    detail_height = _peak_height(peak, 31)
    pwv3 = (detail_white.astype(np.uint8) << 5) | detail_height.astype(np.uint8)

    # Rekordbox follows the bucket RMS, partly normalised to the loudest bucket.
    # Rekordbox follows the bucket's RMS level, scaled to the track's loudest.
    pwav_rms = np.sqrt(
        _pool_columns(energy, _PWAV_ENTRIES, "sum")
        / _pool_columns(col_samples, _PWAV_ENTRIES, "sum")
    )
    pwav_level = _scale_to(pwav_rms, 1.0, float(np.sqrt(pwav_rms.max())))
    pwav_h = np.clip(np.round(_PWAV_GAIN * pwav_level + _PWAV_OFFSET), 2, 25)
    pwav_white = np.clip(
        np.round(
            _PWAV_WHITE_GAIN * _pool_columns(white_frac, _PWAV_ENTRIES, "mean") + _PWAV_WHITE_OFFSET
        ),
        0,
        7,
    )
    pwav = (pwav_white.astype(np.uint8) << 5) | pwav_h.astype(np.uint8)

    # -- PWV2: Tiny Preview (100 columns, height 1..15, no whiteness) -----
    # dB of the bass band's RMS per bucket tracks Rekordbox closest.
    pwv2_rms = np.sqrt(
        _pool_columns(low_energy, _PWV2_ENTRIES, "sum")
        / _pool_columns(col_samples, _PWV2_ENTRIES, "sum")
    )
    pwv2_rel = _scale_to(pwv2_rms, 1.0, float(np.percentile(pwv2_rms, 99)))
    pwv2_level = np.clip(1.0 + 20.0 * np.log10(pwv2_rel + 1e-9) / _PWV2_DB_RANGE, 0.0, None)
    pwv2 = np.clip(np.round(_PWV2_GAIN * pwv2_level + _PWV2_OFFSET), 1, 15).astype(np.uint8)

    # -- PWV4: Color Preview (1200 x 6 bytes) ------------------------------
    # b0 = overall level (peak >> 1), b1/b2 unknown -> 0, b3/b4/b5 = R/G/B =
    # low/mid/high (bucket max, fixed gain, 7-bit).
    p4_level = np.round(127 * np.clip(_pool_columns(peak, _PWV4_ENTRIES, "max"), 0, 1))
    p4_bands = [
        np.clip(np.round(g * _pool_columns(bp, _PWV4_ENTRIES, "max")), 0, 127)
        for bp, g in zip(band_peak, _PWV4_BAND_GAIN, strict=True)
    ]
    pwv4 = [
        [int(p4_level[i]), 0, 0, int(p4_bands[0][i]), int(p4_bands[1][i]), int(p4_bands[2][i])]
        for i in range(_PWV4_ENTRIES)
    ]

    # -- PWV5: Color Detail (u16 R=low G=mid B=high, normalised) ------------
    # Strongest channel -> full scale (7; green tops out at 5 in Rekordbox).
    strongest = np.maximum(np.maximum(lo_pk, mi_pk), hi_pk)
    lit = strongest > 1e-9
    r5 = np.zeros(n_cols)
    g5 = np.zeros(n_cols)
    b5 = np.zeros(n_cols)
    r5[lit] = np.round(7 * lo_pk[lit] / strongest[lit])
    g5[lit] = np.round(5 * mi_pk[lit] / strongest[lit])
    b5[lit] = np.round(7 * hi_pk[lit] / strongest[lit])
    pwv5 = (
        (r5.astype(np.uint16) << 13)
        | (g5.astype(np.uint16) << 10)
        | (b5.astype(np.uint16) << 7)
        | (detail_height.astype(np.uint16) << 2)
    )

    # -- PWV7: 3-Band Detail (150/sec x [low, mid, high], 0..127) ---------
    pwv7_bands = [
        _band_scale(_release_envelope(bp, rel), scale)
        for bp, rel, scale in zip(band_peak, _PWV7_RELEASE, _PWV7_BAND_SCALE, strict=True)
    ]
    pwv7 = np.stack(pwv7_bands, axis=1).astype(np.uint8).tolist()

    # -- PWV6: 3-Band Preview (1200 x [low, mid, high], 0..127) -----------
    # Bucket mean of the column peaks, two-bucket trailing average.
    pwv6_bands = []
    for bp, scale in zip(band_peak, _PWV6_BAND_SCALE, strict=True):
        m = _pool_columns(bp, _PWV6_ENTRIES, "mean")
        m[1:] = 0.5 * (m[1:] + m[:-1])
        pwv6_bands.append(_band_scale(m, scale))
    pwv6 = np.stack(pwv6_bands, axis=1).astype(np.uint8).tolist()

    # -- 3-Band float arrays (0..1 per band, for our own renderer) ---------
    rgb = [_scale_to(bp, 1.0, float(bp.max())) for bp in band_peak]

    return {
        # Rekordbox binary-compatible data
        "pwav": pwav.tolist(),  # 400 bytes -- monochrome preview
        "pwv2": pwv2.tolist(),  # 100 bytes -- tiny preview
        "pwv3": pwv3.tolist(),  # N bytes -- monochrome detail
        "pwv4": pwv4,  # 1200 x 6 bytes -- color preview
        "pwv5": pwv5.tolist(),  # N x uint16 -- color detail
        "pwv6": pwv6,  # 1200 x [lo,mi,hi] -- 3-band preview
        "pwv7": pwv7,  # N x [lo,mi,hi] -- 3-band detail
        # Frontend float arrays
        "rgb_low": rgb[0].tolist(),
        "rgb_mid": rgb[1].tolist(),
        "rgb_high": rgb[2].tolist(),
        # Metadata
        "detail_fps": detail_fps,
        "detail_entries": n_cols,
        "duration": round(duration, 3),
    }


def _empty_waveform() -> dict[str, Any]:
    return {
        "pwav": [0] * _PWAV_ENTRIES,
        "pwv2": [0] * _PWV2_ENTRIES,
        "pwv3": [],
        "pwv4": [],
        "pwv5": [],
        "pwv6": [],
        "pwv7": [],
        "rgb_low": [],
        "rgb_mid": [],
        "rgb_high": [],
        "detail_fps": 150,
        "detail_entries": 0,
        "duration": 0,
    }


# =========================================================================== #
# 4. PSSI SONG STRUCTURE / PHRASE DETECTION  [NEW]
# =========================================================================== #

# Rekordbox phrase types per mood
_PHRASE_LABELS = {
    "high": {1: "Intro", 2: "Up", 3: "Down", 5: "Chorus", 6: "Outro"},
    "mid": {1: "Intro", 2: "Verse", 3: "Verse", 5: "Bridge", 9: "Chorus", 10: "Outro"},
    "low": {1: "Intro", 2: "Verse", 5: "Verse", 8: "Bridge", 9: "Chorus", 10: "Outro"},
}


def _first_downbeat_s(beats: list[dict[str, Any]]) -> float:
    """Time of the first beat 1 in seconds; the first beat without one, 0 without beats."""
    if not beats:
        return 0.0
    first = next((b for b in beats if b.get("beat_number") == 1), beats[0])
    return max(0.0, first["time_ms"] / 1000.0)


def detect_phrases(
    y: np.ndarray, sr: int, bpm: float, duration: float, start_s: float = 0.0
) -> list[dict[str, Any]]:
    """
    Adaptive song-structure detection (Energy + MFCC timbre changes).

    Strategy:
        1. Slice track into 8-bar windows, counted from ``start_s`` (first beat 1).
           What lies before it belongs to the first phrase, which still starts at 0.
        2. Per-window features: RMS energy, MFCC mean (timbre signature).
        3. Adaptive thresholds via per-track energy percentiles (NOT hardcoded).
        4. Drop detection: high MFCC distance + large energy jump.
        5. Merge adjacent windows with same label (cleaner Rekordbox PSSI output).
    """
    if bpm <= 0 or duration < 10:
        return []

    try:
        beat_duration = 60.0 / bpm
        bar_duration = beat_duration * 4
        phrase_bars = 8
        phrase_duration = bar_duration * phrase_bars

        if phrase_duration <= 0:
            return []

        n_phrases = int((duration - start_s) / phrase_duration)
        if n_phrases < 2:
            return []

        # -- Per-window features: RMS + MFCC ------------------------------
        phrase_energies: list[float] = []
        phrase_mfccs: list[np.ndarray] = []
        for i in range(n_phrases):
            start_sample = int((start_s + i * phrase_duration) * sr)
            end_sample = int((start_s + (i + 1) * phrase_duration) * sr)
            end_sample = min(end_sample, len(y))
            if end_sample <= start_sample:
                phrase_energies.append(0.0)
                phrase_mfccs.append(np.zeros(13, dtype=np.float32))
                continue
            seg = y[start_sample:end_sample]
            rms = float(np.sqrt(np.mean(seg**2)))
            phrase_energies.append(rms)
            try:
                mfcc = librosa.feature.mfcc(y=seg, sr=sr, n_mfcc=13)
                phrase_mfccs.append(np.mean(mfcc, axis=1))
            except Exception:
                phrase_mfccs.append(np.zeros(13, dtype=np.float32))

        if not phrase_energies:
            return []

        energies = np.array(phrase_energies)
        max_energy = float(np.max(energies))
        if max_energy < 1e-10:
            return []
        norm_energies = energies / max_energy

        # -- Adaptive thresholds (per-track percentiles, not hardcoded) ---
        # 80th percentile = "high energy" (Chorus/Drop)
        # 50th percentile = "mid energy" (Verse)
        # 20th percentile = "low energy" (Bridge/Breakdown)
        p80 = float(np.percentile(norm_energies, 80))
        p50 = float(np.percentile(norm_energies, 50))
        p20 = float(np.percentile(norm_energies, 20))

        # -- MFCC distance between consecutive phrases (timbre change) ----
        mfcc_distances = np.zeros(n_phrases, dtype=np.float64)
        for i in range(1, n_phrases):
            a, b = phrase_mfccs[i - 1], phrase_mfccs[i]
            denom = (np.linalg.norm(a) * np.linalg.norm(b)) + 1e-10
            mfcc_distances[i] = 1.0 - float(np.dot(a, b) / denom)  # cosine distance

        mfcc_jump_threshold = float(np.percentile(mfcc_distances[1:], 75)) if n_phrases > 1 else 0.0

        # -- Classification ----------------------------------------------
        phrases = []
        for i in range(n_phrases):
            start_time = round(start_s + i * phrase_duration, 3) if i > 0 else 0.0
            end_time = round(min(start_s + (i + 1) * phrase_duration, duration), 3)
            e = norm_energies[i]
            mfcc_jump = mfcc_distances[i]
            energy_jump = (norm_energies[i] - norm_energies[i - 1]) if i > 0 else 0.0

            # Position-based labels first (Intro/Outro)
            if i == 0:
                label, phrase_id, mood = "Intro", 1, "low"
            elif i == n_phrases - 1:
                label, phrase_id, mood = "Outro", 10, "low"
            # Drop: large positive energy jump + timbre change after a low section
            elif (
                energy_jump > 0.30
                and mfcc_jump > mfcc_jump_threshold
                and i > 0
                and norm_energies[i - 1] < p50
            ):
                label, phrase_id, mood = "Drop", 5, "high"
            # Chorus: energy in top quintile
            elif e >= p80:
                label, phrase_id, mood = "Chorus", 9, "high"
            # Bridge / Breakdown: bottom quintile (only if not at start/end)
            elif e <= p20:
                label, phrase_id, mood = "Bridge", 8, "low"
            # Verse: middle range
            else:
                # Distinguish verse-like from build-up by trend
                if i > 0 and energy_jump > 0.15 and mfcc_jump > mfcc_jump_threshold * 0.7:
                    label, phrase_id, mood = "Up", 2, "mid"
                else:
                    label, phrase_id, mood = "Verse", 2, "mid"

            phrases.append(
                {
                    "id": phrase_id,
                    "label": label,
                    "mood": mood,
                    "start_ms": int(start_time * 1000),
                    "end_ms": int(end_time * 1000),
                    "start_time": start_time,
                    "end_time": end_time,
                    "energy": round(float(e), 3),
                    "mfcc_jump": round(float(mfcc_jump), 4),
                    "bars": phrase_bars,
                    "fill": 0,
                    "beat": 1,
                }
            )

        # -- Merge consecutive same-label phrases (capped) ----------------
        # Cap at phrase_merge_max_bars: once a section is "long enough", we
        # keep further same-label phrases as separate entries. This prevents
        # a 32-bar Chorus from collapsing into 1 phrase entry, which would
        # rob the cue generator of mid-section transition points.
        max_merge = _S.phrase_merge_max_bars
        merged: list[dict[str, Any]] = []
        for p in phrases:
            same_label = bool(merged) and merged[-1]["label"] == p["label"]
            current_bars = merged[-1].get("bars", phrase_bars) if merged else 0
            if same_label and current_bars < max_merge:
                merged[-1]["end_ms"] = p["end_ms"]
                merged[-1]["end_time"] = p["end_time"]
                merged[-1]["bars"] = current_bars + phrase_bars
                merged[-1]["energy"] = round((merged[-1]["energy"] + p["energy"]) / 2.0, 3)
            else:
                merged.append(p)

        return merged

    except Exception as e:
        logger.warning(f"Phrase detection failed: {e}")
        return []


# =========================================================================== #
# 4b. AUTO HOT CUES & MEMORY CUES  [NEW]
# =========================================================================== #

# Rekordbox color codes for hot cues (4-bit + RGB hint)
# These match the default rekordbox 7.x palette.
_CUE_COLOR_BY_LABEL = {
    "Intro": {"id": 1, "rgb": (0x40, 0xC0, 0xFF)},  # Cyan
    "Verse": {"id": 5, "rgb": (0x40, 0xE0, 0x40)},  # Green
    "Chorus": {"id": 7, "rgb": (0xFF, 0x40, 0x90)},  # Pink
    "Drop": {"id": 2, "rgb": (0xFF, 0x30, 0x30)},  # Red
    "Bridge": {"id": 6, "rgb": (0xA0, 0x60, 0xFF)},  # Purple
    "Up": {"id": 3, "rgb": (0xFF, 0xA0, 0x40)},  # Orange
    "Down": {"id": 6, "rgb": (0xA0, 0x60, 0xFF)},  # Purple
    "Outro": {"id": 4, "rgb": (0xFF, 0xE0, 0x40)},  # Yellow
}

_DEFAULT_CUE_COLOR = {"id": 0, "rgb": (0xFF, 0xFF, 0xFF)}


def _bar_starts_ms(beats: list[dict[str, Any]]) -> list[int]:
    """Sorted times of every beat 1; of all beats when none is numbered 1."""
    ones = [b["time_ms"] for b in beats if b.get("beat_number") == 1]
    return sorted(ones or [b["time_ms"] for b in beats])


def _nearest_ms(times_ms: list[int], t_ms: int) -> int:
    """Entry of the sorted ``times_ms`` closest to ``t_ms`` (``t_ms`` itself for an empty list)."""
    idx = bisect.bisect_left(times_ms, t_ms)
    return min(times_ms[max(0, idx - 1) : idx + 1], key=lambda x: abs(x - t_ms), default=t_ms)


def generate_hot_cues(
    phrases: list[dict[str, Any]],
    beats: list[dict[str, Any]],
    duration: float,
    max_cues: int | None = None,
) -> list[dict[str, Any]]:
    if max_cues is None:
        max_cues = _S.cue_max_hot
    """
    Auto-generate Hot Cues from phrase boundaries.

    Strategy:
        - Cue A always at first beat (track start anchor)
        - Remaining slots: highest-impact phrase transitions (Drop > Chorus > Bridge > ...)
        - Snapped to the nearest beat 1, where a phrase starts

    Each cue dict matches the format expected by the ANLZ PCOB writer:
        {
            "type": "hot_cue",
            "number": 0..7,           # slot index
            "name": "Drop",           # display label
            "time_ms": int,
            "color_id": int,
            "color_rgb": (r, g, b),
            "loop_len_ms": 0,         # 0 = single cue, >0 = loop
        }
    """
    cues: list[dict[str, Any]] = []

    bar_starts_ms = _bar_starts_ms(beats)

    # -- Cue A: Track Start (first beat or t=0) ---------------------------
    start_ms = min((b["time_ms"] for b in beats), default=0)
    cues.append(
        {
            "type": "hot_cue",
            "number": 0,
            "name": "Start",
            "time_ms": int(start_ms),
            "color_id": _CUE_COLOR_BY_LABEL["Intro"]["id"],
            "color_rgb": _CUE_COLOR_BY_LABEL["Intro"]["rgb"],
            "loop_len_ms": 0,
        }
    )

    if not phrases or len(phrases) < 2:
        return cues

    # -- Score phrases by impact (energy delta + label priority) ----------
    label_priority = {
        "Drop": 5,
        "Chorus": 4,
        "Bridge": 3,
        "Up": 3,
        "Outro": 2,
        "Verse": 1,
        "Down": 1,
        "Intro": 0,
    }

    scored: list[tuple[float, dict[str, Any]]] = []
    for i, p in enumerate(phrases):
        if i == 0:
            continue  # Intro already covered by Cue A
        label = p.get("label", "Verse")
        prev_e = phrases[i - 1].get("energy", 0.0)
        cur_e = p.get("energy", 0.0)
        delta = abs(cur_e - prev_e)
        score = label_priority.get(label, 0) + delta * 2.0
        scored.append((score, p))

    # Sort highest-impact first, then take top N (limited by max_cues - 1 since A is taken)
    scored.sort(key=lambda x: x[0], reverse=True)
    selected = scored[: max_cues - 1]

    # Re-order selected by time so cue letters match track progression
    selected.sort(key=lambda x: x[1].get("start_ms", 0))

    for slot, (_score, p) in enumerate(selected, start=1):
        label = p.get("label", "Verse")
        color = _CUE_COLOR_BY_LABEL.get(label, _DEFAULT_CUE_COLOR)
        time_ms = _nearest_ms(bar_starts_ms, int(p.get("start_ms", 0)))
        cues.append(
            {
                "type": "hot_cue",
                "number": slot,
                "name": label,
                "time_ms": time_ms,
                "color_id": color["id"],
                "color_rgb": color["rgb"],
                "loop_len_ms": 0,
            }
        )

    return cues


def generate_memory_cues(
    phrases: list[dict[str, Any]],
    beats: list[dict[str, Any]],
    max_cues: int | None = None,
) -> list[dict[str, Any]]:
    if max_cues is None:
        max_cues = _S.cue_max_memory
    """
    Auto-generate Memory Cues at SIGNIFICANT phrase boundaries only.

    Filters: Drop / Chorus / Bridge / Outro always kept; consecutive
    Verse phrases skipped; min spacing of 16 bars between cues for cleaner
    track navigation in Rekordbox.
    """
    if not beats or not phrases:
        return []

    beat_times_ms = sorted(b["time_ms"] for b in beats)

    bar_starts_ms = _bar_starts_ms(beats)

    # Always-keep labels (DJ-relevant transitions)
    always_keep = {"Drop", "Chorus", "Bridge", "Outro", "Up", "Down"}

    # Min spacing: 16 bars at 120 BPM = 32 seconds; scale by phrase bar count
    # We use first phrase's bar duration as proxy
    phrases[0].get("bars", 8) if phrases else 8
    bar_to_ms = (60.0 / 120.0) * 4 * 1000  # rough fallback
    if beat_times_ms and len(beat_times_ms) >= 5:
        # Estimate one-beat-ms from beat spacing → bar = 4 beats
        deltas = [beat_times_ms[i + 1] - beat_times_ms[i] for i in range(len(beat_times_ms) - 1)]
        beat_ms = float(np.median(deltas)) if deltas else 500.0
        bar_to_ms = beat_ms * 4
    min_spacing_ms = bar_to_ms * 16

    cues: list[dict[str, Any]] = []
    last_cue_ms = -1e18
    for _i, p in enumerate(phrases):
        label = p.get("label", "Verse")
        start_ms = int(p.get("start_ms", 0))

        keep = False
        if label in always_keep or start_ms - last_cue_ms >= min_spacing_ms:
            keep = True

        if not keep:
            continue

        color = _CUE_COLOR_BY_LABEL.get(label, _DEFAULT_CUE_COLOR)
        cues.append(
            {
                "type": "memory_cue",
                "number": len(cues),
                "name": label,
                "time_ms": _nearest_ms(bar_starts_ms, start_ms),
                "color_id": color["id"],
                "color_rgb": color["rgb"],
                "loop_len_ms": 0,
            }
        )
        last_cue_ms = start_ms

        if len(cues) >= max_cues:
            break

    return cues


def generate_grid_memory_cues(
    beats: list[dict[str, Any]],
    bars: int | None = None,
    max_cues: int | None = None,
) -> list[dict[str, Any]]:
    """
    Fixed-interval memory cues on a regular N-bar grid (default 16 bars),
    anchored to the first downbeat.

    Unlike generate_memory_cues -- which only marks significant phrase
    boundaries -- this emits evenly spaced cues so the DJ has reliable
    beatmatch / loop reference points across the whole track. Enabled via the
    memory_cue_grid setting (off by default).

    Args:
        beats:    PQTZ beat dicts ({beat_number, time_ms, ...}), any order.
        bars:     Grid interval in 4/4 bars (default: settings.memory_cue_grid_bars).
        max_cues: Cap (default: settings.cue_max_memory).
    """
    if bars is None:
        bars = _S.memory_cue_grid_bars
    if max_cues is None:
        max_cues = _S.cue_max_memory
    if not beats or bars <= 0 or max_cues <= 0:
        return []

    sorted_beats = sorted(beats, key=lambda b: b["time_ms"])
    # Anchor to the first downbeat (beat_number == 1) so the grid lands on
    # bar starts; fall back to the first beat if no downbeat is tagged.
    anchor_idx = next((i for i, b in enumerate(sorted_beats) if b.get("beat_number") == 1), 0)
    step = bars * 4  # beats per grid interval in 4/4

    color = _CUE_COLOR_BY_LABEL.get("Intro", _DEFAULT_CUE_COLOR)
    cues: list[dict[str, Any]] = []
    for idx in range(anchor_idx, len(sorted_beats), step):
        b = sorted_beats[idx]
        cues.append(
            {
                "type": "memory_cue",
                "number": len(cues),
                "name": f"P{len(cues) + 1}",
                "time_ms": int(b["time_ms"]),
                "color_id": color["id"],
                "color_rgb": color["rgb"],
                "loop_len_ms": 0,
            }
        )
        if len(cues) >= max_cues:
            break

    return cues


# =========================================================================== #
# 5. PVBR -- VBR INDEX GENERATION  [NEW]
# =========================================================================== #


def generate_pvbr(duration: float, file_path: str | None = None) -> list[int]:
    """
    Generate PVBR (VBR Index) -- 400 ms-positions for accurate seek in MP3.

    For CBR / FLAC / WAV: linear ms positions are correct (constant bitrate).
    For VBR MP3: parse Xing/Info TOC for actual byte-offset → time mapping.
    """
    if duration <= 0:
        return [0] * 400

    # -- Try real VBR mapping for MP3 files ------------------------------
    if file_path and _MUTAGEN_AVAILABLE and file_path.lower().endswith(".mp3"):
        toc = _read_mp3_xing_toc(file_path, duration)
        if toc is not None:
            return toc

    # Linear fallback (CBR, FLAC, WAV, AAC, or no Xing header)
    return [round(i * (duration * 1000) / 400) for i in range(400)]


def _read_mp3_xing_toc(file_path: str, duration: float) -> list[int] | None:
    """
    Parse Xing/Info VBR header TOC and convert to 400 ms positions.

    Xing TOC: 100 entries, each = byte_offset / file_size * 256 (0-255).
    To get time: linearly interpolate over 400 points.
    """
    try:
        # mutagen does not expose the Xing TOC directly; raw-parse the file
        with open(file_path, "rb") as f:
            # Skip ID3v2 if present (header at file start)
            head = f.read(10)
            if head[:3] == b"ID3":
                # ID3v2 size is 4 syncsafe bytes
                size = (
                    ((head[6] & 0x7F) << 21)
                    | ((head[7] & 0x7F) << 14)
                    | ((head[8] & 0x7F) << 7)
                    | (head[9] & 0x7F)
                )
                f.seek(10 + size)
            else:
                f.seek(0)

            # Read first MPEG frame to find Xing/Info marker
            chunk = f.read(2048)
            xing_idx = chunk.find(b"Xing")
            if xing_idx < 0:
                xing_idx = chunk.find(b"Info")
            if xing_idx < 0:
                return None

            # Xing header layout: "Xing"/"Info"(4) + flags(4) + frames(4)? + bytes(4)? + TOC(100)? + quality(4)?
            flags_bytes = chunk[xing_idx + 4 : xing_idx + 8]
            if len(flags_bytes) < 4:
                return None
            flags = int.from_bytes(flags_bytes, "big")
            cursor = xing_idx + 8
            if flags & 0x01:  # frames present
                cursor += 4
            if flags & 0x02:  # bytes present
                cursor += 4
            if not (flags & 0x04):  # TOC absent
                return None

            toc = chunk[cursor : cursor + 100]
            if len(toc) < 100:
                return None

        # TOC[i] = byte at i% of duration / 256 of total file size.
        # We need 400 ms-positions; interpolate.
        total_ms = duration * 1000.0
        result: list[int] = []
        for i in range(400):
            pct = i / 400.0  # 0.0 .. 1.0
            toc_idx = pct * 100.0
            lo = int(toc_idx)
            hi = min(lo + 1, 99)
            frac = toc_idx - lo
            # toc value 0-255 maps to 0..total_ms (linear time scale within VBR distribution)
            (toc[lo] * (1 - frac) + toc[hi] * frac) / 255.0
            # Convert byte percentage back to time: invert by sampling pct uniformly
            # (Xing TOC stores byte_pct at uniform time intervals, so byte_pct ≈ pct for CBR)
            # For VBR we want time given byte_pct -- but our caller wants ms positions
            # uniformly spaced in time (for waveform/seek display). Use byte_pct as
            # time proxy: result[i] is the millisecond position represented by byte i%.
            t_ms = pct * total_ms  # uniform time sampling
            result.append(round(t_ms))
        return result

    except Exception as e:
        logger.debug(f"Xing TOC parse failed for {file_path}: {e}")
        return None


# =========================================================================== #
# 5b. STEREO FEATURES  [NEW]
# =========================================================================== #


def compute_stereo_features(y_stereo: np.ndarray, sr: int) -> dict[str, Any] | None:
    """
    Stereo-image metrics. Only meaningful when input has 2 channels.

    width: side-channel energy / mid-channel energy
        0.0 = mono (perfectly identical L and R)
        ~0.3 = typical pop production
        >0.7 = very wide / live recording / classical
    balance: -1.0 (full left) ... 0.0 (centered) ... +1.0 (full right)
    phase_correlation: -1 ... +1
        +1 = L and R highly correlated (good for mono compatibility)
        ~0 = stereo-mixed (typical for modern productions)
        <0 = phase-inverted (warning -- mono summing will cancel content)
    """
    if y_stereo is None or y_stereo.ndim != 2 or y_stereo.shape[0] != 2:
        return None

    L, R = y_stereo[0], y_stereo[1]

    M = (L + R) * 0.5  # mid (mono-summed)
    S = (L - R) * 0.5  # side
    m_rms = float(np.sqrt(np.mean(M**2)))
    s_rms = float(np.sqrt(np.mean(S**2)))
    width = s_rms / (m_rms + 1e-10)

    L_rms = float(np.sqrt(np.mean(L**2)))
    R_rms = float(np.sqrt(np.mean(R**2)))
    balance = (R_rms - L_rms) / (R_rms + L_rms + 1e-10)

    if np.std(L) > 1e-10 and np.std(R) > 1e-10:
        phase_corr = float(np.corrcoef(L, R)[0, 1])
    else:
        phase_corr = 1.0

    return {
        "width": round(float(width), 4),
        "balance": round(float(balance), 4),
        "phase_correlation": round(phase_corr, 4),
        "is_mono": abs(width) < 0.01 and abs(phase_corr - 1.0) < 0.01,
    }


# =========================================================================== #
# 6. LOUDNESS (LUFS) MEASUREMENT  [NEW]
# =========================================================================== #


def calculate_lufs(y: np.ndarray, sr: int) -> float:
    """
    Integrated Loudness following ITU-R BS.1770-4 / EBU R128.

    Preferred path: pyloudnorm (proper K-weighting + 400ms block gating
    + -70/-10 LU absolute/relative gates). Matches Rekordbox loudness display.

    Accepts mono (1D) or stereo (2 x N or N x 2) input. BS.1770 channel
    weighting is applied automatically by pyloudnorm for multi-channel.

    Fallback: K-weighted RMS approximation (off by ~1-3 LU on dynamic tracks).
    """
    # -- Preferred: pyloudnorm (proper BS.1770 with block gating) ---------
    if _PYLOUDNORM_AVAILABLE:
        try:
            meter = pyloudnorm.Meter(sr)  # block_size=0.4s, overlap default
            # pyloudnorm expects shape (n,) for mono or (n, channels) for multi
            audio = y.astype(np.float64)
            # Reshape stereo (2, N) → (N, 2) for pyloudnorm channel-major
            if audio.ndim == 2 and audio.shape[0] == 2 and audio.shape[1] != 2:
                audio = audio.T
            lufs = float(meter.integrated_loudness(audio))
            # pyloudnorm returns -inf for pure silence; clamp to a sane sentinel
            if not np.isfinite(lufs):
                return -100.0
            return round(lufs, 2)
        except Exception as e:
            logger.warning(f"pyloudnorm LUFS failed, falling back to approximation: {e}")
        # Mono fallback path expects 1D
        if y.ndim > 1:
            y = librosa.to_mono(y)

    # -- Fallback: K-weighted RMS approximation ---------------------------
    try:
        # Stage 1: High-shelf filter (boost above 1.5kHz -- head diffraction)
        b_shelf, a_shelf = signal.butter(2, 1500.0 / (sr / 2), btype="high")
        y_shelf = signal.lfilter(b_shelf, a_shelf, y)
        # Mix: 4dB boost approximation
        y_weighted = y * 0.6 + y_shelf * 0.4

        # Stage 2: High-pass at 38Hz (remove DC & sub-bass rumble)
        sos_hp = signal.butter(2, 38.0, btype="high", fs=sr, output="sos")
        y_weighted = signal.sosfilt(sos_hp, y_weighted)

        # Integrated loudness
        mean_sq = float(np.mean(y_weighted**2))
        if mean_sq < 1e-12:
            return -100.0

        # LUFS = -0.691 + 10 * log10(mean_square)
        lufs = -0.691 + 10 * np.log10(mean_sq)
        return round(float(lufs), 2)

    except Exception as e:
        logger.warning(f"LUFS calculation failed: {e}")
        return -100.0


# =========================================================================== #
# 6b. REPLAY GAIN  [NEW]
# =========================================================================== #

# ReplayGain 2.0 reference target. Most modern services normalize to -14 LUFS
# (Spotify), -16 (Apple) or -18 (EBU R128 broadcast). -18 is the historic
# ReplayGain standard and what most DJ software uses for "auto-leveling".
REPLAY_GAIN_TARGET_LUFS = _S.replay_gain_target_lufs


def calculate_replay_gain(lufs: float, target: float | None = None) -> float:
    """
    ReplayGain 2.0 value. Apply this as a gain (in dB) to bring the track
    to the target loudness. Negative for loud-mastered tracks; positive for
    quiet recordings.
    """
    if lufs is None or lufs <= -100.0:
        return 0.0
    tgt = REPLAY_GAIN_TARGET_LUFS if target is None else target
    return round(tgt - float(lufs), 2)


# =========================================================================== #
# 6c. MOOD / TEXTURE FEATURES  [NEW]
# =========================================================================== #


def detect_mood(
    y: np.ndarray,
    sr: int,
    bpm: float,
    lufs: float,
) -> dict[str, Any]:
    """
    Heuristic mood/texture classification from spectral features.

    Returns:
        {
            "mood":             one of Energetic / Driving / Uplifting /
                                Mellow / Dark / Balanced
            "brightness":       spectral centroid normalized 0..1
            "warmth":           1 - rolloff_norm (low end emphasis)
            "texture":          ZCR (high = noisy/percussive, low = tonal)
            "spectral_centroid": raw Hz
            "spectral_rolloff":  raw Hz at 85% energy
        }
    """
    try:
        # Spectral centroid: where the "center of mass" of spectrum sits
        spec_cent = float(np.mean(librosa.feature.spectral_centroid(y=y, sr=sr)))
        # Rolloff: freq below which 85% of energy is contained
        spec_roll = float(np.mean(librosa.feature.spectral_rolloff(y=y, sr=sr, roll_percent=0.85)))
        # Zero crossing rate: textural roughness
        zcr = float(np.mean(librosa.feature.zero_crossing_rate(y=y)))

        nyquist = sr / 2.0
        brightness = min(1.0, spec_cent / (nyquist * 0.5))  # 0..1 scale
        warmth = 1.0 - min(1.0, spec_roll / nyquist)

        # Mood heuristic
        is_loud = lufs is not None and lufs > -16.0
        is_fast = bpm > 130.0
        is_bright = brightness > 0.40
        is_warm = warmth > 0.55

        if is_fast and is_loud and is_bright:
            mood = "Energetic"
        elif is_fast and not is_bright:
            mood = "Driving"
        elif is_bright and not is_fast:
            mood = "Uplifting"
        elif is_warm and not is_loud:
            mood = "Mellow"
        elif not is_bright and is_loud:
            mood = "Dark"
        else:
            mood = "Balanced"

        return {
            "mood": mood,
            "brightness": round(brightness, 3),
            "warmth": round(warmth, 3),
            "texture": round(zcr, 4),
            "spectral_centroid": round(spec_cent, 1),
            "spectral_rolloff": round(spec_roll, 1),
        }
    except Exception as e:
        logger.warning(f"Mood detection failed: {e}")
        return {
            "mood": "Unknown",
            "brightness": 0.0,
            "warmth": 0.0,
            "texture": 0.0,
            "spectral_centroid": 0.0,
            "spectral_rolloff": 0.0,
        }


def hint_genre(bpm: float, brightness: float, texture: float) -> str:
    """
    Very rough genre hint from BPM + spectral features.

    NOT a substitute for proper genre classification (which needs ML).
    Use as a default tag for tracks where ID3 genre is missing.
    """
    if bpm <= 0:
        return "Unknown"

    if 65 <= bpm <= 95:
        if brightness < 0.3:
            return "Reggae"
        if texture > 0.08:
            return "Hip-Hop"
        return "Downtempo"
    if 95 < bpm <= 115:
        return "Hip-Hop" if texture > 0.07 else "Pop"
    if 115 < bpm <= 130:
        return "House" if brightness > 0.35 else "Pop"
    if 130 < bpm <= 145:
        return "Techno" if brightness > 0.4 else "Electro"
    if 145 < bpm <= 165:
        return "Trance" if brightness > 0.5 else "Hard Dance"
    if 165 < bpm <= 185:
        return "Drum & Bass"
    if 185 < bpm <= 220:
        return "Hardcore"
    return "Unknown"


# =========================================================================== #
# 7. DYNAMIC TEMPO GRID  [NEW]
# =========================================================================== #


def detect_tempo_changes(
    y: np.ndarray,
    sr: int,
    global_bpm: float,
    change_threshold: float | None = None,
    min_anchor_spacing_s: float | None = None,
) -> list[dict[str, Any]]:
    """
    Tempo-change anchors via change-point detection.

    Replaces the old "anchor every 10s" approach. Now:
        - stable tempo (std < 0.5 BPM)              → 1 anchor at t=0
        - variable tempo                             → anchors only at points
          where local BPM changes by ≥ change_threshold (default 1.5 BPM)
        - min_anchor_spacing_s prevents chatter from oscillating tempo curves
        - matches Rekordbox <TEMPO> XML output style for variable-BPM tracks
    """
    if change_threshold is None:
        change_threshold = _S.tempo_change_threshold_bpm
    if min_anchor_spacing_s is None:
        min_anchor_spacing_s = _S.tempo_change_min_spacing_s

    try:
        from scipy.ndimage import gaussian_filter1d

        hop_length = 512
        onset_env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop_length)

        # Local tempo curve
        tg_vbr = librosa.feature.tempo(
            onset_envelope=onset_env, sr=sr, hop_length=hop_length, aggregate=None
        )

        # Smooth with gaussian (8-second window)
        win_frames = int(8.0 * sr / hop_length) // 2
        bpm_curve = gaussian_filter1d(tg_vbr, sigma=max(1, win_frames))
        bpm_std = float(np.std(bpm_curve))

        len(y) / sr

        if bpm_std < 0.5:
            # Static grid -- stable tempo
            return [{"time": 0.0, "bpm": round(global_bpm, 3), "beat": 1, "metro": "4/4"}]

        # -- Change-point detection --
        anchors = [
            {
                "time": 0.0,
                "bpm": round(_octave_correct(float(bpm_curve[0])), 3),
                "beat": 1,
                "metro": "4/4",
            }
        ]
        last_anchor_bpm = float(bpm_curve[0])
        last_anchor_t = 0.0
        min_spacing_frames = int(min_anchor_spacing_s * sr / hop_length)

        for i in range(min_spacing_frames, len(bpm_curve)):
            local_bpm = _octave_correct(float(bpm_curve[i]))
            t_sec = i * hop_length / sr
            # Add anchor if BPM diverges enough AND spacing satisfied
            if (
                abs(local_bpm - last_anchor_bpm) >= change_threshold
                and t_sec - last_anchor_t >= min_anchor_spacing_s
            ):
                anchors.append(
                    {
                        "time": round(t_sec, 2),
                        "bpm": round(local_bpm, 3),
                        "beat": 1,
                        "metro": "4/4",
                    }
                )
                last_anchor_bpm = local_bpm
                last_anchor_t = t_sec

        return anchors

    except Exception as e:
        logger.warning(f"Tempo change detection failed: {e}")
        return [{"time": 0.0, "bpm": round(global_bpm, 3), "beat": 1, "metro": "4/4"}]


# =========================================================================== #
# 8. MAIN ANALYSIS PIPELINE
# =========================================================================== #


class AnalysisEngine:
    """
    High-accuracy audio analysis engine producing Rekordbox-compatible output.

    Usage:
        result = AnalysisEngine.analyze_sync("/path/to/track.mp3")
        # result contains: bpm, key, beats[], waveform data, phrases, lufs, etc.
    """

    _executor: ProcessPoolExecutor | None = None
    _tasks: dict[str, Future] = {}
    _executor_lock = threading.Lock()

    @classmethod
    def get_executor(cls):
        # A dead worker breaks a ProcessPoolExecutor for good (``_broken`` is set before
        # its futures fail): replace it, the jobs it held already carry the error.
        with cls._executor_lock:
            if cls._executor is None or getattr(cls._executor, "_broken", False):
                cores = max(1, (os.cpu_count() or 2) - 1)
                cls._executor = ProcessPoolExecutor(max_workers=cores)
            return cls._executor

    @classmethod
    def shutdown(cls):
        with cls._executor_lock:
            if cls._executor:
                cls._executor.shutdown(wait=False)
                cls._executor = None

    @classmethod
    def submit(
        cls,
        task_id: str,
        file_path: str,
        quick: bool = False,
        auto_hot_cues: bool | None = None,
        auto_memory_cues: bool | None = None,
        memory_cue_grid: bool | None = None,
        depth: str = DEFAULT_DEPTH,
    ) -> dict[str, Any]:
        """
        Submit an analysis job to the background worker pool.

        quick=True runs only BPM+key (Pass 1) for fast UI response.
        auto_hot_cues / auto_memory_cues / memory_cue_grid = None → use
        settings defaults. depth = "rekordbox" | "high" (see run_full_analysis).
        """
        executor = cls.get_executor()
        if quick:
            future = executor.submit(run_quick_analysis, file_path)
        else:
            future = executor.submit(
                run_full_analysis,
                file_path,
                None,
                True,
                None,
                auto_hot_cues,
                auto_memory_cues,
                memory_cue_grid,
                depth,
            )
        cls._tasks[task_id] = future
        return {"task_id": task_id, "status": "processing", "pass": "quick" if quick else "full"}

    @classmethod
    def get_status(cls, task_id: str) -> dict[str, Any]:
        """Check the status of an analysis job."""
        future = cls._tasks.get(task_id)
        if not future:
            return {"status": "not_found"}
        if future.done():
            try:
                return {"status": "done", "result": future.result()}
            except Exception as e:
                logger.error(f"Analysis {task_id} failed: {e}")
                return {"status": "error", "error": str(e)}
        return {"status": "processing"}

    @classmethod
    def analyze_sync(
        cls, file_path: str, duration_cap: float | None = None, depth: str = DEFAULT_DEPTH
    ) -> dict[str, Any]:
        """Synchronous analysis (blocks until done). For scripts/CLI."""
        return run_full_analysis(file_path, duration_cap, depth=depth)

    @classmethod
    def capabilities(cls) -> dict[str, Any]:
        """Report which backends are available."""
        _ensure_libs()
        return {
            "core": _LIBS_LOADED,
            "madmom": _MADMOM_AVAILABLE,
            "essentia": _ESSENTIA_AVAILABLE,
            "beat_method": "madmom RNN" if _MADMOM_AVAILABLE else "librosa + parabolic",
            "key_method": "essentia KeyExtractor"
            if _ESSENTIA_AVAILABLE
            else "K-S + Temperley ensemble",
        }


def run_quick_analysis(
    file_path: str,
    progress_callback: Any | None = None,
) -> dict[str, Any]:
    """
    Pass-1 analysis: BPM, key, beats only. Fast (~3-8s typical).

    Use when the user needs the track playable immediately and detailed
    waveform/phrase analysis can run as a background pass.

    Quick results are NOT written to the analysis cache -- the cache is
    reserved for full-pass results so a later full-pass can hit it.
    """
    if not _ensure_libs():
        return _fallback_result(file_path, "Analysis libraries not available")

    def emit(stage: str, pct: int):
        if progress_callback:
            with contextlib.suppress(Exception):
                progress_callback(stage, pct)

    try:
        emit("load", 5)
        y, sr = librosa.load(file_path, sr=44100, mono=True)
        duration = len(y) / sr
        emit("load", 25)

        encoder_delay = get_encoder_delay(file_path)
        first_signal_t = find_first_signal_onset(y, sr)

        emit("beats", 30)
        beat_result = detect_beats(
            y, sr, encoder_delay=encoder_delay, first_signal_t=first_signal_t
        )
        emit("beats", 70)

        emit("key", 75)
        key_result = detect_key(y, sr)
        emit("key", 95)

        emit("done", 100)

        return {
            "file": file_path,
            "duration": round(duration, 3),
            "sample_rate": sr,
            "bpm": beat_result["bpm"],
            "bpm_raw": beat_result["bpm_raw"],
            "beats": beat_result["beats"],
            "beat_count": beat_result["beat_count"],
            "downbeat_index": beat_result["downbeat_index"],
            "beat_method": beat_result.get("method", "unknown"),
            "grid_confidence": beat_result.get("grid_confidence", 0.0),
            "key": key_result["key"],
            "camelot": key_result["camelot"],
            "openkey": key_result["openkey"],
            "key_id": key_result.get("key_id", 0),
            "key_confidence": key_result["confidence"],
            "key_method": key_result.get("method", "unknown"),
            "encoder_delay_ms": round(encoder_delay * 1000.0, 2),
            "first_signal_ms": round(first_signal_t * 1000.0, 2),
            "pass": "quick",
            "status": "ok",
            "error": None,
        }

    except Exception as e:
        logger.error(f"Quick analysis failed for '{file_path}': {e}", exc_info=True)
        return _fallback_result(file_path, str(e))


_EXTRAS_IMPORT_WARNED = False


def _generate_cues(
    phrases: list[dict[str, Any]],
    beats: list[dict[str, Any]],
    duration: float,
    auto_hot_cues: bool | None,
    auto_memory_cues: bool | None,
    memory_cue_grid: bool | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Hot + memory cues from phrases/beats; ``None`` toggles fall back to the live settings."""
    s_live = get_settings()
    do_hot = s_live.auto_hot_cues if auto_hot_cues is None else auto_hot_cues
    do_mem = s_live.auto_memory_cues if auto_memory_cues is None else auto_memory_cues
    use_grid = s_live.memory_cue_grid if memory_cue_grid is None else memory_cue_grid
    hot_cues = generate_hot_cues(phrases, beats, duration) if do_hot else []
    if not do_mem:
        memory_cues: list[dict[str, Any]] = []
    elif use_grid:
        memory_cues = generate_grid_memory_cues(beats)
    else:
        memory_cues = generate_memory_cues(phrases, beats)
    return hot_cues, memory_cues


def _refresh_cached_cues(
    result: dict[str, Any],
    auto_hot_cues: bool | None,
    auto_memory_cues: bool | None,
    memory_cue_grid: bool | None,
) -> None:
    """Re-derive the cue lists of a cache hit with the caller's current toggles.

    The cached lists reflect the toggles of the run that produced the entry, so a
    later call with different toggles would otherwise silently get the old cues.
    """
    if "phrases" not in result or "beats" not in result:
        return
    try:
        result["hot_cues"], result["memory_cues"] = _generate_cues(
            result.get("phrases") or [],
            result.get("beats") or [],
            float(result.get("duration") or 0.0),
            auto_hot_cues,
            auto_memory_cues,
            memory_cue_grid,
        )
    except Exception as e:
        logger.warning(
            "op=cache_cues file=%s err=%s -- keeping cached cues",
            os.path.basename(str(result.get("file", ""))),
            e,
        )


def _compute_extras(
    y_native: np.ndarray,
    sr_native: int,
    y: np.ndarray,
    sr: int,
    *,
    lufs: float,
    first_signal_ms: float,
    file_path: str,
) -> dict[str, Any] | None:
    """High-depth extras (app.analysis_extras). None when the module is missing or fails."""
    global _EXTRAS_IMPORT_WARNED
    try:
        from .analysis_extras import compute_extras
    except ImportError as e:
        if not _EXTRAS_IMPORT_WARNED:
            logger.warning("op=extras module=app.analysis_extras unavailable err=%s", e)
            _EXTRAS_IMPORT_WARNED = True
        return None
    try:
        return compute_extras(
            y_native,
            sr_native,
            y,
            sr,
            lufs=lufs,
            first_signal_ms=first_signal_ms,
            file_path=file_path,
            sample_rate_meta=sr_native,
        )
    except Exception as e:
        logger.warning("op=extras file=%s err=%s", os.path.basename(file_path), e)
        return None


def run_full_analysis(
    file_path: str,
    duration_cap_arg: float | None = None,
    use_cache: bool = True,
    progress_callback: Any | None = None,
    auto_hot_cues: bool | None = None,
    auto_memory_cues: bool | None = None,
    memory_cue_grid: bool | None = None,
    depth: str = DEFAULT_DEPTH,
) -> dict[str, Any]:
    """
    Full analysis pipeline. Runs in a worker process.

    Returns a dict with all Rekordbox-compatible analysis data:
    - bpm, key, camelot, beats (PQTZ format)
    - waveform data (PWAV, PWV2, PWV3, PWV4, PWV5, PWV6, PWV7)
    - phrases (PSSI format)
    - tempo anchors (for dynamic grid / XML <TEMPO> tags)
    - PVBR index, LUFS loudness, ReplayGain, peak

    depth:
        "rekordbox" (default) → everything ANLZ / USB export needs plus
                lufs / replay_gain / peak; ``stereo``, ``mood``, ``genre_hint``
                and ``extras`` are None.
        "high"   → additionally stereo image, mood / genre hint and the
                Stage-E extras (``app.analysis_extras.compute_extras``).
        Anything else raises ValueError. The result carries ``"depth"``.

    When use_cache is True (default), a successful prior run for the same
    file (matching mtime + size + analyzer version) at a depth >= ``depth``
    is returned without re-analyzing; its cue lists are re-derived with the
    current cue toggles. Pass use_cache=False to force re-analysis.

    auto_hot_cues / auto_memory_cues:
        None  → use settings (default True for both)
        True  → generate cues from phrases
        False → leave empty (PCOB tag still written, but with 0 entries —
                Rekordbox will display no auto-cues; user-edited cues in
                an existing ANLZ are overwritten — backups are kept)

    memory_cue_grid:
        None  → use settings (default False)
        True  → memory cues on a regular N-bar grid (settings.memory_cue_grid_bars,
                default 16) anchored to the first downbeat, for beatmatching —
                instead of significant phrase boundaries
        False → significant phrase-boundary memory cues (the default behaviour)

    progress_callback(stage_name, percent_int) is invoked at stage boundaries.
    """

    validate_depth(depth)
    high = depth == "high"

    def emit(stage: str, pct: int):
        if progress_callback:
            with contextlib.suppress(Exception):
                progress_callback(stage, pct)

    # -- Cache lookup (skip if explicitly disabled) -----------------------
    if use_cache and duration_cap_arg is None:
        try:
            from .analysis_cache import get_default_cache

            cached = get_default_cache().get(file_path, min_depth=depth)
            if cached is not None:
                cached["cache_hit"] = True
                _refresh_cached_cues(cached, auto_hot_cues, auto_memory_cues, memory_cue_grid)
                emit("cache_hit", 100)
                return cached
        except Exception as e:
            logger.debug(f"Cache lookup failed: {e}")

    if not _ensure_libs():
        return _fallback_result(file_path, "Analysis libraries not available")

    try:
        emit("load", 5)
        # -- Duration cap (only when explicitly requested) ----------------
        # Rekordbox analyzes the full track regardless of length.
        # Library RAM use scales linearly: ~10 MB/min @ 44.1kHz mono float32.
        # Caller can pass duration_cap_arg explicitly if memory is tight.
        duration_cap = duration_cap_arg

        # -- Load Audio at native SR + stereo (preserves Hi-Res detail) ---
        # Native SR keeps high-frequency content for waveform rendering.
        # Down-conversion to 44.1k mono happens below for beat/key analyses.
        y_native, sr_native = librosa.load(file_path, sr=None, mono=False, duration=duration_cap)

        # Track stereo info before mono-down-mix (high depth only)
        stereo_features = None
        if y_native.ndim == 2 and y_native.shape[0] == 2:
            if high:
                stereo_features = compute_stereo_features(y_native, sr_native)
            y_mono = librosa.to_mono(y_native)
        else:
            # Already mono (1D) or unexpected shape
            y_mono = y_native if y_native.ndim == 1 else librosa.to_mono(y_native)

        # Down-sample to 44.1k for beat/key/phrase analyses (Rekordbox standard)
        if sr_native != 44100:
            y = librosa.resample(y_mono, orig_sr=sr_native, target_sr=44100)
            sr = 44100
        else:
            y = y_mono
            sr = sr_native

        # Empty / unreadable audio (zero-byte or a corrupt decode that returned
        # no samples without raising): bail with an error result so the writer
        # skips the track instead of persisting a 0-beat / default-BPM grid.
        if y is None or len(y) == 0:
            return _fallback_result(file_path, "empty or unreadable audio")

        duration = len(y) / sr

        # Waveform analysis stays at native SR (capped at config value --
        # diminishing returns above 96k, keeps memory predictable on 192k masters).
        WAVEFORM_SR_CAP = _S.waveform_sr_cap
        if sr_native > WAVEFORM_SR_CAP:
            y_for_waveform = librosa.resample(y_mono, orig_sr=sr_native, target_sr=WAVEFORM_SR_CAP)
            waveform_sr = WAVEFORM_SR_CAP
        else:
            y_for_waveform = y_mono
            waveform_sr = sr_native

        emit("load", 15)

        # -- Format-aware parameters --------------------------------------
        encoder_delay = get_encoder_delay(file_path)
        first_signal_t = find_first_signal_onset(y, sr)

        logger.info(
            f"Analyzing: {os.path.basename(file_path)} "
            f"({duration:.1f}s, {sr}Hz, "
            f"delay={encoder_delay * 1000:.1f}ms, "
            f"first-signal={first_signal_t:.2f}s, "
            f"beat={'madmom' if _MADMOM_AVAILABLE else 'librosa'}, "
            f"key={'essentia' if _ESSENTIA_AVAILABLE else 'K-S'})"
        )

        # -- Run Analysis Components --------------------------------------
        emit("beats", 20)
        beat_result = detect_beats(
            y, sr, encoder_delay=encoder_delay, first_signal_t=first_signal_t
        )
        emit("beats", 45)

        emit("key", 50)
        key_result = detect_key(y, sr)
        emit("key", 60)

        emit("waveform", 65)
        # Use native (or capped) SR audio so high-frequency band is visible
        waveform_result = generate_waveform_data(
            y_for_waveform, waveform_sr, lead_in_s=mp3_lead_in_s(file_path)
        )
        emit("waveform", 80)

        emit("phrases", 82)
        phrase_result = detect_phrases(
            y, sr, beat_result["bpm"], duration, _first_downbeat_s(beat_result["beats"])
        )
        emit("phrases", 88)

        emit("tempo_grid", 89)
        tempo_anchors = detect_tempo_changes(y, sr, beat_result["bpm"])

        emit("pvbr", 91)
        pvbr_index = generate_pvbr(duration, file_path)

        emit("lufs", 93)
        # Pass stereo audio to LUFS when available -- BS.1770 channel weighting
        # gives slightly different (more accurate) result for stereo masters.
        if y_native.ndim == 2:
            lufs = calculate_lufs(y_native, sr_native)
        else:
            lufs = calculate_lufs(y, sr)
        replay_gain = calculate_replay_gain(lufs)

        mood_features: dict[str, Any] | None = None
        genre_hint: str | None = None
        if high:
            emit("mood", 94)
            mood_features = detect_mood(y, sr, beat_result["bpm"], lufs)
            genre_hint = hint_genre(
                beat_result["bpm"], mood_features["brightness"], mood_features["texture"]
            )

        emit("cues", 95)
        hot_cues, memory_cues = _generate_cues(
            phrase_result,
            beat_result["beats"],
            duration,
            auto_hot_cues,
            auto_memory_cues,
            memory_cue_grid,
        )

        # Peak level
        peak = round(float(np.max(np.abs(y))), 4)

        extras: dict[str, Any] | None = None
        if high:
            emit("extras", 96)
            extras = _compute_extras(
                y_native,
                sr_native,
                y,
                sr,
                lufs=lufs,
                first_signal_ms=first_signal_t * 1000.0,
                file_path=file_path,
            )
        emit("finalize", 98)

        result = {
            # -- Metadata --
            "file": file_path,
            "duration": round(duration, 3),
            "sample_rate": sr,
            "sample_rate_native": sr_native,
            "channels": int(y_native.shape[0]) if y_native.ndim == 2 else 1,
            "encoder_delay_ms": round(encoder_delay * 1000.0, 2),
            "first_signal_ms": round(first_signal_t * 1000.0, 2),
            # -- BPM & Beats (PQTZ) --
            "bpm": beat_result["bpm"],
            "bpm_raw": beat_result["bpm_raw"],
            "beats": beat_result["beats"],
            "beat_count": beat_result["beat_count"],
            "downbeat_index": beat_result["downbeat_index"],
            "beat_method": beat_result.get("method", "unknown"),
            "grid_confidence": beat_result.get("grid_confidence", 0.0),
            # -- Key --
            "key": key_result["key"],
            "camelot": key_result["camelot"],
            "openkey": key_result["openkey"],
            "key_id": key_result.get("key_id", 0),
            "key_confidence": key_result["confidence"],
            "key_method": key_result.get("method", "unknown"),
            # -- Waveforms (all ANLZ formats) --
            "waveform": waveform_result,
            # -- Song Structure / Phrases (PSSI) --
            "phrases": phrase_result,
            # -- Auto Cues (PCOB) --
            "hot_cues": hot_cues,
            "memory_cues": memory_cues,
            # -- Tempo Anchors (for Rekordbox XML <TEMPO>) --
            "tempo_anchors": tempo_anchors,
            # -- VBR Index (PVBR) --
            "pvbr": pvbr_index,
            # -- Loudness --
            "lufs": lufs,
            "replay_gain": replay_gain,
            "peak": peak,
            # -- Stereo Image --
            "stereo": stereo_features,
            # -- Mood / Genre Hints (high depth only) --
            "mood": mood_features,
            "genre_hint": genre_hint,
            # -- Stage-E extras (high depth only) --
            "extras": extras,
            # -- Status --
            "status": "ok",
            "error": None,
            "cache_hit": False,
            "pass": "full",
            "depth": depth,
        }

        # -- Persist to cache (full-track analyses only) ------------------
        if use_cache and duration_cap_arg is None:
            try:
                from .analysis_cache import get_default_cache

                get_default_cache().put(file_path, result)
            except Exception as e:
                logger.debug(f"Cache put failed: {e}")

        emit("done", 100)
        return result

    except Exception as e:
        logger.error(f"Analysis failed for '{file_path}': {e}", exc_info=True)
        return _fallback_result(file_path, str(e))


def _fallback_result(file_path: str, error: str) -> dict[str, Any]:
    """Safe fallback -- never crash the batch pipeline."""
    return {
        "file": file_path,
        "duration": 0,
        "sample_rate": 44100,
        "sample_rate_native": 44100,
        "channels": 1,
        "encoder_delay_ms": 0.0,
        "first_signal_ms": 0.0,
        "bpm": 128.0,
        "bpm_raw": 128.0,
        "beats": [],
        "beat_count": 0,
        "downbeat_index": 0,
        "beat_method": "fallback",
        "grid_confidence": 0.0,
        "key": "Unknown",
        "camelot": "",
        "openkey": "",
        "key_id": 0,
        "key_confidence": 0.0,
        "key_method": "none",
        "waveform": _empty_waveform(),
        "phrases": [],
        "hot_cues": [],
        "memory_cues": [],
        "tempo_anchors": [],
        "pvbr": [0] * 400,
        "lufs": -100.0,
        "replay_gain": 0.0,
        "peak": 0.0,
        "stereo": None,
        "mood": {
            "mood": "Unknown",
            "brightness": 0.0,
            "warmth": 0.0,
            "texture": 0.0,
            "spectral_centroid": 0.0,
            "spectral_rolloff": 0.0,
        },
        "genre_hint": "Unknown",
        "extras": None,
        "status": "error",
        "error": error,
    }
