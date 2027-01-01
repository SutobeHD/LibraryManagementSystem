- USB export:
  - Fixed: hot cues, loops and memory cues set in Rekordbox now reach the stick.
    Rekordbox keeps them only in its database and leaves the cue lists of its analysis
    files empty, so the copied files brought none to the player. Cue colours are not
    written yet: a hot cue shows its pad's default colour. A track without cues in
    Rekordbox still gets the automatic cues of this app's own analysis.
  - Changed: the metadata sync compares the cues of the library itself. A cue edit alone
    updates that track on the stick, and a stick from before this change gets its cues
    without a conflict. If both sides changed, the later cue edit wins. If the library's
    cues cannot be loaded or confirmed, the stick keeps its own, also for a track whose
    artist or title was changed. Limit: with an XML library, a track whose title and
    file name both changed since the last sync loses them in that case.
