#!/usr/bin/env python3
"""Loan Applications (Asala / ACAD) -> RHODES_BANKING migration.

Commands
  python run_migration.py init-maps                 create mapping CSV templates in mappings/
  python run_migration.py constants --main 64       list C_CONSTANTS_TB values (fund statuses)
  python run_migration.py run --dry-run             full run without a database -> output/dry_run_*/
  python run_migration.py run                       load into Oracle (commit per step)
Options for run
  --systems S C        source systems (default from config)
  --steps a b ...      only these steps
  --limit N            load at most N loans per system (trial runs)
"""
import argparse
import collections
import csv
import datetime as dt
import logging
import os
import re
import sys

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from migrator.context import Context                      # noqa: E402
from migrator.db import DryRunTarget, OracleTarget         # noqa: E402
from migrator.source import SourceWorkbook, norm_code, to_text  # noqa: E402
from migrator.steps import STEPS, NOT_EXECUTED             # noqa: E402

log = logging.getLogger("migration")


def load_config(path):
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def setup_logging(out_dir, run_id):
    os.makedirs(out_dir, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s", handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(os.path.join(out_dir, f"migration_{run_id}.log"), encoding="utf-8")])


def source_path(cfg, base_dir, override=None):
    p = override or cfg["source"]["excel_file"]
    return p if os.path.isabs(p) else os.path.join(base_dir, p)


def cmd_run(args, cfg, base_dir):
    run_id = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = os.path.join(base_dir, cfg.get("output_dir", "output"))
    if args.dry_run:
        out_dir = os.path.join(out_dir, f"dry_run_{run_id}")
    setup_logging(out_dir, run_id)
    systems = args.systems or cfg["source"]["systems"]
    steps = [s for s in STEPS if not args.steps or s[0] in args.steps]
    src = SourceWorkbook(source_path(cfg, base_dir, args.excel), cache_dir=os.path.join(base_dir, ".cache"))

    if args.dry_run:
        db = DryRunTarget(cfg, out_dir)
    elif args.sqlite:
        from migrator.db import SqliteTarget
        db = SqliteTarget(cfg, args.sqlite)
    else:
        db = OracleTarget(cfg)
    if cfg["target"].get("create_mig_tables", True):
        db.ensure_xref_table()
    db.load_xref()
    ctx = Context(cfg, src, db, run_id, base_dir, out_dir)

    summary = []
    try:
        for name, fn in steps:
            for sys_ in systems:
                log.info("Step %-14s system %s", name, sys_)
                try:
                    n = fn(ctx, sys_, limit=args.limit) if name == "funds" else fn(ctx, sys_)
                    db.commit()
                except Exception:
                    db.rollback()
                    log.exception("Step %s for %s failed and was rolled back", name, sys_)
                    raise
                summary.append((name, sys_, n))
    finally:
        reports = ctx.write_reports()
        db.finish()

    rej = collections.Counter((r["STEP"], r["SOURCE_SYSTEM"]) for r in ctx.rejects)
    log.info("=" * 70)
    log.info("%-15s %-6s %10s %10s", "STEP", "SYSTEM", "INSERTED", "REJECTED")
    for name, sys_, n in summary:
        log.info("%-15s %-6s %10d %10d", name, db.sysname(sys_), n, rej.get((name, db.sysname(sys_)), 0))
    log.info("Rows written per table: %s", dict(db.stats))
    res = collections.Counter((v["ENTITY_TYPE"], v["RESULT"]) for v in ctx.resolution.values())
    log.info("Code resolution (distinct codes):")
    for (entity, result), n in sorted(res.items()):
        log.info("  %-18s %-38s %5d", entity, result, n)
    reasons = collections.Counter(re.sub(r"\d+", "#", part.split(":")[0] + ":" + re.sub(r"\d+", "#", part.split(":", 1)[-1])).strip()
                                  for r in ctx.rejects for part in r["REASON"].split(" | "))
    for reason, n in reasons.most_common(10):
        log.info("  reject reason: %6d x %s", n, reason[:150])
    log.info("Not executed by design:")
    for what, why in NOT_EXECUTED:
        log.info("  - %s (%s)", what, why)
    for p in reports:
        log.info("Report: %s", p)


def _write_template(path, header, rows, force):
    if os.path.exists(path) and not force:
        print(f"  exists, not overwritten: {path} (use --force)")
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)
    print(f"  written: {path} ({len(rows)} rows)")


def cmd_init_maps(args, cfg, base_dir):
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    src = SourceWorkbook(source_path(cfg, base_dir, args.excel), cache_dir=os.path.join(base_dir, ".cache"))
    statuses = {str(s) for s in cfg["source"].get("loan_statuses", [2, 3])}
    files = cfg["mapping_files"]
    hdr = ["SRC_SYS", "SRC_CODE", "DESCRIPTION", "LOANS", "TARGET_ID"]
    # customers whose CITIZEN_ID does not fit CUST_ID NUMBER(9)
    rows = []
    for s in cfg["source"]["systems"]:
        c = collections.Counter()
        for r in src.loans(s):
            if norm_code(r.get("LOAN_STATUS_CODE")) in statuses:
                try:
                    if int(r.get("CITIZEN_ID")) > 10 ** cfg.get("rules", {}).get("cust_id_max_digits", 9) - 1:
                        c[norm_code(r.get("CITIZEN_ID"))] += 1
                except (TypeError, ValueError):
                    c[norm_code(r.get("CITIZEN_ID"))] += 1
        rows += [(s, k, "CITIZEN_ID longer than 9 digits", n, "") for k, n in c.most_common()]
    _write_template(os.path.join(base_dir, files["customer"]), hdr, rows, args.force)
    # users (optional, UPDATED_BY; default 0)
    rows = []
    for s in cfg["source"]["systems"]:
        c = collections.Counter(to_text(r.get("MODIFY_USER")) for r in src.loans(s) if norm_code(r.get("LOAN_STATUS_CODE")) in statuses)
        rows += [(s, k, "", n, "") for k, n in c.most_common() if k]
    _write_template(os.path.join(base_dir, files["user"]), hdr, rows, args.force)


def cmd_constants(args, cfg, base_dir):
    db = OracleTarget(cfg)
    for cid, desc, pma in db.query("SELECT CONSTANT_ID, CONSTANT_DESC, PMA_CODE FROM C_CONSTANTS_TB "
                                   "WHERE CONSTANT_MAIN_ID = :m ORDER BY CONSTANT_ID", {"m": args.main}):
        print(f"{cid:>6}  {desc}  {pma or ''}")
    db.finish()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=os.path.join(HERE, "config.yaml"))
    ap.add_argument("--excel", help="override source.excel_file")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--sqlite", help=argparse.SUPPRESS)
    r.add_argument("--systems", nargs="+", choices=["S", "C"])
    r.add_argument("--steps", nargs="+", choices=[s[0] for s in STEPS])
    r.add_argument("--limit", type=int)
    m = sub.add_parser("init-maps")
    m.add_argument("--force", action="store_true")
    c = sub.add_parser("constants")
    c.add_argument("--main", type=int, default=64)
    args = ap.parse_args()
    cfg = load_config(args.config)
    base_dir = os.path.dirname(os.path.abspath(args.config))
    {"run": cmd_run, "init-maps": cmd_init_maps, "constants": cmd_constants}[args.cmd](args, cfg, base_dir)


if __name__ == "__main__":
    main()
