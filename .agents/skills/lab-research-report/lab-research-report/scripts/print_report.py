"""Print a local, self-contained HTML report using a Chromium-family browser."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def find_browser():
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge"):
        match = shutil.which(name)
        if match:
            return Path(match)
    candidates = [
        Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
    ]
    for key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        if root := os.environ.get(key):
            candidates.extend([
                Path(root, "Google/Chrome/Application/chrome.exe"),
                Path(root, "Microsoft/Edge/Application/msedge.exe"),
            ])
    return next((path for path in candidates if path.is_file()), None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("html", type=Path)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--browser", type=Path, help="Chrome, Edge or Chromium executable")
    args = parser.parse_args()
    source, target = args.html.resolve(), args.pdf.resolve()
    if not source.is_file() or source.suffix.lower() not in {".htm", ".html"}:
        parser.error("A local HTML input file is required.")
    if target.suffix.lower() != ".pdf":
        parser.error("The output must be a .pdf file.")
    browser = args.browser or find_browser()
    if browser is None or not browser.is_file():
        parser.error("Install Chrome/Edge/Chromium or pass --browser PATH.")
    target.parent.mkdir(parents=True, exist_ok=True)
    # Stage on the destination volume so a failed print cannot replace a good PDF.
    with tempfile.TemporaryDirectory(dir=target.parent, ignore_cleanup_errors=True) as temp:
        staging = Path(temp)
        pdf = staging / "report.pdf"
        command = [
            str(browser), "--headless", "--disable-extensions", "--no-first-run",
            "--no-default-browser-check", "--disable-background-networking",
            "--no-pdf-header-footer", f"--user-data-dir={staging / 'profile'}",
            f"--print-to-pdf={pdf}", source.as_uri(),
        ]
        try:
            run = subprocess.run(command, capture_output=True, timeout=90)
        except (OSError, subprocess.TimeoutExpired) as exc:
            parser.exit(1, f"Could not run print command: {exc}\n")
        if run.returncode or not pdf.is_file():
            parser.exit(1, f"PDF print failed. {run.stderr.decode(errors='replace')[-900:]}\n")
        with pdf.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                parser.exit(1, "Browser produced an invalid PDF.\n")
        pdf.replace(target)
    print(target)


if __name__ == "__main__":
    main()
