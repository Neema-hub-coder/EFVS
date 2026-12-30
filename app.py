import hmac
import os
import re
import secrets
import sqlite3
import zipfile
from datetime import date, datetime, timezone
from functools import wraps
from pathlib import Path

from flask import (
    Flask,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename


SCHEMA = """
CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    is_approver INTEGER NOT NULL DEFAULT 0 CHECK (is_approver IN (0, 1)),
    is_record_manager INTEGER NOT NULL DEFAULT 0 CHECK (is_record_manager IN (0, 1)),
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    position TEXT NOT NULL DEFAULT 'Member',
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    registration_status TEXT NOT NULL DEFAULT 'APPROVED'
        CHECK (registration_status IN ('PENDING', 'APPROVED'))
);

CREATE TABLE IF NOT EXISTS visitors (
    id INTEGER PRIMARY KEY,
    display_name TEXT NOT NULL,
    email TEXT NOT NULL COLLATE NOCASE UNIQUE,
    username TEXT,
    password_hash TEXT NOT NULL,
    is_verified INTEGER NOT NULL DEFAULT 1 CHECK (is_verified IN (0, 1)),
    phone TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    role_label TEXT NOT NULL DEFAULT 'Visitor',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dashboard_access (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    password_hash TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0)
);

CREATE TABLE IF NOT EXISTS savings (
    id INTEGER PRIMARY KEY,
    member_id INTEGER NOT NULL REFERENCES members(id),
    amount INTEGER NOT NULL CHECK (amount > 0),
    paid_on TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED')),
    decision_by INTEGER REFERENCES members(id),
    decision_at TEXT,
    decision_note TEXT NOT NULL DEFAULT '',
    deleted_at TEXT,
    deleted_by INTEGER REFERENCES members(id)
);

CREATE TABLE IF NOT EXISTS activities (
    id INTEGER PRIMARY KEY,
    activity_on TEXT NOT NULL,
    description TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_by INTEGER NOT NULL REFERENCES members(id),
    created_at TEXT NOT NULL,
    deleted_at TEXT,
    deleted_by INTEGER REFERENCES members(id)
);

CREATE TABLE IF NOT EXISTS goals (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    target_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PLANNED'
        CHECK (status IN ('PLANNED', 'IN_PROGRESS', 'COMPLETED')),
    created_by INTEGER REFERENCES members(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS activity_members (
    activity_id INTEGER NOT NULL REFERENCES activities(id) ON DELETE CASCADE,
    member_id INTEGER NOT NULL REFERENCES members(id),
    PRIMARY KEY (activity_id, member_id)
);

CREATE TABLE IF NOT EXISTS outside_funds (
    id INTEGER PRIMARY KEY,
    amount INTEGER NOT NULL CHECK (amount > 0),
    received_on TEXT NOT NULL,
    source TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_by INTEGER NOT NULL REFERENCES members(id),
    created_at TEXT NOT NULL,
    deleted_at TEXT,
    deleted_by INTEGER REFERENCES members(id)
);

CREATE TABLE IF NOT EXISTS debts (
    id INTEGER PRIMARY KEY,
    direction TEXT NOT NULL CHECK (direction IN ('LENT', 'BORROWED')),
    person_name TEXT NOT NULL,
    received_on TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK (amount > 0),
    repay_by TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_by INTEGER NOT NULL REFERENCES members(id),
    created_at TEXT NOT NULL,
    deleted_at TEXT,
    deleted_by INTEGER REFERENCES members(id),
    CHECK (repay_by >= received_on)
);

CREATE TABLE IF NOT EXISTS trends (
    id INTEGER PRIMARY KEY,
    member_id INTEGER NOT NULL REFERENCES members(id),
    content TEXT NOT NULL DEFAULT '',
    photo_filename TEXT,
    document_filename TEXT,
    document_name TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS debt_repayments (
    id INTEGER PRIMARY KEY,
    debt_id INTEGER NOT NULL REFERENCES debts(id),
    amount INTEGER NOT NULL CHECK (amount > 0),
    paid_on TEXT NOT NULL,
    created_by INTEGER NOT NULL REFERENCES members(id),
    created_at TEXT NOT NULL
);
"""

USERNAME_PATTERN = re.compile(r"^[a-zA-Z0-9_.-]{3,30}$")
GOAL_STATUSES = (
    ("PLANNED", "Planned"),
    ("IN_PROGRESS", "In progress"),
    ("COMPLETED", "Completed"),
)
EMAIL_PATTERN = re.compile(
    r"(?=.{1,254}$)(?=.{1,64}@)"
    r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}"
)
TREND_PHOTO_MAX_BYTES = 25 * 1024 * 1024
TREND_DOCUMENT_MAX_BYTES = 25 * 1024 * 1024
TREND_DOCUMENT_TYPES = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".epub": "application/epub+zip",
    ".pdf": "application/pdf",
    ".rtf": "application/rtf",
    ".txt": "text/plain",
}


def _secret_key(instance_path: Path) -> str:
    secret_path = instance_path / "secret_key"
    try:
        return secret_path.read_text(encoding="ascii")
    except FileNotFoundError:
        key = secrets.token_hex(32)
        try:
            descriptor = os.open(secret_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return secret_path.read_text(encoding="ascii")
        with os.fdopen(descriptor, "w", encoding="ascii") as secret_file:
            secret_file.write(key)
        return key


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    app.config.from_mapping(
        DATABASE=str(Path(app.instance_path) / "cooperative.sqlite3"),
        SECRET_KEY=os.environ.get("SECRET_KEY") or _secret_key(Path(app.instance_path)),
        MAX_CONTENT_LENGTH=TREND_PHOTO_MAX_BYTES + TREND_DOCUMENT_MAX_BYTES + 512 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        TREND_UPLOAD_FOLDER=str(Path(app.instance_path) / "trends"),
    )
    if test_config:
        app.config.update(test_config)
    Path(app.config["TREND_UPLOAD_FOLDER"]).mkdir(parents=True, exist_ok=True)

    def connect_db():
        connection = sqlite3.connect(app.config["DATABASE"])
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    connection = connect_db()
    try:
        connection.executescript(SCHEMA)
        member_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(members)")
        }
        if "is_record_manager" not in member_columns:
            connection.execute(
                """
                ALTER TABLE members ADD COLUMN is_record_manager INTEGER NOT NULL DEFAULT 0
                    CHECK (is_record_manager IN (0, 1))
                """
            )
            fidelia_members = [
                row["id"]
                for row in connection.execute("SELECT id, display_name FROM members")
                if re.search(r"\bfidelia\b", row["display_name"], re.IGNORECASE)
            ]
            if len(fidelia_members) != 1:
                raise RuntimeError(
                    "Could not uniquely identify Fidelia to grant record-management access."
                )
            connection.execute(
                "UPDATE members SET is_record_manager = 1 WHERE id = ?",
                (fidelia_members[0],),
            )
        member_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(members)")
        }
        member_additions = {
            "phone": "TEXT NOT NULL DEFAULT ''",
            "email": "TEXT NOT NULL DEFAULT ''",
            "location": "TEXT NOT NULL DEFAULT ''",
            "position": "TEXT NOT NULL DEFAULT 'Member'",
            "is_active": "INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))",
            "registration_status": "TEXT NOT NULL DEFAULT 'APPROVED' "
                "CHECK (registration_status IN ('PENDING', 'APPROVED'))",
        }
        for column, definition in member_additions.items():
            if column not in member_columns:
                connection.execute(f"ALTER TABLE members ADD COLUMN {column} {definition}")
        visitor_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(visitors)")
        }
        visitor_additions = {
            "username": "TEXT",
            "phone": "TEXT NOT NULL DEFAULT ''",
            "location": "TEXT NOT NULL DEFAULT ''",
            "role_label": "TEXT NOT NULL DEFAULT 'Visitor'",
        }
        for column, definition in visitor_additions.items():
            if column not in visitor_columns:
                connection.execute(f"ALTER TABLE visitors ADD COLUMN {column} {definition}")
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS visitors_username_unique
            ON visitors(username) WHERE username IS NOT NULL AND username != ''
            """
        )
        connection.execute(
            """
            UPDATE members
            SET position = CASE
                WHEN is_approver = 1 THEN 'Savings approver'
                WHEN is_record_manager = 1 THEN 'Records manager'
                ELSE 'Member'
            END
            WHERE position = 'Member'
            """
        )
        for table in ("savings", "activities"):
            columns = {
                row["name"] for row in connection.execute(f"PRAGMA table_info({table})")
            }
            if "deleted_at" not in columns:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN deleted_at TEXT")
            if "deleted_by" not in columns:
                connection.execute(
                    f"ALTER TABLE {table} ADD COLUMN deleted_by INTEGER REFERENCES members(id)"
                )
        trend_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(trends)")
        }
        for column in ("document_filename", "document_name"):
            if column not in trend_columns:
                connection.execute(f"ALTER TABLE trends ADD COLUMN {column} TEXT")
        connection.commit()
    finally:
        connection.close()

    def get_db():
        if "db" not in g:
            g.db = connect_db()
        return g.db

    @app.teardown_appcontext
    def close_db(_error=None):
        connection = g.pop("db", None)
        if connection is not None:
            connection.close()

    @app.errorhandler(RequestEntityTooLarge)
    def request_entity_too_large(_error):
        flash(
            "An upload is too large. Trends photos and files can be up to 25 MB each.",
            "error",
        )
        return redirect(url_for("trends_page"))

    def setup_complete():
        return get_db().execute("SELECT EXISTS(SELECT 1 FROM members)").fetchone()[0]

    def is_company_data_path(path):
        private_roots = (
            "/goals",
            "/savings",
            "/outside-funds",
            "/debts",
            "/activities",
        )
        return path == "/" or any(
            path == root or path.startswith(f"{root}/") for root in private_roots
        )

    visitor_public_endpoints = {
        "about_us",
        "company_dashboard",
        "index",
        "members_page",
        "trend_document_file",
        "trend_photo_file",
        "trends_page",
        "visitor_home",
    }
    visitor_dashboard_view_endpoints = {
        "activities_page",
        "debts_page",
        "goals_page",
        "index",
        "outside_funds_page",
        "savings_page",
    }

    @app.before_request
    def prepare_request():
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_urlsafe(32)
        if request.method == "POST":
            submitted = request.form.get("csrf_token", "")
            if not hmac.compare_digest(session["csrf_token"], submitted):
                abort(400, description="The form expired. Reload the page and try again.")

        if request.endpoint == "static":
            return
        if request.endpoint != "setup" and not setup_complete():
            return redirect(url_for("setup"))
        if request.endpoint == "setup":
            return
        member_id = session.get("member_id")
        member = (
            get_db().execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
            if member_id
            else None
        )
        if member is not None and not member["is_active"]:
            session.clear()
            member = None
        g.member = member
        visitor_id = session.get("visitor_id")
        visitor = (
            get_db().execute("SELECT * FROM visitors WHERE id = ?", (visitor_id,)).fetchone()
            if visitor_id
            else None
        )
        g.visitor = visitor
        g.dashboard_unlocked = False
        if member is not None or visitor is not None:
            dashboard_access = get_db().execute(
                "SELECT version FROM dashboard_access WHERE id = 1"
            ).fetchone()
            if (
                dashboard_access
                and session.get("dashboard_access_version") == dashboard_access["version"]
            ):
                g.dashboard_unlocked = True
            else:
                session.pop("dashboard_access_version", None)
        if visitor is not None:
            if request.endpoint in {"visitor_logout", "unlock_company_dashboard"}:
                if request.method != "POST":
                    abort(405)
            elif request.endpoint in visitor_public_endpoints:
                if request.method != "GET":
                    abort(403)
            elif (
                g.dashboard_unlocked
                and request.endpoint in visitor_dashboard_view_endpoints
                and request.method == "GET"
            ):
                pass
            elif is_company_data_path(request.path) and not g.dashboard_unlocked:
                return redirect(url_for("company_dashboard"))
            elif is_company_data_path(request.path):
                abort(403)
            else:
                return redirect(url_for("visitor_home"))
        if (
            member is not None
            and not session.get("welcome_seen")
            and request.endpoint not in {"welcome", "continue_welcome", "logout"}
        ):
            session["welcome_pending"] = True
            return redirect(url_for("welcome"))
        if (
            member is not None
            and is_company_data_path(request.path)
            and not g.dashboard_unlocked
        ):
            return redirect(url_for("company_dashboard"))

    @app.context_processor
    def inject_template_values():
        return {
            "current_member": getattr(g, "member", None),
            "current_visitor": getattr(g, "visitor", None),
            "can_manage_records": bool(
                getattr(g, "member", None)
                and g.member["is_record_manager"]
            ),
            "dashboard_unlocked": getattr(g, "dashboard_unlocked", False),
            "csrf_token": session.get("csrf_token", ""),
        }

    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if getattr(g, "visitor", None):
                if (
                    request.method == "GET"
                    and request.endpoint in visitor_public_endpoints
                ):
                    return view(*args, **kwargs)
                if (
                    request.method == "GET"
                    and g.dashboard_unlocked
                    and request.endpoint in visitor_dashboard_view_endpoints
                ):
                    return view(*args, **kwargs)
                if (
                    request.method == "POST"
                    and request.endpoint == "unlock_company_dashboard"
                ):
                    return view(*args, **kwargs)
                abort(403)
            if not getattr(g, "member", None):
                return redirect(url_for("login"))
            return view(*args, **kwargs)

        return wrapped

    def record_manager_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not getattr(g, "member", None) or not g.member["is_record_manager"]:
                abort(403)
            return view(*args, **kwargs)

        return wrapped

    def approver_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not getattr(g, "member", None) or not g.member["is_approver"]:
                abort(403)
            return view(*args, **kwargs)

        return wrapped

    def set_archived_record(
        table,
        record_id,
        archived,
        label,
        required_role="is_record_manager",
        required_status=None,
    ):
        if required_role and not g.member[required_role]:
            abort(403)
        archived_at = datetime.now(timezone.utc).isoformat(timespec="seconds") if archived else None
        archived_by = g.member["id"] if archived else None
        expected_state = "IS NULL" if archived else "IS NOT NULL"
        conditions = [f"id = ?", f"deleted_at {expected_state}"]
        params = [archived_at, archived_by, record_id]
        if required_status:
            conditions.append("status = ?")
            params.append(required_status)
        with get_db() as db:
            result = db.execute(
                f"""
                UPDATE {table}
                SET deleted_at = ?, deleted_by = ?
                WHERE {" AND ".join(conditions)}
                """,
                params,
            )
        if result.rowcount:
            flash(f"{label} {'archived' if archived else 'restored'}.", "success")
        elif required_status:
            flash(f"Only pending {label.lower()} can be archived.", "error")
        else:
            flash(f"{label} was already {'archived' if archived else 'restored'}.", "error")

    def parse_date(value):
        try:
            return date.fromisoformat(value).isoformat()
        except (TypeError, ValueError):
            return None

    def validate_member_form(password_required):
        values = {
            "display_name": request.form.get("display_name", "").strip(),
            "username": request.form.get("username", "").strip().lower(),
            "phone": request.form.get("phone", "").strip(),
            "email": request.form.get("email", "").strip(),
            "location": request.form.get("location", "").strip(),
            "position": request.form.get("position", "").strip() or "Member",
            "is_active": request.form.get("is_active", ""),
            "password": request.form.get("password", ""),
        }
        errors = []
        if not values["display_name"] or len(values["display_name"]) > 80:
            errors.append("Enter a name of 80 characters or fewer.")
        if password_required and not USERNAME_PATTERN.fullmatch(values["username"]):
            errors.append("Username must use 3–30 letters, numbers, dots, dashes, or underscores.")
        if len(values["phone"]) > 40:
            errors.append("Phone number must be 40 characters or fewer.")
        if values["email"] and (
            len(values["email"]) > 254 or not EMAIL_PATTERN.fullmatch(values["email"])
        ):
            errors.append("Enter a valid email address.")
        if len(values["location"]) > 160:
            errors.append("Location must be 160 characters or fewer.")
        if len(values["position"]) > 100:
            errors.append("Position must be 100 characters or fewer.")
        if values["is_active"] not in {"0", "1"}:
            errors.append("Choose whether the member account is active.")
        if password_required and len(values["password"]) < 10:
            errors.append("A new member password must be at least 10 characters.")
        if not password_required and values["password"] and len(values["password"]) < 10:
            errors.append("A replacement password must be at least 10 characters.")
        return values, errors

    def validate_own_profile_form():
        values = {
            "display_name": request.form.get("display_name", "").strip(),
            "phone": request.form.get("phone", "").strip(),
            "email": request.form.get("email", "").strip(),
            "location": request.form.get("location", "").strip(),
        }
        errors = []
        if not values["display_name"] or len(values["display_name"]) > 80:
            errors.append("Enter a name of 80 characters or fewer.")
        if len(values["phone"]) > 40:
            errors.append("Phone number must be 40 characters or fewer.")
        if values["email"] and (
            len(values["email"]) > 254 or not EMAIL_PATTERN.fullmatch(values["email"])
        ):
            errors.append("Enter a valid email address.")
        if len(values["location"]) > 160:
            errors.append("Location must be 160 characters or fewer.")
        return values, errors

    def validate_debt_form():
        amount_text = request.form.get("amount", "").strip()
        try:
            amount = int(amount_text)
        except ValueError:
            amount = 0
        values = {
            "direction": request.form.get("direction", ""),
            "person_name": request.form.get("person_name", "").strip(),
            "received_on": parse_date(request.form.get("received_on")),
            "amount": amount,
            "repay_by": parse_date(request.form.get("repay_by")),
            "note": request.form.get("note", "").strip(),
        }
        errors = []
        if values["direction"] not in {"LENT", "BORROWED"}:
            errors.append("Choose whether EFVS lent or borrowed the money.")
        if not values["person_name"] or len(values["person_name"]) > 120:
            errors.append("Enter the person's name (up to 120 characters).")
        if amount <= 0 or amount > 9_223_372_036_854_775_807:
            errors.append("Enter a whole RWF amount greater than zero.")
        if not values["received_on"]:
            errors.append("Enter a valid date the funds were received.")
        if not values["repay_by"]:
            errors.append("Enter a valid repayment due date.")
        if values["received_on"] and values["repay_by"] and values["repay_by"] < values["received_on"]:
            errors.append("The repayment date cannot be before the funds-received date.")
        if len(values["note"]) > 1000:
            errors.append("Notes must be 1,000 characters or fewer.")
        return values, errors

    def validate_goal_form():
        values = {
            "title": request.form.get("title", "").strip(),
            "description": request.form.get("description", "").strip(),
            "target_date": request.form.get("target_date", "").strip(),
            "status": request.form.get("status", ""),
        }
        errors = []
        if not values["title"] or len(values["title"]) > 160:
            errors.append("Enter a goal title of 160 characters or fewer.")
        if len(values["description"]) > 1000:
            errors.append("Goal details must be 1,000 characters or fewer.")
        if not parse_date(values["target_date"]):
            errors.append("Enter a valid target date.")
        if values["status"] not in {status for status, _label in GOAL_STATUSES}:
            errors.append("Choose a valid goal status.")
        return values, errors

    @app.template_filter("rwf")
    def format_rwf(value):
        return f"{value:,.0f} RWF"

    def trend_photo_upload():
        upload = request.files.get("photo")
        if upload is None or not upload.filename:
            return None, None
        extension = Path(upload.filename).suffix.lower()
        upload.stream.seek(0, os.SEEK_END)
        size = upload.stream.tell()
        upload.stream.seek(0)
        if size > TREND_PHOTO_MAX_BYTES:
            return None, "A Trends photo must be 25 MB or smaller."
        signatures = {
            ".jpg": lambda header: header.startswith(b"\xff\xd8\xff"),
            ".jpeg": lambda header: header.startswith(b"\xff\xd8\xff"),
            ".png": lambda header: header.startswith(b"\x89PNG\r\n\x1a\n"),
            ".gif": lambda header: header.startswith((b"GIF87a", b"GIF89a")),
            ".webp": lambda header: len(header) >= 12
                and header.startswith(b"RIFF")
                and header[8:12] == b"WEBP",
        }
        signature_matches = signatures.get(extension)
        header = upload.stream.read(12)
        upload.stream.seek(0)
        if signature_matches is None or not signature_matches(header):
            return None, "Choose a valid JPEG, PNG, GIF, or WebP photo."
        return (upload, extension), None

    def trend_document_upload():
        upload = request.files.get("document")
        if upload is None or not upload.filename:
            return None, None
        extension = Path(upload.filename).suffix.lower()
        if extension not in TREND_DOCUMENT_TYPES:
            return None, "Choose a PDF, EPUB, DOCX, RTF, or TXT file."
        upload.stream.seek(0, os.SEEK_END)
        size = upload.stream.tell()
        upload.stream.seek(0)
        if size > TREND_DOCUMENT_MAX_BYTES:
            return None, "A Trends file must be 25 MB or smaller."

        header = upload.stream.read(12)
        upload.stream.seek(0)
        valid_file = False
        if extension == ".pdf":
            valid_file = header.startswith(b"%PDF-")
        elif extension == ".rtf":
            valid_file = header.startswith(b"{\\rtf")
        elif extension == ".txt":
            valid_file = bool(header) and b"\x00" not in header
        else:
            try:
                with zipfile.ZipFile(upload.stream) as archive:
                    names = set(archive.namelist())
                    if extension == ".docx":
                        valid_file = "word/document.xml" in names
                    elif "mimetype" in names:
                        info = archive.getinfo("mimetype")
                        if info.file_size <= 64:
                            valid_file = archive.read("mimetype") == b"application/epub+zip"
            except (KeyError, OSError, zipfile.BadZipFile):
                valid_file = False
            finally:
                upload.stream.seek(0)
        if not valid_file:
            return None, "The selected file does not match its file type."
        safe_name = secure_filename(upload.filename) or f"shared-document{extension}"
        return (upload, extension, safe_name), None

    def save_trend_upload(upload, extension):
        filename = f"{secrets.token_hex(16)}{extension}"
        path = Path(app.config["TREND_UPLOAD_FOLDER"]) / filename
        with path.open("xb") as image_file:
            upload.save(image_file)
        return filename

    def remove_trend_upload(filename):
        if not filename:
            return True
        try:
            (Path(app.config["TREND_UPLOAD_FOLDER"]) / filename).unlink(missing_ok=True)
        except OSError:
            app.logger.exception("Could not remove Trends upload %s", filename)
            return False
        return True

    @app.get("/dashboard")
    @login_required
    def company_dashboard():
        password_is_set = (
            get_db().execute(
                "SELECT 1 FROM dashboard_access WHERE id = 1"
            ).fetchone()
            is not None
        )
        dashboard_data = None
        if g.dashboard_unlocked:
            db = get_db()
            funds = db.execute(
                """
                SELECT
                    COALESCE((
                        SELECT SUM(amount) FROM savings
                        WHERE status = 'APPROVED' AND deleted_at IS NULL
                    ), 0) AS savings_total,
                    COALESCE((
                        SELECT SUM(amount) FROM outside_funds
                        WHERE deleted_at IS NULL
                    ), 0) AS outside_total
                """
            ).fetchone()
            debt_balances = db.execute(
                """
                SELECT d.direction,
                    SUM(d.amount - COALESCE(r.repaid_total, 0)) AS balance
                FROM debts d
                LEFT JOIN (
                    SELECT debt_id, SUM(amount) AS repaid_total
                    FROM debt_repayments
                    GROUP BY debt_id
                ) r ON r.debt_id = d.id
                WHERE d.deleted_at IS NULL
                GROUP BY d.direction
                """
            ).fetchall()
            balances_by_direction = {"LENT": 0, "BORROWED": 0}
            for debt in debt_balances:
                balances_by_direction[debt["direction"]] = debt["balance"]

            savings_total = funds["savings_total"]
            outside_total = funds["outside_total"]
            finance_bars = [
                {
                    "label": "Approved savings",
                    "amount": savings_total,
                    "color": "fund-savings",
                },
                {
                    "label": "Outside funds",
                    "amount": outside_total,
                    "color": "fund-outside",
                },
                {
                    "label": "Owed to EFVS",
                    "amount": balances_by_direction["LENT"],
                    "color": "debt-receivable",
                },
                {
                    "label": "EFVS owes",
                    "amount": balances_by_direction["BORROWED"],
                    "color": "debt-payable",
                },
            ]
            finance_total = sum(bar["amount"] for bar in finance_bars)
            for bar in finance_bars:
                bar["percentage"] = (
                    round(bar["amount"] * 100 / finance_total, 1)
                    if finance_total
                    else 0
                )

            goal_counts = {
                row["status"]: row["count"]
                for row in db.execute(
                    "SELECT status, COUNT(*) AS count FROM goals GROUP BY status"
                )
            }
            goal_statuses = [
                {
                    "label": label,
                    "count": goal_counts.get(status, 0),
                    "color": f"goal-{status.lower().replace('_', '-')}",
                }
                for status, label in GOAL_STATUSES
            ]
            goal_total = sum(status["count"] for status in goal_statuses)
            for status in goal_statuses:
                status["percentage"] = (
                    round(status["count"] * 100 / goal_total, 1)
                    if goal_total
                    else 0
                )

            today = date.today()
            activity_colors = (
                "#1c5947",
                "#d29e4a",
                "#5b8ac4",
                "#c66b75",
                "#8b70b7",
                "#4b9d91",
            )
            activity_months = []
            for months_ago in range(5, -1, -1):
                month_index = today.year * 12 + today.month - 1 - months_ago
                year, month_index = divmod(month_index, 12)
                month_start = date(year, month_index + 1, 1)
                activity_months.append(
                    {
                        "key": month_start.strftime("%Y-%m"),
                        "label": month_start.strftime("%b %y"),
                        "color": activity_colors[
                            len(activity_months) % len(activity_colors)
                        ],
                    }
                )

            first_activity_month = activity_months[0]["key"] + "-01"
            activity_counts = {
                row["month"]: row["activity_count"]
                for row in db.execute(
                    """
                    SELECT substr(activity_on, 1, 7) AS month, COUNT(*) AS activity_count
                    FROM activities
                    WHERE deleted_at IS NULL AND activity_on >= ? AND activity_on <= ?
                    GROUP BY substr(activity_on, 1, 7)
                    """,
                    (first_activity_month, today.isoformat()),
                )
            }
            activity_total = sum(activity_counts.values())
            for month in activity_months:
                month["percentage"] = (
                    round(
                        activity_counts.get(month["key"], 0) * 100 / activity_total,
                        1,
                    )
                    if activity_total
                    else 0
                )

            dashboard_data = {
                "finance_bars": finance_bars,
                "goal_statuses": goal_statuses,
                "activity_months": activity_months,
            }
        return render_template(
            "company_dashboard.html",
            password_is_set=password_is_set,
            unlocked=g.dashboard_unlocked,
            dashboard_data=dashboard_data,
        )

    @app.post("/dashboard/unlock")
    @login_required
    def unlock_company_dashboard():
        access = get_db().execute(
            "SELECT password_hash, version FROM dashboard_access WHERE id = 1"
        ).fetchone()
        password = request.form.get("password", "")
        if access and check_password_hash(access["password_hash"], password):
            session["dashboard_access_version"] = access["version"]
            flash("Company dashboard unlocked.", "success")
        else:
            flash("The company entrance password is incorrect.", "error")
        return redirect(url_for("company_dashboard"))

    @app.route("/dashboard/password", methods=("GET", "POST"))
    @login_required
    @record_manager_required
    def manage_dashboard_password():
        password_is_set = (
            get_db().execute(
                "SELECT 1 FROM dashboard_access WHERE id = 1"
            ).fetchone()
            is not None
        )
        if request.method == "POST":
            new_password = request.form.get("new_password", "")
            confirm_password = request.form.get("confirm_password", "")
            if not 12 <= len(new_password) <= 128:
                flash("Use a company entrance password from 12 to 128 characters.", "error")
            elif new_password != confirm_password:
                flash("The company entrance passwords do not match.", "error")
            else:
                with get_db() as db:
                    access = db.execute(
                        "SELECT version FROM dashboard_access WHERE id = 1"
                    ).fetchone()
                    version = access["version"] + 1 if access else 1
                    db.execute(
                        """
                        INSERT INTO dashboard_access (id, password_hash, version)
                        VALUES (1, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            password_hash = excluded.password_hash,
                            version = excluded.version
                        """,
                        (generate_password_hash(new_password), version),
                    )
                session["dashboard_access_version"] = version
                flash(
                    "Company entrance password changed."
                    if password_is_set
                    else "Company entrance password set.",
                    "success",
                )
                return redirect(url_for("company_dashboard"))
        return render_template(
            "dashboard_password.html",
            password_is_set=password_is_set,
        )

    @app.route("/")
    def index():
        if not setup_complete():
            return redirect(url_for("setup"))
        if g.visitor and not g.dashboard_unlocked:
            return redirect(url_for("visitor_home"))
        if not g.member and not g.visitor:
            return redirect(url_for("login"))
        db = get_db()
        totals = db.execute(
            """
            SELECT COALESCE(SUM(amount), 0) AS approved_total,
                (SELECT COUNT(*) FROM savings WHERE status = 'PENDING' AND deleted_at IS NULL) AS pending_count
            FROM savings WHERE status = 'APPROVED' AND deleted_at IS NULL
            """
        ).fetchone()
        outside_total = db.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM outside_funds WHERE deleted_at IS NULL"
        ).fetchone()[0]
        account_total = totals["approved_total"] + outside_total
        savings = db.execute(
            """
            SELECT s.*, m.display_name AS member_name
            FROM savings s JOIN members m ON m.id = s.member_id
            WHERE s.deleted_at IS NULL
            ORDER BY s.paid_on DESC, s.id DESC LIMIT 5
            """
        ).fetchall()
        activities = db.execute(
            """
            SELECT a.*, m.display_name AS author_name,
                GROUP_CONCAT(amem.display_name, ', ') AS participants
            FROM activities a
            JOIN members m ON m.id = a.created_by
            LEFT JOIN activity_members link ON link.activity_id = a.id
            LEFT JOIN members amem ON amem.id = link.member_id
            WHERE a.deleted_at IS NULL
            GROUP BY a.id ORDER BY a.activity_on DESC, a.id DESC LIMIT 5
            """
        ).fetchall()
        return render_template(
            "dashboard.html",
            totals=totals,
            outside_total=outside_total,
            account_total=account_total,
            savings=savings,
            activities=activities,
        )

    @app.get("/about")
    @login_required
    def about_us():
        return render_template("about.html")

    @app.route("/setup", methods=("GET", "POST"))
    def setup():
        if setup_complete():
            return redirect(url_for("login"))
        if request.method == "POST":
            names = [name.strip() for name in request.form.getlist("display_name")]
            usernames = [username.strip().lower() for username in request.form.getlist("username")]
            passwords = request.form.getlist("password")
            approver_index = request.form.get("approver")
            errors = []

            if not (len(names) == len(usernames) == len(passwords) == 3):
                errors.append("Enter details for all three members.")
            if len(names) == 3 and any(not name or len(name) > 80 for name in names):
                errors.append("Each member name is required and must be 80 characters or fewer.")
            if len(usernames) == 3 and (
                any(not USERNAME_PATTERN.fullmatch(username) for username in usernames)
                or len(set(usernames)) != 3
            ):
                errors.append(
                    "Usernames must be unique and use 3–30 letters, numbers, dots, dashes, or underscores."
                )
            if len(passwords) == 3 and any(len(password) < 10 for password in passwords):
                errors.append("Each password must be at least 10 characters.")
            if len(names) == 3 and sum(
                bool(re.search(r"\bfidelia\b", name, re.IGNORECASE)) for name in names
            ) != 1:
                errors.append("Enter Fidelia's name for exactly one member account.")
            if approver_index not in {"0", "1", "2"}:
                errors.append("Choose one designated approver.")

            if not errors:
                db = get_db()
                try:
                    with db:
                        for index in range(3):
                            db.execute(
                                """
                                INSERT INTO members
                                    (username, display_name, password_hash, is_approver, is_record_manager)
                                VALUES (?, ?, ?, ?, ?)
                                """,
                                (
                                    usernames[index],
                                    names[index],
                                    generate_password_hash(passwords[index]),
                                    int(str(index) == approver_index),
                                    int(bool(re.search(r"\bfidelia\b", names[index], re.IGNORECASE))),
                                ),
                            )
                except sqlite3.IntegrityError:
                    flash("Setup could not be saved. Check that the usernames are unique.", "error")
                else:
                    flash("Your company is ready. Sign in to continue.", "success")
                    return redirect(url_for("login"))
            for error in errors:
                flash(error, "error")
        return render_template("setup.html")

    @app.route("/login", methods=("GET", "POST"))
    def login():
        if g.get("member"):
            return redirect(url_for("index"))
        if g.get("visitor"):
            return redirect(url_for("visitor_home"))
        if request.method == "POST":
            login_name = request.form.get("username", "").strip().lower()
            password = request.form.get("password", "")
            member = get_db().execute(
                "SELECT * FROM members WHERE username = ?", (login_name,)
            ).fetchone()
            if member and check_password_hash(member["password_hash"], password):
                if member["registration_status"] == "PENDING":
                    flash("Your account is awaiting Fidelia's approval.", "error")
                    return render_template("login.html")
                if not member["is_active"]:
                    flash("This account is inactive. Contact Fidelia for assistance.", "error")
                    return render_template("login.html")
                session.clear()
                session["member_id"] = member["id"]
                session["csrf_token"] = secrets.token_urlsafe(32)
                session["welcome_pending"] = True
                return redirect(url_for("welcome"))
            visitor = None
            if member is None:
                visitor = get_db().execute(
                    """
                    SELECT * FROM visitors
                    WHERE email = ? COLLATE NOCASE OR username = ? COLLATE NOCASE
                    """,
                    (login_name, login_name),
                ).fetchone()
            if visitor and check_password_hash(visitor["password_hash"], password):
                if not visitor["is_verified"]:
                    flash("Your registration is awaiting Fidelia's approval.", "error")
                    return render_template("login.html")
                session.clear()
                session["visitor_id"] = visitor["id"]
                session["csrf_token"] = secrets.token_urlsafe(32)
                return redirect(url_for("visitor_home"))
            flash("Username/email or password is incorrect.", "error")
        return render_template("login.html")

    @app.route("/register", methods=("GET", "POST"))
    def register():
        if g.get("member"):
            return redirect(url_for("index"))
        if g.get("visitor"):
            return redirect(url_for("visitor_home"))
        values = {
            "display_name": "",
            "username": "",
            "email": "",
            "phone": "",
            "location": "",
        }
        if request.method == "POST":
            values = {
                "display_name": request.form.get("display_name", "").strip(),
                "username": request.form.get("username", "").strip().lower(),
                "email": request.form.get("email", "").strip().lower(),
                "phone": request.form.get("phone", "").strip(),
                "location": request.form.get("location", "").strip(),
            }
            password = request.form.get("password", "")
            errors = []
            if not values["display_name"] or len(values["display_name"]) > 80:
                errors.append("Enter your full name (up to 80 characters).")
            if not USERNAME_PATTERN.fullmatch(values["username"]):
                errors.append(
                    "Username must use 3–30 letters, numbers, dots, dashes, or underscores."
                )
            if (
                len(values["email"]) > 254
                or not EMAIL_PATTERN.fullmatch(values["email"])
            ):
                errors.append("Enter a valid email address.")
            if len(values["phone"]) > 40:
                errors.append("Phone number must be 40 characters or fewer.")
            if len(values["location"]) > 160:
                errors.append("Location must be 160 characters or fewer.")
            if len(password) < 10:
                errors.append("Password must be at least 10 characters.")
            db = get_db()
            if USERNAME_PATTERN.fullmatch(values["username"]) and (
                db.execute(
                    "SELECT 1 FROM members WHERE username = ?",
                    (values["username"],),
                ).fetchone()
                or db.execute(
                    "SELECT 1 FROM visitors WHERE username = ? COLLATE NOCASE",
                    (values["username"],),
                ).fetchone()
            ):
                errors.append("That username is already in use. Choose another.")
            if EMAIL_PATTERN.fullmatch(values["email"]) and (
                db.execute(
                    "SELECT 1 FROM members WHERE lower(email) = ?",
                    (values["email"],),
                ).fetchone()
                or db.execute(
                    "SELECT 1 FROM visitors WHERE email = ? COLLATE NOCASE",
                    (values["email"],),
                ).fetchone()
            ):
                errors.append("An account request with that email already exists.")
            if errors:
                for error in errors:
                    flash(error, "error")
            else:
                with db:
                    db.execute(
                        """
                        INSERT INTO visitors
                            (display_name, username, email, password_hash, is_verified,
                                phone, location, role_label, created_at)
                        VALUES (?, ?, ?, ?, 0, ?, ?, 'Visitor', ?)
                        """,
                        (
                            values["display_name"],
                            values["username"],
                            values["email"],
                            generate_password_hash(password),
                            values["phone"],
                            values["location"],
                            datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        ),
                    )
                session.clear()
                session["csrf_token"] = secrets.token_urlsafe(32)
                session["registration_pending_welcome"] = True
                return redirect(url_for("welcome"))
        return render_template("register.html", values=values)

    @app.get("/visitor")
    def visitor_home():
        if not g.visitor:
            return redirect(url_for("login"))
        return render_template("visitor_home.html")

    @app.post("/visitor/logout")
    def visitor_logout():
        if not g.visitor:
            return redirect(url_for("login"))
        session.clear()
        flash("You have signed out of the visitor area.", "success")
        return redirect(url_for("login"))

    @app.get("/welcome")
    def welcome():
        if g.member:
            if not session.get("welcome_pending"):
                return redirect(url_for("index"))
            return render_template("welcome.html", registration_pending=False)
        if session.get("registration_pending_welcome"):
            return render_template("welcome.html", registration_pending=True)
        return redirect(url_for("login"))

    @app.post("/welcome/continue")
    def continue_welcome():
        if g.member and session.get("welcome_pending"):
            session.pop("welcome_pending", None)
            session["welcome_seen"] = True
            return redirect(url_for("index"))
        if session.get("registration_pending_welcome"):
            session.pop("registration_pending_welcome", None)
            return redirect(url_for("login"))
        return redirect(url_for("index") if g.member else url_for("login"))

    @app.post("/logout")
    @login_required
    def logout():
        session.clear()
        flash("You have been signed out.", "success")
        return redirect(url_for("login"))

    @app.route("/savings", methods=("GET", "POST"))
    @login_required
    def savings_page():
        db = get_db()
        show_archived = request.args.get("archived") == "1"
        if request.method == "POST":
            amount_text = request.form.get("amount", "").strip()
            try:
                amount = int(amount_text)
            except ValueError:
                amount = 0
            paid_on = parse_date(request.form.get("paid_on"))
            note = request.form.get("note", "").strip()
            errors = []
            if amount <= 0 or amount > 9_223_372_036_854_775_807:
                errors.append("Enter a whole RWF amount greater than zero.")
            if not paid_on:
                errors.append("Enter a valid payment date.")
            if len(note) > 500:
                errors.append("The note must be 500 characters or fewer.")
            if errors:
                for error in errors:
                    flash(error, "error")
            else:
                with db:
                    db.execute(
                        """
                        INSERT INTO savings (member_id, amount, paid_on, note)
                        VALUES (?, ?, ?, ?)
                        """,
                        (g.member["id"], amount, paid_on, note),
                    )
                flash("Savings entry submitted for approval.", "success")
                return redirect(url_for("savings_page"))

        archived_filter = "IS NOT NULL" if show_archived else "IS NULL"
        entries = db.execute(
            f"""
            SELECT s.*, m.display_name AS member_name,
                m.is_approver AS member_is_approver,
                reviewer.display_name AS reviewer_name
            FROM savings s
            JOIN members m ON m.id = s.member_id
            LEFT JOIN members reviewer ON reviewer.id = s.decision_by
            WHERE s.deleted_at {archived_filter}
            ORDER BY s.paid_on DESC, s.id DESC
            """
        ).fetchall()
        members = db.execute("SELECT id, display_name FROM members ORDER BY id").fetchall()
        return render_template(
            "savings.html",
            entries=entries,
            members=members,
            today=date.today(),
            show_archived=show_archived,
        )

    @app.route("/savings/<int:saving_id>/edit", methods=("GET", "POST"))
    @login_required
    def edit_saving(saving_id):
        db = get_db()
        entry = db.execute(
            """
            SELECT * FROM savings
            WHERE id = ? AND deleted_at IS NULL AND status = 'PENDING'
            """,
            (saving_id,),
        ).fetchone()
        if entry is None:
            abort(404)
        if g.member["is_approver"] and entry["member_id"] != g.member["id"]:
            abort(403)
        if request.method == "POST":
            amount_text = request.form.get("amount", "").strip()
            try:
                amount = int(amount_text)
            except ValueError:
                amount = 0
            paid_on = parse_date(request.form.get("paid_on"))
            note = request.form.get("note", "").strip()
            errors = []
            if amount <= 0 or amount > 9_223_372_036_854_775_807:
                errors.append("Enter a whole RWF amount greater than zero.")
            if not paid_on:
                errors.append("Enter a valid payment date.")
            if len(note) > 500:
                errors.append("The note must be 500 characters or fewer.")
            if errors:
                for error in errors:
                    flash(error, "error")
            else:
                with db:
                    result = db.execute(
                        """
                        UPDATE savings
                        SET amount = ?, paid_on = ?, note = ?, status = 'PENDING',
                            decision_by = NULL, decision_at = NULL, decision_note = ''
                        WHERE id = ? AND deleted_at IS NULL AND status = 'PENDING'
                        """,
                        (amount, paid_on, note, saving_id),
                    )
                if result.rowcount != 1:
                    flash("Only pending payments can be edited.", "error")
                    return redirect(url_for("savings_page"))
                flash("Payment updated and sent for approval again.", "success")
                return redirect(url_for("savings_page"))
        return render_template("edit_saving.html", entry=entry)

    @app.post("/savings/<int:saving_id>/decision")
    @login_required
    def saving_decision(saving_id):
        db = get_db()
        entry = db.execute("SELECT * FROM savings WHERE id = ?", (saving_id,)).fetchone()
        if entry is None:
            abort(404)
        if entry["status"] != "PENDING" or entry["deleted_at"] is not None:
            flash("Only active pending payments can be reviewed.", "error")
            return redirect(url_for("savings_page"))
        approver = db.execute(
            "SELECT id FROM members WHERE is_approver = 1"
        ).fetchone()
        if g.member["id"] != approver["id"]:
            abort(403)

        decision = request.form.get("decision")
        decision_note = request.form.get("decision_note", "").strip()
        if decision not in {"APPROVED", "REJECTED"}:
            abort(400, description="Choose a valid decision.")
        if decision == "REJECTED" and not decision_note:
            flash("Add a reason before rejecting a savings entry.", "error")
            return redirect(url_for("savings_page"))
        if len(decision_note) > 500:
            flash("The decision note must be 500 characters or fewer.", "error")
            return redirect(url_for("savings_page"))

        with db:
            result = db.execute(
                """
                UPDATE savings
                SET status = ?, decision_by = ?, decision_at = ?, decision_note = ?
                WHERE id = ? AND status = 'PENDING' AND deleted_at IS NULL
                """,
                (
                    decision,
                    g.member["id"],
                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    decision_note,
                    saving_id,
                ),
            )
        if result.rowcount != 1:
            flash("This entry was already reviewed.", "error")
        else:
            flash(f"Savings entry {decision.lower()}.", "success")
        return redirect(url_for("savings_page"))

    @app.post("/savings/<int:saving_id>/archive")
    @login_required
    def archive_saving(saving_id):
        exists = get_db().execute(
            "SELECT member_id, status, deleted_at FROM savings WHERE id = ?",
            (saving_id,),
        ).fetchone()
        if exists is None:
            abort(404)
        if exists["status"] != "PENDING" or exists["deleted_at"] is not None:
            flash("Only pending payments can be archived.", "error")
            return redirect(url_for("savings_page"))
        if (
            g.member["is_approver"]
            and exists["member_id"] != g.member["id"]
        ):
            abort(403)
        set_archived_record(
            "savings",
            saving_id,
            True,
            "Savings payment",
            required_role=None,
            required_status="PENDING",
        )
        return redirect(url_for("savings_page"))

    @app.post("/savings/<int:saving_id>/restore")
    @login_required
    def restore_saving(saving_id):
        exists = get_db().execute(
            "SELECT 1 FROM savings WHERE id = ?", (saving_id,)
        ).fetchone()
        if exists is None:
            abort(404)
        set_archived_record(
            "savings", saving_id, False, "Savings payment", "is_approver"
        )
        return redirect(url_for("savings_page"))

    @app.post("/savings/<int:saving_id>/delete")
    @login_required
    def delete_archived_saving(saving_id):
        db = get_db()
        archived = db.execute(
            "SELECT 1 FROM savings WHERE id = ? AND deleted_at IS NOT NULL",
            (saving_id,),
        ).fetchone()
        if archived is None:
            abort(404)
        with db:
            result = db.execute(
                "DELETE FROM savings WHERE id = ? AND deleted_at IS NOT NULL",
                (saving_id,),
            )
        if result.rowcount != 1:
            flash("This payment is no longer archived and could not be deleted.", "error")
        else:
            flash("Archived payment permanently deleted.", "success")
        return redirect(url_for("savings_page", archived=1))

    @app.get("/members")
    @login_required
    def members_page():
        db = get_db()
        members = db.execute(
            """
            SELECT id, display_name, username, phone, email, location, position,
                is_active, is_approver, is_record_manager
            FROM members
            WHERE registration_status = 'APPROVED'
            ORDER BY display_name COLLATE NOCASE, id
            """
        ).fetchall()
        return render_template("members.html", members=members)

    @app.get("/visitors")
    @login_required
    @record_manager_required
    def visitors_page():
        db = get_db()
        pending_visitors = db.execute(
            """
            SELECT id, display_name, username, email, phone, location, created_at
            FROM visitors WHERE is_verified = 0
            ORDER BY created_at, id
            """
        ).fetchall()
        visitors = db.execute(
            """
            SELECT id, display_name, username, email, phone, location, role_label, created_at
            FROM visitors WHERE is_verified = 1
            ORDER BY display_name COLLATE NOCASE, id
            """
        ).fetchall()
        return render_template(
            "visitors.html",
            pending_visitors=pending_visitors,
            visitors=visitors,
        )

    @app.post("/visitors/<int:visitor_id>/approve")
    @login_required
    @record_manager_required
    def approve_visitor(visitor_id):
        role_label = request.form.get("role_label", "").strip()
        if not role_label or len(role_label) > 100:
            flash("Enter a visitor role of 100 characters or fewer.", "error")
            return redirect(url_for("visitors_page"))
        with get_db() as db:
            result = db.execute(
                """
                UPDATE visitors SET is_verified = 1, role_label = ?
                WHERE id = ? AND is_verified = 0
                """,
                (role_label, visitor_id),
            )
        if result.rowcount != 1:
            abort(404)
        flash("Visitor registration approved.", "success")
        return redirect(url_for("visitors_page"))

    @app.post("/members/<int:member_id>/approve-registration")
    @login_required
    @record_manager_required
    def approve_registration(member_id):
        with get_db() as db:
            result = db.execute(
                """
                UPDATE members
                SET registration_status = 'APPROVED', is_active = 1
                WHERE id = ? AND registration_status = 'PENDING'
                """,
                (member_id,),
            )
        if result.rowcount != 1:
            abort(404)
        flash("New member registration approved.", "success")
        return redirect(url_for("members_page"))

    @app.post("/members/<int:member_id>/remove-registration")
    @login_required
    @record_manager_required
    def remove_registration(member_id):
        with get_db() as db:
            result = db.execute(
                "DELETE FROM members WHERE id = ? AND registration_status = 'PENDING'",
                (member_id,),
            )
        if result.rowcount != 1:
            abort(404)
        flash("Pending member registration removed.", "success")
        return redirect(url_for("members_page"))

    @app.post("/visitors/<int:visitor_id>/remove-pending")
    @login_required
    @record_manager_required
    def remove_pending_visitor(visitor_id):
        with get_db() as db:
            result = db.execute(
                "DELETE FROM visitors WHERE id = ? AND is_verified = 0",
                (visitor_id,),
            )
        if result.rowcount != 1:
            abort(404)
        flash("Pending visitor signup removed.", "success")
        return redirect(url_for("visitors_page"))

    @app.post("/visitors/<int:visitor_id>/remove-approved")
    @login_required
    @record_manager_required
    def remove_approved_visitor(visitor_id):
        with get_db() as db:
            result = db.execute(
                "DELETE FROM visitors WHERE id = ? AND is_verified = 1",
                (visitor_id,),
            )
        if result.rowcount != 1:
            abort(404)
        flash("Approved visitor removed.", "success")
        return redirect(url_for("visitors_page"))

    @app.route("/members/add", methods=("GET", "POST"))
    @login_required
    @record_manager_required
    def add_member():
        if request.method == "POST":
            values, errors = validate_member_form(password_required=True)
            if (
                get_db().execute(
                    "SELECT 1 FROM members WHERE username = ?", (values["username"],)
                ).fetchone()
                or get_db().execute(
                    "SELECT 1 FROM visitors WHERE username = ? COLLATE NOCASE",
                    (values["username"],),
                ).fetchone()
            ):
                errors.append("That username is already in use.")
            if errors:
                for error in errors:
                    flash(error, "error")
            else:
                with get_db() as db:
                    db.execute(
                        """
                        INSERT INTO members
                            (display_name, username, password_hash, phone, email, location,
                                position, is_active)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            values["display_name"],
                            values["username"],
                            generate_password_hash(values["password"]),
                            values["phone"],
                            values["email"],
                            values["location"],
                            values["position"],
                            int(values["is_active"]),
                        ),
                    )
                flash("New member added.", "success")
                return redirect(url_for("members_page"))
            return render_template("edit_member.html", member=values, is_new=True)
        return render_template("edit_member.html", member=None, is_new=True)

    @app.route("/members/<int:member_id>/edit", methods=("GET", "POST"))
    @login_required
    def edit_member(member_id):
        if member_id != g.member["id"]:
            abort(403)
        return redirect(url_for("edit_own_profile"))

    @app.route("/profile", methods=("GET", "POST"))
    @login_required
    def edit_own_profile():
        db = get_db()
        member_id = g.member["id"]
        if request.method == "POST":
            values, errors = validate_own_profile_form()
            if errors:
                for error in errors:
                    flash(error, "error")
            else:
                with db:
                    result = db.execute(
                        """
                        UPDATE members
                        SET display_name = ?, phone = ?, email = ?, location = ?
                        WHERE id = ? AND registration_status = 'APPROVED' AND is_active = 1
                        """,
                        (
                            values["display_name"],
                            values["phone"],
                            values["email"],
                            values["location"],
                            member_id,
                        ),
                    )
                if result.rowcount != 1:
                    abort(403)
                flash("Your profile was updated.", "success")
                return redirect(url_for("members_page"))
        else:
            values = {
                "display_name": g.member["display_name"],
                "phone": g.member["phone"],
                "email": g.member["email"],
                "location": g.member["location"],
            }
        return render_template("edit_own_profile.html", values=values)

    @app.post("/members/remove", defaults={"member_id": None})
    @app.post("/members/<int:member_id>/remove")
    @login_required
    @record_manager_required
    def remove_member(member_id):
        if member_id is None:
            try:
                member_id = int(request.form["member_id"])
            except (KeyError, ValueError):
                flash("Choose a member to remove.", "error")
                return redirect(url_for("members_page"))

        member = get_db().execute(
            """
            SELECT id, display_name, registration_status
            FROM members WHERE id = ?
            """,
            (member_id,),
        ).fetchone()
        if member is None or member["registration_status"] != "APPROVED":
            abort(404)

        db = get_db()
        trend_uploads = [
            filename
            for row in db.execute(
                """
                SELECT photo_filename, document_filename FROM trends
                WHERE member_id = ?
                """,
                (member_id,),
            )
            for filename in (row["photo_filename"], row["document_filename"])
            if filename
        ]
        try:
            with db:
                db.execute("DELETE FROM trends WHERE member_id = ?", (member_id,))
                db.execute(
                    """
                    DELETE FROM savings
                    WHERE member_id = ? OR decision_by = ? OR deleted_by = ?
                    """,
                    (member_id, member_id, member_id),
                )
                db.execute(
                    "DELETE FROM activities WHERE created_by = ? OR deleted_by = ?",
                    (member_id, member_id),
                )
                db.execute(
                    "DELETE FROM activity_members WHERE member_id = ?",
                    (member_id,),
                )
                db.execute(
                    """
                    DELETE FROM outside_funds
                    WHERE created_by = ? OR deleted_by = ?
                    """,
                    (member_id, member_id),
                )
                debt_ids = [
                    row["id"]
                    for row in db.execute(
                        """
                        SELECT id FROM debts
                        WHERE created_by = ? OR deleted_by = ?
                            OR id IN (
                                SELECT debt_id FROM debt_repayments WHERE created_by = ?
                            )
                        """,
                        (member_id, member_id, member_id),
                    )
                ]
                if debt_ids:
                    placeholders = ", ".join("?" for _ in debt_ids)
                    db.execute(
                        f"""
                        DELETE FROM debt_repayments
                        WHERE created_by = ? OR debt_id IN ({placeholders})
                        """,
                        (member_id, *debt_ids),
                    )
                    db.execute(
                        f"DELETE FROM debts WHERE id IN ({placeholders})",
                        debt_ids,
                    )
                db.execute(
                    "DELETE FROM members WHERE id = ?",
                    (member_id,),
                )
        except sqlite3.IntegrityError:
            app.logger.exception("Could not remove member %s and linked records", member_id)
            flash("This member could not be removed because linked records remain.", "error")
            return redirect(url_for("members_page"))

        uploads_removed = True
        for filename in trend_uploads:
            uploads_removed = remove_trend_upload(filename) and uploads_removed
        if member_id == g.member["id"]:
            session.clear()
        if uploads_removed:
            flash(
                f"{member['display_name']} and their linked records were permanently removed.",
                "success",
            )
        else:
            flash(
                f"{member['display_name']} and their linked records were removed, "
                "but one or more Trends uploads could not be cleaned up.",
                "error",
            )
        return redirect(url_for("members_page"))

    @app.get("/goals")
    @login_required
    def goals_page():
        goals = get_db().execute(
            """
            SELECT id, title, description, target_date, status
            FROM goals
            ORDER BY CASE status
                WHEN 'PLANNED' THEN 0
                WHEN 'IN_PROGRESS' THEN 1
                ELSE 2
            END, target_date, id DESC
            """
        ).fetchall()
        return render_template("goals.html", goals=goals)

    @app.route("/goals/add", methods=("GET", "POST"))
    @login_required
    @record_manager_required
    def add_goal():
        if request.method == "POST":
            values, errors = validate_goal_form()
            if errors:
                for error in errors:
                    flash(error, "error")
            else:
                with get_db() as db:
                    db.execute(
                        """
                        INSERT INTO goals
                            (title, description, target_date, status, created_by, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            values["title"],
                            values["description"],
                            parse_date(values["target_date"]),
                            values["status"],
                            g.member["id"],
                            datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        ),
                    )
                flash("Goal added.", "success")
                return redirect(url_for("goals_page"))
        else:
            values = {
                "title": "",
                "description": "",
                "target_date": "",
                "status": "PLANNED",
            }
        return render_template(
            "goal_form.html",
            values=values,
            is_new=True,
            goal_statuses=GOAL_STATUSES,
        )

    @app.route("/goals/<int:goal_id>/edit", methods=("GET", "POST"))
    @login_required
    @record_manager_required
    def edit_goal(goal_id):
        db = get_db()
        goal = db.execute("SELECT * FROM goals WHERE id = ?", (goal_id,)).fetchone()
        if goal is None:
            abort(404)
        if request.method == "POST":
            values, errors = validate_goal_form()
            if errors:
                for error in errors:
                    flash(error, "error")
                form_values = values
            else:
                with db:
                    db.execute(
                        """
                        UPDATE goals
                        SET title = ?, description = ?, target_date = ?, status = ?
                        WHERE id = ?
                        """,
                        (
                            values["title"],
                            values["description"],
                            parse_date(values["target_date"]),
                            values["status"],
                            goal_id,
                        ),
                    )
                flash("Goal updated.", "success")
                return redirect(url_for("goals_page"))
        else:
            form_values = dict(goal)
        return render_template(
            "goal_form.html",
            values=form_values,
            is_new=False,
            goal_statuses=GOAL_STATUSES,
        )

    @app.post("/goals/<int:goal_id>/delete")
    @login_required
    @record_manager_required
    def delete_goal(goal_id):
        with get_db() as db:
            result = db.execute("DELETE FROM goals WHERE id = ?", (goal_id,))
        if result.rowcount != 1:
            abort(404)
        flash("Goal deleted.", "success")
        return redirect(url_for("goals_page"))

    @app.route("/activities", methods=("GET", "POST"))
    @login_required
    def activities_page():
        db = get_db()
        show_archived = request.args.get("archived") == "1"
        members = db.execute("SELECT id, display_name FROM members ORDER BY id").fetchall()
        if request.method == "POST":
            if not g.member["is_record_manager"]:
                abort(403)
            activity_on = parse_date(request.form.get("activity_on"))
            description = request.form.get("description", "").strip()
            notes = request.form.get("notes", "").strip()
            participant_ids = set(request.form.getlist("participants"))
            valid_ids = {str(member["id"]) for member in members}
            errors = []
            if not activity_on:
                errors.append("Enter a valid activity date.")
            if not description or len(description) > 500:
                errors.append("Activity description is required and must be 500 characters or fewer.")
            if not participant_ids or not participant_ids.issubset(valid_ids):
                errors.append("Select at least one member involved.")
            if len(notes) > 1000:
                errors.append("Notes must be 1,000 characters or fewer.")
            if errors:
                for error in errors:
                    flash(error, "error")
            else:
                with db:
                    cursor = db.execute(
                        """
                        INSERT INTO activities (activity_on, description, notes, created_by, created_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            activity_on,
                            description,
                            notes,
                            g.member["id"],
                            datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        ),
                    )
                    db.executemany(
                        "INSERT INTO activity_members (activity_id, member_id) VALUES (?, ?)",
                        [(cursor.lastrowid, int(member_id)) for member_id in participant_ids],
                    )
                flash("Activity recorded.", "success")
                return redirect(url_for("activities_page"))

        archived_filter = "IS NOT NULL" if show_archived else "IS NULL"
        activities = db.execute(
            f"""
            SELECT a.*, author.display_name AS author_name,
                GROUP_CONCAT(participant.display_name, ', ') AS participants
            FROM activities a
            JOIN members author ON author.id = a.created_by
            LEFT JOIN activity_members link ON link.activity_id = a.id
            LEFT JOIN members participant ON participant.id = link.member_id
            WHERE a.deleted_at {archived_filter}
            GROUP BY a.id ORDER BY a.activity_on DESC, a.id DESC
            """
        ).fetchall()
        return render_template(
            "activities.html",
            activities=activities,
            members=members,
            today=date.today(),
            show_archived=show_archived,
        )

    @app.route("/activities/<int:activity_id>/edit", methods=("GET", "POST"))
    @login_required
    @record_manager_required
    def edit_activity(activity_id):
        db = get_db()
        activity = db.execute(
            "SELECT * FROM activities WHERE id = ? AND deleted_at IS NULL", (activity_id,)
        ).fetchone()
        if activity is None:
            abort(404)
        members = db.execute("SELECT id, display_name FROM members ORDER BY id").fetchall()
        selected_members = {
            row["member_id"]
            for row in db.execute(
                "SELECT member_id FROM activity_members WHERE activity_id = ?",
                (activity_id,),
            )
        }
        if request.method == "POST":
            activity_on = parse_date(request.form.get("activity_on"))
            description = request.form.get("description", "").strip()
            notes = request.form.get("notes", "").strip()
            participant_ids = set(request.form.getlist("participants"))
            valid_ids = {str(member["id"]) for member in members}
            errors = []
            if not activity_on:
                errors.append("Enter a valid activity date.")
            if not description or len(description) > 500:
                errors.append("Activity description is required and must be 500 characters or fewer.")
            if not participant_ids or not participant_ids.issubset(valid_ids):
                errors.append("Select at least one member involved.")
            if len(notes) > 1000:
                errors.append("Notes must be 1,000 characters or fewer.")
            if errors:
                for error in errors:
                    flash(error, "error")
            else:
                with db:
                    db.execute(
                        """
                        UPDATE activities
                        SET activity_on = ?, description = ?, notes = ?
                        WHERE id = ? AND deleted_at IS NULL
                        """,
                        (activity_on, description, notes, activity_id),
                    )
                    db.execute(
                        "DELETE FROM activity_members WHERE activity_id = ?",
                        (activity_id,),
                    )
                    db.executemany(
                        "INSERT INTO activity_members (activity_id, member_id) VALUES (?, ?)",
                        [(activity_id, int(member_id)) for member_id in participant_ids],
                    )
                flash("Activity updated.", "success")
                return redirect(url_for("activities_page"))
            selected_members = {int(member_id) for member_id in participant_ids if member_id.isdigit()}
        return render_template(
            "edit_activity.html",
            activity=activity,
            members=members,
            selected_members=selected_members,
        )

    @app.post("/activities/<int:activity_id>/archive")
    @login_required
    @record_manager_required
    def archive_activity(activity_id):
        exists = get_db().execute(
            "SELECT 1 FROM activities WHERE id = ?", (activity_id,)
        ).fetchone()
        if exists is None:
            abort(404)
        set_archived_record("activities", activity_id, True, "Activity")
        return redirect(url_for("activities_page"))

    @app.post("/activities/<int:activity_id>/restore")
    @login_required
    @record_manager_required
    def restore_activity(activity_id):
        exists = get_db().execute(
            "SELECT 1 FROM activities WHERE id = ?", (activity_id,)
        ).fetchone()
        if exists is None:
            abort(404)
        set_archived_record("activities", activity_id, False, "Activity")
        return redirect(url_for("activities_page"))

    @app.post("/activities/<int:activity_id>/delete")
    @login_required
    @record_manager_required
    def delete_activity(activity_id):
        db = get_db()
        with db:
            result = db.execute(
                "DELETE FROM activities WHERE id = ?",
                (activity_id,),
            )
        if result.rowcount != 1:
            abort(404)
        flash("Activity permanently deleted.", "success")
        return redirect(url_for("activities_page"))

    @app.route("/trends", methods=("GET", "POST"))
    @login_required
    def trends_page():
        db = get_db()
        if request.method == "POST":
            content = request.form.get("content", "").strip()
            photo, photo_error = trend_photo_upload()
            document, document_error = trend_document_upload()
            errors = []
            if photo_error:
                errors.append(photo_error)
            if document_error:
                errors.append(document_error)
            if len(content) > 3000:
                errors.append("A Trends post must be 3,000 characters or fewer.")
            if not content and photo is None and document is None:
                errors.append("Write a message or attach a photo or file before posting.")
            if errors:
                for error in errors:
                    flash(error, "error")
            else:
                photo_filename = save_trend_upload(*photo[:2]) if photo else None
                document_filename = save_trend_upload(*document[:2]) if document else None
                now = datetime.now(timezone.utc).isoformat(timespec="seconds")
                with db:
                    db.execute(
                        """
                        INSERT INTO trends
                            (member_id, content, photo_filename, document_filename,
                                document_name, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            g.member["id"],
                            content,
                            photo_filename,
                            document_filename,
                            document[2] if document else None,
                            now,
                            now,
                        ),
                    )
                flash("Your trend was posted.", "success")
                return redirect(url_for("trends_page"))

        posts = db.execute(
            """
            SELECT trends.*, members.display_name AS author_name
            FROM trends
            JOIN members ON members.id = trends.member_id
            ORDER BY trends.created_at DESC, trends.id DESC
            """
        ).fetchall()
        return render_template("trends.html", posts=posts)

    @app.route("/trends/<int:trend_id>/edit", methods=("GET", "POST"))
    @login_required
    def edit_trend(trend_id):
        db = get_db()
        post = db.execute(
            "SELECT * FROM trends WHERE id = ?", (trend_id,)
        ).fetchone()
        if post is None:
            abort(404)
        if post["member_id"] != g.member["id"]:
            abort(403)

        if request.method == "POST":
            content = request.form.get("content", "").strip()
            photo, photo_error = trend_photo_upload()
            document, document_error = trend_document_upload()
            remove_photo = request.form.get("remove_photo") == "1"
            remove_document = request.form.get("remove_document") == "1"
            errors = []
            if photo_error:
                errors.append(photo_error)
            if document_error:
                errors.append(document_error)
            if len(content) > 3000:
                errors.append("A Trends post must be 3,000 characters or fewer.")
            if photo and remove_photo:
                errors.append("Choose a replacement photo or remove the current photo, not both.")
            if document and remove_document:
                errors.append("Choose a replacement file or remove the current file, not both.")
            if (
                not content
                and photo is None
                and (remove_photo or not post["photo_filename"])
                and document is None
                and (remove_document or not post["document_filename"])
            ):
                errors.append("Write a message or attach a photo or file before saving.")
            if errors:
                for error in errors:
                    flash(error, "error")
                values = {"content": content}
            else:
                old_filename = post["photo_filename"]
                old_document_filename = post["document_filename"]
                new_filename = (
                    save_trend_upload(*photo[:2])
                    if photo
                    else None if remove_photo
                    else old_filename
                )
                new_document_filename = (
                    save_trend_upload(*document[:2])
                    if document
                    else None if remove_document
                    else old_document_filename
                )
                new_document_name = (
                    document[2]
                    if document
                    else None if remove_document
                    else post["document_name"]
                )
                with db:
                    result = db.execute(
                        """
                        UPDATE trends
                        SET content = ?, photo_filename = ?, document_filename = ?,
                            document_name = ?, updated_at = ?
                        WHERE id = ? AND member_id = ?
                        """,
                        (
                            content,
                            new_filename,
                            new_document_filename,
                            new_document_name,
                            datetime.now(timezone.utc).isoformat(timespec="seconds"),
                            trend_id,
                            g.member["id"],
                        ),
                    )
                if result.rowcount != 1:
                    abort(404)
                photo_removed = (
                        remove_trend_upload(old_filename)
                    if old_filename and old_filename != new_filename
                    else True
                )
                document_removed = (
                    remove_trend_upload(old_document_filename)
                    if old_document_filename and old_document_filename != new_document_filename
                    else True
                )
                if photo_removed and document_removed:
                    flash("Your trend was updated.", "success")
                else:
                    flash(
                        "Your trend was updated, but one or more old uploads could not be cleaned up.",
                        "error",
                    )
                return redirect(url_for("trends_page"))
        else:
            values = {"content": post["content"]}

        return render_template("edit_trend.html", post=post, values=values)

    @app.post("/trends/<int:trend_id>/delete")
    @login_required
    def delete_trend(trend_id):
        db = get_db()
        post = db.execute(
            """
            SELECT member_id, photo_filename, document_filename
            FROM trends WHERE id = ?
            """,
            (trend_id,),
        ).fetchone()
        if post is None:
            abort(404)
        if post["member_id"] != g.member["id"]:
            abort(403)
        with db:
            result = db.execute(
                "DELETE FROM trends WHERE id = ? AND member_id = ?",
                (trend_id, g.member["id"]),
            )
        if result.rowcount != 1:
            abort(404)
        uploads_removed = remove_trend_upload(post["photo_filename"])
        uploads_removed = remove_trend_upload(post["document_filename"]) and uploads_removed
        if uploads_removed:
            flash("Your trend was deleted.", "success")
        else:
            flash("Your trend was deleted, but one or more uploads could not be cleaned up.", "error")
        return redirect(url_for("trends_page"))

    @app.get("/trends/photos/<filename>")
    @login_required
    def trend_photo_file(filename):
        exists = get_db().execute(
            "SELECT 1 FROM trends WHERE photo_filename = ?", (filename,)
        ).fetchone()
        if exists is None:
            abort(404)
        response = send_from_directory(app.config["TREND_UPLOAD_FOLDER"], filename)
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/trends/<int:trend_id>/file")
    @login_required
    def trend_document_file(trend_id):
        post = get_db().execute(
            "SELECT document_filename, document_name FROM trends WHERE id = ?",
            (trend_id,),
        ).fetchone()
        if post is None or not post["document_filename"]:
            abort(404)
        extension = Path(post["document_filename"]).suffix.lower()
        response = send_from_directory(
            app.config["TREND_UPLOAD_FOLDER"],
            post["document_filename"],
            as_attachment=extension != ".pdf",
            download_name=post["document_name"],
            mimetype=TREND_DOCUMENT_TYPES[extension],
        )
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/debts")
    @login_required
    def debts_page():
        db = get_db()
        show_archived = request.args.get("archived") == "1"
        archived_filter = "IS NOT NULL" if show_archived else "IS NULL"
        debts = db.execute(
            f"""
            SELECT d.*, creator.display_name AS creator_name,
                COALESCE(SUM(r.amount), 0) AS repaid_amount,
                d.amount - COALESCE(SUM(r.amount), 0) AS balance
            FROM debts d
            JOIN members creator ON creator.id = d.created_by
            LEFT JOIN debt_repayments r ON r.debt_id = d.id
            WHERE d.deleted_at {archived_filter}
            GROUP BY d.id
            ORDER BY d.repay_by, d.id DESC
            """
        ).fetchall()
        repayments = db.execute(
            f"""
            SELECT r.*, recorder.display_name AS recorder_name
            FROM debt_repayments r
            JOIN debts d ON d.id = r.debt_id
            JOIN members recorder ON recorder.id = r.created_by
            WHERE d.deleted_at {archived_filter}
            ORDER BY r.paid_on DESC, r.id DESC
            """
        ).fetchall()
        repayments_by_debt = {}
        for repayment in repayments:
            repayments_by_debt.setdefault(repayment["debt_id"], []).append(repayment)
        amounts = {
            "owed_to_efvs": sum(debt["balance"] for debt in debts if debt["direction"] == "LENT"),
            "efvs_owes": sum(debt["balance"] for debt in debts if debt["direction"] == "BORROWED"),
        }
        return render_template(
            "debts.html",
            debts=debts,
            repayments_by_debt=repayments_by_debt,
            amounts=amounts,
            show_archived=show_archived,
            today=date.today(),
        )

    @app.route("/debts/add", methods=("GET", "POST"))
    @login_required
    @record_manager_required
    def add_debt():
        if request.method == "POST":
            values, errors = validate_debt_form()
            if errors:
                for error in errors:
                    flash(error, "error")
            else:
                with get_db() as db:
                    db.execute(
                        """
                        INSERT INTO debts
                            (direction, person_name, received_on, amount, repay_by, note,
                                created_by, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            values["direction"],
                            values["person_name"],
                            values["received_on"],
                            values["amount"],
                            values["repay_by"],
                            values["note"],
                            g.member["id"],
                            datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        ),
                    )
                flash("Debt recorded.", "success")
                return redirect(url_for("debts_page"))
            return render_template(
                "debt_form.html", values=values, is_new=True, today=date.today()
            )
        return render_template(
            "debt_form.html", values=None, is_new=True, today=date.today()
        )

    @app.route("/debts/<int:debt_id>/edit", methods=("GET", "POST"))
    @login_required
    @record_manager_required
    def edit_debt(debt_id):
        db = get_db()
        debt = db.execute(
            "SELECT * FROM debts WHERE id = ? AND deleted_at IS NULL", (debt_id,)
        ).fetchone()
        if debt is None:
            abort(404)

        if request.method == "POST":
            values, errors = validate_debt_form()
            payment_summary = db.execute(
                """
                SELECT COALESCE(SUM(amount), 0) AS repaid_amount, MIN(paid_on) AS first_payment
                FROM debt_repayments WHERE debt_id = ?
                """,
                (debt_id,),
            ).fetchone()
            if values["amount"] < payment_summary["repaid_amount"]:
                errors.append("The amount cannot be less than the repayments already recorded.")
            if (
                values["received_on"]
                and payment_summary["first_payment"]
                and values["received_on"] > payment_summary["first_payment"]
            ):
                errors.append("The received date cannot be after a repayment date already recorded.")
            if errors:
                for error in errors:
                    flash(error, "error")
                return render_template(
                    "debt_form.html", values=values, is_new=False, today=date.today()
                )
            with db:
                db.execute(
                    """
                    UPDATE debts
                    SET direction = ?, person_name = ?, received_on = ?, amount = ?,
                        repay_by = ?, note = ?
                    WHERE id = ? AND deleted_at IS NULL
                    """,
                    (
                        values["direction"],
                        values["person_name"],
                        values["received_on"],
                        values["amount"],
                        values["repay_by"],
                        values["note"],
                        debt_id,
                    ),
                )
            flash("Debt record updated.", "success")
            return redirect(url_for("debts_page"))

        return render_template(
            "debt_form.html", values=dict(debt), is_new=False, today=date.today()
        )

    @app.post("/debts/<int:debt_id>/repayments")
    @login_required
    @record_manager_required
    def record_debt_repayment(debt_id):
        db = get_db()
        debt = db.execute(
            "SELECT id, received_on FROM debts WHERE id = ? AND deleted_at IS NULL",
            (debt_id,),
        ).fetchone()
        if debt is None:
            abort(404)
        amount_text = request.form.get("amount", "").strip()
        try:
            amount = int(amount_text)
        except ValueError:
            amount = 0
        paid_on = parse_date(request.form.get("paid_on"))
        errors = []
        if amount <= 0 or amount > 9_223_372_036_854_775_807:
            errors.append("Enter a whole RWF repayment amount greater than zero.")
        if not paid_on:
            errors.append("Enter a valid repayment date.")
        elif paid_on < debt["received_on"]:
            errors.append("A repayment date cannot be before the funds-received date.")
        if errors:
            for error in errors:
                flash(error, "error")
            return redirect(url_for("debts_page"))

        with db:
            balance = db.execute(
                """
                SELECT debts.amount - COALESCE(SUM(debt_repayments.amount), 0)
                FROM debts LEFT JOIN debt_repayments ON debt_repayments.debt_id = debts.id
                WHERE debts.id = ? AND debts.deleted_at IS NULL
                GROUP BY debts.id
                """,
                (debt_id,),
            ).fetchone()[0]
            if amount > balance:
                flash("The repayment cannot be greater than the outstanding balance.", "error")
            else:
                db.execute(
                    """
                    INSERT INTO debt_repayments (debt_id, amount, paid_on, created_by, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        debt_id,
                        amount,
                        paid_on,
                        g.member["id"],
                        datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    ),
                )
        if amount <= balance:
            flash("Repayment recorded.", "success")
        return redirect(url_for("debts_page"))

    @app.post("/debts/<int:debt_id>/archive")
    @login_required
    @record_manager_required
    def archive_debt(debt_id):
        exists = get_db().execute("SELECT 1 FROM debts WHERE id = ?", (debt_id,)).fetchone()
        if exists is None:
            abort(404)
        set_archived_record("debts", debt_id, True, "Debt record")
        return redirect(url_for("debts_page"))

    @app.post("/debts/<int:debt_id>/restore")
    @login_required
    @record_manager_required
    def restore_debt(debt_id):
        exists = get_db().execute("SELECT 1 FROM debts WHERE id = ?", (debt_id,)).fetchone()
        if exists is None:
            abort(404)
        set_archived_record("debts", debt_id, False, "Debt record")
        return redirect(url_for("debts_page"))

    @app.route("/outside-funds", methods=("GET", "POST"))
    @login_required
    def outside_funds_page():
        db = get_db()
        show_archived = request.args.get("archived") == "1"
        manager = db.execute(
            "SELECT id, display_name FROM members WHERE is_approver = 1"
        ).fetchone()

        if request.method == "POST":
            if not g.member["is_approver"]:
                abort(403)
            amount_text = request.form.get("amount", "").strip()
            try:
                amount = int(amount_text)
            except ValueError:
                amount = 0
            received_on = parse_date(request.form.get("received_on"))
            source = request.form.get("source", "").strip()
            note = request.form.get("note", "").strip()
            errors = []
            if amount <= 0 or amount > 9_223_372_036_854_775_807:
                errors.append("Enter a whole RWF amount greater than zero.")
            if not received_on:
                errors.append("Enter a valid date.")
            if not source or len(source) > 120:
                errors.append("Enter a source of 120 characters or fewer.")
            if len(note) > 1000:
                errors.append("Notes must be 1,000 characters or fewer.")
            if errors:
                for error in errors:
                    flash(error, "error")
            else:
                with db:
                    db.execute(
                        """
                        INSERT INTO outside_funds
                            (amount, received_on, source, note, created_by, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            amount,
                            received_on,
                            source,
                            note,
                            g.member["id"],
                            datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        ),
                    )
                flash("Outside funds recorded separately from member savings.", "success")
                return redirect(url_for("outside_funds_page"))

        archived_filter = "IS NOT NULL" if show_archived else "IS NULL"
        funds = db.execute(
            f"""
            SELECT f.*, m.display_name AS manager_name
            FROM outside_funds f JOIN members m ON m.id = f.created_by
            WHERE f.deleted_at {archived_filter}
            ORDER BY f.received_on DESC, f.id DESC
            """
        ).fetchall()
        total = db.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM outside_funds WHERE deleted_at IS NULL"
        ).fetchone()[0]
        return render_template(
            "outside_funds.html",
            funds=funds,
            total=total,
            manager=manager,
            show_archived=show_archived,
            today=date.today(),
        )

    @app.route("/outside-funds/<int:fund_id>/edit", methods=("GET", "POST"))
    @login_required
    @approver_required
    def edit_outside_fund(fund_id):
        db = get_db()
        fund = db.execute(
            "SELECT * FROM outside_funds WHERE id = ? AND deleted_at IS NULL", (fund_id,)
        ).fetchone()
        if fund is None:
            abort(404)
        if request.method == "POST":
            amount_text = request.form.get("amount", "").strip()
            try:
                amount = int(amount_text)
            except ValueError:
                amount = 0
            received_on = parse_date(request.form.get("received_on"))
            source = request.form.get("source", "").strip()
            note = request.form.get("note", "").strip()
            errors = []
            if amount <= 0 or amount > 9_223_372_036_854_775_807:
                errors.append("Enter a whole RWF amount greater than zero.")
            if not received_on:
                errors.append("Enter a valid date.")
            if not source or len(source) > 120:
                errors.append("Enter a source of 120 characters or fewer.")
            if len(note) > 1000:
                errors.append("Notes must be 1,000 characters or fewer.")
            if errors:
                for error in errors:
                    flash(error, "error")
            else:
                with db:
                    db.execute(
                        """
                        UPDATE outside_funds
                        SET amount = ?, received_on = ?, source = ?, note = ?
                        WHERE id = ? AND deleted_at IS NULL
                        """,
                        (amount, received_on, source, note, fund_id),
                    )
                flash("Outside-fund entry updated.", "success")
                return redirect(url_for("outside_funds_page"))
        return render_template("edit_outside_fund.html", fund=fund)

    @app.post("/outside-funds/<int:fund_id>/archive")
    @login_required
    @approver_required
    def archive_outside_fund(fund_id):
        exists = get_db().execute(
            "SELECT 1 FROM outside_funds WHERE id = ?", (fund_id,)
        ).fetchone()
        if exists is None:
            abort(404)
        set_archived_record(
            "outside_funds",
            fund_id,
            True,
            "Outside-fund entry",
            required_role="is_approver",
        )
        return redirect(url_for("outside_funds_page"))

    @app.post("/outside-funds/<int:fund_id>/restore")
    @login_required
    @approver_required
    def restore_outside_fund(fund_id):
        exists = get_db().execute(
            "SELECT 1 FROM outside_funds WHERE id = ?", (fund_id,)
        ).fetchone()
        if exists is None:
            abort(404)
        set_archived_record(
            "outside_funds",
            fund_id,
            False,
            "Outside-fund entry",
            required_role="is_approver",
        )
        return redirect(url_for("outside_funds_page"))

    @app.post("/outside-funds/<int:fund_id>/delete")
    @login_required
    @approver_required
    def delete_archived_outside_fund(fund_id):
        db = get_db()
        exists = db.execute(
            "SELECT 1 FROM outside_funds WHERE id = ? AND deleted_at IS NOT NULL",
            (fund_id,),
        ).fetchone()
        if exists is None:
            abort(404)
        with db:
            result = db.execute(
                "DELETE FROM outside_funds WHERE id = ? AND deleted_at IS NOT NULL",
                (fund_id,),
            )
        if result.rowcount != 1:
            flash("This outside-fund entry could not be deleted.", "error")
        else:
            flash("Archived outside-fund entry permanently deleted.", "success")
        return redirect(url_for("outside_funds_page", archived=1))

    return app


app = create_app()


if __name__ == "__main__":
    app.run(
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "5000")),
        debug=False,
    )
