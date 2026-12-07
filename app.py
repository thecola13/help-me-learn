"""Help Me Learn, a Socratic tutor: upload a document, get a learning path one part at a time, get tutored.

Methodology: Jane Street's socratic-tutor skill (diagnostic -> teaching loop with spaced review -> final
assessment, levels 0-5). The model writes the questions and grades answers; the level rules below are
enforced in code so they can't drift.

Reading is localized: ingest.py builds the document's structure for free (outline, sections, \\ref links);
each part ("chapter") is mapped into subskills only when the learner opens it, and the tutor sees the current
part plus a few retrieved passages, never the whole file. Every API call goes through `call()`, which writes
the ledger and enforces the monthly budget.
"""
import datetime, functools, json, os, re, shutil, subprocess, tempfile, threading, time, uuid
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

import anthropic
import pymupdf
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

import ingest, scene

try:
    import ocr
except Exception:  # ponytail: OCR is optional; text layer is the fallback
    ocr = None

ROOT = Path(__file__).parent
DATA = Path(os.environ.get("HML_DATA") or ROOT / "data")  # HML_DATA: a separate data folder (e.g. a clean first run)
DATA.mkdir(exist_ok=True)
LEDGER = DATA / "ledger.jsonl"
SETTINGS = DATA / "settings.json"
WHISPER_MODEL = ROOT / "models" / "ggml-small.bin"

SONNET = "claude-sonnet-5-5"  # part mapping + tutoring (needs judgement)
HAIKU = "claude-haiku-5-5"    # lessons, diagram repair (cheap)
SCENE_MODEL = SONNET
DECK_MODEL = HAIKU  # slides: ~$0.003 a deck; switch to SONNET if they read too generic  # compared on 3 technical briefs: Haiku was generic, Sonnet kept the protocol details (~$0.035 vs $0.002)
# $/1M tokens: input, output, cache read, 1h cache write. platform.claude.com/docs/en/about-claude/pricing (Dec 2026)
PRICES = {SONNET: (2.0, 10.0, 0.10, 4.0), HAIKU: (0.10, 0.50, 0.01, 0.20)}
HAIKU_LONG = (0.50, 2.50, 0.05, 1.0)  # Haiku prompts over 100k tokens (cached tokens count)
DEFAULT_BUDGET = 10.0                 # USD per calendar month

# Who runs the model calls (picked on the Settings page, stored in data/settings.json):
#   claude_api   - key.txt, billed per token, guarded by the monthly budget
#   claude_plan  - the claude CLI logged in with a Claude Pro/Max plan
#   chatgpt_plan - the codex CLI logged in with a ChatGPT plan; SONNET calls use the "strong" model, HAIKU the "fast" one
#   openai_api   - the codex CLI with an OpenAI API key, in its own CODEX_HOME so the user's ChatGPT login is untouched
KEY = ROOT / "key.txt" if DATA == ROOT / "data" else DATA / "key.txt"
CODEX_API_HOME = DATA / "codex"  # inside data/: gitignored; holds the OpenAI key (auth.json) and nothing else of ours
PROVIDERS = ("claude_api", "claude_plan", "chatgpt_plan", "openai_api")
OPENAI_DEFAULT = {"strong": "gpt-6.2-sol", "fast": "gpt-6-luna"}


def api_key(): return KEY.read_text().strip() if KEY.exists() else ""


@functools.lru_cache(1)
def _client(key): return anthropic.Anthropic(api_key=key)


def settings(): return json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {}


def save_settings(**kw): SETTINGS.write_text(json.dumps(settings() | kw))


def backend(): return settings().get("backend") or ("claude_api" if api_key() else "claude_plan")
LOCK = threading.RLock()  # ponytail: one global lock, single local user; per-course locks if ever multi-user
RUNNING = set()           # (cid, chapter) expansions in flight

LEVEL_NAMES = ["unaware", "heard of it", "can follow along", "can do with help",
               "can do independently", "can teach it / edge cases"]
CHAPTER_CAP = 120_000     # chars of the current part kept in the (cached) tutor context

# ---------------------------------------------------------------- schemas

Kind = Literal["diagnostic", "recall", "explain", "application", "prediction",
               "find_flaw", "connect", "edge_case", "teach_back", "integrative"]


class Subskill(BaseModel):
    id: str
    name: str
    group: str
    description: str
    key_points: list[str]
    sections: list[str]
    prerequisites: list[str]


class PartMap(BaseModel):
    title: str
    summary: str
    subskills: list[Subskill]


class Grade(BaseModel):
    subskill_id: str
    verdict: Literal["correct", "partial", "incorrect"]
    unprompted: bool
    kind: Kind
    proposed_level: int
    note: str


class Placement(BaseModel):
    subskill_id: str
    level: int
    rationale: str


class TutorTurn(BaseModel):
    grades: list[Grade]
    placements: list[Placement]
    misconception: str
    message: str
    visual: str
    diagram_mermaid: str
    show_pages: list[int]
    focus_subskill_id: str
    question_subskill_id: str
    question_kind: Kind
    asks_question: bool


class Slide(BaseModel):
    title: str
    predict: str
    body: str
    visual: str
    figure_page: int


class Deck(BaseModel):
    slides: list[Slide]


class ProbeQ(BaseModel):
    subskill_id: str
    depth: Literal["basic", "deep"]
    question: str
    options: list[str]
    why: str


class Probe(BaseModel):
    questions: list[ProbeQ]


class Demo(BaseModel):
    title: str
    instructions: str
    html: str


class SheetProblem(BaseModel):
    title: str
    statement: str
    solution: str
    topics: list[str]


class Sheet(BaseModel):
    problems: list[SheetProblem]


class Lesson(BaseModel):
    markdown: str
    visual: str
    diagram_mermaid: str
    figure_pages: list[int]


# ---------------------------------------------------------------- storage

def cdir(cid):
    if not re.fullmatch(r"[0-9a-f]{10}", cid): raise HTTPException(404, "course not found")
    return DATA / cid


def write_json(p, obj):
    tmp = p.with_suffix(".tmp"); tmp.write_text(json.dumps(obj, ensure_ascii=False)); tmp.replace(p)  # atomic


def load(cid):
    p = cdir(cid) / "course.json"
    if not p.exists(): raise HTTPException(404, "course not found")
    c = json.loads(p.read_text())
    for ch in c["chapters"]:  # server restarted mid-expansion
        if ch["status"] == "expanding" and (cid, ch["id"]) not in RUNNING: ch["status"] = "new"
    return c


def save(c): write_json(cdir(c["id"]) / "course.json", c)
def load_doc(cid): return json.loads((cdir(cid) / "doc.json").read_text())
def save_doc(cid, doc): write_json(cdir(cid) / "doc.json", doc)


_IDX = {}


def search_index(cid):
    key = (cdir(cid) / "doc.json").stat().st_mtime
    if _IDX.get(cid, (None,))[0] != key: _IDX[cid] = (key, ingest.Index(load_doc(cid)))
    return _IDX[cid][1]


# ---------------------------------------------------------------- cost ledger + budget

BUDGET_LOCK = threading.Lock()
_spend = {"reserved": 0.0}  # worst-case cost of calls in flight


def month(ts=None): return time.strftime("%Y-%m", time.localtime(ts))


def ledger_rows():
    if not LEDGER.exists(): return []
    return [json.loads(ln) for ln in LEDGER.read_text().splitlines() if ln.strip()]


def budget(): return settings().get("monthly_budget", DEFAULT_BUDGET)


def spent_this_month():  # ponytail: re-reads the ledger each call (~1 KB per 5 calls); index it if it ever gets big
    m = month()
    return sum(r["usd"] for r in ledger_rows() if month(r["ts"]) == m)


def usd(model, i, o, cr, cw):
    p = HAIKU_LONG if model == HAIKU and i + cr + cw > 100_000 else PRICES[model]
    return (i * p[0] + o * p[1] + cr * p[2] + cw * p[3]) / 1e6


def reserve(model, system, messages, max_tokens):
    """Worst case for this call (every input token a 1h cache write, max output) must fit under the cap."""
    tokens = len(json.dumps(system, ensure_ascii=False) + json.dumps(messages, ensure_ascii=False)) / 2  # LaTeX: ~2 chars/token
    p = HAIKU_LONG if model == HAIKU and tokens > 100_000 else PRICES[model]
    est = (tokens * p[3] + max_tokens * p[1]) / 1e6
    with BUDGET_LOCK:
        spent, cap = spent_this_month(), budget()
        if spent + _spend["reserved"] + est > cap:
            raise HTTPException(402, f"Stopped to stay within your monthly budget: ${spent:.2f} of ${cap:.2f} spent "
                                     f"this month, and this request could cost up to ${est:.2f}. Raise the budget under "
                                     "Costs on the home page.")
        _spend["reserved"] += est
    return est


def _text(content):
    if isinstance(content, str): return content
    return "\n\n".join(b.get("text", "") for b in content)


def call_cli(model, schema, system, messages, op, cid, effort):
    """Same contract as call(), through the unmodified claude or codex CLI on the user's own plan."""
    sys_text = _text(system)
    if len(messages) == 1: prompt = _text(messages[0]["content"])
    else: prompt = "\n\n".join(f"<{m['role']}>\n{_text(m['content'])}\n</{m['role']}>" for m in messages) + \
        "\n\nReply as the assistant to the last user message."
    t0 = time.time()
    if backend() in ("chatgpt_plan", "openai_api"): return _run_codex(model, schema, sys_text, prompt, op, cid, effort, t0)
    with tempfile.NamedTemporaryFile("w", suffix=".txt") as sf:  # a whole part can exceed the argv limit
        sf.write(sys_text); sf.flush()
        return _run_cli(model, schema, sf.name, prompt, op, cid, effort, t0)


def strict_schema(s):
    """OpenAI structured outputs: every object closed, every property required, no defaults."""
    if isinstance(s, list): return [strict_schema(x) for x in s]
    if not isinstance(s, dict): return s
    props = s.get("properties")  # field names (a field can be called "title") are kept; only annotations are dropped
    s = {k: strict_schema(v) for k, v in s.items() if k not in ("default", "title", "properties")}
    if props is not None: s["properties"] = {k: strict_schema(v) for k, v in props.items()}
    if s.get("type") == "object" and "properties" in s:
        s["additionalProperties"] = False; s["required"] = list(s["properties"])
    return s


def log_plan(model, op, cid, t0, i, o, cr, cw):
    row = {"ts": time.time(), "model": model, "op": op, "course": cid, "in": i, "out": o, "cache_read": cr,
           "cache_write": cw, "secs": round(time.time() - t0, 1), "usd": 0.0, "plan": backend() != "openai_api"}
    if backend() == "openai_api": row["untracked"] = True  # billed by OpenAI to the key; prices for these models aren't known here
    with BUDGET_LOCK, LEDGER.open("a") as f: f.write(json.dumps(row) + "\n")


def _run_codex(model, schema, sys_text, prompt, op, cid, effort, t0):
    m = (settings().get("openai_models") or OPENAI_DEFAULT)["strong" if model == SONNET else "fast"]
    with tempfile.TemporaryDirectory() as d:  # empty dir: no AGENTS.md, nothing to read
        d = Path(d)
        (d / "sys.md").write_text(sys_text)
        (d / "schema.json").write_text(json.dumps(strict_schema(schema.model_json_schema())))
        try:
            r = subprocess.run(["codex", "exec", "-m", m, "-c", f"model_instructions_file={d / 'sys.md'}",
                                "-c", f"model_reasoning_effort={effort}", "--output-schema", str(d / "schema.json"),
                                "-o", str(d / "out.json"), "--sandbox", "read-only", "--skip-git-repo-check",
                                "--ephemeral", "--ignore-user-config", "--json", "-C", str(d), "-"],
                               input=prompt, capture_output=True, text=True, timeout=600,
                               env={**os.environ, "CODEX_HOME": str(CODEX_API_HOME)} if backend() == "openai_api" else None)
        except FileNotFoundError:
            raise HTTPException(500, "ChatGPT and OpenAI modes need the Codex CLI: npm install -g @openai/codex")
        except subprocess.TimeoutExpired:
            raise HTTPException(502, "Codex took over 10 minutes and was stopped. Retry.")
        try: out = json.loads((d / "out.json").read_text())
        except (OSError, json.JSONDecodeError):  # e.g. a rejected key: codex exits without an answer
            if re.search(r"401 Unauthorized|Incorrect API key|invalid_api_key", r.stdout + r.stderr):
                raise HTTPException(502, "OpenAI rejected the API key (401). Paste a valid key in Settings.")
            err = [l for l in (r.stdout + r.stderr).splitlines() if "error" in l.lower()]
            raise HTTPException(502, f"Codex gave no answer{': ' + err[-1][-300:] if err else ''}. Check Settings, then retry.")
    u = next((json.loads(l)["usage"] for l in r.stdout.splitlines()[::-1] if '"turn.completed"' in l), {})
    log_plan(m, op, cid, t0, u.get("input_tokens", 0), u.get("output_tokens", 0), u.get("cached_input_tokens", 0), 0)
    return schema.model_validate(out)


def _run_cli(model, schema, sys_file, prompt, op, cid, effort, t0):
    try:
        r = subprocess.run(["claude", "-p", "--model", model, "--system-prompt-file", sys_file,
                            "--json-schema", json.dumps(schema.model_json_schema()), "--effort", effort,
                            "--output-format", "json", "--tools", "", "--no-session-persistence", "--setting-sources", ""],
                           input=prompt, capture_output=True, text=True, timeout=600, cwd=tempfile.gettempdir())
        d = json.loads(r.stdout)
    except FileNotFoundError:
        raise HTTPException(500, "Subscription mode needs Claude Code: install it and run `claude` once to log in.")
    except (json.JSONDecodeError, subprocess.TimeoutExpired):
        raise HTTPException(502, "Claude Code gave no answer. Check `claude auth status`, then retry.")
    if d.get("is_error") or d.get("structured_output") is None:
        raise HTTPException(502, f"Claude Code: {str(d.get('result') or d.get('subtype'))[:300]}")
    u = d.get("usage", {})
    log_plan(model, op, cid, t0, u.get("input_tokens", 0), u.get("output_tokens", 0),
             u.get("cache_read_input_tokens", 0), u.get("cache_creation_input_tokens", 0))
    return schema.model_validate(d["structured_output"])


def call(model, schema, system, messages, op, cid=None, max_tokens=8000, effort="medium"):
    if backend() != "claude_api": return call_cli(model, schema, system, messages, op, cid, effort)
    if not api_key(): raise HTTPException(400, "No Anthropic API key. Add one in Settings, or pick a plan there.")
    est = reserve(model, system, messages, max_tokens)
    try:
        t0 = time.time()
        try: r = _client(api_key()).messages.parse(model=model, max_tokens=max_tokens, system=system, messages=messages,
                                               output_format=schema, output_config={"effort": effort})
        except anthropic.AuthenticationError: raise HTTPException(502, "Anthropic rejected the API key. Paste a valid one in Settings.")
        u = r.usage
        row = {"ts": time.time(), "model": model, "op": op, "course": cid, "in": u.input_tokens,
               "out": u.output_tokens, "cache_read": u.cache_read_input_tokens or 0,
               "cache_write": u.cache_creation_input_tokens or 0, "secs": round(time.time() - t0, 1)}
        row["usd"] = round(usd(model, row["in"], row["out"], row["cache_read"], row["cache_write"]), 6)
        with BUDGET_LOCK, LEDGER.open("a") as f: f.write(json.dumps(row) + "\n")
    finally:
        with BUDGET_LOCK: _spend["reserved"] -= est
    if r.stop_reason == "refusal":
        raise HTTPException(502, "The model declined this request. Try rephrasing.")
    if r.stop_reason == "max_tokens" or r.parsed_output is None:
        raise HTTPException(502, "The model's answer was cut off. Please retry.")
    return r.parsed_output


def course_costs():
    out = defaultdict(float)
    for r in ledger_rows(): out[r["course"]] += r["usd"]
    return out


# ---------------------------------------------------------------- reading one part at a time

EXPAND_PROMPT = """You are building one part of a learning path from a document. You see the outline of the whole
document and the full text of ONE part of it (sections marked [x12] Title). Break that part into 3-8 concrete
subskills a learner must master to genuinely understand it (fewer for short or narrow parts), grouped under 1-3
groups.
Rules:
- Order subskills as a learning path: foundations first. ids are "s1", "s2", ... in path order; prerequisites
  reference earlier ids of this part only.
- Each subskill is something you can *test* (a concept, method, result, argument or protocol), not a section title.
- key_points: 3-6 specific facts/ideas from the text that a master of the subskill knows.
- sections: the section ids (e.g. "x12") whose text covers it.
- Skip front matter, acknowledgements, reference lists and pure navigation text.
- title: a short name for this part (<= 6 words). summary: 2-3 sentences on what it covers."""


def outline(doc, chid=None):
    return "\n".join(f"{'>> ' if ch['id'] == chid else ''}{ch['title']}" + (part_tag(ch) if ch["appendix"] else "")
                     for ch in doc["chapters"])


def part_text(doc, chid, first=(), cap=CHAPTER_CAP):
    secs = [s for s in doc["sections"] if s["chapter"] == chid]
    if sum(len(s["text"]) for s in secs) > cap and first:  # too long: the sections being studied come first
        secs.sort(key=lambda s: s["id"] not in first)
    out, n = [], 0
    for s in secs:
        t = f"[{s['id']}] {s['title']}\n{s['text']}"
        if n + len(t) > cap: t = t[:max(0, cap - n)] + "\n[... truncated]"
        out.append(t); n += len(t)
        if n >= cap: break
    return "\n\n".join(out)


def run_ocr(cid, doc, chid):
    """Before mapping a part: pages with no text layer, broken glyphs ('di!erences') or mostly images get fast
    OCR (macOS Vision, <1 s/page). Math/figure pages are upgraded later by `upgrade_ocr`."""
    if doc["kind"] != "pdf" or ocr is None: return
    pages = sorted({p for s in doc["sections"] if s["chapter"] == chid for p in s["pages"]})
    todo = [p for p in pages if doc["pages"][p - 1]["needs_ocr"] and not doc["pages"][p - 1]["ocr"]]
    for p in todo:
        try: text = ocr.ocr_page(str(cdir(cid) / "source.pdf"), p - 1, "vision")
        except Exception as e: print(f"OCR failed on page {p}: {e}"); continue
        if text.strip(): doc["pages"][p - 1].update(text=text, ocr="vision")
    if todo:
        ingest.refresh_pdf_text(doc, chid)
        with LOCK: save_doc(cid, doc)


OCR_QUEUE = []
OCR_LOCK = threading.Lock()


def upgrade_ocr(cid, chid):
    """Background: re-read the part's math-heavy / figure / broken pages with OvisOCR2 (LaTeX math, tables,
    ~12 s/page, cached), so the tutor quotes formulas exactly. One worker; the part's text updates when done."""
    if ocr is None: return
    with OCR_LOCK:
        if (cid, chid) in OCR_QUEUE: return
        OCR_QUEUE.append((cid, chid))
        if len(OCR_QUEUE) > 1: return  # the running worker will get to it

    def work():
        while True:
            with OCR_LOCK:
                if not OCR_QUEUE: return
                cid_, chid_ = OCR_QUEUE[0]
            try:
                src = str(cdir(cid_) / "source.pdf")
                doc = load_doc(cid_)
                pages = sorted({p for s in doc["sections"] if s["chapter"] == chid_ for p in s["pages"]})
                with pymupdf.open(src) as d:
                    todo = [p for p in pages if doc["pages"][p - 1]["ocr"] != "ovis" and ocr.page_needs_ocr(d[p - 1])]
                done = {p: ocr.ocr_page(src, p - 1, "ovis") for p in todo}
                if done:
                    with LOCK:
                        doc = load_doc(cid_)
                        for p, t in done.items():
                            if t.strip(): doc["pages"][p - 1].update(text=t, ocr="ovis")
                        ingest.refresh_pdf_text(doc, chid_); save_doc(cid_, doc)
            except Exception as e:  # course deleted, model missing...: the text layer stays
                print(f"OCR upgrade stopped for {cid_}/{chid_}: {e}")
            with OCR_LOCK: OCR_QUEUE.pop(0)
    threading.Thread(target=work, daemon=True).start()


def expand_call(cid, chid):
    doc = load_doc(cid)
    run_ocr(cid, doc, chid)
    ch = next(x for x in doc["chapters"] if x["id"] == chid)
    user = (f"Document: {doc['title']}\nOutline (>> marks the part to map):\n{outline(doc, chid)}\n\n"
            f"<part title=\"{ch['title']}\">\n{part_text(doc, chid, cap=150_000)}\n</part>\n\nMap this part.")
    m = call(SONNET, PartMap, EXPAND_PROMPT, [{"role": "user", "content": user}], "map part", cid,
             max_tokens=12000, effort="low")
    return m.model_dump(), doc


def merge(c, chid, m, doc):
    """Add a mapped part's subskills to the course (ids are globalised as c3-s2)."""
    ch = chapter(c, chid)
    if ch["status"] == "ready": return
    secs = {s["id"]: s for s in doc["sections"] if s["chapter"] == chid}
    local = {s["id"] for s in m["subskills"]}
    for s in m["subskills"]:
        s["sections"] = [x for x in s["sections"] if x in secs] or list(secs)[:1]
        pages = sorted({p for x in s["sections"] for p in secs[x]["pages"]})
        figs = sorted({p for x in s["sections"] for p in secs[x]["figure_pages"]})
        s.update(id=f"{chid}-{s['id']}", chapter=chid, pages=pages, figure_pages=figs[:8],
                 prerequisites=[f"{chid}-{p}" for p in s["prerequisites"] if p in local])
        c["map"]["subskills"].append(s)
        c["levels"][s["id"]] = 0; c["evidence"][s["id"]] = []; c["mark"][s["id"]] = 0
    ch.update(status="ready", name=m["title"], summary=m["summary"], error="")
    if len(c["chapters"]) == 1: c["map"]["summary"] = m["summary"]
    if re.match(r"Pages \d", c["title"]): c["title"] = c["map"]["title"] = m["title"]  # scans: no title until read


def start_expand(c, chid):
    """Map a part in the background; the model call runs outside LOCK, then lock -> reload -> merge -> save."""
    ch = chapter(c, chid)
    if ch["status"] in ("ready", "expanding"): return
    ch["status"] = "expanding"; RUNNING.add((c["id"], chid))
    cid = c["id"]

    def work():
        try:
            m, doc = expand_call(cid, chid); err = ""
        except Exception as e:
            m, doc, err = None, None, str(getattr(e, "detail", "") or e)[:300]
        finally:
            RUNNING.discard((cid, chid))
        with LOCK:
            try: c2 = load(cid)
            except HTTPException: return  # course deleted meanwhile
            if m: merge(c2, chid, m, doc); upgrade_ocr(cid, chid)
            else: chapter(c2, chid).update(status="error", error=err)
            if m and c2.get("switch_to") == chid: activate(c2, chid)
            if m: snapshot(c2)
            save(c2)
        if m and c2["chapter"] == chid: prefetch_probe(cid)
        if m and c2.get("problems"): link_problems(cid, chid)
    threading.Thread(target=work, daemon=True).start()


# ---------------------------------------------------------------- the methodology, in code

def part_tag(ch): return " (reading material)" if ch.get("role") == "material" else " (appendix)"
def chapter(c, chid): return next(ch for ch in c["chapters"] if ch["id"] == chid)
def active(c): return [s for s in c["map"]["subskills"] if s["chapter"] == c["chapter"]]
def sub(c, sid): return next(s for s in c["map"]["subskills"] if s["id"] == sid)


def overall(c):
    """Mean progress over the main parts (unopened parts count as 0); appendices are optional."""
    main = [ch for ch in c["chapters"] if not ch["appendix"]] or c["chapters"]
    tot = 0
    for ch in main:
        ss = [s for s in c["map"]["subskills"] if s["chapter"] == ch["id"]]
        if ss: tot += sum(c["levels"][s["id"]] for s in ss) / (5 * len(ss))
    return round(100 * tot / len(main))


def snapshot(c):
    c["history"].append({"ts": time.time(), "overall": overall(c), "levels": dict(c["levels"])})


def set_level(c, sid, new, why, events):
    old = c["levels"][sid]
    new = max(0, min(5, new))
    if new == old: return
    c["levels"][sid] = new
    c["mark"][sid] = len(c["evidence"][sid])  # evidence for the next raise starts fresh
    events.append({"sid": sid, "from": old, "to": new, "why": why})


def apply_grade(c, g, events):
    """Strict evaluation rules from the skill. Pure state update; testable without the API."""
    sid = g["subskill_id"]
    if sid not in c["levels"]: return
    p = c.get("pending") or {}
    review = p.get("review", False) and p.get("sid") == sid
    if c.setdefault("told", {}).pop(sid, False):
        g = {**g, "unprompted": False}  # first answer after an explanation / lesson / "just tell me" is never unprompted
    if g.get("confidence") == "guess":
        g = {**g, "unprompted": False}  # a lucky guess isn't recall
    c["evidence"][sid].append({**g, "review": review, "ts": time.time()})
    lvl = c["levels"][sid]
    if c["phase"] == "final":
        if c.get("final_skip"): return  # this question was asked before the final began
        rank = ["incorrect", "partial", "correct"]
        worst = lambda a, b: b if a is None else min(a, b, key=rank.index)
        if g["kind"] == "integrative":
            c["integrative"] = worst(c["integrative"], g["verdict"])
            if g["verdict"] != "correct": c.setdefault("integrative_misses", []).append(sid)
        elif sid in {s["id"] for s in active(c)}: c["final_results"][sid] = worst(c["final_results"].get(sid), g["verdict"])
        return
    if p.get("sid") == sid and c["phase"] != "diagnostic" and not c.get("sheet"):  # misses in a row on the question just asked
        c["fail_streak"] = 0 if g["verdict"] == "correct" else c["fail_streak"] + 1
    if g["verdict"] == "incorrect" and review:
        set_level(c, sid, lvl - 1, "failed a spaced review", events); return
    since = c["evidence"][sid][c["mark"][sid]:]
    good = [e for e in since if e["verdict"] == "correct"]
    # Levels are earned: 2+ independent correct checks since the last change, one of them unprompted recall.
    if len(good) < 2 or not any(e["unprompted"] for e in good): return
    if lvl >= 4:
        kinds = {e["kind"] for e in good}
        if {"edge_case", "teach_back"} <= kinds: set_level(c, sid, 5, "handled an edge case and taught it back", events)
        return
    new = min(max(lvl + 1, g["proposed_level"]), lvl + 2, 4)
    set_level(c, sid, new, f"{len(good)} independent correct answers", events)


def next_focus(c):
    for s in active(c):
        if c["levels"][s["id"]] < c["target"]: return s["id"]
    return None


def next_chapter(c):
    """The next main part after the current one that isn't finished yet."""
    ids = [ch["id"] for ch in c["chapters"] if not ch["appendix"]]
    after = ids[ids.index(c["chapter"]) + 1:] if c["chapter"] in ids else ids
    return next((i for i in after + ids if not chapter(c, i)["done"] and i != c["chapter"]), None)


# Successive relearning (Rawson & Dunlosky): recall a topic correctly in one session, then again in later
# sessions spaced further apart; a miss means relearn it now and restart the ladder.
# ponytail: hand-set expanding ladder in days, not FSRS (its weights are fitted to flashcards, not to
# open questions like these). Fit per-learner intervals once there are months of review data.
INTERVALS = [1, 3, 7, 16, 35, 80]


def day(ts): return datetime.date.fromtimestamp(ts).toordinal()


def memory(ev):
    """(stage, due_day) of one topic from its graded answers. due_day None = never recalled correctly.
    Several correct answers on one day are one session; only an unprompted correct answer on or after the due
    day climbs the ladder. Any miss after that sends it back to 'relearn today'."""
    stage, due, relearn = 0, None, False
    for e in ev:
        d = day(e["ts"])
        if e["verdict"] != "correct":
            if due is not None: stage, due, relearn = 0, d, True
        elif due is None or relearn:
            stage, due, relearn = 0, d + INTERVALS[0], False
        elif d >= due and e["unprompted"]:
            stage = min(stage + 1, len(INTERVALS) - 1); due = d + INTERVALS[stage]
    return stage, due


def due_topics(c, now=None):
    """Topics due for review, most overdue first. The current part's topics are left to the teaching loop
    until the part is passed."""
    today = day(now or time.time())
    cur = c["chapter"] and not chapter(c, c["chapter"])["done"]
    out = []
    for s in c["map"]["subskills"]:
        if cur and s["chapter"] == c["chapter"]: continue
        _, due = memory(c["evidence"][s["id"]])
        if due is not None and due <= today: out.append((due, s["id"]))
    return [sid for _, sid in sorted(out)]


def review_candidate(c):
    """A due topic first; else the least-recently-tested practised one (any opened part, not the focus)."""
    due = [d for d in due_topics(c) if d != c["focus"]]
    if due: return due[0]
    best = None
    for s in c["map"]["subskills"]:
        sid = s["id"]; ev = c["evidence"][sid]
        if sid == c["focus"] or not ev or c["levels"][sid] < 2: continue
        if best is None or ev[-1]["ts"] < c["evidence"][best][-1]["ts"]: best = sid
    return best


# ---- step-by-step flow: assess -> (slides -> test round)* per topic -> final test, all derived from state
SKIP_SLIDES = 3   # a diagnostic placement at this level goes straight to the test (the diagnostic caps at 3)
ROUND_MISSES = 2  # misses within one test round that send the learner to re-explanation slides


def deck_todo(c, sid):
    """'new' | 'remedial' | None: which slides the learner must see before being tested on sid.
    Topics with answers but no entry (courses from before the slides) count as already taught."""
    t = c.get("todo", {})
    return t[sid] if sid in t else (None if c["evidence"].get(sid) else "new")


def round_misses(c, sid):
    ev = c["evidence"][sid]
    return sum(e["verdict"] != "correct" for e in ev[c.get("round", {}).get(sid, c["mark"][sid]):])


def stage(c):
    ph = c["phase"]
    if ph == "diagnostic": return "assess"
    if ph == "final": return "final"
    if c.get("practice"): return "practice"
    if c.get("sheet"): return "problem"
    if c.get("reviewing"): return "review"
    if c["focus"] and deck_todo(c, c["focus"]): return "learn"
    return "done" if ph == "complete" else "test"


def start_round(c, sid):
    """The learner finished the slides: test them from here (the first answer isn't unprompted recall)."""
    c.setdefault("todo", {})[sid] = None
    c.setdefault("round", {})[sid] = len(c["evidence"][sid])
    c["told"][sid] = True; c["fail_streak"] = 0


def would_reach_target(c, sid):
    """Would a fully correct answer now bring sid to the target? (Dry run of apply_grade on a copy.)"""
    d = {"levels": dict(c["levels"]), "evidence": {sid: list(c["evidence"][sid])}, "mark": dict(c["mark"]),
         "pending": c.get("pending"), "told": dict(c.get("told", {})), "phase": "teaching", "fail_streak": 0}
    apply_grade(d, {"subskill_id": sid, "verdict": "correct", "unprompted": True, "kind": "application",
                    "proposed_level": c["levels"][sid] + 1, "note": ""}, [])  # conservative: the smallest raise
    return d["levels"][sid] >= c["target"]


def after_test(c):
    """End of a graded test answer: move on when the topic is at target, re-explain when the round failed."""
    if c["phase"] != "teaching" or c.get("reviewing") or c.get("practice") or c.get("sheet") or not c["focus"]: return
    f = c["focus"]
    if c["levels"][f] >= c["target"]:
        c["focus"] = next_focus(c) or f
    elif round_misses(c, f) >= ROUND_MISSES:
        c.setdefault("todo", {})[f] = "remedial"


def advance_phase(c, events):
    if c["phase"] == "complete" and active(c) and next_focus(c):  # a review was failed: relearn the topic
        c["phase"] = "teaching"; c["focus"] = next_focus(c); events.append({"phase": "teaching"})
        c.setdefault("todo", {})[c["focus"]] = "remedial"
    elif c["phase"] == "teaching" and active(c) and next_focus(c) is None:
        c["phase"] = "final"; c["final_results"] = {}; c["integrative"] = None; c["final_skip"] = True
        c["integrative_misses"] = []
        events.append({"phase": "final"})
    elif c["phase"] == "final":
        ids = [s["id"] for s in active(c)]
        if all(i in c["final_results"] for i in ids) and c["integrative"]:
            failed = [i for i in ids if c["final_results"][i] != "correct"]
            if c["integrative"] != "correct":  # the integrative miss lands on the topics it was weak on
                weak = [i for i in ids if i in c.get("integrative_misses", [])] or [c["focus"] if c["focus"] in ids else ids[0]]
                failed += [i for i in weak if i not in failed]
            c["integrative_misses"] = []
            if not failed:
                c["phase"] = "complete"; chapter(c, c["chapter"])["done"] = True
                events.append({"phase": "complete"})
            else:
                for i in failed:
                    set_level(c, i, c["levels"][i] - 1, "missed in final assessment", events)
                    c.setdefault("todo", {})[i] = "remedial"
                c["phase"] = "teaching"; c["focus"] = next_focus(c) or c["focus"]
                events.append({"phase": "teaching"})


def place(c, levels, events):
    """Diagnostic result -> levels (capped at 3: 4+ must be earned), teaching phase, slides for the weak topics."""
    mine = {s["id"] for s in active(c)}
    for sid, lv in levels.items():
        if sid in mine: set_level(c, sid, min(lv, 3), "diagnostic placement", events)
    c["phase"] = "teaching"; events.append({"phase": "teaching"})
    c["focus"] = next_focus(c) or c["focus"]  # path order: the slides teach the first weak topic
    for sid in mine:
        c.setdefault("todo", {})[sid] = None if c["levels"][sid] >= SKIP_SLIDES else "new"
        c.setdefault("round", {})[sid] = len(c["evidence"][sid])
        c["mark"][sid] = len(c["evidence"][sid])  # levels are earned after placement: diagnostic answers don't count


# ---- placement check: multiple choice, graded in code. First a basic question per topic in path order (a missed
# one places everything that builds on it at 0 without asking), then deeper ones for the topics answered right.
PROBE_MAX = 10  # questions per part; parts have 3-8 topics, so every basic question fits
GOALS = {"exam": "pass an exam on it: precise definitions, standard problem types, working quickly",
         "deep": "understand it deeply: why things are true, how the ideas connect, intuition",
         "use": "use it in practice: applying it to real cases, judging when it applies"}


def probe_levels(c, pr, final=False):
    """sid -> placement level (None = still to ask). basic wrong 0, deep wrong 1, deep not asked 2, deep right 3.
    final: the check is over, so unasked questions settle (basic never asked -> 0, deep never asked -> 2)."""
    out, made = {}, {q["key"] for q in pr["qs"]}
    for s in active(c):
        sid = s["id"]; a = pr["answers"]
        if any(out.get(p) == 0 for p in s["prerequisites"]): out[sid] = 0; continue
        b, d = a.get(f"{sid}:basic"), a.get(f"{sid}:deep")
        if f"{sid}:basic" not in made: out[sid] = 0  # no question made for it: teach it
        elif b is None: out[sid] = 0 if final else None
        elif not b: out[sid] = 0
        elif f"{sid}:deep" not in made: out[sid] = None if pr.get("deep") == "pending" and not final else 2
        elif d is None: out[sid] = 2 if final else None
        else: out[sid] = 3 if d else 1
    return out


def probe_next(c, pr):
    """Key of the next question to ask, or None when placement is done (or the cap is reached)."""
    if len(pr["answers"]) >= PROBE_MAX: return None
    lv = probe_levels(c, pr)
    todo = [s["id"] for s in active(c) if lv[s["id"]] is None]
    return next((f"{x}:basic" for x in todo if f"{x}:basic" not in pr["answers"]), None) or \
        next((f"{x}:deep" for x in todo), None)


def probe_answer(c, pr, key, choice, confidence, events):
    """Grade one click. A right answer marked Guessing counts as not known. Untested topics at the cap start at 0."""
    q = next(q for q in pr["qs"] if q["key"] == key)
    right = choice == q["correct"] and confidence != "guess"
    pr["answers"][key] = right
    sid = key.split(":")[0]
    c["evidence"][sid].append({"subskill_id": sid, "verdict": "correct" if choice == q["correct"] else "incorrect",
                               "unprompted": False, "kind": "diagnostic", "proposed_level": 0, "note": q["why"],
                               "review": False, "confidence": confidence, "probe": True, "ts": time.time()})
    probe_finish(c, pr, events)
    return right, q["correct"]


def probe_finish(c, pr, events):
    """Nothing left to ask: place every topic of the part."""
    if pr["done"] or probe_next(c, pr) is not None: return False
    place(c, probe_levels(c, pr, final=True), events); pr["done"] = True
    advance_phase(c, events); snapshot(c)
    return True


# ---- mixed practice: problems that combine 1-3 learned topics, in familiar or new settings, adapted in code
PRACTICE_LADDER = [(1, 0), (1, 1), (2, 0), (2, 1), (3, 0), (3, 1)]  # (ideas combined, new setting?)


def practice_pool(c):
    """Topics that can be mixed in: at the target level, nothing left to teach, outside a final assessment."""
    if c["phase"] not in ("teaching", "complete"): return []
    return [s["id"] for s in c["map"]["subskills"]
            if c["levels"][s["id"]] >= c["target"] and c["evidence"][s["id"]] and not deck_todo(c, s["id"])]


def practice_targets(c, k, avoid=()):
    """Due topics first, then least recently answered; the last problem's topics go to the back of the queue."""
    pool = practice_pool(c); due = [d for d in due_topics(c) if d in pool]
    rest = sorted((x for x in pool if x not in due), key=lambda x: c["evidence"][x][-1]["ts"])  # least recent first
    order = due + rest
    return ([x for x in order if x not in avoid] + [x for x in order if x in avoid])[:k]


def practice_step(p, verdicts, confidence, helped):
    """One rung up the ladder after a clean, confident solve; one down after a miss. Hints and guesses hold."""
    if not verdicts: return
    if any(v == "incorrect" for v in verdicts): p["level"] = max(p["level"] - 1, 0)
    elif all(v == "correct" for v in verdicts) and not helped and confidence not in ("guess", "fairly"):
        p["level"] = min(p["level"] + 1, len(PRACTICE_LADDER) - 1)


def activate(c, chid):
    """Make a mapped part the current one: fresh parts start with a short diagnostic."""
    c["chapter"] = chid; c.pop("switch_to", None)
    ids = [s["id"] for s in active(c)]
    fresh = not any(c["evidence"][i] for i in ids)
    c.update(diag_count=0, fail_streak=0, pending=None, final_results={}, integrative=None)
    c["focus"] = next_focus(c) or ids[0]
    c["phase"] = ("complete" if chapter(c, chid)["done"] and next_focus(c) is None  # a forgotten topic reopens it
                  else "diagnostic" if fresh else "teaching")
    advance_phase(c, [])


METHOD = """You are a personal tutor taking the learner from their current level to genuine mastery of a document,
one part at a time, using the maieutic (Socratic) method: teach primarily by asking questions that force the
learner to reason, predict and explain - not by lecturing.

TEACHING LOOP
- Ask exactly ONE question per message, and end the message with it. No hints, example answers or teaching
  content after the question.
- Prefer questions that make the learner: predict an outcome, explain why, find the flaw in a plausible-but-
  wrong claim, apply an idea to a new case, or connect two ideas. Ground questions in the document's content.
- The app teaches each topic with short explanation slides, then you TEST it. Your feedback is 1-3
  sentences: what was right, what was missing or wrong. Do not lecture or re-teach at length: when a test
  round fails, the app shows re-explanation slides built from the learner's errors.
- Keep every message short enough to read on one screen (about 120 words plus the question).
- When the learner is right, occasionally play devil's advocate ("are you sure? what about X?").
- asks_question: true when the message ends with a question for the learner; false when the INSTRUCTION
  says to ask none. Use LaTeX ($...$) for math; write currency as \\$ (e.g. \\$60k).

VISUALS - REQUIRED whenever your message explains how something works (outside the diagnostic/final)
- visual: a 1-3 sentence brief for an animated diagram the app draws from an icon library (parties, servers,
  databases, keys, locks, shares, noise, data...). Use it for anything with parties exchanging messages, data
  flowing through steps, who-learns-what, system structure or comparisons (e.g. "Three users each send
  a request to a load balancer, which forwards each one to the least busy server; show what each server sees").
  Be specific about parties, messages and order, faithful to the document. If your message walks through a
  protocol, a pipeline, an algorithm's steps or who-knows-what, an empty visual is a mistake.
- diagram_mermaid: only for flowcharts, decision trees, timelines or concept hierarchies (keep labels short,
  quote labels with special characters). Never both visual and diagram_mermaid in one message.
- NEVER draw what the closing question asks the learner to work out: no visual during the diagnostic or the
  final assessment, and none that gives away the answer. Leave both "" otherwise.
- show_pages: physical PDF pages whose figure/table helps (PDF documents only).

EVALUATION - BE STRICT
- grades: grade ONLY the learner's latest message, one entry per subskill it gave evidence on. Empty if it
  contained no answer (greeting, command, question to you).
- A vague or partially-correct answer is "partial", never "correct". Probe until you know whether they
  understand. Do not attribute insight the learner did not actually express.
- unprompted = true only if they produced it from their own recall/reasoning, NOT right after being told the
  answer or given a strong hint.
- kind = the type of question that was answered. proposed_level = the level (0-5) you believe their overall
  performance on that subskill now shows. The app decides actual levels: raises need 2+ independent correct
  checks incl. one unprompted; level 5 needs an edge_case AND a teach_back answered correctly.
- Never flatter. "Not quite - why would X happen if Y were true?" beats "Great try!".
- misconception: one short sentence if the answer revealed a specific misconception, else "".
- note: one sentence on what the answer got right/missed (the learner sees it), in the learner's language.
- The learner may think out loud and may say how sure they were (<learner confidence="guess|fairly sure|sure">).
  Grade the reasoning they show, not only the final answer: name the specific step or assumption that went
  wrong. Grade correctness as usual whatever the confidence; the app applies the confidence rules.

Levels: 0 unaware, 1 heard of it, 2 can follow along, 3 can do with help, 4 can do independently,
5 can teach it / handle edge cases.

FIELDS: message = what the learner sees (markdown). focus_subskill_id = subskill you are working on.
question_subskill_id / question_kind = what your closing question tests. Never show subskill or section ids
(c1-s2, x12...) to the learner: always use names. Use the learner's language (if they write in Italian, answer
in Italian). Follow the INSTRUCTION in <tutor_state> each turn."""


def system_blocks(c, doc):
    lines = []
    for ch in c["chapters"]:
        mark = ">> " if ch["id"] == c["chapter"] else ""
        lines.append(f"{mark}PART {ch.get('name') or ch['title']}" + (part_tag(ch) if ch["appendix"] else "") +
                     ("" if ch["status"] == "ready" else " [not opened yet]"))
        for s in c["map"]["subskills"]:
            if s["chapter"] == ch["id"]:
                pg = f" (pages {s['pages'][0]}-{s['pages'][-1]}, figures {s['figure_pages']})" if s["pages"] else ""
                lines.append(f"  {s['id']} [{s['group']}] {s['name']}: {s['description']} Key points: "
                             f"{'; '.join(s['key_points'])}{pg} prereqs {s['prerequisites']}")
    head = (f"{METHOD}\n\nDOCUMENT: {c['title']}\n\nLEARNING PATH (parts in order; >> marks the current part; "
            "subskills only for opened parts):\n" + "\n".join(lines))
    first = set(sub(c, c["focus"])["sections"]) if c["focus"] else ()
    body = part_text(doc, c["chapter"], first)
    return [{"type": "text", "text": head},
            {"type": "text", "text": f"<current_part>\n{body}\n</current_part>",
             "cache_control": {"type": "ephemeral", "ttl": "1h"}}]


def instruction(c, command):
    ph = c["phase"]
    lv = ", ".join(f"{s['name']}: {c['levels'][s['id']]}/5" for s in active(c))
    ch = chapter(c, c["chapter"]); name = ch.get("name") or ch["title"]
    if command == "just tell me":
        return ("The learner asked 'just tell me': override Socratic mode for the pending question only. Give the "
                "answer clearly and concisely (fill `visual` if the answer involves parties, data flow or steps), then ask a NEW question that re-tests the "
                "same idea from a different angle. Grade nothing.")
    if c.get("sheet") and command == "just tell me":
        return ("The learner asked to see the solution of the problem from their sheet. Give the complete worked "
                "solution step by step (follow the reference solution if one is given, filling in its gaps), noting "
                "where their attempt went off if they made one. Ask NO question (asks_question=false). Grade nothing.")
    if command == "hint":
        n = c.get("hints", 1)
        step = ("Point at what to look at, or ask one smaller guiding question" if n == 1 else
                "Give the key step or idea they need, but still not the final answer, and mention that 'Just tell "
                "me' shows the full answer")
        return (f"The learner asked for hint {n} on the pending question. {step}. Do NOT give the answer and do not "
                "teach beyond the hint. Then repeat the same question (same question_subskill_id and question_kind). "
                "Grade nothing. No visual.")
    if command == "after final":
        if ph == "complete":
            nxt = next_chapter(c)
            more = (f"Then tell them the next part is '{chapter(c, nxt)['title']}' (a button to continue is shown) "
                    "and, meanwhile, offer one harder edge-case or teach-back question on this part."
                    if nxt else "This was the last part: offer harder edge-case/teach-back questions for level 5 "
                    "and end with one such question.")
            return (f"The learner PASSED the final assessment of the part '{name}' (levels: {lv}). Congratulate "
                    f"briefly (no flattery), summarise their weakest areas and the misconceptions they overcame. {more}")
        return (f"The final assessment is over and the learner did NOT pass every part; missed subskills were lowered "
                f"one level (now: {lv}). Summarise the gaps in 2-3 sentences and say re-explanation slides on them "
                "come next. Ask NO question (asks_question=false).")
    if command == "start" and ph == "diagnostic":
        intro = ("Session start. Briefly greet, say the document has been mapped into a learning path (shown in "
                 "the sidebar; longer documents are split into parts, opened one at a time)"
                 if not c["started"] else f"We are starting a new part: '{name}'. Introduce it in one sentence")
        return (f"{intro}, and say you'll start with a few questions, one at a time, to see what they already "
                "know. Then ask the FIRST diagnostic question (easy) on this part. Do not teach.")
    if ph == "diagnostic":
        n = c["diag_count"]
        if n >= 3:
            more = "You may ask at most one more diagnostic question, " if n < 5 else "Do NOT ask more diagnostic questions; "
            return (f"Diagnostic in progress ({n} questions asked). {more}or finish now: when finishing, fill "
                    "placements for EVERY subskill of the current part (levels 0-3; untested subskills that depend "
                    "on failed ones are 0-1), show the learner where they stand in 1-2 sentences, and say you'll "
                    "start with the first weak topic in path order. Ask NO question (asks_question=false): the app "
                    "shows explanation slides (or a test, for topics they already know) next.")
        return (f"Diagnostic in progress ({n} of 3-5 questions asked). Grade the answer, give at most one neutral "
                "sentence of acknowledgement (no teaching, no corrections yet), then ask the next diagnostic question, "
                "spanning easy to hard and different subskills of the current part. placements must be empty.")
    if ph == "final":
        left = [s["id"] for s in active(c) if s["id"] not in c["final_results"]]
        return (f"FINAL MIXED ASSESSMENT of the part '{name}'. No teaching, no hints, no visuals. Grade the answer, "
                f"then ask the next assessment question. Subskills still to assess (one question each): "
                f"{left or 'none'}. Integrative problem (question_kind='integrative', spanning several subskills) "
                f"done: {bool(c['integrative'])}. Ask the integrative problem last. If the learner just answered the "
                "integrative problem, say the assessment is complete without stating any levels or pass/fail (the "
                "app computes and shows them) and ask nothing else.")
    if c.get("sheet"):
        pb = problem(c, c["sheet"]["pid"]); names = "; ".join(f"{i} '{sub(c, i)['name']}'" for i in pb["topics"]) or "none"
        return ("PROBLEM FROM THE LEARNER'S OWN SHEET (in <sheet_problem>). Judge their latest message. If it fully "
                "solves the problem (every part), confirm in 1-2 sentences, point out any gap in rigour or a neater "
                "route, and ask NO question (asks_question=false). If not yet: do not reveal the solution; say what is "
                "right so far, name the step that is off or missing, give the smallest nudge, and ask them to "
                "continue (asks_question=true). Grade only the linked topics "
                f"({names}), only on what this message showed, partial progress as 'partial'; no grades if it showed "
                "nothing. No visual.")
    if c.get("practice"):
        pr = c["practice"]; prev = pr.get("targets") or []
        if command == "harder": pr["level"] = min(pr["level"] + 2, len(PRACTICE_LADDER) - 1)
        if command == "easier": pr["level"] = max(pr["level"] - 2, 0)
        k, novel = PRACTICE_LADDER[pr["level"]]
        tg = practice_targets(c, k, prev); pr["next"] = tg
        names = lambda ids: "; ".join(f"{i} '{sub(c, i)['name']}'" for i in ids)
        grade = (f"If the learner's message contains an answer, grade it: ONE grade per idea the problem needed "
                 f"({names(prev)}), each on whether THAT idea was recalled and used correctly, and give 1-3 sentences "
                 "of feedback: what was right and, if something was off, the step that was off and the right idea. "
                 if prev and command not in ("practice", "harder", "easier") else "Grade nothing. ")
        setting = ("a setting like the document's own examples" if not novel else
                   "a NEW setting or example the document doesn't use, so the learner has to recognise which ideas apply")
        return (f"MIXED PRACTICE. {grade}Then pose ONE new problem that can only be solved by recalling and using "
                f"{'these ideas together' if len(tg) > 1 else 'this idea'}: {names(tg)}. Use {setting}. Never name the "
                "topics or say which ideas apply: recognising them is part of the exercise. Solvable in a few minutes "
                "of thinking, answered in words or short math. No visual, no hints. "
                f"Set question_subskill_id={tg[0] if tg else ''} and question_kind={'integrative' if len(tg) > 1 else 'application'}.")
    if c.get("reviewing"):
        p = c.get("pending") or {}
        due = due_topics(c); nxt = [d for d in due if d != p.get("sid")]
        if due:
            sid = (nxt or due)[0]; s = sub(c, sid); left = len(due)
            last = ("If the answer is correct, the review session is over: say so in one sentence, then continue "
                    "with one question on the current focus. Otherwise " if not nxt else "If the answer was not correct, ")
            c["_review"] = sid
            return (f"REVIEW SESSION (spaced retrieval of earlier topics, {left} due). Grade the answer. {last}give the "
                    "right idea in 2-3 sentences, no visual. Then ask ONE recall question, answerable from memory, "
                    f"on {sid} '{s['name']}' (part '{chapter(c, s['chapter'])['title']}'), from a different angle "
                    f"than earlier questions on it. Set question_subskill_id={sid}. No hints.")
        c["reviewing"] = False
        return ("The review session is over. Grade the answer, say in one sentence how the review went, then continue "
                f"with one question on the current focus.")
    if ph == "complete":
        weak = sorted((s["id"] for s in active(c)), key=lambda k: c["levels"][k])[:3]
        return (f"The learner passed this part. Keep offering harder edge-case and teach-back questions for level 5 "
                f"(weakest: {weak}), one question per message.")
    f = c["focus"]; fs = sub(c, f) if f else None
    if command == "check":
        return (f"The learner just studied the explanation slides on {f} '{fs['name']}' (in <slides_shown>). Ask the "
                "FIRST test question on it: recall or explain-why, answerable from what the slides taught, no hints. "
                "Grade nothing.")
    if command == "next":
        return f"Ask the next test question on {f} '{fs['name']}'. Grade nothing."
    parts = []
    if command == "focus":
        parts.append(f"The learner chose to work on {c['focus']} '{sub(c, c['focus'])['name']}' now. Briefly "
                     "acknowledge, then start on it.")
    if command in ("harder", "easier"):
        parts.append(f"The learner asked for {command} questions. Adjust immediately and ask a new question.")
    p = c.get("pending") or {}
    if f and p.get("sid") == f and not p.get("review"):
        parts.append(f"TEST of {f} '{fs['name']}'. Grade the answer and give 1-3 sentences of feedback, no visual.")
        if round_misses(c, f) + 1 >= ROUND_MISSES:
            parts.append("If this answer is NOT fully correct, this test round failed: say briefly what went wrong, "
                         "that a short re-explanation follows, and ask NO question (asks_question=false).")
        else:
            parts.append("If this answer is NOT fully correct: do not reveal the right answer. In 1-2 sentences say "
                         "which step or claim is off and give the smallest nudge that lets them fix it, then ask them "
                         "to try the SAME question again (same question_kind). The grade's note must not give the "
                         "answer away either.")
        if would_reach_target(c, f):
            parts.append("If this answer IS fully correct, the topic is done: confirm in one sentence, say the next "
                         "topic follows, and ask NO question (asks_question=false).")
        parts.append(f"If it is fully correct, ask ONE new test question on {f}, of a different kind than the last "
                     "ones (apply to a new case, explain why, spot the flaw in a claim, predict).")
    rev = review_candidate(c)
    if rev and c["q_count"] % 4 == 3 and command not in ("focus", "harder", "easier", "hint"):
        parts.append(f"SPACED REVIEW: after grading, ask an unannounced review question on {rev} (do not say it is a "
                     f"review). Set question_subskill_id={rev}.")
        c["_review"] = rev
    if not parts:
        parts.append("Continue the teaching loop on the current focus.")
    return " ".join(parts)


def state_block(c, command):
    rows = []
    for s in active(c):
        ev = c["evidence"][s["id"]][c["mark"][s["id"]]:]
        cnt = {v: sum(e["verdict"] == v for e in ev) for v in ("correct", "partial", "incorrect")}
        rows.append(f"  {s['id']} {s['name']}: {c['levels'][s['id']]}/5 (since last level change: {cnt})")
    diff = {-2: "much easier", -1: "easier", 0: "normal", 1: "harder", 2: "much harder"}[c["difficulty"]]
    p = c.get("pending") or {}
    mis = "; ".join(m["text"] for m in c["misconceptions"][-5:]) or "none"
    goal = f"learner's goal: {GOALS[c['goal']]}\n" if c.get("goal") in GOALS else ""
    return (f"<tutor_state>\n{goal}phase: {c['phase']} | target level: {c['target']} | difficulty: {diff}\n"
            f"current part skill map:\n" + "\n".join(rows) +
            f"\ncurrent focus: {c['focus']}\nlast question tested: {p.get('sid')} ({p.get('kind')})\n"
            f"consecutive failed attempts: {c['fail_streak']}\nrecent misconceptions: {mis}\n"
            f"INSTRUCTION: {instruction(c, command)}\n</tutor_state>")


def related(c, doc, query, focus_sections=()):
    """Localized search over the document graph: first the definitions/results the focus sections \\ref in
    OTHER parts (one hop on the ref edges, the passage around the \\label), then BM25 matches on what's being
    discussed. Never the whole file."""
    own = {s["id"] for s in doc["sections"] if s["chapter"] == c["chapter"]}
    secs = {s["id"]: s for s in doc["sections"]}
    owner = {lb: s["id"] for s in doc["sections"] for lb in s["labels"]}
    out, seen = [], set()
    for sid in focus_sections:
        for lb in re.findall(r"\\(?:ref|cref|Cref|eqref|autoref)\{([^}]+)\}", secs[sid]["text"] if sid in secs else ""):
            for one in lb.split(","):
                tgt = owner.get(one.strip())
                if not tgt or tgt in own or one in seen or len(out) >= 2: continue
                if re.match(r"(ch|chap|sec|subsec|app|part):", one.strip()): continue  # want defs/theorems, not chapter intros
                seen.add(one); t = secs[tgt]["text"]; i = t.find("\\label{" + one.strip())
                out.append((secs[tgt]["title"], t[max(0, i - 400):i + 1100]))
    for sid, t, score in search_index(c["id"]).search(query, k=2, exclude=own):
        if score > 6 and len(out) < 3: out.append((secs[sid]["title"], t[:1500]))
    return "".join(f"<related_passage section=\"{ti}\">\n{t}\n</related_passage>\n" for ti, t in out)


def turn(c, text, command=None, confidence=None):
    events = []
    c["hints"] = c.get("hints", 0) + 1 if command == "hint" else 0
    if command in ("harder", "easier") and not c.get("practice"):  # in practice they move the practice ladder
        c["difficulty"] = max(-2, min(2, c["difficulty"] + (1 if command == "harder" else -1)))
    c.pop("_review", None)
    if command == "review" and c["phase"] in ("teaching", "complete"): c["reviewing"] = True
    elif command and command != "hint": c["reviewing"] = False  # a hint keeps the review going
    if command == "practice":
        c["practice"] = {"level": 0, "targets": [], "helped": False}; c["reviewing"] = False
        for x in practice_pool(c): c["told"].pop(x, None)  # help given on earlier questions doesn't carry over
    elif command and command not in ("hint", "just tell me", "harder", "easier"): c.pop("practice", None)
    if command and command not in ("hint", "just tell me", "harder", "easier"): c.pop("sheet", None)
    if command == "check" and c["focus"]: start_round(c, c["focus"])
    learner = text.strip() or {"review": "(start a review of due topics)", "check": "(finished the slides: test me)",
                               "next": "(next question)","start": "(session start)", "harder": "harder", "easier": "easier",
                               "just tell me": "just tell me", "focus": "(switched focus)",
                               "after final": "(final assessment finished)", "hint": "(hint, please)"}.get(command, "")
    doc = load_doc(c["id"])
    f = sub(c, c["focus"])
    practicing = bool(c.get("practice")); sheet = c.get("sheet")
    reviewing = c.get("reviewing", False) or practicing or bool(sheet)  # both work from earlier topics, not the current part
    state = state_block(c, command)  # sets c["_review"] when the closing question is a review
    # ground the review: the source of the topic being asked and of the one just answered
    grounding = {x for x in (c.get("_review"), (c.get("pending") or {}).get("sid")) if x}
    if practicing: grounding = set(c["practice"].get("targets", [])) | set(c["practice"].get("next", []))
    if sheet: grounding = set(problem(c, sheet["pid"])["topics"])
    grounding = {x for x in grounding if reviewing or sub(c, x)["chapter"] != c["chapter"]}
    cap = 3000 if practicing or sheet else 6000  # ponytail: up to 6 sources in practice, so each is trimmed
    extra = "".join(f"<review_topic_source topic=\"{sub(c, x)['name']}\">\n{subskill_text(doc, sub(c, x), cap)}\n"
                    "</review_topic_source>\n" for x in sorted(grounding))
    shown = [d for k, d in c.get("decks", {}).items() if k.split(":")[0] == c["focus"]][-2:]
    if sheet:
        pb = problem(c, sheet["pid"])
        extra += (f"<sheet_problem title=\"{pb['title']}\">\n{pb['statement']}\n</sheet_problem>\n" +
                  (f"<reference_solution>\n{pb['solution']}\n</reference_solution>\n" if pb["solution"] else ""))
    if shown and not reviewing:
        extra += "<slides_shown>\n" + "\n\n".join(slide_text(x) for d in shown for x in d["slides"]) + "\n</slides_shown>\n"
    if not reviewing: extra += related(c, doc, f"{learner} {f['name']} {' '.join(f['key_points'])}", f["sections"])
    history = [{"role": m["role"], "content": m["api"]} for m in c["chat"][-40:] if m.get("api")]
    if history and history[0]["role"] == "assistant":
        history = history[1:]
    tag = f'<learner confidence="{CONFIDENCE[confidence]}">' if confidence in CONFIDENCE else "<learner>"
    msgs = history + [{"role": "user", "content": extra + state + f"\n{tag}\n{learner}\n</learner>"}]
    system = system_blocks(c, doc)
    if reviewing: system = system[:1]  # review turns don't need (or pay to cache) the current part's text
    t = call(SONNET, TutorTurn, system, msgs, "problem turn" if sheet else "practice turn" if practicing else "review turn" if reviewing else "tutor turn", c["id"])

    old_pending = c.get("pending"); old_q = (old_pending or {}).get("sid")
    if command in ("just tell me", "hint"):
        helped = {old_q} | (set(c["practice"].get("targets", [])) if practicing else set()) | \
            (set(problem(c, sheet["pid"])["topics"]) if sheet else set())
        if sheet: sheet["helped"] = True
        for x in helped - {None}: c["told"][x] = True  # the answer after help isn't unprompted
        if practicing: c["practice"]["helped"] = True
        if command == "just tell me": c["fail_streak"] = 0
    else:
        if sheet:  # a sheet problem grades only its linked topics, and only ones already taught
            ok = {x for x in problem(c, sheet["pid"])["topics"]
                  if sub(c, x)["chapter"] in c["started"] + [c["chapter"]] and c["levels"][x] >= 1}
            t.grades = [g for g in t.grades if g.subskill_id in ok]
        for g in t.grades: apply_grade(c, {**g.model_dump(), "confidence": confidence}, events)
        if practicing and command is None:
            pr = c["practice"]
            practice_step(pr, [g.verdict for g in t.grades if g.subskill_id in pr["targets"]], confidence, pr["helped"])
        if command is None and old_q and stage(c) == "test" and any(g.subskill_id == old_q and g.verdict != "correct" for g in t.grades):
            c["told"][old_q] = True  # they got a nudge: the retry isn't unprompted
    if c["fail_streak"] >= 2 and old_q:  # second miss in a row: the tutor was told to explain directly this turn
        c["told"][old_q] = True; c["fail_streak"] = 0
    c.pop("final_skip", None)
    if c.get("reviewing") and not due_topics(c): c["reviewing"] = False
    if t.misconception.strip():
        c["misconceptions"].append({"sid": c["focus"], "text": t.misconception.strip(), "ts": time.time()})
    if confidence == "sure" and command != "hint":  # confident errors are the ones worth fixing first
        for g in t.grades:
            if g.verdict == "incorrect":
                c["misconceptions"].append({"sid": g.subskill_id, "confident": True, "ts": time.time(),
                                            "text": f"CONFIDENTLY WRONG on {sub(c, g.subskill_id)['name'] if g.subskill_id in c['levels'] else g.subskill_id}. What they missed: {g.note}"})
    if command == "start" and c["chapter"] not in c["started"]: c["started"].append(c["chapter"])
    mine = {s["id"] for s in active(c)}
    if c["phase"] == "diagnostic":
        if t.placements:
            place(c, {p.subskill_id: p.level for p in t.placements}, events)
        else:
            c["diag_count"] += 1
    elif t.focus_subskill_id in mine and command not in ("focus", "check", "next") and stage(c) not in ("test", "practice", "problem"):
        c["focus"] = t.focus_subskill_id
    if t.grades and command != "just tell me": after_test(c)
    if not sheet: advance_phase(c, events)  # never switch to the final mid-problem; the next turn does it
    if c["phase"] == "final" and (nxt := next_chapter(c)) and chapter(c, nxt)["status"] == "new":
        start_expand(c, nxt)  # prefetch the next part while the learner takes the final
    if c["phase"] != "diagnostic" and command != "hint": c["q_count"] += 1
    qsid = t.question_subskill_id if t.question_subskill_id in c["levels"] else c["focus"]
    if qsid != old_q or command == "focus" or any("phase" in e for e in events): c["fail_streak"] = 0
    c["pending"] = {"sid": qsid, "kind": t.question_kind, "review": c.get("_review") == qsid}
    if sheet and c.get("sheet"):  # how the learner's own problem went
        pb = problem(c, sheet["pid"])
        if command == "just tell me": pb["status"] = "shown"
        elif command != "hint" and not t.asks_question:
            pb["status"] = "solved with help" if sheet["helped"] else "solved"
        elif pb["status"] == "new": pb["status"] = "attempted"
        if pb["status"] in ("solved", "solved with help", "shown"): c["pending"] = None; c.pop("sheet", None)
    if c.get("practice"):
        pr = c["practice"]
        if command not in ("hint", "just tell me") and t.asks_question:
            pr["targets"] = pr.get("next") or pr["targets"]; pr["helped"] = False
        pr.pop("next", None)
        if len(practice_pool(c)) < 2: c.pop("practice")
    if command == "hint" and old_pending: c["pending"] = old_pending  # same question, asked again
    if (not t.asks_question and command != "hint") or stage(c) == "learn": c["pending"] = None  # nothing open: slides or a button come next
    c.pop("_review", None)
    if events: snapshot(c)

    now = time.time()
    c["chat"].append({"role": "user", "content": text.strip(), "command": command, "ts": now,
                      "api": f"<learner>\n{learner}\n</learner>"})
    quiet = c["phase"] in ("diagnostic", "final") or reviewing or command in ("check", "next") or any(e.get("phase") == "final" for e in events)
    explained(c, t.visual, quiet)
    pages = [p for p in t.show_pages if 1 <= p <= c["pages"]][:3]
    c["chat"].append({"role": "assistant", "content": t.message, "diagram": "" if quiet else t.diagram_mermaid.strip(),
                      "visual": "" if quiet else t.visual.strip(), "focus": c["focus"], "pages": pages,
                      "events": events, "grades": [g.model_dump() for g in t.grades], "ts": now, "api": t.message})
    return c


def slide_text(x):
    """A slide as the tutor sees it, with the learner's prediction (made before reading it) when there is one.
    Predictions are context for the test, never graded."""
    pred = (f"\n(Before this slide the learner was asked: {x['predict']}\nTheir prediction: {x['prediction']})"
            if x.get("predict") and x.get("prediction") else "")
    return f"## {x['title']}\n{x['body']}{pred}"


def explained(c, visual, quiet):
    """A message that walks through the idea with a visual is an explanation: the next answer isn't unprompted."""
    if visual.strip() and not quiet and c["focus"]: c["told"][c["focus"]] = True


def new_course(cid, filename, doc):
    return {"id": cid, "filename": filename, "kind": doc["kind"], "title": doc["title"],
            "pages": len(doc.get("pages", [])), "macros": doc["macros"], "created": time.time(),
            "chapters": [{"id": ch["id"], "title": ch["title"], "appendix": ch["appendix"], "chars": ch["chars"], "role": ch.get("role"),
                          "status": "new", "name": "", "summary": "", "done": False, "error": ""}
                         for ch in doc["chapters"]],
            "chapter": None, "started": [], "map": {"title": doc["title"], "summary": "", "subskills": []},
            "levels": {}, "evidence": {}, "mark": {}, "phase": "diagnostic", "focus": None,
            "target": 4, "difficulty": 0, "diag_count": 0, "q_count": 0, "fail_streak": 0,
            "final_results": {}, "integrative": None, "misconceptions": [], "chat": [], "history": [],
            "lessons": {}, "pending": None, "told": {}}


# ---------------------------------------------------------------- lessons & scenes

LESSON_PROMPT = """Write a clear, well-structured explanation of ONE subskill of the document below, for a learner.
- Markdown with short sections (## headings), concrete examples from the document, and intuition before detail.
- 300-600 words. LaTeX ($...$) for math; write currency as \\$ (e.g. \\$60k). End with a "Key takeaways" bullet list.
- visual: a 1-3 sentence brief for an animated diagram drawn from an icon library (parties, servers, databases,
  keys, shares, noise, data...) whenever the idea involves parties exchanging things, data flowing through
  steps, who learns what, or a structure/comparison. Be specific and faithful to the text. "" if not useful.
- diagram_mermaid: only for flowcharts/decision trees/timelines/hierarchies, and only if visual is "".
  Keep labels short; wrap labels containing punctuation in double quotes. "" if not useful.
- figure_pages: physical pages of the PDF whose figures/tables illustrate this (from the provided list only).
- Do not quiz the learner here; questions happen in the tutoring chat."""


def subskill_text(doc, s, cap):
    secs = {x["id"]: x for x in doc["sections"]}
    return "\n\n".join(f"[{x}] {secs[x]['title']}\n{secs[x]['text']}" for x in s["sections"] if x in secs)[:cap]


def make_lesson(c, sid):
    s = sub(c, sid)
    user = (f"Subskill: {s['name']}\n{s['description']}\nKey points: {s['key_points']}\nFigure pages available: "
            f"{s['figure_pages']}\n" + (f"Learner's goal: {GOALS[c['goal']]}\n" if c.get("goal") in GOALS else "") +
            f"\n<document_excerpt>\n{subskill_text(load_doc(c['id']), s, 80_000)}\n</document_excerpt>")
    out = call(HAIKU, Lesson, LESSON_PROMPT, [{"role": "user", "content": user}], "lesson", c["id"], effort="low").model_dump()
    out["figure_pages"] = [p for p in out["figure_pages"] if p in s["figure_pages"] or p in s["pages"]][:4]
    if out["visual"].strip(): out["diagram_mermaid"] = ""
    return out


def make_scene(cid, brief, sid, said=""):
    c = load(cid)
    src = subskill_text(load_doc(cid), sub(c, sid), 14_000) if sid in c["levels"] else ""
    user = (f"<excerpt>\n{src}\n</excerpt>\n\n<explanation_it_illustrates>\n{said[:4000]}\n</explanation_it_illustrates>\n\n"
            f"Visual brief: {brief}")
    s = call(SCENE_MODEL, scene.Scene, scene.SCENE_PROMPT, [{"role": "user", "content": user}], "scene", cid,
             max_tokens=6000, effort="low")
    return scene.validate_scene(s.model_dump())


DECK_PROMPT = """Teach ONE topic of a document as a short slide deck, one idea per slide, for a learner who will be
tested on it right after.
- 3-6 slides. Each slide: a title (max 8 words) and a body of AT MOST 60 words in markdown: one key idea,
  intuition before formalism, at most one display formula ($$...$$, LaTeX; write currency as \\$). Short
  bullets beat paragraphs. It must fit on one screen.
- visual: a 1-2 sentence brief for an animated diagram (parties, servers, databases, keys, shares, noise, data
  flows, who learns what, comparisons), drawn from an icon library. Use it on AT MOST 2 slides, where a picture
  explains better than words. "" otherwise.
- figure_page: a physical PDF page whose figure/table helps (from the list given only), else 0.
- predict: on 1-2 slides only (never the first or the recap), one short question the learner tries to answer
  BEFORE that slide is shown: they can reason it out from the earlier slides or common sense, and this slide's
  body then answers it (e.g. "What do you expect happens to X if we double Y?"). The title must not give the
  answer away. "" on every other slide.
- The last slide recaps the 2-3 things the learner must be able to explain.
- Be faithful to the document; use its notation. Apart from predict, never quiz on the slides."""

REMEDIAL = """This is a RE-EXPLANATION. The learner was tested and got things wrong (their errors are below).
Build the deck around those errors: start from what they got wrong, explain the right idea from a different
angle than before (new example or analogy, the document's own notation), and contrast it with the mistake."""


def make_deck(c, sid, kind):
    s = sub(c, sid)
    user = (f"Topic: {s['name']}\n{s['description']}\nKey points: {s['key_points']}\nFigure pages available: "
            f"{s['figure_pages']}\n" + (f"Learner's goal: {GOALS[c['goal']]}\n" if c.get("goal") in GOALS else "") +
            f"\n<document_excerpt>\n{subskill_text(load_doc(c['id']), s, 40_000)}\n</document_excerpt>")
    if kind == "remedial":
        ev = c["evidence"][sid]
        errs = [e["note"] for e in ev[-8:] if e["verdict"] != "correct" and e.get("note")]
        mis = [m["text"] for m in c["misconceptions"] if m["sid"] == sid][-4:]
        before = [x["title"] for k, d in c.get("decks", {}).items() if k.split(":")[0] == sid for x in d["slides"]]
        user += (f"\n\n{REMEDIAL}\n<errors>\n" + "\n".join(f"- {x}" for x in errs + mis) +
                 f"\n</errors>\nSlides they already saw (don't repeat them): {before}")
    d = call(DECK_MODEL, Deck, DECK_PROMPT, [{"role": "user", "content": user}], "slides", c["id"],
             max_tokens=4000, effort="low").model_dump()
    d["slides"] = d["slides"][:6]
    seen = asked = 0
    for i, x in enumerate(d["slides"]):  # ponytail: hard cap of 2 drawn visuals per deck (~$0.03 each)
        if x["visual"].strip(): seen += 1
        if seen > 2: x["visual"] = ""
        if x["predict"].strip(): asked += 1
        if asked > 2 or i == 0: x["predict"] = ""  # at most 2 predictions, never before the first slide
        if x["figure_page"] not in s["figure_pages"] + s["pages"]: x["figure_page"] = 0
    return d


class FixReq(BaseModel):
    code: str
    error: str


class Diagram(BaseModel):
    mermaid: str


# ---------------------------------------------------------------- HTTP

app = FastAPI()


def public(c, costs=None):
    out = {k: v for k, v in c.items() if k not in ("chat", "probe", "demos", "problems")}  # answer keys, demo pages
    out["demos"] = list(c.get("demos", {}))
    out["problems"] = [{k: v for k, v in p.items() if k != "solution"} for p in c.get("problems", [])]
    out["chat"] = [{k: v for k, v in m.items() if k != "api"} for m in c["chat"]]
    out["overall"] = overall(c)
    out["cost"] = round((costs or course_costs())[c["id"]], 4)
    out["level_names"] = LEVEL_NAMES
    out["next_chapter"] = next_chapter(c) if c["phase"] == "complete" else None
    out["due"] = due_topics(c)
    out["stage"] = stage(c)
    out["practice_pool"] = len(practice_pool(c))
    out["probe_on"] = probe_on(c)
    out["deck"] = deck_todo(c, c["focus"]) if c["focus"] else None
    out["schedule"] = {sid: memory(ev)[1] and (memory(ev)[1] - day(time.time())) for sid, ev in c["evidence"].items()}
    for ch in out["chapters"]:  # what opening a part costs: its text in, ~3k tokens out (Sonnet)
        ch["estimate"] = round(usd(SONNET, min(ch["chars"], 150_000) / 2.2, 2000, 0, 0), 3)  # measured: ~2 chars/token
    return out


@app.get("/")
def index(): return FileResponse(ROOT / "static" / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/static/{name}")
def static(name: str):
    p = ROOT / "static" / name
    if not re.fullmatch(r"[\w.-]+", name) or not p.is_file(): raise HTTPException(404)
    return FileResponse(p, headers={"Cache-Control": "no-cache"})


@app.get("/api/courses")
def list_courses():
    out, costs = [], course_costs()
    for p in sorted(DATA.glob("*/course.json"), key=lambda p: -p.stat().st_mtime):
        c = json.loads(p.read_text())
        if c["map"]["subskills"]:
            out.append({"id": c["id"], "title": c["title"], "filename": c["filename"], "overall": overall(c),
                        "phase": c["phase"], "parts": len(c["chapters"]), "due": len(due_topics(c)), "cost": round(costs[c["id"]], 4)})
    return out


@app.post("/api/courses")
def create_course(files: list[UploadFile] = File(...), roles: str | None = Form(None), name: str | None = Form(None)):
    """One document (roles omitted), or several files each marked lecture / material / exercises (roles: a JSON
    list aligned with files: names can repeat across folders)."""
    items, total = [], 0
    for f in files:
        data = f.file.read(); total += len(data)
        if total > 300_000_000: raise HTTPException(413, "Upload is too large (300 MB max).")
        items.append(((f.filename or "file").lstrip("/"), data))
    sheets, pdf = [], None
    try:
        if roles:
            rl = json.loads(roles)
            if len(rl) != len(items) or not set(rl) <= {"lecture", "material", "exercises"}: raise ValueError("bad roles")
            sheets = [(n, sheet_text(n, d)) for (n, d), r in zip(items, rl) if r == "exercises"]  # fail early, not later
            doc, pdf = ingest.combine([(n, d, r) for (n, d), r in zip(items, rl) if r != "exercises"])
        else:
            raw = dict(items)
            doc = ingest.parse(raw)
            if doc["kind"] == "pdf": pdf = next(v for k, v in raw.items() if k.lower().endswith(".pdf"))
    except HTTPException: raise
    except Exception as e:
        raise HTTPException(400, f"Couldn't read that upload: {e}")
    if doc["kind"] == "pdf" and ocr is None and sum(len(p["text"]) for p in doc["pages"]) < 200:
        raise HTTPException(400, "This PDF has no text layer and local OCR isn't installed - run ./run.sh.")
    cid = uuid.uuid4().hex[:10]
    d = cdir(cid); d.mkdir()
    try:
        if pdf: (d / "source.pdf").write_bytes(pdf)  # several PDFs: merged, so page numbers match the doc
        save_doc(cid, doc)
        fname = name or (files[0].filename.split("/")[0] if len(files) > 1 else files[0].filename)
        c = new_course(cid, (fname or "document").strip()[:120], doc)
        if name and name.strip(): c["title"] = c["map"]["title"] = name.strip()[:120]  # the learner named the course
        if sheets:
            (d / "sheets").mkdir()
            for i, (n, t) in enumerate(sheets): (d / "sheets" / f"{i}.txt").write_text(t)
            c["sheets"] = [{"name": n, "status": "reading", "error": ""} for n, _ in sheets]
        first = next(ch["id"] for ch in doc["chapters"] if not ch["appendix"])
        m, doc = expand_call(cid, first)  # only the first part is mapped now; the rest when opened
        merge(c, first, m, doc); activate(c, first); snapshot(c)
        save(c)
        if doc["kind"] == "pdf": upgrade_ocr(cid, first)
    except Exception:
        shutil.rmtree(d, ignore_errors=True); raise
    prefetch_probe(cid)
    if sheets: read_sheets(cid)
    return public(c)


@app.get("/api/courses/{cid}")
def get_course(cid: str):
    c = load(cid)
    if any(x["status"] == "reading" for x in c.get("sheets", [])): read_sheets(cid)  # resumes after a restart; no-op if running
    if c["kind"] == "pdf" and c["chapter"]: upgrade_ocr(cid, c["chapter"])  # resumes after a restart (pages are cached)
    return public(c)


@app.delete("/api/courses/{cid}")
def delete_course(cid: str):
    with LOCK: load(cid); shutil.rmtree(cdir(cid)); return {"ok": True}


CONFIDENCE = {"guess": "guess", "fairly": "fairly sure", "sure": "sure"}


class TurnReq(BaseModel):
    text: str = ""
    command: str | None = None
    confidence: Literal["guess", "fairly", "sure"] | None = None
    focus: str | None = None
    target: int | None = None
    chapter: str | None = None


@app.post("/api/courses/{cid}/turn")
def post_turn(cid: str, req: TurnReq):
    with LOCK:
        c = load(cid)
        if req.command not in (None, "start", "harder", "easier", "just tell me", "focus", "after final", "review", "check", "next", "hint", "practice", "end practice", "problem", "end problem"):
            raise HTTPException(400, "unknown command")
        if c.get("sheet") and req.command in ("harder", "easier"):
            raise HTTPException(409, "Harder/Easier don't apply to a problem from your sheet.")
        if req.command == "problem":
            if not any(p["id"] == req.focus for p in c.get("problems", [])): raise HTTPException(400, "unknown problem")
            if c["phase"] in ("diagnostic", "final"): raise HTTPException(409, "Finish the placement check or the final test first.")
            start_problem(c, req.focus); save(c); return public(c)
        if req.command == "end problem":
            if (sh := c.pop("sheet", None)):
                c["pending"] = None
                if c["chat"] and c["chat"][-1].get("problem") == sh["pid"]:  # untouched: back to the question it interrupted
                    c["chat"].pop(); c["pending"] = sh.get("was_pending")
            save(c); return public(c)
        if probe_on(c) and req.command != "focus":
            raise HTTPException(409, "Finish the quick placement check on the Tutor tab first.")
        if req.command == "end practice":  # no model call: back to where the learner was
            if c.pop("practice", None): c["pending"] = None
            save(c); return public(c)
        if req.command == "practice" and len(practice_pool(c)) < 2:
            raise HTTPException(400, "Mixed practice opens once two topics have reached your target level.")
        if req.command == "hint" and (c["phase"] in ("diagnostic", "final") or not c.get("pending")):
            raise HTTPException(400, "Hints aren't available here.")
        if req.command == "focus":
            if req.focus not in c["levels"]: raise HTTPException(400, "unknown subskill")
            ch = sub(c, req.focus)["chapter"]
            if ch != c["chapter"]: activate(c, ch)
            c["focus"] = req.focus
            if c["phase"] == "diagnostic": c["phase"] = "teaching"  # skipping the diagnostic: everything starts at 0
            if ch not in c["started"]: c["started"].append(ch)
        if not req.text.strip() and not req.command: raise HTTPException(400, "empty message")
        turn(c, req.text[:8000], req.command, req.confidence)
        save(c)
        return public(c)


@app.post("/api/courses/{cid}/chapter")
def open_chapter(cid: str, req: TurnReq):
    """Switch to a part; parts not mapped yet are mapped in the background (poll the course)."""
    with LOCK:
        c = load(cid)
        if req.chapter not in {ch["id"] for ch in c["chapters"]}: raise HTTPException(400, "unknown part")
        if chapter(c, req.chapter)["status"] == "ready": activate(c, req.chapter)
        else:
            c["switch_to"] = req.chapter
            start_expand(c, req.chapter)
        save(c)
    prefetch_probe(cid)
    return public(c)


@app.post("/api/courses/{cid}/target")
def set_target(cid: str, req: TurnReq):
    with LOCK:
        c = load(cid)
        if req.target not in (3, 4, 5): raise HTTPException(400, "target must be 3, 4 or 5")
        c["target"] = req.target
        if c["phase"] == "complete" and next_focus(c): c["phase"] = "teaching"
        advance_phase(c, [])
        save(c); return public(c)


@app.get("/api/courses/{cid}/lesson/{sid}")
def lesson(cid: str, sid: str, refresh: bool = False):
    c = load(cid)
    if sid not in c["levels"]: raise HTTPException(404, "unknown subskill")
    new = make_lesson(c, sid) if refresh or sid not in c["lessons"] else None  # model call outside the lock
    with LOCK:
        c = load(cid)
        if new: c["lessons"][sid] = new
        c["told"][sid] = True  # reading the explanation: the next answer on it isn't unprompted recall
        save(c)
        return {**c["lessons"][sid], "cost": round(course_costs()[cid], 4)}


class SceneReq(BaseModel):
    msg: int | None = None
    lesson: str | None = None
    deck: str | None = None
    slide: int = 0


@app.post("/api/courses/{cid}/scene")
def get_scene(cid: str, req: SceneReq):
    """Draw the visual a tutor message / lesson asked for (once; stored with the message)."""
    c = load(cid)
    if req.deck is not None:
        if req.deck not in c.get("decks", {}) or not 0 <= req.slide < len(c["decks"][req.deck]["slides"]):
            raise HTTPException(404, "no such slide")
        holder = c["decks"][req.deck]["slides"][req.slide]; sid = req.deck.split(":")[0]; said = holder["body"]
    elif req.msg is not None:
        if not 0 <= req.msg < len(c["chat"]): raise HTTPException(404, "no such message")
        holder = c["chat"][req.msg]; sid = holder.get("focus"); said = holder["content"]
    else:
        if req.lesson not in c["lessons"]: raise HTTPException(404, "no such lesson")
        holder = c["lessons"][req.lesson]; sid = req.lesson; said = holder["markdown"]
    if "scene" in holder: return {"scene": holder["scene"]}
    if not holder.get("visual"): raise HTTPException(404, "no visual requested")
    s = make_scene(cid, holder["visual"], sid, said)
    with LOCK:
        c = load(cid)
        (c["decks"][req.deck]["slides"][req.slide] if req.deck is not None else c["chat"][req.msg]
         if req.msg is not None else c["lessons"][req.lesson])["scene"] = s
        save(c)
    return {"scene": s}


@app.get("/api/courses/{cid}/page/{n}.png")
def page_png(cid: str, n: int):
    out, src = cdir(cid) / f"page-{n}.png", cdir(cid) / "source.pdf"
    if not out.exists():
        if not src.exists(): raise HTTPException(404, "no PDF for this course")
        with pymupdf.open(src) as d:
            if not 1 <= n <= len(d): raise HTTPException(404, "no such page")
            d[n - 1].get_pixmap(dpi=110).save(out)
    return FileResponse(out, headers={"Cache-Control": "max-age=86400"})


@app.get("/api/courses/{cid}/pdf")
def pdf(cid: str):
    p = cdir(cid) / "source.pdf"
    if not p.exists(): raise HTTPException(404, "no PDF for this course")
    return FileResponse(p, media_type="application/pdf")


@app.get("/api/costs")
def costs():
    rows, m = ledger_rows(), month()
    this = [r for r in rows if month(r["ts"]) == m]
    by_op = defaultdict(lambda: {"calls": 0, "usd": 0.0})
    for r in this:
        o = by_op[f"{r['op']} ({ {SONNET: 'Sonnet', HAIKU: 'Haiku'}.get(r['model'], r['model'])})"]; o["calls"] += 1; o["usd"] += r["usd"]
    for o in by_op.values(): o["avg"] = round(o["usd"] / o["calls"], 4); o["usd"] = round(o["usd"], 4)
    days = defaultdict(float)
    for r in this: days[time.strftime("%Y-%m-%d", time.localtime(r["ts"]))] += r["usd"]
    spent, cap = round(sum(r["usd"] for r in this), 4), budget()
    st = settings()
    return {"month": m, "backend": backend(), "setup_done": "backend" in st or bool(st.get("onboarded")), "spent": spent, "budget": cap, "warn": spent >= 0.8 * cap, "blocked": spent >= cap,
            "by_op": dict(sorted(by_op.items(), key=lambda kv: -kv[1]["usd"])),
            "by_day": {k: round(v, 4) for k, v in sorted(days.items())}, "all_time": round(sum(r["usd"] for r in rows), 4),
            "recent": this[-15:][::-1]}


class BudgetReq(BaseModel):
    monthly_budget: float


@app.post("/api/costs")
def set_budget(req: BudgetReq):
    if not 0 <= req.monthly_budget <= 1000: raise HTTPException(400, "budget must be between 0 and 1000")
    save_settings(monthly_budget=req.monthly_budget)
    return costs()


@app.post("/api/fix-diagram")
def fix_diagram(req: FixReq):
    d = call(HAIKU, Diagram, "You fix Mermaid diagram syntax. Return only valid Mermaid code with the same meaning. "
             "Quote node labels containing punctuation or parentheses with double quotes; no markdown fences.",
             [{"role": "user", "content": f"Code:\n{req.code[:6000]}\n\nParser error:\n{req.error[:1000]}"}],
             "fix diagram", max_tokens=4000, effort="low")
    return {"code": d.mermaid}


@app.post("/api/transcribe")
def transcribe(audio: UploadFile = File(...)):
    if not shutil.which("whisper-cli") or not WHISPER_MODEL.exists():
        raise HTTPException(503, "Local transcription not installed - run ./run.sh once.")
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "in.audio"; wav = Path(tmp) / "in.wav"
        src.write_bytes(audio.file.read())
        r = subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(src), "-ar", "16000", "-ac", "1", str(wav)],
                           capture_output=True, text=True)
        if r.returncode: raise HTTPException(400, "Could not decode audio: " + r.stderr[-300:])
        r = subprocess.run(["whisper-cli", "-m", str(WHISPER_MODEL), "-f", str(wav), "-nt", "-np", "-sns", "-l", "auto"],
                           capture_output=True, text=True, timeout=300)
        if r.returncode: raise HTTPException(500, "Transcription failed: " + r.stderr[-300:])
    # drop whisper's non-speech tags: [BLANK_AUDIO], (BEEPING), *music*
    text = " ".join(re.sub(r"\[[^\]]*\]|\([A-Z][A-Z _]*\)|\*[^*]*\*", " ", r.stdout).split())
    return {"text": text}




@app.get("/api/courses/{cid}/deck/{sid}")
def deck(cid: str, sid: str):
    """The slides the learner must see on sid now (cached; a re-explanation is rebuilt when there are new errors)."""
    c = load(cid)
    if sid not in c["levels"]: raise HTTPException(404, "unknown subskill")
    kind = deck_todo(c, sid) or "new"
    key = f"{sid}:new" if kind == "new" else f"{sid}:r{len(c['evidence'][sid])}"
    if key not in c.get("decks", {}):
        d = make_deck(c, sid, kind)  # model call outside the lock
        with LOCK:
            c = load(cid); c.setdefault("decks", {})[key] = d; save(c)
    return {"key": key, "kind": kind, **c["decks"][key], "cost": round(course_costs()[cid], 4)}


PROBE_PROMPT = """Write a quick multiple-choice placement check for ONE part of a document, to find where the
learner's knowledge ends. For EVERY topic listed, write ONE question of the depth asked for:
- depth "basic": recognises the core idea (what it is, what it's for).
- depth "deep": uses or reasons with it (a small case, a consequence, why it works), not answerable by
  recognising a phrase.
Rules: exactly 4 options each, the FIRST one correct, the other three plausible mistakes a learner would actually
make (no "all of the above", no joke options, similar length, each under 20 words). One short question each
(LaTeX $...$ allowed, keep formulas small).
why: one sentence explaining the correct answer. Be faithful to the document and its notation. subskill_id: the
id given for the topic."""


def probe_on(c):
    """The multiple-choice placement check runs for parts whose old chat-style diagnostic never started."""
    pr = c.get("probe") or {}
    return c["phase"] == "diagnostic" and bool(c["chapter"]) and (
        c["chapter"] not in c["started"] or (pr.get("chapter") == c["chapter"] and not pr.get("done")))


def probe_questions(c, depth):
    """One Haiku call writing one question of this depth per topic of the current part, options shuffled."""
    import random
    doc = load_doc(c["id"]); ss = active(c)
    goal = f"Learner's goal: {GOALS[c['goal']]}\n\n" if c.get("goal") in GOALS else ""
    user = f"Depth to write: {depth}\n\n" + goal + "\n\n".join(
        f"TOPIC {s['id']}: {s['name']}\n{s['description']}\nKey points: {s['key_points']}\n"
        f"<excerpt>\n{subskill_text(doc, s, 4000)}\n</excerpt>" for s in ss)
    t = call(DECK_MODEL, Probe, PROBE_PROMPT, [{"role": "user", "content": user}], "placement check", c["id"],
             max_tokens=4000, effort="low")
    ids, qs = {s["id"] for s in ss}, []
    for q in t.questions:
        key = f"{q.subskill_id}:{depth}"
        if q.subskill_id not in ids or len(q.options) < 2 or any(x["key"] == key for x in qs): continue
        order = list(range(len(q.options))); random.shuffle(order)  # the model puts the right one first
        qs.append({"key": key, "question": q.question, "options": [q.options[i] for i in order],
                   "correct": order.index(0), "why": q.why})
    return qs


def make_probe(c):
    """The basic questions now (they start the check); the deep ones are written in the background by fill_deep."""
    qs = probe_questions(c, "basic")
    if not qs: raise HTTPException(502, "Couldn't write the placement questions; try again.")
    return {"chapter": c["chapter"], "qs": qs, "answers": {}, "done": False, "deep": "pending"}


DEEP_JOBS = {}  # (cid, chapter) -> thread writing the deep questions


def fill_deep(cid, chid):
    """Write the deep questions while the learner answers the basic ones (~30 s of Haiku through the CLI)."""
    key = (cid, chid)
    if key in DEEP_JOBS: return

    def work():
        try: qs = probe_questions(load(cid), "deep")
        except Exception as e: qs = []; print("deep placement questions failed:", e)  # basic-right topics start at 2
        with LOCK:
            try:
                c = load(cid); pr = c.get("probe") or {}
                if pr.get("chapter") == chid and pr.get("deep") == "pending":
                    pr["qs"] += qs; pr["deep"] = "ready"; save(c)
            finally: DEEP_JOBS.pop(key, None)
    DEEP_JOBS[key] = t = threading.Thread(target=work, daemon=True); t.start()


PROBE_JOBS = {}  # (cid, chapter) -> thread writing that part's questions


def prefetch_probe(cid):
    """Write a part's placement questions in the background as soon as it is current (~15 s of Haiku), so the
    first question is ready when the learner gets there. get_probe waits for a job already running."""
    c = load(cid)
    key = (cid, c["chapter"])
    if not probe_on(c) or (c.get("probe") or {}).get("chapter") == c["chapter"] or key in PROBE_JOBS: return

    def work():
        try:
            pr = make_probe(c)
            with LOCK:
                c2 = load(cid)
                if probe_on(c2) and c2["chapter"] == pr["chapter"] and (c2.get("probe") or {}).get("chapter") != pr["chapter"]:
                    c2["probe"] = pr; save(c2); fill_deep(cid, pr["chapter"])
        except Exception as e: print("placement prefetch failed:", e)  # get_probe will try again
        finally: PROBE_JOBS.pop(key, None)
    PROBE_JOBS[key] = t = threading.Thread(target=work, daemon=True); t.start()


def probe_view(c, pr):
    key = None if pr["done"] else probe_next(c, pr)
    q = next((x for x in pr["qs"] if x["key"] == key), None)
    out = {"done": pr["done"], "asked": len(pr["answers"]), "max": PROBE_MAX, "goal": c.get("goal")}
    if q: out["q"] = {"key": q["key"], "question": q["question"], "options": q["options"]}
    elif key: out["waiting"] = True  # the next one is a deep question still being written
    if pr["done"]: out["levels"] = {s["id"]: c["levels"][s["id"]] for s in active(c)}
    return out


@app.get("/api/courses/{cid}/probe")
def get_probe(cid: str):
    c = load(cid)
    if not probe_on(c): raise HTTPException(409, "No placement check right now.")
    if (job := PROBE_JOBS.get((cid, c["chapter"]))): job.join(180); c = load(cid)  # prefetch already running
    pr = c.get("probe") or {}
    if pr.get("chapter") == c["chapter"] and pr.get("deep") == "pending" and probe_view(c, pr).get("waiting"):
        fill_deep(cid, c["chapter"])  # no-op if it's running; restarts it after a server restart
        if (job := DEEP_JOBS.get((cid, c["chapter"]))): job.join(180)
        with LOCK:  # the deep questions are in (or failed): finish if nothing is left to ask
            c = load(cid)
            if probe_finish(c, c["probe"], []): save(c)
        if c["probe"].get("done"): return {**probe_view(c, c["probe"]), "course": public(c), "cost": round(course_costs()[cid], 4)}
    if (c.get("probe") or {}).get("chapter") != c["chapter"]:
        pr = make_probe(c)  # model call outside the lock
        with LOCK:
            c = load(cid)
            if (c.get("probe") or {}).get("chapter") != c["chapter"]:
                c["probe"] = pr
                if c["chapter"] not in c["started"]: c["started"].append(c["chapter"])
                save(c); fill_deep(cid, c["chapter"])
    return {**probe_view(c, c["probe"]), "cost": round(course_costs()[cid], 4)}


class ProbeReq(BaseModel):
    key: str
    choice: int  # -1 = I don't know
    confidence: Literal["guess", "fairly", "sure"] | None = None


@app.post("/api/courses/{cid}/probe")
def answer_probe(cid: str, req: ProbeReq):
    with LOCK:
        c = load(cid); pr = c.get("probe") or {}
        if not probe_on(c) or pr.get("chapter") != c["chapter"] or req.key != probe_next(c, pr) or \
                not any(q["key"] == req.key for q in pr["qs"]):
            raise HTTPException(409, "That question isn't open any more.")
        events = []
        right, correct = probe_answer(c, pr, req.key, req.choice, req.confidence, events)
        why = next(q["why"] for q in pr["qs"] if q["key"] == req.key)
        save(c)
        return {"right": right, "correct": correct, "why": why, **probe_view(c, pr), "course": public(c)}


class GoalReq(BaseModel):
    goal: Literal["exam", "deep", "use", ""]


@app.post("/api/courses/{cid}/goal")
def set_goal(cid: str, req: GoalReq):
    with LOCK:
        c = load(cid); c["goal"] = req.goal; save(c)
        return public(c)


# ---- interactive demos: one self-contained page per topic, shown in a sandboxed frame with no network
DEMO_PROMPT = """Build ONE small interactive demo, as a single self-contained HTML document, that lets the learner explore
one central idea of the topic below by changing something and watching the effect.
- 1-3 controls (sliders, number inputs, buttons, toggles or draggable points), each with a visible <label> and its
  current value, operable by keyboard. A live picture (inline SVG or canvas) that updates instantly as they change,
  plus one readout line with the key quantity.
- Be faithful to the document: its notation, definitions and realistic ranges. When there is a formula, compute
  it exactly in JavaScript.
- No external resources of any kind: no CDNs, libraries, web fonts, images by URL or network requests. Plain
  HTML, CSS and JS in the one file. No KaTeX/MathJax: write math as plain text with Unicode (x², Σ, λ, θ).
- Start with <meta name="color-scheme" content="light dark">, a transparent page background, and colours that work
  in light and dark (prefers-color-scheme). Fill 100% width and fit in about 480px of height. System font, 15px.
- title: at most 8 words. instructions: 1-2 sentences on what to try and what to notice (shown above the demo).
- html: the complete document, starting with <!DOCTYPE html>."""

DEMO_CSP = ("<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; script-src 'unsafe-inline'; "
            "style-src 'unsafe-inline'; img-src data: blob:; font-src data:; form-action 'none'\">")


def demo_html(html):
    """Lock the page down: no network at all, whatever the model wrote (the frame is also sandboxed)."""
    return "<!DOCTYPE html>" + DEMO_CSP + re.sub(r"^\s*<!DOCTYPE[^>]*>", "", html, flags=re.I)  # first in the implicit head


def make_demo(c, sid):
    s = sub(c, sid)
    goal = f"Learner's goal: {GOALS[c['goal']]}\n" if c.get("goal") in GOALS else ""
    user = (f"Topic: {s['name']}\n{s['description']}\nKey points: {s['key_points']}\n{goal}\n"
            f"<document_excerpt>\n{subskill_text(load_doc(c['id']), s, 12_000)}\n</document_excerpt>")
    d = call(SONNET, Demo, DEMO_PROMPT, [{"role": "user", "content": user}], "demo", c["id"], max_tokens=12000).model_dump()
    if "<script" not in d["html"].lower(): raise HTTPException(502, "The demo came out empty; try again.")
    return d


@app.get("/api/courses/{cid}/demo/{sid}")
def demo(cid: str, sid: str, refresh: bool = False):
    c = load(cid)
    if sid not in c["levels"]: raise HTTPException(404, "unknown subskill")
    new = make_demo(c, sid) if refresh or sid not in c.get("demos", {}) else None  # model call outside the lock
    with LOCK:
        c = load(cid)
        if new: c.setdefault("demos", {})[sid] = new; save(c)
        d = c["demos"][sid]
        return {"title": d["title"], "instructions": d["instructions"], "html": demo_html(d["html"]),
                "cost": round(course_costs()[cid], 4)}


# ---- the learner's own problem sheets: problems copied verbatim, worked through with nudges and hints
SHEET_PROMPT = """Extract the problems from this problem sheet, in the sheet's order.
- title: short, e.g. "Exercise 3" or "Problem 2.1" (use the sheet's own numbering).
- statement: the problem VERBATIM as markdown. Keep all math as LaTeX ($...$ inline, $$...$$ display), and keep
  its parts (a), (b), ... inside the same problem. Include any data or definitions the problem needs.
- solution: the sheet's own solution or final answer for it, verbatim, if the sheet contains one; else "".
- topics: ids of the course topics listed below that the problem exercises; [] if none fit.
Skip instructions, headers, marks, and anything that isn't a problem."""


def problem(c, pid): return next(p for p in c.get("problems", []) if p["id"] == pid)


class Link(BaseModel):
    problem_id: str
    topic_ids: list[str]


class Links(BaseModel):
    links: list[Link]


LINK_PROMPT = """For each problem, list the ids of the topics below that solving it needs. A problem may need none of
them: give an empty list. Use only ids from the list."""


def sheet_text(name, data):
    try: d = ingest.parse_one(name, data)
    except Exception as e: raise HTTPException(400, f"Couldn't read {name}: {e}")
    if d is None: raise HTTPException(400, f"{name}: use a PDF, PowerPoint, Word, Markdown or text file for exercises.")
    text = "\n\n".join(s["text"] for s in d["sections"]).strip()
    if len(text) < 20: raise HTTPException(400, f"No text found in {name} (scanned sheets aren't supported yet).")
    return text


def chunks(text, n=50_000):
    """Paragraph-aligned pieces. ponytail: a problem straddling a cut is split in two; fine for exercise sheets."""
    out, buf = [], ""
    for para in re.split(r"(\n\s*\n)", text):
        if len(buf) + len(para) > n and buf.strip(): out.append(buf); buf = ""
        buf += para
    return out + [buf] if buf.strip() else out


def extract_problems(cid, name, text):
    """Haiku copies the problems out (in ~50k-char pieces) and links them to the topics mapped so far;
    link_problems adds the topics of parts mapped later."""
    c = load(cid)
    topics = "\n".join(f"{s['id']}: {s['name']}" for s in c["map"]["subskills"])
    found = [pb for part in chunks(text) for pb in call(
        HAIKU, Sheet, SHEET_PROMPT, [{"role": "user", "content": f"Course topics:\n{topics}\n\n<sheet>\n{part}\n</sheet>"}],
        "problem sheet", cid, max_tokens=16000, effort="low").problems]
    if not found: raise HTTPException(400, f"No problems found in {name}.")
    with LOCK:
        c = load(cid); have = c.setdefault("problems", [])
        for pb in found:
            have.append({"id": f"p{len(have) + 1}", "sheet": name, "title": pb.title.strip()[:80], "statement": pb.statement.strip(),
                         "solution": pb.solution.strip(), "topics": [x for x in pb.topics if x in c["levels"]], "status": "new"})
        save(c)
    return len(found)


def link_problems(cid, chid):
    """A part was just mapped: link the learner's problems to its topics (one cheap Haiku call)."""
    try:
        c = load(cid); ps = c.get("problems", []); ss = [s for s in c["map"]["subskills"] if s["chapter"] == chid]
        if not ps or not ss: return
        user = ("Topics:\n" + "\n".join(f"{s['id']}: {s['name']}: {s['description']}" for s in ss) + "\n\nProblems:\n" +
                "\n\n".join(f"{p['id']}: {p['title']}\n{p['statement'][:600]}" for p in ps))
        t = call(HAIKU, Links, LINK_PROMPT, [{"role": "user", "content": user}], "link problems", cid, max_tokens=4000, effort="low")
        with LOCK:
            c = load(cid); ok = {s["id"] for s in ss}; byid = {p["id"]: p for p in c.get("problems", [])}
            for l in t.links:
                if l.problem_id in byid: byid[l.problem_id]["topics"] += [x for x in l.topic_ids if x in ok and x not in byid[l.problem_id]["topics"]]
            save(c)
    except Exception as e: print(f"linking problems to {cid}/{chid} failed: {e}")  # problems stay workable, just ungraded


SHEET_JOBS = set()


def read_sheets(cid):
    """Background: the exercise files given with the course (text kept on disk, so a failure can be retried)."""
    if cid in SHEET_JOBS: return
    SHEET_JOBS.add(cid)

    def work():
        try:
            for i, sh in enumerate(load(cid).get("sheets", [])):
                if sh["status"] != "reading": continue
                try: extract_problems(cid, sh["name"], (cdir(cid) / "sheets" / f"{i}.txt").read_text()); st, err = "ready", ""
                except Exception as e: st, err = "failed", str(getattr(e, "detail", "") or e)[:200]
                with LOCK:
                    c = load(cid); c["sheets"][i].update(status=st, error=err); save(c)
        except HTTPException: pass  # course deleted meanwhile
        finally: SHEET_JOBS.discard(cid)
    threading.Thread(target=work, daemon=True).start()


@app.post("/api/courses/{cid}/sheets/{i}/retry")
def retry_sheet(cid: str, i: int):
    with LOCK:
        c = load(cid)
        if not 0 <= i < len(c.get("sheets", [])): raise HTTPException(404)
        c["sheets"][i].update(status="reading", error=""); save(c)
    read_sheets(cid)
    return public(c)


@app.post("/api/courses/{cid}/problems")
def add_sheet(cid: str, files: list[UploadFile] = File(...)):
    f = files[0]; data = f.file.read()
    if len(data) > 50_000_000: raise HTTPException(413, "That file is too large (50 MB max).")
    name = (f.filename or "sheet").lstrip("/")
    extract_problems(cid, name, sheet_text(name, data))
    return public(load(cid))


def start_problem(c, pid):
    """Show the problem as it is on the sheet (no model call); the tutor comes in on the first answer."""
    pb = problem(c, pid)
    c.pop("practice", None); c["reviewing"] = False; c["hints"] = 0
    c["sheet"] = {"pid": pid, "helped": False, "was_pending": c.get("pending")}
    for x in pb["topics"]: c["told"].pop(x, None)
    msg = f"**{pb['title']}** (from your sheet)\n\n{pb['statement']}\n\nWork it out here and think out loud; ask for a hint whenever you're stuck."
    c["chat"].append({"role": "assistant", "content": msg, "api": msg, "focus": c["focus"], "events": [], "grades": [],
                      "diagram": "", "visual": "", "pages": [], "ts": time.time(), "problem": pid})
    c["pending"] = {"sid": pb["topics"][0] if pb["topics"] else c["focus"], "kind": "application", "review": False}


class PredictReq(BaseModel):
    deck: str
    slide: int
    text: str


@app.post("/api/courses/{cid}/predict")
def predict(cid: str, req: PredictReq):
    """Keep the learner's prediction on the slide it was made for; the next test turn sees it."""
    with LOCK:
        c = load(cid)
        slides = c.get("decks", {}).get(req.deck, {}).get("slides", [])
        if not 0 <= req.slide < len(slides) or not slides[req.slide].get("predict"): raise HTTPException(404)
        slides[req.slide]["prediction"] = req.text.strip()[:2000]
        save(c)
    return {"ok": True}


class FocusReq(BaseModel):
    sid: str


@app.post("/api/courses/{cid}/focus")
def set_focus(cid: str, req: FocusReq):
    """Pick a topic to learn: free (no model call); its slides come next."""
    with LOCK:
        c = load(cid)
        if req.sid not in c["levels"]: raise HTTPException(400, "unknown subskill")
        ch = sub(c, req.sid)["chapter"]
        if ch != c["chapter"]:
            if chapter(c, ch)["status"] != "ready": raise HTTPException(400, "that part isn't mapped yet")
            activate(c, ch)
        if c["phase"] == "diagnostic": c["phase"] = "teaching"  # skipping the diagnostic: everything starts at 0
        if ch not in c["started"]: c["started"].append(ch)
        if c["phase"] in ("teaching", "complete"):
            c["focus"] = req.sid; c["reviewing"] = False; c["pending"] = None; c.pop("practice", None); c.pop("sheet", None)
            c.setdefault("todo", {})[req.sid] = deck_todo(c, req.sid) or "new"
        save(c)
        return public(c)


ASK_PROMPT = """The learner highlighted a passage of their study material and asked about it. Answer in at most
120 words of markdown, grounded in the document excerpt; LaTeX ($...$) for math. If the question is outside
the document, say so briefly and answer from general knowledge. Don't quiz them."""


class AskReq(BaseModel):
    sid: str
    quote: str
    context: str = ""
    question: str


class Answer(BaseModel):
    answer: str


@app.post("/api/courses/{cid}/ask")
def ask(cid: str, req: AskReq):
    c = load(cid)
    if req.sid not in c["levels"]: raise HTTPException(400, "unknown subskill")
    src = subskill_text(load_doc(cid), sub(c, req.sid), 12_000)
    user = (f"<document_excerpt>\n{src}\n</document_excerpt>\n<material_shown>\n{req.context[:3000]}\n</material_shown>\n"
            f"<highlighted>\n{req.quote[:1500]}\n</highlighted>\nQuestion: {req.question[:1000] or 'Explain this.'}")
    a = call(HAIKU, Answer, ASK_PROMPT, [{"role": "user", "content": user}], "ask", cid, max_tokens=1000, effort="low")
    return {"answer": a.answer, "cost": round(course_costs()[cid], 4)}


# ---------------------------------------------------------------- settings: who runs the model

def _sh(*cmd):
    try: r = subprocess.run(cmd, capture_output=True, text=True, timeout=20); return r.stdout + r.stderr  # codex prints status on stderr
    except (FileNotFoundError, subprocess.TimeoutExpired): return None


def connections():
    out = {"claude_api": {"ready": bool(api_key()), "detail": "Key saved" if api_key() else "No key yet"}}
    with ThreadPoolExecutor(2) as ex:  # each CLI takes ~1-2 s to start
        a, c = ex.map(lambda cmd: _sh(*cmd), [("claude", "auth", "status"), ("codex", "login", "status")])
    if a is None: out["claude_plan"] = {"ready": False, "installed": False, "detail": "Claude Code is not installed"}
    else:
        try: a = json.loads(a)
        except json.JSONDecodeError: a = {}
        plan = a.get("loggedIn") and a.get("authMethod") == "claude.ai"
        out["claude_plan"] = {"ready": bool(plan), "installed": True,
                              "detail": f"Logged in · {a.get('subscriptionType', 'plan').title()} plan" if plan else "Not logged in with a Claude plan"}
    if c is None: out["chatgpt_plan"] = {"ready": False, "installed": False, "detail": "Codex CLI is not installed"}
    else:
        ok = "ChatGPT" in c
        out["chatgpt_plan"] = {"ready": ok, "installed": True, "detail": "Logged in with ChatGPT" if ok else "Not logged in with ChatGPT"}
    k = (CODEX_API_HOME / "auth.json").exists()
    out["openai_api"] = {"ready": k and c is not None, "installed": c is not None,
                         "detail": "Key saved" if k else "No key yet"}
    return out


def codex_models():
    try: ms = json.loads((Path.home() / ".codex" / "models_cache.json").read_text())["models"]
    except (OSError, KeyError, json.JSONDecodeError): return []
    return [{"id": m["slug"], "about": m.get("description", "")} for m in ms if m.get("visibility") == "list"]


@app.get("/api/settings")
def get_settings():
    st = settings()
    return {"backend": backend(), "setup_done": "backend" in st or bool(st.get("onboarded")), "connections": connections(), "openai_models": settings().get("openai_models") or OPENAI_DEFAULT,
            "codex_models": codex_models(), "claude_models": {"strong": SONNET, "fast": HAIKU}}


class SettingsReq(BaseModel):
    backend: str | None = None
    api_key: str | None = None
    openai_key: str | None = None
    openai_models: dict[str, str] | None = None


@app.post("/api/settings")
def put_settings(req: SettingsReq):
    if req.api_key is not None:
        k = req.api_key.strip()
        if k and not k.startswith("sk-ant-"): raise HTTPException(400, "That doesn't look like an Anthropic API key (sk-ant-…).")
        KEY.write_text(k); KEY.chmod(0o600)
    if req.openai_key is not None:
        k = req.openai_key.strip()
        if not k: shutil.rmtree(CODEX_API_HOME, ignore_errors=True)
        elif not k.startswith("sk-") or k.startswith("sk-ant-"):
            raise HTTPException(400, "That doesn't look like an OpenAI API key (sk-…).")
        else:
            CODEX_API_HOME.mkdir(exist_ok=True)
            try: r = subprocess.run(["codex", "login", "--with-api-key"], input=k, capture_output=True, text=True, timeout=30,
                                    env={**os.environ, "CODEX_HOME": str(CODEX_API_HOME)})
            except FileNotFoundError: raise HTTPException(400, "OpenAI keys go through the Codex CLI: npm install -g @openai/codex")
            if r.returncode: raise HTTPException(400, f"Codex refused the key: {(r.stderr or r.stdout)[-200:]}")
    if req.openai_models is not None:
        if set(req.openai_models) != {"strong", "fast"} or not all(re.fullmatch(r"[\w.\-]{1,60}", v) for v in req.openai_models.values()):
            raise HTTPException(400, "Pick a model for both roles.")
        save_settings(openai_models=req.openai_models)
    if req.backend is not None:
        if req.backend not in PROVIDERS: raise HTTPException(400, "unknown provider")
        save_settings(backend=req.backend)
    return get_settings()


class Ping(BaseModel):
    answer: str


@app.post("/api/settings/test")
def test_connection():
    """One tiny real call on the chosen provider: being logged in doesn't prove calls work."""
    t0 = time.time()
    r = call(HAIKU, Ping, "Reply in JSON.", [{"role": "user", "content": "What is 7 times 6? Answer with the number only."}],
             "connection test", None, max_tokens=50, effort="low")
    ok = "42" in r.answer
    if ok: save_settings(onboarded=True)
    return {"ok": ok, "secs": round(time.time() - t0, 1), "backend": backend()}


LOGINS = {"claude_plan": ["claude", "auth", "login", "--claudeai"], "chatgpt_plan": ["codex", "login"]}


@app.post("/api/settings/connect/{provider}")
def connect(provider: str):
    """Starts the CLI's own sign-in, which opens the browser on this machine."""
    if provider not in LOGINS: raise HTTPException(404)
    try: p = subprocess.Popen(LOGINS[provider], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except FileNotFoundError: raise HTTPException(400, "Install it first (see the command shown).")
    threading.Timer(600, p.kill).start()  # never leave a stuck login behind
    return {"started": True}


TTS_REPO, TTS_CACHE, TTS_LOCK = "mlx-community/Kokoro-82M-bf16", DATA / "tts_cache", threading.Lock()


@functools.cache
def kokoro():
    from mlx_audio.tts.utils import load_model
    return load_model(TTS_REPO)


class Speak(BaseModel):
    text: str
    voice: str = "af_heart"
    speed: float = 1.0


@app.post("/api/tts")
def tts(s: Speak):
    """Kokoro, local. One sentence-sized chunk per call; the page queues them. Cached on disk by content."""
    import hashlib, wave
    text, speed = s.text.strip()[:1500], min(max(s.speed, 0.5), 2.0)
    if not text or not re.fullmatch(r"[abi][fm]_[a-z]+", s.voice): raise HTTPException(400)
    f = TTS_CACHE / (hashlib.sha1(f"{s.voice}|{speed:.2f}|{text}".encode()).hexdigest() + ".wav")
    if not f.exists():
        import numpy as np
        with TTS_LOCK:  # ponytail: one generation at a time; Kokoro is ~10x realtime so the queue never starves
            m = kokoro()
            audio = np.concatenate([np.asarray(r.audio, dtype=np.float32) for r in
                                    m.generate(text=text, voice=s.voice, speed=speed, lang_code=s.voice[0])])
        TTS_CACHE.mkdir(exist_ok=True)
        tmp = f.with_suffix(".part")
        with wave.open(str(tmp), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(m.sample_rate)
            w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
        tmp.replace(f)
    return FileResponse(f, media_type="audio/wav")


if __name__ == "__main__":
    def warm():  # first generation per language loads the phonemizer; pay it at startup, not on the first click
        try:
            with TTS_LOCK: [list(kokoro().generate(text="Hi.", voice=v, lang_code=v[0])) for v in ("af_heart", "bf_emma", "if_sara")]
        except Exception as e: print("TTS unavailable:", e)
    threading.Thread(target=warm, daemon=True).start()
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("HML_PORT", 8765)))
