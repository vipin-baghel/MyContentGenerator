"""Builders shared by tests."""

from __future__ import annotations


def plan_reply(*, framing: str = "light", formats=("post", "reel"), body: int = 2) -> dict:
    """A well-formed plan reply, as a backend would return it."""
    reply: dict = {}
    if "post" in formats:
        reply["post"] = {
            "image_subject": "a marble statue in a dark hall, single shaft of light",
            "emphasis": ["discipline", "nonsense"],
            "hook_slide": "Read this twice.",
            "cta_slide": "Save this.",
            "caption_hook": "Two kinds of pain.",
            "caption_body": "One hurts now.\nOne hurts later.",
            "hashtags": ["discipline", "#Mindset", "#mindset", "#stoic"],
            "alt_text": "A statue in a dark hall.",
        }
    if "reel" in formats:
        reel: dict = {
            "quote_image_subjects": ["a mountain ridge at dawn", "a lone runner on a road"],
            "quote_emphasis": ["discipline"],
            "cover_text": "Choose your pain",
            "caption_hook": "Read this before you quit.",
            "caption_body": "It gets lighter.",
            "hashtags": ["#discipline", "#motivation"],
        }
        if framing in ("light", "full"):
            reel["hook"] = {
                "vo": "Everyone wants the result.",
                "on_screen": "Everyone wants results",
                "image_subject": "a crowded start line seen from above",
            }
            reel["cta"] = {"vo": "Save this for tomorrow.", "on_screen": "Save this"}
        if framing == "full":
            reel["body"] = [
                {
                    "vo": f"Body line number {i}.",
                    "on_screen": f"Body {i}",
                    "image_subject": f"scene number {i}",
                }
                for i in range(1, body + 1)
            ]
        reply["reel"] = reel
    return reply
