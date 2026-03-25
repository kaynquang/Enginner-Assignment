"""
09_Detailed_Design/storage.py
Uploads binary assets (PNG images, MP3 audio) to Google Drive.
Updated: Switched to OAuth 2.0 (client_secret.json) and absolute paths
to bypass quota limits and file-not-found errors.
"""

import io
import logging
import os
from typing import Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseUpload
from tenacity import retry, stop_after_attempt, wait_exponential

logger = logging.getLogger(__name__)

# Quyền truy cập toàn bộ Drive
SCOPES = ["https://www.googleapis.com/auth/drive"]

# Lấy chính xác thư mục gốc nơi lệnh 'python main.py' được gọi
ROOT_DIR = os.getcwd()

CLIENT_SECRET_FILE = os.path.join(ROOT_DIR, "client_secret.json")
TOKEN_FILE = os.path.join(ROOT_DIR, "token.json")

_MIME_MAP = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".mp3": "audio/mpeg",
    ".pdf": "application/pdf",
}

def _get_drive_service():
    """Build and return an authenticated Drive v3 service client using OAuth 2.0."""
    creds = None
    
    # Nếu đã có token.json (đã đăng nhập lần trước), thì tái sử dụng
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
        
    # Nếu chưa có token hoặc token hết hạn, mở trình duyệt xin quyền
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not os.path.exists(CLIENT_SECRET_FILE):
                raise FileNotFoundError(
                    f"\n❌ LỖI NGHIÊM TRỌNG: Không tìm thấy file tại đường dẫn:\n"
                    f"👉 {CLIENT_SECRET_FILE}\n"
                    "Vui lòng đảm bảo file JSON tải từ Google Cloud đã được đổi tên "
                    "chính xác thành 'client_secret.json' và đặt ngang hàng với file main.py."
                )
            
            # Kích hoạt luồng xác thực qua trình duyệt
            flow = InstalledAppFlow.from_client_secrets_file(CLIENT_SECRET_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
            
        # Ghi lại token để lần sau chạy ngầm không cần mở trình duyệt nữa
        with open(TOKEN_FILE, "w") as token:
            token.write(creds.to_json())

    return build("drive", "v3", credentials=creds, cache_discovery=False)

def _infer_mime_type(filename: str) -> str:
    ext = os.path.splitext(filename)[-1].lower()
    return _MIME_MAP.get(ext, "application/octet-stream")

@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=15),
    reraise=True,
)
def upload_file(
    file_bytes: bytes,
    filename: str,
    folder_id: str,
    mime_type: Optional[str] = None,
) -> str:
    """Uploads binary data to Google Drive using personal Gmail quota."""
    service = _get_drive_service()

    resolved_mime = mime_type or _infer_mime_type(filename)
    file_metadata = {
        "name": filename,
        "parents": [folder_id],
    }
    
    media = MediaIoBaseUpload(
        io.BytesIO(file_bytes),
        mimetype=resolved_mime,
        resumable=True,
    )

    logger.info(
        "Uploading '%s' (%d bytes, %s) to Drive folder %s via OAuth 2.0 …",
        filename, len(file_bytes), resolved_mime, folder_id,
    )

    try:
        file = (
            service.files()
            .create(
                body=file_metadata,
                media_body=media,
                fields="id, webViewLink, name",
            )
            .execute()
        )
    except HttpError as exc:
        logger.error("Drive upload failed for '%s': %s", filename, exc)
        raise

    file_id = file.get("id")
    web_view_link = file.get("webViewLink", "")

    # Mở quyền public cho link (Để có thể share cho người khác)
    _set_public_permission(service, file_id)

    logger.info("Upload complete: '%s' → Drive ID=%s", filename, file_id)
    return web_view_link

def _set_public_permission(service, file_id: str) -> None:
    """Grants 'reader' permission to anyone with the link."""
    try:
        service.permissions().create(
            fileId=file_id,
            body={"type": "anyone", "role": "reader"},
            fields="id",
        ).execute()
        logger.debug("Set public read permission on file %s.", file_id)
    except HttpError as exc:
        logger.warning("Could not set public permission on %s: %s", file_id, exc)

def upload_task_assets(
    task_id: str,
    image_bytes: bytes,
    audio_bytes: Optional[bytes],
    folder_id: str,
) -> dict[str, str]:
    """
    Uploads the PNG image to Drive, and the MP3 audio only when provided.

    :param audio_bytes: MP3 bytes to upload, or None to skip audio upload.
    """
    image_filename = f"{task_id}_image.png"

    image_link = upload_file(image_bytes, image_filename, folder_id)

    audio_link = ""
    if audio_bytes:
        audio_filename = f"{task_id}_audio.mp3"
        audio_link = upload_file(audio_bytes, audio_filename, folder_id)
    else:
        logger.info("Audio upload skipped for task %s (not requested).", task_id)

    return {
        "image_link": image_link,
        "audio_link": audio_link,
    }