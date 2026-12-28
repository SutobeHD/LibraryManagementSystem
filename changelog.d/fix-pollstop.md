- Background status checks:
  - Fixed: an import could stay at "Analyzing" for good and block the next one
    when the backend no longer knew the file (restart, or more than 500 files
    at once). After 5 answers without it the row now ends with "Status no
    longer available, check the library" and the next import can start.
  - Fixed: a phrase batch the backend has lost was asked about every 1.5 s for
    good. It now stops at the first such answer and says why; the reason a
    batch failed is shown too.
  - Fixed: without a loaded library the app asked for its status every second
    and redrew itself each time. It now asks every 5 s unless a load runs, and
    redraws only when something changed. After an XML import or a new empty
    library it asks at once.
  - Fixed: the "Live" icon of the download view turns only while a task runs.
  - Changed: the app no longer sends a heartbeat every 5 s; nothing used it.
  - Fixed: when the backend was restarted while the app stayed open, every
    change ended with "Unauthorized" until the page was reloaded. The app now
    picks up the new session by itself and repeats the request, but only when
    the library that was open came back.
