- Library:
  - Fixed: a track imported into the Rekordbox library lost its cover in the
    app after a restart. It now keeps it, also when the file is renamed in the
    app. As soon as Rekordbox has a cover of its own, that one is shown.
    Nothing is written to the Rekordbox database for it, and tracks imported
    before this version stay without the cover.
  - Fixed: two files of the same name imported in the same second could end up
    with the same cover.
