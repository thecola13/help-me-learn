"""Scenes: diagrams/animations built from a fixed asset library (static/scenes.js renders them).

The model only picks structure (nodes, edges, groups) and steps; layout comes from a template in code,
so a scene can't come out as spaghetti. Everything is validated before it reaches the browser.
"""
from typing import Literal

from pydantic import BaseModel

Asset = Literal[
    # actors & places
    "person", "group", "attacker", "robot", "server", "database", "laptop", "phone", "cloud", "bank",
    "hospital", "building", "globe", "antenna",
    # data & crypto
    "document", "table", "matrix", "vector", "envelope", "package", "key", "lock", "unlock", "shield",
    "hash", "dice", "noise", "puzzle", "coin", "sum", "function", "chart", "brain", "neuron", "gear",
    # signals
    "eye", "check", "cross", "warning", "question", "lightbulb", "magnifier", "clock", "scale",
    # plain shapes
    "circle", "square", "diamond", "triangle", "hexagon", "star", "note",
]
ASSETS = list(Asset.__args__)
Color = Literal["blue", "orange", "aqua", "yellow", "magenta", "green", "violet", "red", "gray"]
Template = Literal["hub", "pipeline", "layers", "two_worlds", "circle", "grid"]


class SceneNode(BaseModel):
    id: str
    asset: Asset
    label: str
    sublabel: str          # "" if none; small text under the label (e.g. "holds x₁")
    color: Color
    group: str             # SceneGroup id or ""


class SceneEdge(BaseModel):
    id: str
    source: str
    target: str
    label: str
    style: Literal["solid", "dashed"]
    directed: bool


class SceneGroup(BaseModel):
    id: str
    label: str             # e.g. "Real world", "Clients", "Pool: LGBTQ raters"


class SceneAction(BaseModel):
    # send: token travels source -> target.  highlight/pulse: draw attention to target for this step.
    # reveal/hide: show/hide node or edge `target`.  label: set target node's sublabel to `text`.
    # know: add fact `text` to target party's "what it knows" panel.
    type: Literal["send", "highlight", "pulse", "reveal", "hide", "label", "know"]
    source: str
    target: str
    token_asset: Asset
    token_label: str
    text: str
    color: Color


class SceneStep(BaseModel):
    caption: str           # one or two sentences narrating this step
    actions: list[SceneAction]


class Scene(BaseModel):
    title: str
    template: Template     # hub: one centre (hub) + parties around; pipeline: left->right chain;
                           # layers: DAG by edge direction; two_worlds: two groups side by side;
                           # circle: peers on a ring; grid: many similar items
    hub: str               # node id at the centre for "hub", else ""
    nodes: list[SceneNode]
    edges: list[SceneEdge]
    groups: list[SceneGroup]
    initially_hidden: list[str]   # node/edge ids revealed later by a step
    steps: list[SceneStep]        # [] for a static diagram


LIMITS = {"nodes": 14, "edges": 24, "groups": 4, "steps": 12, "actions": 10}


def validate_scene(s: dict) -> dict | None:
    """Drop anything dangling instead of failing; None if nothing drawable is left."""
    nodes, seen = [], set()
    for n in s.get("nodes", [])[:LIMITS["nodes"]]:
        if n["id"] and n["id"] not in seen and n["asset"] in ASSETS:
            seen.add(n["id"]); nodes.append(n)
    if not nodes: return None
    gids = {g["id"] for g in s.get("groups", [])[:LIMITS["groups"]]}
    for n in nodes:
        if n["group"] not in gids: n["group"] = ""
    edges, eids = [], set()
    for e in s.get("edges", [])[:LIMITS["edges"]]:
        if e["source"] in seen and e["target"] in seen and e["source"] != e["target"] and e["id"] not in eids:
            eids.add(e["id"]); edges.append(e)
    ids = seen | eids
    steps = []
    for st in s.get("steps", [])[:LIMITS["steps"]]:
        acts = []
        for a in st["actions"][:LIMITS["actions"]]:
            if a["type"] == "send" and (a["source"] not in seen or a["target"] not in seen): continue
            if a["type"] in ("highlight", "pulse", "label", "know") and a["target"] not in seen: continue
            if a["type"] in ("reveal", "hide") and a["target"] not in ids: continue
            acts.append(a)
        if st["caption"].strip() or acts: steps.append({"caption": st["caption"], "actions": acts})
    hub = s.get("hub", "") if s.get("hub", "") in seen else ""
    template = s.get("template", "layers")
    if template == "hub" and not hub: template = "circle"
    return {"title": s.get("title", ""), "template": template, "hub": hub, "nodes": nodes, "edges": edges,
            "groups": [g for g in s.get("groups", []) if g["id"] in gids],
            "initially_hidden": [i for i in s.get("initially_hidden", []) if i in ids], "steps": steps}


SCENE_PROMPT = f"""You design small teaching visuals ("scenes") built from a fixed icon library, for a tutoring app.
A scene is a diagram of nodes (icons with labels) and edges, optionally animated by steps in which tokens
(messages, shares, keys, data) travel between nodes while a caption narrates and a side panel tracks what
each party knows. The app does the layout; you choose the template, the structure and the story.

Rules:
- Be FAITHFUL to the source excerpt: same parties, same messages, same order. Never invent protocol steps.
  If the excerpt doesn't specify something, keep it generic rather than guessing.
- 3-10 nodes is ideal (max {LIMITS['nodes']}). Labels <= 3 words; sublabels <= 5 words. Token labels <= 8 chars
  (use symbols: x₁, r, Enc(x), ⟦x⟧₂, Σ, θ, ∇).
- Templates: hub = many parties + one centre (server/aggregator; set `hub`); pipeline = data flowing through
  stages; layers = dependency/causal structure; two_worlds = two groups compared (before vs
  after; give both groups and assign every node a group); circle = peers exchanging with each other;
  grid = many similar items (e.g. voters, samples).
- Animate (4-10 steps) when the idea is a PROCESS (who sends what to whom, in what order, what each party
  learns). Leave steps empty for a static STRUCTURE.
- Each step: a 1-2 sentence caption + the actions happening at that moment (sends in one step run together).
  Use "know" actions to record what a party learns (e.g. "share s₂ of x₁", "only the sum Σxᵢ") - this is the
  most valuable part for privacy/multi-party ideas: make it explicit who learns what and who does NOT.
- Use "attacker"/"eye" for adversaries or curious parties, "puzzle" for secret shares, "lock"/"key" for
  encryption, "noise" for random noise, "sum" for aggregation, "dice" for randomness, "database"/"table" for data.
- Colors: give each party a distinct color in the order blue, orange, aqua, magenta, green, violet; use red
  only for adversaries/errors and gray for neutral infrastructure. A token takes its sender's color.
- Every field is required: use "" / [] when unused; for non-send actions set token_asset to "note".
- Icons available: {", ".join(ASSETS)}."""
