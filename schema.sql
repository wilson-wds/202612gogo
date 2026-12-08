PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS SystemSettings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    platform_name TEXT NOT NULL DEFAULT '金融代辦同業互助與案件協作系統',
    default_split_ratio REAL NOT NULL DEFAULT 0.50,
    default_fee_rate_pct REAL NOT NULL DEFAULT 8.0,
    demo_mode INTEGER NOT NULL DEFAULT 1,
    demo_max_cases INTEGER NOT NULL DEFAULT 15,
    max_upload_mb INTEGER NOT NULL DEFAULT 10,
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

INSERT OR IGNORE INTO SystemSettings (id, platform_name, default_split_ratio, default_fee_rate_pct, demo_mode, demo_max_cases, max_upload_mb)
VALUES (1, '金融代辦同業互助與案件協作系統', 0.50, 8.0, 1, 15, 10);

CREATE TABLE IF NOT EXISTS Users (
    user_id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    display_name TEXT NOT NULL,
    agency_name TEXT NOT NULL DEFAULT '合作同業',
    phone TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL CHECK (role IN ('BOSS', 'AGENT', 'AUDITOR')),
    is_active INTEGER NOT NULL DEFAULT 1,
    last_login_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS Sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (user_id) REFERENCES Users(user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS SiteVisitStats (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    real_visits INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

INSERT OR IGNORE INTO SiteVisitStats (id, real_visits) VALUES (1, 0);

CREATE TABLE IF NOT EXISTS CoopCases (
    case_id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_no TEXT NOT NULL UNIQUE,
    client_alias TEXT NOT NULL,
    client_id_masked TEXT NOT NULL DEFAULT '',
    client_phone_masked TEXT NOT NULL DEFAULT '',
    loan_category TEXT NOT NULL CHECK (loan_category IN ('MORTGAGE', 'AUTO_LOAN', 'PERSONAL_CREDIT', 'BUSINESS_LOAN', 'DEBT_CONSOLIDATION', 'OTHER')),
    target_amount INTEGER NOT NULL CHECK (target_amount > 0),
    monthly_income INTEGER NOT NULL DEFAULT 0,
    unsecured_debt INTEGER NOT NULL DEFAULT 0,
    risk_tag TEXT NOT NULL DEFAULT 'NORMAL' CHECK (risk_tag IN ('NORMAL', 'HIGH_DBR', 'RECENT_INQUIRY', 'THIN_FILE', 'ALERT')),
    income_proof_type TEXT NOT NULL DEFAULT 'PAYSLIP_BANK',
    asset_note TEXT NOT NULL DEFAULT '',
    condition_summary TEXT NOT NULL,
    coop_need_type TEXT NOT NULL CHECK (coop_need_type IN ('CHANNEL_MATCH', 'CASE_TRANSFER', 'JOINT_UNDERTAKE', 'RISK_CHECK')),
    split_ratio REAL NOT NULL DEFAULT 0.50,
    est_fee_rate_pct REAL NOT NULL DEFAULT 8.0,
    follow_up_date TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'IN_PROGRESS', 'APPROVED', 'CLOSED', 'REJECTED')),
    approved_amount INTEGER NOT NULL DEFAULT 0,
    settled_commission INTEGER NOT NULL DEFAULT 0,
    owner_user_id INTEGER NOT NULL,
    partner_user_id INTEGER,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (owner_user_id) REFERENCES Users(user_id),
    FOREIGN KEY (partner_user_id) REFERENCES Users(user_id)
);

CREATE TABLE IF NOT EXISTS CaseProgressLogs (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL,
    action_type TEXT NOT NULL CHECK (action_type IN ('CREATE', 'ACCEPT_COOP', 'UPDATE_STATUS', 'SETTLE_COMMISSION', 'NOTE')),
    old_status TEXT,
    new_status TEXT,
    approved_amount INTEGER NOT NULL DEFAULT 0,
    commission_total INTEGER NOT NULL DEFAULT 0,
    owner_share INTEGER NOT NULL DEFAULT 0,
    partner_share INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    operator_name TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (case_id) REFERENCES CoopCases(case_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS CaseAttachments (
    file_id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL,
    doc_type TEXT NOT NULL CHECK (doc_type IN ('JCIC_REPORT', 'INCOME_PROOF', 'PROPERTY_DOC', 'ID_MASKED', 'OTHER')),
    original_filename TEXT NOT NULL,
    stored_filename TEXT NOT NULL,
    file_size_kb REAL NOT NULL DEFAULT 0,
    remark TEXT NOT NULL DEFAULT '',
    uploaded_by TEXT NOT NULL,
    uploaded_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (case_id) REFERENCES CoopCases(case_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS AuditLogs (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    operator_name TEXT NOT NULL,
    role TEXT NOT NULL,
    action_type TEXT NOT NULL,
    target_table TEXT NOT NULL,
    target_id TEXT NOT NULL,
    detail_json TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
