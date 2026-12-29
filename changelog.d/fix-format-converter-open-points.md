- Format converter:
  - Fixed: AAC in an `.mp4` file counted as lossless and ALAC in an `.m4a` as lossy. The
    codec in the file now decides, for the library subsets "All lossy" / "All lossless",
    the lossless count on the import page, the duplicate scan and the MP3 bitrate. The same
    goes for MP3 data in a `.wav` and FLAC in an `.ogg`.
  - Fixed: An AIFF, WAV or FLAC that was made from a lossy file became a 320 kbps MP3. The
    MP3 or AAC now stays at or below the bitrate of the first source, 320 is the limit.
  - Changed: The rollback list says for each batch whether it is open, partly rolled back or
    rolled back, and how big its database snapshot is. A batch that is fully rolled back can
    no longer be picked.
  - Fixed: A rollback that stopped halfway (Rekordbox started, database locked, file in use)
    could not be finished when the converted file had been edited after the conversion. An
    edit made while the rollback waited no longer blocks it either: the track goes back to
    its original, the edited file stays on disk and is named in the message.
