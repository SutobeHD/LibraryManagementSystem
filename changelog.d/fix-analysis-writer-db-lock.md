- Library:
  - Fixed: with an XML library, an edit made while the library was still loading
    could write the part loaded so far over the library file. With 5000 tracks,
    4 of 16 tries left 139 to 169 tracks in the file while the app said "Library
    loaded"; in the other 12 the edit was lost. An edit now waits until loading
    is done.
  - Fixed: in the live Rekordbox library, an edit made during a reload was
    saved, but the app went back to showing the old value.
  - Fixed: an XML library with one malformed number failed to load, but its
    first tracks stayed open, and the next edit wrote only those back (a file of
    20 tracks was left with 10). After a refused XML import the same happened to
    the library you had open. A failed load now changes nothing.
  - Fixed: after switching to another XML library, a playlist with the same name
    and position as one in the library before also listed that one's tracks, and
    saved them.
