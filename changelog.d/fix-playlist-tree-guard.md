- Playlist tree:
  - Fixed: a folder dragged into its own subfolder disappeared with everything
    in it, and opening its tracks never finished. Such a move is now refused and
    nothing is written. A library that already has such a folder shows it at the
    top level again, where you can drag it to a proper place.
  - Fixed: the app said "moved", "renamed", "deleted" or "added" even when the
    library had refused the change. You now get an error message, and after a
    refused move, rename or delete the tree is read again.
  - Fixed: a deleted folder left its playlists behind in memory until the next
    library load.
  - Changed: a playlist dropped on the middle of another playlist lands right
    after it. Only folders can hold playlists.
