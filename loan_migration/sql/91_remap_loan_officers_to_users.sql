-- Switch the loan officer of already-migrated loans from FUND_EMPLOYEES_TB ids to S_USERS_TB ids.
--
-- How a loan finds its new user:
--   FUNDS_TB.FUND_ID      -> MIG_CODE_XREF 'FUND'          (gives the loan's source system: ASALA / ACAD)
--   FUNDS_TB.FUND_EMP_ID  -> MIG_CODE_XREF 'EMPLOYEE'      (old FUND_EMPLOYEES_TB id -> employee number)
--   employee number       -> MIG_CODE_XREF 'EMPLOYEE_USER' (same system -> new S_USERS_TB.USER_ID)
--
-- Safe to run again: every changed loan is first saved in MIG_FUND_EMP_BACKUP, and loans already
-- in that table are never changed a second time. Step 5 undoes the change.

-- 1. Backup table (run once; ignore ORA-00955 "name is already used" on later runs)
CREATE TABLE MIG_FUND_EMP_BACKUP (
  FUND_ID          NUMBER PRIMARY KEY,
  OLD_FUND_EMP_ID  NUMBER,
  NEW_FUND_EMP_ID  NUMBER,
  CHANGED_ON       DATE DEFAULT SYSDATE
);

-- 2. Preview: how many loans will change, per system (nothing is changed here)
SELECT x.SOURCE_SYSTEM, COUNT(*) AS loans_to_switch
FROM   FUNDS_TB f
JOIN   MIG_CODE_XREF x ON x.ENTITY_TYPE = 'FUND'          AND x.TARGET_ID = f.FUND_ID
JOIN   MIG_CODE_XREF o ON o.ENTITY_TYPE = 'EMPLOYEE'      AND o.SOURCE_SYSTEM = x.SOURCE_SYSTEM AND o.TARGET_ID = f.FUND_EMP_ID
JOIN   MIG_CODE_XREF n ON n.ENTITY_TYPE = 'EMPLOYEE_USER' AND n.SOURCE_SYSTEM = o.SOURCE_SYSTEM AND n.LEGACY_CODE = o.LEGACY_CODE
WHERE  NVL(f.FUND_EMP_ID, 0) <> 0
AND    NOT EXISTS (SELECT 1 FROM MIG_FUND_EMP_BACKUP b WHERE b.FUND_ID = f.FUND_ID)
GROUP  BY x.SOURCE_SYSTEM;

-- 3. Save old -> new for every loan that will change
INSERT INTO MIG_FUND_EMP_BACKUP (FUND_ID, OLD_FUND_EMP_ID, NEW_FUND_EMP_ID)
SELECT f.FUND_ID, f.FUND_EMP_ID, n.TARGET_ID
FROM   FUNDS_TB f
JOIN   MIG_CODE_XREF x ON x.ENTITY_TYPE = 'FUND'          AND x.TARGET_ID = f.FUND_ID
JOIN   MIG_CODE_XREF o ON o.ENTITY_TYPE = 'EMPLOYEE'      AND o.SOURCE_SYSTEM = x.SOURCE_SYSTEM AND o.TARGET_ID = f.FUND_EMP_ID
JOIN   MIG_CODE_XREF n ON n.ENTITY_TYPE = 'EMPLOYEE_USER' AND n.SOURCE_SYSTEM = o.SOURCE_SYSTEM AND n.LEGACY_CODE = o.LEGACY_CODE
WHERE  NVL(f.FUND_EMP_ID, 0) <> 0
AND    NOT EXISTS (SELECT 1 FROM MIG_FUND_EMP_BACKUP b WHERE b.FUND_ID = f.FUND_ID);

-- 4. Switch the loans (only the ones just saved and not switched yet)
UPDATE FUNDS_TB f
SET    f.FUND_EMP_ID = (SELECT b.NEW_FUND_EMP_ID FROM MIG_FUND_EMP_BACKUP b WHERE b.FUND_ID = f.FUND_ID)
WHERE  EXISTS (SELECT 1 FROM MIG_FUND_EMP_BACKUP b
               WHERE b.FUND_ID = f.FUND_ID AND f.FUND_EMP_ID = b.OLD_FUND_EMP_ID);

COMMIT;

-- Check: loans that still have an officer that is not a new user (should be 0 or explained)
SELECT COUNT(*) FROM FUNDS_TB f
WHERE  NVL(f.FUND_EMP_ID, 0) <> 0
AND    NOT EXISTS (SELECT 1 FROM MIG_CODE_XREF n WHERE n.ENTITY_TYPE = 'EMPLOYEE_USER' AND n.TARGET_ID = f.FUND_EMP_ID);

-- 5. UNDO (only if needed)
-- UPDATE FUNDS_TB f
-- SET    f.FUND_EMP_ID = (SELECT b.OLD_FUND_EMP_ID FROM MIG_FUND_EMP_BACKUP b WHERE b.FUND_ID = f.FUND_ID)
-- WHERE  EXISTS (SELECT 1 FROM MIG_FUND_EMP_BACKUP b WHERE b.FUND_ID = f.FUND_ID AND f.FUND_EMP_ID = b.NEW_FUND_EMP_ID);
-- DELETE FROM MIG_FUND_EMP_BACKUP;
-- COMMIT;
