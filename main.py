"""
main.py
Game Asset Pipeline – Async Orchestrator
=========================================
Execution flow per task:
  00_Identify       → fetch pending tasks from Google Sheets
  04_Prerequisites  → validate each task with Pydantic
  05_Research       → analyse ref_url (GPT-4o) + refine prompt (Claude)
  08_Features       → generate DALL-E 3 image + TTS audio (parallel)
  09_Detailed_Design → upload assets to Google Drive
  00_Identify       → write back Status + Drive_Link to Google Sheet
  06_Analyze        → log result to SQLite, generate chart, compose email
  Error path        → send Slack alert on critical failure

Concurrency: up to MAX_CONCURRENT tasks processed simultaneously.

NOTE: Folder names begin with digits and are therefore NOT valid Python
identifiers.  All pipeline modules are loaded at runtime via
importlib.util.spec_from_file_location so no standard `import` syntax
is needed for numbered packages.
"""
import ssl

# Tắt kiểm tra SSL cho toàn bộ session (Dùng cho môi trường Dev)
try:
    _create_unverified_https_context = ssl._create_unverified_context
except AttributeError:
    pass
else:
    ssl._create_default_https_context = _create_unverified_https_context

import asyncio
import importlib.util
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiohttp
from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Bootstrap – load env before any module reads os.environ
# ---------------------------------------------------------------------------
load_dotenv()

# ---------------------------------------------------------------------------
# Logging configuration
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("pipeline.main")

# ---------------------------------------------------------------------------
# Dynamic module loader for numbered-folder packages
# ---------------------------------------------------------------------------
_ROOT = Path(__file__).parent
# Ensure the project root is on sys.path (needed by sub-modules that do
# `import` of standard library / third-party packages).
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _load(alias: str, rel_path: str):
    """
    Loads a Python source file that lives in a folder whose name starts with
    a digit (e.g. '00_Identify/reader.py') and registers it in sys.modules
    under *alias* so it can be referenced like a normal module.
    """
    full_path = _ROOT / rel_path
    spec = importlib.util.spec_from_file_location(alias, full_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[alias] = mod
    spec.loader.exec_module(mod)
    return mod


# Load all pipeline modules
reader     = _load("pipeline.reader",     "00_Identify/reader.py")
validator  = _load("pipeline.validator",  "04_Prerequisites/validator.py")
processor  = _load("pipeline.processor",  "05_Research/processor.py")
analytics  = _load("pipeline.analytics",  "06_Analyze/analytics.py")
generator  = _load("pipeline.generator",  "08_Features/generator.py")
storage    = _load("pipeline.storage",    "09_Detailed_Design/storage.py")

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
SPREADSHEET_ID: str = os.environ["SPREADSHEET_ID"]
DRIVE_FOLDER_ID: str = os.environ["Drive_Folder_ID"]
SLACK_WEBHOOK: str   = os.environ.get("SLACK_WEBHOOK", "")
MAX_CONCURRENT: int  = 4   # Process up to 4 tasks simultaneously


# ---------------------------------------------------------------------------
# Slack alerting
# ---------------------------------------------------------------------------

async def send_slack_alert(message: str) -> None:
    """Sends a plain-text Slack alert (errors / per-task failures)."""
    if not SLACK_WEBHOOK:
        logger.warning("SLACK_WEBHOOK not configured; skipping alert.")
        return
    payload = {"text": f":rotating_light: *Game Asset Pipeline Alert*\n{message}"}
    try:
        # ssl=False bypasses macOS SSLCertVerificationError on hooks.slack.com
        async with aiohttp.ClientSession() as session:
            async with session.post(
                SLACK_WEBHOOK, json=payload,
                timeout=aiohttp.ClientTimeout(total=10),
                ssl=False,
            ) as resp:
                if resp.status != 200:
                    logger.error("Slack alert returned HTTP %d.", resp.status)
                else:
                    logger.debug("Slack plain alert sent.")
    except Exception as exc:  # noqa: BLE001
        logger.error("Failed to send Slack alert: %s", exc)


async def send_slack_report(
    results: list[dict],
    chart_path: str,
) -> None:
    """
    Sends a rich Slack Block Kit summary message after a pipeline run.

    Steps:
      1. Uploads chart PNG to Google Drive via storage.upload_file().
      2. Converts the Drive webViewLink → direct image URL.
      3. Posts a Block Kit message (header + stats + image) to SLACK_WEBHOOK.

    Uses ssl=False to bypass macOS SSLCertVerificationError.
    """
    if not SLACK_WEBHOOK:
        logger.warning("SLACK_WEBHOOK not configured; skipping Slack report.")
        return

    succeeded = sum(1 for r in results if r.get("status") == "Done")
    failed    = len(results) - succeeded
    total     = len(results)

    # ── Upload chart PNG to Drive ─────────────────────────────────────────
    chart_image_url = ""
    if os.path.isfile(chart_path):
        try:
            with open(chart_path, "rb") as f:
                chart_bytes = f.read()
            web_view_link = await asyncio.to_thread(
                storage.upload_file,
                chart_bytes,
                "pipeline_chart.png",
                DRIVE_FOLDER_ID,
                "image/png",
            )
            # Convert webViewLink → direct embeddable URL
            # webViewLink format: https://drive.google.com/file/d/FILE_ID/view?...
            match = re.search(r"/file/d/([^/]+)", web_view_link)
            if match:
                file_id = match.group(1)
                chart_image_url = f"https://drive.google.com/uc?export=view&id={file_id}"
                logger.info("Chart uploaded to Drive. Direct URL: %s", chart_image_url)
            else:
                logger.warning("Could not extract file ID from Drive link: %s", web_view_link)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Chart Drive upload failed (Slack image will be skipped): %s", exc)

    # ── Build Block Kit payload ───────────────────────────────────────────
    status_emoji = ":white_check_mark:" if failed == 0 else ":warning:"
    blocks = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f"{status_emoji} AthenaStudio — Pipeline Run Complete",
                "emoji": True,
            },
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Total Tasks:*\n{total}"},
                {"type": "mrkdwn", "text": f"*:white_check_mark: Success:*\n{succeeded}"},
                {"type": "mrkdwn", "text": f"*:x: Failed:*\n{failed}"},
                {
                    "type": "mrkdwn",
                    "text": "*Success Rate:*\n{:.1f}%".format(
                        (succeeded / total * 100) if total else 0
                    ),
                },
            ],
        },
        {"type": "divider"},
    ]

    # ── Per-task summary lines ────────────────────────────────────────────
    task_lines = []
    for r in results:
        icon  = ":white_check_mark:" if r.get("status") == "Done" else ":x:"
        label = "Success" if r.get("status") == "Done" else "Failed"
        link  = r.get("drive_link", "")
        drive = f" | <{link}|View Asset>" if link else ""
        task_lines.append(
            f"{icon} *{r.get('task_id', '?')}* — {r.get('asset_name', '?')} "
            f"[{label}]{drive}"
        )

    if task_lines:
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": "\n".join(task_lines)},
        })

    # ── Embed chart image if available ────────────────────────────────────
    if chart_image_url:
        blocks.append({
            "type": "image",
            "image_url": chart_image_url,
            "alt_text": "Pipeline Results Pie Chart",
            "title": {"type": "plain_text", "text": "Run Statistics", "emoji": True},
        })

    blocks.append({
        "type": "context",
        "elements": [{
            "type": "mrkdwn",
            "text": f":robot_face: AthenaStudio Game Asset Pipeline | "
                    f"{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        }],
    })

    payload = {"blocks": blocks}

    # ── POST to webhook with ssl=False (macOS fix) ────────────────────────
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                SLACK_WEBHOOK,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=15),
                ssl=False,
            ) as resp:
                body = await resp.text()
                if resp.status == 200 and body == "ok":
                    logger.info("Slack Block Kit report sent successfully.")
                else:
                    logger.error(
                        "Slack report HTTP %d — response: %s", resp.status, body
                    )
    except Exception as exc:  # noqa: BLE001
        logger.error("Failed to send Slack Block Kit report: %s", exc)


# ---------------------------------------------------------------------------
# Single-task pipeline
# ---------------------------------------------------------------------------

async def run_task(task_model: Any, semaphore: asyncio.Semaphore) -> dict[str, Any]:
    """
    Executes the full pipeline for one validated Pydantic task model.

    Returns a result dict containing task metadata, final status, and drive links.
    """
    async with semaphore:
        start = time.monotonic()

        # Convert Pydantic model → plain dict for the modules that need it
        task: dict[str, Any] = {
            "task_id":        task_model.task_id,
            "asset_name":     task_model.asset_name,
            "asset_type":     task_model.asset_type.value,
            "style":          task_model.style,
            "ref_url":        task_model.ref_url,
            "description":    task_model.description,
            "row_index":      task_model.row_index,
            "generate_audio": task_model.generate_audio,
        }

        result: dict[str, Any] = {
            **task,
            "status":     "Failed",
            "drive_link": "",
        }

        logger.info(
            "▶  Starting task %s — %s (%s / %s)",
            task["task_id"], task["asset_name"],
            task["asset_type"], task["style"],
        )

        try:
            # ── Step 1 · 05_Research: analyse ref + refine prompt ──────────
            logger.info("[%s] Step 1/3 · Generating technical prompt …", task["task_id"])
            technical_prompt = await processor.process_task_prompt(task)

            # ── Step 2 · 08_Features: generate image + audio ──────────────
            logger.info("[%s] Step 2/3 · Generating image & audio assets …", task["task_id"])
            assets = await generator.generate_assets(task, technical_prompt)

            # ── Step 3 · 09_Detailed_Design: upload to Google Drive ────────
            logger.info("[%s] Step 3/3 · Uploading to Google Drive …", task["task_id"])
            links = await asyncio.to_thread(
                storage.upload_task_assets,
                task["task_id"],
                assets["image_bytes"],
                assets["audio_bytes"],
                DRIVE_FOLDER_ID,
            )

            drive_link = links.get("image_link", "")
            result["status"]     = "Done"
            result["drive_link"] = drive_link
            result["links"]      = links

            logger.info("✅  Task %s completed. Image: %s", task["task_id"], drive_link)

        except Exception as exc:  # noqa: BLE001
            elapsed = time.monotonic() - start
            error_msg = (
                f"Task {task['task_id']} failed after {elapsed:.1f}s: {exc}"
            )
            logger.error("❌  %s", error_msg, exc_info=True)
            result["error_message"] = str(exc)
            await send_slack_alert(error_msg)

        finally:
            duration = time.monotonic() - start
            result["duration_sec"] = duration

            # ── Feedback loop: write Status + Drive_Link back to Sheet ─────
            try:
                await asyncio.to_thread(
                    reader.update_task_row,
                    SPREADSHEET_ID,
                    task["row_index"],
                    result["status"],
                    result.get("drive_link", ""),
                )
            except Exception as sheet_exc:  # noqa: BLE001
                logger.error(
                    "Could not update Sheet row for task %s: %s",
                    task["task_id"], sheet_exc,
                )

            # ── 06_Analyze: persist result to SQLite ──────────────────────
            analytics.log_task_result(
                task_id=task["task_id"],
                asset_name=task["asset_name"],
                asset_type=task["asset_type"],
                style=task["style"],
                status=result["status"],
                drive_link=result.get("drive_link", ""),
                error_message=result.get("error_message", ""),
                duration_sec=result.get("duration_sec", 0.0),
            )

        return result


# ---------------------------------------------------------------------------
# Batch orchestrator
# ---------------------------------------------------------------------------

async def run_pipeline() -> None:
    """
    Main pipeline entry point:
      1. Fetches all pending tasks from Google Sheets.
      2. Validates them with Pydantic (04_Prerequisites).
      3. Runs up to MAX_CONCURRENT tasks in parallel.
      4. Generates analytics chart and HTML email summary.
    """
    logger.info("=" * 60)
    logger.info("  AthenaStudio — Game Asset Pipeline  STARTING")
    logger.info("=" * 60)

    analytics.init_db()

    # ── 00_Identify: fetch ────────────────────────────────────────────────
    logger.info("Fetching pending tasks from Google Sheets …")
    raw_tasks = await asyncio.to_thread(reader.fetch_pending_tasks, SPREADSHEET_ID)

    if not raw_tasks:
        logger.info("No pending tasks found. Pipeline exiting.")
        return

    logger.info("Found %d pending task(s).", len(raw_tasks))

    # ── 04_Prerequisites: validate ────────────────────────────────────────
    valid_tasks, failed_tasks = validator.validate_tasks_batch(raw_tasks)

    for bad in failed_tasks:
        err = bad.get("_validation_error", "Unknown validation error")
        await send_slack_alert(
            f"Validation failed for task `{bad.get('task_id', 'N/A')}` "
            f"(row {bad.get('row_index', '?')}): {err}"
        )
        try:
            await asyncio.to_thread(
                reader.update_task_row,
                SPREADSHEET_ID,
                bad.get("row_index", 0),
                "Failed",
                "",
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("Could not mark invalid task row as Failed: %s", exc)

    if not valid_tasks:
        logger.warning("No valid tasks to process after validation.")
        return

    logger.info(
        "Processing %d valid task(s) with concurrency=%d …",
        len(valid_tasks), MAX_CONCURRENT,
    )

    # ── Concurrent execution via asyncio.gather ───────────────────────────
    semaphore = asyncio.Semaphore(MAX_CONCURRENT)
    results: list[dict] = await asyncio.gather(
        *[run_task(t, semaphore) for t in valid_tasks],
        return_exceptions=False,
    )

    # ── 06_Analyze: pie chart (current run) ──────────────────────────────
    logger.info("Generating analytics chart …")
    chart_path = analytics.generate_pie_chart(results)

    # ── 06_Analyze: email notification ───────────────────────────────────
    logger.info("Sending email report …")
    await asyncio.to_thread(analytics.send_email, results, chart_path)

    # ── 06_Analyze: Slack Block Kit report ───────────────────────────────
    logger.info("Sending Slack Block Kit report …")
    await send_slack_report(results, chart_path)

    # ── Final console summary ─────────────────────────────────────────────
    done_count = sum(1 for r in results if r.get("status") == "Done")
    fail_count = len(results) - done_count
    logger.info(
        "Pipeline complete — ✅ %d succeeded / ❌ %d failed out of %d task(s). "
        "Chart: %s",
        done_count, fail_count, len(results), chart_path,
    )

    logger.info("=" * 60)
    logger.info("  Pipeline FINISHED")
    logger.info("=" * 60)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    asyncio.run(run_pipeline())
