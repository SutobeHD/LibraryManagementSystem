- USB stick extras:
  - Fixed: the packaged app did not contain the OneLibrary template, so a stick
    written by it got no `exportLibrary.db` and Rekordbox did not detect it. The
    template is bundled now, and a test fails when a data file the backend opens
    is missing from the package.
