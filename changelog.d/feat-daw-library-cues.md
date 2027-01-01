- Studio:
  - Added: a library track opens with its Rekordbox hot cues and memory cues. A
    saved loop shows as a cue at its start. Nothing is written back to
    Rekordbox.
  - Added: a button sets a memory cue at the playhead, a right-click on its
    marker deletes it.
  - Fixed: Auto-Cue did nothing on a library track ("BPM or track duration not
    set."). It now starts at the first downbeat, follows tempo changes, adds no
    marker twice and is undone in one step.
  - Fixed: a click on a cue flag moved the cue to the nearest grid line. Only a
    drag moves it now, and moving can be undone.
  - Fixed: a project was missing in the project list until the page was reloaded
    after saving it.
