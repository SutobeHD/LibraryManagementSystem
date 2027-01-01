- SoundCloud & Downloads:
  - Fixed: a failed download now says why: the track is DRM protected, only the
    30-second preview is available, your account has no access, SoundCloud offers
    nothing, or the network failed. Before, all of these read "private or paywall".
  - Fixed: a stream playlist is checked before it is loaded. If it points to a
    server that does not belong to SoundCloud, the download stops.
  - Fixed: covers are only loaded from SoundCloud's own servers, up to 10 MB, and
    only as JPEG or PNG. A PNG cover is no longer labelled as JPEG.
  - Added: a track without its own cover gets the uploader's profile picture, as on
    SoundCloud itself.
  - Fixed: the key tag is now written to M4A files (AAC and ALAC). It was dropped.
