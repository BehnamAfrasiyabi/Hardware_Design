"""Edits of saved Altium files for the few fields the live bridge cannot write.

Every tool here works on a document that is **closed in Altium**: Altium writes its own copy of an open document
over the file at the next save. A tool changes bytes of fixed length inside one stream and nothing else; the file
is copied first, read back afterwards, and the copy is put back when anything but the intended bytes differs
(``storage.overwrite_checked``). Open the document in Altium afterwards, look at the result and save it there.

    pcbtexts    texts of a board: angle, height, stroke font, TrueType font, inverted rectangle
"""
