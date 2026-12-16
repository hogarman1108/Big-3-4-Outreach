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


def cmd_candidates(args) -> None:
    from .candidates import build, summary_table
    cfg = load_config()
    today = date.fromisoformat(args.today) if args.today else date.today()
    d = data_dir()
    res = build(d, cfg, today)
    firms = cfg["firms"]["Big3"] + cfg["firms"]["Big4"]
    counts_md = summary_table(res, firms)
    (d / "step3_counts.md").write_text(f"# Step 3 Florida candidates: counts only ({today})\n\n{counts_md}\n")
    rows = sorted(res["rows"], key=lambda r: (firms.index(r["firm"]) if r["firm"] in firms else 99, r["level"], r["name"]))
    lines = [f"# Step 3 Florida candidate list ({today})", "", "PRIVATE. Contains names.", "",
             "| Firm | Name | Title | Office | Level | Source(s) | Page date | Note |", "|---|---|---|---|---|---|---|---|"]
    def esc(x):
        return str(x or "").replace("|", "/")

    for r in rows:
        r = {**r, "title": esc(r.get("title")), "city": esc(r.get("city")), "note": esc(r.get("note"))}
        lines.append(f"| {r['firm']} | [{r['name']}]({r['urls'][0]}) | {r.get('title') or ''} | {r.get('city') or ''} | "
                     f"{r['level']} | {', '.join(r['sources'])} | {r.get('page_date') or ''} | {r.get('note') or ''} |")
    (d / "step3_candidates_private.md").write_text("\n".join(lines) + "\n")
    print(counts_md)


def cmd_dry_run(args) -> None:
    from . import db as dbm
    from .dryrun import report_counts, report_private, run
    cfg = load_config()
    d = data_dir()
    with dbm.connect(d / "pipeline.db") as con:
        res = run(con, cfg)
    (d / "step4_dryrun_private.md").write_text(report_private(res) + "\n")
    counts = report_counts(res)
    (d / "step4_counts.md").write_text(f"# Step 4 dry run: counts only\n\n{counts}\n\n"
                                       f"Max Tracerfy cost (ready group): ${res['max_usd']:.2f}. "
                                       f"With review group: ${res['max_usd_incl_review']:.2f}.\n")
    print(counts)


def _ghl(cfg):
    import urllib.parse, urllib.request
    from .ghl.client import GHL, resolve_custom_ids
    g = cfg["ghl"]
    import os
    location_id = os.environ.get("GHL_LOCATION_ID")
    if not location_id:
        local = data_dir() / "ghl_local.json"
        if not local.exists():
            raise SystemExit(f"Set GHL_LOCATION_ID or put {{\"location_id\": \"...\"}} in {local}.")
        location_id = json.loads(local.read_text())["location_id"]

    def http(method, path, params=None, body=None):
        url = g["api_base"] + path + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer proxy-injected", "Version": g["api_version"],
                                              "Content-Type": "application/json", "Accept": "application/json",
                                              "User-Agent": "big34-pipeline/1.0"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    return GHL(http, location_id, resolve_custom_ids(http, location_id, g["custom_fields"]),
               strip_tags=g.get("strip_tags", []), strip_wait=g.get("strip_wait_seconds", 0))


def cmd_add(args) -> None:
    from . import db as dbm
    from .batch import run
    cfg = load_config()
    limit = args.limit or cfg["ghl"]["first_batch"]
    with dbm.connect(data_dir() / "pipeline.db") as con:
        res = run(con, cfg, _ghl(cfg), limit)
    from collections import Counter
    print(dict(Counter(res.values())) or "nobody eligible (needs a verified email)")


def cmd_report(args) -> None:
    from . import db as dbm
    from .report import counts, import_outcomes, outcomes_template, to_markdown
    cfg = load_config()
    d = data_dir()
    with dbm.connect(d / "pipeline.db") as con:
        if args.outcomes:
            print("imported", import_outcomes(con, args.outcomes))
        n = outcomes_template(con, d / "outcomes_template.csv")
        md = to_markdown(counts(con, cfg))
    (d / "progress_counts.md").write_text("# Pilot progress: counts only\n\n" + md + "\n")
    print(md)
    print(f"\noutcomes template rows: {n}")


def cmd_daily(args) -> None:
    """Daily Deloitte bio-email run. --live writes to GHL and the ledger."""
    import os
    from pathlib import Path
    from .daily import run
    cfg = load_config()
    if args.live:
        if os.environ.get("BIG34_ALLOW_GHL") != "yes":
            raise SystemExit("Live run needs BIG34_ALLOW_GHL=yes.")
        cfg = {**cfg, "ghl": {**cfg["ghl"], "writes_enabled": True}}  # Javier approved the daily run, 2026-12-16
        ghl = _ghl(cfg)
    else:
        ghl = None
    ledger = Path(__file__).resolve().parent.parent / "ledger" / "seen.txt"
    d = cfg["daily"]
    counts = run(cfg, ghl, ledger, max_add=args.max_add or d["max_add"], max_fetch=args.max_fetch or d["max_fetch"],
                 live=args.live)
    line = " ".join(f"{k}={v}" for k, v in sorted(counts.items()))
    print(line)
    if args.live:
        from datetime import date
        with (ledger.parent / "runs.txt").open("a") as f:
            f.write(f"{date.today().isoformat()} {line}\n")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="pipeline")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init").set_defaults(fn=cmd_init)
    pc = sub.add_parser("process-check")
    pc.add_argument("findings")
    pc.add_argument("--today")
    pc.set_defaults(fn=cmd_process_check)
    cc = sub.add_parser("candidates")
    cc.add_argument("--today")
    cc.set_defaults(fn=cmd_candidates)
    sub.add_parser("dry-run").set_defaults(fn=cmd_dry_run)
    ad = sub.add_parser("add")
    ad.add_argument("--limit", type=int)
    ad.set_defaults(fn=cmd_add)
    dl = sub.add_parser("daily")
    dl.add_argument("--live", action="store_true")
    dl.add_argument("--max-add", type=int)
    dl.add_argument("--max-fetch", type=int)
    dl.set_defaults(fn=cmd_daily)
    rp = sub.add_parser("report")
    rp.add_argument("--outcomes", help="filled outcomes CSV to import")
    rp.set_defaults(fn=cmd_report)
    args = p.parse_args(argv)
    args.fn(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
