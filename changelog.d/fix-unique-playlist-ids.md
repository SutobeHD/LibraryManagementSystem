- Library:
  - Fixed: in XML mode two playlists, folders or tracks created right after each
    other no longer get the same id. Before, two lists could share their tracks, a
    folder could become its own parent, and a track could replace the one before.
  - Changed: duplicating a folder no longer waits before each list it creates.
