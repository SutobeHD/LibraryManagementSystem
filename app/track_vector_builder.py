"""Sound vector of one track: 46 raw numbers in four named slices (recommender-similar-tracks).

The only place that extracts features for "similar tracks"; the recommender reads the
stored slices (``app/track_vector_store.py``) and never touches audio.

=========  ====  ==================================================================
slice      dims  content
=========  ====  ==================================================================
mfcc       26    mean, then standard deviation of 13 MFCCs
chroma     12    mean pitch-class profile C..B (each frame scaled to its own maximum)
spectral   4     centroid Hz, 85 % rolloff Hz, bandwidth Hz, flatness dB
dynamics   4     LUFS, crest factor dB, spread of the frame level dB, mean rise of the
                 mel spectrum per frame dB (how busy the attacks are)
=========  ====  ==================================================================

The numbers are RAW (Hz, dB). One cosine over all 46 columns needs every column
standardised over the library first, otherwise the Hz values decide everything. For one
cosine per slice it made no clear difference (``scripts/dev/recall_track_vectors.py``).

Only audible frames count, so a silent lead-in or tail changes nothing. The timbre slices
look below ``MAX_HZ`` only: lossy encoders cut the top away, and the MP3 of a track should
land beside its FLAC. A track without enough usable sound gets NO vector
(:class:`VectorUnavailableError`) - there is no substitute value anywhere in here.
"""

from __future__ import annotations

import logging
import os
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

#: Bump when a slice, its order or its meaning changes: stored rows of another version are
#: ignored by the store and have to be computed again.
VECTOR_VERSION = 1

SLICE_DIMS: dict[str, int] = {"mfcc": 26, "chroma": 12, "spectral": 4, "dynamics": 4}

SAMPLE_RATE = 44100
MAX_HZ = 15000.0
MIN_AUDIBLE_S = 3.0

_N_FFT = 4096
_HOP = 2048
_N_MFCC = 13
#: Frames per STFT block (about 48 s): a two-hour mix needs no more memory than a short track.
_BLOCK_FRAMES = 1024
#: A frame counts as audible within 60 dB of the loudest frame and above -80 dBFS.
_AUDIBLE_BELOW_PEAK_DB = 60.0
_AUDIBLE_FLOOR_DB = -80.0
#: ``calculate_lufs`` answers -100 for silence and for a failed measurement.
_LUFS_NOT_MEASURED = -100.0
#: BS.1770 adds up the channels: the same recording reads 3.01 LU lower as a mono file.
_MONO_LUFS_OFFSET = 3.01
_EPS = 1e-10


class VectorUnavailableError(ValueError):
    """The audio holds nothing a vector could honestly be computed from."""


def _db(power: np.ndarray) -> np.ndarray:
    return 10.0 * np.log10(np.maximum(power, _EPS))


def _frame_features(y: np.ndarray) -> dict[str, np.ndarray]:
    """Per-frame features of the whole track, computed block by block."""
    from .librosa_loader import load_librosa

    librosa = load_librosa()
    freqs = librosa.fft_frequencies(sr=SAMPLE_RATE, n_fft=_N_FFT)
    low = freqs <= MAX_HZ
    mel_basis = librosa.filters.mel(sr=SAMPLE_RATE, n_fft=_N_FFT, fmax=MAX_HZ)
    window = librosa.filters.get_window("hann", _N_FFT) ** 2
    window /= window.sum()
    n_frames = 1 + (len(y) - _N_FFT) // _HOP if len(y) >= _N_FFT else 0
    parts: dict[str, list[np.ndarray]] = {
        k: [] for k in ("level", "mfcc", "chroma", "spectral", "rise")
    }
    last_mel: np.ndarray | None = None

    for first in range(0, n_frames, _BLOCK_FRAMES):
        count = min(_BLOCK_FRAMES, n_frames - first)
        start = first * _HOP
        block = y[start : start + (count - 1) * _HOP + _N_FFT]
        mag = np.abs(librosa.stft(block, n_fft=_N_FFT, hop_length=_HOP, center=False))
        power = mag**2
        frames = librosa.util.frame(block, frame_length=_N_FFT, hop_length=_HOP)
        # Same window as the spectrum: a sliver of sound at the edge of a frame is not audible.
        parts["level"].append(_db(window @ frames.astype(np.float64) ** 2))

        mel = _db(mel_basis @ power)
        parts["mfcc"].append(librosa.feature.mfcc(S=mel, n_mfcc=_N_MFCC))
        before = mel[:, :1] if last_mel is None else last_mel
        parts["rise"].append(np.mean(np.maximum(np.diff(mel, axis=1, prepend=before), 0.0), axis=0))
        last_mel = mel[:, -1:]

        # Fixed tuning: librosa would otherwise estimate one per block.
        parts["chroma"].append(
            librosa.feature.chroma_stft(S=power, sr=SAMPLE_RATE, n_fft=_N_FFT, tuning=0.0)
        )
        shape = {"S": mag[low], "sr": SAMPLE_RATE, "freq": freqs[low]}
        parts["spectral"].append(
            np.vstack(
                [
                    librosa.feature.spectral_centroid(**shape),
                    librosa.feature.spectral_rolloff(**shape, roll_percent=0.85),
                    librosa.feature.spectral_bandwidth(**shape),
                    _db(librosa.feature.spectral_flatness(S=mag[low])),
                ]
            )
        )

    if not n_frames:
        return {}
    return {k: np.concatenate(v, axis=-1) for k, v in parts.items()}


def compute_track_vector(
    y: np.ndarray, sr: int, *, lufs: float, channels: int = 2
) -> dict[str, np.ndarray]:
    """The four float32 slices of one track (``SLICE_DIMS``); ``y`` is not modified.

    ``y`` is the mono mix at ``SAMPLE_RATE``; ``lufs`` and ``channels`` come from the
    analysis of the same file. Raises :class:`VectorUnavailableError` when the audio is
    silent, too short or broken, ``ValueError`` for a wrong shape or sample rate.
    """
    if sr != SAMPLE_RATE:
        raise ValueError(f"expected audio at {SAMPLE_RATE} Hz, got {sr}")
    if y.ndim != 1:
        raise ValueError(f"expected a mono signal, got {y.ndim} dimensions")
    if not np.all(np.isfinite(y)):
        raise VectorUnavailableError("audio contains NaN or infinite samples")

    feats = _frame_features(y)
    if not feats:
        raise VectorUnavailableError("audio too short")
    level = feats["level"]
    audible = level > max(float(level.max()) - _AUDIBLE_BELOW_PEAK_DB, _AUDIBLE_FLOOR_DB)
    audible_s = int(np.count_nonzero(audible)) * _HOP / SAMPLE_RATE
    if audible_s < MIN_AUDIBLE_S:
        raise VectorUnavailableError(f"only {audible_s:.1f} s of audible sound")
    if not np.isfinite(lufs) or lufs <= _LUFS_NOT_MEASURED:
        raise VectorUnavailableError("loudness was not measured")

    mfcc = feats["mfcc"][:, audible]
    audible_level = level[audible]
    mean_level = 10.0 * np.log10(np.mean(10.0 ** (audible_level / 10.0)))
    peak_db = 20.0 * np.log10(max(float(y.max()), -float(y.min())))
    slices = {
        "mfcc": np.concatenate([mfcc.mean(axis=1), mfcc.std(axis=1)]),
        "chroma": feats["chroma"][:, audible].mean(axis=1),
        "spectral": feats["spectral"][:, audible].mean(axis=1),
        "dynamics": np.array(
            [
                lufs + (_MONO_LUFS_OFFSET if channels == 1 else 0.0),
                peak_db - mean_level,
                audible_level.std(),
                feats["rise"][audible].mean(),
            ]
        ),
    }
    out = {name: slices[name].astype(np.float32) for name in SLICE_DIMS}
    if not all(np.all(np.isfinite(v)) for v in out.values()):
        raise VectorUnavailableError("a feature came out NaN or infinite")
    return out


def vector_of_file(file_path: str | os.PathLike[str]) -> dict[str, np.ndarray]:
    """Decode a file and compute its vector, with the same signal as ``run_full_analysis``.

    Raises ``VectorUnavailableError`` for a file without usable sound, and whatever the
    decoder raises for one it cannot read.
    """
    from . import analysis_engine as engine

    engine._ensure_libs()
    native, sr = engine.librosa.load(file_path, sr=None, mono=False)
    stereo = native.ndim == 2
    y = engine.librosa.to_mono(native) if stereo else native
    if not y.size:
        raise VectorUnavailableError("no sound in the file")
    if sr != SAMPLE_RATE:
        y = engine.librosa.resample(y, orig_sr=sr, target_sr=SAMPLE_RATE)
    lufs = engine.calculate_lufs(native, sr) if stereo else engine.calculate_lufs(y, SAMPLE_RATE)
    channels = native.shape[0] if stereo else 1
    return compute_track_vector(y, SAMPLE_RATE, lufs=lufs, channels=channels)


def store_track_vector(file_path: str, y: np.ndarray, sr: int, analysis: dict[str, Any]) -> bool:
    """Compute and store the vector of a just analysed file. True when a row was written.

    Called at the end of the analysis, whose result is already complete: every failure ends
    here as a log line. A file that no longer yields a vector loses its old row.
    """
    name = os.path.basename(file_path)
    try:
        from . import track_vector_store

        try:
            slices = compute_track_vector(
                y, sr, lufs=analysis["lufs"], channels=analysis["channels"]
            )
        except VectorUnavailableError as e:
            logger.info("op=track_vector file=%s skipped=%s", name, e)
            track_vector_store.delete(file_path)
            return False
        track_vector_store.put(file_path, slices, VECTOR_VERSION)
        return True
    except Exception as e:
        logger.warning("op=vector_extraction_failed file=%s err=%s: %s", name, type(e).__name__, e)
        return False
