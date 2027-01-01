- USB stick extras:
  - Fixed: when an artist or title folder on the stick ended in a dot, a sync
    after a rename could replace another track's file in that folder. Windows
    drops the last dot of a folder name, so the file there was not seen. Both
    files are kept now, and a file that is already in place is no longer
    reported as moved on every sync.
