- USB:
  - Fixed: "Sync All" could write to the wrong stick when Windows had given a
    stick's old drive letter to another one. It now finds every stick by its ID,
    skips one that is missing or there twice with an error, and goes on with the
    others.
  - Fixed: a sync stops when its stick is removed or replaced while it runs,
    instead of writing on to the stick that took over the drive letter.
  - Fixed: Eject, play history, play counts and the stick's contents refuse a
    stick that is not the selected one.
  - Changed: "Sync All" uses the path length limit of the stick's real file
    system, like a single sync.
