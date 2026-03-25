"""
04_Prerequisites/validator.py
Validates raw task dicts fetched from Google Sheets using Pydantic v2.
Raises ValidationError for malformed tasks so the orchestrator can skip them
gracefully and fire a Slack alert instead of crashing.
"""

import logging
from enum import Enum
from typing import Any, Optional
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator, model_validator

logger = logging.getLogger(__name__)


class AssetType(str, Enum):
    CHARACTER = "character"
    ENVIRONMENT = "environment"
    PROP = "prop"
    UI = "ui"
    TEXTURE = "texture"
    ICON = "icon"
    EFFECT = "effect"


class GameAssetTask(BaseModel):
    """Validated representation of a single pipeline task."""

    row_index: int = Field(..., ge=2, description="1-based Google Sheet row number.")
    task_id: str = Field(..., min_length=1, description="Unique task identifier.")
    asset_name: str = Field(..., min_length=1, max_length=120, description="Short asset name.")
    asset_type: AssetType = Field(..., description="Category of game asset.")
    style: str = Field(..., min_length=1, max_length=80, description="Visual style tag for generation (free-form).")
    ref_url: Optional[str] = Field(default=None, description="Optional reference URL.")
    description: str = Field(
        ..., min_length=10, max_length=2000,
        description="Human-written creative brief (10–2000 chars).",
    )
    status: str = Field(default="Pending")
    drive_link: str = Field(default="")
    generate_audio: bool = Field(
        default=False,
        description="If True, generate TTS MP3 audio for this asset.",
    )

    @field_validator("task_id")
    @classmethod
    def task_id_no_spaces(cls, v: str) -> str:
        if " " in v.strip():
            raise ValueError("task_id must not contain spaces.")
        return v.strip().upper()

    @field_validator("asset_name", "description", mode="before")
    @classmethod
    def strip_whitespace(cls, v: Any) -> Any:
        if isinstance(v, str):
            return v.strip()
        return v

    @field_validator("ref_url", mode="before")
    @classmethod
    def validate_url(cls, v: Any) -> Optional[str]:
        if not v or (isinstance(v, str) and v.strip() == ""):
            return None
        url = str(v).strip()
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            raise ValueError(f"ref_url must be http/https, got: '{url}'")
        if not parsed.netloc:
            raise ValueError(f"ref_url has no domain: '{url}'")
        return url

    @field_validator("asset_type", mode="before")
    @classmethod
    def normalise_asset_type(cls, v: Any) -> str:
        if isinstance(v, str):
            return v.strip().lower()
        return v

    @field_validator("style", mode="before")
    @classmethod
    def normalise_style(cls, v: Any) -> str:
        if isinstance(v, str):
            return v.strip().lower()
        return v

    @model_validator(mode="after")
    def description_mentions_asset(self) -> "GameAssetTask":
        name_words = {w.lower() for w in self.asset_name.split() if len(w) > 2}
        desc_lower = self.description.lower()
        # Soft-warn if none of the significant asset name words appear in the description
        if name_words and not any(word in desc_lower for word in name_words):
            logger.warning(
                "Task %s: description does not mention any word from asset_name '%s'. "
                "Prompt quality may be reduced.",
                self.task_id, self.asset_name,
            )
        return self


def validate_task(raw: dict[str, Any]) -> GameAssetTask:
    """
    Validates a raw task dict and returns a GameAssetTask model.

    :raises pydantic.ValidationError: if the data does not conform to the schema.
    """
    task = GameAssetTask.model_validate(raw)
    logger.debug("Task %s passed validation.", task.task_id)
    return task


def validate_tasks_batch(
    raw_tasks: list[dict[str, Any]],
) -> tuple[list[GameAssetTask], list[dict[str, Any]]]:
    """
    Validates a list of raw task dicts.

    Returns:
        valid_tasks:   list of successfully validated GameAssetTask objects.
        failed_tasks:  list of raw dicts that failed validation, each augmented
                       with a '_validation_error' key containing the error message.
    """
    from pydantic import ValidationError

    valid: list[GameAssetTask] = []
    failed: list[dict[str, Any]] = []

    for raw in raw_tasks:
        try:
            valid.append(validate_task(raw))
        except ValidationError as exc:
            logger.error(
                "Validation failed for task %s: %s",
                raw.get("task_id", "UNKNOWN"),
                exc,
            )
            raw["_validation_error"] = str(exc)
            failed.append(raw)

    logger.info(
        "Batch validation: %d valid, %d failed (total %d).",
        len(valid), len(failed), len(raw_tasks),
    )
    return valid, failed
