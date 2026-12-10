"""metadata_fixer — detect + fix malformed artist/title metadata.

`detector` is read-only detection of malformed `artist`/`title` pairs across the
documented malformation catalogue. `applier` writes a reviewed selection (journalled
in `schema`'s sidecar undo log, revertable), `service` is the route-facing half
(scan report, CSV, fix planning, background jobs). MusicBrainz enrichment (M2)
is not built.

See docs/research/implement/inprogress_metadata-name-fixer.md for the full plan.
"""

from __future__ import annotations

from app.metadata_fixer.detector import Match, Rule, scan

__all__ = ["Match", "Rule", "scan"]
