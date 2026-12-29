- Library & Editor:
  - Fixed: My Tags could be created and assigned over the API while an XML
    library was open. The app answered "success", but the tags were gone after a
    restart, because the Rekordbox XML has no field for them. Such a change is now
    refused with a plain message; My Tags work in Rekordbox live mode only.
  - Fixed: the My Tag list in the Ranking view showed the four groups (SubGenre,
    Components, ...) as if they were tags. They are gone, and two tags with the
    same name now show the group they belong to.
  - Fixed: saving cues or a beat grid for a track that is not in the library
    answered "success". It is now refused and nothing is written. A save that
    fails on disk is reported as failed.
