- USB play counts:
  - Added: the play count sync reads the sessions a player recorded on the
    stick (exportLibrary.db and export.pdb), lists what was played since the
    last sync and adds it to the play counts of the Rekordbox library with
    one click. A second sync adds nothing, a set that went on adds only its
    new plays, a session found in both files counts once. Reading changes
    nothing on the stick. Tracks that are not in the library are listed and
    not counted.
  - Fixed: with an XML library the comparison found none of its tracks, so it
    showed no play counts at all.
  - Changed: the play counts in the stick's `rekordbox.xml` are only used when
    the stick has no recorded session.
