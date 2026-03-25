"""
00_Identify/reader.py
Connects to Google Sheets API, fetches pending tasks, and writes back
Status / Drive_Link after processing.
"""

import logging
import os
from typing import Any

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from tenacity import retry, stop_after_attempt, wait_exponential

logger = logging.getLogger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
]

CREDENTIALS_FILE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "credential.json")

# Expected sheet columns (0-indexed)
COL_MAP = {
    "task_id":        0,   # A
    "asset_name":     1,   # B
    "asset_type":     2,   # C  e.g. "character", "environment", "prop"
    "style":          3,   # D  e.g. "fantasy", "sci-fi", "realistic"
    "ref_url":        4,   # E  reference image / brief URL
    "description":    5,   # F  human-written creative brief
    "status":         6,   # G  "Pending" | "Processing" | "Done" | "Failed"
    "drive_link":     7,   # H  filled after upload
    "generate_audio": 8,   # I  "Yes" / "True" / "1" → generate TTS MP3
}

PENDING_STATUS = "Pending"
SHEET_NAME = "Sheet1"


def _get_service():
    """Build and return an authenticated Sheets service client."""
    creds = service_account.Credentials.from_service_account_file(
        CREDENTIALS_FILE, scopes=SCOPES
    )
    return build("sheets", "v4", credentials=creds, cache_discovery=False)


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    reraise=True,
)
def fetch_pending_tasks(spreadsheet_id: str) -> list[dict[str, Any]]:
    """
    Reads all rows from the sheet and returns those whose Status == 'Pending'.

    Returns a list of dicts with keys matching COL_MAP plus 'row_index'
    (1-based sheet row number, accounting for the header row).
    """
    service = _get_service()
    sheet = service.spreadsheets()

    try:
        result = sheet.values().get(
            spreadsheetId=spreadsheet_id,
            range=f"{SHEET_NAME}!A:I",
        ).execute()
    except HttpError as exc:
        logger.error("Google Sheets read error: %s", exc)
        raise

    rows: list[list[str]] = result.get("values", [])
    if not rows or len(rows) < 2:
        logger.info("No data rows found in the sheet.")
        return []

    tasks: list[dict[str, Any]] = []
    for idx, row in enumerate(rows[1:], start=2):  # skip header, 1-based row index
        # Pad row to at least 9 columns to avoid index errors
        padded = row + [""] * (9 - len(row))
        status = padded[COL_MAP["status"]].strip()

        if status.lower() != PENDING_STATUS.lower():
            continue

        raw_audio_flag = padded[COL_MAP["generate_audio"]].strip().lower()
        task: dict[str, Any] = {
            "row_index":      idx,
            "task_id":        padded[COL_MAP["task_id"]].strip(),
            "asset_name":     padded[COL_MAP["asset_name"]].strip(),
            "asset_type":     padded[COL_MAP["asset_type"]].strip(),
            "style":          padded[COL_MAP["style"]].strip(),
            "ref_url":        padded[COL_MAP["ref_url"]].strip(),
            "description":    padded[COL_MAP["description"]].strip(),
            "status":         status,
            "drive_link":     padded[COL_MAP["drive_link"]].strip(),
            "generate_audio": raw_audio_flag in ("yes", "true", "1"),
        }
        tasks.append(task)
        logger.debug("Fetched task: %s (row %d)", task["task_id"], idx)

    logger.info("Fetched %d pending task(s).", len(tasks))
    return tasks


TASK_ID_PREFIX = "ASSET"


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    reraise=True,
)
def next_task_id(spreadsheet_id: str) -> str:
    """
    Reads column A and returns the next unused ASSET_NNN task ID.
    E.g. if ASSET_001 … ASSET_005 exist, returns 'ASSET_006'.
    """
    import re as _re

    service = _get_service()
    result  = service.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id,
        range=f"{SHEET_NAME}!A:A",
    ).execute()

    rows    = result.get("values", [])
    max_n   = 0
    pattern = _re.compile(rf"^{TASK_ID_PREFIX}_(\d+)$", _re.IGNORECASE)
    for row in rows:
        if row:
            m = pattern.match(row[0].strip())
            if m:
                max_n = max(max_n, int(m.group(1)))

    new_id = f"{TASK_ID_PREFIX}_{max_n + 1:03d}"
    logger.debug("Next task ID: %s", new_id)
    return new_id


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    reraise=True,
)
def append_pending_row(
    spreadsheet_id: str,
    task_id:        str,
    asset_name:     str,
    asset_type:     str,
    style:          str,
    ref_url:        str,
    description:    str,
    generate_audio: bool,
) -> int:
    """
    Appends a new Pending row to the Sheet for intake pipeline use.

    Column mapping (A-I, matches COL_MAP):
        A task_id   B asset_name  C asset_type  D style
        E ref_url   F description G status      H drive_link
        I generate_audio

    :returns: 1-based row number of the appended row.
    """
    import re as _re

    service   = _get_service()
    audio_val = "Yes" if generate_audio else "No"
    values    = [[
        task_id, asset_name, asset_type, style,
        ref_url, description,
        PENDING_STATUS, "",  # G=status, H=drive_link
        audio_val,           # I=generate_audio
    ]]

    resp = service.spreadsheets().values().append(
        spreadsheetId=spreadsheet_id,
        range=f"{SHEET_NAME}!A:I",
        valueInputOption="RAW",
        insertDataOption="INSERT_ROWS",
        body={"values": values},
    ).execute()

    updated = resp.get("updates", {}).get("updatedRange", "")
    m       = _re.search(r"(\d+)$", updated)
    row_num = int(m.group(1)) if m else -1

    logger.info(
        "Appended %s → row %d  (name='%s', type=%s, audio=%s)",
        task_id, row_num, asset_name, asset_type, audio_val,
    )
    return row_num


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    reraise=True,
)
def update_task_row(
    spreadsheet_id: str,
    row_index: int,
    status: str,
    drive_link: str = "",
) -> None:
    """
    Writes Status and Drive_Link back to the given row in the sheet.

    :param spreadsheet_id: Google Sheets ID.
    :param row_index: 1-based row index (as returned in task dict).
    :param status: New status string e.g. "Done" or "Failed".
    :param drive_link: Public/shared Drive link for the generated asset.
    """
    service = _get_service()
    sheet = service.spreadsheets()

    range_notation = f"{SHEET_NAME}!G{row_index}:H{row_index}"
    body = {"values": [[status, drive_link]]}

    try:
        sheet.values().update(
            spreadsheetId=spreadsheet_id,
            range=range_notation,
            valueInputOption="RAW",
            body=body,
        ).execute()
        logger.info("Updated row %d → status='%s', drive_link='%s'", row_index, status, drive_link)
    except HttpError as exc:
        logger.error("Google Sheets write error on row %d: %s", row_index, exc)
        raise
