- Dev dashboard:
  - Added: research plans are approved on the page. Each plan waiting for a
    sign-off has its own question with ready answers ("Freigeben",
    "Überarbeiten: …", "Nicht bauen"), a summary to unfold and links to the
    mockup and the whole plan. The pipeline section links to the question.
  - Added: "Später" sets a question aside. It moves to the group
    "Zurückgestellt", no longer counts as waiting, and can still be answered or
    taken back.
  - Changed: every open question has answers to click. Writing something is
    optional and sits in a closed part of the card.
  - Changed: `feature_map.py --check` fails when an open question has fewer than
    two different options, when two waiting questions belong to one plan, or
    when a plan at the approval gate has no question. A plan that comes back
    after a rework needs a new one, even on the same day.
