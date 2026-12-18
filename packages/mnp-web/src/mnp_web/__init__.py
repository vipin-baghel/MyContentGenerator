"""mnp-web — a local operator surface over mnp-story and mnp-produce. PRD 12.

A surface over the existing programs, not a new program: the work happens in
`mnp-story` and `mnp-produce` subprocesses writing the same bundles to the same
directories, and this package reads what they write. It imports `mnp_core` and
neither half (PRD 12.3), which `.importlinter` enforces.
"""

__version__ = "0.1.0"
