/* Scenes: a fixed library of SVG assets + a renderer/player for teaching visuals.
 *
 * Scene JSON contract: scene.py (template, hub, nodes, edges, groups, initially_hidden, steps).
 * Layout is computed here from the template, so model output can't produce spaghetti.
 *
 *   Scenes.render(container, scene, opts) -> controller {play, pause, next, prev, goto(k), destroy, step}
 *   Scenes.icon(name, color) -> standalone <svg> string
 *   Scenes.topicMap(container, subskills, levels, focusId, onClick, opts) -> controller {destroy}
 *   Scenes.ASSETS, Scenes.COLORS
 */
(function () {
  "use strict";
  const NS = "http://www.w3.org/2000/svg";
  const COLORS = ["blue", "orange", "aqua", "magenta", "green", "violet", "yellow", "red", "gray"];

  // ---------------------------------------------------------------- icons (64x64 grid)
  // classes: f = tinted fill + stroke, s = stroke only, d = solid colour, e = surface "hole", t = text
  const gearPath = (() => {
    const teeth = 8, ro = 25, ri = 19, pts = [];
    for (let i = 0; i < teeth; i++) {
      const a = (i / teeth) * Math.PI * 2, w = Math.PI / teeth;
      for (const [r, da] of [[ri, -w * 0.62], [ro, -w * 0.38], [ro, w * 0.38], [ri, w * 0.62]])
        pts.push([32 + r * Math.cos(a + da), 32 + r * Math.sin(a + da)]);
    }
    return "M" + pts.map(p => p.map(v => v.toFixed(1)).join(" ")).join("L") + "Z";
  })();
  const starPts = (n, ro, ri, cx = 32, cy = 33) => Array.from({length: n * 2}, (_, i) => {
    const a = -Math.PI / 2 + i * Math.PI / n, r = i % 2 ? ri : ro;
    return `${(cx + r * Math.cos(a)).toFixed(1)},${(cy + r * Math.sin(a)).toFixed(1)}`;
  }).join(" ");
  const hexPts = Array.from({length: 6}, (_, i) => {
    const a = Math.PI / 6 + i * Math.PI / 3;
    return `${(32 + 23 * Math.cos(a)).toFixed(1)},${(32 + 23 * Math.sin(a)).toFixed(1)}`;
  }).join(" ");
  const brainHalf = `<path class="f" d="M31 13c-4-4-12-3-14 3-6 1-9 8-6 13-4 4-2 12 4 13 1 6 9 9 16 6z"/>
    <path class="s" d="M23 22c3 0 5 2 5 5M17 33c4-1 7 1 8 4M24 45c0-3 2-5 5-5"/>`;

  const ICONS = {
    person: `<circle class="f" cx="32" cy="20" r="9"/><path class="f" d="M14 54c0-10 8-17 18-17s18 7 18 17z"/>`,
    group: `<circle class="f" cx="22" cy="19" r="7"/><path class="f" d="M8 47c0-8 6-14 14-14 5 0 9 2 11 6"/>
      <circle class="f" cx="40" cy="24" r="8"/><path class="f" d="M24 55c0-9 7-15 16-15s16 6 16 15z"/>`,
    attacker: `<path class="f" d="M32 8c-12 0-19 10-19 22v24h38V30C51 18 44 8 32 8z"/>
      <ellipse class="d" cx="32" cy="30" rx="9" ry="10"/><circle class="e" cx="28.5" cy="29" r="2"/><circle class="e" cx="35.5" cy="29" r="2"/>
      <path class="s" d="M22 54V44M42 54V44"/>`,
    robot: `<path class="s" d="M32 18v-7"/><circle class="d" cx="32" cy="9" r="3"/>
      <rect class="f" x="14" y="18" width="36" height="30" rx="7"/><circle class="d" cx="25" cy="31" r="3.5"/><circle class="d" cx="39" cy="31" r="3.5"/>
      <path class="s" d="M26 40h12M10 30v8M54 30v8"/><path class="f" d="M22 48v6h20v-6"/>`,
    server: `<rect class="f" x="12" y="10" width="40" height="19" rx="4"/><rect class="f" x="12" y="35" width="40" height="19" rx="4"/>
      <circle class="d" cx="20" cy="19.5" r="2.5"/><circle class="d" cx="20" cy="44.5" r="2.5"/><path class="s" d="M30 19.5h14M30 44.5h14"/>`,
    database: `<path class="f" d="M14 16v32c0 5 8 8 18 8s18-3 18-8V16"/><ellipse class="f" cx="32" cy="16" rx="18" ry="7"/>
      <path class="s" d="M14 32c0 5 8 8 18 8s18-3 18-8"/>`,
    laptop: `<rect class="f" x="14" y="13" width="36" height="25" rx="3"/><path class="f" d="M7 44h50l-4 7H11z"/><path class="s" d="M28 47.5h8"/>`,
    phone: `<rect class="f" x="20" y="7" width="24" height="50" rx="5"/><path class="s" d="M28 49h8M29 12h6"/>`,
    cloud: `<path class="f" d="M19 47h27a10 10 0 0 0 1.5-19.9A14 14 0 0 0 20.4 24 11.5 11.5 0 0 0 19 47z"/>`,
    bank: `<path class="f" d="M7 24L32 10l25 14z"/><path class="s" d="M15 29v15M26 29v15M38 29v15M49 29v15"/><rect class="f" x="9" y="47" width="46" height="7" rx="2"/>`,
    hospital: `<rect class="f" x="11" y="13" width="42" height="41" rx="4"/><path class="d" d="M28 21h8v8h8v8h-8v8h-8v-8h-8v-8h8z"/>`,
    building: `<rect class="f" x="16" y="9" width="32" height="46" rx="2"/>
      <path class="s" d="M23 17h4M37 17h4M23 26h4M37 26h4M23 35h4M37 35h4"/><path class="f" d="M28 55V45h8v10"/>`,
    globe: `<circle class="f" cx="32" cy="32" r="22"/><ellipse class="s" cx="32" cy="32" rx="10" ry="22"/><path class="s" d="M10 32h44M14 21h36M14 43h36"/>`,
    antenna: `<path class="s" d="M32 30L23 56M32 30l9 26M26.5 45h11"/><circle class="d" cx="32" cy="26" r="4.5"/>
      <path class="s" d="M22 16a14 14 0 0 0 0 20M42 16a14 14 0 0 1 0 20M15 10a23 23 0 0 0 0 32M49 10a23 23 0 0 1 0 32"/>`,
    document: `<path class="f" d="M17 8h21l10 10v38H17z"/><path class="s" d="M38 8v10h10M23 29h18M23 37h18M23 45h11"/>`,
    table: `<rect class="f" x="9" y="13" width="46" height="38" rx="3"/><rect class="d" x="9" y="13" width="46" height="10" rx="3" opacity=".35"/>
      <path class="s" d="M9 23h46M9 37h46M24.5 13v38M39.5 13v38"/>`,
    matrix: `<path class="s" d="M17 11h-6v42h6M47 11h6v42h-6"/>
      ${[20, 32, 44].map(x => [20, 32, 44].map(y => `<circle class="d" cx="${x}" cy="${y}" r="3.6"/>`).join("")).join("")}`,
    vector: `<path class="s" d="M27 9h-6v46h6M37 9h6v46h-6"/>${[19, 32, 45].map(y => `<circle class="d" cx="32" cy="${y}" r="3.8"/>`).join("")}`,
    envelope: `<rect class="f" x="9" y="15" width="46" height="34" rx="4"/><path class="s" d="M10 18l22 17 22-17"/>`,
    package: `<path class="f" d="M11 21l21-10 21 10v23L32 55 11 44z"/><path class="s" d="M11 21l21 11 21-11M32 32v23M21 16l21 10"/>`,
    key: `<circle class="f" cx="20" cy="32" r="11"/><circle class="e" cx="17" cy="32" r="3"/><circle class="s" cx="17" cy="32" r="3"/>
      <path class="s" d="M31 32h24M46 32v8M53 32v6"/>`,
    lock: `<path class="s" d="M21 28v-6a11 11 0 0 1 22 0v6"/><rect class="f" x="14" y="28" width="36" height="27" rx="5"/>
      <circle class="d" cx="32" cy="39" r="3.5"/><path class="s" d="M32 41v6"/>`,
    unlock: `<path class="s" d="M21 28v-6a11 11 0 0 1 21-4.5"/><rect class="f" x="14" y="28" width="36" height="27" rx="5"/>
      <circle class="d" cx="32" cy="39" r="3.5"/><path class="s" d="M32 41v6"/>`,
    shield: `<path class="f" d="M32 7l21 7v16c0 13-9 22-21 27-12-5-21-14-21-27V14z"/><path class="s" d="M23 32l6 6 12-13"/>`,
    hash: `<rect class="f" x="10" y="10" width="44" height="44" rx="9"/><path class="s" d="M27 18l-4 28M41 18l-4 28M19 27h28M17 37h28"/>`,
    dice: `<rect class="f" x="11" y="11" width="42" height="42" rx="9"/>
      ${[[22, 22], [42, 22], [32, 32], [22, 42], [42, 42]].map(([x, y]) => `<circle class="d" cx="${x}" cy="${y}" r="3.8"/>`).join("")}`,
    noise: `<rect class="f" x="7" y="14" width="50" height="36" rx="8"/><path class="s" d="M12 33l5-9 5 15 5-19 5 22 5-17 5 12 5-8 5 4"/>`,
    puzzle: `<path class="f" d="M13 23h10a6.5 6.5 0 1 1 12 0h10v10a6.5 6.5 0 1 1 0 12v10H13V45a6.5 6.5 0 1 0 0-12z"/>`,
    coin: `<ellipse class="f" cx="32" cy="44" rx="18" ry="7"/><path class="f" d="M14 36v8c0 4 8 7 18 7s18-3 18-7v-8"/>
      <ellipse class="f" cx="32" cy="30" rx="18" ry="7"/><path class="f" d="M14 22v8c0 4 8 7 18 7s18-3 18-7v-8"/><ellipse class="f" cx="32" cy="22" rx="18" ry="7"/>`,
    sum: `<rect class="f" x="10" y="10" width="44" height="44" rx="10"/><path class="s" d="M42 19H22l11 13-11 13h20" style="stroke-width:3.2"/>`,
    function: `<rect class="f" x="8" y="14" width="48" height="36" rx="8"/><text class="t" x="32" y="39" text-anchor="middle">f(x)</text>`,
    chart: `<path class="s" d="M11 10v43h43"/><rect class="f" x="17" y="34" width="8" height="15" rx="1.5"/><rect class="f" x="29" y="24" width="8" height="25" rx="1.5"/><rect class="f" x="41" y="15" width="8" height="34" rx="1.5"/>`,
    brain: `${brainHalf}<g transform="translate(64 0) scale(-1 1)">${brainHalf}</g><path class="s" d="M32 14v35"/>`,
    neuron: `<path class="s" d="M19 32L7 24M19 32L7 40M21 26l-6-13M21 38l-6 13M35 32h17M46 32l7-7M46 32l7 7"/>
      <circle class="f" cx="24" cy="32" r="9"/><circle class="d" cx="24" cy="32" r="3"/><circle class="d" cx="54" cy="24" r="2.5"/><circle class="d" cx="54" cy="40" r="2.5"/>`,
    gear: `<path class="f" d="${gearPath}"/><circle class="e" cx="32" cy="32" r="7"/><circle class="s" cx="32" cy="32" r="7"/>`,
    eye: `<path class="f" d="M5 32c8-12 17-18 27-18s19 6 27 18c-8 12-17 18-27 18S13 44 5 32z"/><circle class="d" cx="32" cy="32" r="9"/><circle class="e" cx="29" cy="29" r="3"/>`,
    check: `<circle class="f" cx="32" cy="32" r="22"/><path class="s" d="M21 33l8 8 15-17" style="stroke-width:3.5"/>`,
    cross: `<circle class="f" cx="32" cy="32" r="22"/><path class="s" d="M23 23l18 18M41 23L23 41" style="stroke-width:3.5"/>`,
    warning: `<path class="f" d="M32 9L57 53H7z"/><path class="s" d="M32 25v14" style="stroke-width:3.5"/><circle class="d" cx="32" cy="46" r="2.6"/>`,
    question: `<circle class="f" cx="32" cy="32" r="22"/><path class="s" d="M25 26a7.5 7.5 0 1 1 10.5 6.8c-2.3 1.1-3.5 3-3.5 5.4v1.3" style="stroke-width:3.2"/><circle class="d" cx="32" cy="46" r="2.6"/>`,
    lightbulb: `<path class="f" d="M32 7a16 16 0 0 0-9.5 28.9c2.2 1.7 3.5 4.3 3.5 7.1h12c0-2.8 1.3-5.4 3.5-7.1A16 16 0 0 0 32 7z"/>
      <path class="s" d="M26 49h12M28 55h8M32 43V31M27.5 27l4.5 4 4.5-4"/>`,
    magnifier: `<circle class="f" cx="27" cy="27" r="16"/><path class="s" d="M39 39l14 14" style="stroke-width:5"/><path class="s" d="M19 23a9 9 0 0 1 8-6"/>`,
    clock: `<circle class="f" cx="32" cy="32" r="22"/><path class="s" d="M32 18v14l9 6"/>`,
    scale: `<path class="s" d="M32 11v41M21 53h22M11 19h42"/><path class="s" d="M11 19L5 35M11 19l6 16M53 19l-6 16M53 19l6 16"/>
      <path class="f" d="M3 35a8 5 0 0 0 16 0z"/><path class="f" d="M45 35a8 5 0 0 0 16 0z"/><circle class="d" cx="32" cy="11" r="3"/>`,
    circle: `<circle class="f" cx="32" cy="32" r="22"/>`,
    square: `<rect class="f" x="11" y="11" width="42" height="42" rx="5"/>`,
    diamond: `<path class="f" d="M32 7l25 25-25 25L7 32z"/>`,
    triangle: `<path class="f" d="M32 9l25 44H7z"/>`,
    hexagon: `<polygon class="f" points="${hexPts}"/>`,
    star: `<polygon class="f" points="${starPts(5, 24, 10)}"/>`,
    note: `<path class="f" d="M12 10h40v32L42 54H12z"/><path class="s" d="M42 54V42h10M19 21h26M19 29h26M19 37h16"/>`,
  };
  const ASSETS = Object.keys(ICONS);

  // ---------------------------------------------------------------- CSS (scoped, sc-)
  const CSS = `
.sc-root,.sc-svgicon{--sc-surface:#fff;--sc-surface2:#f6f5f2;--sc-text:#191919;--sc-text2:#666;--sc-line:#e4e2dc;--sc-edge:#a9a59c;
 --sc-blue:#257de0;--sc-orange:#f47230;--sc-aqua:#00b894;--sc-yellow:#f2a600;--sc-magenta:#ee7fac;--sc-green:#008a17;--sc-violet:#6a4ce2;--sc-red:#ec4647;--sc-gray:#8a8a8a;--sc-tint:16%}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])) :is(.sc-root,.sc-svgicon){--sc-surface:#191919;--sc-surface2:#121212;--sc-text:#efefef;--sc-text2:#9c9c9c;--sc-line:#2e2e2e;--sc-edge:#6b6862;
 --sc-blue:#338ced;--sc-orange:#e76624;--sc-aqua:#00a888;--sc-yellow:#d28e05;--sc-magenta:#e24d8b;--sc-green:#0aac23;--sc-violet:#9887ef;--sc-red:#eb6263;--sc-gray:#9c9c9c;--sc-tint:24%}}
:root[data-theme="dark"] :is(.sc-root,.sc-svgicon){--sc-surface:#191919;--sc-surface2:#121212;--sc-text:#efefef;--sc-text2:#9c9c9c;--sc-line:#2e2e2e;--sc-edge:#6b6862;
 --sc-blue:#338ced;--sc-orange:#e76624;--sc-aqua:#00a888;--sc-yellow:#d28e05;--sc-magenta:#e24d8b;--sc-green:#0aac23;--sc-violet:#9887ef;--sc-red:#eb6263;--sc-gray:#9c9c9c;--sc-tint:24%}
.sc-i .f{fill:color-mix(in srgb,var(--c) var(--sc-tint),var(--sc-surface));stroke:var(--c);stroke-width:2.5;stroke-linejoin:round;stroke-linecap:round}
.sc-i .s{fill:none;stroke:var(--c);stroke-width:2.5;stroke-linejoin:round;stroke-linecap:round}
.sc-i .d{fill:var(--c)}.sc-i .e{fill:var(--sc-surface)}
.sc-i .t{fill:var(--c);font:italic 700 17px Georgia,"Times New Roman",serif}
.sc-root{container-type:inline-size;color:var(--sc-text);background:var(--sc-surface);border:1px solid var(--sc-line);border-radius:12px;padding:12px 14px;font-family:inherit;outline:none}
.sc-root:focus-visible{box-shadow:0 0 0 2px var(--sc-blue)}
.sc-title{font-weight:650;font-size:14px;margin:0 0 6px}
.sc-body{display:flex;gap:14px;align-items:flex-start}
.sc-stage{flex:1;min-width:0}
.sc-stage svg{display:block;width:100%;height:auto;overflow:visible}
.sc-know{width:220px;flex:none;font-size:12.5px;border-left:1px solid var(--sc-line);padding-left:12px;max-height:480px;overflow:auto}
.sc-know h4{margin:2px 0 8px;font-size:11px;letter-spacing:.06em;text-transform:uppercase;color:var(--sc-text2)}
.sc-kp{margin-bottom:10px}.sc-kp-h{display:flex;align-items:center;gap:6px;font-weight:600}
.sc-kp-h svg{width:20px;height:20px;flex:none}
.sc-kp ul{margin:3px 0 0;padding:0 0 0 26px}.sc-kp li{margin:2px 0;line-height:1.35}
.sc-kp li.sc-new{background:color-mix(in srgb,var(--sc-yellow) 22%,transparent);border-radius:4px;padding:0 4px;margin-left:-4px}
.sc-kp .sc-none{color:var(--sc-text2);padding-left:26px}
@container (max-width:620px){.sc-body{flex-direction:column}.sc-know{width:auto;border-left:none;border-top:1px solid var(--sc-line);padding:10px 0 0;max-height:none;align-self:stretch}}
.sc-caption{min-height:42px;margin-top:8px;padding:8px 12px;border-radius:8px;background:var(--sc-surface2);font-size:14px;line-height:1.45;display:flex;gap:10px;align-items:baseline}
.sc-caption b{font-size:11px;letter-spacing:.05em;text-transform:uppercase;color:var(--sc-text2);white-space:nowrap}
.sc-ctrl{display:flex;align-items:center;gap:6px;margin-top:8px;flex-wrap:wrap}
.sc-ctrl button{font:inherit;font-size:13px;border:1px solid var(--sc-line);background:var(--sc-surface);color:var(--sc-text);border-radius:8px;padding:4px 10px;cursor:pointer;min-width:34px}
.sc-ctrl button:hover:not(:disabled){border-color:var(--sc-blue)}.sc-ctrl button:disabled{opacity:.4;cursor:default}
.sc-ctrl button[aria-pressed="true"]{background:color-mix(in srgb,var(--sc-blue) 14%,var(--sc-surface));border-color:var(--sc-blue)}
.sc-dots{display:flex;gap:4px;margin-left:auto;align-items:center}
.sc-dots i{width:8px;height:8px;border-radius:50%;background:var(--sc-line);cursor:pointer}
.sc-dots i.on{background:var(--sc-blue)}
.sc-count{font-size:12px;color:var(--sc-text2);min-width:44px;text-align:center}
.sc-node,.sc-edge,.sc-group{transition:opacity .45s}
.sc-gone{opacity:0;pointer-events:none}
.sc-under{opacity:.15}
.sc-lbl{font-size:13px;font-weight:600;fill:var(--sc-text)}
.sc-sub{font-size:11px;fill:var(--sc-text2)}
.sc-sub.sc-changed{fill:var(--sc-text);font-weight:600}
.sc-elbl rect{fill:var(--sc-surface);stroke:var(--sc-line)}.sc-elbl text{font-size:10.5px;fill:var(--sc-text2)}
.sc-gbox{fill:color-mix(in srgb,var(--sc-text2) 5%,transparent);stroke:var(--sc-line);stroke-width:1.5;stroke-dasharray:5 4}
.sc-glbl{font-size:11px;font-weight:700;letter-spacing:.05em;text-transform:uppercase;fill:var(--sc-text2)}
.sc-eline{fill:none;stroke:var(--sc-edge);stroke-width:2;stroke-linecap:round}
.sc-earrow{fill:var(--sc-edge)}
.sc-frame{fill:none;stroke-width:2.5}
.sc-ring{fill:none;stroke-width:3;opacity:0;transition:opacity .3s}.sc-hl .sc-ring{opacity:.9}
.sc-hl .sc-ring{animation:sc-ring 1.6s ease-in-out infinite}
.sc-pulse .sc-ico{animation:sc-pop .9s ease-out 2;transform-box:fill-box;transform-origin:center}
@keyframes sc-ring{50%{stroke-width:6;opacity:.45}}
@keyframes sc-pop{40%{transform:scale(1.14)}}
.sc-tok-chip{fill:var(--sc-surface);stroke-width:2}
.sc-tok-pill{fill:var(--sc-surface);stroke-width:1.5}
.sc-tok-txt{font-size:11.5px;font-weight:650;fill:var(--sc-text)}
.sc-topic{cursor:pointer}.sc-topic:hover .sc-tbg{stroke:var(--sc-blue)}
.sc-topic:focus{outline:none}.sc-topic:focus-visible .sc-tbg{stroke:var(--sc-blue);stroke-width:3}
.sc-tbg{fill:var(--sc-surface);stroke:var(--sc-line);stroke-width:5}
.sc-tlv{font-size:15px;font-weight:700;fill:var(--sc-text)}
.sc-focus-halo{fill:none;stroke:var(--sc-blue);stroke-width:2.5;stroke-dasharray:4 3}
@media (prefers-reduced-motion:reduce){.sc-hl .sc-ring,.sc-pulse .sc-ico{animation:none}.sc-node,.sc-edge,.sc-group{transition:none}}
`;
  function ensureCss() {
    if (document.getElementById("sc-css")) return;
    const st = document.createElement("style"); st.id = "sc-css"; st.textContent = CSS; document.head.appendChild(st);
  }
  const colorVar = c => `var(--sc-${COLORS.includes(c) ? c : "gray"})`;
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  function iconMarkup(name) { return ICONS[name] || ICONS.circle; }
  function icon(name, color = "blue") {
    ensureCss();
    return `<svg class="sc-svgicon sc-i" viewBox="0 0 64 64" style="--c:${colorVar(color)}" role="img" aria-label="${esc(name)}">${iconMarkup(name)}</svg>`;
  }

  // ---------------------------------------------------------------- text measuring/wrapping
  const mctx = document.createElement("canvas").getContext("2d");
  function tw(text, size, weight = 400) {
    mctx.font = `${weight} ${size}px ui-sans-serif, -apple-system, "Segoe UI", sans-serif`;
    return mctx.measureText(text).width;
  }
  function wrap(text, maxW, size, weight, maxLines) {
    const words = String(text || "").split(/\s+/).filter(Boolean), lines = [];
    let cur = "";
    for (const w of words) {
      const t = cur ? cur + " " + w : w;
      if (tw(t, size, weight) <= maxW || !cur) cur = t; else { lines.push(cur); cur = w; }
    }
    if (cur) lines.push(cur);
    let cut = lines.length > maxLines;
    const out = lines.slice(0, maxLines);
    for (let i = 0; i < out.length; i++) {
      let l = out[i];
      const last = i === out.length - 1;
      if (tw(l, size, weight) > maxW || (last && cut)) {
        while (l.length > 1 && tw(l + "…", size, weight) > maxW) l = l.slice(0, -1);
        out[i] = l.replace(/\s+$/, "") + "…"; cut = true;
      }
    }
    return {lines: out, cut};
  }

  // ---------------------------------------------------------------- normalisation
  function normalize(sc) {
    sc = sc || {};
    const nodes = [], seen = new Set();
    for (const n of sc.nodes || []) {
      if (!n || !n.id || seen.has(n.id)) continue;
      seen.add(n.id);
      nodes.push({id: String(n.id), asset: ICONS[n.asset] ? n.asset : "circle", label: n.label || "", sublabel: n.sublabel || "",
        color: COLORS.includes(n.color) ? n.color : "gray", group: n.group || "", kind: n.kind, level: n.level, focus: n.focus});
    }
    const groups = (sc.groups || []).filter(g => g && g.id);
    const gids = new Set(groups.map(g => g.id));
    nodes.forEach(n => { if (!gids.has(n.group)) n.group = ""; });
    const edges = [], eids = new Set();
    (sc.edges || []).forEach((e, i) => {
      if (!e || !seen.has(e.source) || !seen.has(e.target) || e.source === e.target) return;
      const id = e.id && !eids.has(e.id) ? e.id : "_e" + i;
      eids.add(id);
      edges.push({id, source: e.source, target: e.target, label: e.label || "", style: e.style === "dashed" ? "dashed" : "solid", directed: e.directed !== false});
    });
    const ids = new Set([...seen, ...eids]);
    const steps = (sc.steps || []).map(st => ({caption: (st && st.caption) || "", actions: ((st && st.actions) || []).filter(a => a && (
      a.type === "send" ? seen.has(a.source) && seen.has(a.target)
        : ["highlight", "pulse", "label", "know"].includes(a.type) ? seen.has(a.target)
        : ["reveal", "hide"].includes(a.type) ? ids.has(a.target) : false))}));
    let template = ["hub", "pipeline", "layers", "two_worlds", "circle", "grid"].includes(sc.template) ? sc.template : "layers";
    const hub = seen.has(sc.hub) ? sc.hub : "";
    if (template === "hub" && !hub) template = "circle";
    if (template === "two_worlds" && groups.length < 2) template = "layers";
    return {title: sc.title || "", template, hub, nodes, edges, groups, steps,
      initially_hidden: (sc.initially_hidden || []).filter(i => ids.has(i))};
  }

  // ---------------------------------------------------------------- layout
  const DX = 172, DY = 150;
  function ranks(nodes, edges) {
    // longest-path layering on directed edges; back edges (cycles) ignored via DFS colouring
    const out = new Map(nodes.map(n => [n.id, []])), state = new Map(), keep = [];
    edges.forEach(e => out.get(e.source).push(e));
    const dfs = id => {
      state.set(id, 1);
      for (const e of out.get(id)) {
        const s = state.get(e.target);
        if (s === 1) continue;                          // back edge -> cycle, skip
        keep.push(e);
        if (!s) dfs(e.target);
      }
      state.set(id, 2);
    };
    nodes.forEach(n => { if (!state.get(n.id)) dfs(n.id); });
    const r = new Map(nodes.map(n => [n.id, 0]));
    for (let it = 0; it < nodes.length; it++) {
      let ch = false;
      for (const e of keep) if (r.get(e.target) < r.get(e.source) + 1) { r.set(e.target, r.get(e.source) + 1); ch = true; }
      if (!ch) break;
    }
    return {r, keep};
  }
  function layered(nodes, edges, horizontal, maxPerRow, groupOrder) {
    const {r, keep} = ranks(nodes, edges);
    const rows = [];
    nodes.forEach(n => { const k = r.get(n.id); (rows[k] = rows[k] || []).push(n.id); });
    const rowsF = rows.filter(Boolean);
    // barycenter crossing reduction (a few down/up sweeps), then keep groups contiguous
    const pos = new Map();
    rowsF.forEach(row => row.forEach((id, i) => pos.set(id, i - (row.length - 1) / 2)));
    const nb = (id, dir) => keep.filter(e => (dir > 0 ? e.target : e.source) === id).map(e => dir > 0 ? e.source : e.target);
    for (let sweep = 0; sweep < 4; sweep++) {
      const dir = sweep % 2 ? -1 : 1;
      const order = dir > 0 ? rowsF : [...rowsF].reverse();
      for (const row of order) {
        const bc = id => { const ns = nb(id, dir).filter(x => pos.has(x)); return ns.length ? ns.reduce((a, x) => a + pos.get(x), 0) / ns.length : pos.get(id); };
        const b = new Map(row.map(id => [id, bc(id)]));
        row.sort((a, c) => b.get(a) - b.get(c));
        row.forEach((id, i) => pos.set(id, i - (row.length - 1) / 2));
      }
    }
    if (groupOrder) rowsF.forEach(row => {
      const gi = id => groupOrder(id);
      row.sort((a, c) => gi(a) - gi(c) || pos.get(a) - pos.get(c));
    });
    // wrap long rows into several sub-rows
    const final = [];
    rowsF.forEach(row => { for (let i = 0; i < row.length; i += maxPerRow) final.push(row.slice(i, i + maxPerRow)); });
    const P = {};
    let y = 0;   // vertical rows: gap grows with the tallest label of the row above, so edges clear it
    final.forEach((row, ri) => {
      if (ri) y += Math.max(DY, 140 + Math.max(...final[ri - 1].map(id => LH[id] || 0)));
      row.forEach((id, i) => {
        const off = (i - (row.length - 1) / 2);
        P[id] = horizontal ? {x: ri * (DX + 26), y: off * (DY - 10)} : {x: off * DX, y};
      });
    });
    return P;
  }
  function ring(ids, R, cx = 0, cy = 0, start = -Math.PI / 2) {
    const P = {};
    ids.forEach((id, i) => {
      const a = start + (i / ids.length) * Math.PI * 2;
      P[id] = {x: cx + R * Math.cos(a), y: cy + R * Math.sin(a), above: Math.sin(a) < -0.35};
    });
    return P;
  }
  function layout(sc, width) {
    const narrow = width < 560;
    const {nodes, edges} = sc;
    const perRow = Math.max(2, Math.floor((Math.max(width, 320) - 20) / (DX - 18)));
    let P = {};
    const t = sc.template;
    if (t === "hub") {
      const others = nodes.filter(n => n.id !== sc.hub).map(n => n.id);
      const R = Math.max(195, others.length * 34);
      P = ring(others, R);
      for (const id in P) { P[id].x *= narrow ? 1.05 : 1.45; if (P[id].y > 0) P[id].y *= 1.5; }  // wide ellipse, lower spokes longer: edge labels/tokens clear the hub label
      P[sc.hub] = {x: 0, y: 0};
    } else if (t === "circle") {
      const ids = nodes.map(n => n.id);
      if (ids.length <= 2) ids.forEach((id, i) => P[id] = {x: i * DX * 1.4, y: 0});
      else P = ring(ids, Math.max(140, ids.length * 32));
    } else if (t === "grid") {
      const cols = narrow ? Math.min(3, nodes.length) : Math.min(nodes.length, Math.max(3, Math.ceil(Math.sqrt(nodes.length * 1.6))));
      nodes.forEach((n, i) => P[n.id] = {x: (i % cols) * (DX - 22), y: Math.floor(i / cols) * (DY - 14)});
    } else if (t === "two_worlds") {
      const [g0, g1] = sc.groups;
      const part = gid => nodes.filter(n => n.group === gid);
      const sub = ns => { const ids = new Set(ns.map(n => n.id)); return layered(ns, edges.filter(e => ids.has(e.source) && ids.has(e.target)), narrow, narrow ? 3 : 3); };
      const A = sub(part(g0.id)), B = sub(part(g1.id));
      const rest = nodes.filter(n => n.group !== g0.id && n.group !== g1.id);
      const ext = Q => { const v = Object.values(Q); return v.length ? {x0: Math.min(...v.map(p => p.x)), x1: Math.max(...v.map(p => p.x)), y0: Math.min(...v.map(p => p.y)), y1: Math.max(...v.map(p => p.y))} : {x0: 0, x1: 0, y0: 0, y1: 0}; };
      const ea = ext(A), eb = ext(B);
      if (!narrow) {
        const gap = rest.length ? DX * 1.25 : DX * 0.95;
        const shiftA = -ea.x1 - gap / 2, shiftB = -eb.x0 + gap / 2;
        for (const id in A) P[id] = {x: A[id].x + shiftA, y: A[id].y - (ea.y0 + ea.y1) / 2};
        for (const id in B) P[id] = {x: B[id].x + shiftB, y: B[id].y - (eb.y0 + eb.y1) / 2};
        rest.forEach((n, i) => P[n.id] = {x: 0, y: (i - (rest.length - 1) / 2) * DY});
      } else {
        const gap = DY * 1.25;
        for (const id in A) P[id] = {x: A[id].x - (ea.x0 + ea.x1) / 2, y: A[id].y - ea.y1 - gap / 2 - (rest.length ? DY / 2 : 0)};
        for (const id in B) P[id] = {x: B[id].x - (eb.x0 + eb.x1) / 2, y: B[id].y - eb.y0 + gap / 2 + (rest.length ? DY / 2 : 0)};
        rest.forEach((n, i) => P[n.id] = {x: (i - (rest.length - 1) / 2) * DX, y: 0});
      }
    } else {
      const horizontal = t === "pipeline" && !narrow;
      const gIndex = new Map(sc.groups.map((g, i) => [g.id, i]));
      const byId = new Map(nodes.map(n => [n.id, n]));
      P = layered(nodes, edges, horizontal, horizontal ? 4 : perRow,
        sc.groups.length ? id => (gIndex.has(byId.get(id).group) ? gIndex.get(byId.get(id).group) : 99) : null);
    }
    return {P, narrow};
  }

  // ---------------------------------------------------------------- geometry helpers
  function nodeBox(n, p, labelInfo) {
    const w = Math.max(56, labelInfo.w) + 8;
    const top = p.above ? p.y - 30 - labelInfo.h : p.y - 30;
    const bottom = p.above ? p.y + 28 : p.y + 30 + labelInfo.h;
    return {x0: p.x - w / 2, x1: p.x + w / 2, y0: top, y1: bottom};
  }
  function slabExit(px, py, ux, uy, b) {
    // distance along unit ray from (px,py) at which it leaves box b (Infinity if it never enters)
    let lo = -Infinity, hi = Infinity;
    for (const [p, u, a0, a1] of [[px, ux, b.x0, b.x1], [py, uy, b.y0, b.y1]]) {
      if (Math.abs(u) < 1e-9) { if (p < a0 || p > a1) return Infinity; continue; }
      const t1 = (a0 - p) / u, t2 = (a1 - p) / u;
      lo = Math.max(lo, Math.min(t1, t2)); hi = Math.min(hi, Math.max(t1, t2));
    }
    return lo <= hi && hi > 0 ? hi : Infinity;
  }
  function rectExit(cx, cy, tx, ty, b, pad = 4) {
    // point where the ray (cx,cy)->(tx,ty) leaves box b
    const dx = tx - cx, dy = ty - cy;
    let t = Infinity;
    if (dx > 0) t = Math.min(t, (b.x1 + pad - cx) / dx); else if (dx < 0) t = Math.min(t, (b.x0 - pad - cx) / dx);
    if (dy > 0) t = Math.min(t, (b.y1 + pad - cy) / dy); else if (dy < 0) t = Math.min(t, (b.y0 - pad - cy) / dy);
    if (!isFinite(t)) t = 0;
    t = Math.max(0, Math.min(t, 0.45));
    return {x: cx + dx * t, y: cy + dy * t};
  }
  // edges attach to the icon disc, or to the label below/above it if the ray would cross the label
  let NODE_R = 34, LABS = {}, POS = {}, LH = {};
  function nodeExit(id, tx, ty, pad) {
    const p = POS[id], dx = tx - p.x, dy = ty - p.y, L = Math.hypot(dx, dy) || 1, ux = dx / L, uy = dy / L;
    let t = NODE_R + pad;
    const tl = LABS[id] ? slabExit(p.x, p.y, ux, uy, LABS[id]) : Infinity;
    if (tl !== Infinity) t = Math.max(t, tl + pad);   // ray crosses the label: start past it
    t = Math.min(t, L * 0.45);
    return {x: p.x + ux * t, y: p.y + uy * t};
  }
  const qpt = (g, t) => ({x: (1 - t) ** 2 * g.p0.x + 2 * (1 - t) * t * g.c.x + t * t * g.p2.x, y: (1 - t) ** 2 * g.p0.y + 2 * (1 - t) * t * g.c.y + t * t * g.p2.y});
  const qpath = g => `M${g.p0.x.toFixed(1)} ${g.p0.y.toFixed(1)}Q${g.c.x.toFixed(1)} ${g.c.y.toFixed(1)} ${g.p2.x.toFixed(1)} ${g.p2.y.toFixed(1)}`;
  function geom(P, boxes, a, b, bend) {
    const pa = P[a], pb = P[b];
    const s = nodeExit(a, pb.x, pb.y, 3), e = nodeExit(b, pa.x, pa.y, 6);
    const mx = (s.x + e.x) / 2, my = (s.y + e.y) / 2, dx = e.x - s.x, dy = e.y - s.y, L = Math.hypot(dx, dy) || 1;
    return {p0: s, c: {x: mx - dy / L * bend, y: my + dx / L * bend}, p2: e};
  }

  // ---------------------------------------------------------------- DOM helpers
  function E(tag, attrs, parent) {
    const el = document.createElementNS(NS, tag);
    for (const k in attrs || {}) if (attrs[k] != null) el.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(el);
    return el;
  }
  function textLines(parent, lines, x, y, lh, cls, full) {
    const t = E("text", {x, y, "text-anchor": "middle", class: cls}, parent);
    lines.forEach((l, i) => { const ts = E("tspan", {x, dy: i ? lh : 0}, t); ts.textContent = l; });
    if (full) { const ti = E("title", {}, t); ti.textContent = full; }
    return t;
  }
  const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

  // ---------------------------------------------------------------- renderer + player
  function render(container, rawScene, opts = {}) {
    ensureCss();
    const sc = normalize(rawScene);
    const root = document.createElement("div");
    root.className = "sc-root"; root.tabIndex = 0;
    root.setAttribute("role", "figure");
    root.setAttribute("aria-label", sc.title || "diagram");
    container.innerHTML = ""; container.appendChild(root);
    const hasSteps = sc.steps.length > 0 && !opts.static;
    const knowNodes = sc.nodes.filter(n => sc.steps.some(s => s.actions.some(a => a.type === "know" && a.target === n.id)));
    root.innerHTML = `${sc.title && opts.showTitle !== false ? `<div class="sc-title">${esc(sc.title)}</div>` : ""}
      <div class="sc-body"><div class="sc-stage"></div>${hasSteps && knowNodes.length ? `<aside class="sc-know" aria-live="polite"></aside>` : ""}</div>
      ${hasSteps ? `<div class="sc-caption" aria-live="polite"></div>
      <div class="sc-ctrl"><button data-a="prev" aria-label="Previous step">◀</button><button data-a="play" aria-label="Play">▶ Play</button>
      <button data-a="next" aria-label="Next step">▶|</button><button data-a="slow" aria-pressed="false" title="Slow motion">Slow</button>
      <span class="sc-count"></span><span class="sc-dots">${sc.steps.map((_, i) => `<i data-k="${i + 1}" title="Step ${i + 1}"></i>`).join("")}</span></div>` : ""}`;
    const stage = root.querySelector(".sc-stage"), know = root.querySelector(".sc-know");
    let svg, layers = {}, nodeEls = {}, edgeEls = {}, geoms = {}, boxes = {}, P = {}, lastW = 0, lastNarrow = null;
    let k = 0, playing = false, slow = false, timer = null, raf = null, destroyed = false;

    function build() {
      const width = stage.clientWidth || container.clientWidth || 640;
      const info = {};
      LH = {};
      for (const n of sc.nodes) {
        const lab = wrap(n.label, 140, 13, 600, 2), sub = wrap(n.sublabel, 150, 11, 400, 2);
        const w = Math.max(...lab.lines.map(l => tw(l, 13, 600)), ...sub.lines.map(l => tw(l, 11)), 0);
        info[n.id] = {lab, sub, w, h: (lab.lines.length ? 6 + lab.lines.length * 15 : 0) + (sub.lines.length ? 2 + sub.lines.length * 13 : 0)};
        LH[n.id] = info[n.id].h;
      }
      const L = layout(sc, width);
      P = L.P; lastW = width; lastNarrow = L.narrow;
      stage.innerHTML = "";
      svg = E("svg", {xmlns: NS}, stage);
      layers = {groups: E("g", {}, svg), edges: E("g", {}, svg), elabels: E("g", {}, svg), nodes: E("g", {}, svg), tokens: E("g", {}, svg)};
      nodeEls = {}; edgeEls = {}; geoms = {}; boxes = {};
      // node label metrics + boxes
      LABS = {}; POS = P; NODE_R = opts.nodeRadius || 34;
      for (const n of sc.nodes) {
        const p = P[n.id] || (P[n.id] = {x: 0, y: 0});
        boxes[n.id] = nodeBox(n, p, info[n.id]);
        const iw = info[n.id].w / 2 + 4, ih = info[n.id].h;
        LABS[n.id] = ih ? (p.above ? {x0: p.x - iw, x1: p.x + iw, y0: p.y - 30 - ih, y1: p.y - 30} : {x0: p.x - iw, x1: p.x + iw, y0: p.y + 30, y1: p.y + 30 + ih}) : null;
      }
      // edges (bend when a reverse/parallel edge exists)
      const pairCount = {};
      for (const e of sc.edges) {
        const key = [e.source, e.target].sort().join("|");
        const i = pairCount[key] = (pairCount[key] || 0) + 1;
        const twins = sc.edges.filter(x => [x.source, x.target].sort().join("|") === key).length;
        const bend = twins > 1 ? (i % 2 ? 1 : -1) * 22 * Math.ceil(i / 2) * (e.source < e.target ? 1 : -1) : 0;
        const g = geoms[e.id] = geom(P, boxes, e.source, e.target, bend);
        const grp = E("g", {class: "sc-edge", "data-id": e.id}, layers.edges);
        E("path", {d: qpath(g), class: "sc-eline", "stroke-dasharray": e.style === "dashed" ? "6 6" : null}, grp);
        if (e.directed) {
          const tx = g.p2.x - g.c.x, ty = g.p2.y - g.c.y, tl = Math.hypot(tx, ty) || 1, ux = tx / tl, uy = ty / tl;
          const a = g.p2, s = 9;
          E("path", {class: "sc-earrow", d: `M${a.x} ${a.y}L${a.x - ux * s - uy * s * 0.55} ${a.y - uy * s + ux * s * 0.55}L${a.x - ux * s + uy * s * 0.55} ${a.y - uy * s - ux * s * 0.55}Z`}, grp);
        }
        let lbl = null;
        if (e.label) {
          const m = qpt(g, 0.5), txt = wrap(e.label, 120, 10.5, 400, 1).lines[0] || "", w = tw(txt, 10.5) + 12;
          lbl = E("g", {class: "sc-elbl sc-edge", "data-id": e.id}, layers.elabels);
          E("rect", {x: m.x - w / 2, y: m.y - 9, width: w, height: 18, rx: 9}, lbl);
          const t = E("text", {x: m.x, y: m.y + 3.6, "text-anchor": "middle"}, lbl); t.textContent = txt;
          if (txt !== e.label) { const ti = E("title", {}, t); ti.textContent = e.label; }
        }
        edgeEls[e.id] = {grp, lbl};
      }
      // nodes
      for (const n of sc.nodes) {
        const p = P[n.id], inf = info[n.id];
        const g = E("g", {class: "sc-node", "data-id": n.id, style: `--c:${colorVar(n.color)}`}, layers.nodes);
        if (opts.nodeRenderer) opts.nodeRenderer(g, n, p, E);
        else {
          E("circle", {class: "sc-ring", cx: p.x, cy: p.y, r: 37, stroke: colorVar(n.color)}, g);
          E("circle", {class: "sc-frame", cx: p.x, cy: p.y, r: 31, stroke: colorVar(n.color), fill: "var(--sc-surface)"}, g);
          const ic = E("g", {class: "sc-i sc-ico", transform: `translate(${p.x - 24} ${p.y - 24}) scale(.75)`}, g);
          ic.innerHTML = iconMarkup(n.asset);
        }
        const ly = p.above ? p.y - 30 - inf.h + 13 : p.y + 30 + 14;
        if (inf.lab.lines.length) textLines(g, inf.lab.lines, p.x, ly, 15, "sc-lbl", inf.lab.cut ? n.label : null);
        const sy = ly + inf.lab.lines.length * 15 + 1;
        const sub = textLines(g, inf.sub.lines, p.x, sy, 13, "sc-sub", inf.sub.cut ? n.sublabel : null);
        nodeEls[n.id] = {g, sub, subY: sy, x: p.x};
        if (opts.onNodeClick) {
          g.classList.add("sc-topic"); g.setAttribute("tabindex", "0"); g.setAttribute("role", "button");
          g.setAttribute("aria-label", n.label);
          g.addEventListener("click", () => opts.onNodeClick(n.id));
          g.addEventListener("keydown", ev => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); opts.onNodeClick(n.id); } });
        }
      }
      // groups
      for (const gr of sc.groups) {
        const mem = sc.nodes.filter(n => n.group === gr.id);
        if (!mem.length) continue;
        const b = {x0: Math.min(...mem.map(n => boxes[n.id].x0)) - 14, x1: Math.max(...mem.map(n => boxes[n.id].x1)) + 14,
          y0: Math.min(...mem.map(n => boxes[n.id].y0)) - 30, y1: Math.max(...mem.map(n => boxes[n.id].y1)) + 12};
        const g = E("g", {class: "sc-group", "data-id": gr.id}, layers.groups);
        E("rect", {class: "sc-gbox", x: b.x0, y: b.y0, width: b.x1 - b.x0, height: b.y1 - b.y0, rx: 14}, g);
        const t = E("text", {class: "sc-glbl", x: b.x0 + 12, y: b.y0 + 18}, g); t.textContent = gr.label;
        boxes["_g" + gr.id] = b;
      }
      // viewBox from everything drawn
      const all = Object.values(boxes);
      for (const id in geoms) { const m = qpt(geoms[id], 0.5); all.push({x0: m.x - 70, x1: m.x + 70, y0: m.y - 12, y1: m.y + 12}); }
      const x0 = Math.min(...all.map(b => b.x0)) - 18, x1 = Math.max(...all.map(b => b.x1)) + 18;
      const y0 = Math.min(...all.map(b => b.y0)) - 16, y1 = Math.max(...all.map(b => b.y1)) + 16;
      const vw = x1 - x0, vh = y1 - y0;
      svg.setAttribute("viewBox", `${x0.toFixed(0)} ${y0.toFixed(0)} ${vw.toFixed(0)} ${vh.toFixed(0)}`);
      svg.setAttribute("width", vw.toFixed(0)); svg.setAttribute("height", vh.toFixed(0));
      svg.style.maxWidth = (vw * (opts.maxScale || 1.15)).toFixed(0) + "px";
      svg.style.margin = "0 auto";
      if (opts.maxHeight) svg.style.maxHeight = opts.maxHeight + "px";
      svg.setAttribute("role", "img");
      svg.setAttribute("aria-label", (sc.title ? sc.title + ": " : "") + sc.nodes.map(n => n.label).join(", "));
    }

    function sendGeom(a) {
      const e = sc.edges.find(x => x.source === a.source && x.target === a.target);
      if (e) return geoms[e.id];
      const r = sc.edges.find(x => x.source === a.target && x.target === a.source);
      if (r) { const g = geoms[r.id]; return {p0: g.p2, c: g.c, p2: g.p0}; }
      return geom(P, boxes, a.source, a.target, 0);
    }
    function token(a) {
      const g = E("g", {style: `--c:${colorVar(a.color || (sc.nodes.find(n => n.id === a.source) || {}).color)}`}, layers.tokens);
      const label = (a.token_label || "").slice(0, 14);
      const w = label ? tw(label, 11.5, 650) + 16 : 0;
      if (label) E("rect", {class: "sc-tok-pill", x: 6, y: -10, width: w + 10, height: 20, rx: 10, stroke: "var(--c)"}, g);
      E("circle", {class: "sc-tok-chip", r: 14, stroke: "var(--c)"}, g);
      const ic = E("g", {class: "sc-i", transform: "translate(-10 -10) scale(.3125)"}, g);
      ic.innerHTML = iconMarkup(a.token_asset && a.token_asset !== "note" ? a.token_asset : "envelope");
      if (label) { const t = E("text", {class: "sc-tok-txt", x: 21, y: 4}, g); t.textContent = label; }
      return g;
    }
    function stateAt(kk) {
      const hidden = new Set(sc.initially_hidden), subs = {}, knows = {};
      sc.nodes.forEach(n => { subs[n.id] = n.sublabel; knows[n.id] = []; });
      for (let i = 0; i < kk; i++) for (const a of sc.steps[i].actions) {
        if (a.type === "reveal") hidden.delete(a.target);
        else if (a.type === "hide") hidden.add(a.target);
        else if (a.type === "label") subs[a.target] = a.text;
        else if (a.type === "know" && a.text) knows[a.target].push({text: a.text, step: i + 1});
      }
      return {hidden, subs, knows};
    }
    function apply(kk, animate) {
      cancelAnimationFrame(raf);
      k = Math.max(0, Math.min(kk, sc.steps.length));
      const st = stateAt(k), cur = k ? sc.steps[k - 1].actions : [];
      const hiddenNode = id => st.hidden.has(id);
      for (const n of sc.nodes) {
        const el = nodeEls[n.id];
        el.g.classList.toggle("sc-gone", hiddenNode(n.id));
        const hl = cur.find(a => (a.type === "highlight" || a.type === "pulse") && a.target === n.id);
        el.g.classList.toggle("sc-hl", !!hl);
        el.g.classList.remove("sc-pulse");
        if (cur.some(a => a.type === "pulse" && a.target === n.id)) { void el.g.getBBox; requestAnimationFrame(() => el.g.classList.add("sc-pulse")); }
        const ring = el.g.querySelector(".sc-ring");
        if (ring) ring.setAttribute("stroke", colorVar(hl && hl.color !== "gray" ? hl.color : n.color));
        // sublabel (re-wrap if changed by a "label" action)
        const changed = st.subs[n.id] !== n.sublabel;
        const w = wrap(st.subs[n.id], 150, 11, changed ? 600 : 400, 2);
        el.sub.innerHTML = "";
        w.lines.forEach((l, i) => { const ts = E("tspan", {x: el.x, dy: i ? 13 : 0}, el.sub); ts.textContent = l; });
        el.sub.classList.toggle("sc-changed", changed);
      }
      for (const e of sc.edges) {
        const gone = st.hidden.has(e.id) || hiddenNode(e.source) || hiddenNode(e.target);
        edgeEls[e.id].grp.classList.toggle("sc-gone", gone);
        if (edgeEls[e.id].lbl) edgeEls[e.id].lbl.classList.toggle("sc-gone", gone);
      }
      // tokens for this step's sends: animate on forward steps, else park near the target
      layers.tokens.innerHTML = "";
      const sends = cur.filter(a => a.type === "send" && !hiddenNode(a.source));
      const toks = sends.map(a => ({g: token(a), geo: sendGeom(a)}));
      // a token rides on its edge: fade that edge's label so they don't overlap
      for (const e of sc.edges) edgeEls[e.id]?.lbl?.classList.toggle("sc-under", sends.some(a =>
        (a.source === e.source && a.target === e.target) || (a.source === e.target && a.target === e.source)));
      const park = 0.62;  // stop short of the target so tokens never cover its label
      const place = t => toks.forEach(({g, geo}) => { const p = qpt(geo, t); g.setAttribute("transform", `translate(${p.x.toFixed(1)} ${p.y.toFixed(1)})`); });
      if (animate && toks.length && !reduced()) {
        const dur = (slow ? 2600 : 1200), t0 = performance.now();
        const tick = now => {
          const u = Math.min(1, (now - t0) / dur), e = u < .5 ? 2 * u * u : 1 - (-2 * u + 2) ** 2 / 2;
          place(e * park);
          if (u < 1) raf = requestAnimationFrame(tick);
        };
        place(0); raf = requestAnimationFrame(tick);
      } else place(park);
      // caption, counter, dots, buttons
      if (hasSteps) {
        const cap = root.querySelector(".sc-caption");
        cap.innerHTML = k ? `<b>Step ${k}</b><span>${esc(sc.steps[k - 1].caption)}</span>`
          : `<b>Start</b><span>${esc(opts.startCaption || "Press ▶ Play (or →) to follow what happens, step by step.")}</span>`;
        root.querySelector(".sc-count").textContent = `${k}/${sc.steps.length}`;
        root.querySelectorAll(".sc-dots i").forEach((d, i) => d.classList.toggle("on", i < k));
        root.querySelector('[data-a="prev"]').disabled = k === 0;
        root.querySelector('[data-a="next"]').disabled = k === sc.steps.length;
        root.querySelector('[data-a="play"]').textContent = playing ? "❚❚ Pause" : (k === sc.steps.length ? "↺ Replay" : "▶ Play");
      }
      if (know) {
        know.innerHTML = `<h4>What each party knows</h4>` + knowNodes.map(n => {
          const facts = st.knows[n.id];
          return `<div class="sc-kp${st.hidden.has(n.id) ? " sc-gone" : ""}"><div class="sc-kp-h">${icon(n.asset, n.color)}<span>${esc(n.label)}</span></div>
            ${facts.length ? `<ul>${facts.map(f => `<li class="${f.step === k ? "sc-new" : ""}">${esc(f.text)}</li>`).join("")}</ul>` : `<div class="sc-none">nothing yet</div>`}</div>`;
        }).join("");
      }
    }
    function dwell() {
      const cap = k ? sc.steps[k - 1].caption : "";
      const anim = k && sc.steps[k - 1].actions.some(a => a.type === "send") && !reduced() ? (slow ? 2600 : 1200) : 0;
      return anim + Math.max(1700, cap.length * 42) * (slow ? 1.6 : 1);
    }
    function loop() {
      clearTimeout(timer);
      if (!playing) return;
      if (k >= sc.steps.length) { playing = false; apply(k, false); return; }
      apply(k + 1, true);
      timer = setTimeout(loop, dwell());
    }
    const ctl = {
      play() { if (!hasSteps) return; if (k >= sc.steps.length) apply(0, false); playing = true; loop(); },
      pause() { playing = false; clearTimeout(timer); apply(k, false); },
      next() { ctl.pauseQuiet(); if (k < sc.steps.length) apply(k + 1, true); },
      prev() { ctl.pauseQuiet(); apply(k - 1, false); },
      goto(n) { ctl.pauseQuiet(); apply(n, false); },
      pauseQuiet() { playing = false; clearTimeout(timer); },
      destroy() { destroyed = true; clearTimeout(timer); cancelAnimationFrame(raf); ro && ro.disconnect(); root.remove(); },
      get step() { return k; }, get steps() { return sc.steps.length; }, root,
    };
    if (hasSteps) {
      root.querySelector(".sc-ctrl").addEventListener("click", ev => {
        const b = ev.target.closest("button"), d = ev.target.closest(".sc-dots i");
        if (d) return ctl.goto(+d.dataset.k);
        if (!b) return;
        const a = b.dataset.a;
        if (a === "play") playing ? ctl.pause() : ctl.play();
        else if (a === "slow") { slow = !slow; b.setAttribute("aria-pressed", slow); }
        else ctl[a]();
      });
      root.addEventListener("keydown", ev => {
        if (ev.target !== root) return;
        if (ev.key === "ArrowRight") { ev.preventDefault(); ctl.next(); }
        else if (ev.key === "ArrowLeft") { ev.preventDefault(); ctl.prev(); }
        else if (ev.key === " ") { ev.preventDefault(); playing ? ctl.pause() : ctl.play(); }
      });
    }
    build(); apply(opts.step || 0, false);
    // re-layout when the width changes enough to matter (narrow <-> wide)
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(() => {
      if (destroyed) return;
      const w = stage.clientWidth;
      if (!w || Math.abs(w - lastW) < 40) return;
      if ((w < 560) !== lastNarrow || sc.template === "layers" || sc.template === "grid") { build(); apply(k, false); }
      lastW = w;
    }) : null;
    ro && ro.observe(stage);
    if (opts.autoplay && hasSteps) ctl.play();
    return ctl;
  }

  // ---------------------------------------------------------------- learning-path map
  const GROUP_ORDER = ["blue", "orange", "aqua", "magenta", "green", "violet", "yellow"];
  function topicMap(container, subskills, levels, focusId, onClick, opts = {}) {
    const groups = [...new Set(subskills.map(s => s.group || ""))];
    const ids = new Set(subskills.map(s => s.id));
    const scene = {
      title: opts.title || "", template: "layers",
      nodes: subskills.map(s => ({id: s.id, asset: "circle", label: s.name, sublabel: opts.sublabel ? opts.sublabel(s) : (s.group || ""),
        color: GROUP_ORDER[groups.indexOf(s.group || "") % GROUP_ORDER.length], group: "", kind: "topic",
        level: levels[s.id] || 0, focus: s.id === focusId})),
      edges: subskills.flatMap(s => (s.prerequisites || []).filter(p => ids.has(p)).map(p => ({id: p + ">" + s.id, source: p, target: s.id, label: "", style: "solid", directed: true}))),
      groups: [], steps: [],
    };
    return render(container, scene, {
      static: true, showTitle: !!opts.title, maxScale: 1, nodeRadius: 24,
      onNodeClick: onClick || null,
      nodeRenderer(g, n, p, E) {
        const r = 22, C = 2 * Math.PI * r, lv = Math.max(0, Math.min(5, n.level || 0));
        if (n.focus) E("circle", {class: "sc-focus-halo", cx: p.x, cy: p.y, r: r + 9}, g);
        E("circle", {class: "sc-tbg", cx: p.x, cy: p.y, r}, g);
        if (lv) E("circle", {cx: p.x, cy: p.y, r, fill: "none", stroke: "var(--c)", "stroke-width": 5, "stroke-linecap": "round",
          "stroke-dasharray": `${(C * lv / 5).toFixed(1)} ${C.toFixed(1)}`, transform: `rotate(-90 ${p.x} ${p.y})`}, g);
        const t = E("text", {class: "sc-tlv", x: p.x, y: p.y + 5, "text-anchor": "middle"}, g); t.textContent = lv;
        const ti = E("title", {}, g); ti.textContent = `${n.label}: level ${lv}/5`;
      },
    });
  }

  window.Scenes = {render, icon, topicMap, ASSETS, COLORS, normalize};
})();
