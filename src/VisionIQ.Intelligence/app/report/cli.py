"""``python -m app.report.cli``: write the run report as report.html and report.json.

Read only: it queries the database and writes two files. Nothing is sent anywhere (how a report
is delivered is decision D11, which is open).

    python -m app.report.cli --out artifacts/report
    python -m app.report.cli --pair 117162=115838 --repo artifacts/repos/KIOSK_TVM
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from app.config import get_settings
from app.db import connect
from app.report.data import build, fetch
from app.report.render import render

DEFAULT_NOTE = (
    "These figures count every stored run. A ticket that was run several times is counted "
    "each time, so the totals describe runs, not distinct defects."
)


def parse_pair(text: str) -> tuple[str, str]:
    """``COPY=ORIGINAL``: a ticket VisionIQ worked on, and the ticket an engineer fixed."""
    copy, _, original = text.partition("=")
    if not copy.strip() or not original.strip():
        raise argparse.ArgumentTypeError(
            "a pair is written COPY=ORIGINAL, for example 117162=115838"
        )
    return copy.strip(), original.strip()


def commit_dates(repository: Path, shas: Sequence[str]) -> dict[str, str]:
    """When each commit was authored, in UTC, read from a local clone. A commit the clone does
    not have is left out: its date is then reported as not stored."""
    dates: dict[str, str] = {}
    for sha in shas:
        # Stored ids come from synced data: only a hex commit id reaches git, never an option.
        if not re.fullmatch(r"[0-9a-fA-F]{7,64}", sha):
            continue
        try:
            done = subprocess.run(
                ["git", "-C", str(repository), "log", "-1", "--format=%aI", sha, "--"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        stamp = done.stdout.strip()
        if done.returncode == 0 and stamp:
            dates[sha] = datetime.fromisoformat(stamp).astimezone(UTC).isoformat(timespec="seconds")
    return dates


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the VisionIQ run report (HTML and JSON).")
    parser.add_argument("--out", type=Path, default=Path("artifacts/report"), help="output folder")
    parser.add_argument(
        "--ticket", action="append", default=[], help="only this ticket id (repeatable)"
    )
    parser.add_argument(
        "--pair",
        action="append",
        default=[],
        type=parse_pair,
        metavar="COPY=ORIGINAL",
        help="compare a ticket VisionIQ fixed with the ticket an engineer fixed (repeatable)",
    )
    parser.add_argument(
        "--repo", type=Path, help="a local clone, to read the dates of linked commits"
    )
    parser.add_argument("--include-diff", action="store_true", help="include each proposed change")
    parser.add_argument(
        "--note", default=DEFAULT_NOTE, help="a line about the data, shown at the top"
    )
    parser.add_argument(
        "--example",
        action="store_true",
        help="render invented rows instead of reading the database (to show the layout)",
    )
    parser.add_argument(
        "--bucket",
        help="also upload each --ticket's report to this bucket, as a completed run would",
    )
    args = parser.parse_args(argv)

    if args.example:
        from app.report.example import (
            EXAMPLE_COMMIT_DATES,
            EXAMPLE_NOTE,
            EXAMPLE_PAIRS,
            example_raw,
        )

        report = build(
            example_raw(),
            pairs=EXAMPLE_PAIRS,
            commit_dates=EXAMPLE_COMMIT_DATES,
            include_diff=True,
            # A fixed moment: the committed example does not change each time it is rendered.
            generated_at=datetime(2026, 3, 9, 9, 0, tzinfo=UTC),
            source={"data": "invented example rows (app/report/example.py)"},
        )
        args.note = EXAMPLE_NOTE
    else:
        settings = get_settings()
        with connect(settings) as connection:
            connection.read_only = True
            raw = fetch(connection, [original for _, original in args.pair])
        shas = sorted({row["commit_sha"] for row in raw["original_links"] if row.get("commit_sha")})
        dates = commit_dates(args.repo, shas) if args.repo and shas else {}
        source = {"database": settings.db_name}
        if dates:
            source["commit dates"] = f"git history of {args.repo.name}"
        report = build(
            raw,
            pairs=args.pair,
            commit_dates=dates,
            include_diff=args.include_diff,
            tickets=args.ticket,
            source=source,
        )
        if args.bucket:
            if not args.ticket:
                parser.error(
                    "--bucket needs at least one --ticket: a report is uploaded per ticket"
                )
            from app.report.publish import ReportPublisher, gcs_upload

            publisher = ReportPublisher(
                lambda: connect(settings),
                gcs_upload(args.bucket),
                args.bucket,
                settings.report_prefix,
            )
            projects = {t["ticket_id"]: t["project_id"] for t in report["tickets"]}
            for ticket_id in args.ticket:
                written = publisher.publish(projects.get(ticket_id, "unknown"), ticket_id)
                sys.stdout.write(
                    f"Uploaded gs://{args.bucket}/{written}\n"
                    if written
                    else f"Upload of ticket {ticket_id} failed (see the log line above).\n"
                )
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8"
    )
    (args.out / "report.html").write_text(render(report, args.note), encoding="utf-8")
    card = report["scorecard"]
    sys.stdout.write(
        f"Report written to {args.out / 'report.html'} "
        f"({card['tickets']} ticket(s), {card['brief_runs']['value']} brief run(s), "
        f"{card['fix_runs']['value']} fix run(s)).\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
