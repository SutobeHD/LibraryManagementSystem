- Library:
  - Fixed: Name Fixer: "Revert this run" only works in the library the names were fixed in. With
    another library open it wrote the old names into that one. It now says so and changes nothing.
    After an import or a new library the old names can be reverted in the backup file, opened
    with "Defined Path".
  - Fixed: Name Fixer: opening another library while names are being fixed or reverted no longer
    lets the rest of the run write into the new one.
