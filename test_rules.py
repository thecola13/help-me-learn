"""Checks the strict level rules without calling the API. Run: .venv/bin/python test_rules.py"""
import app


def course():
    doc = {"kind": "markdown", "title": "T", "macros": {}, "sections": [{"id": "x1", "chapter": "c1", "pages": [],
           "figure_pages": [], "title": "A", "text": "a"}],
           "chapters": [{"id": "c1", "title": "A", "appendix": False, "chars": 1, "section_ids": ["x1"]}]}
    c = app.new_course("t", "t.md", doc)
    app.merge(c, "c1", {"title": "T", "summary": "", "subskills": [
        {"id": i, "name": i, "group": "g", "description": "", "key_points": [], "sections": ["x1"],
         "prerequisites": []} for i in ("s1", "s2")]}, doc)
    app.activate(c, "c1")
    c["levels"] = {"s1": 0, "s2": 0}  # short ids keep the checks readable
    for k in ("evidence", "mark"): c[k] = {"s1": c[k]["c1-s1"], "s2": c[k]["c1-s2"]}
    for s in c["map"]["subskills"]: s["id"] = s["id"].split("-")[1]
    c["focus"] = "s1"; c["phase"] = "teaching"
    return c


def g(sid="s1", verdict="correct", unprompted=True, kind="recall", lvl=3):
    return {"subskill_id": sid, "verdict": verdict, "unprompted": unprompted, "kind": kind, "proposed_level": lvl, "note": ""}


c = course(); ev = []
app.apply_grade(c, g(), ev)
assert c["levels"]["s1"] == 0, "one correct answer must not raise a level"
app.apply_grade(c, g(verdict="partial"), ev)
assert c["levels"]["s1"] == 0, "partial is not correct"
app.apply_grade(c, g(unprompted=False), ev)
assert c["levels"]["s1"] == 2, "2 correct incl. unprompted -> raise, capped at +2"
app.apply_grade(c, g(lvl=4, unprompted=False), ev); app.apply_grade(c, g(lvl=4, unprompted=False), ev)
assert c["levels"]["s1"] == 2, "only prompted answers never raise"

c = course(); ev = []
for _ in range(10): app.apply_grade(c, g(lvl=5), ev)
assert c["levels"]["s1"] == 4, "plain recall tops out at 4"
app.apply_grade(c, g(kind="edge_case", lvl=5), ev); app.apply_grade(c, g(kind="teach_back", lvl=5), ev)
assert c["levels"]["s1"] == 5, "edge case + teach back -> 5"

c = course(); c["levels"]["s2"] = 3; ev = []
c["pending"] = {"sid": "s2", "kind": "recall", "review": True}
app.apply_grade(c, g("s2", "incorrect"), ev)
assert c["levels"]["s2"] == 2, "failed spaced review lowers the level"
c["pending"] = {"sid": "s2", "kind": "recall", "review": False}
app.apply_grade(c, g("s2", "incorrect"), ev)
assert c["levels"]["s2"] == 2 and c["fail_streak"] == 2, "normal miss doesn't lower, counts the streak"

c = course(); c["levels"] = {"s1": 4, "s2": 4}; ev = []
app.advance_phase(c, ev); assert c["phase"] == "final"
app.apply_grade(c, g("s1", "incorrect"), ev)
assert c["final_results"] == {}, "answer to a pre-final question doesn't count in the final"
c.pop("final_skip")
app.apply_grade(c, g("s1", kind="application"), ev); app.apply_grade(c, g("s2", "incorrect"), ev)
app.apply_grade(c, g("s1", kind="integrative"), ev)
app.advance_phase(c, ev)
assert c["phase"] == "teaching" and c["levels"]["s2"] == 3 and c["focus"] == "s2", "failed final -> back to the loop"
c = course(); c["levels"] = {"s1": 4, "s2": 4}; ev = []
app.advance_phase(c, ev); c.pop("final_skip")
for sid in ("s1", "s2"): app.apply_grade(c, g(sid, kind="application"), ev)
app.apply_grade(c, g("s1", kind="integrative"), ev); app.advance_phase(c, ev)
assert c["phase"] == "complete", "passing every subskill + integrative completes the course"
c = course(); ev = []; c["told"]["s1"] = True
app.apply_grade(c, g(), ev); app.apply_grade(c, g(unprompted=False), ev)
assert c["levels"]["s1"] == 0, "the answer right after being told can't be the unprompted one"

c = course(); c["phase"] = "diagnostic"; c["pending"] = {"sid": "s1"}; ev = []
app.apply_grade(c, g(verdict="incorrect"), ev)
assert c["fail_streak"] == 0, "diagnostic misses don't count toward 'explain directly'"
c["phase"] = "teaching"; c["pending"] = {"sid": "s2"}
app.apply_grade(c, g(verdict="incorrect"), ev)
assert c["fail_streak"] == 0, "misses on a subskill other than the question asked don't count"
c = course(); c["levels"] = {"s1": 4, "s2": 4}; ev = []
app.advance_phase(c, ev); c.pop("final_skip")
app.apply_grade(c, g("s1"), ev); app.apply_grade(c, g("s2"), ev)
app.apply_grade(c, g("s1", "partial", kind="integrative"), ev)
assert c["final_results"]["s1"] == "correct" and c["integrative"] == "partial", "integrative grades don't overwrite per-subskill results"
# parts: overall counts unopened parts as 0; passing a part's final marks it done and offers the next part
c = course(); c["chapters"].append({"id": "c2", "title": "B", "appendix": False, "chars": 1, "status": "new",
                                    "name": "", "summary": "", "done": False, "error": ""})
c["levels"] = {"s1": 5, "s2": 5}
assert app.overall(c) == 50, app.overall(c)
c["levels"] = {"s1": 4, "s2": 4}; ev = []
app.advance_phase(c, ev); c.pop("final_skip")
for sid in ("s1", "s2"): app.apply_grade(c, g(sid, kind="application"), ev)
app.apply_grade(c, g("s1", kind="integrative"), ev); app.advance_phase(c, ev)
assert c["phase"] == "complete" and c["chapters"][0]["done"] and app.next_chapter(c) == "c2"

# integrative miss with every topic passed: the weak topic drops, so the learner goes back to teaching
c = course(); c["levels"] = {"s1": 4, "s2": 4}; ev = []
app.advance_phase(c, ev); c.pop("final_skip")
for sid in ("s1", "s2"): app.apply_grade(c, g(sid, kind="application"), ev)
app.apply_grade(c, g("s2", "partial", kind="integrative"), ev); app.advance_phase(c, ev)
assert c["phase"] == "teaching" and c["levels"] == {"s1": 4, "s2": 3} and c["focus"] == "s2", (c["levels"], c["focus"])
assert any(e.get("why") == "missed in final assessment" for e in ev)

# spaced review schedule (successive relearning), with injected time
D = 86400; T0 = __import__("datetime").datetime(2026, 6, 1, 9).timestamp()  # 9am local: +2h stays the same day
E = lambda d, v="correct", u=True, h=0: {"verdict": v, "unprompted": u, "ts": T0 + d * D + h * 3600}
assert app.memory([]) == (0, None)
st, due = app.memory([E(0), E(0, h=2)]); assert (st, due - app.day(T0)) == (0, 1), "two correct the same day = one session"
st, due = app.memory([E(0), E(1)]); assert (st, due - app.day(T0)) == (1, 1 + 3), "on-time recall climbs the ladder"
st, due = app.memory([E(0), E(1, u=False)]); assert st == 0, "prompted recall doesn't extend the interval"
st, due = app.memory([E(0), E(1), E(2)]); assert st == 1, "early recall doesn't extend the interval"
st, due = app.memory([E(0), E(1), E(5, "incorrect")]); assert (st, due - app.day(T0)) == (0, 5), "a miss is due again now"
st, due = app.memory([E(0), E(1), E(5, "partial"), E(5, h=1)]); assert due - app.day(T0) == 6, "relearned: back to 1 day"
c = course(); c["chapters"][0]["done"] = True
c["evidence"]["s1"] = [{**E(0), "kind": "recall"}]; c["evidence"]["s2"] = [{**E(0), "kind": "recall"}, {**E(3), "kind": "recall"}]
assert app.due_topics(c, T0) == [], "nothing due on the day it was learned"
assert app.due_topics(c, T0 + 10 * D) == ["s1", "s2"], "most overdue first"
c["chapters"][0]["done"] = False
assert app.due_topics(c, T0 + 10 * D) == [], "the current unfinished part is left to the teaching loop"
# a failed review lowers the topic, keeps it due, and reopens its passed part for teaching
c = course(); c["levels"] = {"s1": 4, "s2": 4}; c["chapters"][0]["done"] = True; ev = []
c["evidence"]["s1"] = [{**E(-10), "kind": "recall"}]
c["pending"] = {"sid": "s1", "kind": "recall", "review": True}
app.apply_grade(c, g("s1", "incorrect"), ev)
assert c["levels"]["s1"] == 3 and "s1" in app.due_topics(c)
app.activate(c, "c1"); assert c["phase"] == "teaching" and c["focus"] == "s1"
c["phase"] = "complete"; app.advance_phase(c, ev); assert c["phase"] == "teaching", "a forgotten topic reopens a passed part"

# step-by-step flow: slides -> test round -> next topic, or re-explanation slides after 2 misses
c = course(); ev = []
assert app.stage(c) == "learn" and app.deck_todo(c, "s1") == "new", "a fresh topic starts with slides"
app.start_round(c, "s1"); assert app.stage(c) == "test"
c["pending"] = {"sid": "s1", "kind": "recall", "review": False}
app.apply_grade(c, g("s1", "partial"), ev); app.after_test(c); assert app.stage(c) == "test", "one miss: keep testing"
app.apply_grade(c, g("s1", "incorrect"), ev); app.after_test(c)
assert app.stage(c) == "learn" and app.deck_todo(c, "s1") == "remedial", "two misses in a round: re-explain"
app.start_round(c, "s1"); assert app.round_misses(c, "s1") == 0 and app.stage(c) == "test", "a new round after the slides"
assert not app.would_reach_target(c, "s1")
for _ in range(4):
    app.apply_grade(c, g("s1", lvl=4), ev); app.after_test(c)
assert c["levels"]["s1"] == 4 and c["focus"] == "s2" and app.stage(c) == "learn", "at target: on to the next topic's slides"
c = course(); c["levels"] = {"s1": 4, "s2": 4}; c["evidence"]["s1"] = [{**g(), "review": False, "ts": 1}]
assert app.deck_todo(c, "s1") is None, "courses from before the slides aren't sent back to them"
c["levels"]["s1"] = 3; c["mark"]["s1"] = 1; c["evidence"]["s1"].append({**g(), "review": False, "ts": 2}); c["told"] = {}
c["pending"] = {"sid": "s1", "kind": "recall", "review": False}
assert app.would_reach_target(c, "s1"), "one more unprompted correct answer reaches the target"
# a failed final re-explains the missed topic before the retest
c = course(); c["levels"] = {"s1": 4, "s2": 4}; ev = []
app.advance_phase(c, ev); c.pop("final_skip"); assert app.stage(c) == "final"
app.apply_grade(c, g("s1", kind="application"), ev); app.apply_grade(c, g("s2", "incorrect", kind="application"), ev)
app.apply_grade(c, g("s1", kind="integrative"), ev); app.advance_phase(c, ev)
assert c["focus"] == "s2" and app.deck_todo(c, "s2") == "remedial" and app.stage(c) == "learn"

# a walkthrough with a visual counts as being told; a visual during the diagnostic/final doesn't happen
c = course(); app.explained(c, "three parties send shares", quiet=False)
assert c["told"].get("s1") is True
c = course(); app.explained(c, "x", quiet=True); app.explained(c, "", quiet=False)
assert "s1" not in c["told"]

# confidence: a correct guess is not recall; a confident error is logged as a priority misconception
c = course(); ev = []
for _ in range(3): app.apply_grade(c, {**g(), "confidence": "guess"}, ev)
assert c["levels"]["s1"] == 0 and not any(e["unprompted"] for e in c["evidence"]["s1"]), "guesses never raise a level"

# turn-level rules (hints, nudges, confidence, predictions) with the model call faked
DOC = {"kind": "markdown", "title": "T", "macros": {}, "sections": [{"id": "x1", "chapter": "c1", "pages": [],
       "figure_pages": [], "title": "A", "text": "a", "labels": []}], "chapters": []}
real = (app.call, app.load_doc, app.related)
seen = []
def fake(verdict=None, sid="s1", asks=True):
    def call(model, schema, system, messages, op, cid=None, **k):
        seen.append(messages[-1]["content"])
        gr = [app.Grade(subskill_id=sid, verdict=verdict, unprompted=True, kind="recall", proposed_level=3, note="n")] if verdict else []
        return app.TutorTurn(grades=gr, placements=[], misconception="", message="m", visual="", diagram_mermaid="",
                             show_pages=[], focus_subskill_id=sid, question_subskill_id=sid, question_kind="recall", asks_question=asks)
    app.call = call
app.load_doc = lambda cid: DOC; app.related = lambda *a, **k: ""
c = course(); c["todo"] = {"s1": None, "s2": None}; c["round"] = {"s1": 0, "s2": 0}
c["pending"] = {"sid": "s1", "kind": "recall", "review": False}
fake(); app.turn(c, "", "hint")
assert c["hints"] == 1 and c["told"]["s1"] and c["pending"]["sid"] == "s1" and c["evidence"]["s1"] == [], "a hint grades nothing, keeps the question, marks it prompted"
assert "hint 1" in seen[-1]
fake("correct"); app.turn(c, "", "hint")
assert c["hints"] == 2 and "Just tell me" in seen[-1] and c["evidence"]["s1"] == [], "second hint is stronger; still no grading"
c = course(); c["todo"] = {"s1": None, "s2": None}; c["round"] = {"s1": 0, "s2": 0}
c["pending"] = {"sid": "s1", "kind": "recall", "review": False}
fake("incorrect"); app.turn(c, "wrong", confidence="sure")
assert "try the SAME question again" in seen[-1] and 'confidence="sure"' in seen[-1]
assert c["told"]["s1"] and c["hints"] == 0, "after a nudge the retry isn't unprompted"
assert c["misconceptions"][-1].get("confident") and c["misconceptions"][-1]["sid"] == "s1", "confident error is flagged"
assert c["todo"].get("s1") is None, "one miss is not a failed round"
fake("incorrect"); app.turn(c, "still wrong")
assert "this test round failed" in seen[-1] and c["todo"]["s1"] == "remedial", "second miss -> re-explanation slides"
# predictions reach the tutor as context only
x = {"title": "T", "predict": "What happens?", "prediction": "it doubles", "body": "b"}
assert "it doubles" in app.slide_text(x) and app.slide_text({**x, "prediction": ""}) == "## T\nb"
# placement check: path-order walk, a missed basic zeroes what builds on it, guesses count as not known
def pcourse(n=4):
    c = course()
    c["map"]["subskills"] = [{"id": f"s{i}", "name": f"s{i}", "group": "g", "description": "", "key_points": [],
                              "sections": ["x1"], "prerequisites": [f"s{i-1}"] if i > 1 else [], "chapter": "c1",
                              "pages": [], "figure_pages": []} for i in range(1, n + 1)]
    for i in range(1, n + 1): c["levels"][f"s{i}"] = 0; c["evidence"][f"s{i}"] = []; c["mark"][f"s{i}"] = 0
    c["phase"] = "diagnostic"
    qs = [{"key": f"s{i}:{d}", "question": "q", "options": ["a", "b"], "correct": 0, "why": "w"} for i in range(1, n + 1) for d in ("basic", "deep")]
    return c, {"chapter": "c1", "qs": qs, "answers": {}, "done": False}
c, pr = pcourse(); ev = []
assert app.probe_next(c, pr) == "s1:basic"
app.probe_answer(c, pr, "s1:basic", 0, "sure", ev); assert app.probe_next(c, pr) == "s2:basic", "all basic questions first"
app.probe_answer(c, pr, "s2:basic", 1, None, ev)
assert app.probe_next(c, pr) == "s1:deep", "s2 missed: s3, s4 build on it and aren't asked; then deep questions"
app.probe_answer(c, pr, "s1:deep", 0, None, ev)
assert pr["done"] and c["phase"] == "teaching"
assert c["levels"] == {"s1": 3, "s2": 0, "s3": 0, "s4": 0} and c["focus"] == "s1" and app.stage(c) == "test" and c["todo"]["s1"] is None and c["todo"]["s2"] == "new"
assert all(not e["unprompted"] for e in c["evidence"]["s1"]), "clicks are never unaided recall"
assert all(c["mark"][x] == len(c["evidence"][x]) for x in c["levels"]), "placement answers don't count toward a later raise"
c, pr = pcourse(); ev = []
app.probe_answer(c, pr, "s1:basic", 0, "guess", ev)
assert app.probe_levels(c, pr)["s1"] == 0 and c["evidence"]["s1"][-1]["verdict"] == "correct", "a right guess places at 0 but is logged as right"
app.apply_grade(c, g(), ev); assert c["levels"]["s1"] == 0, "the logged right guess + one real answer is not two"
c, pr = pcourse(8); ev = []
c["map"]["subskills"] = [{**x, "prerequisites": []} for x in c["map"]["subskills"]]
while not pr["done"]: app.probe_answer(c, pr, app.probe_next(c, pr), 0, None, ev)
assert len(pr["answers"]) == app.PROBE_MAX and all(f"s{i}:basic" in pr["answers"] for i in range(1, 9)), "every topic gets its basic question"
assert c["levels"]["s1"] == 3 and c["levels"]["s8"] == 2, "deep question not reached: placed at 2, not 0"

c, pr = pcourse(2); ev = []
pr["qs"] = [q for q in pr["qs"] if q["key"].endswith("basic")]; pr["deep"] = "pending"
c["map"]["subskills"] = [{**x, "prerequisites": []} for x in c["map"]["subskills"]]
app.probe_answer(c, pr, "s1:basic", 0, None, ev); app.probe_answer(c, pr, "s2:basic", 1, None, ev)
assert not pr["done"] and app.probe_view(c, pr).get("waiting"), "deep questions still being written: wait, don't finish"
pr["deep"] = "ready"; assert app.probe_next(c, pr) is None and app.probe_levels(c, pr, final=True)["s1"] == 2, "no deep question came: basic right -> 2"

# mixed practice: pool, ladder, help marks every target, misses don't trigger remedial slides
c = course(); c["levels"] = {"s1": 4, "s2": 4}; c["todo"] = {"s1": None, "s2": None}
assert app.practice_pool(c) == [], "no evidence yet: nothing to practise"
for x in ("s1", "s2"): c["evidence"][x].append({**g(x), "ts": 1.0})
assert app.practice_pool(c) == ["s1", "s2"]
c["phase"] = "final"; assert app.practice_pool(c) == [], "no practice during a final"; c["phase"] = "teaching"
p = {"level": 0}
app.practice_step(p, ["correct"], "sure", False); assert p["level"] == 1
app.practice_step(p, ["correct"], "fairly", False); app.practice_step(p, ["correct"], None, True); assert p["level"] == 1, "unsure or helped solves hold"
app.practice_step(p, ["correct", "incorrect"], None, False); assert p["level"] == 0
app.practice_step(p, ["incorrect"], None, False); assert p["level"] == 0
c["round"] = {"s1": 0, "s2": 0}; c["focus"] = "s1"; c["phase"] = "complete"; c["chapters"][0]["done"] = True
fake(); app.turn(c, "", "practice")
assert app.practice_targets(c, 1, ["s1"]) == ["s2"] and app.practice_targets(c, 2, ["s1"]) == ["s2", "s1"], "just-practised topics go last"
assert c["practice"]["targets"] == ["s1"] and app.stage(c) == "practice" and "MIXED PRACTICE" in seen[-1] and "Grade nothing" in seen[-1]
c["practice"]["level"] = 2  # two ideas
fake("incorrect"); app.turn(c, "wrong")
assert "ONE grade per idea" in seen[-1] and c["practice"]["level"] == 1 and c["todo"]["s1"] is None, "a practice miss steps down, no remedial slides"
c["practice"]["targets"] = ["s1", "s2"]
fake(); app.turn(c, "", "hint")
assert c["told"].get("s1") and c["told"].get("s2") and c["practice"]["helped"], "a hint makes every target prompted"
fake(); app.turn(c, "", "review"); assert "practice" not in c, "another mode ends practice"
c["goal"] = "exam"; assert "pass an exam" in app.state_block(c, None)
app.call, app.load_doc, app.related = real

# budget: a request that could exceed the monthly cap is refused before it is sent
import json, tempfile, pathlib
app.SETTINGS = pathlib.Path(tempfile.mkdtemp()) / "s.json"
app.SETTINGS.write_text(json.dumps({"monthly_budget": 0.001, "backend": "claude_api"})); app.api_key = lambda: "sk-ant-test"
try:
    app.call(app.SONNET, None, "x" * 3000, [{"role": "user", "content": "hi"}], "test"); raise SystemExit("budget not enforced")
except app.HTTPException as e:
    assert e.status_code == 402
assert app._spend["reserved"] == 0
assert abs(app.usd(app.HAIKU, 200_000, 1000, 0, 0) - (200_000 * 0.5 + 1000 * 2.5) / 1e6) < 1e-12  # >100k tier

# ChatGPT plan: OpenAI strict schemas close every object and require every field, keeping fields named "title"
def closed(sc):
    if isinstance(sc, dict):
        if sc.get("type") == "object" and "properties" in sc:
            assert sc["additionalProperties"] is False and set(sc["required"]) == set(sc["properties"])
        for v in sc.values(): closed(v)
    elif isinstance(sc, list): [closed(x) for x in sc]
for M in (app.Deck, app.TutorTurn, app.PartMap, app.Lesson, app.Answer, app.Probe, app.Demo, app.Sheet, app.Links, app.Ping): closed(app.strict_schema(M.model_json_schema()))
assert "title" in app.strict_schema(app.Deck.model_json_schema())["$defs"]["Slide"]["properties"]

# demos: the no-network policy comes before any script, whatever the model wrote
for h in ("<!DOCTYPE html><html><head><script>1</script></head></html>", "<html><body><script>1</script>",
          "<header><script>1</script></header>"):
    out = app.demo_html(h); assert out.index("Content-Security-Policy") < out.lower().index("<script"), h
    assert out.lower().count("<!doctype") == 1

# problem sheets: a shown solution stays shown; grades only on linked, taught topics; solutions never sent
c, _ = pcourse(2); c["phase"] = "teaching"; c["started"] = [c["chapter"]]
c["levels"]["s1"] = 2; c["levels"]["s2"] = 0
c["problems"] = [{"id": "p1", "sheet": "s.pdf", "title": "Ex 1", "statement": "Do it", "solution": "SECRET-ANSWER", "topics": ["s1", "s2"], "status": "new"}]
app.start_problem(c, "p1"); assert c["sheet"]["pid"] == "p1" and "Do it" in c["chat"][-1]["content"]
assert "SECRET-ANSWER" not in json.dumps(app.public(c)), "reference solution leaked"
calls = []
base_turn = dict(placements=[], misconception="", message="m", visual="", diagram_mermaid="", show_pages=[],
                 focus_subskill_id="s1", question_subskill_id="s1", question_kind="application")
def fake_turn(grades, asks=True):
    def f(*a, **k):
        calls.append(a)
        return app.TutorTurn(**{**base_turn, "grades": grades, "asks_question": asks})
    return f
g = lambda sid, v: {"subskill_id": sid, "verdict": v, "unprompted": True, "kind": "application", "proposed_level": 3, "note": ""}
real = app.call, app.load_doc, app.related
app.load_doc = lambda cid: DOC; app.related = lambda *a, **k: ""
app.call = fake_turn([g("s1", "partial"), g("s2", "partial")]); app.turn(c, "first try")
assert c["problems"][0]["status"] == "attempted" and len(c["evidence"]["s2"]) == 0 and c["evidence"]["s1"][-1]["verdict"] == "partial"
assert "<sheet_problem" in json.dumps(calls[-1][3]) and "SECRET-ANSWER" in json.dumps(calls[-1][3]), "tutor sees the problem and the reference"
app.call = fake_turn([], asks=False); app.turn(c, "", command="just tell me")
assert c["problems"][0]["status"] == "shown" and "sheet" not in c
app.call = fake_turn([], asks=False); app.turn(c, "thanks")
assert c["problems"][0]["status"] == "shown", "a later turn doesn't rewrite a shown problem"
# sheet misses don't feed the test's two-misses rule; ending an untouched problem restores the question
c2, _ = pcourse(2); c2["phase"] = "teaching"; c2["started"] = [c2["chapter"]]; c2["levels"]["s1"] = 2
c2["problems"] = [{**c["problems"][0], "status": "new"}]; c2["pending"] = {"sid": "s2", "kind": "recall", "review": False}
before = (c2["fail_streak"], dict(c2.get("todo", {})), c2.get("round"))
app.start_problem(c2, "p1"); calls.clear()
app.call = fake_turn([g("s1", "incorrect")]); app.turn(c2, "wrong"); app.turn(c2, "wrong again")
assert (c2["fail_streak"], dict(c2.get("todo", {})), c2.get("round")) == before and "test round failed" not in json.dumps([a[3] for a in calls])
q = {"sid": "s2", "kind": "recall", "review": False}; c2["pending"] = q
app.start_problem(c2, "p1"); n = len(c2["chat"])
assert c2["sheet"]["was_pending"] == q
app.call, app.load_doc, app.related = real

# several files -> one course: each lecture one part, pages offset into the merged PDF, reading outside the path
import io, zipfile, pymupdf, ingest
def pdf(*pages):
    d = pymupdf.open()
    for t in pages: d.new_page().insert_text((50, 80), t, fontsize=11)
    return d.tobytes()
def pptx(slides, order):
    b = io.BytesIO(); z = zipfile.ZipFile(b, "w")
    P = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    R = 'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"'
    z.writestr("ppt/presentation.xml", f'<p:presentation {P}><p:sldIdLst>' + "".join(f'<p:sldId id="{256+i}" r:id="rId{i}"/>' for i in order) + '</p:sldIdLst></p:presentation>')
    z.writestr("ppt/_rels/presentation.xml.rels", f'<Relationships {R}>' + "".join(f'<Relationship Id="rId{i}" Target="slides/slide{i}.xml"/>' for i in range(1, len(slides) + 1)) + '</Relationships>')
    for i, (title, body, note) in enumerate(slides, 1):
        sp = lambda ph, t: f'<p:sp><p:nvSpPr><p:nvPr>{ph}</p:nvPr></p:nvSpPr><p:txBody><a:p><a:r><a:t>{t}</a:t></a:r></a:p></p:txBody></p:sp>'
        z.writestr(f"ppt/slides/slide{i}.xml", f'<p:sld {P}><p:cSld><p:spTree>{sp(chr(60) + "p:ph type=" + chr(34) + "title" + chr(34) + "/>", title)}{sp("", body)}</p:spTree></p:cSld></p:sld>')
        z.writestr(f"ppt/slides/_rels/slide{i}.xml.rels", f'<Relationships {R}><Relationship Id="rId9" Target="../notesSlides/notesSlide{i}.xml"/></Relationships>')
        z.writestr(f"ppt/notesSlides/notesSlide{i}.xml", f'<p:notes {P}><p:cSld><p:spTree>{sp("", note)}</p:spTree></p:cSld></p:notes>')
    z.close(); return b.getvalue()
deck = pptx([("Alpha", "first body", "say alpha"), ("Beta", "second body", "say beta")], order=[2, 1])
md = ingest.pptx_markdown(deck)
assert md.index("Slide 1: Beta") < md.index("Slide 2: Alpha") and "Speaker notes: say beta" in md, "deck order, not file numbering"
doc, merged = ingest.combine([("L1.pdf", pdf("one a", "one b"), "lecture"), ("L2.pptx", deck, "lecture"),
                              ("L3.pdf", pdf("three"), "lecture"), ("book.md", b"# A\n" + b"x " * 9000 + b"\n# B\n" + b"y " * 9000, "material")])
lec = [ch for ch in doc["chapters"] if ch["role"] == "lecture"]
assert len(lec) == 3 and not any(ch["appendix"] for ch in lec), "two short lectures are two parts, not merged"
assert all(ch["appendix"] for ch in doc["chapters"] if ch["role"] == "material"), "reading sits outside the path"
assert len({ch["id"] for ch in doc["chapters"]}) == len(doc["chapters"]) and len({s["id"] for s in doc["sections"]}) == len(doc["sections"])
l3 = [s for s in doc["sections"] if s["chapter"] == lec[2]["id"]]
assert l3[0]["pages"] == [3] and "[Page 3]" in l3[0]["text"] and "three" in l3[0]["text"], "page offset into the merged PDF"
assert pymupdf.open(stream=merged, filetype="pdf").page_count == 3 and len(doc["pages"]) == 3
assert any("say alpha" in s["text"] for s in doc["sections"]), "pptx sections keep their text (no page refresh)"
doc2, _ = ingest.combine([("book.md", b"# A\n" + b"x " * 9000 + b"\n# B\n" + b"y " * 9000, "material")])
assert not any(ch["appendix"] for ch in doc2["chapters"]), "no lectures: the reading is the path"
parts = app.chunks(("para " * 400 + "\n\n") * 70)  # ~140k chars
assert len(parts) == 3 and all(len(x) <= 50_000 for x in parts) and "".join(parts) == ("para " * 400 + "\n\n") * 70, "sheet pieces cover it all"
print("all rule checks passed")
