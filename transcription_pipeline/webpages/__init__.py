"""LectureSearch web page scraping pipeline.

Fetches web pages (technical blogs/articles), extracts clean text with metadata,
writes one log file per page, and optionally indexes pages + passages into
Typesense.
"""
