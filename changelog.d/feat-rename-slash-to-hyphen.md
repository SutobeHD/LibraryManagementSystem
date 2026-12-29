- Smart Rename:
  - Changed: a slash in the artist becomes a hyphen in the new file name ("Volker
    Rosin/Noiseflow" gives "Volker Rosin-Noiseflow"), in the preview and on disk. It
    was deleted before. A slash at the start or end of the artist is dropped ("Nicolas
    Julian /" gives "Nicolas Julian"). A slash in the title or in the pattern is still
    dropped.
  - Fixed: the preview shows an artist or title with "$$" or "$&" as the file is
    named; it lost characters there before.
