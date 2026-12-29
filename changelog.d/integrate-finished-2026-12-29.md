- Artist hub:
  - Fixed: the first visit to the Artists page of a new installation could fail with
    "Failed to load the artist hub": its parallel requests created the store at the same
    time and got "database is locked".
