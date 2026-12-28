- USB play counts:
  - Fixed: a USB sync no longer throws away plays that were not counted yet.
    Older players record their sessions only in `export.pdb`, and every sync
    empties that history. The sessions are now kept in a file on the stick
    before the sync and can be counted afterwards. If they cannot be kept, for
    example because the stick is full, the sync logs a warning.
  - Fixed: a session that was longer in `export.pdb` than in
    `exportLibrary.db` could count twice after the next sync.
