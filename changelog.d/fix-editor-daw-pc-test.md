- DJ-Edit DAW (.rbep projects):
  - Fixed: Save always failed with "Request failed with status code 403" — the DAW
    wrote into a folder the backend does not allow. Projects now go to
    `%APPDATA%/MusicLibraryManager/edit-projects`, the folder the DAW's browser lists.
    A project's first save never replaces another one: a second edit of the same track
    (both are named "<Title> (Edit)") asks for a name and offers "<Title> (Edit 2)".
    A renamed project is saved as a new file, the one under the old name stays.
    A picked `.rbep` is saved there as a copy, never over the original. On Windows
    every saved line also ended in CR CR LF; the file is now written exactly as the
    DAW produced it.
  - Fixed: saving a project opened from a Rekordbox `.rbep` failed with "Cannot read
    properties of undefined (reading 'toFixed')". Past that, the save wrote the edit
    grid over the song grid and dropped the edit grid, put the left half of a split
    and a duplicated region at the beat they came from, rounded a 1/16 split to one
    decimal and ignored a grid shift. 15 real edit projects (14 written by Rekordbox, one
    by RBEditorPro) now save back with identical sections, song grid, edit grid and volume.
  - Fixed: re-saving a Rekordbox `.rbep` dropped the hot cues Rekordbox keeps in it, its
    quantize setting and palettes. Untouched, all 14 projects Rekordbox wrote now save
    back byte for byte (number format, `&#223;`-style names, line endings). A new
    project's song grid length is the song length, not the beat count.
  - Fixed: an MP3/FLAC export from the DAW added the edit to the library as an untitled
    track with the path `exports/<name>` — in live mode a Rekordbox row that points at
    nothing. The row now carries the edit's name and the full path.
  - Fixed: the 16-bar markers Auto-Cue adds were saved as "Memory"; their names ("16 Bar 1",
    …) now go into the `.rbep` and come back when it is opened.
  - Fixed: after cutting a library track the export dialog still showed the length of the
    whole track (5:47 for a 5:18 edit); it now shows the length of the edit it renders.
  - Fixed: a click on a project in the DAW browser's Projects tab opened the file picker
    instead of the project; it now opens the project from the project folder, always as last
    saved (the browser never reuses an older copy of the file).
  - Fixed: a track loaded into the editor kept the cues, loops, undo steps and clipboard of
    what was open before it, and a project's volume curve, which changed the level of the
    track's WAV export. Picking something else while audio was still loading could leave a
    mix of both. The editor now switches in one step; until the new audio is ready it shows,
    and Save saves, what was open. The old audio stops playing at that point.
