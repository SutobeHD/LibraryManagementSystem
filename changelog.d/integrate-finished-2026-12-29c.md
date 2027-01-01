- SoundCloud:
  - Fixed: a long merge kept every other playlist edit waiting until it was
    done; the edit ran into its time limit and was made twice. Others now get
    their turn about once a second.
  - Fixed: a merge that ran while another library was opened put its tracks into
    the new one. It stops now and says so; no original is deleted.
  - Fixed: a merge into the name of a folder or smart list counted tracks as
    added that were not. It now asks for another name.
  - Fixed: in an XML library a downloaded track got lost when its SC_ list was
    deleted at the same moment. The list is made again.
