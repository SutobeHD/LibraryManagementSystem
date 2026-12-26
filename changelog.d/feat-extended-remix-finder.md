- Extended versions:
  - Added: backend that finds the long version of a short edit
    (`/api/extended/*`, no screen yet). It looks in your own library first,
    then on SoundCloud (search only, cached, at most 300 searches per run).
    Every hit says where it is, how much longer it is and why it fits.
    Remixes by someone else, live and sped-up versions are left out. Without
    a SoundCloud login you still get the library hits. Nothing is downloaded,
    and the score limits are not calibrated yet.
