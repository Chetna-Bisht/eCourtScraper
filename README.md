# eCourts Cause-list Scraper (Intern Task)

Goal: fetch court listings and cause-lists in real time and download judge-wise PDFs.

## Features
- CLI: input `--cnr` or `--case TYPE NUMBER YEAR`
- Check if case is listed **today** or **tomorrow**
- If listed, show serial number and court name (heuristic extraction)
- Optionally download case PDF (if available in cause-list)
- Download entire cause list for a date (all judges) and package as ZIP
- Flask UI: interactive web UI for real-time inputs (state/district/court/date)
- Interactive Selenium mode for `services.ecourts.gov.in` (CAPTCHA requires manual solve)
- PDF parsing via `pdfplumber` to search for CNR inside PDFs

## Limitations & Notes
- `services.ecourts.gov.in` uses JS/CAPTCHA. The app uses interactive Selenium mode which opens a browser for the user to select state/district/court and solve CAPTCHA manually. This is intentional and ethical — do **not** attempt to bypass CAPTCHAs programmatically.
- Different district court websites have different layouts. The app contains a working parser for a sample pattern (`<complex>.dcourts.gov.in`), and a generic HTML/PDF search pipeline to adapt further.
- Always respect terms of use of the websites.

## Setup
```bash
git clone <your-repo-url>
cd ecourts_scraper
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
