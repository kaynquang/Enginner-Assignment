# Game Asset Pipeline — AthenaStudio Engineer Assignment

## Assignment 1: Automation Task

### Overview

A Python-based automation pipeline that reads task rows from a Google Sheet, generates game assets (image and optional audio) via OpenAI APIs, uploads results to Google Drive, and delivers run reports via email and Slack.

### Workflow

1. **Intake** — `task0_intake.py` scans a Drive folder for reference images, runs GPT-4o Vision to extract visual DNA (colours, shapes, text, transparency), and appends a `Pending` row to the Google Sheet.
2. **Generation** — `main.py` reads all `Pending` rows concurrently, calls `gpt-image-1` to generate a 1024×1024 PNG and optionally OpenAI TTS for MP3 audio.
3. **Storage** — generated files are uploaded to a designated Google Drive folder; the row status is updated to `Done` with the Drive link.
4. **Logging** — every task result (status, duration, error) is written to `pipeline_logs.db` (SQLite).
5. **Reporting** — after each run, a pie-chart PNG is generated, an HTML summary email is dispatched, and a Slack Block Kit message is posted.

Both steps can be combined:

```bash
python task0_intake.py --run-pipeline
```

### Project Structure

```
00_Identify/      reader.py         — Google Sheets read/write
02_Vision/        extractor.py      — GPT-4o Vision DNA extraction
05_Research/      processor.py      — DALL-E prompt generation (vision-direct)
08_Features/      generator.py      — gpt-image-1 + TTS generation
09_Detailed_Design/storage.py       — Google Drive upload
main.py                             — pipeline orchestrator
task0_intake.py                     — intake entry point
requirements.txt                    — Python dependencies
```

### Setup

```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
```

Create a `.env` file at the project root:

```
OPENAI_API_KEY=...
SPREADSHEET_ID=...
Drive_Folder_ID=...
Ref_Images_Folder_ID=...
EMAIL_SENDER=...
EMAIL_RECEIVER=...
EMAIL_APP_PASSWORD=...
SLACK_WEBHOOK_URL=...
```

Place `credential.json` (service account, Sheets Editor scope) and `client_secret.json` (OAuth 2.0 desktop client, Drive API) at the project root.

On the first run, a browser window opens for OAuth consent. The resulting `token.json` is reused on subsequent runs.

### Running

```bash
# Intake only
python task0_intake.py

# Generation pipeline only
python main.py

# Intake + pipeline in one command
python task0_intake.py --run-pipeline
```

---

## Assignment 2: AI Prompt Engineering

### Objective

Generate production-ready game UI assets that closely match provided reference images, using GPT-4o Vision and `gpt-image-1`.

### Architecture

The pipeline uses a **vision-direct** approach: GPT-4o receives the reference image and asset metadata in a single call and writes the generation prompt while looking at the reference pixels directly. This eliminates the information loss of a two-step describe-then-prompt pipeline.

```
Reference image + asset brief
        |
   GPT-4o Vision
  (writes generation prompt)
        |
   gpt-image-1
  (generates PNG)
```

### Prompt Format

GPT-4o is instructed to output prompts in this structure:

```
Generate a: [shape, colours with HEX codes, surface finish, element placement]
Specific Style: [game genre and rendering style]

Isolated on pure white background (#FFFFFF), centred with 15% padding,
no drop shadow, no cast shadow, no floor reflection, no app-icon frame,
no metallic bezel, no 3D extrusion, AAA mobile game quality.
```

### Key Rules in the System Prompt

| Rule | Purpose |
|---|---|
| RULE 1 — Background | Pure white #FFFFFF; no gradients or scenes |
| RULE 2 — Transparent-as-black | PNG alpha areas render black via URL — treat as transparent |
| RULE 3 — Lighting | Flat/top-down lighting; no cast shadows or reflections |
| RULE 4 — Composition | Centred, 15% padding, no cropping |
| RULE 5 — Art style | Flat 2D visual overrides metadata style field |
| RULE 6 — No containers | No rounded-rect frames, bezels, or iOS button wrappers |
| RULE 7 — Exact text | All text quoted exactly with HEX fill, outline, and glow |
| RULE 8 — Element completeness | All coins, balls, symbols, particles must appear |

### Prompt Engineering Iterations

13 iterations were documented, covering:

- Baseline intake and generation prompt structure (iter 1–4)
- Visual gap analysis: wrong text, missing elements, incorrect background (iter 5–6)
- Vision-direct architecture replacing two-step pipeline (iter 7)
- Content policy violation fixes for gambling-adjacent language (iter 8)
- Transparent-as-black PNG background detection (iter 9)
- iOS app-icon container suppression (iter 10)
- Flat-2D style metadata override (iter 11)
- Model upgrade from DALL-E 3 to gpt-image-1 (iter 12)
- "Generate a / Specific Style" two-line prompt format (iter 13)

Full rationale, testing methodology, and per-iteration outcomes are documented in `report.pdf`.

### Testing Method

Each iteration followed a 4-step cycle:
1. Reset target rows to `Pending` and re-run `main.py`
2. Inspect structured logs for API errors and the actual prompt text (logged at INFO level)
3. Visually compare generated output against the reference across 5 axes: background, colour palette, shape/composition, element completeness, style consistency
4. Apply one targeted change and repeat

---

## Dependencies

- Python 3.11
- OpenAI API (`gpt-4o`, `gpt-image-1`, `tts-1`)
- Google Sheets API v4
- Google Drive API v3
- See `requirements.txt` for full package list
