- SoundCloud & Downloads:
  - Changed: downloading a whole SoundCloud playlist no longer starts every
    track at once. Three tracks load at a time and one is analysed and imported;
    the others show "Wartet" or "Wartet auf Analyse" in the Downloads view, and
    the banner counts active and waiting ones.
  - Added: a playlist track that is already in the library is linked into
    `SC_<title>` instead of being downloaded and imported a second time. Only for
    a certain match: same title and artist, lengths within 2 seconds, the local
    file lossless or at least 256 kbps, and no original offered by SoundCloud. An
    `.m4a` counts with its real rate, not with the 1411 kbps Rekordbox stores for it.
    So does a `.wav` with an MP3 inside, and a file the app knows was made from an MP3.
  - Fixed: `SC_<title>` now keeps the SoundCloud order, whatever order the
    downloads finish in. Tracks you added yourself keep their order.
  - Fixed: "Erneut downloaden?" no longer starts a second download next to one
    that is still running; those tracks are reported as already running.
  - Fixed: cards that only retry a failed import show the file's format.
  - Fixed: the button for a single SoundCloud link stays locked with a spinner
    until that track is loaded; a running playlist does not lock it.
  - Fixed: a SoundCloud link entered while the previous download is being started
    stays in the field.
  - Fixed: a track that waited long in the queue starts with a fresh SoundCloud
    login. If the login has expired, the card says so instead of the app saving a
    stream where the original was offered.
