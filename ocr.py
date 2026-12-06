"""Local OCR for PDF pages (Apple Silicon, no network after the one-time model download).

Engines, best first (bake-off on the user's documents, Dec 2026):
  ovis    OvisOCR2 6-bit via mlx-vlm: Markdown + exact LaTeX math + HTML tables, figures as placeholders.
          ~9-15 s/page warm, ~1.3 GB RAM, 1.1 GB on disk.
  vision  macOS Vision (VNRecognizeTextRequest via ocrmac): 0.3-0.8 s/page, good prose, mangles math.
  tesseract  installed fallback, similar to vision but worse.
  text    the PDF's own text layer: exact and instant when it is clean.

Policy ("auto"): clean text layer -> text layer (exact, free). Pages that need OCR (no/short text,
garbled glyphs like 'di!erences', image-only, or math-heavy) -> ovis, falling back to vision/tesseract.
ponytail: ovis on every page of a 300-page book is ~1 h; that's why clean prose pages keep the text layer.
"""
import hashlib, os, re, shutil, subprocess, tempfile, threading
from pathlib import Path

import pymupdf

ROOT = Path(__file__).parent
os.environ.setdefault("HF_HOME", str(ROOT / "models" / "hf"))  # keep weights inside the project
OVIS_ID = "mlx-community/OvisOCR2-6bit"
OVIS_PROMPT = "Convert this page to Markdown. Use LaTeX for formulas and HTML for tables."
DPI = 200

_lock = threading.Lock()   # one inference at a time (MLX model is not re-entrant), also guards loading
_fast_lock = threading.Lock()
_ovis = None               # (model, processor, formatted_prompt), loaded once per process


# ---------------------------------------------------------------- deciding

# math fonts of the common TeX setups (CM/AMS, newtx/newpx, mathpazo, STIX, Libertinus, Euler) + Office
MATH_FONTS = re.compile(r"CMMI|CMSY|CMEX|CMBSY|MSAM|MSBM|EUFM|EUSM|RSFS|BBOLD|DSROM|NewTXMI|NewPXMI|NewTXBMI|NewPXBMI|"
                        r"txsy|txex|txmi|pxsy|pxex|pxmi|zxmi|zpzccmry|ntxmi|Math|Symbol|STIX|MTExtra|Euclid|Cambria", re.I)
MATH_CHARS = set("∑∏∫√∞≤≥≠≈∈∉⊂⊆∪∩∀∃∂∇±×÷→←↦⟨⟩‖αβγδεζηθικλμνξπρστυφχψωΓΔΘΛΞΠΣΦΨΩ")


def page_needs_ocr(page) -> bool:
    """True when the text layer can't be trusted: missing/short, garbled, image-only, or math-heavy."""
    text = page.get_text()
    stripped = "".join(text.split())
    area = abs(page.rect)
    img_area = sum(abs(r) for img in page.get_images(full=True) for r in page.get_image_rects(img[0]))
    if len(stripped) < 80:                     # scanned / image-only / near-empty page
        return img_area > 0.2 * area or len(stripped) > 0 or bool(page.get_drawings())
    if "�" in text or len(re.findall(r"[a-z]![a-z]", text)) >= 2:   # broken ligatures, missing glyphs
        return True
    spans = [s for b in page.get_text("dict")["blocks"] for l in b.get("lines", []) for s in l["spans"]]
    total = sum(len(s["text"]) for s in spans) or 1
    mathfont = sum(len(s["text"]) for s in spans if MATH_FONTS.search(s["font"]))
    mathchars = sum(c in MATH_CHARS for c in text)
    return mathfont / total > 0.04 or mathchars > 25


# ---------------------------------------------------------------- engines

def _ovis_available():
    try:
        import mlx_vlm  # noqa: F401
        return True
    except Exception:
        return False


def _vision_available():
    try:
        import ocrmac  # noqa: F401
        return True
    except Exception:
        return False


def ocr_engine_info() -> dict:
    if _ovis_available(): return {"engine": "ovis", "model": OVIS_ID, "available": True}
    if _vision_available(): return {"engine": "vision", "model": "macOS Vision", "available": True}
    if shutil.which("tesseract"): return {"engine": "tesseract", "model": "tesseract", "available": True}
    return {"engine": "text", "model": "pdf text layer", "available": False}


def _run_ovis(png: str) -> str:
    global _ovis
    from mlx_vlm import generate, load
    from mlx_vlm.prompt_utils import apply_chat_template
    if _ovis is None:
        model, proc = load(OVIS_ID)
        _ovis = (model, proc, apply_chat_template(proc, model.config, OVIS_PROMPT, num_images=1))
    model, proc, prompt = _ovis
    out = generate(model, proc, prompt, [png], max_tokens=4000, verbose=False, temperature=0.0)
    return out.text


def _run_vision(png: str) -> str:
    from ocrmac import ocrmac
    res = ocrmac.OCR(png, language_preference=["en-US", "it-IT", "fr-FR"], recognition_level="accurate").recognize()
    # Vision boxes are (x, y, w, h), origin bottom-left: read top-to-bottom, then left-to-right
    rows = sorted(res, key=lambda r: (-round(r[2][1] + r[2][3], 2), r[2][0]))
    return "\n".join(r[0] for r in rows)


def _run_tesseract(png: str) -> str:
    r = subprocess.run(["tesseract", png, "-", "-l", "eng"], capture_output=True, text=True, timeout=120)
    return r.stdout


def _degenerate(text: str) -> bool:
    """VLMs sometimes loop on dense figures (seen with PaddleOCR-VL): same line many times."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    return len(lines) > 20 and len(set(lines)) < 0.3 * len(lines)


def _clean_ovis(text: str) -> str:
    # figures come back as <img src="images/bbox_x0_y0_x1_y1.jpg" />: keep a marker (bbox is 0-1000 page coords)
    return re.sub(r'<img src="images/bbox_(\d+)_(\d+)_(\d+)_(\d+)\.jpg"\s*/>', r"[figure bbox=\1,\2,\3,\4]", text).strip()


# ---------------------------------------------------------------- public API

def _cache_path(pdf_path: str, page_index: int, engine: str, cache_dir) -> Path:
    sha = hashlib.sha1(Path(pdf_path).read_bytes()).hexdigest()[:16]
    d = Path(cache_dir) if cache_dir else Path(pdf_path).parent / "ocr_cache"
    d.mkdir(exist_ok=True)  # no parents: a deleted course must stay deleted
    return d / f"{sha}-{page_index}-{engine}.md"


def ocr_page(pdf_path: str, page_index: int, mode: str = "auto", cache_dir=None) -> str:
    """Markdown for one page. mode: auto | ovis | vision | tesseract | text."""
    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        if mode == "text" or (mode == "auto" and not page_needs_ocr(page)):
            return page.get_text()
        chain = {"auto": ["ovis", "vision", "tesseract"], "ovis": ["ovis", "vision", "tesseract"],
                 "vision": ["vision", "tesseract"], "tesseract": ["tesseract"]}[mode]
        avail = {"ovis": _ovis_available, "vision": _vision_available, "tesseract": lambda: bool(shutil.which("tesseract"))}
        engines = [e for e in chain if avail[e]()]
        if not engines: return page.get_text()
        cp = _cache_path(pdf_path, page_index, engines[0], cache_dir)  # result of the best engine asked for
        if cp.exists(): return cp.read_text()                         # (a fallback's text is cached under it too)
        with tempfile.TemporaryDirectory() as tmp:
            png = str(Path(tmp) / "p.png")
            page.get_pixmap(dpi=DPI).save(png)
            for eng in engines:
                try:
                    with _lock if eng == "ovis" else _fast_lock:  # fast engines don't queue behind a 12 s ovis page
                        text = {"ovis": _run_ovis, "vision": _run_vision, "tesseract": _run_tesseract}[eng](png)
                except Exception:
                    continue
                if eng == "ovis":
                    if _degenerate(text): continue
                    text = _clean_ovis(text)
                if text.strip():
                    cp.write_text(text)
                    return text
        return page.get_text()  # every engine failed: the text layer is better than nothing


if __name__ == "__main__":
    import sys, time
    if len(sys.argv) < 2: sys.exit("usage: python ocr.py file.pdf [page_index]")
    pdf, idx = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 0
    print(ocr_engine_info())
    with pymupdf.open(pdf) as d: print("needs OCR:", page_needs_ocr(d[idx]))
    with tempfile.TemporaryDirectory() as tmp:
        t = time.time(); out = ocr_page(pdf, idx, "ovis", cache_dir=tmp)
        assert out.strip(), "OCR returned nothing"
        print(f"ok: {len(out)} chars in {time.time() - t:.1f}s\n{out[:300]}")
