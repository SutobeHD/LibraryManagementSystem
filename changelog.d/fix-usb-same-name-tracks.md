- USB stick extras:
  - Fixed: two tracks with the same artist, title and file name (another
    master, another length) shared one file on the stick, and both played the
    one copied last. Each track now has its own file: one keeps the plain name,
    the others carry their track number, like `Song (1234567).aiff`. The names
    stay the same on every later sync. A stick from before gets the missing
    file on its next full sync; until then a metadata sync leaves both tracks
    on the shared file. Nothing on the stick is deleted. In an XML library the
    number is a short code made from the file's folder and name on the PC.
