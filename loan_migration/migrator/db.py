"""Target database access.

Three back-ends share one interface:
  * OracleTarget  - real load into RHODES_BANKING (python-oracledb, thin mode)
  * SqliteTarget  - local test harness (same SQL, used by tests/)
  * DryRunTarget  - no database: every row is written to CSV and to an Oracle INSERT script

Code -> ID resolution (mapping document note):
  1. if the target table stores the code itself (e.g. C_FUND_TYPES_TB.FUND_CODE) -> look in that table
  2. otherwise / if not found -> look in MIG_CODE_XREF
  3. otherwise -> not found (the caller decides: create the row, or do not apply and log the reason)
"""
import csv
import datetime as dt
import logging
import os

log = logging.getLogger(__name__)

# Exactly the table given in the mapping document
XREF_DDL = """CREATE TABLE MIG_CODE_XREF (
  SOURCE_SYSTEM VARCHAR2(20),
  ENTITY_TYPE   VARCHAR2(50),
  LEGACY_CODE   VARCHAR2(100),
  TARGET_ID     NUMBER,
  NOTES         VARCHAR2(500),
  CONSTRAINT UK_MIG_CODE_XREF UNIQUE (SOURCE_SYSTEM, ENTITY_TYPE, LEGACY_CODE)
)"""


class BaseTarget:
    is_dry = False

    def __init__(self, cfg):
        self.cfg = cfg
        self.batch_size = cfg["target"].get("batch_size", 1000)
        self.id_strategy = cfg["target"].get("id_strategy", {})
        self.system_names = cfg.get("system_names", {"S": "ASALA", "C": "ACAD"})
        self._counters = {}
        self.xref = {}          # (source_system, entity, legacy_code) -> target id
        self._table_codes = {}  # (table, code_col) -> {code: id}
        self.stats = {}

    # ---------- ids ----------
    def next_id(self, table, column):
        key = f"{table}.{column}"
        strategy = self.id_strategy.get(key) or self.id_strategy.get(table, "max")
        if strategy != "max":
            return self._sequence_next(strategy)
        if key not in self._counters:
            self._counters[key] = self._current_max(table, column)
        self._counters[key] += 1
        return self._counters[key]

    # ---------- MIG_CODE_XREF ----------
    def sysname(self, sys_):
        return self.system_names.get(sys_, sys_)

    def load_xref(self):
        for s, e, c, t in self.query("SELECT SOURCE_SYSTEM, ENTITY_TYPE, LEGACY_CODE, TARGET_ID FROM MIG_CODE_XREF"):
            self.xref[(s, e, str(c))] = int(t)
        log.info("Loaded %d rows from MIG_CODE_XREF", len(self.xref))

    def xref_get(self, sys_, entity, code):
        if code is None:
            return None
        return self.xref.get((self.sysname(sys_), entity, str(code)))

    def xref_save(self, sys_, entity, code, target_id, notes=None):
        key = (self.sysname(sys_), entity, str(code))
        if key in self.xref:
            return
        self.xref[key] = target_id
        self.insert("MIG_CODE_XREF", [{"SOURCE_SYSTEM": key[0], "ENTITY_TYPE": entity, "LEGACY_CODE": key[2],
                                       "TARGET_ID": target_id, "NOTES": (notes or "")[:500] or None}])

    # ---------- codes stored in the target table itself ----------
    def table_codes(self, table, code_col, id_col):
        key = (table, code_col)
        if key not in self._table_codes:
            self._table_codes[key] = {}
            for code, tid in self.query(f"SELECT {code_col}, {id_col} FROM {table} WHERE {code_col} IS NOT NULL"):
                self._table_codes[key][str(code).strip().upper()] = int(tid)
        return self._table_codes[key]

    def remember_table_code(self, table, code_col, code, tid):
        self._table_codes.setdefault((table, code_col), {})[str(code).strip().upper()] = tid

    # ---------- generic ----------
    def insert(self, table, rows):
        if not rows:
            return 0
        cols = list(rows[0].keys())
        sql = f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)})"
        for i in range(0, len(rows), self.batch_size):
            self._executemany(sql, [{c: r.get(c) for c in cols} for r in rows[i:i + self.batch_size]])
        self.stats[table] = self.stats.get(table, 0) + len(rows)
        return len(rows)

    def finish(self):
        pass


class _DbApiTarget(BaseTarget):
    def __init__(self, cfg, conn):
        super().__init__(cfg)
        self.conn = conn

    def query(self, sql, params=None):
        cur = self.conn.cursor()
        cur.execute(sql, params or {})
        rows = cur.fetchall()
        cur.close()
        return rows

    def _executemany(self, sql, rows):
        cur = self.conn.cursor()
        try:
            cur.executemany(sql, rows)
        finally:
            cur.close()

    def _current_max(self, table, column):
        return int(self.query(f"SELECT COALESCE(MAX({column}), 0) FROM {table}")[0][0] or 0)

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def ensure_xref_table(self):
        if not self._table_exists("MIG_CODE_XREF"):
            log.info("Creating MIG_CODE_XREF")
            cur = self.conn.cursor()
            cur.execute(XREF_DDL)
            cur.close()
            self.commit()

    def finish(self):
        self.conn.close()


class OracleTarget(_DbApiTarget):
    def __init__(self, cfg):
        import oracledb
        t = cfg["target"]
        password = os.path.expandvars(t["password"])
        conn = oracledb.connect(user=t["user"], password=password, dsn=t["dsn"])
        if t.get("schema") and t["schema"].upper() != t["user"].upper():
            conn.current_schema = t["schema"]
        super().__init__(cfg, conn)
        log.info("Connected to Oracle %s as %s", t["dsn"], t["user"])

    def _sequence_next(self, seq):
        return int(self.query(f"SELECT {seq}.NEXTVAL FROM dual")[0][0])

    def _table_exists(self, name):
        return self.query("SELECT COUNT(*) FROM user_tables WHERE table_name = :t", {"t": name})[0][0] > 0


class SqliteTarget(_DbApiTarget):
    """Used by the test harness only."""

    def __init__(self, cfg, path):
        import sqlite3
        super().__init__(cfg, sqlite3.connect(path))

    def _sequence_next(self, seq):
        raise NotImplementedError("Sequences are not available in the SQLite harness")

    def _table_exists(self, name):
        return bool(self.query("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name = :t", {"t": name})[0][0])


class DryRunTarget(BaseTarget):
    """No database. Assumes an EMPTY target (nothing found in tables / MIG_CODE_XREF) and
    writes every row to CSV files plus one Oracle INSERT script."""
    is_dry = True

    def __init__(self, cfg, out_dir):
        super().__init__(cfg)
        self.out_dir = out_dir
        os.makedirs(out_dir, exist_ok=True)
        self.tables = {}
        self.order = []

    def query(self, sql, params=None):
        return []

    def _current_max(self, table, column):
        return 0

    def _sequence_next(self, seq):
        key = f"seq:{seq}"
        self._counters[key] = self._counters.get(key, 0) + 1
        return self._counters[key]

    def insert(self, table, rows):
        if not rows:
            return 0
        if table not in self.tables:
            self.tables[table] = []
            self.order.append(table)
        self.tables[table].extend(dict(r) for r in rows)
        self.stats[table] = self.stats.get(table, 0) + len(rows)
        return len(rows)

    def ensure_xref_table(self):
        pass

    def load_xref(self):
        pass

    def commit(self):
        pass

    def rollback(self):
        pass

    @staticmethod
    def _sql_literal(v):
        if v is None:
            return "NULL"
        if isinstance(v, dt.datetime):
            return f"TO_DATE('{v:%Y-%m-%d %H:%M:%S}','YYYY-MM-DD HH24:MI:SS')"
        if isinstance(v, float):
            return repr(round(v, 6))
        if isinstance(v, int):
            return str(v)
        return "N'" + str(v).replace("'", "''") + "'"

    def finish(self):
        script = os.path.join(self.out_dir, "load_all.sql")
        with open(script, "w", encoding="utf-8") as sql:
            sql.write("-- Generated by loan_migration dry run (assumes an empty target).\n")
            sql.write("-- Run in SQL*Plus / SQL Developer as RHODES_BANKING.\nSET DEFINE OFF\n\n")
            sql.write(f"-- create once if missing\n-- {XREF_DDL.replace(chr(10), chr(10) + '-- ')};\n\n")
            for table in self.order:
                rows = self.tables[table]
                cols = list(dict.fromkeys(c for r in rows for c in r))
                with open(os.path.join(self.out_dir, f"{table}.csv"), "w", newline="", encoding="utf-8-sig") as fh:
                    w = csv.DictWriter(fh, fieldnames=cols)
                    w.writeheader()
                    for r in rows:
                        w.writerow({c: (r.get(c).strftime("%Y-%m-%d %H:%M:%S") if isinstance(r.get(c), dt.datetime) else r.get(c)) for c in cols})
                sql.write(f"-- {table}: {len(rows)} rows\n")
                for i, r in enumerate(rows, 1):
                    sql.write(f"INSERT INTO {table} ({', '.join(cols)}) VALUES "
                              f"({', '.join(self._sql_literal(r.get(c)) for c in cols)});\n")
                    if i % 1000 == 0:
                        sql.write("COMMIT;\n")
                sql.write("COMMIT;\n\n")
        log.info("Dry run output written to %s", self.out_dir)
