- USB sync:
  - Fixed: the sync preview adds up. A track edited in the library counted as
    add, update and remove at once and is now one update. Copies with the same
    title, artist, length and BPM (MP3 and AIFF of one track) are counted one
    by one, so an empty stick no longer shows "unchanged 178". The space
    estimate follows the corrected number of tracks to add.
  - Fixed: a track without a stored length no longer shows as "update"
    in the preview after every sync.
