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
:root{--bg:#f6f7f9;--card:#fff;--ink:#16202b;--soft:#5b6b7b;--line:#dfe4ea;--blue:#1f6feb;--green:#1a7f4b;--red:#c0352b;--amber:#b7791f;--glow:rgba(31,111,235,.18);--okbg:rgba(26,127,75,.12);--warnbg:rgba(183,121,31,.14)}
@media (prefers-color-scheme:dark){:root{--bg:#0e141b;--card:#161f29;--ink:#e6edf3;--soft:#93a1b0;--line:#283544;--blue:#58a6ff;--green:#3fb950;--red:#f47067;--amber:#d29922;--glow:rgba(88,166,255,.22);--okbg:rgba(63,185,80,.16);--warnbg:rgba(210,153,34,.18)}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:1400px;margin:0 auto;padding:20px 16px 48px}
header{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:baseline;margin-bottom:10px}
h1{font-size:20px;margin:0}
h2{font-size:13px;letter-spacing:.06em;text-transform:uppercase;color:var(--soft);margin:0 0 10px}
.sub{color:var(--soft)}
.pill{display:flex;align-items:center;gap:12px;margin-bottom:14px;padding:12px 16px;border-radius:12px;border:1px solid var(--line);border-left:8px solid var(--soft);background:var(--card);font-size:19px;font-weight:700;line-height:1.3}
.pill .tag{flex:none;padding:2px 10px;border-radius:999px;background:var(--soft);color:var(--card);font-size:11px;font-weight:700;letter-spacing:.08em;text-transform:uppercase}
.pill.live{color:var(--blue);border-color:var(--blue);background:linear-gradient(var(--glow),var(--glow)),var(--card)}
.pill.live .tag{background:var(--blue)}
.pill.ok{color:var(--green);border-color:var(--green);background:linear-gradient(var(--okbg),var(--okbg)),var(--card)}
.pill.ok .tag{background:var(--green)}
.pill.warn{color:var(--amber);border-color:var(--amber);background:linear-gradient(var(--warnbg),var(--warnbg)),var(--card)}
.pill.warn .tag{background:var(--amber)}
.banner{display:none;margin-bottom:12px;padding:8px 12px;border-radius:8px;border:1px solid var(--amber);color:var(--amber);background:var(--card);font-weight:600}
.banner.on{display:block}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px}
.pill.live::before{content:"";flex:none;width:12px;height:12px;border-radius:50%;background:var(--blue);animation:blink 1.4s ease-in-out infinite}
@keyframes blink{50%{opacity:.25}}
@keyframes pulse{50%{box-shadow:0 0 0 8px var(--glow)}}
.cols{display:grid;grid-template-columns:minmax(290px,360px) minmax(0,1fr);gap:14px;align-items:start}
.side,.steps{min-width:0}
.steps{position:sticky;top:12px;display:flex;flex-direction:column;max-height:calc(100vh - 24px)}
.steps ol{flex:1;min-height:0;overflow-y:auto;padding-right:6px}
.top{display:grid;gap:16px;margin-bottom:14px}
.phases{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:6px}
.phase{padding-top:10px;border-top:6px solid var(--line);border-radius:3px;font-size:12px;color:var(--soft);text-align:center;transition:border-color .4s,color .4s}
.phase.done{border-color:var(--green);color:var(--ink)}
.phase.active{border-color:var(--blue);color:var(--blue);font-weight:700;animation:blink 1.4s ease-in-out infinite}
.phase.skipped{opacity:.45}
.stats{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:8px;text-align:center}
.stat b{display:block;font-size:20px;font-variant-numeric:tabular-nums;white-space:nowrap}
.stat span{display:block;font-size:10px;color:var(--soft);text-transform:uppercase;letter-spacing:.05em}
.flowcard{margin-bottom:14px;overflow-x:auto;padding:10px}
.flow{display:block;width:100%;min-width:760px;height:auto}
.flow text{text-anchor:middle;font-family:inherit}
.node rect{fill:var(--card);stroke:var(--line);stroke-width:1.5;transition:stroke .4s}
.node .halo{fill:var(--blue);stroke:none;opacity:0}
.node .nt{font-size:14px;font-weight:700;fill:var(--ink)}
.node .ns{font-size:11px;fill:var(--soft)}
.node.seen rect{stroke:var(--green)}
.node.seen .ns{fill:var(--green)}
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
.tile{position:relative;border:1px solid var(--line);border-top:5px solid var(--line);border-radius:10px;padding:12px 14px;min-height:112px;background:var(--bg)}
.tile:not(:last-child)::after{content:"\2192";position:absolute;right:-19px;top:40%;color:var(--soft);font-size:16px}
.tile .n{font-size:11px;color:var(--soft);text-transform:uppercase;letter-spacing:.05em}
.tile .big{font-size:24px;font-weight:800;letter-spacing:.02em;margin:2px 0 4px;color:var(--soft)}
.tile .big::first-letter{text-transform:uppercase}
.tile.red{border-top-color:var(--red)}
.tile.red .big{color:var(--red)}
.tile.green{border-top-color:var(--green)}
.tile.green .big{color:var(--green)}
.tile.wait{border-top-color:var(--blue)}
.tile.wait .big{color:var(--blue);animation:blink 1.4s ease-in-out infinite}
.tile.flip{animation:flip .6s ease-out}
@keyframes flip{0%{transform:perspective(600px) rotateX(88deg);opacity:.2}100%{transform:none;opacity:1}}
.note{color:var(--soft)}
@media (prefers-reduced-motion:reduce){.phase.active,.pill.live::before,.node.active .halo,.edge.active path,.tile.wait .big,.tile.flip{animation:none}.edge.active .runner{display:none}.node.active .halo{opacity:.2}}
@media (max-width:1180px){.cols{grid-template-columns:1fr}.steps{position:static;max-height:none;order:2}.steps ol{overflow:visible}.side{order:1}}
@media (max-width:860px){.pill{font-size:16px}.stats{grid-template-columns:repeat(3,minmax(0,1fr));row-gap:12px}.stat b{font-size:17px}.tiles{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.tile::after{display:none}.phase{font-size:10px}}
ol{list-style:none;margin:0;padding:0}
.row{display:grid;grid-template-columns:60px 12px minmax(0,1fr);gap:8px;padding:7px 0;border-top:1px solid var(--line)}
.row:first-child{border-top:0}
.time{color:var(--soft);font-variant-numeric:tabular-nums;font-size:13px;padding-top:1px}
.dot{width:10px;height:10px;border-radius:50%;margin-top:6px;background:var(--green)}
.row.started .dot{background:var(--blue);animation:pulse 1.4s ease-in-out infinite}
.row.failed .dot{background:var(--red)}
.what{font-weight:600}
.row.minor .what{font-weight:400}
.chip{display:inline-block;margin-left:6px;white-space:nowrap;padding:0 8px;border-radius:999px;border:1px solid var(--line);color:var(--soft);font-size:11px;font-weight:400;vertical-align:1px}
.more{color:var(--soft);font-size:13px;overflow-wrap:anywhere}
.group{display:flex;justify-content:space-between;gap:8px;margin:14px 0 2px;font-size:13px;letter-spacing:.06em;text-transform:uppercase;color:var(--soft)}
.group .day{letter-spacing:0;text-transform:none}
.group:first-child{margin-top:0}
pre{margin:12px 0 0;padding:8px 10px;border-radius:8px;background:var(--bg);border:1px solid var(--line);font:12px/1.4 ui-monospace,Consolas,monospace;white-space:pre-wrap;overflow-wrap:anywhere;max-height:180px;overflow:auto}
footer{margin-top:16px;color:var(--soft);font-size:12px}
</style>
</head>
<body>
<main>
  <header>
    <h1>VisionIQ</h1>
    <span class="sub" id="ticket">Loading the run</span>
  </header>
  <div class="pill" id="state" role="status"><span class="tag" id="statetag">Status</span><span id="statetext">Loading</span></div>
  <div class="banner" id="banner"></div>
  <div class="cols">
  <section class="card steps"><h2>What happened, step by step</h2><ol id="rows"></ol></section>
  <div class="side">
  <section class="card top">
    <div class="phases" id="phases"></div>
    <div class="stats">
      <div class="stat"><b id="s-elapsed">-</b><span>elapsed</span></div>
      <div class="stat"><b id="s-calls">-</b><span>AI calls</span></div>
      <div class="stat"><b id="s-tokens">-</b><span>tokens</span></div>
      <div class="stat"><b id="s-runs">-</b><span>test runs</span></div>
      <div class="stat"><b id="s-files">-</b><span>files changed</span></div>
    </div>
  </section>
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
      <g class="node" id="n-developer_machine" transform="translate(900,256)"><rect class="halo" x="-7" y="-7" width="174" height="68" rx="15"/><rect width="160" height="54" rx="10"/><text class="nt" x="80" y="23">Developer machine</text><text class="ns" x="80" y="41"></text></g>
      <g class="node" id="n-pr" transform="translate(215,240)"><rect class="halo" x="-7" y="-7" width="174" height="68" rx="15"/><rect width="160" height="54" rx="10"/><text class="nt" x="80" y="23">Pull request</text><text class="ns" x="80" y="41"></text></g>
    </svg>
  </section>
  <section class="card proof">
    <h2>The proof</h2>
    <div class="note" id="proofnote" hidden></div>
    <div class="tiles" id="proof"></div>
    <pre id="failure" hidden></pre>
  </section>
  </div>
  </div>
  <footer id="foot">This page shows stages, counts, file names and test results. It never shows source code or the change itself; those are in the pull request.</footer>
</main>
<script nonce="__NONCE__">
(function () {
  "use strict";
  var PARTS = [["api", "VisionIQ service", "picks up tickets, posts results"], ["pubsub", "Event queue", "passes work along"],
    ["intelligence", "Analysis engine", "plans and checks the work"], ["database", "Knowledge base", "past tickets and fixes"],
    ["model", "AI model", "writes the brief, test and fix"], ["sandbox", "Test sandbox", "runs the tests"],
    ["developer_machine", "Developer machine", "writes the fix on a laptop"]];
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
  function clock(iso) { var d = new Date(iso); return isNaN(d) ? "" : d.toLocaleTimeString([], { hour12: false }); }
  function day(iso) { var d = new Date(iso); return isNaN(d) ? "" : d.toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" }); }
  function status(kind, tag, text) {
    document.getElementById("state").className = "pill " + kind;
    document.getElementById("statetag").textContent = tag;
    document.getElementById("statetext").textContent = text;
  }
  function list(items) { return Array.isArray(items) ? items : []; }

  var PURPOSE = { reproduction: "the new test on the current code", candidate: "the new test with the fix",
    regression: "related tests", suite: "the full test suite", performance: "the benchmark" };
  var OUTCOME = { PASS: "passed", FAIL_TARGET_SIGNATURE: "failed, showing the defect", FAIL_DIFFERENT_SIGNATURE: "failed for another reason",
    FLAKY: "gave different results", TIMEOUT: "timed out", ENVIRONMENT_ERROR: "could not run" };
  // Reason codes a reader would not understand from the code itself.
  var REASON = { local_fix_held: "the second-pass review held the developer machine's fix for an engineer",
    local_fix_unavailable: "no developer machine produced a usable fix",
    local_proof_unchecked: "the tests ran on the developer machine and VisionIQ did not run them again" };
  function reason(code) { return REASON[code] || words(code); }
  function onMachine(r) { return ((r && r.facts) || {}).on === "developer_machine"; }
  function silence(r) {
    var m = ((r && r.facts) || {}).silent_minutes;
    return m == null ? "no heartbeat yet (an older agent writes none and may still take the task)"
      : "none has checked in for " + m + " min (is the agent running and signed in to gcloud?)";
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
      case "local_task_published": return "Fix task handed to a developer machine";
      case "local_result_received": return "The developer machine answered";
      case "local_fallback_cloud": return "No usable answer from a developer machine; " + (f.backup === false ? "the cloud fixer is off, so no fix is made" : "the cloud fixer takes over");
      case "model_call": return (started ? "AI model working: " : failed ? "AI model call failed: " : "AI model answered: ") + words(f.task) + (f.model ? " (" + f.model + ")" : "");
      case "sandbox_run": return started ? "Test sandbox running " + (PURPOSE[f.purpose] || words(f.purpose)) : "Test sandbox ran " + (PURPOSE[f.purpose] || words(f.purpose)) + ": " + (OUTCOME[f.outcome] || words(f.outcome));
      case "test_checked": return (failed ? "The test did not show the defect (" + (OUTCOME[f.outcome] || words(f.outcome)) + ")" : "Defect reproduced: the new test fails on the current code") + (onMachine(r) ? " (reported by the developer machine)" : "");
      case "not_reproduced": return "Defect not reproduced";
      case "fix_checked": return failed ? "The change was refused by the repository's rules" : "The change passed the repository's rules";
      case "fix_committed": return "Change committed to a branch";
      case "fix_tested": return (failed ? "The new test still fails with the change" : "The new test passes with the change") + (onMachine(r) ? " (reported by the developer machine)" : "");
      case "machine_busy": return "The developer machine is busy with another fix; this one is next";
      case "no_machine_listening": return (((r.facts || {}).silent_minutes == null) ? "Developer machine: " : "No developer machine is listening: ") + silence(r);
      case "fix_held": return "Fix held for an engineer: the second-pass review found " + count(f.problems, "problem") + "; no pull request";
      case "regression_checked": return "Related tests: " + words(f.outcome);
      case "suite_checked": return "Full test suite: " + words(f.outcome) + " (" + count(f.cases, "test") + (Number(f.broken) ? ", " + f.broken + " broken" : "") + ")";
      case "fix_finished": return "Fix run finished: " + words(f.verdict);
      case "fix_stored": return "Fix result stored";
      case "attempt_failed": return "Attempt stopped (" + (f.error_type || "error") + "); trying again in " + (f.retry_in_seconds || "?") + " s";
      default: return words(r.stage);
    }
  }
  function detail(r) {
    var f = r.facts || {}, bits = [];
    var files = list(f.files).concat(list(f.context_files), list(f.tests), list(f.changes));
    if (files.length) { bits.push(files.slice(0, 6).join(", ") + (files.length > 6 ? " and " + (files.length - 6) + " more" : "")); }
    if (f.test_path && r.stage !== "sandbox_run") { bits.push(f.test_path); }
    if (f.execution_id) { bits.push("run " + f.execution_id); }
    if (f.input_tokens != null && r.status !== "started") { bits.push(f.input_tokens + " tokens in, " + (f.output_tokens || 0) + " out"); }
    if (f.duration_ms != null && r.status !== "started") { bits.push(secs(f.duration_ms)); }
    return bits.join(" · ");
  }
  var MINOR = { model_call: 1, sandbox_run: 1, brief_stored: 1, fix_stored: 1, fix_started: 1, request_sent: 1, result_received: 1 };

  // A step that was announced ("started") is replaced by its result when that arrives.
  function entries(rows) {
    var out = [], open = {};
    rows.forEach(function (r) {
      var f = r.facts || {}, key = [r.run, r.attempt, r.stage, f.execution_id || f.task || ""].join("|");
      if (r.status === "started") { open[key] = out.length; out.push(r); return; }
      if (open[key] !== undefined) { out[open[key]] = r; delete open[key]; return; }
      out.push(r);
    });
    return out;
  }

  function render() {
    if (!data) { return; }
    var all = data.stages || [], rows = replay ? all.slice(0, shown) : all;
    var done = replay ? shown >= all.length && data.finished : data.finished;
    var items = entries(rows), last = items[items.length - 1];
    var run = data.run || {};
    document.getElementById("ticket").textContent = run.ticket ? "Ticket " + run.ticket + " · " + (run.project || "") + (run.kind ? " · " + run.kind : "") : "Run";
    document.title = "VisionIQ · " + (run.ticket ? "ticket " + run.ticket : "run");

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

    var pull = null, noPull = false, heldFix = false, silent = null, busy = false, waiting = null, attempts = 1;
    items.forEach(function (r) {
      if (r.stage === "pull_request_opened") { pull = (r.facts || {}).pull_request || "opened"; }
      if (r.stage === "fix_held") { heldFix = true; }
      if (r.stage === "no_machine_listening") { silent = r; }
      if (r.stage === "machine_busy") { busy = true; }
      if (r.stage === "no_pull_request") { noPull = true; }
      if (r.stage === "local_task_published" && r.status === "started") { waiting = r; }
      if (r.stage === "local_result_received" || r.stage === "local_fallback_cloud") { waiting = null; }
      if (r.run === "fix") { attempts = Math.max(attempts, Number(r.attempt) || 1); }
    });
    if (done) {
      status(pull || !noPull ? "ok" : "warn", "Finished", pull ? "Draft pull request " + pull + " opened" : heldFix ? "The fix was held for an engineer; no pull request was opened" : noPull ? "No pull request was opened" : "The run is complete");
    } else if (waiting) {
      var left = Math.max(0, Math.round((Number((waiting.facts || {}).deadline_epoch) * 1000 - Date.now()) / 60000));
      // Warn only for a stale heartbeat; none at all may be an older agent.
      var stale = silent && (silent.facts || {}).silent_minutes != null;
      status(stale ? "warn" : "live", "Running", "Waiting for a developer machine" + (isFinite(left) ? " (up to " + left + " min more)" : "") +
        (silent ? "; " + silence(silent) : busy ? "; it is busy with another fix and starts this one next" : ""));
    } else {
      status("live", last ? "Running" : "Waiting", last ? label(last) : "Waiting to start");
    }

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
      var more = detail(r);
      if (more) { body.appendChild(el("div", "more", more)); }
      li.appendChild(body);
      list_.appendChild(li);
    });
    if (!items.length) { list_.appendChild(el("li", "more", "Nothing has been recorded for this run yet.")); }
    if (follow) { list_.scrollTop = list_.scrollHeight; }

    var latest = items.filter(function (r) { return r.run === "fix" && Number(r.attempt) === attempts; });
    function find(test) { var hit = null; latest.forEach(function (r) { if (test(r)) { hit = r; } }); return hit; }
    var red = find(function (r) { return r.stage === "sandbox_run" && (r.facts || {}).outcome === "FAIL_TARGET_SIGNATURE" && (r.facts || {}).code === "baseline"; });
    var test = find(function (r) { return r.stage === "test_checked" && r.status === "done"; });
    var green = find(function (r) { return r.stage === "fix_tested"; });
    var suite = find(function (r) { return r.stage === "suite_checked"; }) || find(function (r) { return r.stage === "regression_checked"; });
    var end = find(function (r) { return r.stage === "fix_finished"; });
    var held = find(function (r) { return r.stage === "fix_held"; });
    var committed = find(function (r) { return r.stage === "fix_committed"; });
    var picked = items.some(function (r) { return r.stage === "picked_up"; });
    var briefDone = latest.length > 0 || items.some(function (r) { return r.stage === "brief_comment_posted"; });

    // The picture: which part is working, and the path the work took to reach it.
    PARTS.forEach(function (p) {
      var mark = active === p[0] ? "active" : seen[p[0]] ? "seen" : "";
      part("n-" + p[0], "node", mark, active === p[0] ? (activeModel || "working now") : seen[p[0]] ? "done" : p[2]);
      part("e-" + p[0], "edge", mark);
    });
    part("n-ticket", "node", picked ? "seen" : "", run.ticket ? "#" + run.ticket : "Azure DevOps");
    part("n-pr", "node", pull ? "seen" : "", pull ? "draft " + pull : "for an engineer to review");
    part("e-pr", "edge", pull ? "seen" : end && !done ? "active" : "");

    // Where the run is, in six phases.
    var reached = !picked ? 0 : !briefDone ? 1 : pull ? 6 : end || suite ? 5 : green && green.status === "done" ? 4 : test ? 3 : 2;
    var phases = document.getElementById("phases");
    if (!phases.firstChild) { PHASES.forEach(function (name) { phases.appendChild(el("div", "phase", name)); }); }
    PHASES.forEach(function (_, i) {
      phases.children[i].className = "phase" + (i < reached ? " done" : done ? " skipped" : i === reached ? " active" : "");
    });

    var calls = 0, tokens = 0, runs = 0;
    items.forEach(function (r) {
      var f = r.facts || {};
      if (r.status === "started") { return; }
      if (r.stage === "model_call") { calls += 1; tokens += (Number(f.input_tokens) || 0) + (Number(f.output_tokens) || 0); }
      if (r.stage === "sandbox_run") { runs += 1; }
      // The machine's referee runs count as test runs.
      if ((r.stage === "test_checked" || r.stage === "fix_tested") && onMachine(r)) { runs += 1; }
    });
    document.getElementById("s-calls").textContent = calls;
    document.getElementById("s-tokens").textContent = tokens.toLocaleString();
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
    failure.hidden = none || !red || !(red.facts || {}).failure;
    failure.textContent = failure.hidden ? "" : (red.facts || {}).failure;
    if (none) { return; }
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
      t.children[1].textContent = big || (mark === "wait" ? "Working" : "Waiting");
      t.children[2].textContent = title;
      t.children[3].textContent = text || "";
    }
    tile(0, test || red ? "red" : "", test ? "Fails" : red ? "Fails, checking" : null,
      test ? "The defect is shown by a test" : red ? "The test failed on the current code; running it again to be sure" : "A test that shows the defect",
      test ? ((test.facts || {}).test_id || (test.facts || {}).test_path || "") + " fails on the current code." : "It must fail on the current code, for the reason the ticket gives.");
    tile(1, green ? (green.status === "done" ? "green" : "red") : "", green ? (green.status === "done" ? "Passes" : "Still fails") : null,
      green ? (green.status === "done" ? "The same test passes with the change" : "The test still fails with the change") : "A change that makes that test pass",
      green ? (onMachine(green) ? "Reported by the developer machine's referee (no AI); VisionIQ did not run it again." : "Checked in the sandbox on the changed code.") : null);
    tile(2, suite ? (suite.status === "done" ? "green" : "red") : "", suite ? words((suite.facts || {}).outcome) : held ? "Not run" : null,
      suite ? "Other tests" : "Other tests still pass",
      suite && (suite.facts || {}).cases != null ? count((suite.facts || {}).cases, "test") + " run" + (Number((suite.facts || {}).broken) ? ", " + (suite.facts || {}).broken + " broken by the change" : "")
        : held ? "Not run: the fix was held, so the full suite was skipped." : null);
    tile(3, pull ? "green" : held ? "red" : "", pull ? "PR " + pull : held ? "Held" : end ? words((end.facts || {}).verdict) : null,
      pull ? "Draft pull request opened for an engineer" : held ? "Held for an engineer, no pull request" : end ? "Result of the fix run" : "A draft pull request for an engineer to review",
      held ? count((held.facts || {}).problems, "problem") + " from the second-pass review, listed in the comment on the ticket."
        : end && list((end.facts || {}).reason_codes).length ? "Why: " + list((end.facts || {}).reason_codes).map(reason).join(", ") : null);
  }

  function part(id, kind, mark, sub) {
    var node = document.getElementById(id), cls = kind + (mark ? " " + mark : "");
    if (node.getAttribute("class") !== cls) { node.setAttribute("class", cls); }
    if (sub !== undefined) { node.querySelector(".ns").textContent = sub; }
  }
  function tick() {
    var until = isNaN(ended) ? Date.now() + skew : ended, s = Math.max(0, Math.round((until - began) / 1000));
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
        schedule(waiting ? 15000 : 3000);
      }
    }).catch(function () {
      status("warn", data ? "Offline" : "Not found", data ? "Connection lost; trying again" : "This run cannot be shown");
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
