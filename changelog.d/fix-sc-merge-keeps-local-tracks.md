- SoundCloud:
  - Fixed: merging playlists with "delete originals" lost tracks that were only
    in the local SC_ list (gone from SoundCloud or added by hand). They now move
    to the merged playlist, and the originals go only when every track is there.
  - Fixed: an unreadable answer from SoundCloud showed up as "no playlists". It
    is an error now, and a list that was cut off says that it is not complete.
  - Changed: a merge names the selected playlists that SoundCloud did not return
    and keeps their local lists. If none was found, nothing is merged.
