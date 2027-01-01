- Ranking player:
  - Fixed: every ranking run left one audio engine open, with the last track
    still decoded in memory, until the app was restarted. The player now
    closes what it opened: after 20 runs 0 stay open, before it was 20.
  - Perf: the coloured band waveform (RGB and 3-band) redraws only while a
    track plays. Paused it asked for 3600 frames a minute, now for none; when
    the ranking view is hidden it rests as well.
