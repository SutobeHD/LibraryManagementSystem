- Import:
  - Added: "Convert on import" works. Target format, bitrate and sample rate
    from the import panel now reach the import, for dropped files and for
    folders. Each file is converted first, checked, and then imported, so the
    library row shows the real values of the new file. Title, artist, album,
    genre, comment, ISRC and cover come along. A lossy file never gets a higher
    bitrate than it had, and MP3 stops at 320 kbps.
  - Added: "Backup originals" moves the original unchanged into a folder you
    choose in the panel (default "LMS Import Originals" in your Music folder,
    one sub-folder per day). Switched off, originals stay where they are.
  - Fixed: importing an OGG, Opus, WMA or AAC file into the Rekordbox library
    ended the whole backend. Such a file is now refused with a message, and
    "Convert on import" takes it.
  - Fixed: new tracks had no bitrate, sample rate and bit depth in the library
    until Rekordbox analysed them.
  - Fixed: covers inside AIFF and WAV files were not found when converting and
    for the stick's artwork.
  - Fixed: the quality numbers in the import panel counted tracks whose file is
    gone. They now count files on disk and name the missing ones.
  - Fixed: a track made from an MP3 or AAC while importing counts as lossy in
    the quality numbers, also when it is an AIFF, WAV or FLAC now.
  - Fixed: the Library view shows imported tracks and finished SoundCloud
    downloads without a page reload. The selected track stays selected.
  - Fixed: tracks from a watched folder or a folder scan appear in the Library
    view without a page reload too. Their progress shows in the import banner
    and in the list of downloads and imports, errors included.
  - Fixed: the track count in the sidebar follows imports from a watched folder,
    a folder scan and SoundCloud. It kept the old number.
  - Fixed: a file that cannot be read as audio says so when its import fails.
    The message ended after "Audio analysis failed:".
  - Changed: originals in the "Backup originals" folder are not imported again
    when you watch or import a folder above it.
