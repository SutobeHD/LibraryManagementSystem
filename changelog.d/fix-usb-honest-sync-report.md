- USB sticks:
  - Fixed: after a sync the message says what happened on the stick: how many
    tracks were written and how many plays of the player history were kept.
    Warnings (skipped tracks, a play history that could not be kept, a backup
    of a foreign library) were only in the log. They are now in the message,
    which stays longer and is no longer green then.
  - Fixed: "Sync all" reported success even when a stick failed, and gave up
    waiting after 10 seconds. It now names each stick that failed and why.
  - Fixed: a sync or "Initialize" for a drive or folder that is not there says
    that the stick is not connected. Before, it ended in a server error, or the
    missing folder was created.
