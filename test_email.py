"""
test_email.py – Standalone SMTP debug script.
Run with: python test_email.py
"""
import smtplib
import ssl
import os
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from dotenv import load_dotenv

load_dotenv()

_from = os.environ.get("SENDER_EMAIL", "").strip()
_pass = "".join(c for c in os.environ.get("SMTP_PASSWORD", "") if c.isalnum())
_to   = os.environ.get("RECEIVER_EMAIL", "").strip()

print("=" * 50)
print("  AthenaStudio — SMTP Debug Test")
print("=" * 50)
print(f"  SENDER_EMAIL  : {_from}")
print(f"  RECEIVER_EMAIL: {_to}")
print(f"  SMTP_PASSWORD : {'*' * len(_pass)} ({len(_pass)} chars)")
print()

if not _from or not _pass or not _to:
    print("❌ Missing env variables. Check your .env file.")
    exit(1)

if len(_pass) != 16:
    print(f"⚠️  App Password should be 16 chars, got {len(_pass)}.")
    print("   Go to: myaccount.google.com → Security → App Passwords")
    print("   Generate one for 'Mail' and update SMTP_PASSWORD in .env")
    print()

# Build a minimal HTML test email
msg = MIMEMultipart("alternative")
msg["From"]    = _from
msg["To"]      = _to
msg["Subject"] = "[AthenaStudio] SMTP Connection Test"
msg.attach(MIMEText(
    "<h2 style='color:#1a73e8'>✅ SMTP Test Passed</h2>"
    "<p>Game Asset Pipeline email notifications are working correctly.</p>",
    "html", "utf-8",
))

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode    = ssl.CERT_NONE

print("Connecting to smtp.gmail.com:465 …")
try:
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ctx) as server:
        print("  ✅ Connected")
        server.login(_from, _pass)
        print("  ✅ Login successful")
        server.sendmail(_from, _to, msg.as_string())
        print(f"  ✅ Test email sent → {_to}")
        print()
        print("Check your inbox (and Spam folder) at:", _to)

except smtplib.SMTPAuthenticationError as e:
    print(f"  ❌ AUTH FAILED: {e}")
    print()
    print("  HOW TO FIX:")
    print("  1. Go to myaccount.google.com → Security")
    print("  2. Enable 2-Step Verification (required)")
    print("  3. Search for 'App Passwords' and create one for 'Mail'")
    print("  4. Copy the 16-char password into SMTP_PASSWORD in .env")

except smtplib.SMTPConnectError as e:
    print(f"  ❌ CONNECT FAILED: {e}")
    print("  Check your internet connection or firewall.")

except Exception as e:
    print(f"  ❌ ERROR ({type(e).__name__}): {e}")
