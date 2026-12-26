"""Finds the long version of a short edit: own library first, then SoundCloud.

- ``titles``: reads title + artist field (version, remixer, live / sped up, noise).
- ``scoring``: knock-out rules + points → band and a reason in words. Not calibrated yet.
- ``library``: index over the own tracks, finds longer versions already on disk.
- ``store``: ``track_suggestions.db`` (search cache, SoundCloud hits, user decisions).
- ``finder``: background SoundCloud search + the merged list per track.
- ``routes``: ``/api/extended/*``.

Nothing here downloads, writes audio files or touches Rekordbox's ``master.db``.
"""
