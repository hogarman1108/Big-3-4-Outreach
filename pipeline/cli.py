"""Command line entry point.

  python -m pipeline.cli init
  python -m pipeline.cli process-check FINDINGS.json   # records evidence, applies rules, writes report

FINDINGS.json lives in BIG34_DATA_DIR (never in the repo). Format:
[{"name": "...", "firm_listed": "...", "firm": "KPMG"|null, "title": "..."|null,
  "office_city": ..., "office_state": ..., "is_former": false, "identity_confident": true,
  "current_evidence_date": "YYYY-MM-DD"|null, "flags": "...",
  "evidence": [{"claim": "...", "value": "...", "url": "...", "kind": "...",
                "strength": "primary|secondary|weak", "date": "YYYY-MM-DD"|null}]}]
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from . import db
from .config import data_dir, load_config
from .names import person_key
from .rules import Step1Facts, evaluate


def cmd_init(_args) -> None:
    path = data_dir() / "pipeline.db"
    db.init(path)
    print(f"database ready: {path}")


def cmd_process_check(args) -> None:
    cfg = load_config()
    path = data_dir() / "pipeline.db"
    db.init(path)
    findings = json.loads(Path(args.findings).read_text())
    today = date.fromisoformat(args.today) if args.today else date.today()
    rows = []
    with db.connect(path) as con:
        for f in findings:
            key = person_key(f["name"], f.get("firm_listed"))
            db.upsert_person(con, person_key=key, full_name=f["name"], firm_listed=f.get("firm_listed"),
                             batch="process-check", never_upload=True,
                             firm_found=f.get("firm"), title_found=f.get("title"),
                             office_city=f.get("office_city"), office_state=f.get("office_state"))
            for e in f.get("evidence", []):
                db.add_evidence(con, key, claim=e["claim"], value=e.get("value"), source_url=e["url"],
                                source_kind=e["kind"], strength=e["strength"], source_date=e.get("date"))
            ced = f.get("current_evidence_date")
            facts = Step1Facts(firm=f.get("firm"), title=f.get("title"), office_state=f.get("office_state"),
                               is_former=f.get("is_former", False), identity_confident=f.get("identity_confident", True),
                               current_evidence_date=date.fromisoformat(ced) if ced else None)
            res = evaluate(facts, cfg, today)
            prev = db.latest_decision(con, key, "step1")
            if not prev or (prev["decision"], prev["reason_code"]) != (res.decision, res.reason_code):
                db.add_decision(con, key, stage="step1", decision=res.decision, reason_code=res.reason_code,
                                reason=res.reason, flags=f.get("flags"))
            rows.append((f, res))
    out = data_dir() / "process_check_report.md"
    out.write_text(render(rows, today))
    print(f"report: {out}")
    for f, res in rows:
        print(f"  {f['name']:<28} {res.decision:<20} {res.reason_code}")


def render(rows, today: date) -> str:
    lines = [f"# 12-name process check ({today.isoformat()})", "",
             "PRIVATE. Contains names. Do not commit or share outside Hogar Management.", "",
             "| Name | Listed | Found firm | Title found | Office | Decision | Reason | Flags |",
             "|---|---|---|---|---|---|---|---|"]
    for f, r in rows:
        office = ", ".join(x for x in [f.get("office_city"), f.get("office_state")] if x) or "unknown"
        lines.append(f"| {f['name']} | {f.get('firm_listed') or ''} | {f.get('firm') or 'not found'} | "
                     f"{f.get('title') or 'not found'} | {office} | **{r.decision}** | {r.reason} | {f.get('flags') or ''} |")
    lines += ["", "## Sources", ""]
    for f, _ in rows:
        lines.append(f"**{f['name']}**")
        for e in f.get("evidence", []) or [{"claim": "none", "value": "No usable source found", "url": "", "kind": "", "strength": ""}]:
            d = f" ({e['date']})" if e.get("date") else ""
            link = f" [{e['kind']}, {e['strength']}]({e['url']})" if e.get("url") else ""
            lines.append(f"- {e['claim']}: {e.get('value')}{d}{link}")
        lines.append("")
    return "\n".join(lines)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="pipeline")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init").set_defaults(fn=cmd_init)
    pc = sub.add_parser("process-check")
    pc.add_argument("findings")
    pc.add_argument("--today")
    pc.set_defaults(fn=cmd_process_check)
    args = p.parse_args(argv)
    args.fn(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
