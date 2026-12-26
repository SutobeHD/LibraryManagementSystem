- USB export:
  - Fixed: hot cues, loops and memory cues set in Rekordbox now reach the stick.
    Rekordbox keeps them only in its database and leaves the cue lists of its analysis
    files empty, so the copied files brought none to the player. Cue colours are not
    written yet: a hot cue shows its pad's default colour.
  - Changed: the metadata sync compares the cues of the library itself. A cue edit alone
    updates that track on the stick, and a stick from before this change gets its cues
    without a conflict. If the library's cues cannot be loaded, the stick keeps its own.
