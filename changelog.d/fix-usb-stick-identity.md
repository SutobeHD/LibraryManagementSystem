- USB sticks:
  - Fixed: reset, sync, sync preview and the CDJ/DJM settings only touch the
    stick that was picked. When it was unplugged and another stick had got its
    drive letter, they worked on that other stick, and reset deleted its whole
    PIONEER folder. They now look for the stick right before they start and
    say that it is not connected. The USB settings view shows that message
    instead of default values. Two connected sticks with the same ID (one is
    an image of the other) are refused. Sync all is not covered yet.
  - Fixed: a drive that does not answer no longer holds up the USB scan for
    longer than 4 seconds, and a slow reset or settings save is no longer
    reported as failed while it is still running.
  - Fixed: USB settings can not be saved while another stick is being read.
