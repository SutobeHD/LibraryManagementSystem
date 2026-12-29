- DAW Editor:
  - Fixed: a second export under the same name no longer replaces the first file.
    It is saved as "Edit (2).mp3" and gets its own library entry; the dialog shows
    the real name. The same holds for a folder you picked in the desktop app.
  - Fixed: MP3 and FLAC exports now follow the timeline like the WAV export: gaps
    between regions, region gain and speed, and the volume envelope of a project.
  - Fixed: the format labels tell the truth: WAV and FLAC are 16-bit.
  - Fixed: the Library lists an MP3 or FLAC export right away, without reloading the
    page.
  - Fixed: a failed or hanging export leaves no partial file behind.
  - Fixed: a slow MP3 or FLAC export is no longer reported as failed after 3 minutes
    while it still finishes in the background. After 30 seconds the dialog says that
    it is still working.
