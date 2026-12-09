namespace VisionIQ.Api.Features.RunPage;

/// <summary>
/// The run page itself: one self-contained document (its style and script are inline and carry the response's
/// nonce; nothing is loaded from anywhere else). The script reads <c>./progress</c> and writes every value it
/// shows with <c>textContent</c>, so nothing that comes from a run is ever treated as markup.
/// </summary>
public static class RunPageHtml
{
    public static string Render(string nonce)
    {
        ArgumentException.ThrowIfNullOrEmpty(nonce);
        return Template.Replace("__NONCE__", nonce, StringComparison.Ordinal);
    }

    private const string Template = """
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>VisionIQ run</title>
<style nonce="__NONCE__">
:root{--bg:#f6f7f9;--card:#fff;--ink:#16202b;--soft:#5b6b7b;--line:#dfe4ea;--blue:#1f6feb;--green:#1a7f4b;--red:#c0352b;--amber:#b7791f;--glow:rgba(31,111,235,.18);--okbg:rgba(26,127,75,.12);--warnbg:rgba(183,121,31,.14);--badbg:rgba(192,53,43,.1);--code:#eef1f5}
@media (prefers-color-scheme:dark){:root{--bg:#0e141b;--card:#161f29;--ink:#e6edf3;--soft:#93a1b0;--line:#283544;--blue:#58a6ff;--green:#3fb950;--red:#f47067;--amber:#d29922;--glow:rgba(88,166,255,.22);--okbg:rgba(63,185,80,.16);--warnbg:rgba(210,153,34,.18);--badbg:rgba(244,112,103,.14);--code:#0f1720}}
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:1400px;margin:0 auto;padding:20px 16px 48px}
a{color:var(--blue)}
code,pre{font-family:ui-monospace,"Cascadia Code",Consolas,monospace}
code{font-size:12.5px;background:var(--code);padding:1px 5px;border-radius:4px;overflow-wrap:anywhere}
header{display:flex;flex-wrap:wrap;gap:4px 14px;align-items:baseline;margin-bottom:12px}
h1{font-size:20px;margin:0}
header .title{flex-basis:100%;margin:2px 0 0;font-size:16px;font-weight:600;overflow-wrap:anywhere}
h2{font-size:13px;letter-spacing:.06em;text-transform:uppercase;color:var(--soft);margin:0 0 10px}
h2 .n{text-transform:none;letter-spacing:0;font-weight:400}
.sub{color:var(--soft)}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;min-width:0}
.banner{display:none;margin-bottom:12px;padding:8px 12px;border-radius:8px;border:1px solid var(--amber);color:var(--amber);background:var(--card);font-weight:600}
.banner.on{display:block}
.verdict{margin-bottom:14px;padding:14px 16px;border-radius:12px;border:1px solid var(--line);border-left:8px solid var(--soft);background:var(--card)}
.verdict .vrow{display:flex;flex-wrap:wrap;align-items:center;gap:10px 14px}
.verdict .tag{padding:2px 10px;border-radius:999px;background:var(--soft);color:var(--card);font-size:11px;font-weight:700;letter-spacing:.08em;text-transform:uppercase}
.verdict .what{font-size:19px;font-weight:700;overflow-wrap:anywhere;min-width:0}
.verdict p{margin:6px 0 0;font-size:14px;overflow-wrap:anywhere}
.verdict .next{font-weight:600}
.verdict .dot{width:12px;height:12px;margin:0;border-radius:50%;background:var(--blue);animation:blink 1.4s ease-in-out infinite}
.verdict.live{border-left-color:var(--blue);background:linear-gradient(var(--glow),var(--glow)),var(--card)}
.verdict.live .tag{background:var(--blue)}.verdict.live .what{color:var(--blue)}
.verdict.ok{border-left-color:var(--green);background:linear-gradient(var(--okbg),var(--okbg)),var(--card)}
.verdict.ok .tag{background:var(--green)}.verdict.ok .what{color:var(--green)}
.verdict.warn{border-left-color:var(--amber);background:linear-gradient(var(--warnbg),var(--warnbg)),var(--card)}
.verdict.warn .tag{background:var(--amber)}.verdict.warn .what{color:var(--amber)}
.verdict.bad{border-left-color:var(--red);background:linear-gradient(var(--badbg),var(--badbg)),var(--card)}
.verdict.bad .tag{background:var(--red)}.verdict.bad .what{color:var(--red)}
.btn{display:inline-block;margin-top:10px;padding:7px 14px;border-radius:8px;background:var(--blue);color:#fff;font-weight:700;text-decoration:none}
.git{display:flex;flex-wrap:wrap;gap:4px 16px;margin-top:10px;font-size:13px;color:var(--soft)}
@keyframes blink{50%{opacity:.25}}
@keyframes pulse{50%{box-shadow:0 0 0 8px var(--glow)}}
.top{display:grid;gap:16px;margin-bottom:14px}
.phases{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:6px}
.phase{padding-top:8px;border-top:6px solid var(--line);border-radius:3px;font-size:12px;color:var(--soft);text-align:center;transition:border-color .4s,color .4s}
.phase b{display:block;font-size:13px;color:var(--ink);font-variant-numeric:tabular-nums}
.phase.done{border-color:var(--green);color:var(--ink)}
.phase.active{border-color:var(--blue);color:var(--blue);font-weight:700}
.phase.active b{color:var(--blue)}
.phase.skipped{opacity:.45}
.stats{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:8px;text-align:center}
.stat b{display:block;font-size:20px;font-variant-numeric:tabular-nums;white-space:nowrap}
.stat span{display:block;font-size:10px;color:var(--soft);text-transform:uppercase;letter-spacing:.05em}
.stat small{display:block;margin-top:2px;font-size:12px;color:var(--soft)}
.cols{display:grid;grid-template-columns:minmax(0,1fr) minmax(300px,400px);gap:14px;align-items:start}
.main{display:grid;gap:14px;min-width:0}
.steps{position:sticky;top:12px;display:flex;flex-direction:column;max-height:calc(100vh - 24px)}
.steps ol{flex:1;min-height:0;overflow-y:auto;padding-right:6px}
.found dl{margin:0;display:grid;grid-template-columns:80px minmax(0,1fr);gap:12px 14px}
.found dt{font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:var(--soft);padding-top:2px}
.found dt.c{color:var(--red)}.found dt.f{color:var(--green)}
.found dd{margin:0;overflow-wrap:anywhere;white-space:pre-line}
.mtiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}
.mtile{padding:12px;border-radius:8px;background:var(--code)}
.mtile b{display:block;font-size:22px;margin:2px 0}
.mtile span{display:block;font-size:12px;color:var(--soft)}
.mtile.ok{background:var(--okbg)}.mtile.ok b,.mtile.ok span{color:var(--green)}
.checks ul{margin:0;padding:0;list-style:none;display:grid;gap:8px}
.checks h3{margin:14px 0 8px;font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:var(--soft)}
.checks h3:first-of-type{margin-top:4px}
.checks li{padding:8px 10px;border-left:3px solid var(--line);border-radius:6px;background:var(--code);font-size:14px;overflow-wrap:anywhere}
.checks li b{display:block;font-size:12px;color:var(--soft);margin-bottom:2px}
.checks .must li{border-left-color:var(--amber);background:var(--warnbg)}
.checks .risk li{border-left-color:var(--red);background:var(--badbg)}
.checks .advice li{border-left-color:var(--blue)}
.flowcard{overflow-x:auto;padding:10px}
.flow{display:block;width:100%;min-width:760px;height:auto}
.flow text{text-anchor:middle;font-family:inherit}
.node rect{fill:var(--card);stroke:var(--line);stroke-width:1.5;transition:stroke .4s}
.node .halo{fill:var(--blue);stroke:none;opacity:0}
.node .nt{font-size:14px;font-weight:700;fill:var(--ink)}
.node .ns{font-size:11px;fill:var(--soft)}
.node.seen rect{stroke:var(--green)}
.node.seen .ns{fill:var(--green)}
.node.off{opacity:.55}.node.off rect{stroke-dasharray:4 4}
.node.active rect{stroke:var(--blue);stroke-width:2.5}
.node.active .halo{animation:halo 1.4s ease-in-out infinite}
.node.active .ns{fill:var(--blue);font-weight:700}
@keyframes halo{0%,100%{opacity:.08}50%{opacity:.28}}
.edge path{fill:none;stroke:var(--line);stroke-width:2;transition:stroke .4s}
.edge.seen path{stroke:var(--green)}
.edge.active path{stroke:var(--blue);stroke-width:2.5;stroke-dasharray:6 6;animation:dash .6s linear infinite}
@keyframes dash{to{stroke-dashoffset:-12}}
.edge .runner{display:none;fill:var(--blue)}
.edge.active .runner{display:inline}
.tiles{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:22px}
.tile{position:relative;border:1px solid var(--line);border-top:5px solid var(--line);border-radius:10px;padding:12px 14px;min-height:112px;background:var(--bg);min-width:0}
.tile:not(:last-child)::after{content:"\2192";position:absolute;right:-19px;top:40%;color:var(--soft);font-size:16px}
.tile .n{font-size:11px;color:var(--soft);text-transform:uppercase;letter-spacing:.05em}
.tile .big{font-size:22px;font-weight:800;margin:2px 0 4px;color:var(--soft)}
.tile .big::first-letter{text-transform:uppercase}
.tile .what{font-weight:600}
.tile .more{color:var(--soft);font-size:13px;overflow-wrap:anywhere;white-space:pre-line}
.tile.red{border-top-color:var(--red)}.tile.red .big{color:var(--red)}
.tile.green{border-top-color:var(--green)}.tile.green .big{color:var(--green)}
.tile.amber{border-top-color:var(--amber)}.tile.amber .big{color:var(--amber)}
.tile.wait{border-top-color:var(--blue)}.tile.wait .big{color:var(--blue);animation:blink 1.4s ease-in-out infinite}
.tile.flip{animation:flip .6s ease-out}
@keyframes flip{0%{transform:perspective(600px) rotateX(88deg);opacity:.2}100%{transform:none;opacity:1}}
pre{margin:12px 0 0;padding:10px 12px;border-radius:8px;background:var(--code);border-left:4px solid var(--red);font-size:12.5px;white-space:pre-wrap;overflow-wrap:anywhere;max-height:180px;overflow:auto}
.note{color:var(--soft)}
ol{list-style:none;margin:0;padding:0}
.row{display:grid;grid-template-columns:62px 12px minmax(0,1fr);gap:8px;padding:7px 0;border-top:1px solid var(--line)}
.row:first-child{border-top:0}
.time{color:var(--soft);font-variant-numeric:tabular-nums;font-size:12.5px;padding-top:1px}
.dot{width:10px;height:10px;border-radius:50%;margin-top:6px;background:var(--green)}
.row.started .dot{background:var(--blue);animation:pulse 1.4s ease-in-out infinite}
.row.failed .dot{background:var(--red)}
.row .what{font-weight:600;font-size:14px}
.row.minor .what{font-weight:400}
.chip{display:inline-block;margin-left:6px;white-space:nowrap;padding:0 7px;border-radius:999px;border:1px solid var(--line);color:var(--soft);font-size:10.5px;font-weight:400;vertical-align:1px}
.more{color:var(--soft);font-size:12.5px;overflow-wrap:anywhere}
.more summary{cursor:pointer;color:var(--blue)}
.group{display:flex;justify-content:space-between;gap:8px;margin:14px 0 2px;font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:var(--soft)}
.group .day{letter-spacing:0;text-transform:none}
.group:first-child{margin-top:0}
footer{margin-top:16px;color:var(--soft);font-size:12px}
@media (prefers-reduced-motion:reduce){.verdict .dot,.node.active .halo,.edge.active path,.tile.wait .big,.tile.flip{animation:none}.edge.active .runner{display:none}.node.active .halo{opacity:.2}}
@media (max-width:1100px){.cols{grid-template-columns:1fr}.steps{position:static;max-height:none}.steps ol{overflow:visible}}
@media (max-width:860px){.verdict .what{font-size:16px}.stats{grid-template-columns:repeat(3,minmax(0,1fr));row-gap:12px}.stat b{font-size:17px}.phases{grid-template-columns:repeat(3,minmax(0,1fr));row-gap:10px}.tiles{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.tile::after{display:none}.found dl{grid-template-columns:1fr;gap:2px}.found dd{margin-bottom:8px}}
</style>
</head>
<body>
<main>
  <header>
    <h1>VisionIQ</h1>
    <span class="sub" id="ticket">Loading the run</span>
    <p class="title" id="title" hidden></p>
  </header>
  <div class="verdict" id="verdict" role="status">
    <div class="vrow"><span class="dot" id="vdot" hidden></span><span class="tag" id="vtag">Status</span><span class="what" id="vwhat">Loading</span></div>
    <p id="vwhy" hidden></p>
    <p class="next" id="vnext" hidden></p>
    <a class="btn" id="openpr" hidden rel="noopener noreferrer" target="_blank"></a>
    <div class="git" id="git" hidden></div>
  </div>
  <div class="banner" id="banner"></div>
  <section class="card top">
    <div class="phases" id="phases"></div>
    <div class="stats">
      <div class="stat"><b id="s-elapsed">-</b><span>elapsed</span></div>
      <div class="stat"><b id="s-calls">-</b><span>AI calls</span></div>
      <div class="stat"><b id="s-tokens">-</b><span>tokens</span><small id="s-cached" hidden></small></div>
      <div class="stat"><b id="s-runs">-</b><span>test runs</span></div>
      <div class="stat"><b id="s-files">-</b><span>files changed</span></div>
    </div>
  </section>
  <div class="cols">
  <div class="main">
    <section class="card found" id="found" hidden><h2>The defect and the fix</h2><dl id="foundlist"></dl><p class="note" id="foundnote" hidden></p></section>
    <section class="card proof">
      <h2>The proof</h2>
      <div class="note" id="proofnote" hidden></div>
      <div class="tiles" id="proof"></div>
      <pre id="failure" hidden></pre>
    </section>
    <section class="card checks" id="checks" hidden><h2 id="checkshead">Before you merge</h2><div id="checklist"></div></section>
    <section class="card manual" id="manual" hidden><h2>VisionIQ vs manual</h2><div class="mtiles" id="manuallist"></div></section>
    <section class="card flowcard">
      <svg class="flow" viewBox="0 0 1070 320" role="img" aria-label="Which part of VisionIQ is working">
        <g class="edge" id="e-api"><path d="M170,127 H215"/><circle class="runner" r="5"><animateMotion dur="1.3s" repeatCount="indefinite" path="M170,127 H215"/></circle></g>
        <g class="edge" id="e-pubsub"><path d="M375,127 H420"/><circle class="runner" r="5"><animateMotion dur="1.3s" repeatCount="indefinite" path="M375,127 H420"/></circle></g>
        <g class="edge" id="e-intelligence"><path d="M580,127 H625"/><circle class="runner" r="5"><animateMotion dur="1.3s" repeatCount="indefinite" path="M580,127 H625"/></circle></g>
        <g class="edge" id="e-database"><path d="M785,127 C845,127 840,37 900,37"/><circle class="runner" r="5"><animateMotion dur="1.3s" repeatCount="indefinite" path="M785,127 C845,127 840,37 900,37"/></circle></g>
        <g class="edge" id="e-model"><path d="M785,127 C845,127 840,119 900,119"/><circle class="runner" r="5"><animateMotion dur="1.3s" repeatCount="indefinite" path="M785,127 C845,127 840,119 900,119"/></circle></g>
        <g class="edge" id="e-sandbox"><path d="M785,127 C845,127 840,201 900,201"/><circle class="runner" r="5"><animateMotion dur="1.3s" repeatCount="indefinite" path="M785,127 C845,127 840,201 900,201"/></circle></g>
        <g class="edge" id="e-developer_machine"><path d="M785,127 C845,127 840,283 900,283"/><circle class="runner" r="5"><animateMotion dur="1.3s" repeatCount="indefinite" path="M785,127 C845,127 840,283 900,283"/></circle></g>
        <g class="edge" id="e-pr"><path d="M295,154 V240"/><circle class="runner" r="5"><animateMotion dur="1.3s" repeatCount="indefinite" path="M295,154 V240"/></circle></g>
        <g class="node" id="n-ticket" transform="translate(10,100)"><rect class="halo" x="-7" y="-7" width="174" height="68" rx="15"/><rect width="160" height="54" rx="10"/><text class="nt" x="80" y="23">Ticket</text><text class="ns" x="80" y="41">Azure DevOps</text></g>
        <g class="node" id="n-api" transform="translate(215,100)"><rect class="halo" x="-7" y="-7" width="174" height="68" rx="15"/><rect width="160" height="54" rx="10"/><text class="nt" x="80" y="23">VisionIQ service</text><text class="ns" x="80" y="41"></text></g>
        <g class="node" id="n-pubsub" transform="translate(420,100)"><rect class="halo" x="-7" y="-7" width="174" height="68" rx="15"/><rect width="160" height="54" rx="10"/><text class="nt" x="80" y="23">Event queue</text><text class="ns" x="80" y="41"></text></g>
        <g class="node" id="n-intelligence" transform="translate(625,100)"><rect class="halo" x="-7" y="-7" width="174" height="68" rx="15"/><rect width="160" height="54" rx="10"/><text class="nt" x="80" y="23">Analysis engine</text><text class="ns" x="80" y="41"></text></g>
        <g class="node" id="n-database" transform="translate(900,10)"><rect class="halo" x="-7" y="-7" width="174" height="68" rx="15"/><rect width="160" height="54" rx="10"/><text class="nt" x="80" y="23">Knowledge base</text><text class="ns" x="80" y="41"></text></g>
        <g class="node" id="n-model" transform="translate(900,92)"><rect class="halo" x="-7" y="-7" width="174" height="68" rx="15"/><rect width="160" height="54" rx="10"/><text class="nt" x="80" y="23">AI model</text><text class="ns" x="80" y="41"></text></g>
        <g class="node" id="n-sandbox" transform="translate(900,174)"><rect class="halo" x="-7" y="-7" width="174" height="68" rx="15"/><rect width="160" height="54" rx="10"/><text class="nt" x="80" y="23">Test sandbox</text><text class="ns" x="80" y="41"></text></g>
        <g class="node" id="n-developer_machine" transform="translate(900,256)"><rect class="halo" x="-7" y="-7" width="174" height="68" rx="15"/><rect width="160" height="54" rx="10"/><text class="nt" x="80" y="23">VisionIQ fix machine</text><text class="ns" x="80" y="41"></text></g>
        <g class="node" id="n-pr" transform="translate(215,240)"><rect class="halo" x="-7" y="-7" width="174" height="68" rx="15"/><rect width="160" height="54" rx="10"/><text class="nt" x="80" y="23">Pull request</text><text class="ns" x="80" y="41"></text></g>
      </svg>
    </section>
  </div>
  <section class="card steps"><h2>What happened, step by step <span class="n" id="zone"></span></h2><ol id="rows"></ol></section>
  </div>
  <footer id="foot">This page shows stages, counts, file names, test results and the fix explained in words. It never shows source code or the change itself; those are in the pull request.</footer>
</main>
<script nonce="__NONCE__">
(function () {
  "use strict";
  var PARTS = [["api", "VisionIQ service", "picks up tickets, posts results"], ["pubsub", "Event queue", "passes work along"],
    ["intelligence", "Analysis engine", "plans and checks the work"], ["database", "Knowledge base", "past tickets and fixes"],
    ["model", "AI model", "writes the brief, test and fix"], ["sandbox", "Test sandbox", "runs the tests"],
    ["developer_machine", "VisionIQ fix machine", "writes the fix on a laptop"]];
  var PHASES = ["Pickup", "Brief", "Reproduce", "Fix", "Verify", "Pull request"];
  var base = location.pathname.replace(/\/+$/, "");
  var replay = new URLSearchParams(location.search).get("replay") === "1";
  var data = null, shown = 0, timer = null, skew = 0, began = NaN, ended = NaN;

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) { node.className = cls; }
    if (text !== undefined && text !== null) { node.textContent = String(text); }
    return node;
  }
  function words(code) { return String(code == null ? "" : code).replace(/_/g, " ").toLowerCase(); }
  function count(n, noun) { n = Number(n) || 0; return n + " " + noun + (n === 1 ? "" : "s"); }
  function secs(ms) { ms = Number(ms) || 0; return ms < 1000 ? ms + " ms" : (ms / 1000).toFixed(ms < 10000 ? 1 : 0) + " s"; }
  function length(ms) {
    if (isNaN(ms)) { return "-"; }
    var h = ms / 3600000;
    return h >= 48 ? (h / 24).toFixed(1) + " days" : h >= 1 ? h.toFixed(1) + " h" : Math.max(1, Math.round(ms / 60000)) + " min";
  }
  var CHECKS = [
    { prefix: "Check before merging:", title: "Must check", cls: "must" },
    { prefix: "Warning:", title: "Risk to confirm", cls: "risk" },
    { prefix: "Review advice (", title: "Review advice", cls: "advice" },
    { prefix: "Not covered by the new test, so not proven fixed", title: "Not covered by the new tests", cls: "gap" },
    { prefix: "", title: "Notes", cls: "note" }];
  function short(n) { return n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? Math.round(n / 1e3) + "k" : String(n); }
  function span(ms) { var s = Math.max(0, Math.round(ms / 1000)); return s < 60 ? s + " s" : Math.floor(s / 60) + " min " + (s % 60 < 10 ? "0" : "") + (s % 60) + " s"; }
  function clock(iso) { var d = new Date(iso); return isNaN(d) ? "" : d.toLocaleTimeString([], { hour12: false }); }
  function day(iso) { var d = new Date(iso); return isNaN(d) ? "" : d.toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" }); }
  function list(items) { return Array.isArray(items) ? items : []; }
  function now() { return Date.now() + skew; }
  function minutesSince(iso) { var t = Date.parse(iso); return isNaN(t) ? 0 : Math.max(0, Math.round((now() - t) / 60000)); }
  function zone() {
    try {
      var part = new Intl.DateTimeFormat([], { timeZoneName: "short" }).formatToParts(new Date()).filter(function (p) { return p.type === "timeZoneName"; })[0];
      return part ? "· times in " + part.value : "";
    } catch (e) { return ""; }
  }

  var PURPOSE = { reproduction: "the new test on the current code", candidate: "the new test with the fix",
    regression: "related tests", suite: "the full test suite", performance: "the benchmark" };
  var OUTCOME = { PASS: "passed", FAIL_TARGET_SIGNATURE: "failed, showing the defect", FAIL_DIFFERENT_SIGNATURE: "failed for another reason",
    FLAKY: "gave different results", TIMEOUT: "timed out", ENVIRONMENT_ERROR: "could not run" };
  // Reason codes a reader would not understand from the code itself.
  var REASON = { local_fix_held: "the second-pass review held the VisionIQ fix machine's fix for an engineer",
    local_fix_unavailable: "no VisionIQ fix machine produced a usable fix",
    local_fix_refused: "the VisionIQ fix machine produced a fix, but VisionIQ could not use it (the reason is listed first)",
    local_proof_unchecked: "tested by the automatic test check on the VisionIQ fix machine; an engineer confirms the change before merging",
    reproduction_partial: "the new test does not cover every way the ticket's fault can be reached",
    existing_test_updated: "the new tests were added to an existing test file: check its existing tests are unchanged",
    reproduction_indirect: "the new test checks an internal step, not the result the ticket describes",
    regression_failed: "the change breaks existing tests that passed before",
    suite_failed: "the project's test suite fails with the change",
    candidate_test_failed: "the new test still fails with the change",
    fix_budget_exhausted: "no attempt passed every check within the attempts allowed" };
  var REVIEW = { ok: "no problems found", concerns: "found problems", not_reviewed: "not reviewed" };
  var NOREVIEW = { max_turns: "it used all its turns before it answered", timeout: "it ran out of time",
    no_answer: "it ended without an answer", unreadable: "its answer could not be read", error: "it ended with an error" };
  function reason(code) { return REASON[code] || words(code); }
  function onMachine(r) { return ((r && r.facts) || {}).on === "developer_machine"; }
  function silence(r) {
    var m = ((r && r.facts) || {}).silent_minutes;
    return m == null ? "no heartbeat yet (an older agent writes none and may still take the task)"
      : "none has checked in for " + m + " min (is the agent running and signed in to gcloud?)";
  }
  // The VisionIQ fix machine's own steps, sent while it works (fix-progress), and the step each one ends.
  var ENDS = { machine_fix_done: "machine_fix_started", machine_review_done: "machine_review_started",
    machine_red_green_done: "machine_referee_started", machine_suite_done: "machine_suite_started" };
  function machine(r) {
    var f = r.facts || {};
    switch (r.stage) {
      case "machine_claimed": return "The VisionIQ fix machine took the task";
      case "machine_code_fetched": return "Code fetched at the ticket's commit (nothing newer)";
      case "machine_fix_started": return "Claude Code is investigating and writing the fix" + (f.model ? " (" + f.model + ", up to " + (f.max_turns || "?") + " turns)" : "");
      case "machine_fix_done": return f.timed_out ? "Claude Code ran out of time" : f.summary === false ? "Claude Code ended without a fix" : "Claude Code wrote the tests and the fix (" + count(f.turns, "turn") + ")";
      case "machine_review_started": return Number(f.round) > 1 ? "Second-pass review of the improved fix" : "Second-pass review of the fix (read-only)";
      case "machine_review_done": return "Second-pass review: " + (REVIEW[f.verdict] || words(f.verdict)) + (Number(f.findings) ? " (" + count(f.findings, "problem") + ")" : "")
        + (f.reason ? " — " + (NOREVIEW[f.reason] || words(f.reason)) : "");
      case "machine_revise_started": return "Improving the fix: the review suggested " + count(f.findings, "change");
      case "machine_correct_started": return "Improving the fix: the automatic test check found " + count(f.problems, "point") + " to correct";
      case "machine_correct_done": return f.summary ? "Fix corrected: checking it again" : "The correction ended without a new result";
      case "machine_referee_started": return "Automatic test check (no AI): the new tests on the original code, then with the fix";
      case "machine_red_green_done": return "Automatic test check: the new tests " + (Number(f.failed_before) ? "fail" : "do not fail") + " on the original code and " + (Number(f.passed_after) === Number(f.files) ? "pass" : "do not all pass") + " with the fix";
      case "machine_suite_started": return f.scope === "affected" ? "Tests near the change, on the original and the fixed code" : "Full test suite on the original and the fixed code (it takes a while)";
      case "machine_suite_done": return (f.scope === "affected" ? "Tests near the change: " : "Full test suite: ") + words(f.outcome) + " (" + count(f.cases, "test") + (Number(f.broken) ? ", " + f.broken + " broken" : "") + (Number(f.already_failing) ? ", " + f.already_failing + " already failing before" : "") + ")";
      case "machine_suite_skipped": return f.reason === "deadline" ? "Other tests not completed before the deadline: an engineer checks the rest"
        : f.reason === "red_green" ? "Other tests skipped: the new tests did not prove the fix" : "Other tests skipped: the review held the fix";
      case "machine_ended": return "The VisionIQ fix machine ended without a fix (" + words(f.result) + ")";
      case "machine_result_sent": return "Result sent to VisionIQ";
      default: return null;
    }
  }
  // What happens next, in words, once the run has ended.
  function next(o, pull, heldFix, silent, late) {
    var has = function (code) { return list(o && o.reasons).indexOf(code) >= 0; };
    if (pull) { return "Review it like a colleague's pull request: check the points below, then let your pipeline run."; }
    if (late) { return "Its result came after VisionIQ stopped waiting, so it was not used. Set the ticket active again to start a new run; nothing needs fixing on the machine."; }
    if (o && o.pull_request_problem) { return "The fix was ready, but the pull request could not be opened (" + words(o.pull_request_problem) + "). The result is kept; an administrator can check VisionIQ's Azure DevOps access."; }
    if (heldFix || has("local_fix_held")) { return "The second-pass review found problems in the change. An engineer should read the findings in the comment on the ticket and finish the fix by hand."; }
    if (has("local_fix_unavailable")) {
      return silent ? "No VisionIQ fix machine answered. Start the VisionIQ agent on the VisionIQ fix machine (and check its gcloud sign-in), then change the ticket's state again to start a new run."
        : "The VisionIQ fix machine sent no usable fix. An engineer should take the ticket from here; the brief's advice still applies.";
    }
    if (o && (o.verdict === "BLOCKED" || o.reproducibility === "NOT_REPRODUCED")) { return "VisionIQ could not show the defect with a test, so it proposed no change. An engineer should reproduce it; exact steps or data in the ticket help the next run."; }
    if (o && o.verdict === "FAIL") { return "VisionIQ's change did not pass its checks. An engineer should take the ticket from here; the brief's advice still applies."; }
    return "An engineer should take the ticket from here; the brief's advice still applies.";
  }

  function label(r) {
    var f = r.facts || {}, started = r.status === "started", failed = r.status === "failed";
    switch (r.stage) {
      case "picked_up": return "Ticket picked up" + (f.trigger === "ado_webhook" ? " (Azure DevOps notified VisionIQ)" : f.trigger === "ado_sweep" ? " (found by the periodic check)" : "");
      case "request_sent": return r.run === "fix" ? "Fix requested from the analysis engine" : "Analysis requested from the analysis engine";
      case "result_received": return r.run === "fix" ? "Fix result received" : "Brief result received";
      case "brief_comment_posted": return "Brief posted on the ticket" + (f.time_to_brief_ms != null ? ", " + secs(f.time_to_brief_ms) + " after pickup" : "");
      case "pull_request_opened": return "Draft pull request " + (f.pull_request || "") + " opened";
      case "no_pull_request": return "No pull request" + (f.reason ? ": " + words(f.reason) : "");
      case "brief_started": return "Brief run started";
      case "history_search": return started ? "Searching past tickets, fixes and design pages" : "History searched: " + count(f.evidence, "evidence item") + ", " + count(f.lessons, "lesson");
      case "brief_draft": return started ? "Drafting the brief" : failed ? "The brief could not be drafted" : "Brief drafted";
      case "brief_check": return started ? "Checking the advice against its sources" : failed ? "The advice could not be checked" : "Advice checked against its sources";
      case "brief_built": return "Brief ready: " + words(f.state) + (f.risk_band ? ", risk " + words(f.risk_band) : "") + ", " + count(f.advice, "advice item");
      case "brief_stored": return "Brief stored";
      case "fix_claimed": return "Fix run started" + (Number(f.attempt) > 1 ? " (attempt " + f.attempt + " of " + (f.max_attempts || "?") + ")" : "");
      case "fix_started": return "Fetching the code at the ticket's commit";
      case "workspace_ready": return "Code ready: " + count(f.baseline_files, "file") + ", " + count(list(f.context_files).length, "file") + " chosen to read";
      case "files_chosen": return "Files chosen from the brief and a search of the code: " + list(f.files).length;
      case "fix_not_started": return "Fix not started: " + words(f.reason);
      case "local_task_published": return "Fix task handed to the VisionIQ fix machine";
      case "local_result_received": return "The VisionIQ fix machine answered";
      case "local_fallback_cloud": return "No usable answer from the VisionIQ fix machine; " + (f.backup === false ? "the cloud fixer is off, so no fix is made" : "the cloud fixer takes over");
      case "model_call": return (started ? "AI model working: " : failed ? "AI model call failed: " : "AI model answered: ") + words(f.task) + (f.model ? " (" + f.model + ")" : "");
      case "sandbox_run": return started ? "Test sandbox running " + (PURPOSE[f.purpose] || words(f.purpose)) : "Test sandbox ran " + (PURPOSE[f.purpose] || words(f.purpose)) + ": " + (OUTCOME[f.outcome] || words(f.outcome));
      case "test_checked": return (failed ? "The test did not show the defect (" + (OUTCOME[f.outcome] || words(f.outcome)) + ")" : "Defect reproduced: the new test fails on the current code") + (onMachine(r) ? " (reported by the VisionIQ fix machine)" : "");
      case "not_reproduced": return "Defect not reproduced";
      case "fix_checked": return failed ? "The change was refused by the repository's rules" : "The change passed the repository's rules";
      case "fix_committed": return "Change committed to a branch";
      case "fix_tested": return (failed ? "The new test still fails with the change" : "The new test passes with the change") + (onMachine(r) ? " (reported by the VisionIQ fix machine)" : "");
      case "machine_busy": return "The VisionIQ fix machine is busy with another fix; this one is next";
      case "no_machine_listening": return (((r.facts || {}).silent_minutes == null) ? "VisionIQ fix machine: " : "No VisionIQ fix machine is listening: ") + silence(r);
      case "fix_held": return "Fix held for an engineer: the second-pass review found " + count(f.problems, "problem") + "; no pull request";
      case "regression_checked": return "Related tests: " + words(f.outcome);
      case "suite_checked": return (f.scope === "affected" ? "Tests near the change: " : "Full test suite: ") + words(f.outcome) + " (" + count(f.cases, "test") + (Number(f.broken) ? ", " + f.broken + " broken" : "") + ")";
      case "fix_finished": return "Fix run finished: " + words(f.verdict);
      case "fix_stored": return "Fix result stored";
      case "attempt_failed": return "Attempt stopped (" + (f.error_type || "error") + "); trying again in " + (f.retry_in_seconds || "?") + " s";
      default: return machine(r) || words(r.stage);
    }
  }
  // The step's details: its files folded behind a count, the rest on one line.
  function detail(r, body) {
    var f = r.facts || {}, bits = [];
    var files = list(f.files).concat(list(f.context_files), list(f.tests), list(f.changes));
    if (f.test_path && r.stage !== "sandbox_run" && !files.length) { bits.push(String(f.test_path).split("/").pop()); }
    if (f.execution_id) { bits.push("run " + f.execution_id); }
    if (f.input_tokens != null && r.status !== "started") { bits.push(f.input_tokens + " tokens in, " + (f.output_tokens || 0) + " out"); }
    if (f.duration_ms != null && r.status !== "started") { bits.push(secs(f.duration_ms)); }
    if (bits.length) { body.appendChild(el("div", "more", bits.join(" · "))); }
    if (files.length) {
      var box = el("details", "more");
      box.appendChild(el("summary", null, count(files.length, "file")));
      box.appendChild(el("div", null, files.map(function (p) { return String(p).split("/").pop(); }).join(", ")));
      body.appendChild(box);
    }
  }
  var MINOR = { model_call: 1, sandbox_run: 1, brief_stored: 1, fix_stored: 1, fix_started: 1, request_sent: 1, result_received: 1 };

  // A step that was announced ("started") is replaced by its result when that arrives. The machine works one
  // step at a time, so any later machine step also ends an open one.
  function entries(rows) {
    var out = [], open = {}, machineOpen = -1;
    rows.forEach(function (r) {
      var f = r.facts || {}, stage = ENDS[r.stage] || r.stage, key = [r.run, r.attempt, stage, f.execution_id || f.task || ""].join("|");
      var mine = r.stage.indexOf("machine_") === 0;
      // The task was handed out until a machine reports or the wait ends.
      var handedKey = [r.run, r.attempt, "local_task_published", ""].join("|"), handed = open[handedKey];
      if (handed !== undefined && (mine || r.stage === "local_result_received" || r.stage === "local_fallback_cloud")) {
        out[handed] = Object.assign({}, out[handed], { status: "done" });
        delete open[handedKey];
      }
      if (mine && machineOpen >= 0 && open[key] === undefined) {
        out[machineOpen] = Object.assign({}, out[machineOpen], { status: "done" });
        machineOpen = -1;
      }
      if (r.status === "started") { open[key] = out.length; if (mine) { machineOpen = out.length; } out.push(r); return; }
      if (open[key] !== undefined) { out[open[key]] = r; if (machineOpen === open[key]) { machineOpen = -1; } delete open[key]; return; }
      out.push(r);
    });
    return out;
  }

  function verdict(kind, tag, text, live) {
    document.getElementById("verdict").className = "verdict " + kind;
    document.getElementById("vtag").textContent = tag;
    document.getElementById("vwhat").textContent = text;
    document.getElementById("vdot").hidden = !live;
  }
  function line(id, text) { var p = document.getElementById(id); p.textContent = text || ""; p.hidden = !text; }

  function render() {
    if (!data) { return; }
    var all = data.stages || [], rows = replay ? all.slice(0, shown) : all;
    var done = replay ? shown >= all.length && data.finished : data.finished;
    var items = entries(rows), last = items[items.length - 1];
    var run = data.run || {}, o = data.outcome || null;
    document.getElementById("ticket").textContent = run.ticket ? "Ticket #" + run.ticket + (run.kind ? " · " + run.kind : "") : "Run";
    document.title = "VisionIQ · " + (run.ticket ? "ticket " + run.ticket : "run");
    line("title", o && o.title ? String(o.title).replace(new RegExp("^[A-Za-z ]{0,30}" + (run.ticket || "-") + "\\s*:\\s*"), "") : "");
    document.getElementById("zone").textContent = zone();

    var banner = document.getElementById("banner");
    banner.className = "banner" + (replay ? " on" : "");
    banner.textContent = replay ? "Replay of a finished run, played back faster than it happened. Times shown are the real ones." : "";

    // Which part is working: the open step if there is one, else the part that reported last.
    var seen = {}, active = null, activeModel = null;
    items.forEach(function (r) { seen[r.component] = true; });
    if (!done && last) {
      var open = items.filter(function (r) { return r.status === "started"; });
      var current = open.length ? open[open.length - 1] : last;
      active = current.component;
      activeModel = current.stage === "model_call" ? (current.facts || {}).model : null;
    }

    var pull = null, noPull = false, heldFix = false, silent = null, busy = false, waiting = null, attempts = 1, onMachineNow = null;
    items.forEach(function (r) {
      if (r.stage === "pull_request_opened") { pull = (r.facts || {}).pull_request || "opened"; }
      if (r.stage === "fix_held") { heldFix = true; }
      if (r.stage === "no_machine_listening") { silent = r; }
      if (r.stage === "machine_busy") { busy = true; }
      if (r.stage === "no_pull_request") { noPull = true; }
      if (r.stage === "local_task_published") { waiting = r; }
      if (r.stage === "local_result_received" || r.stage === "local_fallback_cloud") { waiting = null; }
      if (r.stage.indexOf("machine_") === 0) { onMachineNow = r; }
      if (r.run === "fix") { attempts = Math.max(attempts, Number(r.attempt) || 1); }
    });
    // The wait ended while the machine was still on this task: its last step is not an end.
    var fellBack = items.some(function (r) { return r.stage === "local_fallback_cloud"; });
    var late = fellBack && onMachineNow && ["machine_ended", "machine_result_sent"].indexOf(onMachineNow.stage) < 0;

    // The verdict: what is happening now, or how the run ended, why, and what comes next.
    var why = "", nextStep = "";
    if (done) {
      var verified = o && o.verdict === "VERIFIED";
      if (pull) {
        verdict(verified ? "ok" : "warn", "Ready for review", "Draft pull request " + pull + (verified ? ", verified in the sandbox" : o && list(o.reasons).indexOf("local_proof_unchecked") >= 0 ? ", checked on the VisionIQ fix machine" : o ? ", for an engineer to confirm" : " opened"));
      } else if (data.has_fix_run || noPull) {
        verdict("bad", "No pull request", heldFix ? "The fix was held for an engineer" : late ? "The VisionIQ fix machine was still working when the wait ended"
          : o && list(o.reasons).indexOf("local_fix_refused") >= 0 ? "The VisionIQ fix machine's fix was refused: the reason is listed first"
          : o && list(o.reasons).indexOf("local_fix_unavailable") >= 0 ? (silent ? "No VisionIQ fix machine answered" : "No usable fix came back from the VisionIQ fix machine")
          : o && o.pull_request_problem ? "The fix was ready, but the pull request could not be opened" : o && o.verdict === "BLOCKED" ? "The defect could not be shown with a test" : "No pull request was opened");
      } else {
        verdict("ok", "Finished", "The brief is posted on the ticket");
      }
      if (data.has_fix_run) {
        var reasons = list(o && o.reasons).filter(function (c) { return c !== "local_fix_unavailable" || !(silent || late); });
        why = late ? "Why: the fix with its tests took longer than VisionIQ's wait for the VisionIQ fix machine."
          : reasons.length ? "Why: " + reasons.map(reason).join("; ") + "." : "";
        nextStep = next(o, pull, heldFix, silent, late);
      }
    } else if (waiting && onMachineNow) {
      // The machine's own steps (fix-progress): what it is doing now, and for how long.
      var m = minutesSince(onMachineNow.at);
      verdict("live", "Running", label(onMachineNow) + (onMachineNow.status === "started" ? " · " + m + " min so far" : " · " + (m ? m + " min ago" : "just now")), true);
      why = "On the VisionIQ fix machine. This page updates by itself.";
    } else if (waiting) {
      var waited = minutesSince(waiting.at);
      // Warn only for a stale heartbeat; none at all may be an older agent.
      var stale = silent && (silent.facts || {}).silent_minutes != null;
      verdict(stale ? "warn" : "live", "Running", "Handed to the VisionIQ fix machine" + (waited ? " · " + waited + " min ago" : " · just now"), !stale);
      why = silent ? silence(silent) : busy ? "It is busy with another fix and starts this one next."
        : "It starts within a minute when it is free. This page updates by itself.";
    } else {
      verdict("live", last ? "Running" : "Waiting", last ? label(last) : "Waiting to start", true);
      why = "This page updates by itself.";
    }
    line("vwhy", why);
    line("vnext", nextStep);
    var link = document.getElementById("openpr");
    var url = done && o && typeof o.pull_request_url === "string" && o.pull_request_url.indexOf("https://") === 0 ? o.pull_request_url : null;
    link.hidden = !url;
    if (url) { link.setAttribute("href", url); link.textContent = "Open pull request " + pull + " ↗"; }
    var git = document.getElementById("git");
    git.replaceChildren();
    [["Target", o && o.target], ["Base", o && o.base ? String(o.base).slice(0, 7) : null], ["Branch", o && pull ? o.branch : null]].forEach(function (pair) {
      if (!pair[1]) { return; }
      var item = el("span", null, pair[0] + " ");
      item.appendChild(el("code", null, pair[1]));
      git.appendChild(item);
    });
    git.hidden = !git.firstChild;

    // The defect and the fix, in words, once the fix run has its result.
    var found = document.getElementById("found"), dl = document.getElementById("foundlist"), fnote = document.getElementById("foundnote");
    found.hidden = !data.has_fix_run;
    dl.replaceChildren();
    function row(term, text, cls) {
      if (!text) { return; }
      dl.appendChild(el("dt", cls, term));
      dl.appendChild(el("dd", null, text));
    }
    if (o) {
      row("Cause", o.cause, "c");
      row("Change", o.change, "f");
      row("Test", o.test ? o.test + (o.test_file ? " in " + o.test_file : "") : null);
      row("Files", list(o.files).map(function (f) { return f.path + (f.added != null ? " (+" + f.added + " −" + (f.removed || 0) + ")" : ""); }).join("\n") || null);
    }
    line("foundnote", !dl.firstChild ? (late ? "The machine's fix arrived after the wait ended, so it is not shown here." : done ? "No change was proposed." : "Shown when the fix is ready.") : "");
    var checks = document.getElementById("checks"), ul = document.getElementById("checklist"), checkCount = 0;
    ul.replaceChildren();
    if (o && pull) {
      var groups = CHECKS.map(function (g) { return { g: g, items: [] }; });
      list(o.checks).forEach(function (text) {
        var hit = groups.filter(function (x) { return x.g.prefix && text.indexOf(x.g.prefix) === 0; })[0] || groups[groups.length - 1];
        var said = hit.g.prefix ? text.slice(hit.g.prefix.length).replace(/^[\s:]+/, "") : text;
        said = said.charAt(0).toUpperCase() + said.slice(1);
        hit.items.push(said.replace(/\.\.(\s|$)/g, ".$1").replace(/\s*Check this before merging\.$/, ""));
      });
      groups.forEach(function (x) {
        if (!x.items.length) { return; }
        ul.appendChild(el("h3", null, x.g.title + " (" + x.items.length + ")"));
        var box = el("ul", x.g.cls);
        x.items.forEach(function (text) {
          var li = el("li"), m = x.g.cls === "advice" ? /^([A-Z]+\d+), ([a-z_]+)\):\s*(.*)$/.exec(text) : null;
          if (m) { li.appendChild(el("b", null, m[1] + " · " + m[2].replace(/_/g, " "))); li.appendChild(document.createTextNode(m[3])); }
          else { li.textContent = text; }
          box.appendChild(li); checkCount += 1;
        });
        ul.appendChild(box);
      });
    }
    document.getElementById("checkshead").textContent = "Before you merge" + (checkCount ? " (" + checkCount + ")" : "");
    checks.hidden = !ul.firstChild;
    var manual = data.manual, opened = null, ml = document.getElementById("manuallist");
    items.forEach(function (r) { if (r.stage === "pull_request_opened" && !opened) { opened = r; } });
    ml.replaceChildren();
    if (manual && (Number(manual.median_ms) > 0 || Number(manual.pr_median_ms) > 0)) {
      var took = opened && items.length ? Date.parse(opened.at) - Date.parse(items[0].at) : NaN;
      var manualTile = function (cls, label, value, sub) {
        var t = el("div", "mtile" + (cls ? " " + cls : ""));
        t.appendChild(el("span", null, label)); t.appendChild(el("b", null, value)); t.appendChild(el("span", null, sub));
        ml.appendChild(t);
      };
      manualTile("ok", "With VisionIQ", !isNaN(took) ? length(took) : done ? "-" : "running", !isNaN(took) ? "active to draft pull request" : done ? "no pull request in this run" : "so far");
      if (Number(manual.pr_median_ms) > 0) { manualTile("", "Manual, median", length(Number(manual.pr_median_ms)) + " approx", "active to first pull request" + (manual.pr_bugs ? ", " + count(manual.pr_bugs, "bug") : "")); }
      if (Number(manual.median_ms) > 0) { manualTile("", "Manual, median", length(Number(manual.median_ms)) + " approx", "active to resolved" + (manual.bugs ? ", " + count(manual.bugs, "bug") : "")); }
    }
    document.getElementById("manual").hidden = !ml.firstChild;

    // While the run is going, the steps follow the newest entry unless the reader has scrolled up
    // to read an earlier one. A finished run opens at its first step.
    var list_ = document.getElementById("rows"), group = null;
    var follow = !done && list_.scrollHeight - list_.scrollTop - list_.clientHeight < 48;
    list_.replaceChildren();
    items.forEach(function (r) {
      var name = r.run === "fix" ? "Fix" + (attempts > 1 ? ", attempt " + r.attempt : "") : "Pickup and brief";
      if (name !== group) {
        group = name;
        var head = el("li", "group");
        head.appendChild(el("span", null, name));
        head.appendChild(el("span", "day", day(r.at)));
        list_.appendChild(head);
      }
      var li = el("li", "row " + r.status + (MINOR[r.stage] ? " minor" : ""));
      li.appendChild(el("span", "time", clock(r.at)));
      li.appendChild(el("span", "dot"));
      var body = el("div"), what = el("div", "what", label(r));
      var part = PARTS.filter(function (p) { return p[0] === r.component; })[0];
      what.appendChild(el("span", "chip", part ? part[1] : r.component));
      body.appendChild(what);
      detail(r, body);
      li.appendChild(body);
      list_.appendChild(li);
    });
    if (!items.length) { list_.appendChild(el("li", "more", "Nothing has been recorded for this run yet.")); }
    if (follow) { list_.scrollTop = list_.scrollHeight; }

    var latest = items.filter(function (r) { return r.run === "fix" && Number(r.attempt) === attempts; });
    function find(test) { var hit = null; latest.forEach(function (r) { if (test(r)) { hit = r; } }); return hit; }
    // From the raw rows: a step that started may since have been replaced by its result in the list.
    function first(stage, which) { var hit = null; rows.forEach(function (r) { if (!hit && r.stage === stage && (!which || r.run === which)) { hit = r; } }); return hit; }
    var red = find(function (r) { return r.stage === "sandbox_run" && (r.facts || {}).outcome === "FAIL_TARGET_SIGNATURE" && (r.facts || {}).code === "baseline"; });
    var test = find(function (r) { return r.stage === "test_checked" && r.status === "done"; });
    var green = find(function (r) { return r.stage === "fix_tested"; });
    var suite = find(function (r) { return r.stage === "suite_checked"; }) || find(function (r) { return r.stage === "regression_checked"; });
    var end = find(function (r) { return r.stage === "fix_finished"; });
    var held = find(function (r) { return r.stage === "fix_held"; });
    var committed = find(function (r) { return r.stage === "fix_committed"; });
    // While the machine works its own steps are the only news: they move the phases and the proof early.
    var mFix = find(function (r) { return r.stage === "machine_fix_done"; });
    var mRef = find(function (r) { return r.stage === "machine_red_green_done"; });
    var mSuite = find(function (r) { return r.stage === "machine_suite_done"; });
    // The suite did not finish in time: shown as incomplete, never as passed.
    var cut = !mSuite && find(function (r) { return r.stage === "machine_suite_skipped" && (r.facts || {}).reason === "deadline"; });
    var unproven = !mSuite && find(function (r) { return r.stage === "machine_suite_skipped" && (r.facts || {}).reason === "red_green"; });
    var picked = items.some(function (r) { return r.stage === "picked_up"; });
    var briefDone = latest.length > 0 || items.some(function (r) { return r.stage === "brief_comment_posted"; });

    // The picture: which part is working, and the path the work took to reach it.
    PARTS.forEach(function (p) {
      var mark = active === p[0] ? "active" : seen[p[0]] ? "seen" : "";
      part("n-" + p[0], "node", mark, active === p[0] ? (activeModel || "working now") : seen[p[0]] ? "done" : p[2]);
      part("e-" + p[0], "edge", mark);
    });
    // Tests ran on the VisionIQ fix machine: the sandbox had no part in this run.
    if (seen.developer_machine && !seen.sandbox) { part("n-sandbox", "node", "off", "not used this run"); }
    part("n-ticket", "node", picked ? "seen" : "", run.ticket ? "#" + run.ticket : "Azure DevOps");
    part("n-pr", "node", pull ? "seen" : "", pull ? "draft " + pull : done && data.has_fix_run ? "not opened" : "for an engineer to review");
    part("e-pr", "edge", pull ? "seen" : end && !done ? "active" : "");

    // Where the run is, in six phases, each with its time. A run that ended before any test was written stops
    // at Reproduce; the later phases did not happen.
    var reached = !picked ? 0 : !briefDone ? 1 : pull ? 6 : (end && (test || mFix)) || suite ? 5 : (green && green.status === "done") || mRef ? 4 : test || mFix ? 3 : 2;
    var handed = first("local_task_published", "fix"), back = first("local_result_received", "fix") || first("local_fallback_cloud", "fix");
    function at(r) { return r ? Date.parse(r.at) : NaN; }
    var marks = [
      [first("picked_up"), first("request_sent", "brief")],
      [first("request_sent", "brief"), first("brief_comment_posted") || first("result_received", "brief")],
      handed ? [null, null] : [first("request_sent", "fix"), test],
      handed ? [handed, mFix || back] : [test, green],
      handed ? [first("machine_referee_started", "fix"), mSuite || back] : [green, suite],
      [first("result_received", "fix"), first("pull_request_opened") || first("no_pull_request")],
    ];
    var phases = document.getElementById("phases");
    if (!phases.firstChild) { PHASES.forEach(function (name) { var p = el("div", "phase", name); p.appendChild(el("b", null, "–")); phases.appendChild(p); }); }
    PHASES.forEach(function (_, i) {
      var p = phases.children[i], start = at(marks[i][0]), stop = at(marks[i][1]);
      p.className = "phase" + (i < reached ? " done" : done ? " skipped" : i === reached ? " active" : "");
      p.lastChild.textContent = i === 2 && handed && (i < reached || !done) && i <= reached ? (i === reached && !done ? "running on the machine" : "on the machine")
        : !isNaN(start) && !isNaN(stop) && i <= reached ? span(stop - start)
        : i === reached && !done && !isNaN(start) ? "running, " + minutesSince(marks[i][0].at) + " min so far" : "–";
    });

    var calls = 0, tokens = 0, runs = 0, machineTokens = 0, cached = 0;
    items.forEach(function (r) {
      var f = r.facts || {};
      if (r.status === "started") { return; }
      if (r.stage === "model_call") { calls += 1; tokens += (Number(f.input_tokens) || 0) + (Number(f.output_tokens) || 0); }
      if (r.stage === "machine_fix_done" || r.stage === "machine_review_done" || r.stage === "machine_correct_done") {
        machineTokens += Number(f.tokens) || 0; cached += Number(f.cached_tokens) || 0;
      }
      if (r.stage === "sandbox_run") { runs += 1; }
      // The machine's referee runs count as test runs.
      if ((r.stage === "test_checked" || r.stage === "fix_tested") && onMachine(r)) { runs += 1; }
    });
    document.getElementById("s-calls").textContent = calls;
    var allTokens = tokens + machineTokens, note = document.getElementById("s-cached");
    document.getElementById("s-tokens").textContent = allTokens ? short(allTokens) : "0";
    note.textContent = cached ? short(cached) + " (" + Math.round(cached * 100 / allTokens) + "%) read from cache" : "";
    note.hidden = !cached;
    document.getElementById("s-runs").textContent = runs;
    document.getElementById("s-files").textContent = committed ? list((committed.facts || {}).files).length : "-";
    began = items.length ? Date.parse(items[0].at) : NaN;
    ended = done || replay ? (last ? Date.parse(last.at) : NaN) : NaN;
    tick();

    // The proof: red on the current code, green with the change, then the wider checks.
    var note = document.getElementById("proofnote"), proof = document.getElementById("proof"), failure = document.getElementById("failure");
    var none = !data.has_fix_run && !latest.length;
    note.hidden = !none;
    proof.hidden = none;
    note.textContent = !none ? "" : done ? "No fix run for this ticket. The brief is the result." : "A fix run starts after the brief, for a defect.";
    var failed = red ? (red.facts || {}).failure : o ? o.failure : null;
    failure.hidden = none || !failed;
    failure.textContent = failure.hidden ? "" : "Before the fix: " + failed;
    if (none) { return; }
    // The referee's red/green from the machine, until the result brings the full record.
    var mf = (mRef && mRef.facts) || {};
    if (!test && mRef && Number(mf.failed_before)) { test = { facts: {}, machine: true }; }
    if (!green && mRef) { green = { status: Number(mf.passed_after) === Number(mf.files) ? "done" : "failed", facts: { on: "developer_machine" } }; }
    if (!suite && mSuite) { suite = { status: Number((mSuite.facts || {}).broken) ? "failed" : "done", facts: mSuite.facts }; }
    var waitAt = done ? 9 : !test ? 0 : !(green && green.status === "done") ? 1 : !suite ? 2 : 3;
    function tile(i, mark, big, title, text) {
      if (!proof.children[i]) {
        var box = el("div", "tile");
        box.appendChild(el("div", "n", "Step " + (i + 1)));
        box.appendChild(el("div", "big"));
        box.appendChild(el("div", "what"));
        box.appendChild(el("div", "more"));
        proof.appendChild(box);
      }
      var t = proof.children[i], was = t.getAttribute("data-mark");
      mark = mark || (waitAt === i ? "wait" : "");
      t.setAttribute("data-mark", mark);
      t.className = "tile" + (mark ? " " + mark : "");
      if (was !== null && was !== mark && (mark === "red" || mark === "green")) { void t.offsetWidth; t.className += " flip"; }
      t.children[1].textContent = big || (mark === "wait" ? "Working" : done ? "Not run" : "Waiting");
      t.children[2].textContent = title;
      t.children[3].textContent = text || "";
    }
    var testName = test ? String((test.facts || {}).test_id || "").split(" > ").pop() : "";
    tile(0, test || red ? "red" : "", test ? "Fails" : red ? "Fails, checking" : null,
      test ? "The defect is shown by a test" : red ? "The test failed on the current code; running it again to be sure" : "A test that shows the defect",
      test && test.machine ? "The new tests fail on the original code (reported by the automatic test check on the VisionIQ fix machine)."
        : test ? (testName || (test.facts || {}).test_path || "The test") + " fails on the current code." : "It must fail on the current code, for the reason the ticket gives.");
    tile(1, green ? (green.status === "done" ? "green" : "red") : "", green ? (green.status === "done" ? "Passes" : "Still fails") : null,
      green ? (green.status === "done" ? "The same test passes with the change" : "The test still fails with the change") : "A change that makes that test pass",
      green ? (onMachine(green) ? "Tested by the automatic test check on the VisionIQ fix machine (no AI)." : "Checked in the sandbox on the changed code.") : null);
    tile(2, suite ? (suite.status === "done" ? "green" : "red") : cut ? "amber" : "", suite ? ((suite.facts || {}).outcome === "PASS" ? "Passes" : words((suite.facts || {}).outcome)) : cut ? "Not completed" : held || unproven ? "Not run" : null,
      suite ? "Other tests" : "Other tests still pass",
      suite && (suite.facts || {}).cases != null ? count((suite.facts || {}).cases, "test") + " run" + (Number((suite.facts || {}).broken) ? ", " + (suite.facts || {}).broken + " broken by the change" : "")
        + (Number((suite.facts || {}).already_failing) ? "; " + (suite.facts || {}).already_failing + " already failing before" : "")
        : cut ? "The other tests did not finish before the deadline, so an engineer checks the rest of the project."
        : unproven ? "Not run: the new tests did not prove the fix, so it cannot be taken."
        : held ? "Not run: the fix was held, so the other tests were skipped." : null);
    tile(3, pull ? "green" : held ? "red" : "", pull ? "PR " + pull : held ? "Held" : end ? words((end.facts || {}).verdict) : null,
      pull ? "Draft pull request for an engineer" : held ? "Held for an engineer, no pull request" : end ? "Result of the fix run" : "A draft pull request for an engineer to review",
      held ? count((held.facts || {}).problems, "problem") + " from the second-pass review, listed in the comment on the ticket."
        : late ? "Not used: the machine's result came after VisionIQ stopped waiting."
        : end && list((end.facts || {}).reason_codes).length ? (pull ? "For the engineer to confirm:\n" : "Why:\n")
          + list((end.facts || {}).reason_codes).map(function (c) { var s = reason(c); return "• " + s.charAt(0).toUpperCase() + s.slice(1) + "."; }).join("\n") : null);
  }

  function part(id, kind, mark, sub) {
    var node = document.getElementById(id), cls = kind + (mark ? " " + mark : "");
    if (node.getAttribute("class") !== cls) { node.setAttribute("class", cls); }
    if (sub !== undefined) { node.querySelector(".ns").textContent = sub; }
  }
  function tick() {
    var until = isNaN(ended) ? now() : ended, s = Math.max(0, Math.round((until - began) / 1000));
    document.getElementById("s-elapsed").textContent = isNaN(s) ? "-" : s < 60 ? s + " s" : Math.floor(s / 60) + " min " + (s % 60) + " s";
  }
  setInterval(tick, 1000);

  function schedule(ms) { clearTimeout(timer); timer = setTimeout(load, ms); }
  function load() {
    fetch(base + "/progress", { cache: "no-store", credentials: "omit" }).then(function (reply) {
      if (!reply.ok) { throw new Error(String(reply.status)); }
      return reply.json();
    }).then(function (body) {
      data = body;
      if (body.now && !isNaN(Date.parse(body.now))) { skew = Date.parse(body.now) - Date.now(); }
      if (replay) {
        if (!body.finished) { replay = false; } else { shown = 0; play(); return; }
      }
      render();
      if (!body.finished) {
        var waiting = (body.stages || []).some(function (r) { return r.stage === "local_task_published"; }) &&
          !(body.stages || []).some(function (r) { return r.stage === "local_result_received" || r.stage === "local_fallback_cloud"; });
        schedule(waiting ? 10000 : 3000);
      }
    }).catch(function () {
      verdict("warn", data ? "Offline" : "Not found", data ? "Connection lost; trying again" : "This run cannot be shown", false);
      if (data) { schedule(6000); }
    });
  }
  function play() {
    var all = data.stages || [];
    render();
    if (shown >= all.length) { return; }
    var gap = shown === 0 ? 400 : new Date(all[shown].at) - new Date(all[shown - 1].at);
    shown += 1;
    timer = setTimeout(play, Math.max(180, Math.min(1200, isNaN(gap) ? 400 : gap / 20)));
  }
  load();
}());
</script>
</body>
</html>
""";
}
