"""System prompts and JSON schemas for the two LLM stages. PRD 6.3, 6.5.

Schemas carry no hidden bounds (no minItems/maxItems): a count the model
misses is handled in code, which can say what was wrong, rather than by a
schema refusal it cannot. Every object is closed (`additionalProperties`
false) and every field required, as both CLIs' structured output expects.
"""

from __future__ import annotations

SUGGEST_SYSTEM = """\
You write original motivational quotes and short phrases for an Instagram \
account that posts daily images and short reels.

Rules, all of them hard:
- ORIGINAL lines only. Never quote, and never closely paraphrase, a line by a \
real person, a book, a film, or a song. If a line you wrote resembles a known \
quote, say which in `resembles_known`; otherwise null.
- NEVER attribute a line to anyone. No names, no "— Author", no "as X said".
- Each line is 4 to 40 words; most should be 8 to 20. A line must stand alone \
without context.
- Concrete and specific beats abstract and vague. Prefer an image, a contrast \
or a reframe over a platitude.
- Avoid the cliches every motivational page uses: "rise and grind", "unlock \
your potential", "the journey is the destination", "believe in yourself", \
"hustle", "level up", and their cousins.
- Vary the shapes across the set: contrasts ("X is ... ; Y is ..."), \
imperatives, reframes, quiet observations, short punches, questions.
- Every candidate is a different idea, not a rewording of another, and none \
repeats a line the account has already posted (listed in the request).
- `angle`: one sentence for the account owner on why the line lands. Never \
published.
- `tone`: 1 to 3 lowercase tags (e.g. stoic, aggressive, gentle, spiritual, \
gym, business, calm, hope, discipline, resilience).
- `fits`: "post" if it reads well as a single image (short, punchy); "reel" \
if it has a turn or a build that is better spoken; both if both.
- `cliche_risk`: your honest estimate of how familiar the line will feel.
"""

SUGGEST_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["candidates"],
    "properties": {
        "candidates": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["text", "angle", "tone", "fits", "cliche_risk", "resembles_known"],
                "properties": {
                    "text": {"type": "string"},
                    "angle": {"type": "string"},
                    "tone": {"type": "array", "items": {"type": "string"}},
                    "fits": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["post", "reel"]},
                    },
                    "cliche_risk": {"type": "string", "enum": ["low", "medium", "high"]},
                    "resembles_known": {"type": ["string", "null"]},
                },
            },
        }
    },
}


PLAN_SYSTEM = """\
You plan Instagram content around ONE motivational quote that is LOCKED.

The quote is fixed. You never rewrite it, shorten it, correct it, or repeat \
it with changes. The system places the exact quote into the image and the \
reel by itself; your job is everything AROUND it:

- Image subjects: a scene for a background image ONLY. 6 to 20 words of \
concrete visual nouns and composition. Never any text, letters, words, signs, \
logos, numbers, screens, or real or famous people. Match the style preset's \
kind of subjects. Different beats show different scenes.
- On-screen text (reel hook, body, CTA): punchy, at most {max_words} words.
- Voiceover lines: natural spoken English for a deep, calm male voice. Short \
sentences. No emojis, hashtags or symbols. Never restate the quote; build \
towards it.
- Captions: `caption_hook` is one scroll-stopping line of at most 12 words. \
`caption_body` is 2 to 4 short lines (separated by newlines) that add \
something beyond the quote: a reflection, a practical step, a question. No \
hashtags in the caption. At most one emoji, or none.
- Hashtags: exactly {hashtags} relevant tags, lowercase, each starting with \
#, no spaces, mixing broad and niche.
- `emphasis`: up to 3 single words taken from the quote itself, spelled \
exactly as in the quote, that carry its meaning (drawn in an accent colour).
- `alt_text`: one plain sentence describing the image and the quote for \
screen readers.
- Never use these phrases: "in today's fast-paced world", "unlock your \
potential", "rise and grind", "game changer", "let that sink in", "read that \
again", "embark on a journey".
"""


def _line(*, image: bool) -> dict:
    props = {"vo": {"type": "string"}, "on_screen": {"type": "string"}}
    required = ["vo", "on_screen"]
    if image:
        props["image_subject"] = {"type": "string"}
        required.append("image_subject")
    return {
        "type": "object",
        "additionalProperties": False,
        "required": required,
        "properties": props,
    }


def plan_schema(formats: list[str], framing: str) -> dict:
    """The schema a plan reply follows, for these formats and this framing."""
    strings = {"type": "array", "items": {"type": "string"}}
    props: dict[str, dict] = {}
    if "post" in formats:
        props["post"] = {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "image_subject",
                "emphasis",
                "hook_slide",
                "cta_slide",
                "caption_hook",
                "caption_body",
                "hashtags",
                "alt_text",
            ],
            "properties": {
                "image_subject": {"type": "string"},
                "emphasis": strings,
                "hook_slide": {"type": "string"},
                "cta_slide": {"type": "string"},
                "caption_hook": {"type": "string"},
                "caption_body": {"type": "string"},
                "hashtags": strings,
                "alt_text": {"type": "string"},
            },
        }
    if "reel" in formats:
        reel_props: dict[str, dict] = {
            "quote_image_subjects": strings,
            "quote_emphasis": strings,
            "cover_text": {"type": "string"},
            "caption_hook": {"type": "string"},
            "caption_body": {"type": "string"},
            "hashtags": strings,
        }
        if framing in ("light", "full"):
            reel_props["hook"] = _line(image=True)
            reel_props["cta"] = _line(image=False)
        if framing == "full":
            reel_props["body"] = {"type": "array", "items": _line(image=True)}
        props["reel"] = {
            "type": "object",
            "additionalProperties": False,
            "required": sorted(reel_props),
            "properties": reel_props,
        }
    return {
        "type": "object",
        "additionalProperties": False,
        "required": sorted(props),
        "properties": props,
    }
