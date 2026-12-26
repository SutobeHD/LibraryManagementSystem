- Rekordbox & USB:
  - Fixed: the first backup of an analysis file (`ANLZ0000.DAT/.EXT/.2EX`), the
    one Rekordbox wrote, is never deleted any more. Before, it was gone after
    four runs. The three newest backups stay as well.
  - Fixed: two runs within one second no longer overwrite each other's backup.
  - Fixed: if a backup fails, nothing is written and the error is reported.
    Before, the file was overwritten without a backup.
  - Fixed: a crash or a full disk no longer leaves a cut-off analysis file. If
    writing one file of a track fails, the others go back to their old state.
