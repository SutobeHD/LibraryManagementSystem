- USB metadata sync (PC test):
  - Changed: No change in behaviour. The metadata sync fixes of the last review
    are now proven on a copy of the real library (5075 tracks, 24-track folder
    sticks, live mode): every step ended as expected and a repeated run of the
    same sync reported "Nothing to write"; after "USB is Main" the next Smart
    or "PC is Main" run first rebuilds `export.pdb` and `rekordbox.xml`. Still
    open: writing stick values into the library with Rekordbox really closed, a
    real USB stick in a player, and XML mode, where every rated track gets five
    stars on the stick (older bug, found in the review).
