- Duplicates:
  - Added: merging duplicates works in the live Rekordbox library. Playlist
    entries go to the kept track (same playlist, same position) and its play
    count grows by the plays of the duplicates. Nothing is deleted: the
    duplicates stay in the library with `[Duplicate]` in front of their
    comment, audio files are not touched. Rekordbox has to be closed.
  - Added: the confirm dialog names what does not move and stays on the
    duplicate: My Tags, rating, colour, hot and memory cues, smart playlists,
    history, entries on playlist folders.
  - Added: "Undo merge" in the group puts playlists, play count and comments
    back, also after a restart. Anything changed since the merge is listed
    first and kept. Two merges that added plays to the same track are undone
    newest first. Before the first merge of a session the app saves a copy
    of `master.db` (`master.db.dupmergebak-...`, the last 3 are kept).
  - Fixed: the "Plays" value on the cards of a group follows a merge and its
    undo. Before, it kept the number from the scan.
