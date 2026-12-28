- SoundCloud:
  - Added: the sync result opens per playlist and lists the tracks that are not
    in your library, each with a link to its SoundCloud page.
  - Fixed: sync, sync all and the match inspector left out every like after the
    first 500. They now load all of them; the playlist view still loads 500 and
    says "500+". Downloading the likes stays limited to 500.
  - Fixed: a playlist that could not be loaded (rate limit, no connection) was
    reported as empty. The result now shows the real reason in red, and one such
    playlist or a deleted one no longer stops "sync all".
  - Fixed: merging playlists could delete the originals after a failed fetch. The
    merge now stops before it changes anything.
  - Fixed: with many likes or playlists, sync, sync all, merge and the match
    inspector showed a timeout after 10 seconds while the sync went on. The app
    now waits for the result.
  - Changed: the match inspector shows the first 200 matches and "+N weitere"
    (the filter still searches all), and "400+" when SoundCloud has more tracks
    than were loaded.
