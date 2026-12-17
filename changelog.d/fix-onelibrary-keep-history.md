- Playlists and the USB stick:
  - Fixed: every sync rebuilt the stick's exportLibrary.db from scratch, so the
    history a CDJ-3000X, OPUS-QUAD or XDJ-AZ recorded on the stick (and the play
    counts it kept there) was gone after the next sync. A re-sync now keeps it:
    on a 39-track test stick 24 plays in 3 lists stayed identical over two
    syncs, and also when an artist rename moved a file. Plays of a track that
    left the stick are removed and counted in the OneLibrary step's message and
    the log ("21 plays kept in 3 lists, 3 dropped"; the sync toast does not
    show it yet). A track whose new file cannot be written (stick
    full) keeps its last version and its plays. Not yet kept: the history older
    players (CDJ-3000) record in export.pdb.
