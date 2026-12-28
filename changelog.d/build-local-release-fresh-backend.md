- Release:
  - Fixed: the local release script could pack a backend that was months older
    than the code. It now stops when the backend is older than its sources, or
    the installer older than the backend, and names both files and dates. It
    also refuses the empty placeholder that stands in for the backend in CI and
    development checkouts.
  - Fixed: the script took the first installer it found, which could be an old
    version. It takes the newest one.
  - Fixed: a dry run of the script deleted and created the local version tag.
    It now changes nothing.
  - Fixed: the release texts offered an AppImage that is not built and called
    the installers signed. They name the files that exist (`.msi`, `.exe`,
    `.dmg`, `.deb`, `.rpm`) and say that none is signed.
