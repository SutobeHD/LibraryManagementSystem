- Library views:
  - Fixed: after a Name Fixer run, its revert or a converter rollback the open
    views kept the old titles, artists or file paths until the page was reloaded.
    Library, Artist Hub, Ranking, player, Metadata view, Track Editor and Studio
    now take the new values at once, also when you leave the Name Fixer while it writes.
  - Fixed: a converter rollback that takes longer than 10 seconds is no longer reported as
    failed while it is still running.
