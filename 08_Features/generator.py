"""
08_Features/generator.py
Generates game assets using OpenAI APIs:
  - DALL-E 3  → 1024×1024 PNG image (returned as raw bytes).
  - OpenAI TTS → MP3 audio narration describing the asset.
Both are returned as bytes so storage.py can upload them directly to Drive.

Note: Accepts plain dicts so this module has NO imports from sibling numbered
packages (Python identifiers cannot start with a digit).
"""

import asyncio
import base64
import logging
import os
from typing import Any

from openai import AsyncOpenAI
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

logger = logging.getLogger(__name__)


def _get_openai_client() -> AsyncOpenAI:
    return AsyncOpenAI(api_key=os.environ["OPENAI_API_KEY"])


# ---------------------------------------------------------------------------
# Image generation — gpt-image-1 (better prompt adherence than DALL-E 3)
# ---------------------------------------------------------------------------

_DALLE_SIZE = "1024x1024"
_DALLE_QUALITY = "high"  # gpt-image-1 values: low | medium | high


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=2, min=4, max=30),
    retry=retry_if_exception_type(Exception),
    reraise=True,
)
async def generate_image(technical_prompt: str, task: dict[str, Any]) -> bytes:
    """
    Calls DALL-E 3 with the refined technical prompt and returns the image as PNG bytes.

    :param technical_prompt: The Claude-refined prompt from processor.py.
    :param task: Plain dict with at least 'task_id' (used for logging context).
    :returns: Raw PNG image bytes.
    """
    client = _get_openai_client()
    _SAFE_SUFFIX = (
        " Family-friendly mobile game asset, no real gambling, no adult content."
        " No app-icon frame, no metallic bezel, no 3D extruded container."
    )
    safe_prompt = technical_prompt.rstrip() + _SAFE_SUFFIX

    logger.info(
        "Generating gpt-image-1 image for task %s [%s × %s quality].",
        task["task_id"], _DALLE_SIZE, _DALLE_QUALITY,
    )
    logger.info("Image prompt for %s: %.400s", task["task_id"], safe_prompt)

    response = await client.images.generate(
        model="gpt-image-1",
        prompt=safe_prompt,
        n=1,
        size=_DALLE_SIZE,
        quality=_DALLE_QUALITY,
    )

    b64_data = response.data[0].b64_json
    if b64_data is None:
        raise ValueError(f"gpt-image-1 returned no b64_json for task {task['task_id']}")
    image_bytes = base64.b64decode(b64_data)

    logger.info(
        "DALL-E image received for task %s (%d bytes).",
        task["task_id"], len(image_bytes),
    )
    return image_bytes


# ---------------------------------------------------------------------------
# OpenAI TTS audio narration
# ---------------------------------------------------------------------------

_TTS_MODEL = "tts-1-hd"
_TTS_VOICE = "nova"       # alloy | echo | fable | onyx | nova | shimmer
_TTS_FORMAT = "mp3"

_TTS_SCRIPT_TEMPLATE = (
    "Game asset ready: {asset_name}. "
    "Type: {asset_type}. Style: {style}. "
    "{description}"
)


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=2, min=4, max=30),
    retry=retry_if_exception_type(Exception),
    reraise=True,
)
async def generate_audio(task: dict[str, Any]) -> bytes:
    """
    Generates an MP3 audio narration for the asset using OpenAI TTS.

    :param task: Plain dict with keys: task_id, asset_name, asset_type,
                 style, description.
    :returns: Raw MP3 audio bytes.
    """
    client = _get_openai_client()

    script = _TTS_SCRIPT_TEMPLATE.format(
        asset_name=task["asset_name"],
        asset_type=task["asset_type"],
        style=task["style"],
        description=task["description"][:300],  # TTS works best under ~500 chars
    )

    logger.info(
        "Generating TTS audio for task %s (voice=%s).", task["task_id"], _TTS_VOICE
    )

    response = await client.audio.speech.create(
        model=_TTS_MODEL,
        voice=_TTS_VOICE,
        input=script,
        response_format=_TTS_FORMAT,
    )

    audio_bytes = response.content
    logger.info(
        "TTS audio received for task %s (%d bytes).", task["task_id"], len(audio_bytes)
    )
    return audio_bytes


# ---------------------------------------------------------------------------
# Public entry point – run both in parallel
# ---------------------------------------------------------------------------

async def generate_assets(
    task: dict[str, Any],
    technical_prompt: str,
) -> dict:
    """
    Generates DALL-E image and, optionally, TTS audio for a task.

    Audio is only generated when task['generate_audio'] is True.

    :param task: Plain dict with keys: task_id, asset_name, asset_type,
                 style, description, generate_audio.
    :returns: Dict with 'image_bytes' (PNG bytes) and
              'audio_bytes' (MP3 bytes or None).
    """
    wants_audio: bool = task.get("generate_audio", False)
    logger.info(
        "Starting asset generation for task %s (audio=%s).",
        task["task_id"], wants_audio,
    )

    if wants_audio:
        image_bytes, audio_bytes = await asyncio.gather(
            generate_image(technical_prompt, task),
            generate_audio(task),
        )
        logger.info(
            "Asset generation complete for task %s — image: %d B, audio: %d B.",
            task["task_id"], len(image_bytes), len(audio_bytes),
        )
    else:
        image_bytes = await generate_image(technical_prompt, task)
        audio_bytes = None
        logger.info(
            "Asset generation complete for task %s — image: %d B, audio: skipped.",
            task["task_id"], len(image_bytes),
        )

    return {"image_bytes": image_bytes, "audio_bytes": audio_bytes}
