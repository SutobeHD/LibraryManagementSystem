- Performance (backend):
  - Fixed: assigning, excluding or clearing a track on an artist page answered with
    the track's full row including its beat grid (~26 kB per click on a real
    library). It now answers with the light row (~1 kB); `light=false` keeps the
    full one.
  - Fixed: starting a duplicate scan froze the whole app for about 1.4 s on a
    5000-track library while it checked every file path. The check now runs in
    the background.
