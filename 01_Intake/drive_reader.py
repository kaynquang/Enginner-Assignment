"""
01_Intake/drive_reader.py
=========================
Authenticates with Google Drive via OAuth 2.0 and reads reference images
from a specified folder (in-memory, no disk I/O).

Used by task0_intake.py as Step 1 of the intake pipeline.
"""

import io
import logging
import os
import ssl
from pathlib import Path
from typing import Optional

# ── macOS SSL bypass ───────────────────────────────────────────────────────
try:
    ssl._create_default_https_context = ssl._create_unverified_context
except AttributeError:
    pass

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

logger = logging.getLogger(__name__)

_ROOT              = Path(__file__).parent.parent
_CLIENT_SECRET     = _ROOT / "client_secret.json"
_TOKEN_FILE        = _ROOT / "token.json"
_SCOPES            = ["https://www.googleapis.com/auth/drive"]

# File extensions treated as images
_IMAGE_EXTENSIONS  = {".png", ".jpg", ".jpeg", ".webp", ".gif"}

# Maps extension → MIME type string for GPT-4o Vision data URLs
MIME_MAP = {
    ".png":  "image/png",
    ".jpg":  "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif":  "image/gif",
}


# ===========================================================================
# DriveAuthenticator
# ===========================================================================
class DriveAuthenticator:
    """
    Manages OAuth 2.0 credentials for Drive API access.
    Reuses an existing token.json when available; opens browser on first run.
    """

    def __init__(
        self,
        client_secret_file: Path = _CLIENT_SECRET,
        token_file: Path = _TOKEN_FILE,
        scopes: list[str] = _SCOPES,
    ) -> None:
        self._client_secret = client_secret_file
        self._token_file    = token_file
        self._scopes        = scopes
        self._service       = None

    def get_service(self):
        """Returns a cached, authenticated Drive v3 service object."""
        if self._service is None:
            creds = self._load_credentials()
            self._service = build(
                "drive", "v3", credentials=creds, cache_discovery=False
            )
        return self._service

    def _load_credentials(self) -> Credentials:
        creds: Optional[Credentials] = None
        if self._token_file.exists():
            creds = Credentials.from_authorized_user_file(
                str(self._token_file), self._scopes
            )
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                logger.info("Refreshing OAuth token …")
                creds.refresh(Request())
            else:
                if not self._client_secret.exists():
                    raise FileNotFoundError(
                        f"client_secret.json not found at {self._client_secret}"
                    )
                logger.info("Opening browser for OAuth consent …")
                flow = InstalledAppFlow.from_client_secrets_file(
                    str(self._client_secret), self._scopes
                )
                creds = flow.run_local_server(port=0)
            self._token_file.write_text(creds.to_json())
        return creds


# ===========================================================================
# DriveFolderReader
# ===========================================================================
class DriveFolderReader:
    """
    Lists image files in a Google Drive folder and downloads each as bytes.

    Only files whose extension matches _IMAGE_EXTENSIONS are returned.
    Downloads are performed in-memory (no disk writes).
    """

    def __init__(self, authenticator: DriveAuthenticator) -> None:
        self._auth = authenticator

    def list_images(self, folder_id: str) -> list[dict]:
        """
        Returns a list of dicts:
            {id, name, mimeType, webViewLink}
        for every image file in folder_id, sorted by name.
        """
        service  = self._auth.get_service()
        files    = []
        page_tok = None

        while True:
            resp = service.files().list(
                q=(
                    f"'{folder_id}' in parents "
                    "and trashed=false "
                    "and (mimeType contains 'image/')"
                ),
                fields="nextPageToken, files(id, name, mimeType, webViewLink)",
                pageToken=page_tok,
                orderBy="name",
            ).execute()
            files.extend(resp.get("files", []))
            page_tok = resp.get("nextPageToken")
            if not page_tok:
                break

        # Secondary filter on extension (Drive mimeType can be unreliable)
        images = [
            f for f in files
            if Path(f["name"]).suffix.lower() in _IMAGE_EXTENSIONS
        ]

        logger.info(
            "Found %d image(s) in Drive folder %s", len(images), folder_id
        )
        return images

    def download_bytes(self, file_id: str) -> bytes:
        """
        Downloads a Drive file by ID and returns its raw bytes (in-memory).
        """
        service = self._auth.get_service()
        request = service.files().get_media(fileId=file_id)
        buf     = io.BytesIO()
        dl      = MediaIoBaseDownload(buf, request)
        done    = False
        while not done:
            _, done = dl.next_chunk()
        return buf.getvalue()
