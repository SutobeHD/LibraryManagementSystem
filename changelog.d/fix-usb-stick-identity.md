- USB sticks:
  - Fixed: reset, sync, sync preview and the CDJ/DJM settings only touch the
    stick that was picked. When it was unplugged and another stick had got its
    drive letter, they worked on that other stick, and reset deleted its whole
    PIONEER folder. They now look for the stick right before they start and
    say that it is not connected. The USB settings view shows that message
    instead of default values. Two connected sticks with the same ID (one is
    an image of the other) are refused, also when the drive used last does
    not answer and only the copy does. Saving a profile (any playlist click)
    does not move it to the copy's drive in that case. Not covered yet: Sync all, and a copy
    that already sits on the drive letter used last while the original hangs.
  - Fixed: a drive that does not answer no longer holds up the USB scan for
    longer than 4 seconds, and a slow reset or settings save is no longer
    reported as failed while it is still running.
  - Fixed: USB settings can not be saved while another stick is being read.
  - Fixed: a registered stick that is not plugged in is shown as not connected,
    with Sync Now, Reset USB and Rename disabled. The USB view said that it had
    no Rekordbox library and offered to initialize whatever holds its old letter.
  - Fixed: the USB Library list was shown twice for a connected stick, and once
    inside the Select Playlists box for a stick that is not plugged in. Now it is
    shown once, and only for a connected stick.
