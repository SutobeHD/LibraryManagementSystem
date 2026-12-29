- Library:
  - Fixed: "Duplizieren" in the playlist tree makes a copy with the same tracks in
    the same order and reads it back. If something is missing, the message says
    how many tracks or which lists instead of reporting success. Tracks that are
    in a list twice are copied twice in the Rekordbox library only; an XML library
    holds a track once per list, so the copy is shorter and the message says so.
  - Fixed: duplicating a folder copies the lists and folders in it. Intelligent
    lists of Rekordbox cannot be copied here; they are skipped and named.
  - Fixed: duplicating an intelligent list of Rekordbox no longer creates a smart
    list without rules (the whole library); a message says to do it in Rekordbox.
