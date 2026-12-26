- Library & Collection:
  - Fixed: saving an XML library (Standalone & XML mode) no longer drops what the
    app does not edit. Play count, year, date added, bit rate, sample rate, composer,
    remixer, grouping, mix, track number, colour and attributes the app does not know
    stay as the file had them, also the `PRODUCT` entry. An existing `Colour` follows
    when you change a track's colour.
  - Fixed: file paths with a `%` and paths on a network share (`\\nas\music\a.mp3`)
    survive saving and loading. Locations are written percent-encoded like Rekordbox
    writes them; files saved by older versions still load.
  - Fixed: playlists that name their tracks by path (`KeyType="1"`) are no longer
    empty, and a track that is in a playlist twice stays there twice. Removing or
    moving such a track takes its first entry.
  - Fixed: when tracks of an XML file share one TrackID, all are kept. The later ones
    get a new number and a notice says how many.
