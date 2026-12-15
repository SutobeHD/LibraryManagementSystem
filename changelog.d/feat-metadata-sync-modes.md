- USB stick extras:
  - New: the metadata sync modes that were shown disabled now work. Manual
    "PC is Main" sends the ticked categories (ratings, colour, comment, hot
    cues, memory cues, beat grid) to the stick and keeps the stick's own value
    for the rest. Manual "USB is Main" takes ratings, colours and comments
    changed on the stick (on a CDJ or another PC) into the library; cues and
    beat grids cannot go that way yet. Smart takes each value from the side
    that changed since the last sync; when both sides changed, the newer
    change wins and is listed as a conflict. Preview shows the plan and writes
    nothing, and a sync with nothing to change writes nothing. Writing into the
    library is refused while Rekordbox runs and makes a backup of the library
    database first.
  - Fixed: a sync started after the USB view had listed the stick could fail
    with "exportLibrary.db on the stick is in use by another program": the view
    kept the stick's database open. When the stick part of a metadata sync
    fails after values went into the library, the message now says so.
