- USB sticks:
  - Fixed: the stick's rekordbox.xml carries the star rating on the scale
    Rekordbox reads (51 per star). It held 0-5, which Rekordbox takes for no
    stars.
  - Fixed: with a Rekordbox library, that file also carries the genre and
    the track colour. With an XML library, colours set in this app are
    written; colours from a Rekordbox export are still missing.
  - Fixed: with an XML library, every rated track had 5 stars on the stick.
    It now gets the stars it has in the library, and a changed rating is
    noticed by the metadata sync.
