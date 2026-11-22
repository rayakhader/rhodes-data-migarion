"""Loan guarantors (MF_LOAN_GUARANTOR of Asala / ACAD) -> GUARANTORS_TB.

Mapping
  GRANTOR_ID  = new id (target.id_strategy.GUARANTORS_TB: max or a sequence)
  FUND_ID     = SELECT FUND_ID FROM FUNDS_TB WHERE REFERENCE_NUMBER = <system digit> || APPLICATION_NO
                (the migrated loan; MIG_CODE_XREF 'FUND' is checked first)
  PROFILE_ID  = SELECT PROFILE_ID FROM PROFILES_TB WHERE SOURCE_CUST_NO = GUARANTOR_ID
                AND SOURCE_SYSTEM_ID = <guarantors.profile_system_values> (Asala 1, ACAD 2)
  CREATED_ON  = CREATE_DATE      CREATED_BY = 0
  UPDATED_ON  = MODIFY_DATE      UPDATED_BY = 0

Source rows come from a CSV exported from the Power BI file (guarantors/<Asala|ACAD>_MF_LOAN_GUARANTOR.csv).
Every guarantor row is stored in MIG_CODE_XREF as ENTITY_TYPE 'GUARANTOR', LEGACY_CODE = <APPLICATION_NO>-<GUARANTOR_ID>,
so a second run does not insert it again.
"""
import csv
import logging
import os

from .source import norm_code, to_date

log = logging.getLogger(__name__)

DEFAULT_FILES = {"S": "guarantors/Asala_MF_LOAN_GUARANTOR.csv", "C": "guarantors/ACAD_MF_LOAN_GUARANTOR.csv"}


def _settings(ctx):
    g = ctx.cfg.get("guarantors") or {}
    return {
        "files": {**DEFAULT_FILES, **(g.get("files") or {})},
        "profile_column": g.get("profile_column", "SOURCE_CUST_NO"),
        # optional: a PROFILES_TB column that tells which system the customer came from
        "profile_system_column": g.get("profile_system_column", "SOURCE_SYSTEM_ID"),
        "profile_system_values": g.get("profile_system_values") or {"S": 1, "C": 2},
        "require_profile": g.get("require_profile", True),
    }


def _read_rows(ctx, path):
    path = path if os.path.isabs(path) else os.path.join(ctx.base_dir, path)
    if not os.path.exists(path):
        raise FileNotFoundError(f"Guarantor file not found: {path}")
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def _profiles(ctx, s):
    """{(system or None, customer number without leading zeros): [PROFILE_ID, ...]} from PROFILES_TB."""
    if getattr(ctx, "_guar_profiles", None) is not None:
        return ctx._guar_profiles
    col, sys_col = s["profile_column"], s["profile_system_column"]
    result = {}
    sel = f"SELECT {col}, PROFILE_ID" + (f", {sys_col}" if sys_col else "") + f" FROM PROFILES_TB WHERE {col} IS NOT NULL"
    try:
        rows = ctx.db.query(sel)
    except Exception as exc:  # column missing etc. -> clear message, stop the step
        raise RuntimeError(f"Cannot read PROFILES_TB.{col}: {exc}") from exc
    for row in rows:
        key = norm_code(row[0])
        system = (norm_code(row[2]) or "").upper() if sys_col and row[2] is not None else None
        result.setdefault((system, key), []).append(int(row[1]))
    ctx._guar_profiles = result
    log.info("PROFILES_TB.%s loaded: %d customer numbers", col, len(result))
    return result


def _profile_id(ctx, s, sys_, guarantor_id):
    """Returns (PROFILE_ID or None, reason)."""
    key = norm_code(guarantor_id)
    if key is None:
        return None, "GUARANTOR_ID is empty"
    profiles = _profiles(ctx, s)
    if s["profile_system_column"]:
        system = (norm_code(s["profile_system_values"].get(sys_, sys_)) or "").upper()
        ids = profiles.get((system, key), [])
        where = f"{s['profile_column']} = {guarantor_id} and {s['profile_system_column']} = {system}"
    else:
        ids = profiles.get((None, key), [])
        where = f"{s['profile_column']} = {guarantor_id}"
    ids = sorted(set(ids))
    if len(ids) == 1:
        return ids[0], ""
    if not ids:
        return None, f"PROFILE_ID: no PROFILES_TB row with {where}"
    return None, f"PROFILE_ID: {len(ids)} PROFILES_TB rows with {where} ({', '.join(map(str, ids[:5]))}) - ambiguous"


def _fund_id(ctx, sys_, app_no):
    fid = ctx.db.xref_get(sys_, "FUND", app_no)
    if fid is not None:
        return fid
    prefix = str((ctx.cfg.get("loan_number_prefix") or {}).get(sys_, ""))
    return ctx.db.table_codes("FUNDS_TB", "REFERENCE_NUMBER", "FUND_ID").get(f"{prefix}{app_no}")


def guarantors(ctx, sys_):
    s = _settings(ctx)
    path = s["files"].get(sys_)
    if not path:
        log.info("  %s: no guarantor file configured", sys_)
        return 0
    rows = _read_rows(ctx, path)
    dry = ctx.db.__class__.__name__ == "DryRunTarget"
    user = ctx.defaults.get("user_id", 0)
    out, done, skipped = [], 0, 0
    for r in rows:
        app_no = norm_code(r.get("APPLICATION_NO"))
        g_id = (r.get("GUARANTOR_ID") or "").strip()
        legacy = f"{app_no}-{norm_code(g_id)}"
        key = f"APPLICATION_NO={app_no} GUARANTOR_ID={g_id}"
        if app_no is None:
            ctx.reject(sys_, "guarantors", key, "APPLICATION_NO is empty")
            continue
        if ctx.db.xref_get(sys_, "GUARANTOR", legacy) is not None:
            skipped += 1
            continue
        fund_id = _fund_id(ctx, sys_, app_no)
        if fund_id is None:
            ctx.reject(sys_, "guarantors", key, f"FUND_ID: loan {app_no} was not migrated (status not migrated or not in Loan App)")
            continue
        if dry:
            profile_id, why = None, ""
        else:
            profile_id, why = _profile_id(ctx, s, sys_, g_id)
            if profile_id is None and s["require_profile"]:
                ctx.reject(sys_, "guarantors", key, why)
                continue
        gid = ctx.db.next_id("GUARANTORS_TB", "GRANTOR_ID")
        out.append({"GRANTOR_ID": gid, "PROFILE_ID": profile_id, "FUND_ID": fund_id,
                    "CREATED_ON": to_date(r.get("CREATE_DATE")) or ctx.now, "CREATED_BY": user,
                    "UPDATED_ON": to_date(r.get("MODIFY_DATE")), "UPDATED_BY": user})
        ctx.db.xref_save(sys_, "GUARANTOR", legacy, gid, f"GUARANTORS_TB fund {fund_id} guarantor {g_id}")
        done += 1
        if len(out) >= 5000:
            ctx.db.insert("GUARANTORS_TB", out)
            out = []
    ctx.db.insert("GUARANTORS_TB", out)
    if skipped:
        log.info("  %s: %d guarantors already migrated (skipped)", sys_, skipped)
    if dry:
        log.info("  %s: dry run - PROFILE_ID is not looked up (no database); it is left empty in the CSV", sys_)
    return done
