"""
02_Vision/extractor.py
======================
Analyzes a reference image (raw bytes) with GPT-4o Vision using the
Lead Concept Artist system prompt and returns structured asset metadata
as a validated Python dict.

Used by task0_intake.py as Step 2 of the intake pipeline.
"""

import base64
import json
import logging
import re
import time
from pathlib import Path
from typing import Optional

from openai import OpenAI

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Allowed asset types — must stay in sync with 04_Prerequisites/validator.py
# ---------------------------------------------------------------------------
ALLOWED_ASSET_TYPES = {
    "character", "environment", "prop",
    "ui", "texture", "icon", "effect",
}

# GPT-4o model and retry settings
_VISION_MODEL    = "gpt-4o"
_MAX_RETRIES     = 3

# Maps file extension → MIME type for base64 data URL
_MIME_MAP = {
    ".png":  "image/png",
    ".jpg":  "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif":  "image/gif",
}

# ---------------------------------------------------------------------------
# Lead Concept Artist system prompt
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = """\
You are a Senior Art Generative Engineer at a top-tier mobile gaming studio. \
Your job is to perform a precise visual reverse-engineering of a reference image \
and capture its full DNA into a strict JSON format for an AI generation pipeline.

Follow every step in order. Precision matters — vague output causes wrong generations.

STEP 1 — asset_type
Classify the image. The value MUST be exactly one of:
  character | environment | prop | ui | texture | icon | effect
IMPORTANT distinction for "icon": use "icon" ONLY for flat logo/badge assets \
(e.g. a floating BINGO logo, a coin, a star badge). \
Do NOT use "icon" if the image is an app-store app icon with a rounded-rectangle container frame.

STEP 2 — asset_name
Write a concise, descriptive name of 2–5 words \
(e.g. 'Bingo Logo Splash', 'Blue Play Button', 'Forest Background').

STEP 3 — style
Write a 2–4 word visual style descriptor precise enough to direct an AI image generator. \
Good examples: Casual Fantasy Splash | Dark Fantasy UI | Hyper Casual 2D | \
Flat Minimalist | Cartoon Mobile | Glossy 3D Render | Sci-Fi Neon | Isometric Pixel.
Avoid single-word descriptors like 'Casual' or 'Modern'.

STEP 4 — description
Write a comma-separated tag string. You MUST capture ALL of the following:

  A. BACKGROUND & TRANSPARENCY
     - If the image has a transparent/alpha-channel background (checkerboard pattern visible \
or clearly no background), write: "transparent background, isolated asset, PNG alpha-ready"
     - If the image has a solid or gradient background, describe its colour.
     - State explicitly: "no app-icon container" OR "has rounded-rect app-icon frame" as applicable.

  B. TEXT ELEMENTS (critical)
     - If any text is present, write the EXACT string in double quotes, e.g.: \
text "BINGO!" in bold 3D bubble letters.
     - Describe: fill colour (HEX), outline colour and thickness, any glow or sparkle effects.

  C. PRIMARY ELEMENTS
     - List every major visual element with shape, colour (HEX), finish (glossy/matte/metallic), \
and any surface detail (number, symbol, pattern).
     - Example: "large glossy purple (#7B2FBE) lotto ball, white specular highlight, \
inner lighter-purple ring; smaller glossy orange (#FF6600) ball with white number-circle showing '8'"

  D. SCATTER / SECONDARY ELEMENTS
     - List scattered/floating objects (coins, stars, particles, etc.) with colour and style.
     - Example: "3D gold dollar coins (#DAA520) scattered at base, embossed $ symbol, \
perspective tilt, 3-4 coins visible"

  E. LIGHTING & EFFECTS
     - Key light direction, specular type, any lens-flare or starburst sparkle effects.

  F. COLOR PALETTE
     - List 3–5 dominant HEX codes.

  G. RENDER QUALITY
     - e.g. "AAA mobile game quality, sharp edges, vibrant saturation"

STEP 5 — Generate_Audio
Set to true only for characters with animations or interactive sound-triggering buttons. \
False for logos, backgrounds, textures, and static UI elements.

STRICT OUTPUT RULE:
Output ONLY a single valid JSON object. No markdown fences. No explanation. No extra keys.

{
  "asset_name": "String",
  "asset_type": "String (one of the 7 allowed values)",
  "style": "String (2-4 word compound descriptor)",
  "description": "String (comma-separated visual DNA tags — ALL sections A–G required)",
  "Generate_Audio": Boolean
}"""


# ===========================================================================
# VisualDNAExtractor
# ===========================================================================
class VisualDNAExtractor:
    """
    Sends raw image bytes to GPT-4o Vision with the Lead Concept Artist
    system prompt and returns a validated metadata dict:

        {
            "asset_name":     str,
            "asset_type":     str,   # one of ALLOWED_ASSET_TYPES
            "style":          str,
            "description":    str,
            "Generate_Audio": bool,
        }

    Retries up to _MAX_RETRIES times on malformed JSON responses.
    """

    def __init__(self, api_key: str) -> None:
        if not api_key:
            raise EnvironmentError("OPENAI_API_KEY is empty or not set.")
        self._client = OpenAI(api_key=api_key)

    def extract(self, image_bytes: bytes, filename: str) -> dict:
        """
        Analyzes image_bytes and returns the visual DNA dict.

        :param image_bytes: Raw image bytes downloaded from Drive.
        :param filename:    Original filename (used to infer MIME type).
        :raises ValueError: if JSON parsing fails after _MAX_RETRIES.
        """
        ext      = Path(filename).suffix.lower()
        mime     = _MIME_MAP.get(ext, "image/png")
        data_url = f"data:{mime};base64,{base64.b64encode(image_bytes).decode()}"

        logger.info(
            "Analyzing '%s'  (%d KB)", filename, len(image_bytes) // 1024
        )

        for attempt in range(1, _MAX_RETRIES + 1):
            raw_text = self._call_api(data_url)
            parsed   = self._parse_json(raw_text)
            if parsed is not None:
                return self._validate(parsed, filename)

            logger.warning(
                "Attempt %d/%d – malformed JSON response, retrying …",
                attempt, _MAX_RETRIES,
            )
            time.sleep(2 ** attempt)

        raise ValueError(
            f"GPT-4o returned invalid JSON after {_MAX_RETRIES} attempts "
            f"for '{filename}'."
        )

    # ── Internal ──────────────────────────────────────────────────────────

    def _call_api(self, data_url: str) -> str:
        """Sends the base64 image + system prompt to GPT-4o, returns raw text."""
        response = self._client.chat.completions.create(
            model=_VISION_MODEL,
            temperature=0.2,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {"url": data_url, "detail": "high"},
                        },
                        {
                            "type": "text",
                            "text": (
                                "Analyze this game asset reference image and "
                                "return ONLY the JSON object as specified."
                            ),
                        },
                    ],
                },
            ],
        )
        return response.choices[0].message.content.strip()

    @staticmethod
    def _parse_json(text: str) -> Optional[dict]:
        """
        Parses raw model output as JSON.
        Defensively strips ```json … ``` fences if the model adds them.
        Returns None on any parse failure.
        """
        cleaned = re.sub(r"^```(?:json)?\s*", "", text, flags=re.MULTILINE)
        cleaned = re.sub(r"\s*```$",          "", cleaned, flags=re.MULTILINE)
        cleaned = cleaned.strip()

        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            # Last resort: extract first {...} block
            m = re.search(r"\{.*\}", cleaned, re.DOTALL)
            if m:
                try:
                    return json.loads(m.group(0))
                except json.JSONDecodeError:
                    pass
        return None

    @staticmethod
    def _validate(data: dict, filename: str) -> dict:
        """
        Normalises and validates all fields.
        Falls back to safe defaults and logs warnings on invalid values.
        """
        # asset_type
        raw_type = str(data.get("asset_type", "prop")).strip().lower()
        if raw_type not in ALLOWED_ASSET_TYPES:
            logger.warning(
                "asset_type '%s' not in allowed set for '%s' – defaulting to 'prop'.",
                raw_type, filename,
            )
            raw_type = "prop"
        data["asset_type"] = raw_type

        # string fields
        data["asset_name"]  = str(data.get("asset_name",  "Unnamed Asset")).strip()
        data["style"]       = str(data.get("style",       "Realistic")).strip()
        data["description"] = str(data.get("description", "")).strip()

        # Generate_Audio → bool
        ga = data.get("Generate_Audio", False)
        if isinstance(ga, str):
            ga = ga.strip().lower() in ("true", "yes", "1")
        data["Generate_Audio"] = bool(ga)

        return data
