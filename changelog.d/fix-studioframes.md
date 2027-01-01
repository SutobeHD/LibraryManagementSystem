- Studio:
  - Fixed: on a 60 Hz screen the waveform stayed coarse for good after a few
    slow moments. It is now back at full detail a few seconds after the last one.
  - Perf: on a slow PC the waveform picture was built again in every frame, 1800
    times in 1800 slow frames. It is now built once per change of detail, 4
    times in the same test, and the old pictures are freed at once.
  - Perf: the hidden Studio timeline asks for no frames any more (3600 in 3600
    before). Playback goes on, and the view is at the playhead when you return.
