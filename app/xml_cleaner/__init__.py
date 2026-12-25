"""XML Cleaner: defect report of a Rekordbox library XML and a clean copy of it.

Read ``source`` (byte index) -> ``defects`` (report) -> ``writer`` (clean copy), run as
background jobs by ``service`` behind ``routes`` (``/api/xml/clean/*``).

The original file is only ever opened for reading, and nothing here loads a file as the
app's library (that is ``app/xml_upload.py``) or touches an audio file.
Plan + decisions: docs/research/implement/inprogress_xml-cleaner-clean-copy.md.
"""
