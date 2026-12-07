# Help Me Learn

Upload a document. The app maps it into a learning path of testable subskills one part at a
time, runs a short diagnostic, then tutors you to mastery using the method from Jane Street's
[socratic-tutor skill](https://github.com/janestreet/agent_skills/tree/master/socratic-tutor):
one question at a time, strict grading, spaced review, and a final mixed assessment per part.

## Run

```bash
./run.sh
```

The first run installs anything missing:
- ffmpeg, whisper.cpp, pandoc and uv
- the Python venv
- the 465 MB multilingual Whisper model
- the 0.8 GB OvisOCR2 OCR model
- the 0.3 GB Kokoro voice model

It then opens http://127.0.0.1:8765.

**First launch.** A two-step setup:
1. **Connect an AI.** It checks this computer for a Claude plan (Claude Code) and a ChatGPT plan (Codex CLI),
   picks the first one it finds, and lets you switch or paste an API key instead. **Test the connection and
   continue** sends one tiny question to make sure calls really work.
2. **Create your first course** (see "What you can upload").

To try the first launch without touching your data: `HML_DATA=/some/empty/folder HML_PORT=8766 ./run.sh`
(the key file then lives in that folder too).

**Who runs the tutor.** Pick it under **Settings** (top right). Your courses and progress stay the same
whichever you use.
- **Anthropic API key.** Paste it there; it is saved to `key.txt`. Billed per token, with the monthly budget
  below. Sonnet tutors, Haiku makes slides.
- **Claude plan (Pro/Max).** Runs through Claude Code (`claude`) logged in with your plan. Same models, no
  per-token bill; uses your plan's limits.
- **ChatGPT plan (Plus/Pro).** Runs through the Codex CLI (`codex`) logged in with ChatGPT. You pick a model
  for tutoring and maps and a faster one for slides and quick answers (defaults `gpt-6.2-sol`, `gpt-6-luna`).
- **OpenAI API key.** Also through the Codex CLI, but in a private Codex home inside `data/codex`, so a ChatGPT
  sign-in elsewhere on the computer is untouched. Same two models. Billed by OpenAI to the key: this app
  doesn't track or cap that spend, so set a limit in your OpenAI account. Not yet tested with a real key.

**Connect** starts the CLI's own sign-in in your browser. If a CLI is missing, the page shows the install
command. Plan calls are logged with their tokens at $0 and don't count towards the budget. Each one starts
the CLI, so turns take a little longer: about 5 s with Claude, 8 s with ChatGPT. Codex adds about 15k tokens
of its own instructions to every call. Anthropic's terms allow your own Claude plan in the unmodified `claude`
CLI for personal use; products for other people need an API key.

## What you can upload

- **PDF.** Text, scans, slides. See "Reading" below for how OCR is used.
- **LaTeX.** A single `.tex` file, or a whole project: drop the folder, pick it with
  "Choose a LaTeX project folder…", or upload a `.zip`.
  - The file with `\documentclass` is the root; `\input`/`\include` are followed.
  - Comments are stripped.
  - `\newcommand`s from the preamble are passed to the formula renderer, so your own macros display correctly.
  - `\ref` → `\label` links are kept as a graph between sections.
- **PowerPoint (.pptx).** Slide text and speaker notes, in presentation order (images aren't read; export to PDF
  if the slides are mostly pictures). Old `.ppt` files aren't supported.
- **Markdown**, **Word (.docx)** (converted with pandoc), plain text.
- **Several files at once** for a fuller course: choose or drop them together, then say what each one is:
  - **Lecture**: one part of the learning path each, in the order you set (sorted by name to start with).
  - **Reading material** (textbook, notes): optional parts outside the path; the tutor also pulls passages
    from them when they're relevant. With no lectures, the reading is the path.
  - **Exercises**: problem sheets, read in the background into **Your problems** and linked to topics as each
    part gets mapped.
  PDFs are merged into one file, so page references and OCR keep working.

## Reading: one part at a time

The app never sends the whole file to a model.

1. **Structure, for free.** Without any model call, the document is split into parts
   (chapters) and sections:
   - PDF: bookmarks, else numbered headings set in a larger font, else page windows.
   - LaTeX: `\chapter`/`\section`.
   - Markdown/Word: `#` headings.
   Tiny chapters are merged. Short documents become a single part. Appendices are optional parts.
2. **Map a part when you open it.** Only the first part is mapped at upload (Sonnet, about
   $0.01–0.07 per part). The sidebar shows every part with its estimated mapping cost.
   Clicking a part maps it in the background. Finishing a part's final assessment offers
   the next one, which is pre-mapped while you take the final.
3. **The tutor sees one part.** Each turn sends the current part, prompt-cached for an hour,
   plus up to three passages from other parts:
   - the definitions and theorems the current topic's sections `\ref` (one hop on the
     reference graph, LaTeX only);
   - then local BM25 matches on what you're discussing.

### OCR (local)

The OCR engines were picked by a bake-off on real documents (dense math, PDFs with broken
ligatures, rasterised slides):

| Engine | Speed | Quality |
|---|---|---|
| OvisOCR2 (MLX, 6-bit) | ~12 s/page | Exact LaTeX math, tables as HTML |
| Apple Vision | <1 s/page | Good prose, mangles math |
| Tesseract | | Worse; last fallback |

How they are applied:
1. **Before a part is mapped.** Pages with no text layer, broken glyphs (`Di!erences`) or
   mostly images get fast Vision OCR.
2. **After mapping, in the background.** Math-heavy, figure and broken pages of that part are
   re-read with OvisOCR2, so the tutor quotes formulas exactly.
3. **Cache.** Results are cached per page in `data/<id>/ocr_cache/`.

Pages with a clean text layer keep it, since it is exact and instant. Running OvisOCR2 on every
page would take about an hour for a 300-page book.

## What you get

- **Learning path.** The sidebar shows:
  - the current part's subskills in prerequisite order, each with its 0–5 level;
  - all parts with their progress.
  Click a topic to work on it, **Explain** for a written explanation, or a part to switch to it.
  In an explanation, **Try it** builds a small interactive demo of the topic (sliders and a live
  picture, written by Sonnet in about 30 s and kept for next time). It runs in a sandboxed frame
  that can't read the app, its cookies or your files, or make background requests.
- **Tutor tab, one screen at a time.** A row of steps at the top shows where you are:
  1. **Check your level.** First, once per course, your goal (pass an exam, understand it deeply, or
     use it in practice), which steers questions and slides; change it in the sidebar. Then up to 10
     quick multiple-choice questions, graded on the spot: a basic one per topic in learning-path
     order, then deeper ones for the topics you got right. Missing a basic question places that
     topic, and every topic that builds on it, at the start without asking. Placement: basic missed
     0, deeper missed 1, deeper not reached 2, both right 3. *I don't know* and answers marked
     *Guessing* count as not known. The basic questions are written in the background as soon as a
     part is mapped (about 15 s on Haiku); the deeper ones while you answer. Parts whose old
     chat-style check had already begun finish the old way.
  2. **Learn.** Each topic is taught as 3–6 slides. A slide holds one idea in at most 60 words,
     with an animated diagram (at most two per deck) or a figure from the PDF. Topics you
     already know (diagnostic level 3) skip straight to the test.
  3. **Test.** Questions on the topic, one per screen, each graded correct, partial or
     incorrect with short feedback. Reaching the target level moves you to the next topic's
     slides. Two misses in a round bring **re-explanation slides** built from your actual
     errors, then a new test round.
  4. **Final test** for the part. Missed topics get re-explanation slides before the retest.
  - **Highlight any text** on a slide, an Explanation page or a tutor message to ask about it.
    Answers come from Haiku, grounded in that topic's source (about $0.0005 each).
  - Clicking a topic in the sidebar or on the Map opens its slides without a model call.
- **Conversation tab.** The full history of the tutor exchange.
- **Visuals.** When the tutor explains how something works, it describes a picture. The app
  draws it from an icon library:
  - **Icons:** parties, servers, databases, keys, locks, secret shares, noise, sums, and more.
  - **Layouts:** hub, pipeline, layers, two worlds side by side, ring, grid.
  - **Animation:** steps you can play, pause, slow down or step through. Tokens travel between
    parties, each step has a caption, and a **"What each party knows"** panel shows who has
    learned what.
  The layout is done in code, so diagrams stay tidy. Flowcharts still use Mermaid, and PDF
  figures are shown inline. No visual is drawn during the diagnostic or the final, or when it
  would give away the answer.
- **Map tab.** The current part's topics as a prerequisite graph, with a level ring on each.
- **Asset gallery.** http://127.0.0.1:8765/static/assets.html shows every icon, demo scenes
  (splitting a bill, weather stations feeding a forecast, with vs without a cache, a class vote)
  and a JSON playground.
- **Buttons.** Harder, Easier, Hint, Just tell me, and Show progress (the ASCII skill map).
- **Struggle first.** Some slides ask you to predict before they're shown; your prediction is passed to the
  tutor as context and never graded. On a first wrong answer the tutor names the step that's off and gives a
  nudge, and you retry the same question; a second miss brings re-explanation slides. **Hint** gives up to two
  nudges, each stronger than the last, before Just tell me. An answer after a hint or nudge never counts as
  unaided recall.
- **How sure?** Mark an answer Guessing, Fairly sure or Sure. A correct guess doesn't count toward a level;
  a confident mistake is logged as a priority misconception that the re-explanation slides address. Think
  out loud in your answers: the tutor grades the reasoning, not just the final answer.
- **Voice.** Click the mic, speak (English or Italian), and click again. whisper.cpp
  transcribes it locally.
- **Listening.** Every slide, tutor message, Explanation page and "ask about this" answer has a
  Listen button, and Settings can turn on auto-read. The voice is Kokoro (82M, via mlx-audio),
  running locally at about 10× realtime; English or Italian is picked from the text. Pick from
  13 English and 2 Italian voices in Settings → Listening. Generated audio is cached in
  `data/tts_cache/` (safe to delete). If the model can't run, the browser's system voice is used.
- **Persistence.** Every course is saved in `data/<id>/`.

## How the method is enforced

The model writes the questions and grades the answers, but the level rules live in code
(`apply_grade` in `app.py`):

- **Raising a level** needs 2 or more correct answers since the last change, at least one
  of them from your own recall.
  - Your first answer after an explanation, a "Just tell me" or the Explain page never counts
    as recall.
  - Each step is capped at +2.
  - Level 5 needs a correct edge-case answer *and* a correct teach-back.
- **Partial answers never count** as correct.
- **Explanations live on slides.** In the test, the tutor gives 1-3 sentences of feedback. Two
  misses within a round (`ROUND_MISSES`) send you to re-explanation slides. The first answer after
  slides never counts as recall.
- **Spaced review across days (successive relearning).** Each topic has a review date, computed
  from your answer history (`memory` in `app.py`):
  - The first correct answer schedules it for the next day.
  - An unprompted correct answer on or after the due day moves it up a ladder of 1, 3, 7, 16, 35
    and 80 days. Several correct answers on the same day count as one session.
  - Any miss sends it back to "relearn today" and restarts the ladder.
  - The intervals are hand-set, not fitted. FSRS's weights come from flashcards, not open questions.
  - Due topics appear on the home card and in the sidebar. **Review now** asks them most-overdue
    first, mixed across topics and parts, and re-asks a missed one later in the same session until
    you get it right.
  - A missed review lowers the topic one level. If its part was passed, the part goes back to
    teaching.
  - Review turns send only the reviewed topic's source, not the whole part, and cost $0.012–0.02.
  - Topics of the part you're still learning are left to the teaching loop.
- **Unannounced review.** Every 4th question checks an earlier topic, preferring due ones. Failing
  it lowers that topic.
- **Diagnostic.** It places you at level 3 at most; clicked answers never count as recall from memory.
- **Mixed practice.** Once two topics have reached your target, **Start mixed practice** (sidebar)
  gives problems that need several of them at once, without saying which: recognising the right
  idea is part of the exercise. Difficulty climbs a ladder: one idea in a familiar setting, then a
  new setting, then two ideas, up to three ideas in new settings. A clean answer marked *Sure*
  climbs a rung; a miss drops one; hints, *Guessing* and *Fairly sure* hold. Harder/Easier jump two
  rungs. Each idea in a problem is graded separately and feeds its level and its spaced review,
  so a miss on a three-idea problem sends each idea you got wrong back to "relearn". Due topics
  are mixed in first, then the least recently practised.
- **Your own problems.** **Add a problem sheet** (sidebar) reads exercises from a PDF, Word or text
  file and lists them, copied verbatim. Pick one and work it out in the tutor: a wrong step gets
  a nudge, never the solution; **Hint** gives a bigger push; **Just tell me** shows the full worked
  solution. If the sheet has its own solutions, the tutor follows them but never shows them unasked
  (they stay on the server). Each problem is linked to the course topics it exercises, and only
  topics you've already been taught are graded. Scanned sheets aren't read; long sheets are read in
  pieces.
- **Final assessment, per part.** Once every topic of a part reaches the target, you get one
  question per topic plus an integrative problem. A miss lowers that topic and sends you back
  to the loop.
- **Overall progress** averages the main parts; unopened parts count as 0.

`./.venv/bin/python test_rules.py` checks these rules, the per-part flow and the budget guard
without calling the API.

## Cost control

- **Ledger.** Every API call is logged in `data/ledger.jsonl`: model, operation, tokens and
  cost at list price.
- **Monthly budget.** Default $10; change it under **API costs** on the home page.
  - Before each request, its worst-case cost is reserved: every input token billed as a cache
    write, plus maximum output. A request that could push the month over budget is refused
    before it is sent.
  - A warning appears at 80%.
- **Costs measured while building this:**

| Operation | Model | Cost |
|---|---|---|
| Map a part | Sonnet | $0.01–0.075 (typical chapters ≈ $0.03–0.065; first part of a 332-page set of notes $0.074) |
| Tutor turn | Sonnet | $0.008–0.018, average $0.012 over 12 turns |
| First turn in a part each hour | Sonnet | $0.055–0.13 (1-hour cache write of the part) |
| Animated visual | Sonnet | ≈ $0.03 |
| Slide deck | Haiku | < $0.001 |
| Placement check (per part) | Haiku | ≈ $0.002 measured on a 4-topic test document; more for long parts (estimate: a few cents at most) |
| Interactive demo (once per topic) | Sonnet | ≈ $0.04–0.05 (2 measured) |
| Reading a problem sheet | Haiku | ≈ $0.001 for a 3-problem sheet |
| Turn on one of your problems | Sonnet | ≈ $0.04 (4 measured before trimming the topic sources it carries; likely less now) |
| Mixed practice problem | Sonnet | ≈ $0.02 (5 problems on a small test document, converted from plan token counts) |
| One topic, end to end (slides, ~6 test turns, a re-explanation round, a diagram) | | ≈ $0.10–0.15 |
| Explanation page | Haiku | < $0.01 |
| Diagram repair | Haiku | < $0.01 |

  Sonnet draws the visuals: compared on three technical briefs, Haiku's scenes were generic, while
  Sonnet kept the protocol details.
- **Long sessions.** The last 40 messages are resent uncached each turn. That stayed under 5k
  tokens in testing, but long sessions will drift towards the top of the range.
- **Pricing.** Prices are in `app.py` (`PRICES`), taken from the Anthropic pricing page in
  December 2026, including Haiku's higher rate above 100k prompt tokens.

## Limits

- Built for one person on one machine: no accounts, and the server listens on localhost only.
- OvisOCR2 has not been tested on handwriting or multi-column papers.
- PowerPoint: text and notes only, no pictures; `.ppt` isn't supported.

## License

MIT, see [LICENSE](LICENSE).
