- Analysis:
  - Fixed: after an analysis the app kept its helper processes until you quit
    it, about 250 MB of memory each (1.7 GB reserved). There is now one group
    of at most two helpers, and it ends after 5 minutes without an analysis.
  - Fixed: a track that only waits for its turn no longer fails with a timeout;
    the 15 minutes count from the start of its own analysis.
  - Fixed: the beat tracker and the edit preview left WAV files behind. They
    are removed now, also those of an earlier crash. Your own exports stay.
  - Fixed: "Analysieren…" on a track that is already analysed now says that it
    was skipped, instead of "Analyse fertig".
  - Fixed: after an analysis the track row shows the key as your library
    writes it (for example 2A), not in another notation (D#m).
