- Import:
  - Fixed: with "Backup originals" off, the original of a converted track stays
    in its folder. Watched folders and the folder scan no longer import it a
    second time, also after the converted track was renamed or moved. If that
    track has left the library, or other audio lies under the same name, the
    file is imported as usual.
  - Fixed: a file in a watched folder that is no audio file, or has a format the
    library cannot hold, showed up as Failed after every start of the app. It
    now shows once and is tried again when the file changes. An import you start
    yourself always tries and shows the error.
