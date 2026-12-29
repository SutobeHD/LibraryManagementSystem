"""quality_audit — honest A-D quality map of the library (feature ``quality-tiers-audit``).

Every track gets a *paper* rating (container, codec, bitrate, sample rate, the
lossy file it was converted from) and a *spectral* rating
(measured cutoff of the decoded audio). The worse of the two is the tier;
defects force D. Tiers, thresholds and flag names are the user's own
(2026-10-24): A Verlustfrei / B Club-tauglich / C Notspielbar / D Unspielbar.

Modules:
  * ``spectrum`` — PCM -> loudness-gated spectrum -> cutoff / lowpass step.
  * ``probe``    — ffprobe facts, lossy original beside a converted file, decode.
  * ``tiers``    — paper / spectral / final tier, flags, re-format plan action.
  * ``origins``  — what a converted file was made from: lossy stays lossy.
  * ``store``    — own SQLite store (never master.db): measurements, overrides, origins.
  * ``scanner``  — resumable background scan, report + plan assembly.
  * ``spectrogram`` — on-demand PNG of one track.
  * ``routes``   — the ``/api/quality/*`` FastAPI router.
  * ``upgrades`` — search a folder for better files of the C/D tracks (``upgrade_store``,
    ``upgrade_routes``: ``/api/quality/upgrades/*``).

Read-only on audio files and on Rekordbox data.
"""

from __future__ import annotations
