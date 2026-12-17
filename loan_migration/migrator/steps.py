"""Migration steps, in load order (mapping document, revised version).

Every code is resolved the same way (document note):
  target table that stores the code  ->  MIG_CODE_XREF  ->  create (lookup steps) / not applied (loans)
and the outcome with its reason goes to output/resolution_<run>.csv.
Re-running is safe: anything already found is reused, nothing is inserted twice.

NOT executed on purpose (document): Product Details sheet, Product Master -> C_PRODUCT_TYPES_TB,
bank data, and tables listed without a column mapping (C_CONSTANTS_TB lookups, PROFILE_WORKS_TB,
FUND_SOURCES_CUST_CONTRIBUTION_TB, S_USER_PERMS_TB, S_GROUP_USERS_TB, ROLE_USERS_TB).
Employee Code sheet -> S_USERS_TB.
"""
import calendar
import logging

from .context import CREATED, APPLIED_TABLE, APPLIED_XREF, NOT_APPLIED
from .source import norm_code, to_date, to_number, to_text
from .guarantors import guarantors

log = logging.getLogger(__name__)

ISO = {  # numeric ISO code, minor-unit name (needed only when a currency must be created)
    "USD": (840, "سنت", "Cent"), "ILS": (376, "أغورة", "Agora"), "JOD": (400, "فلس", "Fils"),
    "EUR": (978, "سنت", "Cent"), "CAD": (124, "سنت", "Cent"), "AUD": (36, "سنت", "Cent"),
}


def _first(*values):
    for v in values:
        if v is not None and v != "":
            return v
    return None


def _add_months(d, months):
    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


def _audit(ctx, sys_, r):
    return {"CREATED_ON": to_date(r.get("CREATE_DATE")) or ctx.now, "CREATED_BY": ctx.defaults.get("user_id", 0),
            "UPDATED_ON": to_date(r.get("MODIFY_DATE")),
            "UPDATED_BY": ctx.user(sys_, r.get("MODIFY_USER")) if r.get("MODIFY_USER") else None}


def _get_or_create(ctx, sys_, entity, code, step, table, id_col, code_col=None, table_code=None, notes=""):
    """Lookup steps: reuse an existing id (table, then XREF) or allocate a new one.
    Returns (id, is_new)."""
    tid, result, reason = ctx.resolve(sys_, entity, code, step, table, code_col, id_col, record=False, table_code=table_code)
    if tid is not None:
        ctx.log_resolution(sys_, entity, code, step, result, tid, reason + " -> reused, not inserted again")
        if result == APPLIED_TABLE:          # keep the XREF complete for later runs
            ctx.db.xref_save(sys_, entity, code, tid, f"{table} (existing) {notes}")
        return tid, False
    tid = ctx.db.next_id(table, id_col)
    ctx.db.xref_save(sys_, entity, code, tid, f"{table} {notes}")
    if code_col:
        ctx.db.remember_table_code(table, code_col, table_code if table_code is not None else ctx.code(sys_, code), tid)
    ctx.log_resolution(sys_, entity, code, step, CREATED, tid, f"{reason} -> new {table}.{id_col} = {tid}")
    return tid, True


# ---------------------------------------------------------------- branches
def _branch_state(ctx, r):
    """STATE_ID from the STATE column of the Branch Code sheet (optional value_maps.branch_state
    translates it); the defaults value is used only when STATE is empty."""
    state = norm_code(r.get("STATE"))
    if state is None:
        return ctx.defaults["branch_state_id"]
    return ctx.vmap("branch_state", state, int(float(state)))


def branches(ctx, sys_):
    rows, langs, contacts = [], [], []
    for r in ctx.src.sheet(sys_, "Branch Code"):
        code = norm_code(r.get("COMPANY_BRANCH_CODE"))
        if code is None:
            continue
        name_a, name_e = to_text(r.get("COMPANY_BRANCH_DESC_A"), 100), to_text(r.get("COMPANY_BRANCH_DESC_E"), 100)
        name = name_a or name_e or f"Branch {code}"
        bid, new = _get_or_create(ctx, sys_, "BRANCH", code, "branches", "BRANCHES_TB", "BRANCH_ID", notes=name)
        if not new:
            continue
        audit = _audit(ctx, sys_, r)
        rows.append({"BRANCH_ID": bid, "BRANCH_NAME": name,
                     "COUNTRY_ID": ctx.defaults["branch_country_id"], "STATE_ID": _branch_state(ctx, r),
                     "CITY_ID": ctx.defaults["branch_city_id"],
                     "PMA_BRANCH_CODE": to_text(_first(r.get("PMA_BRANCH_NEW"), r.get("PMA_BRANCH")), 50),
                     "IS_CENTRAL_FLAG": 0, "DAILY_CLOSE_FLAG": 0, "CLOSE_FLAG": 0, **audit})
        for lang, text in ((ctx.langs["arabic"], name_a or name), (ctx.langs["english"], name_e or name)):
            langs.append({"BRANCH_ID": bid, "LANG_ID": lang, "BRANCH_NAME": text, **audit})
        for kind, col in (("phone", "PHONE_NO"), ("email", "EMAIL")):
            info = to_text(r.get(col), 2000)
            if info:
                contacts.append({"CONTACT_ID": ctx.db.next_id("BRANCH_CONTACT_DTS_TB", "CONTACT_ID"), "BRANCH_ID": bid,
                                 "CONTACT_TYPE_ID": ctx.vmaps["contact_type"][kind], "CONTACT_INFO": info,
                                 "CREATED_ON": audit["CREATED_ON"], "CREATED_BY": audit["CREATED_BY"]})
    ctx.db.insert("BRANCHES_TB", rows)
    ctx.db.insert("BRANCH_LANGS_TB", langs)
    ctx.db.insert("BRANCH_CONTACT_DTS_TB", contacts)
    return len(rows)


# ---------------------------------------------------------------- fund types (Loan Type sheet)
def fund_types(ctx, sys_):
    rows = []
    for r in ctx.src.sheet(sys_, "Loan Type"):
        code = norm_code(r.get("LOAN_TYPE_CODE"))
        if code is None:
            continue
        a, e = to_text(r.get("LOAN_TYPE_DESC_A"), 100), to_text(r.get("LOAN_TYPE_DESC_E"), 100)
        fid, new = _get_or_create(ctx, sys_, "FUND_TYPE", code, "fund_types", "C_FUND_TYPES_TB", "FUND_TYPE_ID", "FUND_CODE", notes=a or e)
        if new:
            rows.append({"FUND_TYPE_ID": fid, "FUND_TYPE_NA": a or e or code, "FUND_TYPE_FO": e or a or code,
                         "FUND_CODE": ctx.code(sys_, code)})
    ctx.db.insert("C_FUND_TYPES_TB", rows)
    return len(rows)


# ---------------------------------------------------------------- financing purposes (Loan Reason sheet)
def purposes(ctx, sys_):
    rows, langs = [], []
    for r in ctx.src.sheet(sys_, "Loan Reason"):
        code = norm_code(r.get("LOAN_REASON_CODE"))
        if code is None:
            continue
        a, e = to_text(r.get("LOAN_REASON_DESC_A"), 100), to_text(r.get("LOAN_REASON_DESC_E"), 100)
        pid, new = _get_or_create(ctx, sys_, "FINANCING_PURPOSE", code, "purposes", "C_FINANCING_PURPOSES_TB",
                                  "FINANCING_PURPOSE_ID", "FINANCING_PURPOSE_CODE", notes=a or e)
        if not new:
            continue
        rows.append({"FINANCING_PURPOSE_ID": pid, "FINANCING_PURPOSE_DESC": a or e or code,
                     "FINANCING_PURPOSE_CODE": ctx.code(sys_, code), **_audit(ctx, sys_, r)})
        langs.append({"FINANCING_PURPOSE_ID": pid, "LANG_ID": ctx.langs["arabic"], "FINANCING_PURPOSE_DESC": a or e or code})
        langs.append({"FINANCING_PURPOSE_ID": pid, "LANG_ID": ctx.langs["english"], "FINANCING_PURPOSE_DESC": e or a or code})
    ctx.db.insert("C_FINANCING_PURPOSES_TB", rows)
    ctx.db.insert("C_FINANCING_PURPOSES_LANGS_TB", langs)
    return len(rows)


# ---------------------------------------------------------------- product types (Product Type sheet)
def product_types(ctx, sys_):
    rows, langs = [], []
    for r in ctx.src.sheet(sys_, "Product Type"):
        code = norm_code(r.get("PRODUCT_TYPE_CODE"))
        if code is None:
            continue
        a, e = to_text(r.get("PRODUCT_TYPE_DESC_A")), to_text(r.get("PRODUCT_TYPE_DESC_E"))
        name = a or e or code
        pid, new = _get_or_create(ctx, sys_, "PRODUCT_TYPE", code, "product_types", "C_PRODUCT_TYPES_TB",
                                  "PRODUCT_TYPE_ID", "PRODUCT_CODE", notes=name)
        if not new:
            continue
        rows.append({"PRODUCT_TYPE_ID": pid, "PRODUCT_TYPE": name[:100], "PRODUCT_TYPE_DESC": name[:2000],
                     "PRODUCT_CODE": ctx.code(sys_, code),
                     "STATUS_ID": ctx.vmap("status_to_status_id", r.get("STATUS"), 1), **_audit(ctx, sys_, r)})
        langs.append({"PRODUCT_TYPE_ID": pid, "PRODUCT_TYPE": (a or name)[:100], "PRODUCT_TYPE_DESC": (a or name)[:2000], "LANG_ID": ctx.langs["arabic"]})
        langs.append({"PRODUCT_TYPE_ID": pid, "PRODUCT_TYPE": (e or name)[:100], "PRODUCT_TYPE_DESC": (e or name)[:2000], "LANG_ID": ctx.langs["english"]})
    ctx.db.insert("C_PRODUCT_TYPES_TB", rows)
    ctx.db.insert("C_PRODUCT_TYPE_LANGS_TB", langs)
    return len(rows)


# ---------------------------------------------------------------- product <-> fund type (Product Master sheet)
def product_funds(ctx, sys_):
    existing = {(int(a), int(b)) for a, b in ctx.db.query("SELECT PRODUCT_TYPE_ID, FUND_TYPE_ID FROM PRODUCT_FUNDS_TB")}
    rows, pairs = [], []
    for r in ctx.src.sheet(sys_, "Product Master"):
        pair = (norm_code(r.get("PRODUCT_TYPE_CODE")), norm_code(r.get("LOAN_TYPE_CODE")))
        if pair not in pairs:
            pairs.append(pair)
    for ptc, ltc in pairs:
        pid, *_ = ctx.resolve(sys_, "PRODUCT_TYPE", ptc, "product_funds", "C_PRODUCT_TYPES_TB", "PRODUCT_CODE", "PRODUCT_TYPE_ID")
        fid, *_ = ctx.resolve(sys_, "FUND_TYPE", ltc, "product_funds", "C_FUND_TYPES_TB", "FUND_CODE", "FUND_TYPE_ID")
        if pid is None or fid is None:
            ctx.reject(sys_, "product_funds", f"PRODUCT_TYPE_CODE={ptc} LOAN_TYPE_CODE={ltc}",
                       "NOT APPLIED: " + ("product type not found; " if pid is None else "") + ("fund type not found" if fid is None else ""))
            continue
        if (pid, fid) in existing:
            continue
        existing.add((pid, fid))
        rows.append({"PRODUCT_TYPE_ID": pid, "FUND_TYPE_ID": fid, "CREATED_ON": ctx.now, "CREATED_BY": ctx.defaults.get("user_id", 0)})
    ctx.db.insert("PRODUCT_FUNDS_TB", rows)
    return len(rows)


# ---------------------------------------------------------------- employees (Employee Code sheet) -> S_USERS_TB
EMP_TABLE = "S_USERS_TB"
EMP_ENTITY = "EMPLOYEE_USER"   # new XREF entity: older EMPLOYEE rows point at FUND_EMPLOYEES_TB ids


def _emp_defaults(ctx):
    """Values for the S_USERS_TB columns the sheet has no data for (config.yaml -> s_users.defaults)."""
    return (ctx.cfg.get("s_users") or {}).get("defaults") or {}


def _phone(value):
    """Mobile number, or None for the '000 00 0000000' placeholder."""
    text = to_text(value, 50)
    return text if text and any(ch not in "0 -+" for ch in text) else None


def _id_num(value):
    """ID card number as text: 923265268.0 -> '923265268', leading zeros kept."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return to_text(value, 50)


def employees(ctx, sys_):
    defaults = _emp_defaults(ctx)
    rows, seen = [], set()
    for r in ctx.src.sheet(sys_, "Employee Code"):
        code = norm_code(r.get("EMP_NO"))
        if code is None or code in seen:      # C sheet repeats each employee per payroll month
            continue
        seen.add(code)
        name = to_text(_first(r.get("EMP_NAME"), r.get("ARABIC_NAME_FULL"), r.get("ENGLISH_NAME_FULL")), 200)
        if not name:
            ctx.log_resolution(sys_, EMP_ENTITY, code, "employees", NOT_APPLIED, None,
                               "EMP_NAME is empty (USER_FULL_NAME is required)")
            continue
        # S_USERS_TB.EMP_ID stores the prefixed EMP_NO (S-60130 / C-18): it is the code column used on re-runs
        uid, new = _get_or_create(ctx, sys_, EMP_ENTITY, code, "employees", EMP_TABLE, "USER_ID", "EMP_ID", notes=name)
        if not new:
            continue
        emp_code = ctx.code(sys_, code)
        row = {
            "USER_ID": uid,
            "USER_NAME": emp_code,
            "USER_FULL_NAME": name,
            "JOB_TITLE": to_text(_first(r.get("JOB_DESC_A"), r.get("JOB_DESC_E"), r.get("JOB")), 200),
            "EMP_ID": emp_code,
            "ID_NUM": _id_num(r.get("CARD_NO")),
            "EMAIL": to_text(r.get("EMAIL"), 200),
            "CELULAR": _phone(r.get("MOBILE_NO")),
            "IS_LOAN_EMPLOYEE": 1,
            "CREATED_ON": ctx.now, "CREATED_BY": ctx.defaults.get("user_id", 0)}
        for col, value in defaults.items():   # default for columns without data (or empty in this row)
            if row.get(col) is None:
                row[col] = value
        rows.append(row)
    ctx.db.insert(EMP_TABLE, rows)
    return len(rows)


# ---------------------------------------------------------------- currencies (Currency sheet)
def _iso(ctx, sys_, code):
    code = norm_code(code)
    for r in ctx.src.sheet(sys_, "Currency"):
        if norm_code(r.get("CURRENCY_CODE")) == code:
            return (to_text(r.get("PMA_CURRENCY_CODE")) or "").upper() or None
    return None


def currencies(ctx, sys_):
    rows, langs = [], []
    for r in ctx.src.sheet(sys_, "Currency"):
        code = norm_code(r.get("CURRENCY_CODE"))
        iso = (to_text(r.get("PMA_CURRENCY_CODE")) or "").upper()
        if code is None:
            continue
        if not iso:
            ctx.log_resolution(sys_, "CURRENCY", code, "currencies", NOT_APPLIED, None, "No ISO code (PMA_CURRENCY_CODE) in the Currency sheet")
            continue
        cid, new = _get_or_create(ctx, sys_, "CURRENCY", code, "currencies", "CURRENCIES_TB", "CURR_ID",
                                  "CURR_ISO_CODE", table_code=iso, notes=iso)
        if not new:
            continue
        num, minor_a, minor_e = ISO.get(iso, (0, "-", "-"))
        name_a = to_text(r.get("DESC_A"), 100) or iso
        name_e = to_text(r.get("DESC_E"), 100) or iso
        audit = _audit(ctx, sys_, r)
        rows.append({"CURR_ID": cid, "CURR_NAME": name_a, "CURR_SYMBOL": to_text(r.get("SYMBLE"), 30) or iso,
                     "CURR_DECIMAL_PLACES": int(to_number(r.get("CURRENCY_DECIMAL_DIGIT")) or 2),
                     "CURR_NAME_DECIMAL": minor_a, "CURR_ISO_CD": num, "CURR_ISO_CODE": iso, "CURR_ISO_NUMBER": num,
                     "IS_CONVERTED": 0, "CURR_ARRANGEMENT": 0, **audit})
        langs.append({"CURR_ID": cid, "LANG_ID": ctx.langs["arabic"], "CURR_NAME": name_a, "CURR_NAME_DECIMAL": minor_a,
                      "UPDATED_ON": audit["UPDATED_ON"], "UPDATED_BY": audit["UPDATED_BY"]})
        langs.append({"CURR_ID": cid, "LANG_ID": ctx.langs["english"], "CURR_NAME": name_e, "CURR_NAME_DECIMAL": minor_e,
                      "UPDATED_ON": audit["UPDATED_ON"], "UPDATED_BY": audit["UPDATED_BY"]})
    ctx.db.insert("CURRENCIES_TB", rows)
    ctx.db.insert("CURRENCY_LANGS_TB", langs)
    return len(rows)


# ---------------------------------------------------------------- fund sources (Fund Source sheet)
def fund_sources(ctx, sys_, used_only=True):
    """Two passes over both systems: first the sources used by migrated loans (small ids,
    FUNDS_TB.SOURCE_ID is NUMBER(2)), then the remaining sheet rows (fund_sources_rest)."""
    statuses = {str(s) for s in ctx.cfg["source"].get("loan_statuses", [2, 3])}
    usage = {}
    for r in ctx.src.loans(sys_):
        if norm_code(r.get("LOAN_STATUS_CODE")) in statuses:
            c = norm_code(r.get("FUND_SOURCE_CODE"))
            usage[c] = usage.get(c, 0) + 1
    sheet = [r for r in ctx.src.sheet(sys_, "Fund Source") if norm_code(r.get("FUND_SOURCE_CODE")) is not None
             and (usage.get(norm_code(r.get("FUND_SOURCE_CODE")), 0) > 0) == used_only]
    sheet.sort(key=lambda r: -usage.get(norm_code(r.get("FUND_SOURCE_CODE")), 0))
    rows = []
    for r in sheet:
        code = norm_code(r.get("FUND_SOURCE_CODE"))
        desc = to_text(_first(r.get("FUND_SOURCE_DESC_A"), r.get("FUND_SOURCE_DESC_E")), 200) or code
        sid, new = _get_or_create(ctx, sys_, "FUND_SOURCE", code, "fund_sources", "C_FUND_SOURCES_CUST_CONTRIBUTION_TB", "SOURCE_ID", notes=desc)
        if new:
            rows.append({"SOURCE_ID": sid, "SOURCE_DESC": desc, **_audit(ctx, sys_, r)})
    ctx.db.insert("C_FUND_SOURCES_CUST_CONTRIBUTION_TB", rows)
    return len(rows)


# ---------------------------------------------------------------- funds (Loan App sheet, statuses 2 and 3)
def _customer_ids(ctx):
    if ctx.db.is_dry or not ctx.rules.get("check_customer_exists", True):
        return None
    try:
        return {int(x[0]) for x in ctx.db.query("SELECT CUST_ID FROM PROFILES_TB WHERE CUST_ID IS NOT NULL")}
    except Exception as exc:
        log.warning("Customer check disabled, could not read PROFILES_TB: %s", exc)
        return None


def _valid_statuses(ctx):
    """Configured FUND_STATUS_IDs that really exist in C_CONSTANTS_TB (CONSTANT_MAIN_ID 64)."""
    if ctx.db.is_dry:
        return None
    main = ctx.rules.get("fund_status_constant_main_id", 64)
    try:
        return {int(x[0]) for x in ctx.db.query("SELECT CONSTANT_ID FROM C_CONSTANTS_TB WHERE CONSTANT_MAIN_ID = :m", {"m": main})}
    except Exception as exc:
        log.warning("Could not read C_CONSTANTS_TB: %s", exc)
        return None


def loan_reference(ctx, sys_, app_no):
    """REFERENCE_NUMBER: system digit + loan number (Asala 1..., ACAD 2...)."""
    prefix = (ctx.cfg.get("loan_number_prefix") or {}).get(sys_, "")
    return f"{prefix}{int(app_no)}"


def _cust_id_max(ctx):
    """Largest CUST_ID the target accepts, read from the REAL column sizes
    (FUNDS_TB.CUST_ID, FUND_CUSTOMERS_TB.CUSTOMER_ID). Dry run: rules.cust_id_max_digits."""
    digits = ctx.rules.get("cust_id_max_digits", 9)
    if not ctx.db.is_dry:
        try:
            rows = ctx.db.query(
                "SELECT TABLE_NAME, COLUMN_NAME, DATA_PRECISION FROM ALL_TAB_COLUMNS "
                "WHERE OWNER = :o AND ((TABLE_NAME = 'FUNDS_TB' AND COLUMN_NAME = 'CUST_ID') "
                "OR (TABLE_NAME = 'FUND_CUSTOMERS_TB' AND COLUMN_NAME = 'CUSTOMER_ID'))",
                {"o": (ctx.cfg["target"].get("schema") or ctx.cfg["target"]["user"]).upper()})
            precisions = [int(p) for _, _, p in rows if p]
            if precisions:
                digits = min(precisions)
                log.info("Customer id columns in the database: %s -> max %d digits",
                         ", ".join(f"{t}.{c} NUMBER({p})" for t, c, p in rows), digits)
        except Exception as exc:
            log.warning("Could not read column sizes, using cust_id_max_digits=%d: %s", digits, exc)
    return 10 ** digits - 1, digits


def build_fund(ctx, sys_, r, valid_status=None):
    rules, d = ctx.rules, ctx.defaults
    app = r.get("APPLICATION_NO")
    errors = []

    def need(value, reason):
        if value is None:
            errors.append(reason)
        return value

    res = lambda entity, col, table=None, code_col=None, id_col=None, **kw: ctx.resolve(sys_, entity, r.get(col), "funds", table, code_col, id_col, **kw)

    branch, _, why = res("BRANCH", "COMPANY_BRANCH_CODE", "BRANCHES_TB")
    need(branch, f"BRANCH_ID: {why}")
    fund_type, _, why = res("FUND_TYPE", "LOAN_TYPE_CODE", "C_FUND_TYPES_TB", "FUND_CODE", "FUND_TYPE_ID")
    need(fund_type, f"FUND_TYPE_ID: {why}")
    product, _, why = res("PRODUCT_TYPE", "PRODUCT_TYPE_CODE", "C_PRODUCT_TYPES_TB", "PRODUCT_CODE", "PRODUCT_TYPE_ID")
    need(product, f"PRODUCT_TYPE_ID: {why}")
    purpose, _, why = res("FINANCING_PURPOSE", "LOAN_REASON_CODE", "C_FINANCING_PURPOSES_TB", "FINANCING_PURPOSE_CODE", "FINANCING_PURPOSE_ID")
    need(purpose, f"FINANCING_PURPOSE_ID: {why}")
    iso = _iso(ctx, sys_, r.get("CURRENCY_CODE"))
    curr, _, why = res("CURRENCY", "CURRENCY_CODE", "CURRENCIES_TB", "CURR_ISO_CODE", "CURR_ID", table_code=iso or "?")
    need(curr, f"CURR_ID: {why}")

    status = ctx.vmap("fund_status", r.get("LOAN_STATUS_CODE"))
    if status is None:
        errors.append(f"FUND_STATUS_ID: LOAN_STATUS_CODE {r.get('LOAN_STATUS_CODE')} has no value in value_maps.fund_status")
    elif valid_status is not None and int(status) not in valid_status:
        # document fixes the ids (2 -> 6, 3 -> 9): applied anyway, only reported
        ctx.log_resolution(sys_, "FUND_STATUS", norm_code(r.get("LOAN_STATUS_CODE")), "funds", "APPLIED - fixed value (warning)", status,
                           f"FUND_STATUS_ID {status} from the mapping document is not a CONSTANT_ID of C_CONSTANTS_TB main {rules.get('fund_status_constant_main_id', 64)} - please check")
    else:
        ctx.log_resolution(sys_, "FUND_STATUS", norm_code(r.get("LOAN_STATUS_CODE")), "funds", "APPLIED - fixed value", status,
                           f"LOAN_STATUS_CODE {r.get('LOAN_STATUS_CODE')} -> FUND_STATUS_ID {status} (mapping document)")
    period_type = need(ctx.vmap("installment_period_type", _first(r.get("PAYMENT_FREQUENCY_CODE"), 1)),
                       "INSTALLMENT_PERIOD_TYPE_ID: PAYMENT_FREQUENCY_CODE not in value_maps.installment_period_type")

    cust = ctx.csv_map("customer", sys_, r.get("CITIZEN_ID"))
    if cust is None:
        try:
            cust = int(r.get("CITIZEN_ID"))
        except (TypeError, ValueError):
            cust = None
    cmax, cdig = ctx.cust_id_limit
    if cust is None or cust > cmax:
        errors.append(f"CUST_ID: CITIZEN_ID {r.get('CITIZEN_ID')} does not fit NUMBER({cdig}) (add it to mappings/citizen_to_cust_id.csv)")

    # rejected / cancelled loans were never approved: fall back to the requested amount
    fin = (to_number(r.get(rules.get("financing_value_column", "APPROVED_LOAN_AMOUNT"))) or to_number(r.get("LOAN_AMOUNT"))
           or to_number(r.get("DEMANDED_LOAN_AMOUNT")))
    if not fin or fin <= 0:
        errors.append("FINANCING_VALUE: APPROVED_LOAN_AMOUNT, LOAN_AMOUNT and DEMANDED_LOAN_AMOUNT are empty")
    cnt = to_number(_first(r.get("FREQUENCY"), r.get("DEMANDED_FREQUENCY")))
    if not cnt or cnt <= 0 or cnt > 9999:
        errors.append(f"INSTALLMENT_CNT: invalid value {cnt}")

    # optional references: not applied -> NULL / default, reason in the resolution report
    source_id, _, _ = res("FUND_SOURCE", "FUND_SOURCE_CODE", "C_FUND_SOURCES_CUST_CONTRIBUTION_TB", record=False)
    if source_id is not None and source_id > 99:
        ctx.log_resolution(sys_, "FUND_SOURCE", norm_code(r.get("FUND_SOURCE_CODE")), "funds", NOT_APPLIED, source_id,
                           f"SOURCE_ID {source_id} does not fit FUNDS_TB.SOURCE_ID NUMBER(2) -> left NULL")
        source_id = None
    elif r.get("FUND_SOURCE_CODE") is not None:
        res("FUND_SOURCE", "FUND_SOURCE_CODE", "C_FUND_SOURCES_CUST_CONTRIBUTION_TB")
    emp, result, why = res(EMP_ENTITY, "LOAN_OFFICER", EMP_TABLE, "EMP_ID", "USER_ID", record=False)
    if emp is None and r.get("LOAN_OFFICER") is not None:
        ctx.log_resolution(sys_, EMP_ENTITY, norm_code(r.get("LOAN_OFFICER")), "funds", NOT_APPLIED, None,
                           f"{why} -> FUND_EMP_ID = {d.get('fund_emp_id', 0)} (document default)")
    elif emp is not None:
        ctx.log_resolution(sys_, EMP_ENTITY, norm_code(r.get("LOAN_OFFICER")), "funds", result, emp, why)

    if errors:
        return None, " | ".join(errors)

    cnt = int(cnt)

    # YEARLY_PROFIT_PER = INTEREST_RATE as it is in the Excel (no x12)
    yearly = round(to_number(r.get("INTEREST_RATE")) or 0, 3)
    if yearly > 999.999:
        return None, f"YEARLY_PROFIT_PER {yearly} too large for NUMBER(6,3)"
    # PROFIT_VALUE = INTEREST_AMT as it is in the Excel (no calculation)
    profit = to_number(r.get("INTEREST_AMT")) or 0
    ins_per = to_number(r.get("INSURANCE_PERCENT")) or 0
    ins_val = to_number(r.get("INSURANCE_AMOUNT")) or 0
    contrib = to_number(r.get("CLIENT_CONTRIBUTION_AMT")) or 0
    # TOTAL_FEES_VALUE = 0 for now (no calculation)
    months = 0
    for col in rules.get("grace_columns", ["GRACE_MONTHS", "GRACE_MONTHS_NUMBER"]):
        v = to_number(r.get(col))
        if v:
            months = int(v)
            break
    app_date, approval = to_date(r.get("APPLICATION_DATE")), to_date(r.get("APPROVAL_DATE"))
    disb_date = to_date(r.get("DISBURSEMENT_DATE"))
    first = to_date(r.get("FIRST_INSTALL_DATE"))
    if first is None:
        base = disb_date or approval or app_date
        first = _add_months(base, 1 + months) if base else None
    if first is None:
        return None, "FIRST_INSTALLMENT_DATE: no FIRST_INSTALL_DATE and no date to derive it"

    return {
        "REFERENCE_NUMBER": loan_reference(ctx, sys_, app),
        "BRANCH_ID": branch, "CUST_ID": cust, "FUND_TYPE_ID": fund_type, "PRODUCT_TYPE_ID": product,
        "FINANCING_PURPOSE_ID": purpose,
        "FUND_DESCRIPTION": to_text(_first(r.get("LOAN_USE_DESC"), r.get("PROJECT_DESCRIPTION")), 2000),
        "GOODS_VALUE": round(fin + contrib, 3), "CURR_ID": curr, "CUSTOMER_CONTRIBUTION": round(contrib, 3),
        "FINANCING_VALUE": round(fin, 3), "INSTALLMENT_CNT": cnt, "YEARLY_PROFIT_PER": yearly,
        "PROFIT_VALUE": round(profit, 3), "INSURANCE_PER": ins_per, "INSURANCE_VALUE": round(ins_val, 3),
        "TOTAL_FEES_VALUE": 0, "TOTAL_CREDIT_VALUE": round(fin + profit + ins_val, 3),
        # installment values and grace days: 0 for now (no calculation)
        "INSTALLMENT_VALUE": 0, "INST_PRINCIPLE_VALUE": 0, "INST_PROFIT_VALUE": 0,
        "GRACE_PERIOD": months, "GRACE_TYPE_ID": ctx.vmaps.get("grace_type_id"),
        "GRACE_PERIOD_IN_DAYS": 0,
        # START_DUE_DATE (default date) is not set
        "FIRST_INSTALLMENT_DATE": first, "INSTALLMENT_PERIOD_TYPE_ID": period_type,
        "PAYMENT_PERIOD_TYPE_ID": d.get("payment_period_type_id", 1), "PAYMENT_PERIOD": d.get("payment_period", 0),
        "START_PAYMENT_DATE": approval,
        # INSURANCE_PAY_FLAG, INSTALLMENT_ROUND_FLAG, ADD_DECIMAL_FLAG: not inserted -> table DEFAULT (1)
        "FINANCING_INSURANCE": 1 if ins_val > 0 else 0,
        "AGENT_FUND_ORDER": int(to_number(r.get("CYCLE")) or 0) or None,
        "RESCHEDULE_COUNT": int(to_number(r.get("RESCHEDULING_TIMES")) or 0),
        # RESTRUCTURE_COUNT: not inserted -> table DEFAULT (0); the flag does not give the number of restructures
        "IS_RESCHEDULED": 1 if norm_code(r.get("RESCHEDULE_FLAG")) == "1" else 0,
        "FUND_STATUS_ID": status,
        "APPLYED_ON": app_date, "APPLYED_BY": d.get("user_id", 0),
        "APPROVED_ON": approval, "APPROVED_BY": d.get("user_id", 0),
        "REJECTED_ON": to_date(r.get("REJECT_DATE")), "CANCELED_ON": to_date(r.get("DECLINE_DATE")),
        "EXECUTED_ON": to_date(r.get("DISBURSEMENT_DATE")),
        "EXECUTED_BY": d.get("user_id", 0),
        "FUND_EMP_ID": emp if emp is not None else d.get("fund_emp_id", 0),
        "GOT_FUND_FLAG": 0,
        "LAST_CALC_UPDATED_ON": to_date(r.get("DATE_OF_CALCULATION")),
        "PAYMENT_TECIPIENT_ID": d.get("payment_recipient_id", 1),
        "FINANCING_PURPOSE_DESCRIPTION": to_text(r.get("LOAN_REASON"), 2000),
        # GUARANTOR_CONTRIBUTION_PER, HAS_EXT_FACILITIES_FLAG (table DEFAULT 0), OTHER_DUE_VALUE, ACTIVITY_PLACE: not set
        "SOURCE_ID": source_id,
        # BANK_ID: not saved (document: "we don't need to save any data related to bank")
        "CREATED_ON": to_date(r.get("CREATE_DATE")) or ctx.now, "CREATED_BY": d.get("user_id", 0),
        "UPDATED_ON": to_date(r.get("MODIFY_DATE")), "UPDATED_BY": ctx.user(sys_, r.get("MODIFY_USER")),
    }, None


def funds(ctx, sys_, limit=None):
    statuses = {str(s) for s in ctx.cfg["source"].get("loan_statuses", [2, 3])}
    cust_ids, valid_status = _customer_ids(ctx), _valid_statuses(ctx)
    ctx.cust_id_limit = _cust_id_max(ctx)
    existing_refs = ctx.db.table_codes("FUNDS_TB", "REFERENCE_NUMBER", "FUND_ID")
    flush_every = ctx.db.batch_size * 5
    funds_rows, cust_rows, xref_count = [], [], 0
    done = skipped = 0

    def flush():
        ctx.db.insert("FUNDS_TB", funds_rows)
        ctx.db.insert("FUND_CUSTOMERS_TB", cust_rows)
        ctx.db.commit()
        funds_rows.clear(); cust_rows.clear()

    for r in ctx.src.loans(sys_):
        if norm_code(r.get("LOAN_STATUS_CODE")) not in statuses:
            continue
        try:
            app_no = int(r.get("APPLICATION_NO"))
        except (TypeError, ValueError):
            ctx.reject(sys_, "funds", r.get("APPLICATION_NO"), "APPLICATION_NO is not numeric")
            continue
        ref = loan_reference(ctx, sys_, app_no)
        if ref.upper() in existing_refs or ctx.db.xref_get(sys_, "FUND", app_no) is not None:
            skipped += 1
            continue
        row, err = build_fund(ctx, sys_, r, valid_status)
        if err is None and cust_ids is not None and row["CUST_ID"] not in cust_ids:
            err = f"CUST_ID: {row['CUST_ID']} not found in PROFILES_TB"
        if err:
            ctx.reject(sys_, "funds", app_no, err)
            continue
        fund_id = ctx.db.next_id("FUNDS_TB", "FUND_ID")
        # rejected (6) / cancelled (7) loans have no FUND_FILE_NO
        no_file = {norm_code(x) for x in ctx.rules.get("no_file_no_statuses", [6, 7])}
        file_no = None if norm_code(r.get("LOAN_STATUS_CODE")) in no_file else ctx.db.next_id("FUNDS_TB", "FUND_FILE_NO")
        row = {"FUND_ID": fund_id, "FUND_FILE_NO": file_no, **row}
        funds_rows.append(row)
        cust_rows.append({"FUND_ID": fund_id, "CUSTOMER_ID": row["CUST_ID"]})
        ctx.db.xref_save(sys_, "FUND", app_no, fund_id, f"FUNDS_TB {ref}")
        done += 1
        if len(funds_rows) >= flush_every:
            flush()
            log.info("  %s: %d loans loaded", sys_, done)
        if limit and done >= limit:
            break
    flush()
    if skipped:
        log.info("  %s: %d loans already in FUNDS_TB / MIG_CODE_XREF (skipped)", sys_, skipped)
    return done


STEPS = [
    ("branches", branches),
    ("fund_types", fund_types),
    ("purposes", purposes),
    ("product_types", product_types),
    ("product_funds", product_funds),
    ("employees", employees),
    ("currencies", currencies),
    ("fund_sources", fund_sources),
    ("fund_sources_rest", lambda ctx, sys_: fund_sources(ctx, sys_, used_only=False)),
    ("funds", funds),
    ("guarantors", guarantors),
]

NOT_EXECUTED = [
    ("Product Details sheet -> C_PRODUCT_TYPE_DTS_TB / C_PRODUCT_TYPES_TB limits", "commented out in the mapping document"),
    ("Product Master sheet -> C_PRODUCT_TYPES_TB", "commented out in the mapping document (only used for PRODUCT_FUNDS_TB)"),
    ("BANK_CODE -> FUNDS_TB.BANK_ID", "document: we don't need to save any data related to bank"),
    ("App Status, Decline, Exception, Job Nature/Sub/Sub2, Knowing, Loan Status, Location, Payment Frequency, Reject, PMA User Type -> C_CONSTANTS_TB",
     "table listed without a column mapping"),
    ("PROFILE_WORKS_TB, FUND_SOURCES_CUST_CONTRIBUTION_TB", "table listed without a column mapping"),
    ("User App -> S_USERS_TB, S_USER_PERMS_TB, S_GROUP_USERS_TB, ROLE_USERS_TB", "table listed without a column mapping (S_USERS_TB is filled from the Employee Code sheet)"),
]
