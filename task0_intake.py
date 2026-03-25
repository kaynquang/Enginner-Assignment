"""
task0_intake.py
===============
Task 0 – Visual DNA Extractor & Sheet Intake

Reads reference images from a Google Drive folder, analyzes each with
GPT-4o Vision, and appends Pending rows to the Google Sheet so main.py
can generate assets on the next run.

Full automated workflow:
    task0_intake.py  →  Sheet (Pending rows)  →  main.py  →  Drive + Report

Module layout (same numbered-folder SOP as the rest of the pipeline):
    01_Intake/drive_reader.py   DriveAuthenticator, DriveFolderReader
    02_Vision/extractor.py      VisualDNAExtractor  (GPT-4o Vision)
    00_Identify/reader.py       next_task_id(), append_pending_row()

Usage:
    python task0_intake.py                      # uses Ref_Images_Folder_ID from .env
    python task0_intake.py --folder <id>        # override folder at runtime
    python task0_intake.py --run-pipeline       # intake + auto-run main.py
"""

import argparse
import importlib.util
import logging
import os
import ssl
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

# ── macOS SSL bypass ───────────────────────────────────────────────────────
try:
    ssl._create_default_https_context = ssl._create_unverified_context
except AttributeError:
    pass

load_dotenv()

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    stream=sys.stdout,
)
logger = logging.getLogger("task0")

# ---------------------------------------------------------------------------
# Paths & env
# ---------------------------------------------------------------------------
_ROOT                = Path(__file__).parent
SPREADSHEET_ID       = os.getenv("SPREADSHEET_ID")
REF_IMAGES_FOLDER_ID = os.getenv("Ref_Images_Folder_ID")


# ---------------------------------------------------------------------------
# Module loader  (same pattern as main.py – handles digit-prefixed folders)
# ---------------------------------------------------------------------------
def _load(rel_path: str, alias: str):
    """Dynamically imports a module from a numbered sub-folder."""
    full = _ROOT / rel_path
    spec = importlib.util.spec_from_file_location(alias, full)
    mod  = importlib.util.module_from_spec(spec)
    sys.modules[alias] = mod
    spec.loader.exec_module(mod)
    return mod


# Load pipeline modules at startup
reader    = _load("00_Identify/reader.py",    "reader")     # next_task_id, append_pending_row
intake    = _load("01_Intake/drive_reader.py","intake")     # DriveAuthenticator, DriveFolderReader
vision    = _load("02_Vision/extractor.py",   "vision")     # VisualDNAExtractor


# ===========================================================================
# IntakePipeline  (thin orchestrator)
# ===========================================================================
def run_intake(folder_id: str, run_pipeline: bool = False) -> list[dict]:
    """
    Full Task 0 flow:
        1. List all images in folder_id (Drive)
        2. Download each image as bytes (in-memory)
        3. GPT-4o Vision → visual DNA JSON
        4. next_task_id() + append_pending_row() → Sheet (Pending)
        5. (Optional) launch main.py

    :returns: Summary list of result dicts.
    """
    logger.info("=" * 60)
    logger.info("  Task 0 – Visual DNA Intake")
    logger.info("  Drive folder : %s", folder_id)
    logger.info("  Sheet        : %s", SPREADSHEET_ID)
    logger.info("=" * 60)

    # ── Step 1: authenticate & list images ────────────────────────────────
    auth          = intake.DriveAuthenticator()
    folder_reader = intake.DriveFolderReader(auth)
    extractor     = vision.VisualDNAExtractor(
        api_key=os.getenv("OPENAI_API_KEY", "").strip()
    )

    images = folder_reader.list_images(folder_id)
    if not images:
        logger.warning("No images found in folder %s — nothing to do.", folder_id)
        return []

    logger.info("  %d image(s) to process.", len(images))
    results = []

    for idx, img in enumerate(images, start=1):
        logger.info("─" * 60)
        logger.info("[%d/%d]  %s", idx, len(images), img["name"])

        try:
            # ── Step 2: download bytes ────────────────────────────────────
            raw_bytes = folder_reader.download_bytes(img["id"])

            # ── Step 3: GPT-4o Vision → visual DNA ───────────────────────
            dna = extractor.extract(raw_bytes, img["name"])
            logger.info(
                "  → name='%s'  type=%-12s  style=%s  audio=%s",
                dna["asset_name"], dna["asset_type"],
                dna["style"], dna["Generate_Audio"],
            )

            # ── Step 4: assign task_id & write to Sheet ───────────────────
            task_id = reader.next_task_id(SPREADSHEET_ID)
            ref_url = img.get("webViewLink", "")

            reader.append_pending_row(
                spreadsheet_id=SPREADSHEET_ID,
                task_id=task_id,
                asset_name=dna["asset_name"],
                asset_type=dna["asset_type"],
                style=dna["style"],
                ref_url=ref_url,
                description=dna["description"],
                generate_audio=dna["Generate_Audio"],
            )

            results.append({
                "task_id":    task_id,
                "asset_name": dna["asset_name"],
                "asset_type": dna["asset_type"],
                "style":      dna["style"],
                "audio":      dna["Generate_Audio"],
                "status":     "queued",
            })

        except Exception as exc:  # noqa: BLE001
            logger.error("  ❌  Failed for '%s': %s", img["name"], exc)
            results.append({
                "task_id":    "–",
                "asset_name": img["name"],
                "asset_type": "–",
                "style":      "–",
                "audio":      "–",
                "status":     f"error: {exc}",
            })

    # ── Summary table ─────────────────────────────────────────────────────
    queued = sum(1 for r in results if r["status"] == "queued")
    errors = len(results) - queued

    logger.info("=" * 60)
    logger.info("  INTAKE SUMMARY")
    logger.info("  %-12s  %-28s  %-13s  %-6s  %s",
                "Task ID", "Asset Name", "Type", "Audio", "Status")
    logger.info("  " + "─" * 68)
    for r in results:
        logger.info(
            "  %-12s  %-28s  %-13s  %-6s  %s",
            r["task_id"], r["asset_name"][:28],
            r["asset_type"], str(r["audio"]), r["status"],
        )
    logger.info("=" * 60)
    logger.info("  ✅ %d queued   ❌ %d failed", queued, errors)
    logger.info("=" * 60)

    # ── Step 5 (optional): trigger main pipeline ──────────────────────────
    if run_pipeline and queued > 0:
        logger.info("  Launching main.py …")
        subprocess.run([sys.executable, str(_ROOT / "main.py")], check=False)
    elif queued > 0:
        logger.info("  Run  python main.py  to generate assets now.")

    return results


# ===========================================================================
# Entry point
# ===========================================================================
if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Task 0 – Drive folder images → GPT-4o Vision → Google Sheet"
    )
    parser.add_argument(
        "--folder",
        default=REF_IMAGES_FOLDER_ID,
        help="Drive folder ID with reference images (default: Ref_Images_Folder_ID from .env)",
    )
    parser.add_argument(
        "--run-pipeline",
        action="store_true",
        help="Auto-launch main.py after intake completes",
    )
    args = parser.parse_args()

    if not args.folder:
        print(
            "\n❌  No folder specified.\n"
            "   Set Ref_Images_Folder_ID in .env  OR  pass --folder <drive_folder_id>\n"
        )
        sys.exit(1)

    run_intake(folder_id=args.folder, run_pipeline=args.run_pipeline)
