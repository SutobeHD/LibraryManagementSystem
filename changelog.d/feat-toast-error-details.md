- Messages:
  - Added: an error message now says in plain words why something failed. For a
    failed request it can show details (time, address, status, the backend's
    text) with a button to copy them, and it stays until it is closed. Access
    tokens and folder names are left out.
  - Fixed: some actions failed without any message: opening a library, switching
    to XML mode, unloading the library, looking for USB sticks, cancelling the
    XML cleaner, dropping a folder that cannot be read, and removing a watched
    folder.
  - Changed: opening a library may take up to 5 minutes before the app gives up,
    instead of 10 seconds.
