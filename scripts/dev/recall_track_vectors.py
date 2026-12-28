"""Do the sound vectors recognise a song? Two excerpts of each song, read only.

    python scripts/dev/recall_track_vectors.py <music folder> [--songs 172] [--seed 1]

Takes random songs of at least 3.5 minutes, computes one vector for seconds 60-120 and one
for 150-210, and searches each first excerpt among the second excerpts of its group of 43
songs. Prints how often the same song comes first / in the top 3, for raw and standardised
columns and for three ways to combine the slices: one cosine over all 46 columns, the sum of
the four cosines per slice, or that sum with the default weights of ``find_similar``. Chance is 1 and 3 per group. About 1-2 s per song; nothing
is stored, neither the library database nor the vector store is opened.
"""

from __future__ import annotations

import argparse
import os
import random
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

GROUP = 43
STARTS_S = (60, 150)
LENGTH_S = 60
SUFFIXES = {".mp3", ".flac", ".wav", ".aif", ".aiff"}


def _excerpts(path: Path) -> list[np.ndarray] | None:
    """One 46-column vector per excerpt; None for a song that is too short or unusable."""
    import librosa
    import soundfile as sf

    from app import track_vector_builder as tvb
    from app.analysis_engine import _ensure_libs, calculate_lufs

    if not _ensure_libs():  # loads scipy, which the loudness meter needs
        sys.exit("the analysis libraries are not installed")

    out = []
    try:
        with sf.SoundFile(path) as f:
            if f.frames < (STARTS_S[-1] + LENGTH_S) * f.samplerate:
                return None
            for start in STARTS_S:
                f.seek(start * f.samplerate)
                audio = f.read(LENGTH_S * f.samplerate, dtype="float32", always_2d=True)
                y = audio.mean(axis=1)
                if f.samplerate != tvb.SAMPLE_RATE:
                    y = librosa.resample(y, orig_sr=f.samplerate, target_sr=tvb.SAMPLE_RATE)
                slices = tvb.compute_track_vector(
                    y,
                    tvb.SAMPLE_RATE,
                    lufs=calculate_lufs(audio.T, f.samplerate),
                    channels=f.channels,
                )
                out.append(np.concatenate(list(slices.values())).astype(np.float64))
    except (sf.LibsndfileError, tvb.VectorUnavailableError):
        return None
    return out


def _cosine(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    return (a / np.linalg.norm(a, axis=1, keepdims=True)) @ (
        b / np.linalg.norm(b, axis=1, keepdims=True)
    ).T


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--songs", type=int, default=4 * GROUP)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    wanted = args.songs // GROUP * GROUP
    if not wanted:
        parser.error(f"--songs must be at least {GROUP}")

    files = sorted(p for p in args.folder.rglob("*") if p.suffix.lower() in SUFFIXES)
    random.Random(args.seed).shuffle(files)
    pairs: list[list[np.ndarray]] = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ.setdefault("NUMBA_CACHE_DIR", tmp)
        for path in files:
            if len(pairs) == wanted:
                break
            if (pair := _excerpts(path)) is not None:
                pairs.append(pair)
    if len(pairs) < wanted:
        sys.exit(f"only {len(pairs)} usable songs in the folder, {wanted} needed")

    from app.recommender_similar import DEFAULT_WEIGHTS
    from app.track_vector_builder import SLICE_DIMS

    first, second = (np.array(side) for side in zip(*pairs, strict=True))
    mean, std = second.mean(axis=0), second.std(axis=0)
    cuts = np.cumsum(list(SLICE_DIMS.values()))[:-1]
    # The slices in the order of SLICE_DIMS.
    weights = [DEFAULT_WEIGHTS[n] for n in ("timbre", "harmony", "brightness", "dynamics")]
    print(f"{wanted} songs in groups of {GROUP}, seed {args.seed}: same song first / in the top 3")
    for scale, a, b in (
        ("raw", first, second),
        ("standardised", (first - mean) / std, (second - mean) / std),
    ):
        slices = list(zip(np.split(a, cuts, axis=1), np.split(b, cuts, axis=1), strict=True))
        for method, parts, factors in (
            ("one cosine", [(a, b)], [1.0]),
            ("sum of slice cosines", slices, [1.0] * len(slices)),
            ("weighted slice cosines", slices, weights),
        ):
            top1, top3 = [], []
            for g in range(0, wanted, GROUP):
                rows = slice(g, g + GROUP)
                score = sum(
                    f * _cosine(pa[rows], pb[rows])
                    for f, (pa, pb) in zip(factors, parts, strict=True)
                )
                rank = (score > np.diag(score)[:, None]).sum(axis=1)
                top1.append(int((rank == 0).sum()))
                top3.append(int((rank < 3).sum()))
            print(
                f"{scale:<13}{method:<23}{sum(top1):>4} / {sum(top3):<4}"
                f"({sum(top1) / wanted:.0%} / {sum(top3) / wanted:.0%})  per group {top1}"
            )


if __name__ == "__main__":
    main()
