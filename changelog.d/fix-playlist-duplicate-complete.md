- Library:
  - Fixed: "Duplizieren" in the playlist tree makes a copy with the same tracks in
    the same order, doubles included, and reads it back. If something is missing,
    the message says how many tracks or which lists instead of reporting success.
  - Fixed: duplicating a folder copies the lists and folders in it. Intelligent
    lists of Rekordbox cannot be copied here; they are skipped and named.
  - Fixed: duplicating an intelligent list of Rekordbox no longer creates a smart
    list without rules (the whole library); a message says to do it in Rekordbox.
