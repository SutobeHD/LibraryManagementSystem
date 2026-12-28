- Backend clean-up:
  - Changed: the API no longer offers `POST /api/track/delete` and
    `POST /api/tracks/move`. Neither could do anything; tracks are deleted
    with `DELETE /api/track/{id}` as before.
