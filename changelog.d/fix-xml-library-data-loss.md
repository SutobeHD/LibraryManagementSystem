- Library:
  - Fixed: a control character in an imported tag made the saved XML library
    unreadable, and starting the standalone library then replaced it with an
    empty one (21 tracks became 0). Such characters are left out when saving,
    and a file that cannot be read back never replaces the old one.
  - Fixed: the standalone library file is only created when it is missing. A
    damaged or slow file is reported with path and reason and stays untouched.
  - Fixed: an XML library that another program had replaced while it was open was
    overwritten by the next save (25 tracks became 20). That version is now kept
    as a dated copy beside the library, and the app says so.
  - Changed: "New empty library" on a file that already holds a library asks
    first and keeps the old file as a dated copy.
