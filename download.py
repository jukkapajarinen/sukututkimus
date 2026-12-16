#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["img2pdf"]
# ///
"""Download books from the National Archives (astia.narc.fi) into books/<series>/<book>.pdf.

  ./download.py                  every book whose PDF is missing
  ./download.py 1298418760 ...   these books (a PDF already there is kept)

The pages come from books/sources/<book>.sh: one image address per page. They are saved first in
.download/<book>/ and joined into the PDF when all are there, so Ctrl-C is safe: the next run
continues from the pages it already has.
"""
import re, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import img2pdf

ROOT = Path(__file__).resolve().parent
SOURCES = ROOT / "books" / "sources"
CACHE = ROOT / ".download"      # pages of unfinished books (not in git)
PARALLEL = 4                    # pages fetched at a time; the archive is a public service, be gentle
TRIES = 5


def read_source(sh):
    """(series, [(page number, url), ...]) from a books/sources/<book>.sh"""
    text = sh.read_text()
    series = re.search(r"^# Series:\s*(.+)$", text, re.M)[1].strip()
    pages = [(int(n), url) for n, url in re.findall(r"^curl -o '(\d+)\.jpg' '([^']+)'", text, re.M)]
    return series, sorted(pages)


def fetch(url, dest):
    """Save one page image, retrying with a growing pause; the archive answers errors with HTML, not an image."""
    for attempt in range(1, TRIES + 1):
        try:
            with urllib.request.urlopen(url, timeout=120) as r:
                data = r.read()
            if not data.startswith(b"\xff\xd8"):
                raise ValueError("not a JPEG")
            tmp = dest.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(dest)
            return
        except Exception as e:
            if attempt == TRIES:
                raise RuntimeError(f"{dest.name}: {e}")
            time.sleep(5 * attempt)


def download(book):
    sh = SOURCES / f"{book}.sh"
    if not sh.exists():
        print(f"{book}: no {sh.relative_to(ROOT)}")
        return False
    series, pages = read_source(sh)
    pdf = ROOT / "books" / series / f"{book}.pdf"
    if pdf.exists():
        print(f"{book}: {pdf.relative_to(ROOT)} already there")
        return True
    folder = CACHE / book
    folder.mkdir(parents=True, exist_ok=True)
    files = [folder / f"{n:04d}.jpg" for n, _ in pages]
    todo = [(url, f) for (_, url), f in zip(pages, files) if not f.exists()]
    print(f"{book}: {len(pages)} pages, {len(todo)} to fetch", flush=True)
    done = len(pages) - len(todo)
    with ThreadPoolExecutor(PARALLEL) as pool:
        for _ in pool.map(lambda job: fetch(*job), todo):
            done += 1
            print(f"\r  {done}/{len(pages)}", end="", flush=True)
    print()
    pdf.parent.mkdir(parents=True, exist_ok=True)
    tmp = pdf.with_suffix(".pdf.tmp")
    with open(tmp, "wb") as out:
        img2pdf.convert([str(f) for f in files], outputstream=out)
    tmp.replace(pdf)
    for f in files:
        f.unlink()
    folder.rmdir()
    print(f"  -> {pdf.relative_to(ROOT)} ({pdf.stat().st_size / 1e6:.0f} MB)")
    return True


def main():
    books = sys.argv[1:] or sorted(sh.stem for sh in SOURCES.glob("*.sh")
                                   if not (ROOT / "books" / read_source(sh)[0] / f"{sh.stem}.pdf").exists())
    if not books:
        print("every book is already downloaded")
    failed = []
    for book in books:
        try:
            if not download(book):
                failed.append(book)
        except KeyboardInterrupt:
            print("\nstopped; the pages fetched so far are kept in .download/")
            sys.exit(1)
        except Exception as e:
            print(f"\n{book}: failed: {e}")
            failed.append(book)
    if failed:
        sys.exit("not downloaded: " + " ".join(failed))


if __name__ == "__main__":
    main()
