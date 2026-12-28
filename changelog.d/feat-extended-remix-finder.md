- Extended versions:
  - Added: backend that finds the long version of a short edit
    (`/api/extended/*`, no screen yet). It looks in your own library first,
    then on SoundCloud (search only, cached, at most 300 searches per run).
    Every hit says where it is, how much longer it is and why it fits.
    Versions whose title names another remix, live or sped-up are left out,
    also when "Free DL" or a year stands next to it. Without
    a SoundCloud login you still get the library hits. Nothing is downloaded,
    and the score limits are not calibrated yet.
