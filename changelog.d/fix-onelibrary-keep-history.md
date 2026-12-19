- Playlists and the USB stick:
  - Fixed: every sync rebuilt the stick's exportLibrary.db from scratch, so the
    history a CDJ-3000X, OPUS-QUAD or XDJ-AZ recorded on the stick (and the play
    counts it kept there) was gone after the next sync. A re-sync now keeps it:
    on a 39-track test stick 24 plays in 3 lists stayed identical over two
    syncs. Plays stay with their track when it is renamed (also when the new
    name is written into the file) and when its file on the PC cannot be
    reached. Plays of a track that left the stick are removed and counted in
    the OneLibrary step's message and the log ("21 plays kept in 3 lists, 3
    dropped"; the sync toast does not show it yet). A track whose new version
    cannot be written (stick full) keeps its last version and its plays.
    Not kept: plays in an exportLibrary.db that Rekordbox itself wrote or that
    is damaged. The sync step and the log then say so, and the old file stays
    in the stick's PIONEER folder. Not kept yet either: the history older
    players (CDJ-3000) record in export.pdb.
