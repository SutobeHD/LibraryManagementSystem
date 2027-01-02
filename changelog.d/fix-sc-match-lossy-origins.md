- SoundCloud playlist download:
  - Fixed: a library file converted from AAC, or from an MP3 of unknown
    bitrate, counted as lossless, so the better SoundCloud version was never
    downloaded. Every known lossy original counts now.
  - Fixed: a WAV that is empty or cannot be read was linked instead of
    downloading the track. A WAV with an MP3 320 or 256 inside is no longer
    downloaded again because its length was rounded.
  - Fixed: after a converted file was renamed or replaced by a purchased one,
    the download and the "Low quality" list still went by the old file.
  - Fixed: a track whose MP3 inside a WAV breaks off early was linked instead
    of downloaded, and a large cover counted as audio quality.
  - Fixed: a library file on a locked drive (BitLocker) is treated as missing
    and no longer disturbs the check of the other tracks of the playlist.
