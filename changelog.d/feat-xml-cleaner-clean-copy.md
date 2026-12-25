- XML Cleaner:
  - Added: the tab now cleans. It checks a Rekordbox XML and lists duplicate
    and unusable TrackIDs, the same file or the same audio listed twice,
    missing files, paths Rekordbox cannot read, broken numbers, blank titles,
    stray blanks, dead, repeated and empty playlist entries and wrong counts,
    each with the value before and after.
    A number that can mean two things ("1,234") is listed but not changed.
  - Added: you pick the fixes, leave single rows out and choose which twin
    stays. The clean copy is written next to the original under a new name
    and read back; the original and the open library are never changed.
  - Added: files with invisible control characters, an unmasked "&" or text
    in the wrong encoding, which no program opens, are repaired in the copy.
  - Changed: loading an XML as library is its own page (XML mode, Import)
    with upload progress, and no longer sends artist and label folder names
    nothing used.
  - Perf: checking a 265 MB XML takes 5 s instead of 36 s.
  - Fixed: an XML that cannot be loaded because of an unreadable number now
    says which track and which value ("TotalTime="1,234""), and the cleaner
    warns about it where it leaves such a number alone.
  - Fixed: the result table lists every kind that was found, also those you
    did not tick or nobody can fix. With a broken number left in the copy the
    headline no longer says "Clean copy written and checked".
