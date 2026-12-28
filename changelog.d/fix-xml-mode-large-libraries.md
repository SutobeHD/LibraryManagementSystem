- XML library:
  - Fixed: choosing "XML" on the start screen no longer reads `rekordbox.xml`
    first. With a large file the click did nothing for half a minute and then
    failed silently; now the choice opens at once and an error is shown.
  - Fixed: opening a large XML file (own path, reload, Settings > Library, after
    a backend restart) no longer ends in a false error after 10 seconds, and a
    failed switch in the settings names the reason.
  - Fixed: a song that cannot be imported because the library file is not open
    is refused at once with the reason instead of after a full analysis.
  - Added: songs found in a watched folder while no library is open wait and are
    imported as soon as one is opened. Settings > Library shows how many wait.
