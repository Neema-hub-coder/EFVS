import hmac
import os
import re
import secrets
import sqlite3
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
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash


SCHEMA = """
CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    is_approver INTEGER NOT NULL DEFAULT 0 CHECK (is_approver IN (0, 1)),
    is_record_manager INTEGER NOT NULL DEFAULT 0 CHECK (is_record_manager IN (0, 1))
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
"""

USERNAME_PATTERN = re.compile(r"^[a-zA-Z0-9_.-]{3,30}$")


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
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    if test_config:
        app.config.update(test_config)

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

    def setup_complete():
        return get_db().execute("SELECT EXISTS(SELECT 1 FROM members)").fetchone()[0]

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
        if request.endpoint in {"setup", "login"}:
            return
        member_id = session.get("member_id")
        g.member = (
            get_db().execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
            if member_id
            else None
        )

    @app.context_processor
    def inject_template_values():
        return {
            "current_member": getattr(g, "member", None),
            "can_manage_records": bool(
                getattr(g, "member", None)
                and g.member["is_record_manager"]
            ),
            "csrf_token": session.get("csrf_token", ""),
        }

    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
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

    def set_archived_record(table, record_id, archived, label):
        if not g.member["is_record_manager"]:
            abort(403)
        archived_at = datetime.now(timezone.utc).isoformat(timespec="seconds") if archived else None
        archived_by = g.member["id"] if archived else None
        expected_state = "IS NULL" if archived else "IS NOT NULL"
        with get_db() as db:
            result = db.execute(
                f"""
                UPDATE {table}
                SET deleted_at = ?, deleted_by = ?
                WHERE id = ? AND deleted_at {expected_state}
                """,
                (archived_at, archived_by, record_id),
            )
        if result.rowcount:
            flash(f"{label} {'archived' if archived else 'restored'}.", "success")
        else:
            flash(f"{label} was already {'archived' if archived else 'restored'}.", "error")

    def parse_date(value):
        try:
            return date.fromisoformat(value).isoformat()
        except (TypeError, ValueError):
            return None

    @app.template_filter("rwf")
    def format_rwf(value):
        return f"{value:,.0f} RWF"

    @app.route("/")
    def index():
        if not setup_complete():
            return redirect(url_for("setup"))
        if not g.member:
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
            savings=savings,
            activities=activities,
        )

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
                    flash("Your cooperative is ready. Sign in to continue.", "success")
                    return redirect(url_for("login"))
            for error in errors:
                flash(error, "error")
        return render_template("setup.html")

    @app.route("/login", methods=("GET", "POST"))
    def login():
        if g.get("member"):
            return redirect(url_for("index"))
        if request.method == "POST":
            username = request.form.get("username", "").strip().lower()
            password = request.form.get("password", "")
            member = get_db().execute(
                "SELECT * FROM members WHERE username = ?", (username,)
            ).fetchone()
            if member and check_password_hash(member["password_hash"], password):
                session.clear()
                session["member_id"] = member["id"]
                session["csrf_token"] = secrets.token_urlsafe(32)
                return redirect(url_for("index"))
            flash("Username or password is incorrect.", "error")
        return render_template("login.html")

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
    @record_manager_required
    def edit_saving(saving_id):
        db = get_db()
        entry = db.execute(
            "SELECT * FROM savings WHERE id = ? AND deleted_at IS NULL", (saving_id,)
        ).fetchone()
        if entry is None:
            abort(404)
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
                        UPDATE savings
                        SET amount = ?, paid_on = ?, note = ?, status = 'PENDING',
                            decision_by = NULL, decision_at = NULL, decision_note = ''
                        WHERE id = ? AND deleted_at IS NULL
                        """,
                        (amount, paid_on, note, saving_id),
                    )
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
                WHERE id = ? AND status = 'PENDING'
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
    @record_manager_required
    def archive_saving(saving_id):
        exists = get_db().execute(
            "SELECT 1 FROM savings WHERE id = ?", (saving_id,)
        ).fetchone()
        if exists is None:
            abort(404)
        set_archived_record("savings", saving_id, True, "Savings payment")
        return redirect(url_for("savings_page"))

    @app.post("/savings/<int:saving_id>/restore")
    @login_required
    @record_manager_required
    def restore_saving(saving_id):
        exists = get_db().execute(
            "SELECT 1 FROM savings WHERE id = ?", (saving_id,)
        ).fetchone()
        if exists is None:
            abort(404)
        set_archived_record("savings", saving_id, False, "Savings payment")
        return redirect(url_for("savings_page"))

    @app.route("/activities", methods=("GET", "POST"))
    @login_required
    def activities_page():
        db = get_db()
        show_archived = request.args.get("archived") == "1"
        members = db.execute("SELECT id, display_name FROM members ORDER BY id").fetchall()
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
    @record_manager_required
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
    @record_manager_required
    def archive_outside_fund(fund_id):
        exists = get_db().execute(
            "SELECT 1 FROM outside_funds WHERE id = ?", (fund_id,)
        ).fetchone()
        if exists is None:
            abort(404)
        set_archived_record("outside_funds", fund_id, True, "Outside-fund entry")
        return redirect(url_for("outside_funds_page"))

    @app.post("/outside-funds/<int:fund_id>/restore")
    @login_required
    @record_manager_required
    def restore_outside_fund(fund_id):
        exists = get_db().execute(
            "SELECT 1 FROM outside_funds WHERE id = ?", (fund_id,)
        ).fetchone()
        if exists is None:
            abort(404)
        set_archived_record("outside_funds", fund_id, False, "Outside-fund entry")
        return redirect(url_for("outside_funds_page"))

    return app


app = create_app()


if __name__ == "__main__":
    app.run(
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "5000")),
        debug=False,
    )
