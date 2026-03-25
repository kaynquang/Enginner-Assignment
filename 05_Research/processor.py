import asyncio
import logging
import os
import re
from typing import Any, Optional

from openai import AsyncOpenAI
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Google Drive URL normaliser
# ---------------------------------------------------------------------------

_DRIVE_FILE_RE = re.compile(
    r"https://drive\.google\.com/file/d/([a-zA-Z0-9_-]+)"
)

def _resolve_image_url(url: str) -> Optional[str]:
    """
    Convert a Google Drive share/view link to a direct uc?export=view URL
    that OpenAI Vision can fetch directly.
    Returns None if conversion is not needed and the URL is already direct,
    or if the URL is a Drive link but the file ID cannot be extracted.
    """
    if not url:
        return url
    m = _DRIVE_FILE_RE.search(url)
    if m:
        file_id = m.group(1)
        direct = f"https://drive.google.com/uc?export=view&id={file_id}"
        logger.debug("Converted Drive link → %s", direct)
        return direct
    return url


# ---------------------------------------------------------------------------
# Clients (Dùng duy nhất OpenAI để ổn định quota)
# ---------------------------------------------------------------------------

def _get_openai_client() -> AsyncOpenAI:
    return AsyncOpenAI(api_key=os.environ["OPENAI_API_KEY"])


# ---------------------------------------------------------------------------
# Step 1 – Analyse reference image with GPT-4o
# ---------------------------------------------------------------------------

_REF_SYSTEM_PROMPT = """You are a Senior Art Generative Engineer analysing reference images
for an AI game asset production pipeline. Your analysis directly feeds into DALL-E 3 prompts.
Be precise, technical, and exhaustive — vague analysis causes wrong AI output."""

_REF_USER_PROMPT = """Analyse this reference image and extract the following in order:

1. BACKGROUND / TRANSPARENCY
   - Transparent alpha background (checkerboard visible)? Yes/No.
   - Solid or gradient background colour? Describe if so.
   - Sits inside an app-icon rounded-rectangle frame? Yes/No.

2. TEXT ELEMENTS
   - List every text string EXACTLY as it appears (preserve caps and punctuation).
   - For each: fill colour (HEX), outline colour and weight, any sparkle or glow effects.

3. PRIMARY VISUAL ELEMENTS
   - Each major element: shape, colour (HEX), finish (glossy/matte/metallic),
     surface markings (numbers, symbols, patterns), placement.

4. SECONDARY / SCATTER ELEMENTS
   - Coins, stars, particles — count, colour (HEX), style, placement.

5. LIGHTING & EFFECTS
   - Key light direction, specular type, lens-flare or starburst sparkle effects.

6. COLOUR PALETTE — top 5 HEX codes.

Return a concise structured summary (max 200 words). Precise enough to recreate the asset."""


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=15),
    retry=retry_if_exception_type(Exception),
    reraise=True,
)
async def analyse_reference(ref_url: Optional[str]) -> str:
    if not ref_url:
        return ""

    image_url = _resolve_image_url(ref_url)
    if not image_url:
        return ""

    client = _get_openai_client()
    logger.info("Analysing reference URL: %s", image_url)

    messages = [
        {"role": "system", "content": _REF_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": _REF_USER_PROMPT},
                {"type": "image_url", "image_url": {"url": image_url, "detail": "high"}},
            ],
        },
    ]

    response = await client.chat.completions.create(
        model="gpt-4o",
        messages=messages,
        max_tokens=300,
        temperature=0.3,
    )

    return response.choices[0].message.content.strip()


# ---------------------------------------------------------------------------
# Step 2 – Refine Technical Prompt (BÊ NGUYÊN PROMPT CŨ SANG GPT-4o)
# ---------------------------------------------------------------------------

_GEN_SYSTEM_PROMPT = """You are a world-class Prompt Engineer specialised in
creating DALL-E 3 generation prompts for AAA mobile game asset production pipelines.

Follow these rules without exception:

RULE 1 — EXACT TEXT RENDERING
  If the asset contains text, include the EXACT string in double quotes and describe its
  visual treatment in full. Example: the text "BINGO!" in bold 3D bubble letters,
  yellow-gold gradient fill (#FFD700 to #FFA500), thick dark-orange outline stroke,
  starburst sparkle effects at letter joints.
  Never abbreviate, paraphrase, or omit text — wrong text ruins the asset entirely.

RULE 2 — BACKGROUND & TRANSPARENCY
  For isolated/logo/icon/ui assets (floating composition or transparent reference):
  always end with: "pure white background, no app-icon frame, no drop shadow,
  no ground reflection, no 3D environment scene".
  Pure white is easily keyed out in post-production.
  For environment/scene assets: describe the background normally.

RULE 3 — NO UNWANTED CONTAINERS
  NEVER add app-icon rounded-rectangle frames, device mockups, or UI chrome
  unless the task description explicitly uses the words "app store icon" or "app icon frame".
  NEVER add atmospheric fog, ground planes, or 3D rendered environments to
  isolated icon/ui/prop/logo assets.

RULE 4 — ELEMENT COMPLETENESS
  Every element mentioned in the brief MUST appear in the prompt.
  Coins, particles, scatter elements, number labels on balls — include them all.
  Use placement language: "scattered at the base", "upper-left", "foreground".

RULE 5 — STRUCTURE
  Single dense paragraph, 100–160 words, NO bullet points.
  Open: asset type + style descriptor.
  Close: quality tags (AAA mobile quality, sharp edges, vibrant saturation).

RULE 6 — SAFE CONTENT (DALL-E policy compliance)
  Frame ALL assets as "mobile casual game UI element" or "mobile game graphic asset".
  Never use: gambling, casino, slot machine, jackpot, bet, wager, real money.
  Dollar coins → "gold game coins with decorative $ symbol" (fictional in-game currency).
  Bingo balls → "colorful numbered lottery balls for a casual mobile game".
  All assets are family-friendly, suitable for all ages.

Tone: professional, technical, deterministic."""

_GEN_USER_TEMPLATE = """Asset Details:
- Name: {asset_name}
- Type: {asset_type}
- Style: {style}
- Creative Brief: {description}
{ref_block}

Before writing the prompt, run these checks:
1. Does the brief contain any text string (e.g. "BINGO!", "PLAY", "START")?
   → If YES: include that EXACT string in double quotes with full visual description.
2. Does the brief mention "transparent background", "isolated asset", or "PNG alpha"?
   → If YES: end the prompt with "pure white background, no app-icon frame, no drop shadow, no ground reflection, no 3D environment scene".
3. Is asset_type "icon" or "ui"?
   → Do NOT add rounded-rectangle app-icon frames or containers.
4. Are coins, particles, or scatter elements mentioned?
   → Include them explicitly with count and placement.

Now write the refined DALL-E 3 Technical Prompt.
Output ONLY the final prompt text with no preamble or explanation."""


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=15),
    retry=retry_if_exception_type(Exception),
    reraise=True,
)
async def refine_technical_prompt(task: dict[str, Any], ref_summary: str) -> str:
    client = _get_openai_client()

    ref_block = (
        f"- Reference Analysis:\n{ref_summary}"
        if ref_summary
        else "- Reference: None provided."
    )

    user_message = _GEN_USER_TEMPLATE.format(
        asset_name=task.get("asset_name", "Asset"),
        asset_type=task.get("asset_type", "Prop"),
        style=task.get("style", "Realistic"),
        description=task.get("description", ""),
        ref_block=ref_block,
    )

    logger.info("Refining technical prompt for task %s via GPT-4o.", task["task_id"])

    response = await client.chat.completions.create(
        model="gpt-4o",
        messages=[
            {"role": "system", "content": _GEN_SYSTEM_PROMPT},
            {"role": "user", "content": user_message}
        ],
        max_tokens=400,
        temperature=0.7,
    )

    return response.choices[0].message.content.strip()


# ---------------------------------------------------------------------------
# Vision-Direct path — GPT-4o sees the image WHILE writing the DALL-E prompt
# ---------------------------------------------------------------------------
#
# Why this is better than the 2-step approach:
#   Old: image → GPT-4o (describe) → text → GPT-4o (write prompt) → DALL-E 3
#        Information is lost when converting visual nuance to intermediate text.
#   New: image + asset brief → GPT-4o Vision (write prompt directly) → DALL-E 3
#        GPT-4o sees the actual pixels while crafting the generation prompt,
#        preserving colour, transparency, layout, and text accuracy.

_VISION_DIRECT_SYSTEM_PROMPT = """Role: You are a Senior 2D Game Artist and UI/UX Designer
specialising in mobile game assets for an AI-driven production pipeline.

You will be shown a reference image and given asset metadata.
Your sole job: study the reference, then write a single image-generation prompt
that faithfully recreates it as a production-ready game asset.

STRICT RENDERING RULES — every rule applies without exception:

RULE 1 — BACKGROUND
  The asset MUST be isolated on a pure solid white background (#FFFFFF).
  Absolutely NO gradients, NO scenes, NO decorative background elements.
  EXCEPTION: if the reference is clearly an environment/scene asset, describe its
  background faithfully.

RULE 2 — TRANSPARENT-AS-BLACK DETECTION
  PNG transparent areas often render as SOLID BLACK when fetched via URL.
  If you see a ui/icon/prop on a BLACK background with NO visible scene behind it,
  the background is TRANSPARENT — treat it as white. Never output "black background"
  for an isolated UI element.

RULE 3 — LIGHTING & SHADOWS
  Use flat or soft top-down lighting.
  CRITICAL: Do NOT render any cast shadows, drop shadows, or floor reflections.
  The object must appear to be floating cleanly on the white background.

RULE 4 — COMPOSITION
  Centre the object perfectly in the frame.
  Leave at least 15% negative space (padding) around all edges — no cropping.

RULE 5 — ART STYLE (unless the reference overrides)
  Clean vector-like 2D art, crisp edges, vibrant colours, casual mobile game style,
  highly polished. If the reference is flat 2D, describe it as flat 2D regardless
  of any metadata that says "Glossy 3D Render" — trust the visual, not the metadata.

RULE 6 — NO CONTAINERS (absolute)
  NEVER add: rounded-rectangle app-icon frames, metallic bezels, iOS button frames,
  3D beveled containers, device mockups, or any UI chrome.
  Applies to ALL asset types. Replace the word "button" with "graphic element" or
  "UI shape" in your output — the word "button" triggers unwanted frames.

RULE 7 — EXACT TEXT
  If the reference contains text, include the EXACT string in double quotes with
  full visual treatment: fill colour (HEX), outline colour, glow or sparkle effects.
  Wrong or abbreviated text ruins the asset.

RULE 8 — ELEMENT COMPLETENESS
  Every visible element (coins, balls, particles, numbers, symbols) MUST appear.
  Use placement language: "upper-left", "centred", "scattered at the base".

OUTPUT FORMAT:
  Use this exact structure — two lines only:
  Generate a: [concise description of the asset with colours, shapes, finishes]
  Specific Style: [style of the game — e.g. Casual mobile bingo, glossy 2D vector]

  After those two lines, add one closing sentence specifying:
  "Isolated on pure white background (#FFFFFF), centred with 15% padding,
  no drop shadow, no cast shadow, no floor reflection, no app-icon frame,
  no metallic bezel, no 3D extrusion, AAA mobile game quality."

Tone: precise, technical, deterministic."""

_VISION_DIRECT_USER_TEMPLATE = """Reference image attached — use it as the ground truth.

Asset Metadata (context only — the visual always overrides metadata):
- Name: {asset_name}
- Type: {asset_type}
- Style: {style}
- Brief: {description}

Study the reference image carefully, then write the generation prompt
using EXACTLY this two-line structure followed by the closing sentence:

Generate a: [describe what you see — shape, colours with HEX codes, finish,
             any text/numbers/symbols, element placement]
Specific Style: [game style you observe — e.g. Casual mobile bingo, glossy 2D vector,
                flat 2D gradient, hyper-casual UI]

Isolated on pure white background (#FFFFFF), centred with 15% padding,
no drop shadow, no cast shadow, no floor reflection, no app-icon frame,
no metallic bezel, no 3D extrusion, AAA mobile game quality.

Output ONLY those three lines. No preamble, no explanation, no markdown."""


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=15),
    retry=retry_if_exception_type(Exception),
    reraise=True,
)
async def refine_prompt_with_vision(task: dict[str, Any], image_url: str) -> str:
    """
    Single GPT-4o Vision call: sees the reference image + asset metadata
    simultaneously and writes the DALL-E 3 Technical Prompt directly.
    Eliminates the information loss of the 2-step describe-then-prompt pipeline.
    """
    client = _get_openai_client()
    logger.info(
        "Vision-direct prompt generation for task %s — ref: %s",
        task["task_id"], image_url,
    )

    user_content = [
        {
            "type": "text",
            "text": _VISION_DIRECT_USER_TEMPLATE.format(
                asset_name=task.get("asset_name", "Asset"),
                asset_type=task.get("asset_type", "prop"),
                style=task.get("style", "Casual Mobile"),
                description=task.get("description", ""),
            ),
        },
        {
            "type": "image_url",
            "image_url": {"url": image_url, "detail": "high"},
        },
    ]

    response = await client.chat.completions.create(
        model="gpt-4o",
        messages=[
            {"role": "system", "content": _VISION_DIRECT_SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        max_tokens=500,
        temperature=0.3,
    )

    return response.choices[0].message.content.strip()


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

async def process_task_prompt(task: dict[str, Any]) -> str:
    """
    Generates the DALL-E 3 Technical Prompt for a task.

    Strategy:
    - If a ref_url is available: use vision-direct mode — GPT-4o sees the reference
      image while writing the DALL-E prompt (single call, no info loss).
    - If no ref_url: fall back to the text-only path (analyse then refine).
    """
    ref_url = task.get("ref_url", "")
    image_url = _resolve_image_url(ref_url) if ref_url else None

    if image_url:
        logger.info(
            "Task %s: ref_url present — using vision-direct prompt generation.",
            task["task_id"],
        )
        return await refine_prompt_with_vision(task, image_url)

    logger.info(
        "Task %s: no ref_url — using text-only fallback path.",
        task["task_id"],
    )
    ref_summary = await analyse_reference(None)
    return await refine_technical_prompt(task, ref_summary)