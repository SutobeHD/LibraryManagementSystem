- App start:
  - Fixed: after an XML import, a restart of the backend stopped the player and started the
    ranking view again although the same library came back.
  - Fixed: when the backend was restarted from outside while an XML library was open, the app
    could take over the Rekordbox library of the fresh backend, stop the player and then fail
    to reopen the XML file. It now waits until its own library is back.
  - Fixed: when the backend refuses the picked library mode, the app says so and goes back to
    the mode choice.
