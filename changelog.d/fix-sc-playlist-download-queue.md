- SoundCloud & Downloads:
  - Changed: downloading a whole SoundCloud playlist no longer starts every
    track at once. Three tracks load at a time and one is analysed and imported;
    the others show "Wartet" or "Wartet auf Analyse" in the Downloads view, and
    the banner counts active and waiting ones.
  - Added: a playlist track that is already in the library is linked into
    `SC_<title>` instead of being downloaded and imported a second time. Only for
    a certain match: same title and artist, lengths within 2 seconds, the local
    file lossless or at least 256 kbps, and no original offered by SoundCloud.
  - Fixed: `SC_<title>` now keeps the SoundCloud order, whatever order the
    downloads finish in. Tracks you added yourself keep their order.
  - Fixed: "Erneut downloaden?" no longer starts a second download next to one
    that is still running; those tracks are reported as already running.
  - Fixed: cards that only retry a failed import show the file's format.
