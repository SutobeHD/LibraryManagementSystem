- Playlists:
  - Fixed: in a playlist that holds a track several times, the X, "Remove from
    Playlist" and drag and drop acted on the first entry of that track. They now
    act on the row you clicked.
  - Fixed: if the playlist has changed since it was opened, nothing is removed or
    moved. The app says so and loads the playlist again.
  - Fixed: a track that could not be removed was reported as "Track removed from
    playlist." and disappeared from the list. It now stays, with the reason.
  - Fixed: dropping a row in a sorted or searched playlist moved the track to a
    wrong position of the real order. It now changes nothing and says why.
  - Changed: tracks shown for a folder can no longer be removed or moved there. A
    folder lists its own tracks and those of its playlists as one list without
    doubles, so a row does not tell which entry is meant.
