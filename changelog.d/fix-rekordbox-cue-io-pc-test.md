- Import, cues and shortcuts (PC test):
  - Fixed: the Rekordbox XML every import writes
    (`%APPDATA%/Pioneer/exports/rekordbox_export.xml`) was never written. A
    SoundCloud download failed with "Auto-export failed: 'time'" because its beat
    grid stayed in the analysis engine's raw format; every other import failed on
    the missing `exports` folder.
  - Fixed: the Phrase Generator's "16 Bars" put a memory cue every 4 bars (it
    counted beats), and on tracks whose Rekordbox grid starts mid-bar every cue
    sat off the bar. It now places one cue per 16 bars, starting on Rekordbox's
    first downbeat (the "Align to downbeat" option, off by default, can still
    move it).
  - Fixed: the Phrase Generator's track picker listed every track as "(untitled)"
    and its search found no title.
  - Fixed: in the DJ Edit editor no Ctrl+letter shortcut worked (undo, split,
    copy, paste, duplicate, save, open, and any Ctrl+letter set in Settings);
    only Ctrl+Shift+Z did.
  - Fixed: a shortcut saved in Settings reached the DJ Edit editor only after an
    app restart once the editor had been opened; it now applies on save, as the
    Settings page says.
  - Fixed: once the DJ Edit editor had been opened, its keys kept acting on the
    hidden editor from every other view (Space started its playback; Delete, the
    arrows, Home/End and 1-8 changed it). The editor's shortcuts, the Ctrl ones
    included, now work only while the editor is on screen; in every other view
    Ctrl+C, Ctrl+V, Ctrl+Z and Ctrl+S do what that view does with them.
