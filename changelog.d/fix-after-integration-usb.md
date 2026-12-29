- USB sticks:
  - Fixed: if the cues of some tracks cannot be loaded from the library, the stick
    keeps the ones it has, but only the log said so. The message after a sync, "Sync
    all" and the metadata sync now gives the number of these tracks,
    and how many of them had no cues on the stick to keep.
  - Fixed: a track whose folder or file name is stored with its umlauts in another
    Unicode form was not recognised on the stick when its cues had to be kept or its
    values compared. It is now found.
