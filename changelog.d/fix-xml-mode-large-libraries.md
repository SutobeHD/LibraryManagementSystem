- XML library:
  - Fixed: choosing "XML" on the start screen no longer reads `rekordbox.xml`
    first. With a large file the click did nothing for half a minute and then
    failed silently; now the choice opens at once and an error is shown.
  - Fixed: opening a large XML file (own path, reload, Settings > Library, after
    a backend restart) no longer ends in a false error after 10 seconds, and a
    failed switch in the settings names the reason. The load button in the top
    bar shows that it is working and names the reason when it fails.
  - Fixed: after a mode switch in Settings > Library the header, the Library view,
    the artists and the ranking show the library that is open now, or none, instead
    of the tracks of the old one.
  - Fixed: the collection, the playlists and the ranking no longer stay empty when
    the app is too busy to answer right after a start. They ask again, show that
    they are loading, and offer "Try again" if it still fails. Refresh reads the
    tracks again too, not only the playlists. A single playlist that fails says
    "Not loaded" as well instead of "0 TRACKS".
  - Fixed: the track count in the top bar no longer stops at a partial number such
    as 1,453 of 5,075 when the library is read again while the app opens.
  - Fixed: a song that cannot be imported because the library file is not open
    is refused at once with the reason instead of after a full analysis.
  - Added: songs found in a watched folder while no library is open wait and are
    imported as soon as one is opened. Settings > Library shows how many wait.
