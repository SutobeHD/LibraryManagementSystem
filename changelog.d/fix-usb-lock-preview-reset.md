- Playlists and the USB stick:
  - Fixed: after a crash or a stick pulled during a sync, the next sync was
    refused for ten minutes. The lock on the stick now names the program that set
    it: when that program is gone, the next sync starts at once. A lock of another
    computer still counts for ten minutes, and the message says what to do.
  - Fixed: the preview before a sync showed only zeros for an XML library, and
    tracks without a title stayed "to add" although they were on the stick. It
    now reads the library the same way as the sync.
  - Fixed: "Reset USB" also deleted the library backups of earlier syncs
    (`PIONEER/.lms-backup-*`). They stay now, the dialog says what is deleted and
    what is kept, and a reset is refused while a sync is running on the stick.
  - Fixed: an artist or title with dots at the 40th character could stop the
    whole sync with "USB Drive disconnected".
  - Fixed: a title with a broken character (U+FFFE, U+FFFF, half an emoji) made
    `rekordbox.xml` on the stick unreadable.
