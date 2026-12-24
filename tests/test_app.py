import tempfile
import sqlite3
import unittest
from pathlib import Path

from app import create_app


class CooperativeAppTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.app = create_app(
            {
                "TESTING": True,
                "DATABASE": str(Path(self.temporary_directory.name) / "test.sqlite3"),
                "SECRET_KEY": "test-key",
            }
        )
        self.client = self.app.test_client()
        self._setup_members()
        self.member_ids = self._member_ids()

    def tearDown(self):
        self.temporary_directory.cleanup()

    def _csrf(self):
        response = self.client.get("/login")
        with self.client.session_transaction() as browser_session:
            return browser_session["csrf_token"]

    def _setup_members(self):
        response = self.client.get("/setup")
        with self.client.session_transaction() as browser_session:
            token = browser_session["csrf_token"]
        response = self.client.post(
            "/setup",
            data={
                "csrf_token": token,
                "display_name": ["UFITINEMA Fidelia", "IGIRANEZA Vainqueur", "NIYOMUGABO Elisa"],
                "username": ["fidelia", "vainqueur", "elisa"],
                "password": ["long-password-one", "long-password-two", "long-password-three"],
                "approver": "1",
            },
        )
        self.assertEqual(response.status_code, 302)

    def _member_ids(self):
        with self.app.app_context():
            from flask import current_app
            import sqlite3

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                rows = connection.execute(
                    "SELECT id, username FROM members ORDER BY id"
                ).fetchall()
            finally:
                connection.close()
        return {username: member_id for member_id, username in rows}

    def _login(self, username, password):
        with self.client.session_transaction() as browser_session:
            is_signed_in = "member_id" in browser_session
        if is_signed_in:
            self.client.post(
                "/logout",
                data={"csrf_token": self._csrf()},
            )
        token = self._csrf()
        response = self.client.post(
            "/login",
            data={"csrf_token": token, "username": username, "password": password},
            follow_redirects=True,
        )
        if b"Continue to your workspace" in response.data:
            with self.client.session_transaction() as browser_session:
                token = browser_session["csrf_token"]
            response = self.client.post(
                "/welcome/continue",
                data={"csrf_token": token},
                follow_redirects=True,
            )
        return response

    def _record_savings(self, amount="50000"):
        self._login("elisa", "long-password-three")
        token = self._csrf()
        return self.client.post(
            "/savings",
            data={
                "csrf_token": token,
                "amount": amount,
                "paid_on": "2026-12-01",
                "note": "Monthly contribution",
            },
            follow_redirects=True,
        )

    def test_setup_creates_three_accounts_and_requires_authentication(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.member_ids), 3)
        self.assertEqual(self._login("fidelia", "long-password-one").status_code, 200)
        dashboard = self.client.get("/")
        self.assertIn(b"EFVS", dashboard.data)
        self.assertIn(b"LIMITED COMPANY", dashboard.data)
        self.assertIn(b'<img class="brand-mark"', dashboard.data)
        self.assertNotIn(b'<span class="brand-mark">E</span>', dashboard.data)
        self.assertIn(b"Approved savings total", dashboard.data)
        self.assertIn(b"Total funds on account", dashboard.data)
        self.client.post("/logout", data={"csrf_token": self._csrf()})
        self.assertIn(b'href="/register"', self.client.get("/login").data)
        self.assertNotIn(b"APPROVER", dashboard.data)
        self.assertNotIn(b"RECORD MANAGER", dashboard.data)
        nav_order = [
            dashboard.data.index(b'href="/members">Members'),
            dashboard.data.index(b'href="/">Overview'),
            dashboard.data.index(b'href="/savings">Savings'),
            dashboard.data.index(b'href="/outside-funds">Outside funds'),
            dashboard.data.index(b'href="/debts">Debts'),
            dashboard.data.index(b'href="/activities">Activities'),
        ]
        self.assertEqual(nav_order, sorted(nav_order))
        self.assertIn(b'data-history-back', dashboard.data)

    def test_login_requires_continue_from_welcome_before_workspace_access(self):
        response = self.client.post(
            "/login",
            data={
                "csrf_token": self._csrf(),
                "username": "fidelia",
                "password": "long-password-one",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/welcome")

        response = self.client.get("/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/welcome")
        welcome = self.client.get("/welcome")
        self.assertIn(b"Welcome, UFITINEMA Fidelia!", welcome.data)
        self.assertIn(b"Continue to your workspace", welcome.data)
        self.assertIn(b"welcome-team.svg", welcome.data)
        self.assertNotIn(b'href="/members">Members', welcome.data)

        with self.client.session_transaction() as browser_session:
            token = browser_session["csrf_token"]
        response = self.client.post(
            "/welcome/continue",
            data={"csrf_token": token},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Total funds on account", response.data)

        with self.client.session_transaction() as browser_session:
            browser_session.pop("welcome_seen", None)
        response = self.client.get("/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/welcome")

    def test_debt_ledger_records_both_directions_and_repayments(self):
        self._login("elisa", "long-password-three")
        self.assertEqual(self.client.get("/debts").status_code, 200)
        self.assertEqual(self.client.get("/debts/add").status_code, 403)
        self.assertEqual(
            self.client.post(
                "/debts/add",
                data={"csrf_token": self._csrf()},
            ).status_code,
            403,
        )

        self._login("fidelia", "long-password-one")
        response = self.client.post(
            "/debts/add",
            data={
                "csrf_token": self._csrf(),
                "direction": "LENT",
                "person_name": "Aline Borrower",
                "received_on": "2026-12-01",
                "amount": "100000",
                "repay_by": "2027-01-15",
                "note": "Business startup loan",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Debt recorded", response.data)
        self.assertIn(b"Aline Borrower", response.data)
        self.assertIn(b"100,000 RWF", response.data)
        with self.app.app_context():
            from flask import current_app
            import sqlite3

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                debt_id = connection.execute(
                    "SELECT id FROM debts WHERE person_name = 'Aline Borrower'"
                ).fetchone()[0]
            finally:
                connection.close()

        edit_form = self.client.get(f"/debts/{debt_id}/edit")
        self.assertEqual(edit_form.status_code, 200)
        self.assertIn(b"Aline Borrower", edit_form.data)
        self.assertIn(b'value="100000"', edit_form.data)

        self._login("elisa", "long-password-three")
        self.assertEqual(
            self.client.post(
                f"/debts/{debt_id}/repayments",
                data={
                    "csrf_token": self._csrf(),
                    "amount": "10000",
                    "paid_on": "2026-12-10",
                },
            ).status_code,
            403,
        )
        self._login("fidelia", "long-password-one")
        response = self.client.post(
            f"/debts/{debt_id}/repayments",
            data={
                "csrf_token": self._csrf(),
                "amount": "30000",
                "paid_on": "2026-12-10",
            },
            follow_redirects=True,
        )
        self.assertIn(b"30,000 RWF", response.data)
        self.assertIn(b"70,000 RWF", response.data)

        response = self.client.post(
            f"/debts/{debt_id}/repayments",
            data={
                "csrf_token": self._csrf(),
                "amount": "70001",
                "paid_on": "2026-12-11",
            },
            follow_redirects=True,
        )
        self.assertIn(b"cannot be greater than the outstanding balance", response.data)
        self.assertIn(b"70,000 RWF", response.data)

        response = self.client.post(
            f"/debts/{debt_id}/repayments",
            data={
                "csrf_token": self._csrf(),
                "amount": "70000",
                "paid_on": "2026-12-20",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Repaid", response.data)
        self.assertIn(b"0 RWF", response.data)

        response = self.client.post(
            "/debts/add",
            data={
                "csrf_token": self._csrf(),
                "direction": "BORROWED",
                "person_name": "Lender Name",
                "received_on": "2026-12-05",
                "amount": "50000",
                "repay_by": "2027-02-01",
                "note": "",
            },
            follow_redirects=True,
        )
        self.assertIn(b"EFVS borrowed money", response.data)
        self.assertIn(b"Lender Name", response.data)
        self.assertIn(b"50,000 RWF", response.data)
        self.assertIn(b"EFVS owes", response.data)

    def test_debt_dates_and_amounts_are_validated(self):
        self._login("fidelia", "long-password-one")
        response = self.client.post(
            "/debts/add",
            data={
                "csrf_token": self._csrf(),
                "direction": "LENT",
                "person_name": "Borrower",
                "received_on": "2026-12-10",
                "amount": "5000",
                "repay_by": "2026-12-09",
                "note": "",
            },
            follow_redirects=True,
        )
        self.assertIn(b"cannot be before the funds-received date", response.data)
        with self.app.app_context():
            from flask import current_app
            import sqlite3

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                debt_count = connection.execute("SELECT COUNT(*) FROM debts").fetchone()[0]
            finally:
                connection.close()
        self.assertEqual(debt_count, 0)

    def test_login_form_has_accessible_password_visibility_control(self):
        response = self.client.get("/login")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="password" type="password"', response.data)
        self.assertIn(b'data-password-toggle', response.data)
        self.assertIn(b'aria-label="Show password"', response.data)

    def test_new_member_registration_requires_fidelia_approval_before_login(self):
        registration_form = self.client.get("/register")
        self.assertEqual(registration_form.status_code, 200)
        response = self.client.post(
            "/register",
            data={
                "csrf_token": self._csrf(),
                "display_name": "Aline Newmember",
                "username": "aline-new",
                "phone": "0788123456",
                "email": "aline@example.test",
                "location": "Kigali",
                "password": "aline-password",
                "password_confirmation": "aline-password",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Registration submitted. Fidelia must approve your account", response.data)
        self.assertIn(b"Your account is waiting for Fidelia", response.data)
        self.assertIn(b"Continue to sign in", response.data)
        self.assertNotIn(b'href="/members">Members', response.data)
        with self.client.session_transaction() as browser_session:
            token = browser_session["csrf_token"]
        response = self.client.post(
            "/welcome/continue",
            data={"csrf_token": token},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Sign in", response.data)

        with self.app.app_context():
            from flask import current_app
            import sqlite3

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                pending = connection.execute(
                    """
                    SELECT id, is_active, registration_status, is_approver,
                        is_record_manager
                    FROM members WHERE username = 'aline-new'
                    """
                ).fetchone()
            finally:
                connection.close()
        member_id, is_active, registration_status, is_approver, is_record_manager = pending
        self.assertEqual((is_active, registration_status, is_approver, is_record_manager),
                         (0, "PENDING", 0, 0))

        response = self.client.post(
            "/login",
            data={
                "csrf_token": self._csrf(),
                "username": "aline-new",
                "password": "aline-password",
            },
            follow_redirects=True,
        )
        self.assertIn(b"awaiting Fidelia&#39;s approval", response.data)

        self._login("elisa", "long-password-three")
        member_directory = self.client.get("/members")
        self.assertNotIn(b"Aline Newmember", member_directory.data)
        self.assertEqual(
            self.client.post(
                f"/members/{member_id}/approve-registration",
                data={"csrf_token": self._csrf()},
            ).status_code,
            403,
        )

        self._login("fidelia", "long-password-one")
        manager_directory = self.client.get("/members")
        self.assertIn(b"Aline Newmember", manager_directory.data)
        self.assertIn(b"Approve registration", manager_directory.data)
        response = self.client.post(
            f"/members/{member_id}/approve-registration",
            data={"csrf_token": self._csrf()},
            follow_redirects=True,
        )
        self.assertIn(b"New member registration approved", response.data)
        self.assertIn(b"Aline Newmember", response.data)
        self._login("aline-new", "aline-password")
        self.assertIn(b"Aline Newmember", self.client.get("/members").data)

    def test_registration_rejects_mismatched_passwords_and_duplicate_usernames(self):
        for username, password_confirmation, expected_message in (
            ("newperson", "different-password", b"Passwords do not match"),
            ("fidelia", "long-password-one", b"already in use"),
        ):
            response = self.client.post(
                "/register",
                data={
                    "csrf_token": self._csrf(),
                    "display_name": "New Person",
                    "username": username,
                    "phone": "",
                    "email": "",
                    "location": "",
                    "password": "long-password-one",
                    "password_confirmation": password_confirmation,
                },
                follow_redirects=True,
            )
            self.assertIn(expected_message, response.data)

    def test_existing_database_migrates_profiles_without_changing_roles(self):
        legacy_path = Path(self.temporary_directory.name) / "legacy.sqlite3"
        connection = sqlite3.connect(legacy_path)
        try:
            connection.execute(
                """
                CREATE TABLE members (
                    id INTEGER PRIMARY KEY,
                    username TEXT NOT NULL UNIQUE,
                    display_name TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    is_approver INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            connection.executemany(
                """
                INSERT INTO members (username, display_name, password_hash, is_approver)
                VALUES (?, ?, 'legacy-hash', ?)
                """,
                [
                    ("fidelia", "UFITINEMA Fidelia", 0),
                    ("vainqueur", "IGIRANEZA Vainqueur", 1),
                    ("elisa", "NIYUGABO Elisa", 0),
                ],
            )
            connection.commit()
        finally:
            connection.close()

        create_app({"TESTING": True, "DATABASE": str(legacy_path), "SECRET_KEY": "test-key"})
        connection = sqlite3.connect(legacy_path)
        try:
            rows = connection.execute(
                """
                SELECT username, is_approver, is_record_manager, phone, email,
                    location, position, is_active, registration_status
                FROM members ORDER BY id
                """
            ).fetchall()
        finally:
            connection.close()
        self.assertEqual(rows[0], ("fidelia", 0, 1, "", "", "", "Records manager", 1, "APPROVED"))
        self.assertEqual(rows[1], ("vainqueur", 1, 0, "", "", "", "Savings approver", 1, "APPROVED"))

    def test_all_members_can_view_directory_but_only_fidelia_can_add_members(self):
        self._login("elisa", "long-password-three")
        directory = self.client.get("/members")
        self.assertIn(b"UFITINEMA Fidelia", directory.data)
        self.assertIn(b"IGIRANEZA Vainqueur", directory.data)
        self.assertIn(b"NIYOMUGABO Elisa", directory.data)
        self.assertNotIn(b"@fidelia", directory.data)
        self.assertNotIn(b"@vainqueur", directory.data)
        self.assertNotIn(b"@elisa", directory.data)
        self.assertNotIn(b"Savings approver", directory.data)
        self.assertNotIn(b"Records manager", directory.data)
        self.assertNotIn(b"Add member", directory.data)
        self.assertEqual(self.client.get("/members/1/edit").status_code, 403)
        self.assertNotIn(b"long-password-one", directory.data)
        response = self.client.post(
            "/members/add",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(response.status_code, 403)

        self._login("vainqueur", "long-password-two")
        response = self.client.post(
            "/members/add",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(response.status_code, 403)

        self._login("fidelia", "long-password-one")
        self.assertIn(b"Add member", self.client.get("/members").data)
        add_form = self.client.get("/members/add")
        self.assertIn(b'name="username"', add_form.data)
        self.assertIn(b'name="password"', add_form.data)
        response = self.client.post(
            "/members/add",
            data={
                "csrf_token": self._csrf(),
                "display_name": "New Treasurer",
                "username": "newtreasurer",
                "phone": "+250 788 123 456",
                "email": "treasurer@example.test",
                "location": "Kigali",
                "position": "Treasurer",
                "is_active": "1",
                "password": "new-member-password",
            },
            follow_redirects=True,
        )
        self.assertIn(b"New member added", response.data)
        self.assertIn(b"treasurer@example.test", response.data)
        self.assertIn(b"Treasurer", response.data)
        self.assertIn(b"Active", response.data)

    def test_fidelia_can_edit_profile_and_inactive_member_cannot_sign_in(self):
        self._login("fidelia", "long-password-one")
        self.client.post(
            "/members/add",
            data={
                "csrf_token": self._csrf(),
                "display_name": "New Treasurer",
                "username": "newtreasurer",
                "phone": "",
                "email": "",
                "location": "",
                "position": "Treasurer",
                "is_active": "1",
                "password": "new-member-password",
            },
        )
        with self.app.app_context():
            from flask import current_app
            import sqlite3

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                member_record = connection.execute(
                    "SELECT id, username, password_hash FROM members WHERE username = 'newtreasurer'"
                ).fetchone()
                new_member_id = member_record[0]
                original_credentials = member_record[1:]
            finally:
                connection.close()

        self._login("fidelia", "long-password-one")
        edit_form = self.client.get(f"/members/{new_member_id}/edit")
        self.assertEqual(edit_form.status_code, 200)
        self.assertNotIn(b'name="username"', edit_form.data)
        self.assertNotIn(b'name="password"', edit_form.data)
        self._login("newtreasurer", "new-member-password")
        self.assertIn(b"New Treasurer", self.client.get("/members").data)
        self._login("fidelia", "long-password-one")
        response = self.client.post(
            f"/members/{new_member_id}/edit",
            data={
                "csrf_token": self._csrf(),
                "display_name": "Inactive Treasurer",
                "phone": "0788123456",
                "email": "inactive@example.test",
                "location": "Huye",
                "position": "Treasurer",
                "is_active": "0",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Inactive Treasurer", response.data)
        self.assertIn(b"Inactive", response.data)
        with self.app.app_context():
            from flask import current_app
            import sqlite3

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                updated_credentials = connection.execute(
                    "SELECT username, password_hash FROM members WHERE id = ?",
                    (new_member_id,),
                ).fetchone()
            finally:
                connection.close()
        self.assertEqual(updated_credentials, original_credentials)

        response = self._login("newtreasurer", "new-member-password")
        self.assertIn(b"This account is inactive", response.data)

    def test_only_fidelia_account_has_record_management_controls(self):
        self._record_savings()
        self._login("elisa", "long-password-three")
        self.assertNotIn(b'href="/savings/1/edit"', self.client.get("/savings").data)
        self._login("vainqueur", "long-password-two")
        self.assertNotIn(b'href="/savings/1/edit"', self.client.get("/savings").data)
        self._login("fidelia", "long-password-one")
        self.assertIn(b'href="/savings/1/edit"', self.client.get("/savings").data)
        with self.app.app_context():
            from flask import current_app
            import sqlite3

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                manager = connection.execute(
                    "SELECT is_record_manager FROM members WHERE username = 'fidelia'"
                ).fetchone()[0]
                other_roles = connection.execute(
                    "SELECT SUM(is_record_manager) FROM members WHERE username != 'fidelia'"
                ).fetchone()[0]
            finally:
                connection.close()
        self.assertEqual(manager, 1)
        self.assertEqual(other_roles, 0)

    def test_only_designated_approver_can_review_another_members_entry(self):
        self._record_savings()
        self._login("fidelia", "long-password-one")
        token = self._csrf()
        response = self.client.post(
            "/savings/1/decision",
            data={"csrf_token": token, "decision": "APPROVED"},
        )
        self.assertEqual(response.status_code, 403)

        self._login("vainqueur", "long-password-two")
        response = self.client.post(
            "/savings/1/decision",
            data={"csrf_token": self._csrf(), "decision": "APPROVED"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Approved", response.data)

    def test_designated_approver_can_approve_own_savings(self):
        self._login("vainqueur", "long-password-two")
        self.client.post(
            "/savings",
            data={
                "csrf_token": self._csrf(),
                "amount": "25000",
                "paid_on": "2026-12-02",
                "note": "",
            },
        )
        self.assertIn(b"Approve", self.client.get("/savings").data)
        response = self.client.post(
            "/savings/1/decision",
            data={"csrf_token": self._csrf(), "decision": "APPROVED"},
        )
        self.assertEqual(response.status_code, 302)

        with self.app.app_context():
            from flask import current_app
            import sqlite3

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                status, reviewer_id = connection.execute(
                    "SELECT status, decision_by FROM savings WHERE id = 1"
                ).fetchone()
            finally:
                connection.close()
        self.assertEqual(status, "APPROVED")
        self.assertEqual(reviewer_id, self.member_ids["vainqueur"])

    def test_only_approver_can_review_any_entry_including_their_own(self):
        self._login("fidelia", "long-password-one")
        self.client.post(
            "/savings",
            data={
                "csrf_token": self._csrf(),
                "amount": "25000",
                "paid_on": "2026-12-02",
                "note": "",
            },
        )

        self._login("elisa", "long-password-three")
        self.assertNotIn(b"Approve", self.client.get("/savings").data)
        response = self.client.post(
            "/savings/1/decision",
            data={"csrf_token": self._csrf(), "decision": "APPROVED"},
        )
        self.assertEqual(response.status_code, 403)

    def test_only_approved_savings_count_toward_total(self):
        self._record_savings()
        self._login("vainqueur", "long-password-two")
        response = self.client.get("/")
        self.assertIn(b"0 RWF", response.data)
        self.client.post(
            "/savings/1/decision",
            data={"csrf_token": self._csrf(), "decision": "APPROVED"},
        )
        response = self.client.get("/")
        self.assertIn(b"50,000 RWF", response.data)

    def test_rejection_requires_a_reason_and_records_it(self):
        self._record_savings()
        self._login("vainqueur", "long-password-two")
        response = self.client.post(
            "/savings/1/decision",
            data={"csrf_token": self._csrf(), "decision": "REJECTED"},
            follow_redirects=True,
        )
        self.assertIn(b"Add a reason", response.data)
        response = self.client.post(
            "/savings/1/decision",
            data={
                "csrf_token": self._csrf(),
                "decision": "REJECTED",
                "decision_note": "Payment not yet confirmed",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Payment not yet confirmed", response.data)

    def test_activity_log_records_description_participants_and_notes(self):
        self._login("fidelia", "long-password-one")
        response = self.client.post(
            "/activities",
            data={
                "csrf_token": self._csrf(),
                "activity_on": "2026-12-03",
                "description": "Reviewed business ideas",
                "participants": [str(self.member_ids["fidelia"]), str(self.member_ids["elisa"])],
                "notes": "Research local demand next.",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Reviewed business ideas", response.data)
        self.assertIn(b"UFITINEMA Fidelia, NIYOMUGABO Elisa", response.data)
        self.assertIn(b"Research local demand next.", response.data)

    def test_only_fidelia_can_add_activities_and_every_member_can_view_them(self):
        activity_data = {
            "activity_on": "2026-12-03",
            "description": "Cooperative planning",
            "participants": [str(self.member_ids["fidelia"])],
            "notes": "",
        }
        self._login("elisa", "long-password-three")
        self.assertNotIn(b"Record an activity", self.client.get("/activities").data)
        response = self.client.post(
            "/activities",
            data={"csrf_token": self._csrf(), **activity_data},
        )
        self.assertEqual(response.status_code, 403)

        self._login("fidelia", "long-password-one")
        self.assertIn(b"Record an activity", self.client.get("/activities").data)
        response = self.client.post(
            "/activities",
            data={"csrf_token": self._csrf(), **activity_data},
            follow_redirects=True,
        )
        self.assertIn(b"Cooperative planning", response.data)

        self._login("vainqueur", "long-password-two")
        self.assertIn(b"Cooperative planning", self.client.get("/activities").data)
        self.assertNotIn(b"Record an activity", self.client.get("/activities").data)

    def test_only_fidelia_can_archive_and_restore_payment(self):
        self._record_savings()
        self._login("vainqueur", "long-password-two")
        self.client.post(
            "/savings/1/decision",
            data={"csrf_token": self._csrf(), "decision": "APPROVED"},
        )

        self._login("elisa", "long-password-three")
        response = self.client.post(
            "/savings/1/archive",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(response.status_code, 403)

        self._login("fidelia", "long-password-one")
        self.assertEqual(self.client.get("/savings/1/edit").status_code, 200)
        response = self.client.post(
            "/savings/1/archive",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(response.status_code, 302)
        self.assertNotIn(b"Monthly contribution", self.client.get("/savings").data)
        self.assertIn(b"Monthly contribution", self.client.get("/savings?archived=1").data)
        self._login("vainqueur", "long-password-two")
        self.assertIn(b"0 RWF", self.client.get("/").data)

        self._login("fidelia", "long-password-one")
        response = self.client.post(
            "/savings/1/restore",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(response.status_code, 302)
        self._login("vainqueur", "long-password-two")
        self.assertIn(b"50,000 RWF", self.client.get("/").data)

    def test_only_fidelia_can_archive_payments_not_approver_or_owner(self):
        self._record_savings()
        self._login("elisa", "long-password-three")
        response = self.client.post(
            "/savings/1/archive",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(response.status_code, 403)

    def test_only_fidelia_can_edit_payment_and_edited_approval_is_reset(self):
        self._record_savings()
        self._login("vainqueur", "long-password-two")
        self.client.post(
            "/savings/1/decision",
            data={"csrf_token": self._csrf(), "decision": "APPROVED"},
        )

        self._login("elisa", "long-password-three")
        response = self.client.post(
            "/savings/1/edit",
            data={
                "csrf_token": self._csrf(),
                "amount": "60000",
                "paid_on": "2026-12-05",
                "note": "Edited by another member",
            },
        )
        self.assertEqual(response.status_code, 403)

        self._login("fidelia", "long-password-one")
        response = self.client.post(
            "/savings/1/edit",
            data={
                "csrf_token": self._csrf(),
                "amount": "60000",
                "paid_on": "2026-12-05",
                "note": "Corrected receipt",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Payment updated", response.data)
        self.assertIn(b"Pending", response.data)
        self.assertIn(b"60,000 RWF", response.data)
        self._login("vainqueur", "long-password-two")
        response = self.client.post(
            "/savings/1/decision",
            data={"csrf_token": self._csrf(), "decision": "APPROVED"},
            follow_redirects=True,
        )
        self.assertIn(b"Approved", response.data)

        self._login("vainqueur", "long-password-two")
        response = self.client.post(
            "/savings/1/archive",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(response.status_code, 403)

    def test_fidelia_can_archive_multiple_payments_one_by_one(self):
        self._record_savings("50000")
        self._login("fidelia", "long-password-one")
        self.client.post(
            "/savings",
            data={
                "csrf_token": self._csrf(),
                "amount": "25000",
                "paid_on": "2026-12-02",
                "note": "Second member payment",
            },
        )

        self._login("fidelia", "long-password-one")
        response = self.client.post(
            "/savings/1/archive",
            data={"csrf_token": self._csrf()},
            follow_redirects=True,
        )
        self.assertIn(b"25,000 RWF", response.data)
        self.assertNotIn(b"50,000 RWF", response.data)
        response = self.client.post(
            "/savings/2/archive",
            data={"csrf_token": self._csrf()},
            follow_redirects=True,
        )
        self.assertIn(b"Your savings ledger is empty", response.data)
        self.assertIn(b"Monthly contribution", self.client.get("/savings?archived=1").data)
        self.assertIn(b"Second member payment", self.client.get("/savings?archived=1").data)

    def test_only_fidelia_can_archive_and_restore_activities(self):
        self._login("fidelia", "long-password-one")
        self.client.post(
            "/activities",
            data={
                "csrf_token": self._csrf(),
                "activity_on": "2026-12-03",
                "description": "Planning meeting",
                "participants": [str(self.member_ids["elisa"])],
                "notes": "",
            },
        )
        self._login("vainqueur", "long-password-two")
        response = self.client.post(
            "/activities/1/archive",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(response.status_code, 403)

        self._login("fidelia", "long-password-one")
        response = self.client.post(
            "/activities/1/archive",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(response.status_code, 302)
        self.assertNotIn(b"Planning meeting", self.client.get("/activities").data)
        self.assertIn(b"Planning meeting", self.client.get("/activities?archived=1").data)
        response = self.client.post(
            "/activities/1/restore",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(b"Planning meeting", self.client.get("/activities").data)

    def test_only_fidelia_can_edit_activity(self):
        self._login("fidelia", "long-password-one")
        self.client.post(
            "/activities",
            data={
                "csrf_token": self._csrf(),
                "activity_on": "2026-12-03",
                "description": "Planning meeting",
                "participants": [str(self.member_ids["elisa"])],
                "notes": "",
            },
        )
        self._login("vainqueur", "long-password-two")
        response = self.client.post(
            "/activities/1/edit",
            data={
                "csrf_token": self._csrf(),
                "activity_on": "2026-12-04",
                "description": "Approver edited this",
                "participants": [str(self.member_ids["vainqueur"])],
                "notes": "",
            },
        )
        self.assertEqual(response.status_code, 403)

        self._login("fidelia", "long-password-one")
        self.assertEqual(self.client.get("/activities/1/edit").status_code, 200)
        response = self.client.post(
            "/activities/1/edit",
            data={
                "csrf_token": self._csrf(),
                "activity_on": "2026-12-04",
                "description": "Updated planning meeting",
                "participants": [
                    str(self.member_ids["fidelia"]),
                    str(self.member_ids["elisa"]),
                ],
                "notes": "Bring budget proposal.",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Updated planning meeting", response.data)
        self.assertIn(b"Bring budget proposal.", response.data)

    def test_outside_funds_are_separate_and_managed_by_savings_approver(self):
        self._login("elisa", "long-password-three")
        response = self.client.post(
            "/outside-funds",
            data={
                "csrf_token": self._csrf(),
                "amount": "100000",
                "received_on": "2026-12-04",
                "source": "Community supporter",
                "note": "Business startup support",
            },
        )
        self.assertEqual(response.status_code, 403)

        self._login("vainqueur", "long-password-two")
        response = self.client.post(
            "/outside-funds",
            data={
                "csrf_token": self._csrf(),
                "amount": "100000",
                "received_on": "2026-12-04",
                "source": "Community supporter",
                "note": "Business startup support",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Outside funds recorded separately", response.data)
        self.assertIn(b"IGIRANEZA Vainqueur", response.data)
        self.assertIn(b"100,000 RWF", response.data)
        self.assertIn(b"0 RWF", self.client.get("/").data)
        self.assertIn(b"100,000 RWF", self.client.get("/").data)

        self._login("vainqueur", "long-password-two")
        response = self.client.post(
            "/outside-funds/1/archive",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(response.status_code, 403)

        self._login("fidelia", "long-password-one")
        self.client.post(
            "/outside-funds/1/archive",
            data={"csrf_token": self._csrf()},
        )
        self.assertIn(b"0 RWF", self.client.get("/outside-funds").data)
        self.client.post(
            "/outside-funds/1/restore",
            data={"csrf_token": self._csrf()},
        )
        self.assertIn(b"100,000 RWF", self.client.get("/outside-funds").data)

    def test_dashboard_total_adds_approved_savings_and_outside_funds(self):
        self._record_savings("35000")

        self._login("vainqueur", "long-password-two")
        self.client.post(
            "/savings/1/decision",
            data={
                "csrf_token": self._csrf(),
                "decision": "APPROVED",
                "decision_note": "",
            },
        )
        self.client.post(
            "/outside-funds",
            data={
                "csrf_token": self._csrf(),
                "amount": "12000",
                "received_on": "2026-12-04",
                "source": "Community supporter",
                "note": "",
            },
        )

        dashboard = self.client.get("/")
        self.assertIn(b"35,000 RWF", dashboard.data)
        self.assertIn(b"12,000 RWF", dashboard.data)
        self.assertIn(b"47,000 RWF", dashboard.data)

    def test_only_fidelia_can_edit_outside_funds(self):
        self._login("vainqueur", "long-password-two")
        self.client.post(
            "/outside-funds",
            data={
                "csrf_token": self._csrf(),
                "amount": "100000",
                "received_on": "2026-12-04",
                "source": "Community supporter",
                "note": "Startup support",
            },
        )
        response = self.client.post(
            "/outside-funds/1/edit",
            data={
                "csrf_token": self._csrf(),
                "amount": "120000",
                "received_on": "2026-12-05",
                "source": "Updated source",
                "note": "Updated note",
            },
        )
        self.assertEqual(response.status_code, 403)

        self._login("fidelia", "long-password-one")
        self.assertEqual(self.client.get("/outside-funds/1/edit").status_code, 200)
        response = self.client.post(
            "/outside-funds/1/edit",
            data={
                "csrf_token": self._csrf(),
                "amount": "120000",
                "received_on": "2026-12-05",
                "source": "Updated source",
                "note": "Updated note",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Updated source", response.data)
        self.assertIn(b"120,000 RWF", response.data)

    def test_posts_without_csrf_token_are_rejected(self):
        response = self.client.post(
            "/login", data={"username": "fidelia", "password": "long-password-one"}
        )
        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
