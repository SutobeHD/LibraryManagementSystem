- Analysis:
  - Fixed: analysing several tracks at once on a fresh installation could
    leave a damaged code cache behind. Every analysis after that crashed until
    the cache was deleted by hand. The cached files can no longer overwrite
    each other.
  - Fixed: after a crash of one analysis process, every later analysis failed
    until the app was restarted. Now the next track starts new processes; only
    the tracks that were running at that moment report an error.
  - Changed: the code cache lies in the app data folder
    (`MusicLibraryManager/numba`), one folder per library version, so an
    update never meets old files.
