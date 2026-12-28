- Playlists and the USB stick:
  - Added: a stick that Rekordbox itself exported keeps a copy of its library.
    The first sync used to replace its playlists, cues and covers without a
    word. Now both databases, rekordbox.xml and the covers are copied to
    `PIONEER/.lms-backup-1` on the stick first (the next one gets number 2, no
    copy is ever overwritten), and the sync step and the log say so. If the copy
    does not fit, the sync ends with an error and changes nothing: databases,
    rekordbox.xml, covers and music files stay as they were. Sticks written by
    this app are not copied. There is no restore button yet: copy the folder's
    content back into `PIONEER`. The music files
    the stick held stay in their folders as long as a backup folder is there, so
    the copy still finds them; delete the backup folder and the next sync sorts
    them into our folders again. "Reset USB" deletes the backup folders with the
    rest of `PIONEER`.
  - Fixed: when another program holds the library database on the stick open, or
    the database step ends early for another reason, the sync no longer goes on
    with rekordbox.xml and moves the music files. It stops with an error and the
    stick stays as it was.
  - Changed: a damaged library database on the stick is read once per sync, not
    twice. Each read of such a file waits 30 seconds.
