
## `app.py` (single-file CLI + Flask + scraper)
#!/usr/bin/env python3
"""
app.py - eCourts cause-list scraper (CLI + Flask UI)

Usage (CLI):
  python app.py --cnr <CNR> --today
  python app.py --case TYPE NUMBER YEAR --tomorrow --download-pdf
  python app.py --causelist --mode pdf --pdf-url <url>
  python app.py --serve   # start flask UI

Notes:
 - For services.ecourts.gov.in use --mode selenium (interactive) and ensure chromedriver + selenium installed
 - For district-court sites (e.g. newdelhi.dcourts.gov.in) app will try to auto-download judge PDFs
"""

import argparse
import os
import sys
import json
import datetime
import requests
import time
import zipfile
import io
import re

from bs4 import BeautifulSoup

# Optional libs (installed via requirements)
try:
    import pdfplumber
except Exception:
    pdfplumber = None

try:
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options as ChromeOptions
except Exception:
    webdriver = None

# Flask for UI
try:
    from flask import Flask, request, render_template_string, send_file
except Exception:
    Flask = None

# Directories
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
OUTPUT_DIR = os.path.join(BASE_DIR, "outputs")
DOWNLOAD_DIR = os.path.join(BASE_DIR, "downloads")
os.makedirs(OUTPUT_DIR, exist_ok=True)
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

# -------------------------
# Helper functions
# -------------------------
def save_json(obj, fname):
    path = os.path.join(OUTPUT_DIR, fname)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    return path

def zip_dir(path_dir, zip_path):
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
        for root, _, files in os.walk(path_dir):
            for fn in files:
                absf = os.path.join(root, fn)
                arcname = os.path.relpath(absf, path_dir)
                zf.write(absf, arcname)
    return zip_path

def download_file(url, outpath, session=None):
    s = session or requests.Session()
    r = s.get(url, stream=True, timeout=20)
    r.raise_for_status()
    with open(outpath, "wb") as f:
        for chunk in r.iter_content(1024 * 32):
            if chunk:
                f.write(chunk)
    return outpath

def date_iso(days_from_today=0):
    return (datetime.date.today() + datetime.timedelta(days=days_from_today)).isoformat()

# -------------------------
# PDF parsing (search for CNR or case tokens)
# -------------------------
def search_pdf_for_tokens(pdf_path, tokens):
    if pdfplumber is None:
        raise RuntimeError("pdfplumber not installed. Install via pip install pdfplumber")
    matches = []
    with pdfplumber.open(pdf_path) as pdf:
        for i, page in enumerate(pdf.pages, start=1):
            text = page.extract_text() or ""
            for token in tokens:
                if token and token in text:
                    # capture surrounding lines
                    lines = text.splitlines()
                    for li, line in enumerate(lines):
                        if token in line:
                            snippet = "\n".join(lines[max(0, li-3):li+4])
                            matches.append({
                                "page": i,
                                "line": line.strip(),
                                "context": snippet
                            })
    return matches

# -------------------------
# HTML parsing helpers
# -------------------------
def find_case_in_text(text, cnr=None, case_tuple=None):
    tokens = []
    if cnr:
        tokens.append(cnr.strip())
    if case_tuple:
        tokens.append(f"{case_tuple.get('type','')} {case_tuple.get('number','')} {case_tuple.get('year','')}".strip())
        # also include number and year separately
        if case_tuple.get('number'):
            tokens.append(str(case_tuple['number']))
        if case_tuple.get('year'):
            tokens.append(str(case_tuple['year']))
    tokens = [t for t in tokens if t]
    matches = []
    for line in text.splitlines():
        for tok in tokens:
            if tok and tok in line:
                # try find serial number in same line (heuristic)
                m = re.search(r"(?:^|\s)(\d{1,3})(?:\s|\.|\))", line)
                serial = m.group(1) if m else None
                matches.append({"token": tok, "line": line.strip(), "serial": serial})
    return matches

# -------------------------
# District court auto downloader (example: newdelhi.dcourts.gov.in)
# -------------------------
def fetch_dcourts_causelist(complex_slug, date_str):
    """
    Attempt to download judge-wise PDFs from district-court site pattern:
      https://<complex_slug>.dcourts.gov.in/cause-list-%e2%81%84-daily-board/
    This is a heuristic approach; many district court sites publish judge PDFs with links on that page.
    """
    base = f"https://{complex_slug}.dcourts.gov.in"
    start_url = base + "/cause-list-%e2%81%84-daily-board/"
    outdir = os.path.join(DOWNLOAD_DIR, "dcourts", complex_slug, date_str)
    os.makedirs(outdir, exist_ok=True)
    print(f"[dcourts] Fetching {start_url}")
    r = requests.get(start_url, timeout=15)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    links = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        text = a.get_text(" ").strip()
        if ".pdf" in href.lower() or "cause" in text.lower() or "cause" in href.lower():
            link = href if href.startswith("http") else requests.compat.urljoin(base, href)
            links.append((text, link))
    # filter by date tokens
    filtered = []
    dt2 = datetime.datetime.strptime(date_str, "%Y-%m-%d").strftime("%d-%m-%Y")
    for t, u in links:
        if date_str in u or dt2 in u or date_str in t or dt2 in t:
            filtered.append((t, u))
    if not filtered:
        filtered = [(t,u) for (t,u) in links if u.lower().endswith(".pdf")]
    downloaded = []
    for i, (t, u) in enumerate(filtered):
        fn = os.path.basename(u.split("?")[0]) or f"causelist_{i}.pdf"
        outpath = os.path.join(outdir, fn)
        try:
            download_file(u, outpath)
            downloaded.append(outpath)
        except Exception as e:
            print("Failed", u, e)
    return outdir, downloaded

# -------------------------
# Interactive Selenium capture for eCourts central
# -------------------------
def interactive_ecourts_capture(date_str):
    """
    Opens eCourts cause-list page in a Chrome browser for interactive selection/CAPTCHA solving.
    After user processes the page and returns to terminal, capture page HTML and extract PDF links.
    """
    if webdriver is None:
        raise RuntimeError("Selenium not available. Install selenium and chromedriver in PATH.")
    opts = ChromeOptions()
    # interactive mode - do NOT use headless because captcha must be solved
    # opts.add_argument("--headless") 
    driver = webdriver.Chrome(options=opts)
    target = "https://services.ecourts.gov.in/ecourtindia_v6/?p=cause_list/"
    driver.get(target)
    print("[selenium] Opened browser. Please interact with eCourts page (select State/District/Court), set the date to", date_str)
    print("After the cause list is rendered and clickable PDF links appear, return to this terminal and press Enter.")
    input("Press Enter once the cause list is visible in the browser...")
    html = driver.page_source
    # find pdf links
    soup = BeautifulSoup(html, "html.parser")
    pdfs = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if href.lower().endswith(".pdf"):
            if href.startswith("http"):
                pdfs.append(href)
            else:
                pdfs.append(requests.compat.urljoin(target, href))
    driver.quit()
    outdir = os.path.join(DOWNLOAD_DIR, "ecourts", "interactive", date_str)
    os.makedirs(outdir, exist_ok=True)
    downloaded = []
    for u in pdfs:
        fn = os.path.basename(u.split("?")[0])
        outpath = os.path.join(outdir, fn)
        try:
            download_file(u, outpath)
            downloaded.append(outpath)
        except Exception as e:
            print("Download error:", e)
    return outdir, downloaded

# -------------------------
# Main "check listing" logic (CLI)
# -------------------------
def check_listing(cnr=None, case_tuple=None, days=[0], mode="selenium", api_base=None, pdf_url=None, download_pdf=False):
    results = {"checked_dates": [], "matches": []}
    for d in days:
        date_iso_str = date_iso(d)
        results["checked_dates"].append(date_iso_str)

        if mode == "pdf":
            # pdf_url must be provided
            if not pdf_url:
                results["matches"].append({"date": date_iso_str, "error": "pdf_url missing for pdf mode"})
                continue
            try:
                # download the cause list PDF and search
                outdir = os.path.join(DOWNLOAD_DIR, "pdf_mode", date_iso_str)
                os.makedirs(outdir, exist_ok=True)
                fname = os.path.basename(pdf_url.split("?")[0]) or f"causelist_{date_iso_str}.pdf"
                outpath = os.path.join(outdir, fname)
                download_file(pdf_url, outpath)
                tokens = []
                if cnr:
                    tokens.append(cnr)
                if case_tuple:
                    tokens.append(f"{case_tuple.get('type')} {case_tuple.get('number')} {case_tuple.get('year')}")
                matches_in_pdf = []
                if tokens:
                    matches_in_pdf = search_pdf_for_tokens(outpath, tokens)
                results["matches"].append({"date": date_iso_str, "pdf": outpath, "pdf_matches": matches_in_pdf})
            except Exception as e:
                results["matches"].append({"date": date_iso_str, "error": str(e)})
        elif mode == "dcourts":
            # requires complex slug
            # we expect pdfs under district site
            # caller should supply pdf_url as "complex_slug" here
            complex_slug = pdf_url  # re-using parameter slot
            if not complex_slug:
                results["matches"].append({"date": date_iso_str, "error": "complex_slug missing for dcourts mode"})
                continue
            try:
                outdir, downloaded = fetch_dcourts_causelist(complex_slug, date_iso_str)
                results["matches"].append({"date": date_iso_str, "outdir": outdir, "downloaded": downloaded})
                # optionally search downloaded PDFs for tokens
                if download_pdf:
                    pdf_matches = {}
                    for p in downloaded:
                        tokens = []
                        if cnr:
                            tokens.append(cnr)
                        if case_tuple:
                            tokens.append(f"{case_tuple.get('type')} {case_tuple.get('number')} {case_tuple.get('year')}")
                        if tokens:
                            try:
                                found = search_pdf_for_tokens(p, tokens)
                                if found:
                                    pdf_matches[p] = found
                            except Exception as e:
                                pdf_matches[p] = f"error: {e}"
                    if pdf_matches:
                        results["matches"][-1]["pdf_matches"] = pdf_matches
            except Exception as e:
                results["matches"].append({"date": date_iso_str, "error": str(e)})
        elif mode == "selenium":
            try:
                outdir, downloaded = interactive_ecourts_capture(date_iso_str)
                results["matches"].append({"date": date_iso_str, "outdir": outdir, "downloaded": downloaded})
                if download_pdf and downloaded:
                    # parse for tokens
                    pdf_matches = {}
                    for p in downloaded:
                        tokens = []
                        if cnr: tokens.append(cnr)
                        if case_tuple: tokens.append(f"{case_tuple.get('type')} {case_tuple.get('number')} {case_tuple.get('year')}")
                        if tokens:
                            try:
                                found = search_pdf_for_tokens(p, tokens)
                                if found:
                                    pdf_matches[p] = found
                            except Exception as e:
                                pdf_matches[p] = f"error: {e}"
                    if pdf_matches:
                        results["matches"][-1]["pdf_matches"] = pdf_matches
            except Exception as e:
                results["matches"].append({"date": date_iso_str, "error": str(e)})
        else:
            results["matches"].append({"date": date_iso_str, "error": f"Unknown mode: {mode}"})

    # save summary to outputs
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    outname = f"result_{ts}.json"
    path = save_json(results, outname)
    print(f"[Saved summary] {path}")
    return results

# -------------------------
# CLI handling
# -------------------------
def build_cli():
    ap = argparse.ArgumentParser(description="eCourts cause-list scraper")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--cnr", help="CNR number (full)")
    group.add_argument("--case", nargs=3, metavar=("TYPE","NUMBER","YEAR"), help="Case Type, Number, Year")
    ap.add_argument("--today", action="store_true", help="Check today")
    ap.add_argument("--tomorrow", action="store_true", help="Check tomorrow")
    ap.add_argument("--causelist", action="store_true", help="Download entire cause list for provided date (mode-specific)")
    ap.add_argument("--mode", choices=["selenium","dcourts","pdf"], default="selenium", help="Fetch mode")
    ap.add_argument("--pdf-url", help="Cause-list PDF URL (for --mode pdf) or complex_slug for dcourts")
    ap.add_argument("--download-pdf", action="store_true", help="If PDFs found, download them and search for tokens")
    ap.add_argument("--serve", action="store_true", help="Run Flask UI (web mode)")
    ap.add_argument("--interactive", action="store_true", help="For Selenium mode: interactive (opens browser for manual steps)")
    return ap

# -------------------------
# Flask UI
# -------------------------
INDEX_HTML = """
<!doctype html>
<html>
<head><meta charset="utf-8"><title>eCourts Cause-list Downloader</title>
<style>body{font-family:Arial;margin:30px} label{display:block;margin-top:10px}</style>
</head>
<body>
<h2>eCourts Cause-list Downloader</h2>
<form method="post" action="/download">
  <label>Site:
    <select name="site">
      <option value="dcourts">District courts (example: newdelhi.dcourts.gov.in)</option>
      <option value="ecourts">eCourts central (services.ecourts.gov.in)</option>
    </select>
  </label>
  <label>Date:
    <input type="date" name="date" value="{{today}}" required>
  </label>
  <label>Complex slug (for district courts) e.g. "newdelhi":
    <input type="text" name="complex" placeholder="newdelhi">
  </label>
  <label>Use Selenium interactive mode (for eCourts):
    <input type="checkbox" name="selenium" value="1">
  </label>
  <button type="submit">Download PDFs</button>
</form>
{% if result %}
  <h3>Result</h3>
  <p>{{ result }}</p>
  {% if zip_url %}
    <a href="{{ zip_url }}">Download ZIP of PDFs</a>
  {% endif %}
{% endif %}
</body></html>
"""

def run_flask():
    if Flask is None:
        print("Flask not installed. Install via pip install flask")
        return
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "change-me"

    @app.route("/", methods=["GET"])
    def index():
        return render_template_string(INDEX_HTML, today=datetime.date.today().isoformat(), result=None)

    @app.route("/download", methods=["POST"])
    def download():
        site = request.form.get("site")
        date_str = request.form.get("date")
        complex_slug = request.form.get("complex", "").strip() or "newdelhi"
        selenium_mode = bool(request.form.get("selenium"))
        try:
            if site == "dcourts":
                outdir, files = fetch_dcourts_causelist(complex_slug, date_str)
            else:
                if not selenium_mode:
                    return render_template_string(INDEX_HTML, today=datetime.date.today().isoformat(), result="For eCourts choose Selenium interactive mode")
                outdir, files = interactive_ecourts_capture(date_str)
            if not files:
                return render_template_string(INDEX_HTML, today=datetime.date.today().isoformat(), result="No PDFs found or downloaded")
            # zip
            zipname = f"causelist_{site}_{complex_slug}_{date_str}.zip"
            zippath = os.path.join(DOWNLOAD_DIR, zipname)
            zip_dir(outdir, zippath)
            zip_url = f"/download-zip/{zipname}"
            return render_template_string(INDEX_HTML, today=datetime.date.today().isoformat(), result=f"Downloaded {len(files)} PDFs to {outdir}", zip_url=zip_url)
        except Exception as e:
            return render_template_string(INDEX_HTML, today=datetime.date.today().isoformat(), result=f"Error: {e}")

    @app.route("/download-zip/<name>")
    def download_zip(name):
        path = os.path.join(DOWNLOAD_DIR, name)
        if not os.path.exists(path):
            return "Not found", 404
        return send_file(path, as_attachment=True, download_name=name)

    app.run(debug=True, host="0.0.0.0", port=5000)

# -------------------------
# Entry point
# -------------------------
def main():
    ap = build_cli()
    args = ap.parse_args()

    # Run Flask UI
    if args.serve:
        run_flask()
        return

    # Build days list
    days = []
    if args.today:
        days.append(0)
    if args.tomorrow:
        days.append(1)
    if not days:
        # default to today
        days = [0]

    cnr = args.cnr
    case_tuple = None
    if args.case:
        case_tuple = {"type": args.case[0], "number": args.case[1], "year": args.case[2]}

    mode = args.mode

    # For dcourts mode we repurpose pdf_url argument to be 'complex_slug'
    pdf_url_or_complex = args.pdf_url

    print("Running with:", {"cnr":cnr, "case":case_tuple, "days":days, "mode":mode, "pdf_url_or_complex":pdf_url_or_complex})
    res = check_listing(cnr=cnr, case_tuple=case_tuple, days=days, mode=mode, pdf_url=pdf_url_or_complex, download_pdf=args.download_pdf)
    # Pretty print summary
    print(json.dumps(res, indent=2, ensure_ascii=False))

if __name__ == "__main__":
    main()
