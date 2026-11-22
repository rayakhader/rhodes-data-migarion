"""Local end-to-end test without Oracle: builds the target tables in SQLite from the
RHODES_BANKING DDL (schema.json produced from the DDL file) and runs the real loader.

usage: python tests/sqlite_harness.py <schema.json> <db.sqlite> [customer_ids_from_excel.xlsx]
"""
import json
import sqlite3
import sys

TABLES = ["BRANCHES_TB", "BRANCH_LANGS_TB", "BRANCH_CONTACT_DTS_TB", "C_FUND_TYPES_TB", "C_FINANCING_PURPOSES_TB",
          "C_FINANCING_PURPOSES_LANGS_TB", "C_PRODUCT_TYPES_TB", "C_PRODUCT_TYPE_LANGS_TB", "C_PRODUCT_TYPE_DTS_TB",
          "PRODUCT_FUNDS_TB", "FUNDS_TB", "FUND_CUSTOMERS_TB", "PROFILES_TB", "CURRENCIES_TB",
          "CURRENCY_LANGS_TB", "FUND_EMPLOYEES_TB", "C_FUND_SOURCES_CUST_CONTRIBUTION_TB", "C_CONSTANTS_TB"]


def build(schema_path, db_path):
    schema = json.load(open(schema_path))
    con = sqlite3.connect(db_path)
    for t in TABLES:
        cols = []
        for c in schema[t]["cols"]:
            typ = "TIMESTAMP" if c["type"] == "DATE" else c["type"].replace(" CHAR)", ")")
            cols.append(f'{c["name"]} {typ}{" NOT NULL" if c["notnull"] else ""}')
        pk = schema[t]["pk"]
        if pk:
            cols.append(f"PRIMARY KEY ({', '.join(pk)})")
        con.execute(f"DROP TABLE IF EXISTS {t}")
        con.execute(f"CREATE TABLE {t} ({', '.join(cols)})")
    con.commit()
    return con


if __name__ == "__main__":
    con = build(sys.argv[1], sys.argv[2])
    print("created", len(TABLES), "tables")
