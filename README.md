# Game Asset Pipeline — AthenaStudio Engineer Assignment

---

## Assignment 1: Automation Task

Design and implement an automation workflow that reads game asset tasks from a Google Sheet, generates outputs via AI models, stores them in Google Drive, and reports results via email and Slack.

### Workflow

```
Google Sheet (Pending rows)
        |
   Read tasks
        |
   Generate image (gpt-image-1) + optional audio (TTS)
        |
   Upload to Google Drive  →  Update sheet row to Done
        |
   Log to SQLite  →  Email report + Slack notification
```

### What it does

- Reads all `Pending` rows from a Google Sheet (asset name, type, style, description, reference image URL)
- Generates a 1024×1024 PNG per task using `gpt-image-1`
- Generates optional MP3 audio narration using OpenAI TTS when flagged
- Uploads both files to a Google Drive folder and writes the link back to the sheet
- Logs each task's result (status, duration, error message) to a SQLite database
- After each run: generates a pie-chart summary, sends an HTML email, and posts a Slack Block Kit message

### Project Structure

```
00_Identify/reader.py           Google Sheets read/write
01_Intake/drive_reader.py       Drive folder scanning
06_Analyze/analytics.py         SQLite logging + chart generation
08_Features/generator.py        gpt-image-1 image + TTS audio generation
09_Detailed_Design/storage.py   Google Drive upload
main.py                         Pipeline orchestrator
```

### Setup

```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
```

`.env` file required at project root:

```
OPENAI_API_KEY=
SPREADSHEET_ID=
Drive_Folder_ID=
Ref_Images_Folder_ID=
EMAIL_SENDER=
EMAIL_RECEIVER=
EMAIL_APP_PASSWORD=
SLACK_WEBHOOK_URL=
```

Place `credential.json` (service account, Sheets Editor) and `client_secret.json` (OAuth 2.0, Drive API) at the project root. On first run a browser opens for OAuth consent; `token.json` is saved and reused.

### Running

```bash
python main.py
```

---

## Assignment 2: AI Prompt Engineering

Design and implement prompts to generate high-quality game UI assets that match provided reference images, using GPT-4o Vision and `gpt-image-1`.

### Approach

A **vision-direct** single-call architecture: GPT-4o receives the reference image and asset metadata simultaneously and writes the generation prompt while looking at the actual pixels. This avoids the information loss of a two-step describe-then-prompt pipeline.

```
Reference image + asset metadata
           |
      GPT-4o Vision
  (writes generation prompt)
           |
      gpt-image-1
    (generates PNG)
```

### Prompt Output Format

GPT-4o is instructed to always produce this exact structure:

```
Generate a: [shape, colours with HEX codes, surface finish, element placement]
Specific Style: [game genre and rendering style]

Isolated on pure white background (#FFFFFF), centred with 15% padding,
no drop shadow, no cast shadow, no floor reflection, no app-icon frame,
no metallic bezel, no 3D extrusion, AAA mobile game quality.
```

### System Prompt Rules

| Rule | Purpose |
|---|---|
| RULE 1 — Background | Pure white #FFFFFF; no gradients or scenes |
| RULE 2 — Transparent-as-black | PNG alpha renders as black via URL — treat as transparent |
| RULE 3 — Lighting | Flat/top-down; no cast shadows or floor reflections |
| RULE 4 — Composition | Centred, 15% padding minimum |
| RULE 5 — Art style | Visual reference overrides metadata style field |
| RULE 6 — No containers | No rounded-rect frames, bezels, iOS button wrappers |
| RULE 7 — Exact text | All text quoted exactly with HEX fill, outline, glow |
| RULE 8 — Element completeness | All coins, balls, symbols, particles must appear |

### Iteration Summary (13 iterations)

| # | Change | Defect fixed |
|---|---|---|
| 1–2 | Baseline intake prompt | Style/description confusion, enum mismatch |
| 3–4 | Generation: style prefix + constraint suffix | Background inconsistency, wrong angles |
| 5–6 | Intake v3: 7-section DNA extraction | Wrong text, missing coins, black background, icon container |
| 7 | Vision-direct single-call architecture | Info loss in two-step pipeline |
| 8 | Safe-content framing + suffix | `content_policy_violation` on gambling assets |
| 9 | Transparent-as-black detection | Black backgrounds on transparent PNG assets |
| 10 | RULE 6 absolute + forbidden-word list | iOS metallic bezel hallucination |
| 11 | Flat-2D override (RULE 5) | Wrong 3D render from incorrect metadata |
| 12 | DALL-E 3 → gpt-image-1 | Persistent negative-prompt non-compliance |
| 13 | `Generate a / Specific Style` format | Inconsistent output from unstructured prompts |

### Testing Method

Each iteration: reset rows to `Pending` → re-run pipeline → inspect INFO-level prompt logs → visually compare output vs reference across 5 axes (background, colour, shape, elements, style) → apply one targeted fix → repeat.

---

## Combined System

Both assignments are integrated into a single end-to-end automated pipeline:

```
Designer uploads reference image to Drive
                |
        task0_intake.py
   GPT-4o Vision extracts visual DNA
   → appends Pending row to Google Sheet
                |
            main.py
   Reads Pending rows from sheet
                |
        processor.py  (Assignment 2)
   GPT-4o Vision writes generation prompt
   from reference image (vision-direct)
                |
        generator.py  (Assignment 1)
   gpt-image-1 generates PNG
   TTS generates MP3 (if flagged)
                |
        storage.py
   Uploads to Google Drive
   Updates sheet row → Done
                |
        analytics.py
   Logs to SQLite → pie chart
   Email report → Slack notification
```

One command runs the full pipeline from intake to delivery:

```bash
python task0_intake.py --run-pipeline
```

---

## Requirements

- Python 3.11
- OpenAI API — models: `gpt-4o`, `gpt-image-1`, `tts-1`
- Google Sheets API v4 + Google Drive API v3
- See `requirements.txt` for full package list
