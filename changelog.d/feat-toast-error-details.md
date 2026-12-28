- Messages:
  - Added: an error message now says in plain words why something failed. For a
    failed request it can show details (time, address, status, the backend's
    text) with a button to copy them, and it stays until it is closed. Access
    tokens, the folders above a file and the name of a user folder are left
    out; the last name of a path stays.
  - Fixed: some actions failed without any message: opening a library, switching
    to XML mode, unloading the library, looking for USB sticks, cancelling the
    XML cleaner, dropping a folder that cannot be read, and removing a watched
    folder.
  - Fixed: a library file that cannot be read left the loading screen up without
    a message, or Settings said "Switched". Both now show an error, and a failed
    start leads back to the start screen.
  - Fixed: a watched folder that could not be removed disappeared from the list
    although it was still watched. It now stays.
  - Fixed: play counts, insights, USB settings and failed import rows showed a
    technical text such as "Request failed with status code 500".
  - Changed: opening a library may take up to 5 minutes before the app gives up,
    instead of 10 seconds.
