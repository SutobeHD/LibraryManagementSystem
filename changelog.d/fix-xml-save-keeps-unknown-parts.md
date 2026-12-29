- Library & Collection:
  - Fixed: saving an XML library (Standalone & XML mode) keeps the parts the app does
    not know. Playlist entries whose track is not in the collection stay at their place
    in the file (the app does not show them), a playlist that names its tracks by path
    stays that way when it has such entries, and unknown elements of a track and unknown
    attributes of the collection, playlists, smart playlist rules and playlist entries
    are no longer dropped. Tempo values keep their notation (`120.00`).
  - Fixed: track colours of an XML library that has only `Colour` (as Rekordbox exports
    it) are shown and exported.
  - Fixed: a track analysis in Standalone & XML mode saved a nameless cue at 0:00 instead
    of the drop, and one more each time. It now sets one `DROP` cue at the drop and moves
    it on the next analysis. Nameless cues saved before stay, delete them by hand.
