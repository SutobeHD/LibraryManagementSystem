- DJ Edit studio:
  - Fixed: every track opened in the studio stayed decoded in memory until the
    app quit (over 100 MB for a 6-minute track). Only the current track is kept
    now; going back to an earlier one decodes it again.
  - Fixed: Play at or behind the end, or behind the loop end, left the button on
    "playing" without sound. It now goes back to Play at once.
  - Fixed: Ctrl+V with an empty clipboard, or Ctrl+D without a selection,
    stopped the sound and still reported success. Playback now goes on.
  - Changed: 8 seconds after the last playback the studio lets the audio output
    sleep; the next Play wakes it up.
