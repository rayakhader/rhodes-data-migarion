"""Shared state for one run: config, source, target, resolution log, rejects."""
import csv
import datetime as dt
import logging
import os

from .source import norm_code

log = logging.getLogger(__name__)

APPLIED_TABLE = "APPLIED - found in target table"
APPLIED_XREF = "APPLIED - found in MIG_CODE_XREF"
CREATED = "CREATED - new row + MIG_CODE_XREF"
NOT_APPLIED = "NOT APPLIED"


class Context:
    def __init__(self, cfg, source, db, run_id, base_dir, out_dir):
        self.cfg = cfg
        self.src = source
        self.db = db
        self.run_id = run_id
        self.base_dir = base_dir
        self.out_dir = out_dir
        os.makedirs(out_dir, exist_ok=True)
        self.defaults = cfg.get("defaults", {})
        self.rules = cfg.get("rules", {})
        self.vmaps = cfg.get("value_maps", {})
        self.langs = cfg.get("languages", {})
        self.prefix = cfg.get("prefix_codes_with_system", True)
        self.csv_maps = {name: self._load_csv_map(rel) for name, rel in (cfg.get("mapping_files") or {}).items()}
        self.now = dt.datetime.now()
        self.rejects = []
        self.resolution = {}   # (sys, entity, code, step) -> dict

    # ----- optional manual CSV maps (customer, user) -----
    def _load_csv_map(self, rel):
        path = rel if os.path.isabs(rel) else os.path.join(self.base_dir, rel)
        result = {}
        if not os.path.exists(path):
            return result
        with open(path, encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                tid = (row.get("TARGET_ID") or "").strip()
                code = norm_code(row.get("SRC_CODE"))
                if tid and code is not None:
                    result[((row.get("SRC_SYS") or "").strip().upper(), code)] = int(float(tid))
        log.info("Mapping file %s: %d entries", rel, len(result))
        return result

    def csv_map(self, name, sys_, code):
        code = norm_code(code)
        if code is None:
            return None
        m = self.csv_maps.get(name, {})
        return m.get((sys_, code), m.get(("*", code)))

    # ----- helpers -----
    def code(self, sys_, code):
        """Value written into target code columns (FUND_CODE, PRODUCT_CODE, ...)."""
        return f"{sys_}-{code}" if self.prefix else str(code)

    def vmap(self, name, value, default=None):
        key = norm_code(value)
        if key is None:
            return default
        for k, v in (self.vmaps.get(name) or {}).items():
            if norm_code(k) == key:
                return v
        return default

    def user(self, sys_, username):
        mapped = self.csv_map("user", sys_, username)
        return mapped if mapped is not None else self.defaults.get("user_id", 0)

    # ----- code -> id resolution (table first, then MIG_CODE_XREF) -----
    def resolve(self, sys_, entity, code, step, table=None, code_col=None, id_col=None, record=True, table_code=None):
        """Returns the target id or None, and records WHY in the resolution report."""
        code = norm_code(code)
        if code is None:
            return None, NOT_APPLIED, "source code is empty"
        tid, result, reason = None, NOT_APPLIED, ""
        if table and code_col:
            tcode = table_code if table_code is not None else self.code(sys_, code)
            tid = self.db.table_codes(table, code_col, id_col).get(str(tcode).upper())
            if tid is not None:
                result, reason = APPLIED_TABLE, f"{table}.{code_col} = '{tcode}' exists with {id_col} = {tid}"
        if tid is None:
            tid = self.db.xref_get(sys_, entity, code)
            if tid is not None:
                result, reason = APPLIED_XREF, f"MIG_CODE_XREF ({self.db.sysname(sys_)}, {entity}, {code}) -> {tid}"
        if tid is None:
            tcode = table_code if table_code is not None else self.code(sys_, code)
            where = f"{table}.{code_col} = '{tcode}' and " if table and code_col else ""
            reason = f"not found: {where}MIG_CODE_XREF ({self.db.sysname(sys_)}, {entity}, {code})"
        if record:
            self.log_resolution(sys_, entity, code, step, result, tid, reason)
        return tid, result, reason

    def log_resolution(self, sys_, entity, code, step, result, tid, reason):
        key = (sys_, entity, str(code), step)
        entry = self.resolution.get(key)
        if entry is None:
            self.resolution[key] = {"SOURCE_SYSTEM": self.db.sysname(sys_), "ENTITY_TYPE": entity, "LEGACY_CODE": code,
                                    "USED_BY": step, "RESULT": result, "TARGET_ID": tid, "REASON": reason, "ROWS": 1}
        else:
            entry["ROWS"] += 1

    def reject(self, sys_, step, key, reason):
        self.rejects.append({"SOURCE_SYSTEM": self.db.sysname(sys_), "STEP": step, "SRC_KEY": str(key), "REASON": reason})

    def write_reports(self):
        paths = []
        if self.rejects:
            p = os.path.join(self.out_dir, f"rejects_{self.run_id}.csv")
            with open(p, "w", newline="", encoding="utf-8-sig") as fh:
                w = csv.DictWriter(fh, fieldnames=["SOURCE_SYSTEM", "STEP", "SRC_KEY", "REASON"])
                w.writeheader(); w.writerows(self.rejects)
            paths.append(p)
        p = os.path.join(self.out_dir, f"resolution_{self.run_id}.csv")
        with open(p, "w", newline="", encoding="utf-8-sig") as fh:
            cols = ["SOURCE_SYSTEM", "ENTITY_TYPE", "LEGACY_CODE", "USED_BY", "RESULT", "TARGET_ID", "REASON", "ROWS"]
            w = csv.DictWriter(fh, fieldnames=cols)
            w.writeheader()
            for k in sorted(self.resolution, key=lambda k: (k[0], k[1], k[3], self.resolution[k]["RESULT"], str(k[2]))):
                w.writerow(self.resolution[k])
        paths.append(p)
        return paths
