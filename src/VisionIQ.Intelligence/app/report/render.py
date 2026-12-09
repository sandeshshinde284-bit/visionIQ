"""RPT-02 (S14-05, S14-09): the report as one static HTML file.

One self-contained page: no script, no external file, nothing fetched. It shows what
``app.report.data.build`` returned and adds no figure of its own. A status is printed as a word
as well as a colour, and a missing value is printed as missing.
"""

# ruff: noqa: E501  (HTML templates: a wrapped tag is harder to read than a long line)
from __future__ import annotations

from collections.abc import Mapping, Sequence
from html import escape
from typing import Any

# What a stored status means to a reader. A status not listed here is printed as stored.
_STATUS_WORDS = {
    "PASS": ("passed", "ok"),
    "FAIL": ("failed", "bad"),
    "NOT_RUN": ("not run", "unknown"),
    "NOT_APPLICABLE": ("not applicable", "unknown"),
    "NOT_MEASURED": ("not measured", "unknown"),
    "UNAVAILABLE": ("unavailable", "unknown"),
    "REVIEW_REQUIRED": ("needs review", "wait"),
    "INCONCLUSIVE": ("inconclusive", "unknown"),
    "VERIFIED": ("verified", "ok"),
    "BLOCKED": ("blocked", "bad"),
    "PUBLISHED": ("published", "ok"),
    "PARTIAL": ("partial", "wait"),
    "NO_RESULT_STORED": ("no result stored", "unknown"),
    "REPRODUCED": ("reproduced", "ok"),
    "NOT_REPRODUCED": ("not reproduced", "bad"),
    "FAIL_TARGET_SIGNATURE": ("failed as predicted", "ok"),
    "FAIL_DIFFERENT_SIGNATURE": ("failed for another reason", "bad"),
    "ENVIRONMENT_ERROR": ("could not run", "unknown"),
    "TIMEOUT": ("timed out", "unknown"),
    "FLAKY": ("flaky", "wait"),
    "published": ("opened", "ok"),
    "failed": ("failed", "bad"),
    "skipped": ("skipped", "unknown"),
    "pending": ("pending", "wait"),
}
_GATE_NAMES = {
    "reproduction": "Defect reproduced",
    "candidate_test": "Fix passes the test",
    "historical_regression": "Old tests still pass",
    "touched_suite": "Test suite",
    "performance": "Performance",
    "patch_policy": "Change within policy",
    "native_ci": "Repository CI",
    "human_review": "Human review",
}
_REASONS = {
    "local_proof_unchecked": "Tested by the automatic test check on the VisionIQ fix machine; an "
    "engineer confirms the change before merging",
    "local_fix_unavailable": "No VisionIQ fix machine produced a usable fix, and the cloud fixer "
    "is off",
    "local_fix_held": "The VisionIQ fix machine produced a fix; VisionIQ's second-pass review held it "
    "for an engineer",
    "local_fix_refused": "The VisionIQ fix machine produced a fix, but VisionIQ could not use it "
    "(the reason is listed first)",
    "reproduction_unavailable": "The model could not write a test that reproduces the defect",
    "reproduction_test_invalid": "The proposed test broke a rule and was not run",
    "reproduction_different_failure": "The test failed, but not for the predicted reason",
    "existing_test_contradicts_ticket": "An existing test fails with the fix and was named as "
    "expecting the defect: an engineer decides",
    "reproduction_partial": "The test does not cover every scenario of the ticket: the missing "
    "ones are not proven fixed",
    "existing_test_updated": "An existing test was updated to the ticket's behaviour, proven red "
    "before the fix and green with it: an engineer confirms",
    "reproduction_environment_error": "The test could not run in this environment",
    "reproduction_not_red": "The test passed on the unchanged code: nothing to fix",
    "scope_not_resolved": "No source file could be tied to the ticket",
    "llm_unavailable": "No model was available",
    "llm_budget_exhausted": "The run's model budget was used up",
    "fix_budget_exhausted": "The fix attempts were used up",
    "regression_failed": "The fix broke an existing test",
    "regression_inconclusive": "Existing tests could not be judged",
    "suite_inconclusive": "The test suite could not be judged",
    "ticket_not_readable": "The ticket was not readable in the knowledge base",
    "analysis_failed": "The run failed",
}

CSS = """
:root{--bg:#f6f7f9;--card:#fff;--ink:#1c2330;--soft:#5b6575;--line:#dfe3ea;--ok:#1a7f4b;
--okbg:#e3f4ea;--bad:#b3261e;--badbg:#fbe9e7;--wait:#8a5a00;--waitbg:#fdf1d6;--unk:#56606f;
--unkbg:#e9ecf1;--a:#2456c6;--b:#c2410c}
@media (prefers-color-scheme:dark){:root{--bg:#12151b;--card:#1b2029;--ink:#e7eaf0;
--soft:#a3adbd;--line:#2d3442;--ok:#62d394;--okbg:#17362a;--bad:#ff8a80;--badbg:#3d1d1b;
--wait:#f0c26a;--waitbg:#3a2f14;--unk:#aab3c2;--unkbg:#2a303b;--a:#7aa2ff;--b:#ff9d6c}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
main{max-width:1080px;margin:0 auto;padding:24px 16px 64px}
h1{font-size:26px;margin:0 0 4px}h2{font-size:20px;margin:36px 0 12px}
h3{font-size:16px;margin:20px 0 8px}p{margin:6px 0}.soft{color:var(--soft)}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;
margin:12px 0}.banner{border-left:4px solid var(--wait)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
.fig{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px}
.fig b{display:block;font-size:26px;line-height:1.2}.fig span{color:var(--soft);font-size:13px}
table{border-collapse:collapse;width:100%;font-size:14px}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--soft);font-weight:600}.num{text-align:right;font-variant-numeric:tabular-nums}
.scroll{overflow-x:auto}
.tag{display:inline-block;border-radius:999px;padding:1px 9px;font-size:12px;font-weight:600;
white-space:nowrap}.ok{color:var(--ok);background:var(--okbg)}
.bad{color:var(--bad);background:var(--badbg)}.wait{color:var(--wait);background:var(--waitbg)}
.unknown{color:var(--unk);background:var(--unkbg)}
.gates{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0}
.gate{border-radius:8px;padding:6px 9px;font-size:12px;min-width:118px}
.gate b{display:block;font-size:12px}.gate i{font-style:normal;opacity:.85}
.proof{border-left:3px solid var(--line);padding:2px 0 2px 10px;margin:8px 0}
code,.id{font-family:ui-monospace,Consolas,monospace;font-size:12px;word-break:break-all}
details{margin:4px 0}summary{cursor:pointer;color:var(--soft);font-size:13px}
.bar{height:16px;border-radius:4px;min-width:3px}.bar.a{background:var(--a)}
.bar.b{background:var(--b)}.track{background:var(--unkbg);border-radius:4px}
.row{display:grid;grid-template-columns:120px 1fr 150px;gap:10px;align-items:center;margin:4px 0}
.row span:last-child{text-align:right;font-variant-numeric:tabular-nums}
.row.wide{grid-template-columns:230px 1fr 90px}
pre{overflow-x:auto;background:var(--unkbg);padding:10px;border-radius:8px;font-size:12px}
ul{margin:6px 0;padding-left:20px}
.top{display:flex;gap:12px;align-items:baseline;flex-wrap:wrap;padding:4px 0 14px;
border-bottom:1px solid var(--line);margin-bottom:18px}.top b{font-size:20px;color:var(--a)}
.hero{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:22px;
margin:0 0 18px}.hero h2{margin:2px 0 8px;font-size:21px}
.eyebrow{margin:0;color:var(--soft);font-size:12px;letter-spacing:.06em;text-transform:uppercase}
.lead{font-size:16px;margin:0 0 16px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px}
.tile{border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.tile h3{margin:0 0 8px;font-size:13px;color:var(--soft);font-weight:600}
.tile p{margin:8px 0 0;font-size:13px}
details.more{background:var(--card);border:1px solid var(--line);border-radius:10px;
padding:10px 14px;margin:10px 0}details.more>summary{font-size:14px;color:var(--ink);
font-weight:600}
@media (max-width:640px){.hero{padding:16px}.lead{font-size:15px}.row{grid-template-columns:86px 1fr 96px}.row.wide{grid-template-columns:120px 1fr 64px}h1{font-size:22px}}
"""


def duration(milliseconds: Any) -> str:
    """A length of time in the largest two units that matter: "11 min 22 s", "1 d 11 h"."""
    if milliseconds is None:
        return "not recorded"
    seconds = round(float(milliseconds) / 1000)
    if seconds < 1:
        return f"{int(float(milliseconds))} ms"
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days} d {hours} h"
    if hours:
        return f"{hours} h {minutes} min"
    if minutes:
        return f"{minutes} min {secs} s"
    return f"{secs} s"


def _text(value: Any, missing: str = "not recorded") -> str:
    return escape(str(value)) if value not in (None, "") else f'<span class="soft">{missing}</span>'


def _tag(status: Any) -> str:
    word, style = _STATUS_WORDS.get(str(status), (str(status).replace("_", " ").lower(), "unknown"))
    if status in (None, ""):
        word, style = "not recorded", "unknown"
    return f'<span class="tag {style}">{escape(word)}</span>'


def _ids(run_ids: Sequence[str], label: str = "run") -> str:
    """The run ids behind a figure: every number can be traced to its rows."""
    if not run_ids:
        return ""
    plural = label if len(run_ids) == 1 else label + "s"
    listed = "<br>".join(f'<span class="id">{escape(i)}</span>' for i in run_ids)
    return f"<details><summary>{len(run_ids)} {plural}</summary>{listed}</details>"


def _figure(label: str, figure: Mapping[str, Any]) -> str:
    return (
        f'<div class="fig"><b>{figure["value"]}</b><span>{escape(label)}</span>'
        f"{_ids(figure['run_ids'])}</div>"
    )


def _counts_table(
    title: str, counts: Mapping[str, Mapping[str, Any]], words: Mapping[str, str]
) -> str:
    if not counts:
        return f'<p class="soft">{escape(title)}: none recorded.</p>'
    rows = "".join(
        f"<tr><td>{escape(words.get(name, name))}<br><code>{escape(name)}</code></td>"
        f'<td class="num">{item["value"]}</td><td>{_ids(item["run_ids"])}</td></tr>'
        for name, item in sorted(counts.items(), key=lambda kv: -kv[1]["value"])
    )
    return (
        f'<div class="scroll"><table><tr><th>{escape(title)}</th><th class="num">Runs</th>'
        f"<th>Traced to</th></tr>{rows}</table></div>"
    )


def _bar(value: float, top: float) -> str:
    """A bar for a count. Zero draws nothing: a minimum width would show a run that is not there."""
    return f'<div class="bar a" style="width:{100 * value / top:.1f}%"></div>' if value else ""


def _scorecard(card: Mapping[str, Any]) -> str:
    time = card["time_to_brief_ms"]
    top = max((step["value"] for step in card["funnel"]), default=0) or 1
    funnel = "".join(
        f'<div class="row wide"><span>{escape(step["step"])}</span><div class="track">'
        f"{_bar(step['value'], top)}</div>"
        f"<span>{step['value']} run{'' if step['value'] == 1 else 's'}</span></div>"
        f"{_ids(step['run_ids'])}"
        for step in card["funnel"]
    )
    models = "".join(
        f"<tr><td><code>{escape(name)}</code></td><td class='num'>{use['calls']}</td>"
        f"<td class='num'>{use['failed_calls']}</td><td class='num'>{use['input_tokens']:,}</td>"
        f"<td class='num'>{use['output_tokens']:,}</td></tr>"
        for name, use in card["models"].items()
    )
    ratings = card["advice_ratings"]
    rated = (
        ", ".join(f"{escape(k)}: {v}" for k, v in sorted(ratings["by_disposition"].items()))
        if ratings["total"]
        else "none recorded"
    )
    brief_time = (
        f"median {duration(time['median'])}, longest {duration(time['max'])} "
        f"({time['runs']} posted brief{'' if time['runs'] == 1 else 's'})"
        if time["runs"]
        else "no posted brief recorded"
    )
    return f"""
<h2>Scorecard</h2>
<div class="grid">
  <div class="fig"><b>{card["tickets"]}</b><span>Tickets with stored runs</span></div>
  {_figure("Brief runs", card["brief_runs"])}
  {_figure("Briefs posted on the ticket", card["briefs_posted"])}
  {_figure("Briefs written with a search down", card["briefs_with_search_down"])}
  {_figure("Fix runs", card["fix_runs"])}
  {_figure("Fixes proven: red, then green", card["fixes_proven_red_to_green"])}
</div>
<div class="card"><h3>From a fix run to a pull request</h3>{funnel}
<p class="soft">Each bar counts fix runs, not tickets. A ticket run several times is counted
each time.</p></div>
<div class="card"><h3>How fix runs ended</h3>
{_counts_table("Verdict", card["fixes_by_verdict"], {})}
<h3>Why fix runs stopped</h3>
{_counts_table("Reason", card["fix_stop_reasons"], _REASONS)}
<p class="soft">A run that stops gives its reason and changes nothing. One run can give more
than one reason.</p></div>
<div class="card"><h3>Briefs</h3>
{_counts_table("State", card["briefs_by_state"], {})}
<p>Time from pickup to the brief on the ticket: {escape(brief_time)}.</p>
<p>Advice ratings by engineers: {rated}.</p></div>
<div class="card"><h3>Model calls</h3><div class="scroll"><table>
<tr><th>Model</th><th class="num">Calls</th><th class="num">Failed</th>
<th class="num">Input tokens</th><th class="num">Output tokens</th></tr>
{models or '<tr><td colspan="5" class="soft">No model call recorded.</td></tr>'}
</table></div><p class="soft">Token counts as recorded per call. No cost is shown: prices are
not stored.</p></div>"""


def _comparison(item: Mapping[str, Any]) -> str:
    original, own = item["original"], item["visioniq"]
    blocks = []
    for measure in item["measures"]:
        values = [v for v in (measure["original_ms"], measure["visioniq_ms"]) if v]
        top = max(values, default=1)

        def line(name: str, value: Any, basis: str, style: str, top: float = top) -> str:
            bar = (
                f'<div class="bar {style}" style="width:{max(100 * value / top, 0.4):.2f}%"></div>'
                if value
                else ""
            )
            shown = duration(value) if value is not None else "not reached"
            return (
                f'<div class="row"><span>{name}</span><div class="track">{bar}</div>'
                f"<span>{escape(shown)}</span></div>"
                f'<p class="soft" style="margin:0 0 6px 130px">{escape(basis)}</p>'
            )

        blocks.append(
            f"<h3>{escape(measure['label'])}</h3>"
            + line("Engineer", measure["original_ms"], measure["original_basis"], "b")
            + line("VisionIQ", measure["visioniq_ms"], measure["visioniq_basis"], "a")
        )
    events = "".join(
        f"<tr><td>{_text(step['at'])}</td><td>Ticket {escape(original['ticket_id'])} "
        f"moved to {_text(step['state'])}</td></tr>"
        for step in original["transitions"]
    )
    events += "".join(
        f"<tr><td>{_text(pr['at'])}</td><td>Pull request {escape(str(pr['pull_request_id']))} "
        f"recorded as {_text(pr['status'])}</td></tr>"
        for pr in original["pull_requests"]
    )
    events += "".join(
        f"<tr><td>{_text(c['authored_at'], 'date not stored')}</td><td>Linked commit "
        f"<code>{escape(c['sha'][:12])}</code></td></tr>"
        for c in original["commits"]
    )
    usage = own["model"]
    own_rows = [
        (
            "Verified fix run",
            f'<span class="id">{_text(own["verified_run_id"], "none stored")}</span>',
        ),
        ("Brief run it followed", f'<span class="id">{_text(own["brief_run_id"])}</span>'),
        ("Started", _text(own["started_at"])),
        ("Fix run completed", _text(own["fix_completed_at"])),
        ("Fix run duration", escape(duration(own["fix_total_ms"]))),
        (
            "Model calls in the fix run",
            f"{usage['calls']} ({usage['input_tokens']:,} input and "
            f"{usage['output_tokens']:,} output tokens)"
            if usage
            else '<span class="soft">not recorded</span>',
        ),
        (
            "Earlier fix runs on this ticket",
            f"{own['fix_runs_before_the_verified_one']['value']}"
            f"{_ids(own['fix_runs_before_the_verified_one']['run_ids'])}",
        ),
        ("Pull request opened", "yes" if own["pull_request_opened"] else "no"),
    ]
    missing = ""
    if not original["found"]:
        missing += f'<p class="tag bad">No history of ticket {escape(original["ticket_id"])} is stored.</p>'
    if not own["verified_run_id"]:
        missing += (
            f'<p class="tag unknown">No verified fix run of ticket {escape(own["ticket_id"])} '
            "is stored: VisionIQ's side cannot be measured.</p>"
        )
    notes = "".join(f"<li>{escape(note)}</li>" for note in item["notes"])
    scope = item["scope"]
    engineer = scope["engineer_changed_files"]
    if engineer:
        both, named = scope["changed_by_both"], scope["predicted_and_fixed_by_engineer"]
        where = (
            "<h3>Where it was fixed: the engineer's files beside VisionIQ's</h3>"
            f'<p><span class="tag {"ok" if both else "unknown"}">VisionIQ\'s fix changed '
            f"{len(both)} of the engineer's {len(engineer)} file(s)</span> "
            f'<span class="tag {"ok" if named else "unknown"}">the brief named {len(named)} of '
            "them</span></p>"
            + _file_rows(
                [
                    ("Changed by the engineer", engineer),
                    ("Named by VisionIQ's brief", scope["brief_predicted_files"]),
                    ("Changed by VisionIQ's fix", scope["visioniq_changed_files"]),
                ]
            )
            + '<p class="soft">From the change sets stored for the pull requests linked to ticket '
            f"{escape(item['original_ticket'])}. Paths only: the same file is not the same change."
            "</p>"
        )
    else:
        where = (
            '<p class="soft">The files the engineer changed are not stored for the pull requests '
            f"linked to ticket {escape(item['original_ticket'])}.</p>"
        )
    return f"""
<div class="card"><h3>Ticket {escape(item["benchmark_ticket"])} (VisionIQ) and ticket
{escape(item["original_ticket"])} (fixed earlier by an engineer)</h3>{missing}
{"".join(blocks)}
{where}
<p class="soft">Bars within one measure share a scale. A bar too short to see is drawn at a
minimum width; read the figure beside it.</p>
<h3>What this comparison does not show</h3><ul>{notes}</ul>
<details><summary>The engineer's recorded timeline</summary><div class="scroll"><table>
<tr><th>When (UTC)</th><th>Recorded event</th></tr>{events}</table></div></details>
<details><summary>VisionIQ's recorded run</summary><div class="scroll"><table>
{"".join(f"<tr><th>{escape(k)}</th><td>{v}</td></tr>" for k, v in own_rows)}
</table></div></details></div>"""


def _proof(fix: Mapping[str, Any]) -> str:
    """Red, green, nothing broken: the three steps that prove a fix, each traced to its runs."""
    proof = fix["proof"]
    if not fix["executions"]:
        return ""

    def step(number: int, label: str, ids: Sequence[str], style: str, word: str) -> str:
        traced = ", ".join(ids)
        return (
            f'<div class="gate {style}"><b>{number}. {escape(label)}</b><i>{escape(word)}</i>'
            f"{'<br><code>' + escape(traced) + '</code>' if traced else ''}</div>"
        )

    kept, broke = proof["existing_passed"], proof["existing_not_passed"]
    existing = (
        step(3, "Old tests on the fix", broke, "bad", f"{len(broke)} did not pass")
        if broke
        else step(3, "Old tests on the fix", kept, "ok", f"{len(kept)} passed")
        if kept
        else step(3, "Old tests on the fix", [], "unknown", "none replayed")
    )
    # The same verdict as the run: red, then green on the VisionIQ fix machine is not verified.
    headline = (
        '<span class="tag ok">verified: red, then green, nothing broken</span>'
        if proof["proven"] and fix["verdict"] == "VERIFIED"
        else '<span class="tag wait">red, then green on the VisionIQ fix machine</span>'
        if proof["proven"]
        else '<span class="tag unknown">not proven by tests</span>'
    )
    return (
        f'<div class="proof"><p>{headline}</p><div class="gates">'
        + step(
            1,
            "Failed on the old code",
            proof["red"],
            "ok" if proof["red"] else "unknown",
            "as predicted" if proof["red"] else "not shown",
        )
        + step(
            2,
            "Passed on the fix",
            proof["green"],
            "ok" if proof["green"] else "unknown",
            "passed" if proof["green"] else "not shown",
        )
        + existing
        + "</div></div>"
    )


def _file_rows(columns: Sequence[tuple[str, Sequence[str]]]) -> str:
    """One row per file, a mark per column: where each list named it."""
    files = sorted({path for _, paths in columns for path in paths})
    head = "".join(f"<th>{escape(name)}</th>" for name, _ in columns)
    yes, no = '<td><span class="tag ok">yes</span></td>', '<td class="soft">no</td>'
    rows = "".join(
        f"<tr><td><code>{escape(path)}</code></td>"
        + "".join(yes if path in paths else no for _, paths in columns)
        + "</tr>"
        for path in files
    )
    return f'<div class="scroll"><table><tr><th>File</th>{head}</tr>{rows}</table></div>'


def _scope_card(check: Mapping[str, Any]) -> str:
    """Did VisionIQ look in the right place? The brief's files beside the fix's."""
    if not check["predicted_files"] and not check["changed_files"]:
        return ""
    hits = check["predicted_and_changed"]
    verdict = (
        f'<span class="tag ok">the brief named {len(hits)} of the files the fix changed</span>'
        if hits
        else '<span class="tag unknown">no file both named by the brief and changed</span>'
    )
    return (
        '<div class="card"><h3>Did it look in the right place?</h3>'
        f"<p>{verdict}</p>"
        + _file_rows(
            [
                ("Named by the brief", check["predicted_files"]),
                ("Changed by VisionIQ's fix", check["changed_files"]),
            ]
        )
        + '<p class="soft">Brief <span class="id">'
        + _text(check["brief_run_id"], "none")
        + '</span>, fix <span class="id">'
        + _text(check["fix_run_id"], "none")
        + "</span> ("
        + _text(check["fix_verdict"], "no verdict")
        + "). Paths only; matching a file does not prove the change in it is right.</p></div>"
    )


def _gates(fix: Mapping[str, Any]) -> str:
    if not fix["gates"]:
        return '<p class="soft">No checks stored for this run.</p>'
    boxes = []
    for gate in fix["gates"]:
        word, style = _STATUS_WORDS.get(
            str(gate["status"]), (str(gate["status"]).lower(), "unknown")
        )
        traced = ", ".join(gate["execution_ids"])
        boxes.append(
            f'<div class="gate {style}" title="{escape(str(gate["detail"] or ""))}">'
            f"<b>{escape(_GATE_NAMES.get(gate['name'], str(gate['name'])))}</b>"
            f"<i>{escape(word)}{'' if gate['required'] else ' (optional)'}</i>"
            f"{'<br><code>' + escape(traced) + '</code>' if traced else ''}</div>"
        )
    return f'<div class="gates">{"".join(boxes)}</div>'


def _replayed(regression: Mapping[str, Any] | None) -> str:
    """Related old tests replayed on the fix; none found is said as such, never as a pass."""
    if not regression or not regression["tests"]:
        return "Related old tests: none found for this area."
    return f"Related old tests replayed: {regression['tests']} ({_tag(regression['status'])})"


def _fix_run(fix: Mapping[str, Any]) -> str:
    if fix["result"] != "STORED":
        return (
            f'<div class="card"><p>{_tag("NO_RESULT_STORED")} Fix run '
            f'<span class="id">{escape(fix["run_id"])}</span>, requested {_text(fix["requested_at"])}, '
            f"run status {_text(fix['run_status'])}. Nothing can be said about its outcome.</p></div>"
        )
    reasons = "".join(
        f"<li>{escape(_REASONS.get(code, code))} <code>{escape(code)}</code></li>"
        for code in fix["reason_codes"]
    )
    patch = fix["patch"]
    changed = ""
    if patch:
        files = "".join(
            f"<tr><td><code>{_text(item['path'])}</code></td><td>{_text(item['change'])}</td>"
            f"<td class='num'>+{item['added_lines'] or 0}</td>"
            f"<td class='num'>-{item['removed_lines'] or 0}</td></tr>"
            for item in patch["files"]
        )
        changed = (
            f"<h3>What it changed</h3><p>{_text(patch['summary'])}</p>"
            f"<p class='soft'>Stated cause: {_text(patch['cause'])}</p>"
            f'<div class="scroll"><table><tr><th>File</th><th>Change</th><th class="num">Added</th>'
            f'<th class="num">Removed</th></tr>{files}</table></div>'
        )
        if patch["diff"]:
            changed += f"<details><summary>The change</summary><pre>{escape(patch['diff'])}</pre></details>"
    test = fix["test"]
    tested = (
        f"<p>Test written: <code>{_text(test['test_id'])}</code> in <code>{_text(test['path'])}</code></p>"
        if test
        else '<p class="soft">No reproduction test stored.</p>'
    )
    if fix["failure_signature"]:
        tested += f"<p class='soft'>It failed on the unchanged code with: {escape(fix['failure_signature'])}</p>"
    executions = "".join(
        f"<tr><td><code>{_text(run['execution_id'])}</code></td><td>{_text(run['purpose'])}</td>"
        f"<td>{_text(run['code'])}</td><td>{_tag(run['outcome'])}</td>"
        f"<td class='num'>{escape(duration(run['duration_ms']))}</td></tr>"
        for run in fix["executions"]
    )
    pull_request = fix["pull_request"]
    delivered = (
        f"<p>Draft pull request: {_tag(pull_request['status'])} "
        f"{_text(pull_request['pull_request_id'], '')} "
        f"{'reason <code>' + escape(str(pull_request['reason'])) + '</code>' if pull_request['reason'] else ''}</p>"
        if pull_request
        else '<p class="soft">No pull request record for this run.</p>'
    )
    usage = fix["model"]
    return f"""
<div class="card"><p>{_tag(fix["verdict"])} Fix run <span class="id">{escape(fix["run_id"])}</span>
<span class="soft">requested {_text(fix["requested_at"])}, took {escape(duration(fix["total_ms"]))}</span></p>
{_proof(fix)}
{_gates(fix)}
{"<ul>" + reasons + "</ul>" if reasons else ""}
<details><summary>Details of this run</summary>
<h3>What it verified</h3>{tested}
<p>Reproduction: {_tag(fix["reproducibility"])} {_replayed(fix["regression"])}</p>
{changed or '<p class="soft">No change was proposed in this run.</p>'}
{delivered}
<h3>Test executions</h3><div class="scroll"><table><tr><th>Id</th><th>Purpose</th><th>Code</th>
<th>Outcome</th><th class="num">Time</th></tr>
{executions or '<tr><td colspan="5" class="soft">No test was executed.</td></tr>'}</table></div>
<p class="soft">Model calls: {usage["calls"]} ({usage["failed_calls"]} failed),
{usage["input_tokens"]:,} input and {usage["output_tokens"]:,} output tokens.
Baseline <code>{_text(fix["base_sha"])}</code>.</p>
</details></div>"""


def _ticket(ticket: Mapping[str, Any]) -> str:
    summary = ticket["summary"]
    briefs = "".join(
        f"<tr><td>{_text(brief['requested_at'])}<br><span class='id'>{escape(brief['run_id'])}</span></td>"
        f"<td>{_tag(brief['state'] or brief['result'])}</td><td>{_text(brief['risk_band'])}</td>"
        f"<td class='num'>{_text(brief['advice_items'])}</td>"
        f"<td class='num'>{_text(brief['evidence_items'])}</td>"
        f"<td class='num'>{len(brief['predicted_files'])}</td>"
        f"<td>{'<span class="tag wait">search down</span>' if brief['search_degraded'] else ''}</td>"
        f"<td>{_tag(brief['publication']['status']) if brief['publication'] else _tag(None)}"
        f"{'<br>' + escape(duration(brief['publication']['time_to_brief_ms'])) if brief['publication'] and brief['publication']['time_to_brief_ms'] is not None else ''}</td></tr>"
        for brief in ticket["brief_runs"]
    )
    return f"""
<h2>Ticket {escape(ticket["ticket_id"])}</h2>
<p>{_text(ticket["title"], "title not stored")}</p>
<div class="grid">
  {_figure("Brief runs", summary["brief_runs"])}
  {_figure("Briefs posted", summary["briefs_posted"])}
  {_figure("Fix runs", summary["fix_runs"])}
  {_figure("Defect reproduced", summary["reproduced"])}
  {_figure("Fix verified", summary["verified"])}
  {_figure("Pull requests opened", summary["pull_requests_opened"])}
</div>
<div class="card"><h3>What it found: briefs</h3><div class="scroll"><table>
<tr><th>Run</th><th>State</th><th>Risk</th><th class="num">Advice</th><th class="num">Evidence</th>
<th class="num">Files predicted</th><th>Search</th><th>On the ticket</th></tr>
{briefs or '<tr><td colspan="8" class="soft">No brief run stored.</td></tr>'}</table></div></div>
{_scope_card(ticket["scope_check"])}
<h3>What it changed and verified: fix runs</h3>
{"".join(_fix_run(fix) for fix in ticket["fix_runs"]) or '<p class="soft">No fix run stored.</p>'}"""


def _headline_runs(ticket: Mapping[str, Any]) -> tuple[Any, Any]:
    """The runs a reader asks about: the latest stored brief, and the verified fix (else the
    latest stored one)."""
    briefs = [b for b in ticket["brief_runs"] if b["result"] == "STORED"]
    fixes = [f for f in ticket["fix_runs"] if f["result"] == "STORED"]
    fix = next((f for f in reversed(fixes) if f["verdict"] == "VERIFIED"), None)
    return (briefs[-1] if briefs else None), (fix or (fixes[-1] if fixes else None))


def _tile(title: str, status: str, lines: Sequence[str]) -> str:
    body = "".join(f"<p>{line}</p>" for line in lines if line)
    return f'<div class="tile"><h3>{escape(title)}</h3>{status}{body}</div>'


def _summary(ticket: Mapping[str, Any]) -> str:
    """One screen: what VisionIQ said, whether it proved it, where it looked, what it delivered."""
    brief, fix = _headline_runs(ticket)
    check = ticket["scope_check"]
    publication = brief["publication"] if brief else None
    posted = bool(
        publication and publication["status"] == "published" and publication["mode"] == "ado"
    )
    pull_request = fix["pull_request"] if fix else None
    opened = bool(
        pull_request and pull_request["status"] == "published" and pull_request["mode"] == "ado"
    )
    proof = fix["proof"] if fix else None

    said = (
        "posted a brief on the ticket"
        if posted
        else "wrote a brief (not posted)"
        if brief
        else "has written no brief yet"
    )
    if not fix:
        did = "has not run a fix"
    elif proof["proven"] and fix["verdict"] == "VERIFIED":
        did = "proved the defect and a fix: red, then green, nothing broken"
    elif proof["proven"]:
        did = "showed the defect and a fix with tests (red, then green), but did not verify the fix"
    elif fix["reproducibility"] == "REPRODUCED":
        did = "reproduced the defect, but its fix is not proven"
    else:
        reason = fix["reason_codes"][0] if fix["reason_codes"] else "no reason stored"
        did = f"could not prove the defect ({_REASONS.get(reason, reason)})"
    delivered = (
        f"opened pull request {pull_request['pull_request_id']}"
        if opened
        else "opened no pull request"
    )
    sentence = f"VisionIQ {said}, {did}, and {delivered}."

    brief_tile = _tile(
        "What it said",
        _tag(brief["state"]) if brief else _tag(None),
        [
            f"{brief['advice_items'] or 0} advice item(s), {brief['evidence_items'] or 0} "
            "piece(s) of evidence"
            if brief
            else "",
            f"On the ticket {escape(duration(publication['time_to_brief_ms']))} after pickup"
            if posted and publication["time_to_brief_ms"] is not None
            else "",
        ],
    )
    if proof:
        steps = [
            ("Failed on the old code", bool(proof["red"])),
            ("Passed on the fix", bool(proof["green"])),
            (
                "Old tests still pass",
                bool(proof["existing_passed"]) and not proof["existing_not_passed"],
            ),
        ]
        proof_lines = [
            f'<span class="tag {"ok" if ok else "unknown"}">{"yes" if ok else "no"}</span> '
            f"{escape(label)}"
            for label, ok in steps
        ]
        proof_status = (
            '<span class="tag ok">verified</span>'
            if proof["proven"] and fix["verdict"] == "VERIFIED"
            else '<span class="tag wait">for an engineer to confirm</span>'
            if proof["proven"]
            else '<span class="tag unknown">not proven</span>'
        )
    else:
        proof_lines, proof_status = ["No fix run stored."], _tag(None)
    hits, changed = check["predicted_and_changed"], check["changed_files"]
    named = len(check["predicted_files"])
    scope_tile = _tile(
        "Where it looked",
        f'<span class="tag {"ok" if hits else "unknown"}">'
        f"{len(hits)} of {len(changed)} changed file(s) named</span>"
        if changed
        else '<span class="tag unknown">nothing to compare</span>',
        [
            f"The brief named {named} file(s); the fix changed {len(changed)}, "
            f"and {len(hits)} of those {'was' if len(hits) == 1 else 'were'} among them."
            if hits
            else "The brief and the fix name no common file."
            if changed
            else "No fix changed a file yet.",
            ", ".join(f"<code>{escape(path)}</code>" for path in changed[:3])
            + (" ..." if len(changed) > 3 else ""),
        ],
    )
    delivered_tile = _tile(
        "What it delivered",
        '<span class="tag ok">pull request</span>'
        if opened
        else '<span class="tag unknown">no pull request</span>',
        [
            "Brief posted on the ticket" if posted else "No brief posted on the ticket",
            f"Pull request {escape(str(pull_request['pull_request_id']))}, "
            f"{'verified fix' if fix['verdict'] == 'VERIFIED' else 'draft: checks still open'}"
            if opened
            else (
                f"Reason: <code>{escape(str(pull_request['reason']))}</code>"
                if pull_request and pull_request["reason"]
                else ""
            ),
        ],
    )
    title = _text(ticket["title"], "title not stored")
    return f"""
<section class="hero">
<p class="eyebrow">Ticket {escape(ticket["ticket_id"])}</p>
<h2>{title}</h2>
<p class="lead">{escape(sentence)}</p>
<div class="tiles">{brief_tile}{_tile("Did it prove it?", proof_status, proof_lines)}
{scope_tile}{delivered_tile}</div>
</section>"""


def render(report: Mapping[str, Any], note: str = "") -> str:
    """The whole report as one HTML document."""
    provenance = report["provenance"]
    source = ", ".join(
        f"{escape(str(k))}: {escape(str(v))}" for k, v in provenance["source"].items()
    )
    rows = ", ".join(f"{escape(k)} {v}" for k, v in provenance["rows_read"].items())
    comparisons = "".join(_comparison(item) for item in report["comparisons"])
    pairs = (
        "<h2>Time to a fix, beside an engineer's</h2>"
        '<p class="soft">For a ticket that copies a defect an engineer already fixed, the recorded '
        "history of both is shown side by side.</p>" + comparisons
        if comparisons
        else ""
    )
    banner = (
        f'<div class="card banner"><b>About this data.</b> {escape(note)}</div>' if note else ""
    )
    tickets = report["tickets"]
    summaries = "".join(_summary(ticket) for ticket in tickets) or (
        '<p class="soft">No ticket has a stored run yet.</p>'
    )
    details = "".join(
        f"<details class='more'><summary>All runs of ticket {escape(ticket['ticket_id'])} "
        f"({len(ticket['brief_runs'])} brief, {len(ticket['fix_runs'])} fix)</summary>"
        f"{_ticket(ticket)}</details>"
        for ticket in tickets
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>VisionIQ run report</title><style>{CSS}</style></head><body><main>
<header class="top"><b>VisionIQ</b><span>Defect intelligence report</span>
<span class="soft">{_text(provenance["generated_at"])}</span></header>
{banner}
{summaries}
{pairs}
{details}
<details class="more"><summary>Overall numbers</summary>{_scorecard(report["scorecard"])}</details>
<details class="more"><summary>Where this report comes from</summary>
<div class="card"><p>{escape(provenance["written_by"])}.</p>
<p>Source: {source or '<span class="soft">not recorded</span>'}</p>
<p>Rows read: {rows}</p>
<p>Fingerprint of the report data (SHA-256): <code>{escape(provenance["content_sha256"])}</code></p>
<p class="soft">The same data is written beside this file as report.json. This page is a
static export. It does not replace the run history: it is one reading of it, at one moment.
Every figure opens to the run ids it was counted from.</p></div></details>
</main></body></html>
"""
