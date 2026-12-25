"""track_edits — the Track-Editor's own store for edited cues, loops and beat grids.

Edits live in ``track_edits.db``, never in ``master.db``, an ANLZ file, the XML or on a
stick. Every row keeps the Rekordbox state it was made on (``base``), so a later writer
can apply only the differences.

``schema.py`` holds the file, ``model.py`` the one cue / grid shape and its rules,
``routes.py`` the ``/api/track-edits`` routes.
"""
