- Playlists and the USB stick:
  - Fixed: adding a track to a playlist that was just deleted said "added". It
    is an error now.
  - Fixed: a sync on a full stick failed at its lock file and left the stick
    locked for ten minutes.
  - Fixed: a sync that was refused because another one was running still wrote
    folders and player settings to the stick, and could make a running reset
    fail.
