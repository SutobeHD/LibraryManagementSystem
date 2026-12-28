- Backend clean-up:
  - Changed: the API no longer offers `POST /api/track/delete` and
    `POST /api/tracks/move`. Neither could do anything; tracks are deleted
    with `DELETE /api/track/{id}` as before.
  - Fixed: rendering or slicing audio no longer waits for ever when ffmpeg
    hangs. It ends with an error after 2 minutes plus 4 times the end position
    of the cut (1 hour at most) and removes the unfinished file.
