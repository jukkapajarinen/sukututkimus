#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.*"
# dependencies = ["torch==2.7.1", "torchvision==0.22.1", "rfdetr==1.5.2", "transformers==4.57.6",
#                 "huggingface-hub==0.36.2", "opencv-python-headless", "numpy"]
# [tool.uv.sources]
# torch = { index = "cu126" }
# torchvision = { index = "cu126" }
# [[tool.uv.index]]
# name = "cu126"
# url = "https://download.pytorch.org/whl/cu126"
# explicit = true
# ///
"""Local handwriting OCR for books/. Nothing leaves this computer. Run it again = one more pass.

  ./ocr.py                      next pass over all books
  ./ocr.py 1298456595           next pass over one book
  ./ocr.py 1298456595 60-70     next pass over some pages
  ./ocr.py report [book]        scores, no OCR

Ctrl-C is safe: finished pages are kept, and the next run continues where this one stopped.
"""
import difflib, fcntl, glob, json, math, os, random, re, signal, subprocess, sys, time, traceback
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "ocr-data"        # every reading of every line (not in git)
CHUNK = 8                       # pages handled together, between model swaps
SURE = 0.97                     # lines at least this sure are not re-read
DOUBT = 0.75                    # lines below this are marked [?] in the text
LM_WEIGHT = 0.2                 # how much learned spelling counts against what is seen
BEAMS = 4
MODELS = {"det": ("rfdetr_textline_textregion_detection_model", "1d24474069772232c2f99bbbe80c7eb9a6214e06"),
          "cls": ("cyrillic-latin-textline-classifier", "645209f4136f074b6478acc21be594d46f282ea2"),
          "cyr": ("cyrillic-large-handwritten", "e2f188dd4269b51fd3b4f0dfaccd0d2e39fd103f"),
          "lat": ("multicentury-htr-model", "fe70dcf30a5856279c616b60271bc9c22d4d2ed6")}

# ---------------------------------------------------------------- files

def say(msg):
    print(time.strftime("%H:%M:%S ") + msg, flush=True)

def dur(sec):
    sec = int(sec)
    return f"{sec // 3600}h{sec // 60 % 60:02d}m" if sec >= 3600 else f"{sec // 60}m{sec % 60:02d}s"

SCRIPT = {"cyr": "Cyrillic", "lat": "Latin"}

def books():
    return {Path(p).stem: Path(p) for p in sorted(glob.glob(str(ROOT / "books/*/*.pdf")))}

def page_count(pdf):
    out = subprocess.run(["pdfinfo", pdf], capture_output=True, text=True, check=True).stdout
    return int(re.search(r"^Pages:\s+(\d+)", out, re.M)[1])

def page_file(book, n):
    return DATA / book / f"{n:04d}.json"

def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)

def load_pages(book):
    return {int(f.stem): json.loads(f.read_text()) for f in sorted((DATA / book).glob("*.json"))}

def out_path(pdf, suffix):
    return ROOT / "transcriptions" / pdf.parent.name / pdf.stem / (pdf.stem + suffix)

def corrections(pdf):
    """{page: {wrong: right}} from <book>.corrections.tsv, columns: page, text as printed, right text."""
    fixes = {}
    f = out_path(pdf, ".corrections.tsv")
    for i, row in enumerate(f.read_text().splitlines() if f.exists() else [], 1):
        if not row.strip() or row.startswith("#"):
            continue
        cols = [c.strip() for c in row.split("\t")]
        if len(cols) != 3 or not cols[0].isdigit():
            sys.exit(f"{f.name} line {i}: need page <TAB> text as printed <TAB> right text")
        fixes.setdefault(int(cols[0]), {})[cols[1].removesuffix("[?]").strip()] = cols[2]
    return fixes

def reading(line, upto, fixes):
    """(text, confidence) of a line as of pass `upto`; a person's correction always wins."""
    for old in line["hist"]:
        if old[0] in fixes:
            return fixes[old[0]], 1.0
    return line["hist"][min(upto, len(line["hist"])) - 1]

# ---------------------------------------------------------------- score against digihakemisto (never shown to the reader)

TR = dict(zip("абвгдезийклмнопрстуфхыэ", "abvgdeziiklmnoprstufhye")) | {
    "ё": "e", "ж": "z", "ц": "ts", "ч": "ts", "ш": "s", "щ": "s", "ю": "ju", "я": "ja", "ѣ": "e", "і": "i",
    "ѳ": "f", "ъ": "", "ь": ""}

def norm(w):
    w = "".join(TR.get(c, c) for c in w.lower())
    # letters the Russian and Finnish spellings of one name mix up
    w = w.translate(str.maketrans("äåöwyjšgdbx", "aaoviishtph"))
    w = re.sub(r"(.)\1", r"\1", re.sub(r"[^a-z]", "", w))
    return re.sub(r"(nen|ne|sen|selt?l?[ae]|sest?a|sta|ista|n)$", "", w) if len(w) > 6 else w    # case endings

def answer_key(pdf):
    f = out_path(pdf, "").parent / "digihakemisto.json"
    pages = json.loads(f.read_text())["pages"] if f.exists() else {}
    skip = {"sivunumero", "lahde", "sarakeselitykset", "sisallysluettelo"}
    key = {int(n): {w for w in map(norm, re.findall(r"[A-ZÅÄÖ][a-zåäö]{4,}", p.get("text", ""))) if len(w) > 3} - {norm(x) for x in skip}
           for n, p in pages.items()}
    return {n: names for n, names in key.items() if names}

def score(pdf, pages, upto):
    """(found, total) indexed names that appear, give or take a letter, in the page's text."""
    key, fixes, found, total = answer_key(pdf), corrections(pdf), 0, 0
    for n, page in pages.items():
        names = key.get(n, set())
        total += len(names)
        if names:
            rows = [list(map(norm, reading(l, upto, fixes.get(n, {}))[0].split())) for l in page["lines"] if l["hist"]]
            words = {w for r in rows for w in r}
            raw = [reading(l, upto, fixes.get(n, {}))[0].split() for l in page["lines"] if l["hist"]]
            words |= {norm(a[-1] + b[0]) for i, a in enumerate(raw) for b in raw[i + 1:i + 4] if a and b}   # split names
            found += sum(bool(difflib.get_close_matches(w, words, 1, 0.82)) for w in names)
    return found, total

def write_index():
    """transcriptions/index.json: the books, from each book's digihakemisto.json, one book per line."""
    rows = []
    for f in sorted((ROOT / "transcriptions").glob("*/*/digihakemisto.json")):
        head = json.loads(f.read_text())
        if "Directory" in head and "BookID" in head:
            rows.append({k: head.get(k) for k in ("Directory", "BookID", "PageCount")})
    write(ROOT / "transcriptions" / "index.json",
          "[\n" + ",\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n]\n")
    (ROOT / "transcriptions" / "index.txt").unlink(missing_ok=True)

def pass_lines(pages, k, fixes):
    """{page: lines} of pass k: a line is its cells left to right, a cell [text, confidence, x, y, w, h], the box the
    line's bounding box on the page image (pixels at 300 dpi, as Astia's image). A reading of several lines is split."""
    out = {}
    for n, page in pages.items():
        lines, row = [], None
        for l in page["lines"]:
            t, conf = reading(l, k, fixes.get(n, {}))
            if not t.strip():
                continue
            xs, ys = [p[0] for p in l["poly"]], [p[1] for p in l["poly"]]
            box = [min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)]
            for i, part in enumerate(t.replace("\t", " ").split("\n")):
                cell = [part, round(conf, 3), *box]
                if i == 0 and row is not None and l["row"] == row:
                    lines[-1].append(cell)
                else:
                    lines.append([cell])
            row = l["row"]
        out[n] = lines
    return out

def pass_json(head, lines):
    """The pass as JSON: one text line of the page per line of the file, so that a new pass shows as a readable diff"""
    dump = lambda x: json.dumps(x, ensure_ascii=False, separators=(",", ":"))
    pages = ",\n".join(f"{dump(str(n))}:[" + ",".join("\n" + dump(l) for l in ls) + ("\n]" if ls else "]") for n, ls in lines.items())
    return "{\n" + "".join(f"{dump(k)}:{dump(v)},\n" for k, v in head.items()) + '"pages":{\n' + pages + "\n}}\n"

def publish(pdf):
    """Write each pass to ocr-pass-<k>.json and mark the latest pass that does not score clearly worse."""
    pages, fixes = load_pages(pdf.stem), corrections(pdf)
    if not pages:
        return
    last = max(p["passes"] for p in pages.values())
    scores = [score(pdf, pages, k) for k in range(1, last + 1)]
    top = max(f for f, _ in scores)     # a drop of a name or two is chance, more is a worse pass
    best = max(i for i in range(last) if scores[i][0] >= top - max(1, scores[i][1] // 100)) + 1
    src = ROOT / "books" / "sources" / f"{pdf.stem}.sh"
    src = re.search(r"^# Source:\s*(.+)$", src.read_text(), re.M) if src.exists() else None
    folder = out_path(pdf, "").parent
    for k in range(1, last + 1):
        head = {"Directory": pdf.parent.name, "BookID": pdf.stem, "PageCount": page_count(pdf),
                "Source": src[1].strip() if src else "astia.narc.fi (Kansallisarkisto)",
                "pass": k, "passes": last, "best": best, "pagesRead": len(pages), "doubt": DOUBT,
                "note": "Machine-read: check against the scan. pages: {page: lines}, a line its cells left to right, "
                        "a cell [text, confidence, x, y, w, h]; below doubt = uncertain; the box in pixels of the 300 dpi page image."}
        write(folder / f"ocr-pass-{k}.json", pass_json(head, pass_lines(pages, k, fixes)))
    for old in [*folder.glob("ocr-pass-*.txt")]:        # the former text and box files
        old.unlink()
    conf = [reading(l, best, fixes.get(n, {}))[1] for n, p in pages.items() for l in p["lines"]]
    for k, (f, t) in enumerate(scores, 1):
        print(f"  {pdf.stem} pass {k}: " + (f"{f}/{t} indexed names found ({f / t:.1%})" if t else "no index names to check against")
              + ("  <- best" if k == best else ""))
    if conf:
        print(f"  {len(pages)} pages, {len(conf)} lines, {sum(c < DOUBT for c in conf) / len(conf):.0%} marked uncertain")

# ---------------------------------------------------------------- what has been learned: spelling, from confident lines

class Speller:
    """Character 6-gram model. A line is always judged without its own contribution."""
    N = 6
    def __init__(self):
        self.full, self.ctx, self.kinds = Counter(), Counter(), Counter()
    def grams(self, text):
        s = "\x02" * (self.N - 1) + text + "\x03"
        for i in range(self.N - 1, len(s)):
            for k in range(self.N):
                yield s[i - k:i], s[i]
    def add(self, text, weight=1):
        for c, ch in self.grams(text):
            if not self.full[c + ch]:
                self.kinds[c] += 1
            self.full[c + ch] += weight
            self.ctx[c] += weight
    def logp(self, text, own="", own_weight=1):
        mine, mine_ctx = Counter(), Counter()
        if own:
            for c, ch in self.grams(own):
                mine[c + ch] += own_weight
                mine_ctx[c] += own_weight
        total, p = 0.0, 1 / 200
        for j, (c, ch) in enumerate(self.grams(text)):
            if j % self.N == 0:
                p = 1 / 200
            n = max(0, self.ctx.get(c, 0) - mine_ctx[c])
            kinds = self.kinds.get(c, 0)
            if n and kinds:
                p = (max(0, self.full.get(c + ch, 0) - mine[c + ch]) + kinds * p) / (n + kinds)
            if j % self.N == self.N - 1:
                total += math.log(p)
        return total

def learn(pdf, pages):
    """Spelling models for both scripts from this book, plus a sample of pages from other books."""
    sp = {"cyr": Speller(), "lat": Speller()}
    other = [f for f in glob.glob(str(DATA / "*/*.json")) if Path(f).parent.name != pdf.stem]
    random.Random(1).shuffle(other)
    batch = [(p, corrections(pdf).get(n, {})) for n, p in pages.items()]
    batch += [(json.loads(Path(f).read_text()), {}) for f in other[:150]]
    for p, fixes in batch:
        for l in p["lines"]:
            if l["hist"]:
                text, conf = reading(l, 99, fixes)
                if conf >= 0.9:
                    sp[l["s"]].add(text, 5 if text in fixes.values() else 1)
    return sp

# ---------------------------------------------------------------- eyes

class Reader:
    def __init__(self):
        global torch, cv2, np
        import cv2, numpy as np, torch
        import torchvision, warnings, logging
        warnings.filterwarnings("ignore")
        logging.disable(logging.WARNING)
        from huggingface_hub import snapshot_download
        from transformers import AutoTokenizer, VisionEncoderDecoderModel
        from transformers.models.vit.modeling_vit import ViTEmbeddings, ViTPatchEmbeddings
        from rfdetr import RFDETRSegPreview
        # the Latin model was trained on wide images; same patch as on its model card
        plain = ViTEmbeddings.forward
        ViTPatchEmbeddings.forward = lambda s, x, **k: s.projection(x).flatten(2).transpose(1, 2)
        ViTEmbeddings.forward = lambda s, *a, **k: plain(s, *a, **{**k, "interpolate_pos_encoding": True})
        self.dev = "cuda" if torch.cuda.is_available() else "cpu"
        def path(m):
            repo, rev = MODELS[m]
            try:
                return snapshot_download("Kansallisarkisto/" + repo, revision=rev, local_files_only=True)
            except Exception:
                return snapshot_download("Kansallisarkisto/" + repo, revision=rev)
        self.det = RFDETRSegPreview(pretrain_weights=path("det") + "/rfdetr_text_seg_model_202510.pth", device=self.dev)
        self.cls = torchvision.models.convnext_tiny(weights=None)
        self.cls.classifier[2] = torch.nn.Linear(self.cls.classifier[2].in_features, 2)
        self.cls.load_state_dict(torch.load(path("cls") + "/model.pt", map_location="cpu", weights_only=True)["model_state_dict"])
        self.cls.to(self.dev).eval()
        self.rec = {m: VisionEncoderDecoderModel.from_pretrained(path(m), dtype=torch.float32).eval() for m in ("cyr", "lat")}
        self.tok = {m: AutoTokenizer.from_pretrained(path(m)) for m in ("cyr", "lat")}

    def image(self, pdf, n):
        out = subprocess.run(["pdftoppm", "-r", "300", "-f", str(n), "-l", str(n), "-jpeg", pdf],
                             capture_output=True, check=True).stdout
        im = cv2.imdecode(np.frombuffer(out, np.uint8), cv2.IMREAD_COLOR)
        if im is None:
            raise ValueError(f"page {n}: cannot decode the image")
        return cv2.cvtColor(im, cv2.COLOR_BGR2RGB)

    def find_lines(self, im):
        """Text lines from 2x2 overlapping tiles; of duplicate finds the larger, uncut one is kept."""
        if self.dev == "cuda" and any(next(r.parameters()).is_cuda for r in self.rec.values()):
            for r in self.rec.values():     # the detector and a recognizer don't fit on the card together
                r.to("cpu")
            torch.cuda.empty_cache()
        H, W = im.shape[:2]
        tw, th, found = int(W / 1.8), int(H / 1.8), []
        for x0 in (0, W - tw):
            for y0 in (0, H - th):
                tile = cv2.resize(im[y0:y0 + th, x0:x0 + tw], (864, 864), interpolation=cv2.INTER_AREA)
                d = self.det.predict(tile, threshold=0.35)
                for k in range(len(d)):
                    if d.class_id[k] != 2:
                        continue
                    cs, _ = cv2.findContours(d.mask[k].astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                    if not cs:
                        continue
                    c = max(cs, key=cv2.contourArea)
                    c = cv2.approxPolyDP(c, 1, True)[:, 0] * [tw / 864, th / 864] + [x0, y0]
                    x, y, w, h = cv2.boundingRect(c.astype(np.int32))
                    if w < 20 or h < 20:
                        continue
                    cut = (x0 > 0 and x - x0 < 15) or (x0 == 0 and x + w > tw - 15) or \
                          (y0 > 0 and y - y0 < 15) or (y0 == 0 and y + h > th - 15)
                    found.append((bool(cut), -w * h, (x, y, w, h), c.astype(int).tolist()))
        keep = []
        for _, _, b, poly in sorted(found, key=lambda f: f[:2]):
            def covered(o):
                ix = min(b[0] + b[2], o[0] + o[2]) - max(b[0], o[0])
                iy = min(b[1] + b[3], o[1] + o[3]) - max(b[1], o[1])
                # same strip of handwriting: most of the width, and over half the height
                return ix > 0.6 * b[2] and iy > 0.55 * min(b[3], o[3])
            if not any(covered(o) for o, _ in keep):
                keep.append((b, poly))
        # reading order: left page then right page, rows top to bottom, cells left to right
        lines, row = [], 0
        for side in ((0, 1) if W > H else (0,)):
            part = [k for k in keep if W <= H or (k[0][0] + k[0][2] / 2 > W / 2) == bool(side)]
            rows = []
            for b, poly in sorted(part, key=lambda k: k[0][1] + k[0][3] / 2):
                cy = b[1] + b[3] / 2
                for r in rows[-3:]:
                    o = min(r, key=lambda q: abs(q[0][0] - b[0]))[0]
                    if abs(o[1] + o[3] / 2 - cy) < 0.4 * min(b[3], o[3]) and all(
                            min(b[0] + b[2], q[0][0] + q[0][2]) - max(b[0], q[0][0]) < 0.3 * min(b[2], q[0][2]) for q in r):
                        r.append((b, poly))
                        break
                else:
                    rows.append([(b, poly)])
            for r in rows:
                for b, poly in sorted(r):
                    lines.append({"row": row, "poly": poly, "hist": [], "views": []})
                row += 1
        return lines

    def crop(self, im, line, view):
        """View 0 is the plain crop; each later pass looks at the line a little differently."""
        poly = np.array(line["poly"], np.int32)
        rng = random.Random(view)
        x, y, w, h = cv2.boundingRect(poly)
        grow = [12, 24, 12, 18][view % 4] + (rng.randint(-4, 4) if view > 3 else 0)
        X0, Y0 = max(0, x - grow), max(0, y - grow)
        c = im[Y0:y + h + grow, X0:x + w + grow].copy()
        m = np.zeros(c.shape[:2], np.uint8)
        cv2.fillPoly(m, [poly - [X0, Y0]], 1)
        m = cv2.dilate(m, np.ones((2 * grow + 1, 2 * grow + 1), np.uint8))
        if view % 4 == 2:
            g = cv2.createCLAHE(2.0, (4, 4)).apply(cv2.cvtColor(c, cv2.COLOR_RGB2GRAY))
            c = cv2.merge([g, g, g])
        c[m == 0] = 255
        if view % 4 == 3 or view > 3:
            t = (-0.08 if view == 3 else rng.uniform(-0.12, 0.12))
            s = np.float32([[1, t, max(0, -t) * c.shape[0]], [0, 1, 0]])
            c = cv2.warpAffine(c, s, (int(c.shape[1] + abs(t) * c.shape[0]), c.shape[0]), borderValue=(255, 255, 255))
        return cv2.rotate(c, cv2.ROTATE_90_CLOCKWISE) if c.shape[0] > 2.5 * c.shape[1] else c

    def tensor(self, crop, w, h, mean, std):
        r = cv2.resize(crop, (w, h), interpolation=cv2.INTER_AREA if crop.shape[1] > w else cv2.INTER_CUBIC)
        return (torch.from_numpy(r).float() / 255 - torch.tensor(mean)).div(torch.tensor(std)).permute(2, 0, 1)

    def p_cyrillic(self, crops):
        out = []
        with torch.inference_mode():
            for i in range(0, len(crops), 8):
                x = torch.stack([self.tensor(c, 768, 96, [.485, .456, .406], [.229, .224, .225]) for c in crops[i:i + 8]])
                out += self.cls(x.to(self.dev)).softmax(1)[:, 0].tolist()
        return out

    def read(self, s, jobs, beams):
        """jobs: [(crop, known candidate token ids)] -> per job {text: [ids, log-probability]}."""
        if not jobs:
            return []
        for m in ("cyr", "lat"):        # only one recognizer fits on the card: the other off it first
            if m != s:
                self.rec[m].to("cpu")
        if self.dev == "cuda":
            torch.cuda.empty_cache()
        try:
            self.rec[s].to(self.dev)
            fits = True
        except torch.OutOfMemoryError:  # the desktop holds part of the card: as when a single line does not fit, below
            fits = False
        if not fits:
            self.rec[s].to("cpu")
            torch.cuda.empty_cache()
            print("  graphics memory is full, continuing on the processor (slower)", flush=True)
            gpu, self.dev = self.dev, "cpu"
            try:
                return self.read(s, jobs, beams)
            finally:
                self.dev = gpu
        size, results, i = 4 if beams == 1 else 2, [], 0
        t0 = shown = time.time()
        say(f"    reading {len(jobs)} {SCRIPT[s]} lines on {self.dev}" + (f", {beams} beams" if beams > 1 else ""))
        while i < len(jobs):
            try:
                results += self._read(s, jobs[i:i + size], beams)
                i += size
                if time.time() - shown > 15 and i < len(jobs):
                    shown = time.time()
                    each = (shown - t0) / i
                    say(f"      {i}/{len(jobs)} {SCRIPT[s]} lines, {each:.1f} s/line, ~{dur(each * (len(jobs) - i))} left")
                continue
            except torch.OutOfMemoryError:
                pass
            # outside the except block, so the failed tensors are really freed
            torch.cuda.empty_cache()
            if size > 1:
                size //= 2
            else:
                print("  graphics memory is full, continuing on the processor (slower)", flush=True)
                gpu, self.dev = self.dev, "cpu"
                self.rec[s].to("cpu")
                try:
                    results += self.read(s, jobs[i:], beams)
                finally:
                    self.dev = gpu
                return results
        say(f"      {SCRIPT[s]} done: {len(jobs)} lines in {dur(time.time() - t0)}")
        return results

    def _read(self, s, jobs, beams):
        with torch.inference_mode():
            return self._read_batch(s, jobs, beams)

    def _read_batch(self, s, jobs, beams):
        model, tok = self.rec[s], self.tok[s]
        w, h, mean, std = (1022, 182, [.485, .456, .406], [.229, .224, .225]) if s == "cyr" else (1024, 192, [.5] * 3, [.5] * 3)
        from transformers.modeling_outputs import BaseModelOutput
        # every look at every line; the newest look of each line proposes new readings
        crops = [c for views, _ in jobs for c in views]
        hid = torch.cat([model.encoder(torch.stack([self.tensor(c, w, h, mean, std) for c in crops[i:i + 4]])
                                       .to(self.dev)).last_hidden_state for i in range(0, len(crops), 4)])
        first = [sum(len(v) for v, _ in jobs[:j]) for j in range(len(jobs))]
        newest = [f + len(v) - 1 for f, (v, _) in zip(first, jobs)]
        # generate() may swap in its own beam-expanded copy, so it gets a copy of its own
        g = model.generate(encoder_outputs=BaseModelOutput(last_hidden_state=hid[newest].clone()), num_beams=beams,
                           num_return_sequences=beams, use_cache=True, max_new_tokens=96, max_length=None,
                           return_dict_in_generate=True).sequences
        eos = model.generation_config.eos_token_id
        out = []
        for j, (views, known) in enumerate(jobs):
            seqs = {}
            for ids in g[j * beams:(j + 1) * beams].tolist():
                end = ids.index(eos, 1) + 1 if eos in ids[1:] else len(ids)
                seqs.setdefault(tok.decode(ids[:end], skip_special_tokens=True).strip(), ids[:end])
            for ids in known:
                seqs.setdefault(tok.decode(ids, skip_special_tokens=True).strip(), ids)
            # each candidate is scored on every look, so all of them are judged on the same evidence
            rows = [(text, ids, v) for text, ids in seqs.items() for v in range(len(views))]
            res = {text: [ids, [0.0] * len(views)] for text, ids in seqs.items()}
            for k in range(0, len(rows), 8):
                part = rows[k:k + 8]
                L = max(len(ids) for _, ids, _ in part)
                inp = torch.full((len(part), L), eos, device=self.dev)
                for r, (_, ids, _) in enumerate(part):
                    inp[r, :len(ids)] = torch.tensor(ids)
                states = hid[[first[j] + v for _, _, v in part]]
                lp = model.decoder(input_ids=inp[:, :-1], encoder_hidden_states=states, use_cache=False).logits.log_softmax(-1)
                lp = lp.gather(2, inp[:, 1:, None])[:, :, 0]
                for r, (text, ids, v) in enumerate(part):
                    res[text][1][v] = round(float(lp[r, :len(ids) - 1].sum()), 4)
            out.append(res)
        return out

# ---------------------------------------------------------------- one pass

def conf1(res):
    ids, lps = next(iter(res.values()))
    return math.exp(lps[0] / max(1, len(ids) - 1))

def first_pass(reader, pages, ims):
    todo = {"cyr": [], "lat": []}
    for n, page in pages.items():
        page["lines"] = reader.find_lines(ims[n])
        crops = [reader.crop(ims[n], l, 0) for l in page["lines"]]
        ps = reader.p_cyrillic(crops)
        say(f"    page {n}: {len(crops)} lines found, {sum(p > 0.5 for p in ps)} Cyrillic, {sum(p <= 0.5 for p in ps)} Latin")
        for l, c, p in zip(page["lines"], crops, ps):
            l["p"] = round(p, 3)
            # doubtful script: let both models read it, the surer one wins
            for s in (["cyr", "lat"] if 0.03 < p < 0.97 else ["cyr" if p > 0.5 else "lat"]):
                todo[s].append((l, c))
    best = {}
    for s, items in todo.items():
        for (l, _), res in zip(items, reader.read(s, [([c], []) for _, c in items], 1)):
            if id(l) not in best or conf1(res) > best[id(l)]:
                best[id(l)] = conf1(res)
                l["s"], l["cands"], l["hist"] = s, res, [[next(iter(res)), round(conf1(res), 3)]]

def combine(line, speller):
    """Pool every look at the line so far with learned spelling -> (text, confidence).
    line["cands"]: {text: [token ids, [log-probability on look 0, look 1, ...]]}"""
    own, own_conf = line["hist"][-1]
    own = own if own_conf >= 0.9 else ""
    cands = line["cands"]
    total = {t: sum(lps) / len(lps) + LM_WEIGHT * speller.logp(t, own) for t, (_, lps) in cands.items()}
    best = max(total, key=total.get)
    share = 1 / sum(math.exp(total[t] - total[best]) for t in cands)
    ids, lps = cands[best]
    look = sum(math.exp(lp / max(1, len(ids) - 1)) for lp in lps) / len(lps)
    return best, round(math.sqrt(share * look), 3)

def later_pass(reader, pages, ims, sp, k, fixes):
    todo = {"cyr": [], "lat": []}
    for n, page in pages.items():
        before = sum(map(len, todo.values()))
        for l in page["lines"]:
            fixed = reading(l, 99, fixes.get(n, {}))[1] == 1.0 and any(h[0] in fixes.get(n, {}) for h in l["hist"])
            if fixed or l["hist"][-1][1] >= SURE:
                l["hist"].append(l["hist"][-1])
            else:
                looks = len(next(iter(l["cands"].values()))[1]) + 1
                views = [reader.crop(ims[n], l, v) for v in range(looks)]
                todo[l["s"]].append((l, views, [ids for ids, _ in l["cands"].values()]))
        say(f"    page {n}: {sum(map(len, todo.values())) - before} of {len(page['lines'])} lines doubtful, re-reading")
    changed = 0
    for s, items in todo.items():
        for (l, _, _), res in zip(items, reader.read(s, [(v, kn) for _, v, kn in items], BEAMS)):
            l["cands"] = res
            l["hist"].append(list(combine(l, sp[s])))
            changed += l["hist"][-1][0] != l["hist"][-2][0]
    say(f"    re-read {sum(map(len, todo.values()))} doubtful lines, {changed} changed")

def run(reader, pdf, wanted, where=""):
    """Bring the pages with the fewest passes up by one pass."""
    book, done = pdf.stem, {}
    for n in wanted:
        f = page_file(book, n)
        done[n] = json.loads(f.read_text())["passes"] if f.exists() else 0
    k = min(done.values()) + 1
    todo = [n for n in wanted if done[n] == k - 1]
    say(f"{book} ({pdf.parent.name}){where}: pass {k}, {len(todo)} of {len(wanted)} pages to read")
    if k > 1:
        say("  learning spelling from earlier passes")
    sp, fixes = learn(pdf, load_pages(book)) if k > 1 else None, corrections(pdf)
    start = time.time()
    for i in range(0, len(todo), CHUNK):
        t, pages, ims = time.time(), {}, {}
        chunk = todo[i:i + CHUNK]
        say(f"  pages {chunk[0]}-{chunk[-1]}: rendering")
        for n in todo[i:i + CHUNK]:
            try:
                ims[n] = reader.image(pdf, n)
            except (subprocess.CalledProcessError, ValueError) as e:
                print(f"  skipped page {n}: {e}", flush=True)
                # counted as done, or one bad page would hold the whole book at this pass
                page = json.loads(page_file(book, n).read_text()) if k > 1 else {"lines": []}
                write(page_file(book, n), json.dumps({**page, "passes": k, "error": str(e)}, ensure_ascii=False))
                continue
            pages[n] = {"passes": 0, "lines": []} if k == 1 else json.loads(page_file(book, n).read_text())
        if k == 1:
            first_pass(reader, pages, ims)
        else:
            later_pass(reader, pages, ims, sp, k, fixes)
        for n, page in pages.items():
            page["passes"] = k
            write(page_file(book, n), json.dumps(page, ensure_ascii=False, separators=(",", ":")))
        done_n = min(i + CHUNK, len(todo))
        left = (time.time() - start) / done_n * (len(todo) - done_n)
        say(f"  {done_n}/{len(todo)} pages, {(time.time() - t) / max(1, len(pages)):.0f} s/page"
            + (f", book done in ~{dur(left)}" if left else f", book took {dur(time.time() - start)}"))

def main():
    args, all_books = sys.argv[1:], books()
    write_index()
    report = args[:1] == ["report"]
    args = args[1:] if report else args
    if args and args[0] not in all_books:
        sys.exit(__doc__)
    chosen = [all_books[args[0]]] if args else list(all_books.values())
    if report:
        for pdf in chosen:
            publish(pdf)
        return
    for sig in (signal.SIGINT, signal.SIGTERM):      # background jobs would otherwise ignore Ctrl-C
        signal.signal(sig, signal.default_int_handler)
    DATA.mkdir(exist_ok=True)
    lock = open(DATA / "lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("ocr.py is already running")
    plan = []
    for pdf in chosen:
        total = page_count(pdf)
        a, b = 1, total
        if len(args) > 1:
            m = re.fullmatch(r"(\d+)(?:-(\d+))?", args[1])
            if not m or not 1 <= int(m[1]) <= int(m[2] or m[1]) <= total:
                sys.exit(f"pages must be like 60 or 60-70, within 1-{total}")
            a, b = int(m[1]), int(m[2] or m[1])
        files = [page_file(pdf.stem, n) for n in range(a, b + 1)]
        least = 0 if not all(f.exists() for f in files) else min(json.loads(f.read_text())["passes"] for f in files)
        if least and not (out_path(pdf, "").parent / f"ocr-pass-{least}.json").exists():
            publish(pdf)        # read in full, but stopped (reboot, kill -9) before its text was written
        plan.append((least, b - a, pdf, list(range(a, b + 1))))
    # all books advance together: the least-read first, short books before long ones
    plan.sort(key=lambda p: p[:2])
    plan = [p for p in plan if p[0] == plan[0][0]]
    say(f"{len(plan)} book(s) to bring to pass {plan[0][0] + 1}, {sum(len(p[3]) for p in plan)} pages in all")
    say("loading models")
    t = time.time()
    reader = Reader()
    say(f"models loaded in {dur(time.time() - t)}, running on {reader.dev}")
    for b, (_, _, pdf, pages) in enumerate(plan, 1):
        for attempt in (1, 2):
            try:
                run(reader, pdf, pages, f", book {b}/{len(plan)}")
                break
            except KeyboardInterrupt:
                print("\nstopped; finished pages are saved")
                publish(pdf)
                return
            except Exception:       # e.g. the desktop took the graphics memory; saved pages are not affected
                traceback.print_exc()
                print(f"  {pdf.stem}: attempt {attempt} failed" + ("" if attempt == 2 else ", trying again in a minute"), flush=True)
                time.sleep(60 if attempt == 1 else 0)
        publish(pdf)

if __name__ == "__main__":
    main()
