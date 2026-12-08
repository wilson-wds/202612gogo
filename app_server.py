import csv
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import sys
import threading
import webbrowser
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

BASE_VISITORS = 750
BOOST_STEP_VISITS = 50
BOOST_INTERVAL_SECONDS = 12 * 3600
VISIT_ANCHOR_TS = datetime.fromisoformat("2026-12-08T00:00:00+08:00").timestamp()
ALLOWED_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".doc", ".docx", ".xls", ".xlsx", ".csv", ".txt"}


def resource_path(name: str) -> Path:
    if hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / name
    return Path(__file__).resolve().parent / name


def runtime_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


class AppError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def hash_password(raw: str, salt: str = "") -> str:
    if not salt:
        salt = secrets.token_hex(8)
    digest = hashlib.pbkdf2_hmac("sha256", raw.encode("utf-8"), salt.encode("utf-8"), 35000).hex()
    return f"{salt}${digest}"


def verify_password(raw: str, stored: str) -> bool:
    if "$" not in stored:
        return False
    salt, _ = stored.split("$", 1)
    return secrets.compare_digest(hash_password(raw, salt), stored)


class CoopDatabase:
    def __init__(self, db_path: Path, schema_path: Path):
        self.db_path = db_path
        self.schema_path = schema_path
        self._lock = threading.Lock()
        self._init_db()

    @contextmanager
    def tx(self):
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=8)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA busy_timeout = 5000;")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_db(self):
        sql = self.schema_path.read_text(encoding="utf-8")
        with self.tx() as conn:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.executescript(sql)

            # Ensure new columns exist if upgrading an older database file
            cols = {r[1] for r in conn.execute("PRAGMA table_info(CoopCases)").fetchall()}
            alter_stmts = [
                ("unsecured_debt", "ALTER TABLE CoopCases ADD COLUMN unsecured_debt INTEGER NOT NULL DEFAULT 0"),
                ("risk_tag", "ALTER TABLE CoopCases ADD COLUMN risk_tag TEXT NOT NULL DEFAULT 'NORMAL'"),
                ("income_proof_type", "ALTER TABLE CoopCases ADD COLUMN income_proof_type TEXT NOT NULL DEFAULT 'PAYSLIP_BANK'"),
                ("asset_note", "ALTER TABLE CoopCases ADD COLUMN asset_note TEXT NOT NULL DEFAULT ''"),
                ("est_fee_rate_pct", "ALTER TABLE CoopCases ADD COLUMN est_fee_rate_pct REAL NOT NULL DEFAULT 8.0"),
                ("follow_up_date", "ALTER TABLE CoopCases ADD COLUMN follow_up_date TEXT NOT NULL DEFAULT ''"),
                ("approved_amount", "ALTER TABLE CoopCases ADD COLUMN approved_amount INTEGER NOT NULL DEFAULT 0"),
                ("settled_commission", "ALTER TABLE CoopCases ADD COLUMN settled_commission INTEGER NOT NULL DEFAULT 0"),
            ]
            for col_name, stmt in alter_stmts:
                if col_name not in cols:
                    conn.execute(stmt)

            cnt = conn.execute("SELECT COUNT(*) AS c FROM Users").fetchone()["c"]
            if cnt == 0:
                conn.execute(
                    """
                    INSERT INTO Users (username, password_hash, display_name, agency_name, phone, role)
                    VALUES (?, ?, ?, ?, ?, 'BOSS')
                    """,
                    ("admin", hash_password("1234"), "平台管理主管", "威爾金融協作總部", "0900-000-000"),
                )
                conn.execute(
                    """
                    INSERT INTO Users (username, password_hash, display_name, agency_name, phone, role)
                    VALUES (?, ?, ?, ?, ?, 'AGENT')
                    """,
                    ("agent01", hash_password("1234"), "林專員（房信貸/整合）", "中區速貸顧問", "0912-345-678"),
                )
                conn.execute(
                    """
                    INSERT INTO Users (username, password_hash, display_name, agency_name, phone, role)
                    VALUES (?, ?, ?, ?, ?, 'AGENT')
                    """,
                    ("agent02", hash_password("1234"), "張專員（二胎/企業週轉）", "南區金流協作", "0933-888-999"),
                )

            case_cnt = conn.execute("SELECT COUNT(*) AS c FROM CoopCases").fetchone()["c"]
            if case_cnt == 0:
                owner = conn.execute("SELECT user_id FROM Users WHERE username = 'agent01'").fetchone()
                if owner:
                    today_s = date.today().isoformat()
                    conn.execute(
                        """
                        INSERT INTO CoopCases (
                            case_no, client_alias, client_id_masked, client_phone_masked,
                            loan_category, target_amount, monthly_income, unsecured_debt,
                            risk_tag, income_proof_type, asset_note, condition_summary,
                            coop_need_type, split_ratio, est_fee_rate_pct, follow_up_date,
                            status, owner_user_id
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?)
                        """,
                        (
                            "CB-2612-001",
                            "彰化自營商王先生",
                            "N123***456",
                            "0912-***-111",
                            "BUSINESS_LOAN",
                            1200000,
                            95000,
                            380000,
                            "HIGH_DBR",
                            "BANK_STATEMENT",
                            "名下有 2021 年商用貨車一輛（已清償）",
                            "公司營運擴充週轉需 120 萬，銀行無擔保負債比偏高，尋求有企業週轉或商用車融資通道的同業共同承作。",
                            "CHANNEL_MATCH",
                            0.50,
                            8.0,
                            today_s,
                            owner["user_id"],
                        ),
                    )
                    cid = conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
                    conn.execute(
                        """
                        INSERT INTO CaseProgressLogs (case_id, action_type, old_status, new_status, note, operator_name)
                        VALUES (?, 'CREATE', NULL, 'OPEN', '發布示範互助案件：自營商週轉與通道媒合', '林專員（房信貸/整合）')
                        """,
                        (cid,),
                    )

    def write_audit(self, conn, operator_name: str, role: str, action_type: str, target_table: str, target_id: str, detail: dict = None):
        conn.execute(
            """
            INSERT INTO AuditLogs (operator_name, role, action_type, target_table, target_id, detail_json)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (operator_name, role, action_type, target_table, str(target_id), json.dumps(detail or {}, ensure_ascii=False)),
        )


class CoopService:
    def __init__(self, db: CoopDatabase, upload_dir: Path, backup_dir: Path):
        self.db = db
        self.upload_dir = upload_dir
        self.backup_dir = backup_dir
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self.backup_dir.mkdir(parents=True, exist_ok=True)

    def get_visit_stats(self, increment: bool = False) -> dict:
        with self.db.tx() as conn:
            if increment:
                conn.execute(
                    "UPDATE SiteVisitStats SET real_visits = real_visits + 1, updated_at = datetime('now', 'localtime') WHERE id = 1"
                )
            row = conn.execute("SELECT real_visits FROM SiteVisitStats WHERE id = 1").fetchone()
            real_visits = int(row["real_visits"]) if row else 0

        now_ts = datetime.now().timestamp()
        intervals = int(max(0.0, now_ts - VISIT_ANCHOR_TS) // BOOST_INTERVAL_SECONDS)
        auto_boost = intervals * BOOST_STEP_VISITS
        return {
            "total_visits": BASE_VISITORS + auto_boost + real_visits,
            "base_visitors": BASE_VISITORS,
            "auto_boost": auto_boost,
            "real_visits": real_visits,
        }

    def get_settings(self) -> dict:
        with self.db.tx() as conn:
            return dict(conn.execute("SELECT * FROM SystemSettings WHERE id = 1").fetchone())

    def update_settings(self, payload: dict, operator_name: str) -> dict:
        platform_name = (payload.get("platform_name") or "").strip() or "金融代辦同業互助與案件協作系統"
        split_ratio = float(payload.get("default_split_ratio", 50)) / 100.0
        default_fee_rate_pct = float(payload.get("default_fee_rate_pct", 8.0))
        demo_mode = 1 if int(payload.get("demo_mode", 1)) == 1 else 0
        demo_max_cases = max(1, int(payload.get("demo_max_cases", 15)))
        max_upload_mb = max(1, min(50, int(payload.get("max_upload_mb", 10))))

        if not (0.0 <= split_ratio <= 1.0):
            raise AppError("預設拆帳比例須介於 0% ~ 100% 之間")
        if default_fee_rate_pct < 0 or default_fee_rate_pct > 50:
            raise AppError("預設服務費率須介於 0% ~ 50% 之間")

        with self.db.tx() as conn:
            conn.execute(
                """
                UPDATE SystemSettings
                SET platform_name = ?,
                    default_split_ratio = ?,
                    default_fee_rate_pct = ?,
                    demo_mode = ?,
                    demo_max_cases = ?,
                    max_upload_mb = ?,
                    updated_at = datetime('now', 'localtime')
                WHERE id = 1
                """,
                (platform_name, split_ratio, default_fee_rate_pct, demo_mode, demo_max_cases, max_upload_mb),
            )
            self.db.write_audit(conn, operator_name, "BOSS", "UPDATE_SETTINGS", "SystemSettings", "1", payload)
            return dict(conn.execute("SELECT * FROM SystemSettings WHERE id = 1").fetchone())

    def login(self, username: str, password: str) -> dict:
        with self.db.tx() as conn:
            user = conn.execute("SELECT * FROM Users WHERE username = ?", (username.strip(),)).fetchone()
            if not user or not verify_password(password, user["password_hash"]):
                raise AppError("帳號或密碼錯誤", 401)
            if user["is_active"] != 1:
                raise AppError("此帳號已停用，請聯繫管理主管", 401)

            token = secrets.token_urlsafe(24)
            expires = (datetime.now() + timedelta(hours=12)).strftime("%Y-%m-%d %H:%M:%S")
            conn.execute("INSERT INTO Sessions (token, user_id, expires_at) VALUES (?, ?, ?)", (token, user["user_id"], expires))
            conn.execute("UPDATE Users SET last_login_at = datetime('now', 'localtime') WHERE user_id = ?", (user["user_id"],))
            return {
                "token": token,
                "user_id": user["user_id"],
                "username": user["username"],
                "display_name": user["display_name"],
                "agency_name": user["agency_name"],
                "phone": user["phone"],
                "role": user["role"],
            }

    def require_user(self, token: str, allowed_roles=None) -> dict:
        if not token:
            raise AppError("尚未登入或登入逾時", 401)
        with self.db.tx() as conn:
            row = conn.execute(
                """
                SELECT s.token, s.expires_at, u.*
                FROM Sessions s
                JOIN Users u ON s.user_id = u.user_id
                WHERE s.token = ?
                """,
                (token,),
            ).fetchone()
            if not row:
                raise AppError("登入憑證無效，請重新登入", 401)
            if row["expires_at"] < datetime.now().strftime("%Y-%m-%d %H:%M:%S"):
                conn.execute("DELETE FROM Sessions WHERE token = ?", (token,))
                raise AppError("登入已過期，請重新登入", 401)
            if row["is_active"] != 1:
                raise AppError("帳號已停用", 401)
            user = dict(row)
            if allowed_roles and user["role"] not in allowed_roles:
                raise AppError("您的角色權限不足，無法執行此操作", 403)
            return user

    def logout(self, token: str):
        if token:
            with self.db.tx() as conn:
                conn.execute("DELETE FROM Sessions WHERE token = ?", (token,))

    def list_users(self) -> list:
        with self.db.tx() as conn:
            rows = conn.execute(
                "SELECT user_id, username, display_name, agency_name, phone, role, is_active, last_login_at, created_at FROM Users ORDER BY user_id ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def create_user(self, payload: dict, operator_name: str) -> int:
        username = (payload.get("username") or "").strip()
        display_name = (payload.get("display_name") or "").strip()
        agency_name = (payload.get("agency_name") or "").strip() or "合作同業"
        phone = (payload.get("phone") or "").strip()
        password = payload.get("password") or ""
        role = payload.get("role") or "AGENT"
        if not username or not display_name or len(password) < 4:
            raise AppError("帳號、顯示名稱為必填，且密碼至少需 4 碼")
        if role not in ("BOSS", "AGENT", "AUDITOR"):
            raise AppError("無效的角色權限")

        with self.db.tx() as conn:
            cur = conn.execute(
                """
                INSERT INTO Users (username, password_hash, display_name, agency_name, phone, role)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (username, hash_password(password), display_name, agency_name, phone, role),
            )
            uid = cur.lastrowid
            self.db.write_audit(conn, operator_name, "BOSS", "CREATE_USER", "Users", str(uid), {"username": username, "role": role})
            return uid

    def toggle_user(self, user_id: int, is_active: int, operator_name: str):
        with self.db.tx() as conn:
            u = conn.execute("SELECT * FROM Users WHERE user_id = ?", (user_id,)).fetchone()
            if not u:
                raise AppError("找不到指定帳號")
            if u["username"] == "admin" and is_active == 0:
                raise AppError("預設最高管理員 admin 不可停用")
            conn.execute("UPDATE Users SET is_active = ? WHERE user_id = ?", (1 if is_active else 0, user_id))
            self.db.write_audit(conn, operator_name, "BOSS", "TOGGLE_USER", "Users", str(user_id), {"is_active": is_active})

    def get_dashboard(self, q: str = "", category: str = "ALL", status: str = "ALL", follow_filter: str = "ALL") -> dict:
        settings = self.get_settings()
        today_str = date.today().isoformat()
        with self.db.tx() as conn:
            stats_row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_cases,
                    COUNT(CASE WHEN status = 'OPEN' THEN 1 END) AS open_cases,
                    COUNT(CASE WHEN status = 'IN_PROGRESS' THEN 1 END) AS active_cases,
                    COALESCE(SUM(CASE WHEN status IN ('OPEN', 'IN_PROGRESS', 'APPROVED') THEN target_amount ELSE 0 END), 0) AS total_demand_amount
                FROM CoopCases
                """
            ).fetchone()

            comm_row = conn.execute(
                "SELECT COALESCE(SUM(commission_total), 0) AS total_comm FROM CaseProgressLogs WHERE action_type = 'SETTLE_COMMISSION'"
            ).fetchone()

            sql = """
                SELECT
                    c.*,
                    owner.display_name AS owner_name,
                    owner.agency_name AS owner_agency,
                    owner.phone AS owner_phone,
                    partner.display_name AS partner_name,
                    partner.agency_name AS partner_agency,
                    partner.phone AS partner_phone,
                    (SELECT COUNT(*) FROM CaseAttachments a WHERE a.case_id = c.case_id) AS file_count
                FROM CoopCases c
                JOIN Users owner ON c.owner_user_id = owner.user_id
                LEFT JOIN Users partner ON c.partner_user_id = partner.user_id
                WHERE 1=1
            """
            params = []
            if category and category != "ALL":
                sql += " AND c.loan_category = ?"
                params.append(category)
            if status and status != "ALL":
                sql += " AND c.status = ?"
                params.append(status)
            if follow_filter == "DUE_TODAY":
                sql += " AND c.follow_up_date = ? AND c.status NOT IN ('CLOSED', 'REJECTED')"
                params.append(today_str)
            elif follow_filter == "OVERDUE":
                sql += " AND c.follow_up_date != '' AND c.follow_up_date < ? AND c.status NOT IN ('CLOSED', 'REJECTED')"
                params.append(today_str)
            if q.strip():
                kw = f"%{q.strip()}%"
                sql += " AND (c.case_no LIKE ? OR c.client_alias LIKE ? OR c.condition_summary LIKE ? OR c.asset_note LIKE ? OR owner.display_name LIKE ? OR owner.agency_name LIKE ?)"
                params.extend([kw, kw, kw, kw, kw, kw])

            sql += " ORDER BY c.updated_at DESC, c.case_id DESC"
            cases = []
            for r in conn.execute(sql, params).fetchall():
                d = dict(r)
                inc = int(d.get("monthly_income") or 0)
                debt = int(d.get("unsecured_debt") or 0)
                d["dbr_ratio"] = round((debt / inc), 1) if inc > 0 else 0.0
                cases.append(d)

            total_cases = int(stats_row["total_cases"])
            max_cases = int(settings["demo_max_cases"])

            return {
                "ok": True,
                "settings": settings,
                "visit_stats": self.get_visit_stats(increment=False),
                "demo_quota": {
                    "demo_mode": settings["demo_mode"] == 1,
                    "used_cases": total_cases,
                    "max_cases": max_cases,
                    "remaining_cases": max(0, max_cases - total_cases),
                },
                "stats": {
                    "open_cases": stats_row["open_cases"],
                    "active_cases": stats_row["active_cases"],
                    "total_demand_amount": stats_row["total_demand_amount"],
                    "total_commission": comm_row["total_comm"],
                },
                "cases": cases,
            }

    def create_case(self, payload: dict, user: dict) -> dict:
        settings = self.get_settings()
        client_alias = (payload.get("client_alias") or "").strip()
        condition_summary = (payload.get("condition_summary") or "").strip()
        target_amount = int(payload.get("target_amount") or 0)
        if not client_alias or not condition_summary or target_amount <= 0:
            raise AppError("客戶代稱、客戶狀況說明與需求金額（須大於 0）為必填")

        loan_category = payload.get("loan_category") or "PERSONAL_CREDIT"
        coop_need_type = payload.get("coop_need_type") or "CHANNEL_MATCH"
        risk_tag = payload.get("risk_tag") or "NORMAL"
        if risk_tag not in ("NORMAL", "HIGH_DBR", "RECENT_INQUIRY", "THIN_FILE", "ALERT"):
            risk_tag = "NORMAL"

        split_ratio = float(payload.get("split_ratio", settings["default_split_ratio"] * 100)) / 100.0
        if not (0.0 <= split_ratio <= 1.0):
            raise AppError("拆帳比例須介於 0% ~ 100%")

        est_fee_rate_pct = float(payload.get("est_fee_rate_pct", settings["default_fee_rate_pct"]))
        follow_up_date = (payload.get("follow_up_date") or "").strip() or date.today().isoformat()
        case_no = (payload.get("case_no") or "").strip() or f"CB{datetime.now().strftime('%m%d%H%M%S')}"

        with self.db.tx() as conn:
            if settings["demo_mode"] == 1:
                cnt = conn.execute("SELECT COUNT(*) AS c FROM CoopCases").fetchone()["c"]
                if cnt >= int(settings["demo_max_cases"]):
                    raise AppError(f"體驗版模式最多僅可建立 {settings['demo_max_cases']} 筆互助案件，請聯繫主管清空或升級正式版")

            cur = conn.execute(
                """
                INSERT INTO CoopCases (
                    case_no, client_alias, client_id_masked, client_phone_masked,
                    loan_category, target_amount, monthly_income, unsecured_debt,
                    risk_tag, income_proof_type, asset_note, condition_summary,
                    coop_need_type, split_ratio, est_fee_rate_pct, follow_up_date,
                    status, owner_user_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?)
                """,
                (
                    case_no,
                    client_alias,
                    (payload.get("client_id_masked") or "").strip(),
                    (payload.get("client_phone_masked") or "").strip(),
                    loan_category,
                    target_amount,
                    max(0, int(payload.get("monthly_income") or 0)),
                    max(0, int(payload.get("unsecured_debt") or 0)),
                    risk_tag,
                    (payload.get("income_proof_type") or "PAYSLIP_BANK").strip(),
                    (payload.get("asset_note") or "").strip(),
                    condition_summary,
                    coop_need_type,
                    split_ratio,
                    est_fee_rate_pct,
                    follow_up_date,
                    user["user_id"],
                ),
            )
            case_id = cur.lastrowid
            conn.execute(
                """
                INSERT INTO CaseProgressLogs (case_id, action_type, old_status, new_status, note, operator_name)
                VALUES (?, 'CREATE', NULL, 'OPEN', ?, ?)
                """,
                (case_id, f"發布互助案件：{condition_summary[:60]}", user["display_name"]),
            )
            self.db.write_audit(conn, user["display_name"], user["role"], "CREATE_CASE", "CoopCases", str(case_id), {"case_no": case_no})
            return {"case_id": case_id, "case_no": case_no}

    def get_case_detail(self, case_id: int) -> dict:
        with self.db.tx() as conn:
            c = conn.execute(
                """
                SELECT
                    c.*,
                    owner.display_name AS owner_name,
                    owner.agency_name AS owner_agency,
                    owner.phone AS owner_phone,
                    partner.display_name AS partner_name,
                    partner.agency_name AS partner_agency,
                    partner.phone AS partner_phone
                FROM CoopCases c
                JOIN Users owner ON c.owner_user_id = owner.user_id
                LEFT JOIN Users partner ON c.partner_user_id = partner.user_id
                WHERE c.case_id = ?
                """,
                (case_id,),
            ).fetchone()
            if not c:
                raise AppError("找不到指定互助案件", 404)

            c_dict = dict(c)
            inc = int(c_dict.get("monthly_income") or 0)
            debt = int(c_dict.get("unsecured_debt") or 0)
            c_dict["dbr_ratio"] = round((debt / inc), 1) if inc > 0 else 0.0

            logs = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM CaseProgressLogs WHERE case_id = ? ORDER BY log_id DESC",
                    (case_id,),
                ).fetchall()
            ]
            files = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM CaseAttachments WHERE case_id = ? ORDER BY file_id DESC",
                    (case_id,),
                ).fetchall()
            ]
            return {"ok": True, "case": c_dict, "logs": logs, "attachments": files}

    def accept_cooperation(self, case_id: int, version: int, note: str, user: dict) -> dict:
        with self.db.tx() as conn:
            c = conn.execute("SELECT * FROM CoopCases WHERE case_id = ?", (case_id,)).fetchone()
            if not c:
                raise AppError("找不到案件")
            if c["status"] != "OPEN":
                raise AppError("此案件目前非「待媒合」狀態，無法重複接單")
            if c["owner_user_id"] == user["user_id"] and user["role"] != "BOSS":
                raise AppError("不可承接自己發布的案件")

            cur = conn.execute(
                """
                UPDATE CoopCases
                SET status = 'IN_PROGRESS',
                    partner_user_id = ?,
                    version = version + 1,
                    updated_at = datetime('now', 'localtime')
                WHERE case_id = ? AND version = ? AND status = 'OPEN'
                """,
                (user["user_id"], case_id, int(version)),
            )
            if cur.rowcount == 0:
                raise AppError("案件剛剛已被其他同業承接或更新，請重新整理")

            conn.execute(
                """
                INSERT INTO CaseProgressLogs (case_id, action_type, old_status, new_status, note, operator_name)
                VALUES (?, 'ACCEPT_COOP', 'OPEN', 'IN_PROGRESS', ?, ?)
                """,
                (case_id, note.strip() or f"{user['agency_name']} - {user['display_name']} 承接協作送件", user["display_name"]),
            )
            self.db.write_audit(conn, user["display_name"], user["role"], "ACCEPT_COOP", "CoopCases", str(case_id))
            return {"case_id": case_id, "status": "IN_PROGRESS"}

    def preview_settlement(self, case_id: int, approved_amount: int, fee_rate_pct: float) -> dict:
        with self.db.tx() as conn:
            c = conn.execute("SELECT * FROM CoopCases WHERE case_id = ?", (case_id,)).fetchone()
            if not c:
                raise AppError("找不到案件")
            if approved_amount <= 0 or fee_rate_pct < 0:
                raise AppError("核貸金額須大於 0，服務費率不可為負數")

            commission_total = round(approved_amount * (fee_rate_pct / 100.0))
            owner_ratio = float(c["split_ratio"])
            owner_share = round(commission_total * owner_ratio)
            partner_share = commission_total - owner_share
            return {
                "case_id": case_id,
                "case_no": c["case_no"],
                "version": c["version"],
                "approved_amount": approved_amount,
                "fee_rate_pct": fee_rate_pct,
                "commission_total": commission_total,
                "owner_ratio_pct": round(owner_ratio * 100, 1),
                "partner_ratio_pct": round((1.0 - owner_ratio) * 100, 1),
                "owner_share": owner_share,
                "partner_share": partner_share,
            }

    def update_case_progress(self, payload: dict, user: dict) -> dict:
        case_id = int(payload["case_id"])
        version = int(payload["version"])
        new_status = payload["new_status"]
        note = (payload.get("note") or "").strip()
        follow_up_date = (payload.get("follow_up_date") or "").strip()
        approved_amount = int(payload.get("approved_amount") or 0)
        fee_rate_pct = float(payload.get("fee_rate_pct") or 0)

        if new_status not in ("OPEN", "IN_PROGRESS", "APPROVED", "CLOSED", "REJECTED"):
            raise AppError("無效的案件狀態")

        with self.db.tx() as conn:
            c = conn.execute("SELECT * FROM CoopCases WHERE case_id = ?", (case_id,)).fetchone()
            if not c:
                raise AppError("找不到案件")

            if user["role"] != "BOSS" and user["user_id"] not in (c["owner_user_id"], c["partner_user_id"]):
                raise AppError("僅原案主、協作方或管理主管可更新此案件進度", 403)

            comm_total = int(c["settled_commission"] or 0)
            owner_share = 0
            partner_share = 0
            action_type = "UPDATE_STATUS"
            final_approved_amt = approved_amount if approved_amount > 0 else int(c["approved_amount"] or 0)

            if new_status == "CLOSED":
                if final_approved_amt <= 0:
                    raise AppError("結案分潤須填寫大於 0 的實際核貸撥款金額")
                prev = self.preview_settlement(case_id, final_approved_amt, fee_rate_pct)
                comm_total = prev["commission_total"]
                owner_share = prev["owner_share"]
                partner_share = prev["partner_share"]
                action_type = "SETTLE_COMMISSION"
                if not note:
                    note = f"核貸 ${final_approved_amt:,} 元，總服務費 ${comm_total:,} 元（原案主 ${owner_share:,} / 協作方 ${partner_share:,}）"

            next_follow = follow_up_date if follow_up_date else c["follow_up_date"]

            cur = conn.execute(
                """
                UPDATE CoopCases
                SET status = ?,
                    follow_up_date = ?,
                    approved_amount = ?,
                    settled_commission = ?,
                    version = version + 1,
                    updated_at = datetime('now', 'localtime')
                WHERE case_id = ? AND version = ?
                """,
                (new_status, next_follow, final_approved_amt, comm_total, case_id, version),
            )
            if cur.rowcount == 0:
                raise AppError("案件資料已被其他人更新，請重新整理後再操作")

            conn.execute(
                """
                INSERT INTO CaseProgressLogs (
                    case_id, action_type, old_status, new_status, approved_amount,
                    commission_total, owner_share, partner_share, note, operator_name
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    case_id,
                    action_type,
                    c["status"],
                    new_status,
                    final_approved_amt,
                    comm_total,
                    owner_share,
                    partner_share,
                    note or f"狀態變更為 {new_status}",
                    user["display_name"],
                ),
            )
            self.db.write_audit(conn, user["display_name"], user["role"], action_type, "CoopCases", str(case_id), {"new_status": new_status, "commission_total": comm_total})
            return {"case_id": case_id, "new_status": new_status, "commission_total": comm_total}

    def save_attachment(self, case_id: int, doc_type: str, original_filename: str, file_bytes: bytes, remark: str, user: dict) -> dict:
        settings = self.get_settings()
        max_bytes = int(settings["max_upload_mb"]) * 1024 * 1024
        if len(file_bytes) == 0:
            raise AppError("上傳檔案不可為空")
        if len(file_bytes) > max_bytes:
            raise AppError(f"檔案超過上限（最大 {settings['max_upload_mb']} MB）")

        clean_name = Path(original_filename).name
        ext = Path(clean_name).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise AppError(f"不支援的檔案格式（僅支援：{', '.join(sorted(ALLOWED_EXTENSIONS))}）")

        if doc_type not in ("JCIC_REPORT", "INCOME_PROOF", "PROPERTY_DOC", "ID_MASKED", "OTHER"):
            doc_type = "OTHER"

        with self.db.tx() as conn:
            c = conn.execute("SELECT * FROM CoopCases WHERE case_id = ?", (case_id,)).fetchone()
            if not c:
                raise AppError("找不到對應案件")
            if user["role"] != "BOSS" and user["user_id"] not in (c["owner_user_id"], c["partner_user_id"]):
                raise AppError("僅案件原案主、協作同業或主管可上傳附件", 403)

            stored_name = f"case_{case_id}_{datetime.now().strftime('%Y%m%d%H%M%S')}_{secrets.token_hex(4)}{ext}"
            target_path = self.upload_dir / stored_name
            target_path.write_bytes(file_bytes)
            size_kb = round(len(file_bytes) / 1024.0, 1)

            cur = conn.execute(
                """
                INSERT INTO CaseAttachments (case_id, doc_type, original_filename, stored_filename, file_size_kb, remark, uploaded_by)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (case_id, doc_type, clean_name, stored_name, size_kb, remark.strip(), user["display_name"]),
            )
            fid = cur.lastrowid
            conn.execute(
                """
                INSERT INTO CaseProgressLogs (case_id, action_type, old_status, new_status, note, operator_name)
                VALUES (?, 'NOTE', ?, ?, ?, ?)
                """,
                (case_id, c["status"], c["status"], f"上傳附件：{clean_name}（{remark.strip() or '無備註'}）", user["display_name"]),
            )
            self.db.write_audit(conn, user["display_name"], user["role"], "UPLOAD_ATTACHMENT", "CaseAttachments", str(fid), {"filename": clean_name})
            return {"file_id": fid, "original_filename": clean_name, "size_kb": size_kb}

    def get_attachment_file(self, file_id: int, user: dict) -> tuple:
        with self.db.tx() as conn:
            row = conn.execute(
                """
                SELECT a.*, c.owner_user_id, c.partner_user_id
                FROM CaseAttachments a
                JOIN CoopCases c ON a.case_id = c.case_id
                WHERE a.file_id = ?
                """,
                (file_id,),
            ).fetchone()
            if not row:
                raise AppError("找不到指定附件", 404)
            if user["role"] not in ("BOSS", "AUDITOR") and user["user_id"] not in (row["owner_user_id"], row["partner_user_id"]):
                raise AppError("僅參與此案的同業或主管可下載客戶附件", 403)

            fpath = self.upload_dir / row["stored_filename"]
            if not fpath.exists():
                raise AppError("實體檔案不存在或已隨暫存重置清除", 404)
            return row["original_filename"], fpath.read_bytes()

    def export_cases_csv(self, user: dict) -> bytes:
        with self.db.tx() as conn:
            rows = conn.execute(
                """
                SELECT
                    c.case_no AS 案件編號,
                    c.created_at AS 建立時間,
                    c.client_alias AS 客戶代稱,
                    c.loan_category AS 貸款產品別,
                    c.target_amount AS 需求金額,
                    c.monthly_income AS 月收入,
                    c.unsecured_debt AS 無擔保負債,
                    c.risk_tag AS 徵信標籤,
                    c.follow_up_date AS 跟進日期,
                    c.coop_need_type AS 協作模式,
                    ROUND(c.split_ratio * 100, 1) AS 原案主拆帳比,
                    c.approved_amount AS 核貸金額,
                    c.settled_commission AS 結算佣金,
                    c.status AS 案件狀態,
                    owner.display_name AS 原案主專員,
                    owner.agency_name AS 原案主單位,
                    COALESCE(partner.display_name, '尚未媒合') AS 協作同業,
                    c.condition_summary AS 客戶狀況摘要
                FROM CoopCases c
                JOIN Users owner ON c.owner_user_id = owner.user_id
                LEFT JOIN Users partner ON c.partner_user_id = partner.user_id
                ORDER BY c.case_id DESC
                """
            ).fetchall()
            self.db.write_audit(conn, user["display_name"], user["role"], "EXPORT_CSV", "CoopCases", "ALL", {"count": len(rows)})

        out = io.StringIO()
        writer = csv.writer(out)
        headers = [
            "案件編號", "建立時間", "客戶代稱", "貸款產品別", "需求金額", "月收入",
            "無擔保負債", "徵信標籤", "跟進日期", "協作模式", "原案主拆帳比",
            "核貸金額", "結算佣金", "案件狀態", "原案主專員", "原案主單位", "協作同業", "客戶狀況摘要"
        ]
        writer.writerow(headers)
        for r in rows:
            writer.writerow([r[h] if r[h] is not None else "" for h in headers])
        return ("﻿" + out.getvalue()).encode("utf-8")

    def create_backup(self, operator_name: str) -> dict:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        fname = f"coop_backup_{stamp}.db"
        dest = self.backup_dir / fname
        shutil.copy2(self.db.db_path, dest)
        size_kb = round(dest.stat().st_size / 1024.0, 1)
        with self.db.tx() as conn:
            self.db.write_audit(conn, operator_name, "BOSS", "CREATE_BACKUP", "Database", fname)
        return {"filename": fname, "size_kb": size_kb, "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}

    def list_backups(self) -> list:
        items = []
        for f in sorted(self.backup_dir.glob("coop_backup_*.db"), reverse=True):
            st = f.stat()
            items.append({
                "filename": f.name,
                "size_kb": round(st.st_size / 1024.0, 1),
                "created_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            })
        return items

    def reset_demo_data(self, operator_name: str):
        with self.db.tx() as conn:
            conn.execute("DELETE FROM CaseAttachments")
            conn.execute("DELETE FROM CaseProgressLogs")
            conn.execute("DELETE FROM CoopCases")
            self.db.write_audit(conn, operator_name, "BOSS", "RESET_DEMO", "ALL", "RESET")
        for f in self.upload_dir.glob("*"):
            if f.is_file():
                f.unlink(missing_ok=True)



    def get_intake_owner(self, intake_username: str = "") -> dict:
        with self.db.tx() as conn:
            u = None
            if intake_username and intake_username.strip():
                u = conn.execute(
                    "SELECT user_id, username, display_name, agency_name FROM Users WHERE username = ? AND is_active = 1",
                    (intake_username.strip(),),
                ).fetchone()
            if not u:
                u = conn.execute(
                    "SELECT user_id, username, display_name, agency_name FROM Users WHERE username = 'agent01' AND is_active = 1"
                ).fetchone()
            if not u:
                u = conn.execute(
                    "SELECT user_id, username, display_name, agency_name FROM Users WHERE is_active = 1 ORDER BY user_id ASC LIMIT 1"
                ).fetchone()
            if not u:
                raise AppError("系統尚未設定可用專員帳號")
            return dict(u)

    @staticmethod
    def mask_id_value(raw: str) -> str:
        s = (raw or "").strip().upper()
        if not s:
            return ""
        if len(s) <= 4:
            return s[0] + "***"
        return s[:4] + "***" + s[-3:]

    @staticmethod
    def mask_phone_value(raw: str) -> str:
        digits = re.sub(r"[^0-9]", "", raw or "")
        if not digits:
            return ""
        if len(digits) <= 6:
            return digits[:2] + "***"
        return digits[:4] + "-***-" + digits[-3:]

    def submit_client_intake(self, payload: dict, file_info=None) -> dict:
        settings = self.get_settings()
        owner = self.get_intake_owner(payload.get("intake_user", ""))

        raw_name = (payload.get("client_name") or "").strip()
        raw_phone = (payload.get("client_phone") or "").strip()
        raw_id = (payload.get("client_id") or "").strip()
        condition_summary = (payload.get("condition_summary") or "").strip()
        target_amount = int(float(payload.get("target_amount") or 0))

        if not raw_name or target_amount <= 0:
            raise AppError("請填寫客戶稱呼與需求金額（須大於 0）")

        masked_id = self.mask_id_value(raw_id)
        masked_phone = self.mask_phone_value(raw_phone)
        alias = (payload.get("client_alias") or "").strip() or f"{raw_name}（客戶自助填單）"
        loan_category = payload.get("loan_category") or "PERSONAL_CREDIT"
        if loan_category not in ("MORTGAGE", "AUTO_LOAN", "PERSONAL_CREDIT", "BUSINESS_LOAN", "DEBT_CONSOLIDATION", "OTHER"):
            loan_category = "PERSONAL_CREDIT"

        monthly_income = max(0, int(float(payload.get("monthly_income") or 0)))
        unsecured_debt = max(0, int(float(payload.get("unsecured_debt") or 0)))
        asset_note = (payload.get("asset_note") or "").strip()
        income_proof_type = (payload.get("income_proof_type") or "PAYSLIP_BANK").strip()
        risk_tag = "HIGH_DBR" if (monthly_income > 0 and (unsecured_debt / monthly_income) >= 18) else "NORMAL"

        summary_text = condition_summary
        if not summary_text:
            summary_text = f"客戶於線上表單提交需求 {target_amount:,} 元（月收 {monthly_income:,} 元，無擔保負債 {unsecured_debt:,} 元）"

        case_no = f"IN{datetime.now().strftime('%m%d%H%M%S')}"

        with self.db.tx() as conn:
            if settings["demo_mode"] == 1:
                cnt = conn.execute("SELECT COUNT(*) AS c FROM CoopCases").fetchone()["c"]
                if cnt >= int(settings["demo_max_cases"]):
                    raise AppError("目前體驗案件已達上限，請稍後再試或聯繫專員")

            cur = conn.execute(
                """
                INSERT INTO CoopCases (
                    case_no, client_alias, client_id_masked, client_phone_masked,
                    loan_category, target_amount, monthly_income, unsecured_debt,
                    risk_tag, income_proof_type, asset_note, condition_summary,
                    coop_need_type, split_ratio, est_fee_rate_pct, follow_up_date,
                    status, owner_user_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'CHANNEL_MATCH', ?, ?, ?, 'OPEN', ?)
                """,
                (
                    case_no,
                    alias,
                    masked_id,
                    masked_phone,
                    loan_category,
                    target_amount,
                    monthly_income,
                    unsecured_debt,
                    risk_tag,
                    income_proof_type,
                    asset_note,
                    summary_text,
                    float(settings["default_split_ratio"]),
                    float(settings["default_fee_rate_pct"]),
                    date.today().isoformat(),
                    owner["user_id"],
                ),
            )
            case_id = cur.lastrowid
            conn.execute(
                """
                INSERT INTO CaseProgressLogs (case_id, action_type, old_status, new_status, note, operator_name)
                VALUES (?, 'CREATE', NULL, 'OPEN', ?, ?)
                """,
                (case_id, f"客戶自助填單進件（歸屬：{owner['display_name']}）", f"{raw_name}（自助填單）"),
            )
            self.db.write_audit(conn, "CLIENT_INTAKE", "PUBLIC", "INTAKE_SUBMIT", "CoopCases", str(case_id), {"case_no": case_no, "owner": owner["username"]})

        uploaded_file = None
        if file_info:
            fname, fbytes = file_info
            if len(fbytes) > 0:
                max_bytes = int(settings["max_upload_mb"]) * 1024 * 1024
                if len(fbytes) > max_bytes:
                    raise AppError(f"附件超過上限（最大 {settings['max_upload_mb']} MB）")
                clean_name = Path(fname).name
                ext = Path(clean_name).suffix.lower()
                if ext not in ALLOWED_EXTENSIONS:
                    raise AppError(f"不支援的附件格式（僅支援：{', '.join(sorted(ALLOWED_EXTENSIONS))}）")
                stored_name = f"case_{case_id}_{datetime.now().strftime('%Y%m%d%H%M%S')}_{secrets.token_hex(4)}{ext}"
                (self.upload_dir / stored_name).write_bytes(fbytes)
                size_kb = round(len(fbytes) / 1024.0, 1)
                with self.db.tx() as conn:
                    conn.execute(
                        """
                        INSERT INTO CaseAttachments (case_id, doc_type, original_filename, stored_filename, file_size_kb, remark, uploaded_by)
                        VALUES (?, 'INCOME_PROOF', ?, ?, ?, '客戶自助填單附上', ?)
                        """,
                        (case_id, clean_name, stored_name, size_kb, f"{raw_name}（自助填單）"),
                    )
                uploaded_file = clean_name

        return {"case_id": case_id, "case_no": case_no, "owner_name": owner["display_name"], "uploaded_file": uploaded_file}


def parse_multipart_form(body: bytes, content_type: str) -> tuple:
    match = re.search(r'boundary="?([^";]+)"?', content_type)
    if not match:
        raise AppError("無效的 multipart 表單標頭")
    boundary = ("--" + match.group(1)).encode("utf-8")
    parts = body.split(boundary)
    fields = {}
    file_info = None

    for part in parts:
        part = part.strip(b" \r\n")
        if not part or part == b"--":
            continue
        sep = b"\r\n\r\n" if b"\r\n\r\n" in part else b"\n\n"
        if sep not in part:
            continue
        raw_headers, content = part.split(sep, 1)
        if content.endswith(b"\r\n"):
            content = content[:-2]
        elif content.endswith(b"\n"):
            content = content[:-1]
        header_text = raw_headers.decode("utf-8", errors="replace")
        disp_match = re.search(r'name="([^"]+)"', header_text)
        if not disp_match:
            continue
        field_name = disp_match.group(1)
        file_match = re.search(r'filename="([^"]*)"', header_text)
        if file_match and file_match.group(1):
            file_info = (file_match.group(1), content)
        else:
            fields[field_name] = content.decode("utf-8", errors="replace")
    return fields, file_info


base_dir = runtime_dir()
db_inst = CoopDatabase(base_dir / "loan_coop.db", resource_path("schema.sql"))
service = CoopService(db_inst, base_dir / "uploads", base_dir / "backups")


class CoopHTTPHandler(BaseHTTPRequestHandler):
    def _send_json(self, data: dict, status: int = 200):
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
        return json.loads(raw)

    def _token(self) -> str:
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            return auth[7:].strip()
        qs = parse_qs(urlparse(self.path).query)
        return qs.get("token", [""])[0]

    def do_GET(self):
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        try:
            if parsed.path == "/":
                html = resource_path("index.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if parsed.path == "/api/health":
                self._send_json({"ok": True, "status": "awake"})
                return

            if parsed.path == "/api/visits":
                inc = qs.get("inc", ["0"])[0] == "1"
                self._send_json({"ok": True, **service.get_visit_stats(increment=inc)})
                return

            if parsed.path == "/api/intake_info":
                owner = service.get_intake_owner(qs.get("intake", [""])[0])
                settings = service.get_settings()
                self._send_json({"ok": True, "owner": owner, "max_upload_mb": settings["max_upload_mb"], "platform_name": settings["platform_name"]})
                return

            if parsed.path == "/api/status":
                settings = service.get_settings()
                self._send_json({"ok": True, "settings": settings, "visit_stats": service.get_visit_stats(increment=False)})
                return

            user = service.require_user(self._token())

            if parsed.path == "/api/dashboard":
                data = service.get_dashboard(
                    q=qs.get("q", [""])[0],
                    category=qs.get("category", ["ALL"])[0],
                    status=qs.get("status", ["ALL"])[0],
                    follow_filter=qs.get("follow", ["ALL"])[0],
                )
                data["user"] = {
                    "user_id": user["user_id"],
                    "username": user["username"],
                    "display_name": user["display_name"],
                    "agency_name": user["agency_name"],
                    "phone": user["phone"],
                    "role": user["role"],
                }
                self._send_json(data)
            elif parsed.path == "/api/case_detail":
                cid = int(qs.get("case_id", ["0"])[0])
                self._send_json(service.get_case_detail(cid))
            elif parsed.path == "/api/attachment/download":
                fid = int(qs.get("file_id", ["0"])[0])
                fname, content = service.get_attachment_file(fid, user)
                encoded_name = unquote(fname)
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{json.dumps(encoded_name)[1:-1]}")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
            elif parsed.path == "/api/export/csv":
                csv_bytes = service.export_cases_csv(user)
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="loan_coop_cases_{date.today().isoformat()}.csv"')
                self.send_header("Content-Length", str(len(csv_bytes)))
                self.end_headers()
                self.wfile.write(csv_bytes)
            elif parsed.path == "/api/settings":
                self._send_json({"ok": True, "settings": service.get_settings()})
            elif parsed.path == "/api/users":
                service.require_user(self._token(), allowed_roles=("BOSS",))
                self._send_json({"ok": True, "users": service.list_users()})
            elif parsed.path == "/api/backups":
                service.require_user(self._token(), allowed_roles=("BOSS",))
                self._send_json({"ok": True, "backups": service.list_backups()})
            else:
                self._send_json({"ok": False, "error": "Not Found"}, 404)
        except AppError as exc:
            self._send_json({"ok": False, "error": str(exc)}, exc.status)
        except Exception as exc:
            self._send_json({"ok": False, "error": str(exc)}, 400)

    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/api/intake/submit":
                ctype = self.headers.get("Content-Type", "")
                length = int(self.headers.get("Content-Length", 0))
                raw_body = self.rfile.read(length) if length > 0 else b""
                if "multipart/form-data" in ctype:
                    fields, file_info = parse_multipart_form(raw_body, ctype)
                else:
                    fields = json.loads(raw_body.decode("utf-8") or "{}")
                    file_info = None
                res = service.submit_client_intake(fields, file_info=file_info)
                self._send_json({"ok": True, "data": res})
                return

            if parsed.path == "/api/login":
                payload = self._read_json()
                info = service.login(payload.get("username", ""), payload.get("password", ""))
                self._send_json({"ok": True, "user": info, "visit_stats": service.get_visit_stats(increment=False)})
                return

            user = service.require_user(self._token())

            if parsed.path == "/api/logout":
                service.logout(self._token())
                self._send_json({"ok": True})
            elif parsed.path == "/api/cases/create":
                service.require_user(self._token(), allowed_roles=("BOSS", "AGENT"))
                res = service.create_case(self._read_json(), user)
                self._send_json({"ok": True, "data": res})
            elif parsed.path == "/api/cases/accept":
                service.require_user(self._token(), allowed_roles=("BOSS", "AGENT"))
                payload = self._read_json()
                res = service.accept_cooperation(int(payload["case_id"]), int(payload["version"]), payload.get("note", ""), user)
                self._send_json({"ok": True, "data": res})
            elif parsed.path == "/api/cases/settle_preview":
                payload = self._read_json()
                res = service.preview_settlement(int(payload["case_id"]), int(payload["approved_amount"]), float(payload["fee_rate_pct"]))
                self._send_json({"ok": True, "data": res})
            elif parsed.path == "/api/cases/update":
                service.require_user(self._token(), allowed_roles=("BOSS", "AGENT"))
                res = service.update_case_progress(self._read_json(), user)
                self._send_json({"ok": True, "data": res})
            elif parsed.path == "/api/attachments/upload":
                service.require_user(self._token(), allowed_roles=("BOSS", "AGENT"))
                length = int(self.headers.get("Content-Length", 0))
                raw_body = self.rfile.read(length)
                fields, file_info = parse_multipart_form(raw_body, self.headers.get("Content-Type", ""))
                if not file_info:
                    raise AppError("請選擇要上傳的客戶資料檔案")
                fname, fbytes = file_info
                res = service.save_attachment(
                    case_id=int(fields.get("case_id", 0)),
                    doc_type=fields.get("doc_type", "OTHER"),
                    original_filename=fname,
                    file_bytes=fbytes,
                    remark=fields.get("remark", ""),
                    user=user,
                )
                self._send_json({"ok": True, "data": res})
            elif parsed.path == "/api/settings":
                service.require_user(self._token(), allowed_roles=("BOSS",))
                res = service.update_settings(self._read_json(), user["display_name"])
                self._send_json({"ok": True, "settings": res})
            elif parsed.path == "/api/users/create":
                service.require_user(self._token(), allowed_roles=("BOSS",))
                uid = service.create_user(self._read_json(), user["display_name"])
                self._send_json({"ok": True, "user_id": uid})
            elif parsed.path == "/api/users/toggle":
                service.require_user(self._token(), allowed_roles=("BOSS",))
                payload = self._read_json()
                service.toggle_user(int(payload["user_id"]), int(payload["is_active"]), user["display_name"])
                self._send_json({"ok": True})
            elif parsed.path == "/api/backups/run":
                service.require_user(self._token(), allowed_roles=("BOSS",))
                info = service.create_backup(user["display_name"])
                self._send_json({"ok": True, "backup": info})
            elif parsed.path == "/api/demo/reset":
                service.require_user(self._token(), allowed_roles=("BOSS",))
                service.reset_demo_data(user["display_name"])
                self._send_json({"ok": True})
            else:
                self._send_json({"ok": False, "error": "Not Found"}, 404)
        except AppError as exc:
            self._send_json({"ok": False, "error": str(exc)}, exc.status)
        except Exception as exc:
            self._send_json({"ok": False, "error": str(exc)}, 400)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8766"))
    server = ThreadingHTTPServer(("0.0.0.0", port), CoopHTTPHandler)
    print(f"金融代辦同業互助與案件協作系統已啟動：http://127.0.0.1:{port}")
    if "PORT" not in os.environ:
        webbrowser.open(f"http://127.0.0.1:{port}")
    server.serve_forever()
