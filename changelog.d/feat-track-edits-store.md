- Track-Editor (backend, no page yet):
  - Added: cue, loop and beat grid edits of a track can be saved in the app's own
    store, `track_edits.db`, through `/api/track-edits`. Nothing is written to
    Rekordbox, its analysis files or a USB stick. Each edit keeps the Rekordbox
    state it was made on, reports when Rekordbox changed that track afterwards
    (cues only while they are read from the same place in the Rekordbox database
    as before), and can be discarded.
  - Fixed: cues or beat grids that could not be read from the library are now
    reported as unreadable to the Track-Editor instead of looking like "none".
