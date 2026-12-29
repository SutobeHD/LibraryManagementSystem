- CI:
  - Changed: The Python tests run in four parts instead of three, balanced with
    fresh times: about 317 s of tests each by calculation. Before, the slowest
    part had 620 s and came close to the 15-minute limit on a slow runner.
  - Added: Each part prints its expected test time, and a test fails when the
    table of times names a file that no longer exists.
