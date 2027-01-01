- Import / Playlists:
  - Fixed: a folder dropped into the import as a playlist no longer lands in a
    folder or smart list of the same name, where its tracks were shown nowhere.
    It fills a normal playlist of that name (top level first) or makes a new
    one. No usable file, no empty playlist. Dropping the same folder again adds
    no track twice.
  - Fixed: new playlists appear in the playlist tree without a reload: after an
    import (also when every file was known already), after SoundCloud sync and
    merge, and after the sync of the artist playlists. Open folders and the
    selected playlist stay as they are.
