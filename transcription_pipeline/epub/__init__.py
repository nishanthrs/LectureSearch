"""LectureSearch book pipeline (EPUB + PDF).

Extracts book metadata and text, writes one log file per book, and indexes
book metadata + passages (with page number or loc) into Typesense.
"""
