- DJ-Edit DAW (.rbep projects):
  - Fixed: an MP3/FLAC export wrote its track into the Rekordbox library even while
    Rekordbox was running. It is now refused before anything is rendered, with
    "Rekordbox is running. Close it before exporting edits." If Rekordbox starts during
    the export, the file is kept, the library stays untouched and the dialog says so.
  - Fixed: the export reported a new library track even when adding it had failed. The
    export dialog now says whether the track was added and, if not, why. A second export
    to the same file name is named as such: the library already has a track for it.
    A track that was added without its length, BPM or file type is named as incomplete,
    and the library line also shows when saving the finished file fails.
