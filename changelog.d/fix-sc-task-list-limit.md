- SoundCloud:
  - Fixed: the list of download tasks grew until the app was closed and was sent
    whole with every refresh. It keeps all running downloads and the newest 500
    finished ones, so the counts on the page stop at 500 and older failures drop
    out of them.
  - Fixed: reading the list while downloads were running could fail.
