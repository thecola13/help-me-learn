"""Turn an upload (PDF, Markdown, LaTeX file/project, Word, text) into a structure graph, without any model call.

doc = {kind, title, pages: [{text, needs_ocr, ocr}] (PDF only), sections: [...], chapters: [...], edges: [...], macros}
  section: {id, title, chapter, text, pages: [int], figure_pages: [int], labels: [str]}
  chapter: {id, title, section_ids, chars, appendix}       <- the branches of the learning path
  edges:   [[section_id, section_id, "ref"|"next"]]        <- \\ref -> \\label links and reading order

Reading is localized: the tutor expands one chapter at a time and retrieves passages with BM25 (`Index`).
"""
import io, math, re, subprocess, zipfile
from collections import Counter
from pathlib import Path, PurePosixPath

import pymupdf

SKIP_TITLES = re.compile(r"^(table of )?contents$|^indice|acknowledg|ringraziament|^bibliograph|^references$|"
                         r"^index$|^list of (figures|tables|symbols|abbreviations)|^notation$|^declaration", re.I)
MIN_BRANCH, MAX_BRANCH, SMALL_DOC = 12_000, 150_000, 30_000   # chars
TEXT_EXT = {".md", ".markdown", ".txt", ".tex", ".docx"}
MAX_UNZIPPED = 200_000_000


# ---------------------------------------------------------------- entry point

def parse(files: dict[str, bytes]) -> dict:
    """files: {relative_path: bytes}. One PDF, or text-like files (a LaTeX project may be many files / a zip)."""
    files = {k: v for k, v in files.items() if not PurePosixPath(k).name.startswith(".")}
    if len(files) == 1 and next(iter(files)).lower().endswith(".zip"):
        files = unzip(next(iter(files.values())))
    pdfs = [k for k in files if k.lower().endswith(".pdf")]
    texs = [k for k in files if k.lower().endswith(".tex")]
    if texs:
        return finish(parse_latex(files))
    if len(pdfs) == 1 and len(files) == 1:
        return finish(parse_pdf(files[pdfs[0]]))
    if len(files) == 1:
        name, data = next(iter(files.items()))
        ext = PurePosixPath(name).suffix.lower()
        if ext == ".docx":
            md = subprocess.run(["pandoc", "-f", "docx", "-t", "gfm", "--wrap=none"], input=data,
                                capture_output=True, check=True).stdout.decode()
            return finish(parse_markdown(md, PurePosixPath(name).stem))
        if ext in (".md", ".markdown"):
            return finish(parse_markdown(data.decode("utf-8", "replace"), PurePosixPath(name).stem))
        if ext == ".txt":
            return finish(parse_markdown(data.decode("utf-8", "replace"), PurePosixPath(name).stem, plain=True))
    raise ValueError("Upload one PDF, Markdown, Word (.docx) or text file, or a LaTeX project (.tex files or a .zip).")


def unzip(data: bytes) -> dict[str, bytes]:
    out, total = {}, 0
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            p = PurePosixPath(info.filename)
            if info.is_dir() or p.is_absolute() or ".." in p.parts or "__MACOSX" in p.parts: continue  # no traversal
            if p.suffix.lower() not in TEXT_EXT | {".pdf"}: continue
            total += info.file_size
            if total > MAX_UNZIPPED: raise ValueError("Zip is too large once uncompressed.")
            out[str(p)] = z.read(info)
    if not out: raise ValueError("The zip has no .tex, .md or .pdf files.")
    return out


# ---------------------------------------------------------------- PDF

GARBLED = re.compile(r"[A-Za-z][!\ufffd][a-z]")


def page_needs_ocr(page, text) -> bool:
    if len(text.strip()) < 80: return True                      # scan / image-only page
    if GARBLED.search(text): return True                        # broken ligatures (Di!erences); Vision OCR is <1 s/page
    area = page.rect.width * page.rect.height
    img = sum(r.width * r.height for x in page.get_images() for r in page.get_image_rects(x[0]))
    return img > 0.5 * area and len(text) < 1500                # image-dominated page (slides, figures)


def parse_pdf(data: bytes) -> dict:
    d = pymupdf.open(stream=data, filetype="pdf")
    pages = []
    for pg in d:
        t = pg.get_text()
        figs = bool(pg.get_images()) or len(pg.get_drawings()) > 40
        pages.append({"text": t, "needs_ocr": page_needs_ocr(pg, t), "ocr": False, "figure": figs})
    n = len(pages)
    marks = toc_marks(d.get_toc(), n) or heading_marks(d) or window_marks(pages)
    secs = []
    for i, (lvl, title, p0) in enumerate(marks):
        p1 = next((m[2] for m in marks[i + 1:]), n + 1) - 1
        p1 = max(p0, p1)
        secs.append({"level": lvl, "title": title, "pages": list(range(p0, p1 + 1))})
    meta_title = (d.metadata or {}).get("title") or cover_title(d)
    doc = {"kind": "pdf", "title": meta_title, "pages": pages, "macros": {}}
    sections, chapters = [], []
    for s in secs:
        if s["level"] == 1 or not chapters:
            chapters.append({"title": s["title"], "sections": []})
        chapters[-1]["sections"].append(s)
    doc["sections"], doc["chapters"] = [], []
    for ch in chapters:
        if SKIP_TITLES.search(ch["title"].strip()): continue
        appendix = bool(re.match(r"^(appendix|appendice)", ch["title"], re.I))
        cid = f"c{len(doc['chapters']) + 1}"
        sids = []
        for s in ch["sections"]:
            if SKIP_TITLES.search(s["title"].strip()): continue
            sid = f"x{len(doc['sections']) + 1}"
            doc["sections"].append({"id": sid, "title": s["title"], "chapter": cid, "pages": s["pages"],
                                    "figure_pages": [p for p in s["pages"] if pages[p - 1]["figure"]],
                                    "labels": [], "text": ""})
            sids.append(sid)
        if sids: doc["chapters"].append({"id": cid, "title": ch["title"], "section_ids": sids, "appendix": appendix})
    refresh_pdf_text(doc)
    doc["edges"] = []
    return doc


def refresh_pdf_text(doc, chapter_id=None):
    for s in doc["sections"]:
        if chapter_id is None or s["chapter"] == chapter_id:
            s["text"] = "\n".join(f"[Page {p}]\n{doc['pages'][p - 1]['text']}" for p in s["pages"])


def cover_title(d):
    """The biggest text on page 1 (theses and papers put the title there)."""
    if not len(d): return ""
    spans = [(round(s["size"]), s["text"].strip()) for b in d[0].get_text("dict")["blocks"] for ln in b.get("lines", [])
             for s in ln["spans"] if s["text"].strip()]
    if not spans: return ""
    top = max(z for z, _ in spans)
    title = " ".join(" ".join(t for z, t in spans if z == top).split())[:150]
    return re.sub(r"(?<=[a-z])!(?=[a-z])", "ff", title)  # ponytail: broken 'ff' ligature is the usual culprit


def toc_marks(toc, n):
    toc = [(lvl, title.strip(), max(1, min(page, n))) for lvl, title, page, *_ in toc if page > 0 and lvl <= 2]
    if sum(1 for t in toc if t[0] == 1) < 2: return None
    return toc


HEAD = re.compile(r"^(\d{1,2})(\.\d{1,2})?\.?\s+([A-Z][^\n]{2,80})$")


def heading_marks(d):
    """Numbered headings set in a larger font ('2 Literature Review', '2.1 Annotating Corpus')."""
    sizes = Counter()
    lines = []
    for pno, pg in enumerate(d, 1):
        for b in pg.get_text("dict")["blocks"]:
            for ln in b.get("lines", []):
                txt = " ".join(" ".join(s["text"] for s in ln["spans"]).split())
                if not txt: continue
                size = max(s["size"] for s in ln["spans"])
                sizes[round(size)] += len(txt)
                lines.append((pno, txt, size))
    if not sizes: return None
    body = sizes.most_common(1)[0][0]
    joined, i = [], 0
    while i < len(lines):  # "1" + "Introduction" set as two lines -> one heading
        pno, txt, size = lines[i]
        if re.fullmatch(r"\d{1,2}(\.\d{1,2})?\.?", txt) and i + 1 < len(lines) and lines[i + 1][0] == pno \
                and abs(lines[i + 1][2] - size) < 0.6:
            txt = f"{txt} {lines[i + 1][1]}"; i += 1
        joined.append((pno, txt, size)); i += 1
    marks, last_ch = [], 0
    for pno, txt, size in joined:
        m = HEAD.match(txt)
        if not m or size < body * 1.15 or txt.endswith("."): continue
        ch = int(m.group(1))
        if m.group(2):
            if ch == last_ch: marks.append((2, txt, pno))
        elif ch == last_ch + 1:
            marks.append((1, txt, pno)); last_ch = ch
    return marks if sum(1 for m in marks if m[0] == 1) >= 2 else None


def window_marks(pages, target=12_000):
    """No outline and no numbered headings (slides, notes): windows of ~target chars named by their first line."""
    marks, acc, start = [], 0, 1
    for i, p in enumerate(pages, 1):
        acc += max(len(p["text"]), 600)  # image-only pages still weigh something
        if acc >= target or i == len(pages):
            first = next((ln.strip() for ln in pages[start - 1]["text"].splitlines() if len(ln.strip()) > 3), "")
            marks.append((1, f"Pages {start}–{i}" + (f": {first[:50]}" if first else ""), start))
            acc, start = 0, i + 1
    return marks


# ---------------------------------------------------------------- LaTeX

COMMENT = re.compile(r"(?<!\\)%.*")
INPUT = re.compile(r"\\(?:input|include|subfile)\{([^}]+)\}")


def parse_latex(files: dict[str, bytes]) -> dict:
    texs = {k: v.decode("utf-8", "replace") for k, v in files.items() if k.lower().endswith(".tex")}
    mains = [k for k, v in texs.items() if "\\documentclass" in COMMENT.sub("", v)]
    main = min(mains, key=lambda k: (PurePosixPath(k).name != "main.tex", len(k))) if mains else next(iter(texs))
    root = PurePosixPath(main).parent

    def load(rel, depth=0):
        if depth > 12: return ""
        src = COMMENT.sub("", texs.get(rel, ""))

        def sub(m):
            name = m.group(1).strip()
            cand = [str(root / name), str(root / (name + ".tex")), name, name + ".tex"]
            hit = next((c for c in cand if c in texs), None)
            return load(hit, depth + 1) if hit else ""
        return INPUT.sub(sub, src)

    full = load(main)
    pre, _, body = full.partition("\\begin{document}")
    if not body: body, pre = full, ""
    body = body.split("\\end{document}")[0]
    title = re.search(r"\\title\{([^}]*)\}", full) or re.search(r"pdftitle\s*=\s*\{([^}]*)\}", full)
    doc = {"kind": "latex", "title": title.group(1).strip() if title else PurePosixPath(main).stem,
           "macros": latex_macros(pre), "sections": [], "chapters": [], "edges": []}
    body = body.replace("\\appendix", "\n\\APPENDIXMARK\n")
    top = "chapter" if re.search(r"\\chapter\*?\{", body) else "section"
    sub_ = "section" if top == "chapter" else "subsection"
    parts = re.split(rf"(\\(?:{top}|{sub_})\*?(?:\[[^\]]*\])?\{{(?:[^{{}}]|\{{[^{{}}]*\}})*\}}|\\APPENDIXMARK)", body)
    appendix, cur_ch, buf_title, level = False, None, None, 0
    label_owner, refs = {}, []

    def add_section(title, text, lvl):
        nonlocal cur_ch
        text = text.strip()
        if lvl == 1 or cur_ch is None:
            if SKIP_TITLES.search(title): cur_ch = "skip"; return
            cur_ch = f"c{len(doc['chapters']) + 1}"
            doc["chapters"].append({"id": cur_ch, "title": title, "section_ids": [], "appendix": appendix})
        if cur_ch == "skip" or (not text and lvl == 1 and False): return
        if len(text) < 40 and lvl == 1: text = text  # chapter intro may be empty; still a section for anchoring
        sid = f"x{len(doc['sections']) + 1}"
        labels = re.findall(r"\\label\{([^}]+)\}", text)
        for lb in labels: label_owner[lb] = sid
        refs.extend((sid, r) for r in re.findall(r"\\(?:ref|cref|Cref|eqref|autoref|pageref)\{([^}]+)\}", text))
        doc["sections"].append({"id": sid, "title": title, "chapter": cur_ch, "text": text, "pages": [],
                                "figure_pages": [], "labels": labels})
        next(c for c in doc["chapters"] if c["id"] == cur_ch)["section_ids"].append(sid)

    pending = ("Front matter", 1)
    for piece in parts:
        if piece == "\\APPENDIXMARK":
            appendix = True; continue
        m = re.match(rf"\\({top}|{sub_})\*?(?:\[[^\]]*\])?\{{(.*)\}}$", piece, re.S)
        if m:
            pending = (clean_title(m.group(2)), 1 if m.group(1) == top else 2)
            continue
        if piece.strip() or pending[1] == 1:
            if pending[0] == "Front matter" and len(piece.strip()) < 2000: continue
            add_section(pending[0], piece, pending[1])
    for a, lb in refs:
        for one in lb.split(","):
            b = label_owner.get(one.strip())
            if b and b != a: doc["edges"].append([a, b, "ref"])
    doc["chapters"] = [c for c in doc["chapters"] if c["section_ids"]]
    return doc


def clean_title(t):
    t = re.sub(r"\\[a-zA-Z]+\*?(\[[^\]]*\])?", "", t)
    return re.sub(r"[{}$]", "", t).strip() or "Untitled"


def latex_macros(preamble: str) -> dict:
    """\\newcommand{\\R}{\\mathbb{R}} -> {"\\R": "\\mathbb{R}"} for KaTeX (balanced braces, one level deep)."""
    out = {}
    pat = r"\\(?:re)?newcommand\*?\{?(\\[A-Za-z]+)\}?(?:\[\d\])?(?:\[[^\]]*\])?\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}"
    for name, body in re.findall(pat, preamble):
        out[name] = body
    for name, body in re.findall(r"\\DeclareMathOperator\*?\{(\\[A-Za-z]+)\}\{([^}]*)\}", preamble):
        out[name] = "\\operatorname{" + body + "}"
    return out


# ---------------------------------------------------------------- Markdown / text

def parse_markdown(md: str, name: str, plain=False) -> dict:
    doc = {"kind": "text" if plain else "markdown", "title": name, "macros": {}, "sections": [], "chapters": [],
           "edges": []}
    heads = [] if plain else [(m.start(), len(m.group(1)), m.group(2).strip())
                              for m in re.finditer(r"^(#{1,3})\s+(.+)$", md, re.M)]
    levels = sorted({h[1] for h in heads})
    top = next((lv for lv in levels if sum(1 for h in heads if h[1] == lv) >= 2), None)
    if top is None:  # no usable headings: windows of paragraphs
        paras, buf, n = re.split(r"\n\s*\n", md), [], 0
        heads, pos = [], 0
        for p in paras:
            if n == 0: heads.append((md.find(p, pos), 1, p.strip().splitlines()[0][:60] if p.strip() else "Part"))
            n += len(p); pos = md.find(p, pos) + len(p)
            if n > 12_000: n = 0
        top = 1
    heads = [h for h in heads if h[1] <= top + 1]
    cur = None
    for i, (pos, lvl, title) in enumerate(heads):
        end = heads[i + 1][0] if i + 1 < len(heads) else len(md)
        text = md[pos:end]
        if lvl <= top or cur is None:
            if SKIP_TITLES.search(title): cur = "skip"; continue
            cur = f"c{len(doc['chapters']) + 1}"
            doc["chapters"].append({"id": cur, "title": title, "section_ids": [], "appendix": False})
        if cur == "skip": continue
        sid = f"x{len(doc['sections']) + 1}"
        doc["sections"].append({"id": sid, "title": title, "chapter": cur, "text": text, "pages": [],
                                "figure_pages": [], "labels": []})
        doc["chapters"][-1]["section_ids"].append(sid)
    pre = md[:heads[0][0]] if heads else md
    if len(pre.strip()) > 500 and doc["sections"]:
        doc["sections"][0]["text"] = pre + "\n" + doc["sections"][0]["text"]
    return doc


# ---------------------------------------------------------------- normalise branches + reading-order edges

def finish(doc: dict) -> dict:
    secs = {s["id"]: s for s in doc["sections"]}
    for c in doc["chapters"]: c["chars"] = sum(len(secs[i]["text"]) for i in c["section_ids"])
    main = [c for c in doc["chapters"] if not c["appendix"]]
    total = sum(c["chars"] for c in main)
    if not main: raise ValueError("Couldn't find any readable content in this file.")
    merged = []
    if total <= SMALL_DOC:  # small document: one branch
        merged.append({**main[0], "title": doc.get("title") or main[0]["title"],
                       "section_ids": [i for c in main for i in c["section_ids"]], "chars": total})
    else:
        for c in main:   # merge tiny neighbours so each branch is worth a model call
            if merged and (merged[-1]["chars"] < MIN_BRANCH or c["chars"] < MIN_BRANCH // 3) and \
                    merged[-1]["chars"] + c["chars"] <= MAX_BRANCH:
                m = merged[-1]
                m["title"] = m["title"] if len(m["title"]) > 60 else f"{m['title']} · {c['title']}"
                m["section_ids"] += c["section_ids"]; m["chars"] += c["chars"]
            else:
                merged.append(dict(c))
    apps = [c for c in doc["chapters"] if c["appendix"]]
    doc["chapters"] = []
    for i, c in enumerate(merged + apps, 1):
        c = {**c, "id": f"c{i}"}
        for sid in c["section_ids"]: secs[sid]["chapter"] = c["id"]
        doc["chapters"].append(c)
    order = [i for c in doc["chapters"] for i in c["section_ids"]]
    doc["edges"] += [[a, b, "next"] for a, b in zip(order, order[1:])]
    if not doc.get("title"):
        doc["title"] = doc["chapters"][0]["title"]
    return doc


# ---------------------------------------------------------------- localized search

WORD = re.compile(r"[A-Za-zÀ-ÿ]{3,}|\d+")


class Index:
    """BM25 over ~1200-char passages of every section. ponytail: rebuilt in memory per process, fine to ~1M words."""

    def __init__(self, doc):
        self.passages = []
        for s in doc["sections"]:
            paras, buf = re.split(r"\n\s*\n", s["text"]), ""
            for p in paras:
                if len(buf) + len(p) > 1200 and buf:
                    self.passages.append((s["id"], buf)); buf = ""
                buf += p + "\n\n"
            if buf.strip(): self.passages.append((s["id"], buf))
        self.tf = [Counter(w.lower() for w in WORD.findall(t)) for _, t in self.passages]
        self.len = [sum(c.values()) or 1 for c in self.tf]
        self.avg = sum(self.len) / max(1, len(self.len))
        df = Counter(w for c in self.tf for w in c)
        n = len(self.tf)
        self.idf = {w: math.log(1 + (n - f + 0.5) / (f + 0.5)) for w, f in df.items()}

    def search(self, query, k=3, exclude=()):
        q = [w.lower() for w in WORD.findall(query)]
        scores = []
        for i, c in enumerate(self.tf):
            if self.passages[i][0] in exclude: continue
            s = sum(self.idf.get(w, 0) * c[w] * 2.2 / (c[w] + 1.2 * (0.25 + 0.75 * self.len[i] / self.avg))
                    for w in q if w in c)
            if s > 0: scores.append((s, i))
        return [(self.passages[i][0], self.passages[i][1], round(s, 2)) for s, i in sorted(scores, reverse=True)[:k]]


if __name__ == "__main__":  # self-check on a tiny LaTeX project and markdown
    proj = {"main.tex": b"\\documentclass{book}\\newcommand{\\R}{\\mathbb{R}}\\begin{document}\\include{a}\\appendix"
                        b"\\chapter{Proofs}Proof text \\ref{eq:x}.\\end{document}",
            "a.tex": b"\\chapter{Intro}Hello % comment\n\\section{Setup}We use $x\\in\\R$ \\label{eq:x} 50\\% of it."}
    d = parse(proj)
    assert [c["title"] for c in d["chapters"]] == ["main", "Proofs"] and d["chapters"][1]["appendix"], d["chapters"]
    alltext = " ".join(x["text"] for x in d["sections"])
    assert d["macros"] == {"\\R": "\\mathbb{R}"} and "comment" not in alltext and "50\\%" in alltext
    assert any(e[2] == "ref" for e in d["edges"]), d["edges"]
    m = parse({"n.md": b"# A\nalpha beta\n## A1\ngamma\n# B\ndelta epsilon"})
    assert [c["title"] for c in m["chapters"]] == ["n"] and len(m["sections"]) == 3  # small doc -> one branch
    assert Index(m).search("delta")[0][0] == "x3"
    try: unzip(b"x"); raise SystemExit("bad zip accepted")
    except zipfile.BadZipFile: pass
    print("ingest self-check passed")
