- Library:
  - Fixed: in XML mode two playlists, folders or tracks created right after each
    other no longer get the same id. Before, two lists could share their tracks, a
    folder could become its own parent, and a track could replace the one before.
  - Fixed: importing a Rekordbox XML in XML mode adds every new track. Before, most
    of them replaced each other (26 of 5000 were left) and the import still
    reported all of them as added.
  - Changed: duplicating a folder no longer waits before each list it creates.
