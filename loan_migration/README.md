# ترحيل طلبات القروض (أصالة / ACAD) إلى RHODES_BANKING

سكربت Python يطبّق ملف الـ Mapping (النسخة المعدّلة) على ملف `Combined File - Loans Applications.xlsx`
ويُدخل البيانات في Oracle مباشرة، أو يولّد CSV وسكربت SQL بدون اتصال (Dry run).

## 1. التثبيت (مرة واحدة)

1. ثبّت Python 3.10+ من python.org وعلّم على **Add Python to PATH**.
2. فك الملف المضغوط وضع ملف الإكسل بجانب `config.yaml`.
3. من Command Prompt داخل المجلد:
```
pip install -r requirements.txt
```

## 2. خطوات التشغيل

| # | الأمر | ماذا يفعل |
|---|---|---|
| 1 | `python run_migration.py init-maps` | يولّد `mappings/citizen_to_cust_id.csv` (العملاء الذين رقمهم أطول من 9 خانات) و `mappings/user_to_user_id.csv` (اختياري). عبّئ `TARGET_ID`. |
| 2 | `python run_migration.py constants --main 64` | (اختياري) يعرض حالات طلب التمويل للتأكد من أن 6 و 9 صحيحة. |
| 3 | عدّل `config.yaml` | كل سطر عليه `# FILL`. |
| 4 | `python run_migration.py run --dry-run` | تشغيل كامل بدون قاعدة (يفترض قاعدة فارغة) → `output/dry_run_*/`. |
| 5 | `python run_migration.py run --limit 100` | تجربة 100 قرض لكل نظام. |
| 6 | `python run_migration.py run` | الترحيل الكامل. |

كلمة السر من متغير البيئة: `set RHODES_DB_PASSWORD=...` (PowerShell: `$env:RHODES_DB_PASSWORD="..."`).

## 3. ماذا يُرحَّل (حسب ملف الـ Mapping المعدّل)

| الخطوة | المصدر | الهدف | البحث عن الكود |
|---|---|---|---|
| branches | Branch Code | `BRANCHES_TB`, `BRANCH_LANGS_TB`, `BRANCH_CONTACT_DTS_TB` | MIG_CODE_XREF |
| fund_types | Loan Type | `C_FUND_TYPES_TB` | `FUND_CODE` ثم XREF |
| purposes | Loan Reason | `C_FINANCING_PURPOSES_TB`, `..._LANGS_TB` | `FINANCING_PURPOSE_CODE` ثم XREF |
| product_types | Product Type | `C_PRODUCT_TYPES_TB`, `C_PRODUCT_TYPE_LANGS_TB` | `PRODUCT_CODE` ثم XREF |
| product_funds | Product Master (PRODUCT_TYPE_CODE + LOAN_TYPE_CODE) | `PRODUCT_FUNDS_TB` | الجدولان أعلاه |
| employees | Employee Code | `FUND_EMPLOYEES_TB` | MIG_CODE_XREF |
| currencies | Currency | `CURRENCIES_TB`, `CURRENCY_LANGS_TB` | `CURR_ISO_CODE` ثم XREF |
| fund_sources(_rest) | Fund Source | `C_FUND_SOURCES_CUST_CONTRIBUTION_TB` | MIG_CODE_XREF |
| funds | Loan App (حالة 2 و 3) | `FUNDS_TB`, `FUND_CUSTOMERS_TB` | `REFERENCE_NUMBER` ثم XREF |

**قاعدة البحث (ملاحظة الملف):** إذا كان الكود محفوظاً في نفس الجدول → يُبحث فيه. إذا لا → يُبحث في `MIG_CODE_XREF`.
إذا وُجد → يُطبَّق ولا يُدخل مرة ثانية. إذا لم يوجد → جداول الأكواد: يُنشأ صف جديد ويُحفظ في `MIG_CODE_XREF`؛
القروض: لا يُطبَّق، والسبب يُكتب في التقرير.

**لا يُنفَّذ (حسب الملف):** Product Details، Product Master → `C_PRODUCT_TYPES_TB`، أي بيانات بنك،
والجداول المذكورة بدون Mapping (`C_CONSTANTS_TB` للأكواد، `PROFILE_WORKS_TB`، `FUND_SOURCES_CUST_CONTRIBUTION_TB`،
`S_USER_PERMS_TB`، `S_GROUP_USERS_TB`، `ROLE_USERS_TB`). هذه الجداول لا يلمسها السكربت.
`S_USERS_TB` يُعبّأ من شيت Employee Code (بدل `FUND_EMPLOYEES_TB`)، والقيم الافتراضية للأعمدة التي ليس لها بيانات في `config.yaml` → `s_users.defaults`.

## 4. التقارير بعد كل تشغيل (`output/`)

- `resolution_<run>.csv`: لكل كود، كيف حُلَّ (`APPLIED - found in target table` / `APPLIED - found in MIG_CODE_XREF` /
  `CREATED` / `NOT APPLIED`) مع **السبب** والـ ID وعدد الصفوف.
- `rejects_<run>.csv`: القروض التي لم تُرحَّل وسبب كل واحد.
- `migration_<run>.log`: السجل الكامل والملخص.
- في Dry run: CSV لكل جدول + `load_all.sql`.

التشغيل **قابل للإعادة**: ما وُجد في الجدول أو في `MIG_CODE_XREF` لا يُدخل مرة ثانية.

## 5. قرارات تحتاج تأكيد (في `config.yaml`)

- الأكواد تُسبق بحرف النظام (`S-10`, `C-10`) لأن نفس الكود يعني شيئاً مختلفاً بين النظامين. `REFERENCE_NUMBER` = رقم النظام + رقم القرض: أصالة `11010000334`، ACAD `21010001075`.
- `INTEREST_RATE` شهرية في المصدر → `interest_rate_multiplier: 12`. ضعها `1` للنسخ كما هي.
- `PROFIT_VALUE`: `INTEREST_AMT` = 0 دائماً في المصدر → يُحسب الربح الثابت.
- `FUNDS_TB.SOURCE_ID` هو `NUMBER(2)`: لذلك تُنشأ أولاً مصادر التمويل المستعملة في القروض المرحَّلة (68 مصدراً → IDs حتى 68)، ثم الباقي.
- العملات الموجودة مسبقاً (حسب ISO) تُستعمل ولا تُكرر؛ أكواد ACAD المكررة لنفس العملة (يورو، شيكل) تُربط بنفس `CURR_ID`.

## 6. حالة القرض (آخر تعديل على الملف)

`LOAN_STATUS_CODE = 2` → `FUND_STATUS_ID = 6` ، `LOAN_STATUS_CODE = 3` → `FUND_STATUS_ID = 9` (مضبوطة في `config.yaml`).
إذا لم تكن 6 أو 9 موجودة في `C_CONSTANTS_TB` (main 64) يُطبَّق الرقم مع تحذير في تقرير resolution.

## 7. قبل التشغيل على القاعدة الحقيقية

1. **نسخة احتياطية** من الـ Schema (أو على الأقل الجداول التي يكتب فيها السكربت، القائمة في القسم 3).
2. جرّب أولاً على **قاعدة اختبار** نسخة من الحقيقية: `run --limit 100` ثم `run` كامل، وراجع التقارير و `sql/90_reconciliation.sql`.
3. المستخدم يحتاج صلاحية `INSERT` على جداول القسم 3 و `SELECT` على `PROFILES_TB`, `C_CONSTANTS_TB`,
   وصلاحية `CREATE TABLE` (مرة واحدة لـ `MIG_CODE_XREF`)، أو أنشئه يدوياً من `sql/00_create_mig_tables.sql`
   وضع `create_mig_tables: false`.
4. إذا التطبيق يستعمل Sequences للـ IDs ضع أسماءها في `target.id_strategy` بدل `max`.
5. شغّل في وقت لا يُدخل فيه أحد بيانات على النظام (طريقة `max` تحسب MAX+1 عند بداية التشغيل).
