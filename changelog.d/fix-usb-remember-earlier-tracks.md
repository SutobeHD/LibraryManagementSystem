- USB sticks:
  - Fixed: a playlist synced earlier plays from the stick again when its music
    drive is off. After syncing playlist A, then only B, then A again without
    the drive, the A tracks got no file on the player although the files were
    still on the stick. The app now remembers the files of earlier syncs too.
  - Fixed: two library entries with the same audio and file name, but their own
    files: a sync of a playlist with only one of them no longer moves or
    deletes the file of the other one on the stick, also when an XML library
    came back with other track ids.
