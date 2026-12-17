- Quality A-D (new tab in Utilities):
  - Fixed: a track renamed with Smart Rename (or relocated in Rekordbox) keeps
    its measurement and your own tier. Before, it counted as never measured, the
    next scan measured it again (a whole-library rename: the whole scan, about
    35 minutes) and your tier was gone without a word. After a conversion to
    another format your tier stays too and says it was set on an older version
    of the file; the new file is measured again.
  - Fixed: an MP3 whose ID3 tag has a version the tag reader does not know
    (ID3v2.5) was never measured - every scan counted it as failed and tried it
    again. It is now measured like any other file.
