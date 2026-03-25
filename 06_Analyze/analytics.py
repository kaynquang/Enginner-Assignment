"""
06_Analyze/analytics.py
Pipeline analytics module:
  - Logs every processed task to pipeline_logs.db (SQLite).
  - Generates a Success/Fail Pie Chart for the *current run* (Matplotlib).
  - Sends an HTML summary email with the chart PNG attached (smtplib / Gmail SMTP).
"""

import logging
import os
import smtplib
import sqlite3
import ssl
from datetime import datetime, timezone
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Optional

import matplotlib
import matplotlib.pyplot as plt

matplotlib.use("Agg")  # Non-interactive backend – safe for headless servers

logger = logging.getLogger(__name__)

_PROJECT_ROOT = os.path.dirname(os.path.dirname(__file__))
DB_PATH       = os.path.join(_PROJECT_ROOT, "pipeline_logs.db")
CHART_DIR     = os.path.join(_PROJECT_ROOT, "reports")
CHART_PATH    = os.path.join(CHART_DIR, "pipeline_chart.png")


# ---------------------------------------------------------------------------
# 1. SQLite logging
# ---------------------------------------------------------------------------

def _get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Creates the pipeline_logs table if it does not already exist."""
    with _get_connection() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pipeline_logs (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id         TEXT    NOT NULL,
                asset_name      TEXT    NOT NULL,
                status          TEXT    NOT NULL,
                error_message   TEXT    DEFAULT '',
                execution_time  REAL    DEFAULT 0.0,
                timestamp       TEXT    NOT NULL
            )
            """
        )
        conn.commit()
    logger.debug("SQLite DB ready at %s", DB_PATH)


def log_task_result(
    task_id: str,
    asset_name: str,
    asset_type: str,       # kept for backward-compat; not stored in new schema
    style: str,            # kept for backward-compat; not stored in new schema
    status: str,           # pipeline value: 'Done' or 'Failed'
    drive_link: str = "",  # kept for backward-compat
    error_message: str = "",
    duration_sec: float = 0.0,
) -> None:
    """
    Persists a single task result to pipeline_logs.db.

    Normalises pipeline status values: 'Done' → 'Success', 'Failed' → 'Failed'.
    """
    init_db()
    normalised_status = "Success" if status == "Done" else "Failed"
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    with _get_connection() as conn:
        conn.execute(
            """
            INSERT INTO pipeline_logs
                (task_id, asset_name, status, error_message, execution_time, timestamp)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (task_id, asset_name, normalised_status,
             error_message, duration_sec, timestamp),
        )
        conn.commit()
    logger.info(
        "DB logged: %s → %s (%.2fs)", task_id, normalised_status, duration_sec
    )


# ---------------------------------------------------------------------------
# 2. Pie Chart  (current-run results, not cumulative DB)
# ---------------------------------------------------------------------------

def generate_pie_chart(
    results: list[dict],
    output_path: Optional[str] = None,
) -> str:
    """
    Generates a Success / Failed Pie Chart for the *current pipeline run*.

    :param results:     List of task result dicts (each with a 'status' key
                        set to 'Done' or 'Failed').
    :param output_path: Override save path (defaults to reports/pipeline_chart.png).
    :returns:           Absolute path to the saved PNG.
    """
    os.makedirs(CHART_DIR, exist_ok=True)
    save_path = output_path or CHART_PATH

    succeeded = sum(1 for r in results if r.get("status") == "Done")
    failed    = len(results) - succeeded
    total     = len(results)

    labels  = ["Success", "Failed"]
    sizes   = [succeeded, failed]
    colors  = ["#4CAF50", "#F44336"]
    explode = (0.05, 0.05)

    fig, ax = plt.subplots(figsize=(6, 6))

    if total > 0:
        wedges, texts, autotexts = ax.pie(
            sizes,
            explode=explode,
            labels=labels,
            colors=colors,
            autopct="%1.1f%%",
            startangle=140,
            shadow=True,
        )
        for at in autotexts:
            at.set_fontsize(13)
            at.set_color("white")
            at.set_fontweight("bold")
    else:
        ax.text(
            0.5, 0.5, "No tasks processed",
            ha="center", va="center", fontsize=14, transform=ax.transAxes,
        )

    ax.set_title(
        f"Game Asset Pipeline — Current Run\n"
        f"Total: {total}  |  Success: {succeeded}  |  Failed: {failed}",
        fontsize=13,
        fontweight="bold",
        pad=18,
    )
    plt.tight_layout()
    fig.savefig(save_path, dpi=150, bbox_inches="tight")
    plt.close(fig)

    logger.info("Pie chart saved → %s", save_path)
    return save_path


# ---------------------------------------------------------------------------
# 3. HTML body builder
# ---------------------------------------------------------------------------

_HTML_TEMPLATE = """\
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>Pipeline Run Report</title>
  <style>
    body  {{ font-family: Arial, sans-serif; background:#f4f4f4; padding:24px; }}
    .card {{ background:#fff; border-radius:8px; padding:24px; max-width:680px;
             margin:0 auto; box-shadow:0 2px 8px rgba(0,0,0,.12); }}
    h2    {{ color:#1a73e8; margin-top:0; }}
    table {{ width:100%; border-collapse:collapse; margin-top:12px; }}
    th    {{ background:#1a73e8; color:#fff; padding:10px; text-align:left; }}
    td    {{ padding:8px 10px; border-bottom:1px solid #e0e0e0; }}
    tr:nth-child(even) td {{ background:#f9f9f9; }}
    .success {{ background:#e6f4ea; color:#137333; padding:2px 10px;
                border-radius:12px; font-size:12px; font-weight:bold; }}
    .failed  {{ background:#fce8e6; color:#c5221f; padding:2px 10px;
                border-radius:12px; font-size:12px; font-weight:bold; }}
    .footer  {{ font-size:12px; color:#999; margin-top:20px; text-align:center; }}
    img.chart {{ display:block; margin:20px auto 0; max-width:100%;
                 border-radius:8px; border:1px solid #e0e0e0; }}
  </style>
</head>
<body>
  <div class="card">
    <h2>&#127918; Game Asset Pipeline — Run Report</h2>
    <p>Generated: <strong>{generated_at}</strong></p>

    <table>
      <tr><th>Metric</th><th>Value</th></tr>
      <tr><td>Total Tasks</td><td><strong>{total}</strong></td></tr>
      <tr><td>&#10003; Success</td><td style="color:#137333"><strong>{succeeded}</strong></td></tr>
      <tr><td>&#10007; Failed</td><td style="color:#c5221f"><strong>{failed}</strong></td></tr>
      <tr><td>&#9203; Avg Execution Time</td><td>{avg_exec:.2f} s</td></tr>
    </table>

    <h3 style="margin-top:24px; color:#333;">Task Details</h3>
    <table>
      <tr>
        <th>#</th><th>Task ID</th><th>Asset Name</th>
        <th>Status</th><th>Exec Time</th><th>Drive Link</th>
      </tr>
      {task_rows}
    </table>

    <p style="margin-top:16px;font-size:13px;color:#555;">
      Chart attached — see <em>pipeline_chart.png</em>.
    </p>

    <div class="footer">
      Automated by AthenaStudio Game Asset Pipeline &middot; {generated_at}
    </div>
  </div>
</body>
</html>
"""

_ROW_TEMPLATE = """\
      <tr>
        <td>{idx}</td>
        <td><code>{task_id}</code></td>
        <td>{asset_name}</td>
        <td><span class="{badge_class}">{status_label}</span></td>
        <td>{exec_time:.2f}s</td>
        <td>{drive_cell}</td>
      </tr>"""


def _build_html(results: list[dict]) -> str:
    """Builds the full HTML email body from current-run results."""
    total     = len(results)
    succeeded = sum(1 for r in results if r.get("status") == "Done")
    failed    = total - succeeded
    durations = [r.get("duration_sec", 0.0) for r in results]
    avg_exec  = (sum(durations) / total) if total else 0.0
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    rows_html = []
    for idx, r in enumerate(results, start=1):
        status      = r.get("status", "Failed")
        badge_class = "success" if status == "Done" else "failed"
        label       = "Success" if status == "Done" else "Failed"
        link        = r.get("drive_link", "")
        drive_cell  = (
            f'<a href="{link}" target="_blank">View Asset</a>' if link else "—"
        )
        rows_html.append(
            _ROW_TEMPLATE.format(
                idx=idx,
                task_id=r.get("task_id", ""),
                asset_name=r.get("asset_name", ""),
                badge_class=badge_class,
                status_label=label,
                exec_time=r.get("duration_sec", 0.0),
                drive_cell=drive_cell,
            )
        )

    return _HTML_TEMPLATE.format(
        generated_at=generated_at,
        total=total,
        succeeded=succeeded,
        failed=failed,
        avg_exec=avg_exec,
        task_rows="\n".join(rows_html),
    )


# ---------------------------------------------------------------------------
# 4. smtplib email sender
# ---------------------------------------------------------------------------

def send_email(
    results: list[dict],
    chart_path: str,
    sender_email: Optional[str] = None,
    smtp_password: Optional[str] = None,
    receiver_email: Optional[str] = None,
) -> None:
    """
    Sends an HTML summary email to the admin receiver with the pie chart attached.

    Credentials and destination are read from environment variables if not
    passed explicitly:
      SENDER_EMAIL   – Gmail address used to send.
      SMTP_PASSWORD  – Gmail App Password (16 chars, no spaces).
      RECEIVER_EMAIL – Admin destination address.

    :param results:        List of task result dicts from the pipeline run.
    :param chart_path:     Absolute path to the PNG chart to attach.
    :param sender_email:   Override SENDER_EMAIL env var.
    :param smtp_password:  Override SMTP_PASSWORD env var.
    :param receiver_email: Override RECEIVER_EMAIL env var.
    """
    _from    = sender_email   or os.environ.get("SENDER_EMAIL", "")
    _pass    = smtp_password  or os.environ.get("SMTP_PASSWORD", "")
    _to      = receiver_email or os.environ.get("RECEIVER_EMAIL", "")

    if not all([_from, _pass, _to]):
        logger.error(
            "Email skipped: missing SENDER_EMAIL / SMTP_PASSWORD / RECEIVER_EMAIL."
        )
        return

    # ── Normalise App Password (strip regular AND non-breaking spaces) ──────
    _pass = "".join(c for c in _pass if c.isalnum())

    succeeded = sum(1 for r in results if r.get("status") == "Done")
    failed    = len(results) - succeeded
    subject   = (
        f"[AthenaStudio Pipeline] Run Complete — "
        f"{succeeded} Success / {failed} Failed"
    )

    # ── Build MIME structure: mixed → alternative (HTML) + image attachment ─
    msg = MIMEMultipart("mixed")
    msg["From"]    = _from
    msg["To"]      = _to
    msg["Subject"] = subject

    # Inner "alternative" container holds the HTML body
    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(_build_html(results), "html", "utf-8"))
    msg.attach(alt)

    # ── Attach chart PNG as a separate file ───────────────────────────────
    if os.path.isfile(chart_path):
        with open(chart_path, "rb") as img_file:
            img_data = img_file.read()
        attachment = MIMEImage(img_data, name=os.path.basename(chart_path))
        attachment.add_header(
            "Content-Disposition",
            "attachment",
            filename=os.path.basename(chart_path),
        )
        msg.attach(attachment)
        logger.debug("Chart attached: %s (%d bytes)", chart_path, len(img_data))
    else:
        logger.warning("Chart not found, sending email without attachment: %s", chart_path)

    # ── SSL context: disable hostname check (macOS SSLCertVerificationError fix) ─
    ssl_ctx = ssl.create_default_context()
    ssl_ctx.check_hostname = False
    ssl_ctx.verify_mode    = ssl.CERT_NONE

    # ── Send via Gmail SMTP SSL port 465 ─────────────────────────────────
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl_ctx) as server:
            server.login(_from, _pass)
            server.sendmail(_from, _to, msg.as_string())
        logger.info("✅ Email sent successfully → %s (subject: %s)", _to, subject)
    except smtplib.SMTPAuthenticationError as exc:
        logger.error(
            "❌ SMTP auth failed for %s. "
            "Ensure SMTP_PASSWORD is a 16-char Gmail App Password (no spaces). "
            "Error: %s", _from, exc,
        )
    except Exception as exc:  # noqa: BLE001
        logger.error("❌ Failed to send email: %s", exc)
