"""Stages 2-4: a story bundle in, a narrated, illustrated video out.

Never imports mnp_story, and carries no LLM SDK — this package must run with
no LLM SDK installed and no LLM key present (NFR10). It reads a bundle's
`script.json` and `bundle.json` and nothing else of the story side (PRD 4.5).
"""

__version__ = "0.1.0"
