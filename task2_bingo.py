"""
task2_bingo.py
==============
Task 2 – Assemble the final Bingo Board UI from individual Drive assets.

Pipeline (3 steps):
  1. Download  – Pull background, UI components, and generated game assets
                 from Google Drive into a local ./temp folder.
  2. Composite – Layer everything together with proper alpha compositing
                 and place generated assets into the Bingo grid cells.
  3. Upload    – Save final_bingo_board.png and push it back to Drive,
                 returning a public shareable link.

Usage:
    python task2_bingo.py

Configuration:
    Edit CONFIG at the top of this file.  All (x, y) coordinates and
    grid parameters live there – no need to touch the logic classes.

Auth:
    Uses OAuth 2.0 (client_secret.json / token.json).  On first run a
    browser window will open for consent; subsequent runs are silent.

macOS SSL note:
    The global ssl override at module import suppresses the
    SSLCertVerificationError that affects many macOS Python installs.
"""

import io
import logging
import os
import ssl
import sys
from pathlib import Path
from typing import Optional

# ── macOS SSL bypass (must come before any network import) ─────────────────
try:
    _unverified_ctx = ssl._create_unverified_context
except AttributeError:
    pass
else:
    ssl._create_default_https_context = _unverified_ctx

from dotenv import load_dotenv
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload, MediaIoBaseUpload
from PIL import Image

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
logger = logging.getLogger("bingo_pipeline")

# ===========================================================================
# ██████████████████████   C O N F I G   ████████████████████████████████████
# ===========================================================================
CONFIG: dict = {

    # ── Google Drive folder IDs (loaded from .env) ────────────────────────
    "backgrounds_folder_id":      os.getenv("Backgrounds_Folder_ID"),
    "assets_folder_id":           os.getenv("Assets_Folder_ID"),
    "generated_assets_folder_id": os.getenv("Drive_Folder_ID"),
    "output_folder_id":           os.getenv("Output_Task2_Folder_ID"),

    # ── Which background image to use (must exist in backgrounds_folder) ──
    "background_file": "01.png",

    # ── Canvas size override (None → use background image's native size) ──
    "canvas_size": None,   # e.g. (1080, 1920) to force a fixed size

    # ── UI element positions: (x, y) offset from the top-left of the canvas ─
    # Adjust after opening the background + board in an image editor to
    # measure exact pixel offsets.
    "ui_positions": {
        "bingo_board":  {"x":   0, "y":   0},    # Bingo.png — main board
        "bingo_text":   {"x": 200, "y":  20},    # Bingo-text.png header
        "character":    {"x":  50, "y": 300},    # Character.png decoration
        "button_play":  {"x": 350, "y": 700},    # Button-Play.png CTA
    },

    # ── Bingo grid layout (all pixels, relative to bingo_board origin) ────
    # origin_x / origin_y : top-left corner of the first cell, measured
    #                        INSIDE Bingo.png from (0,0) of that image.
    # cell_width / cell_height : dimensions of each cell.
    # padding              : gap between adjacent cells.
    # cols / rows          : board dimensions (5×5 standard Bingo).
    "grid": {
        "origin_x":    78,
        "origin_y":   138,
        "cell_width":  98,
        "cell_height": 98,
        "padding":      8,
        "cols":         5,
        "rows":         5,
    },

    # ── FREE cell (0-indexed row / col in the grid) ────────────────────────
    "free_cell": {"row": 2, "col": 2},   # Centre of a 5×5 board

    # ── Local scratch directory for downloads and intermediate files ───────
    "temp_dir": "./temp",

    # ── Final output filename ──────────────────────────────────────────────
    "output_filename": "final_bingo_board.png",
}

# ---------------------------------------------------------------------------
# OAuth scope + credential paths  (same convention as storage.py)
# ---------------------------------------------------------------------------
_SCOPES             = ["https://www.googleapis.com/auth/drive"]
_ROOT               = Path(__file__).parent
_CLIENT_SECRET_FILE = _ROOT / "client_secret.json"
_TOKEN_FILE         = _ROOT / "token.json"


# ===========================================================================
# ██  DriveAuthenticator  ████████████████████████████████████████████████████
# ===========================================================================
class DriveAuthenticator:
    """
    Manages OAuth 2.0 credentials and provides a cached Drive v3 service.

    On first call to get_service() it opens a browser consent screen;
    subsequent calls reuse the cached token (or silently refresh it).
    """

    def __init__(
        self,
        client_secret_file: Path = _CLIENT_SECRET_FILE,
        token_file: Path = _TOKEN_FILE,
        scopes: list[str] = _SCOPES,
    ) -> None:
        self._client_secret = client_secret_file
        self._token_file    = token_file
        self._scopes        = scopes
        self._service       = None   # lazy-init

    def get_service(self):
        """Returns a (cached) authenticated Drive v3 resource object."""
        if self._service is None:
            creds = self._load_or_refresh_credentials()
            self._service = build(
                "drive", "v3", credentials=creds, cache_discovery=False
            )
        return self._service

    # ── Internal ──────────────────────────────────────────────────────────
    def _load_or_refresh_credentials(self) -> Credentials:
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
                        f"\n❌  client_secret.json not found at:\n"
                        f"    {self._client_secret}\n"
                        "Download it from Google Cloud Console → APIs & Services "
                        "→ Credentials and place it next to task2_bingo.py."
                    )
                logger.info("Opening browser for OAuth consent …")
                flow = InstalledAppFlow.from_client_secrets_file(
                    str(self._client_secret), self._scopes
                )
                creds = flow.run_local_server(port=0)

            # Persist token for future runs
            self._token_file.write_text(creds.to_json())
            logger.info("Token saved → %s", self._token_file)

        return creds


# ===========================================================================
# ██  DriveDownloader  ████████████████████████████████████████████████████████
# ===========================================================================
class DriveDownloader:
    """
    Downloads files from Google Drive folders to a local temp directory.

    Downloads are cached: if the file already exists locally it is NOT
    re-downloaded, so re-runs are fast.
    """

    def __init__(
        self,
        authenticator: DriveAuthenticator,
        temp_dir: str = "./temp",
    ) -> None:
        self._auth = authenticator
        self._temp = Path(temp_dir)
        self._temp.mkdir(parents=True, exist_ok=True)

    # ── Public API ────────────────────────────────────────────────────────

    def list_folder(self, folder_id: str) -> list[dict]:
        """Returns [{id, name}, …] for every non-trashed file in folder_id."""
        service  = self._auth.get_service()
        files    = []
        page_tok = None

        while True:
            resp = service.files().list(
                q=f"'{folder_id}' in parents and trashed=false",
                fields="nextPageToken, files(id, name)",
                pageToken=page_tok,
                orderBy="name",
            ).execute()
            files.extend(resp.get("files", []))
            page_tok = resp.get("nextPageToken")
            if not page_tok:
                break

        logger.info("  Listed %d file(s) in folder %s", len(files), folder_id)
        return files

    def download_by_name(
        self,
        folder_id: str,
        filename: str,
        subfolder: str = "",
    ) -> Path:
        """
        Finds a file by exact name in folder_id and downloads it.

        :raises FileNotFoundError: if the file is not found in the folder.
        :returns: Local path to the downloaded file.
        """
        entries = self.list_folder(folder_id)
        match   = next((f for f in entries if f["name"] == filename), None)
        if not match:
            raise FileNotFoundError(
                f"'{filename}' not found in Drive folder {folder_id}."
            )
        return self._download(match["id"], filename, subfolder)

    def download_all_from_folder(
        self,
        folder_id: str,
        subfolder: str = "",
    ) -> list[Path]:
        """
        Downloads every file in folder_id.

        :returns: List of local paths sorted by filename.
        """
        entries = self.list_folder(folder_id)
        paths   = []
        for entry in entries:
            if not entry["name"].lower().endswith(('.png', '.jpg', '.jpeg')):
                continue
            paths.append(self._download(entry["id"], entry["name"], subfolder))
        return paths

    # ── Internal ──────────────────────────────────────────────────────────

    def _download(
        self,
        file_id:  str,
        filename: str,
        subfolder: str = "",
    ) -> Path:
        dest = self._temp / subfolder if subfolder else self._temp
        dest.mkdir(parents=True, exist_ok=True)
        local = dest / filename

        if local.exists():
            logger.debug("  Cache hit  – skipping download: %s", filename)
            return local

        service = self._auth.get_service()
        request = service.files().get_media(fileId=file_id)
        buf     = io.BytesIO()
        dl      = MediaIoBaseDownload(buf, request)
        done    = False
        while not done:
            _, done = dl.next_chunk()

        local.write_bytes(buf.getvalue())
        logger.info("  ↓  Downloaded: %-30s → %s", filename, local)
        return local


# ===========================================================================
# ██  BingoCompositor  █████████████████████████████████████████████████████
# ===========================================================================
class BingoCompositor:
    """
    Multi-layer compositing engine for the Bingo Board UI.

    Layering order (bottom → top):
        1.  Background      – 01.png as the base canvas
        2.  Bingo board     – Bingo.png overlaid on the background
        3.  UI decorations  – Bingo-text.png, Character.png, Button-Play.png
        4.  Grid assets     – Generated game-asset PNGs placed in each cell
        5.  FREE cell       – Center.png dropped into the centre cell
    """

    def __init__(self, config: dict) -> None:
        self._cfg = config

    def composite(
        self,
        background_path:  Path,
        board_path:       Path,
        ui_extras:        dict[str, Optional[Path]],
        generated_assets: list[Path],
        center_path:      Path,
        output_path:      Path,
    ) -> Path:
        """
        Runs the full compositing pipeline and writes the result to output_path.

        :param background_path:  Base background PNG.
        :param board_path:       Bingo.png board overlay.
        :param ui_extras:        Dict of key → optional local path for
                                 "bingo_text", "character", "button_play".
        :param generated_assets: Ordered PNGs for grid cells (non-FREE).
        :param center_path:      Center.png for the FREE cell.
        :param output_path:      Where to write the final PNG.
        :returns:                output_path (for chaining).
        """
        # ── Layer 1: base canvas ──────────────────────────────────────────
        canvas = self._open_rgba(background_path)

        # Optional forced canvas size (e.g. 1080×1920)
        forced = self._cfg.get("canvas_size")
        if forced:
            canvas = canvas.resize(forced, Image.LANCZOS)

        logger.info("  Canvas: %s  mode=%s", canvas.size, canvas.mode)

        # ── Layer 2: bingo board ──────────────────────────────────────────
        bpos = self._cfg["ui_positions"]["bingo_board"]
        bx, by = bpos["x"], bpos["y"]
        canvas = self._alpha_paste(canvas, board_path, bx, by)
        logger.info("  [2] Bingo.png       at (%4d, %4d)", bx, by)

        # ── Layer 3: optional UI decorations ─────────────────────────────
        for key, path in ui_extras.items():
            if not path or not path.exists():
                logger.warning("  [3] '%s' – file missing, skipped.", key)
                continue
            pos = self._cfg["ui_positions"].get(key, {"x": 0, "y": 0})
            canvas = self._alpha_paste(canvas, path, pos["x"], pos["y"])
            logger.info("  [3] %-16s at (%4d, %4d)", key, pos["x"], pos["y"])

        # ── Layer 4 & 5: grid assets + FREE cell ─────────────────────────
        canvas = self._fill_grid(canvas, generated_assets, center_path, bx, by)

        # ── Save ──────────────────────────────────────────────────────────
        output_path.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(str(output_path), format="PNG")
        logger.info("  ✅  Saved → %s", output_path)
        return output_path

    # ── Grid filling ──────────────────────────────────────────────────────

    def _fill_grid(
        self,
        canvas:    Image.Image,
        assets:    list[Path],
        center:    Path,
        board_x:   int,
        board_y:   int,
    ) -> Image.Image:
        """
        Iterates through every cell of the Bingo grid (left→right, top→bottom).
        - FREE cell receives Center.png (centred + aspect-ratio preserved).
        - Every other cell receives the next generated asset PNG in order.
        Surplus cells with no matching asset are left blank (no error).
        """
        g       = self._cfg["grid"]
        cols    = g["cols"]
        rows    = g["rows"]
        cell_w  = g["cell_width"]
        cell_h  = g["cell_height"]
        pad     = g["padding"]

        # Absolute pixel origin of the first cell on the canvas
        origin_x = board_x + g["origin_x"]
        origin_y = board_y + g["origin_y"]

        # Linear index of the FREE cell (e.g. row=2 col=2 → idx=12)
        free_r   = self._cfg["free_cell"]["row"]
        free_c   = self._cfg["free_cell"]["col"]
        free_idx = free_r * cols + free_c

        asset_iter = iter(assets)

        for linear in range(rows * cols):
            row, col = divmod(linear, cols)
            cell_x   = origin_x + col * (cell_w + pad)
            cell_y   = origin_y + row * (cell_h + pad)

            if linear == free_idx:
                # ── FREE cell: paste Center.png ───────────────────────────
                if center and center.exists():
                    canvas = self._alpha_paste_fit(
                        canvas, center, cell_x, cell_y, cell_w, cell_h
                    )
                    logger.info(
                        "  [5] FREE cell (%d,%d) ← Center.png  at (%4d,%4d)",
                        row, col, cell_x, cell_y,
                    )
                else:
                    logger.warning("  [5] Center.png missing – FREE cell empty.")
                continue

            # ── Regular cell: paste next generated asset ──────────────────
            asset_path = next(asset_iter, None)
            if asset_path is None:
                logger.debug(
                    "  [4] No asset for cell (%d,%d) – leaving empty.", row, col
                )
                continue

            canvas = self._alpha_paste_fit(
                canvas, asset_path, cell_x, cell_y, cell_w, cell_h
            )
            logger.debug(
                "  [4] Cell (%d,%d) ← %-25s at (%4d,%4d)",
                row, col, asset_path.name, cell_x, cell_y,
            )

        return canvas

    # ── Low-level PIL helpers ─────────────────────────────────────────────

    @staticmethod
    def _open_rgba(path: Path) -> Image.Image:
        """Opens any image and normalises it to RGBA for alpha compositing."""
        return Image.open(str(path)).convert("RGBA")

    def _alpha_paste(
        self,
        canvas:  Image.Image,
        overlay_path: Path,
        x: int,
        y: int,
    ) -> Image.Image:
        """
        Alpha-composites an overlay image onto the canvas at (x, y).
        Uses a full-canvas-sized intermediate layer so partial overlaps
        outside the canvas boundary are handled safely.
        """
        overlay = self._open_rgba(overlay_path)
        layer   = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        layer.paste(overlay, (x, y))
        return Image.alpha_composite(canvas, layer)

    def _alpha_paste_fit(
        self,
        canvas:   Image.Image,
        overlay_path: Path,
        x:        int,
        y:        int,
        max_w:    int,
        max_h:    int,
    ) -> Image.Image:
        """
        Resizes overlay to fit within (max_w × max_h), maintaining aspect
        ratio via thumbnail(), centres it in the cell, then alpha-composites.
        """
        overlay = self._open_rgba(overlay_path)

        # thumbnail() shrinks in-place to fit within the bounding box
        overlay.thumbnail((max_w, max_h), Image.LANCZOS)

        # Centre the (possibly smaller) thumbnail inside the cell
        offset_x = x + (max_w - overlay.width)  // 2
        offset_y = y + (max_h - overlay.height) // 2

        layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        layer.paste(overlay, (offset_x, offset_y))
        return Image.alpha_composite(canvas, layer)


# ===========================================================================
# ██  DriveUploader  ██████████████████████████████████████████████████████████
# ===========================================================================
class DriveUploader:
    """
    Uploads a local PNG to a Drive folder and returns the public webViewLink.
    Duplicate names are allowed (Drive supports multiple files with the same name).
    """

    def __init__(self, authenticator: DriveAuthenticator) -> None:
        self._auth = authenticator

    def upload(self, local_path: Path, folder_id: str) -> str:
        """
        Uploads local_path → Drive folder, grants public reader access,
        and returns the webViewLink.

        :raises HttpError: on Drive API errors after the upload attempt.
        """
        service  = self._auth.get_service()
        metadata = {"name": local_path.name, "parents": [folder_id]}
        media    = MediaIoBaseUpload(
            io.BytesIO(local_path.read_bytes()),
            mimetype="image/png",
            resumable=True,
        )

        logger.info("  ↑  Uploading '%s' to Drive folder %s …", local_path.name, folder_id)
        try:
            file = (
                service.files()
                .create(
                    body=metadata,
                    media_body=media,
                    fields="id, webViewLink",
                )
                .execute()
            )
        except HttpError as exc:
            logger.error("  Drive upload failed: %s", exc)
            raise

        file_id = file["id"]

        # Make the uploaded file publicly readable via its share link
        try:
            service.permissions().create(
                fileId=file_id,
                body={"type": "anyone", "role": "reader"},
                fields="id",
            ).execute()
            logger.info("  Public permission granted for file %s", file_id)
        except HttpError as exc:
            logger.warning("  Could not set public permission: %s", exc)

        link = file.get("webViewLink", "")
        logger.info("  ✅  Upload complete → %s", link)
        return link


# ===========================================================================
# ██  BingoPipeline  ██████████████████████████████████████████████████████████
# ===========================================================================
class BingoPipeline:
    """
    Top-level orchestrator that drives the three pipeline steps:
        1. Download  →  2. Composite  →  3. Upload
    """

    def __init__(self, config: dict = CONFIG) -> None:
        self._cfg        = config
        auth             = DriveAuthenticator()
        self._downloader = DriveDownloader(auth, config["temp_dir"])
        self._compositor = BingoCompositor(config)
        self._uploader   = DriveUploader(auth)

    def run(self) -> str:
        """
        Executes all three steps and returns the public Drive link to the
        assembled final_bingo_board.png.
        """
        logger.info("=" * 60)
        logger.info("  Bingo Board Assembly Pipeline  START")
        logger.info("=" * 60)

        # ── Step 1: Download ───────────────────────────────────────────────
        logger.info("Step 1/3 — Downloading assets from Drive …")

        background_path = self._downloader.download_by_name(
            self._cfg["backgrounds_folder_id"],
            self._cfg["background_file"],
        )

        board_path = self._downloader.download_by_name(
            self._cfg["assets_folder_id"], "Bingo.png"
        )

        center_path = self._downloader.download_by_name(
            self._cfg["assets_folder_id"], "Center.png"
        )

        # Optional UI decorations – pipeline continues even if any are absent
        ui_extras: dict[str, Optional[Path]] = {}
        for ui_key, ui_file in {
            "bingo_text":  "Bingo-text.png",
            "character":   "Character.png",
            "button_play": "Button-Play.png",
        }.items():
            try:
                ui_extras[ui_key] = self._downloader.download_by_name(
                    self._cfg["assets_folder_id"], ui_file
                )
            except FileNotFoundError:
                logger.warning("Optional UI asset '%s' not found – skipping.", ui_file)
                ui_extras[ui_key] = None

        # All PNGs from the generated-assets folder (from main pipeline)
        all_gen = self._downloader.download_all_from_folder(
            self._cfg["generated_assets_folder_id"],
            subfolder="generated",
        )
        gen_png_paths = [p for p in all_gen if p.suffix.lower() == ".png"]
        logger.info("  %d generated PNG asset(s) available for grid.", len(gen_png_paths))

        # ── Step 2: Composite ─────────────────────────────────────────────
        logger.info("Step 2/3 — Compositing layers …")
        output_path = Path(self._cfg["temp_dir"]) / self._cfg["output_filename"]

        self._compositor.composite(
            background_path=background_path,
            board_path=board_path,
            ui_extras=ui_extras,
            generated_assets=gen_png_paths,
            center_path=center_path,
            output_path=output_path,
        )

        # ── Step 3: Upload ────────────────────────────────────────────────
        logger.info("Step 3/3 — Uploading final image …")
        public_link = self._uploader.upload(output_path, self._cfg["output_folder_id"])

        logger.info("=" * 60)
        logger.info("  Bingo Board Assembly Pipeline  DONE")
        logger.info("  Link  :  %s", public_link)
        logger.info("  Local :  %s", output_path)
        logger.info("=" * 60)
        return public_link


# ===========================================================================
# ██  Entry point  ████████████████████████████████████████████████████████████
# ===========================================================================
if __name__ == "__main__":
    pipeline = BingoPipeline(CONFIG)
    link = pipeline.run()
    print(f"\n✅  Final Bingo Board uploaded successfully.\n    Public link: {link}\n")
