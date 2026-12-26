- Library & Metadata:
  - Fixed: after Smart Rename the Ranking queue, the label and album track lists, the
    editor's browser, the open editor and the player bar kept the old file path, so a
    renamed track said "Cannot play". They now take the new path at once; a track that is
    playing plays on, and unsaved editor changes stay.
  - Fixed: "Save & Next" in Ranking wrote the old comment back over a Batch Comment. It
    now saves only the fields you changed; an edit you have not saved yet stays.
