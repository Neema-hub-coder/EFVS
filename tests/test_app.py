import io
import tempfile
import sqlite3
import unittest
from datetime import date
from pathlib import Path

from app import create_app
from werkzeug.security import generate_password_hash


class CooperativeAppTests(unittest.TestCase):
    dashboard_password = "company-test-entrance-password"

    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.app = create_app(
            {
                "TESTING": True,
                "DATABASE": str(Path(self.temporary_directory.name) / "test.sqlite3"),
                "TREND_UPLOAD_FOLDER": str(Path(self.temporary_directory.name) / "trends"),
                "SECRET_KEY": "test-key",
            }
        )
        self.client = self.app.test_client()
        self._setup_members()
        self.member_ids = self._member_ids()
        connection = sqlite3.connect(self.app.config["DATABASE"])
        try:
            connection.execute(
                """
                INSERT INTO dashboard_access (id, password_hash, version)
                VALUES (1, ?, 1)
                """,
                (generate_password_hash(self.dashboard_password),),
            )
            connection.commit()
        finally:
            connection.close()

    def tearDown(self):
        self.temporary_directory.cleanup()

    def _csrf(self):
        self.client.get("/login")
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
            is_member = "member_id" in browser_session
            is_visitor = "visitor_id" in browser_session
        if is_member or is_visitor:
            self.client.post(
                "/logout" if is_member else "/visitor/logout",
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
        if b"Enter the company entrance password" in response.data:
            response = self.client.post(
                "/dashboard/unlock",
                data={
                    "csrf_token": self._csrf(),
                    "password": self.dashboard_password,
                },
                follow_redirects=True,
            )
        return response

    def _request_member_account(
        self,
        display_name,
        username,
        email,
        password="visitor-password",
        phone="",
        location="",
    ):
        return self.client.post(
            "/register",
            data={
                "csrf_token": self._csrf(),
                "display_name": display_name,
                "username": username,
                "email": email,
                "password": password,
                "phone": phone,
                "location": location,
            },
            follow_redirects=True,
        )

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
            dashboard.data.index(b'href="/about">About us'),
            dashboard.data.index(b'href="/members">Members'),
            dashboard.data.index(b'href="/trends">Trends'),
            dashboard.data.index(b'href="/dashboard">Dashboard'),
            dashboard.data.index(b'href="/goals">Our goals'),
            dashboard.data.index(b'href="/">Overview'),
            dashboard.data.index(b'href="/savings">Savings'),
            dashboard.data.index(b'href="/outside-funds">Outside funds'),
            dashboard.data.index(b'href="/debts">Debts'),
            dashboard.data.index(b'href="/activities">Activities'),
        ]
        self.assertEqual(nav_order, sorted(nav_order))
        self.assertIn(b'<details class="dashboard-shortcuts">', dashboard.data)
        self.assertIn(b'aria-label="Show Dashboard pages"', dashboard.data)
        self.assertIn(b'class="dashboard-shortcuts-panel"', dashboard.data)
        self.assertLess(
            dashboard.data.index(b'href="/dashboard">Dashboard'),
            dashboard.data.index(b'class="dashboard-shortcuts-panel"'),
        )
        self.assertIn(b'data-history-back', dashboard.data)

    def test_company_dashboard_renders_read_only_charts_from_active_records(self):
        self._login("fidelia", "long-password-one")
        connection = sqlite3.connect(self.app.config["DATABASE"])
        try:
            member_id = self.member_ids["fidelia"]
            connection.execute(
                """
                INSERT INTO savings (member_id, amount, paid_on, status)
                VALUES (?, 70000, '2026-12-01', 'APPROVED')
                """,
                (member_id,),
            )
            connection.execute(
                """
                INSERT INTO savings (member_id, amount, paid_on, status)
                VALUES (?, 5000, '2026-12-02', 'PENDING')
                """,
                (member_id,),
            )
            connection.execute(
                """
                INSERT INTO outside_funds (amount, received_on, source, created_by, created_at)
                VALUES (30000, '2026-12-01', 'Grant', ?, '2026-12-01')
                """,
                (member_id,),
            )
            connection.execute(
                """
                INSERT INTO debts
                    (direction, person_name, received_on, amount, repay_by, created_by, created_at)
                VALUES
                    ('LENT', 'Partner', '2026-12-01', 20000, '2027-01-01', ?, '2026-12-01'),
                    ('BORROWED', 'Supplier', '2026-12-01', 10000, '2027-01-01', ?, '2026-12-01')
                """,
                (member_id, member_id),
            )
            connection.execute(
                """
                INSERT INTO debt_repayments (debt_id, amount, paid_on, created_by, created_at)
                SELECT id, 5000, '2026-12-10', ?, '2026-12-10'
                FROM debts WHERE person_name = 'Partner'
                """,
                (member_id,),
            )
            connection.executemany(
                """
                INSERT INTO goals (title, target_date, status, created_by, created_at)
                VALUES (?, '2027-06-30', ?, ?, '2026-12-01')
                """,
                [
                    ("Planned goal", "PLANNED", member_id),
                    ("In progress goal", "IN_PROGRESS", member_id),
                    ("Completed goal", "COMPLETED", member_id),
                ],
            )
            activity_date = date.today().isoformat()
            connection.execute(
                """
                INSERT INTO activities (activity_on, description, created_by, created_at)
                VALUES (?, 'Monthly meeting', ?, ?)
                """,
                (activity_date, member_id, activity_date),
            )
            connection.commit()
        finally:
            connection.close()

        response = self.client.get("/dashboard")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Funds and outstanding debts", response.data)
        self.assertIn(b"56.0%", response.data)
        self.assertIn(b"24.0%", response.data)
        self.assertIn(b"12.0%", response.data)
        self.assertIn(b"8.0%", response.data)
        self.assertIn(b"33.3%", response.data)
        self.assertIn(b"Company activity by month", response.data)
        self.assertIn(b"100.0%", response.data)
        self.assertIn(b"dashboard-column-plot", response.data)
        self.assertIn(b"latest six months", response.data)
        self.assertNotIn(b"conic-gradient(", response.data)
        self.assertNotIn(b"RWF", response.data)
        self.assertNotIn(b" total", response.data)
        self.assertIn(b"Goal progress", response.data)
        self.assertNotIn(b'class="dashboard-link"', response.data)

    def test_company_pages_require_the_shared_dashboard_password_until_signout(self):
        self._login("elisa", "long-password-three")
        with self.client.session_transaction() as browser_session:
            browser_session.pop("dashboard_access_version", None)

        for path in (
            "/",
            "/goals",
            "/savings",
            "/outside-funds",
            "/debts",
            "/activities",
            "/goals/add",
        ):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 302, path)
            self.assertEqual(response.headers["Location"], "/dashboard", path)

        locked_dashboard = self.client.get("/dashboard")
        self.assertIn(b"Enter the company entrance password", locked_dashboard.data)
        self.assertNotIn(b'href="/savings">Savings', locked_dashboard.data)
        self.assertIn(b'id="password" type="password" name="password"', locked_dashboard.data)
        self.assertIn(b'data-password-toggle', locked_dashboard.data)
        self.assertIn(b'aria-label="Show password"', locked_dashboard.data)
        wrong_password = self.client.post(
            "/dashboard/unlock",
            data={
                "csrf_token": self._csrf(),
                "password": "not-the-company-password",
            },
            follow_redirects=True,
        )
        self.assertIn(b"company entrance password is incorrect", wrong_password.data)

        unlocked = self.client.post(
            "/dashboard/unlock",
            data={
                "csrf_token": self._csrf(),
                "password": self.dashboard_password,
            },
            follow_redirects=True,
        )
        self.assertIn(b"Dashboard", unlocked.data)
        for path in (
            "/",
            "/goals",
            "/savings",
            "/outside-funds",
            "/debts",
            "/activities",
        ):
            self.assertEqual(self.client.get(path).status_code, 200, path)

        self.client.post("/logout", data={"csrf_token": self._csrf()})
        response = self.client.post(
            "/login",
            data={
                "csrf_token": self._csrf(),
                "username": "elisa",
                "password": "long-password-three",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Continue to your workspace", response.data)
        relogged = self.client.post(
            "/welcome/continue",
            data={"csrf_token": self._csrf()},
            follow_redirects=True,
        )
        self.assertIn(b"Enter the company entrance password", relogged.data)

    def test_approved_visitors_get_public_pages_and_password_gated_read_only_dashboard(self):
        connection = sqlite3.connect(self.app.config["DATABASE"])
        try:
            connection.execute(
                """
                INSERT INTO visitors
                    (display_name, username, email, password_hash, is_verified,
                        role_label, created_at)
                VALUES (?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    "Public Visitor",
                    "publicvisitor",
                    "public@example.test",
                    generate_password_hash("public-visitor-password"),
                    "Community guest",
                    "2026-12-30T00:00:00+00:00",
                ),
            )
            connection.commit()
        finally:
            connection.close()

        signed_in = self.client.post(
            "/login",
            data={
                "csrf_token": self._csrf(),
                "username": "publicvisitor",
                "password": "public-visitor-password",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Welcome, Public Visitor", signed_in.data)
        for path in ("/about", "/members", "/trends", "/visitor"):
            self.assertEqual(self.client.get(path).status_code, 200, path)
        self.assertIn(b'href="/visitor">Visitors</a>', signed_in.data)
        self.assertIn(b'href="/dashboard">Dashboard</a>', signed_in.data)
        self.assertNotIn(b"Share a trend", self.client.get("/trends").data)
        self.assertEqual(self.client.get("/visitors").headers["Location"], "/visitor")

        locked_dashboard = self.client.get("/dashboard")
        self.assertIn(b"Enter the company entrance password", locked_dashboard.data)
        self.assertEqual(self.client.get("/goals").headers["Location"], "/dashboard")
        wrong_password = self.client.post(
            "/dashboard/unlock",
            data={"csrf_token": self._csrf(), "password": "incorrect-password"},
            follow_redirects=True,
        )
        self.assertIn(b"company entrance password is incorrect", wrong_password.data)
        unlocked = self.client.post(
            "/dashboard/unlock",
            data={
                "csrf_token": self._csrf(),
                "password": self.dashboard_password,
            },
            follow_redirects=True,
        )
        self.assertIn(b"Dashboard", unlocked.data)

        for path in (
            "/",
            "/goals",
            "/savings",
            "/outside-funds",
            "/debts",
            "/activities",
        ):
            self.assertEqual(self.client.get(path).status_code, 200, path)
        self.assertIn(b"Good day, Public Visitor", self.client.get("/").data)
        self.assertNotIn(b"Record a payment", self.client.get("/savings").data)
        self.assertNotIn(b"Record outside money", self.client.get("/outside-funds").data)
        self.assertNotIn(b"Record an activity", self.client.get("/activities").data)
        self.assertEqual(self.client.get("/goals/add").status_code, 403)
        self.assertEqual(
            self.client.post(
                "/savings",
                data={
                    "csrf_token": self._csrf(),
                    "amount": "5000",
                    "paid_on": "2026-12-30",
                },
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                "/trends",
                data={"csrf_token": self._csrf(), "content": "Visitor write attempt"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.get("/dashboard/password").headers["Location"],
            "/visitor",
        )

    def test_only_records_manager_can_set_or_change_password_and_changes_revoke_old_access(self):
        self._login("elisa", "long-password-three")
        self.assertEqual(self.client.get("/dashboard/password").status_code, 403)

        self._login("fidelia", "long-password-one")
        connection = sqlite3.connect(self.app.config["DATABASE"])
        try:
            connection.execute("DELETE FROM dashboard_access WHERE id = 1")
            connection.commit()
        finally:
            connection.close()
        setup_page = self.client.get("/dashboard")
        self.assertIn(b"Set the company entrance password", setup_page.data)
        response = self.client.post(
            "/dashboard/password",
            data={
                "csrf_token": self._csrf(),
                "new_password": "short",
                "confirm_password": "short",
            },
            follow_redirects=True,
        )
        self.assertIn(b"12 to 128 characters", response.data)

        first_password = "first-company-entrance-password"
        set_password = self.client.post(
            "/dashboard/password",
            data={
                "csrf_token": self._csrf(),
                "new_password": first_password,
                "confirm_password": first_password,
            },
            follow_redirects=True,
        )
        self.assertIn(b"Company entrance password set", set_password.data)
        self.assertIn(b"Our goals", set_password.data)

        second_password = "second-company-entrance-password"
        changed = self.client.post(
            "/dashboard/password",
            data={
                "csrf_token": self._csrf(),
                "new_password": second_password,
                "confirm_password": second_password,
            },
            follow_redirects=True,
        )
        self.assertIn(b"Company entrance password changed", changed.data)
        with self.client.session_transaction() as browser_session:
            browser_session["dashboard_access_version"] = 1
        self.assertEqual(self.client.get("/goals").headers["Location"], "/dashboard")
        rejected_old_password = self.client.post(
            "/dashboard/unlock",
            data={"csrf_token": self._csrf(), "password": first_password},
            follow_redirects=True,
        )
        self.assertIn(b"company entrance password is incorrect", rejected_old_password.data)
        accepted_new_password = self.client.post(
            "/dashboard/unlock",
            data={"csrf_token": self._csrf(), "password": second_password},
            follow_redirects=True,
        )
        self.assertIn(b"Our goals", accepted_new_password.data)

    def test_only_fidelia_can_manage_goals_and_all_members_can_view_them(self):
        goal_data = {
            "title": "Explore a community grocery business",
            "description": "Research costs and local demand.",
            "target_date": "2027-06-30",
            "status": "PLANNED",
        }
        self._login("vainqueur", "long-password-two")
        member_page = self.client.get("/goals")
        self.assertIn(b"Our goals", member_page.data)
        self.assertNotIn(b"Add a goal", member_page.data)
        forbidden_add = self.client.post(
            "/goals/add",
            data={"csrf_token": self._csrf(), **goal_data},
        )
        self.assertEqual(forbidden_add.status_code, 403)

        self._login("fidelia", "long-password-one")
        manager_page = self.client.get("/goals")
        self.assertIn(b"Add a goal", manager_page.data)
        self.assertIn(b"use Edit or Delete on its card here", manager_page.data)
        self.assertIn(b"After saving, return to Our goals", self.client.get("/goals/add").data)
        created = self.client.post(
            "/goals/add",
            data={"csrf_token": self._csrf(), **goal_data},
            follow_redirects=True,
        )
        self.assertIn(b"Explore a community grocery business", created.data)
        self.assertIn(b"Research costs and local demand.", created.data)
        self.assertIn(b"Target date: 2027-06-30", created.data)

        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                goal_id = connection.execute(
                    "SELECT id FROM goals WHERE title = ?",
                    (goal_data["title"],),
                ).fetchone()[0]
            finally:
                connection.close()

        self._login("elisa", "long-password-three")
        member_page = self.client.get("/goals")
        self.assertIn(b"Explore a community grocery business", member_page.data)
        self.assertNotIn(f"/goals/{goal_id}/edit".encode(), member_page.data)
        forbidden_edit = self.client.post(
            f"/goals/{goal_id}/edit",
            data={"csrf_token": self._csrf(), **goal_data, "status": "COMPLETED"},
        )
        forbidden_delete = self.client.post(
            f"/goals/{goal_id}/delete",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(forbidden_edit.status_code, 403)
        self.assertEqual(forbidden_delete.status_code, 403)

        self._login("fidelia", "long-password-one")
        edited = self.client.post(
            f"/goals/{goal_id}/edit",
            data={
                "csrf_token": self._csrf(),
                **goal_data,
                "status": "IN_PROGRESS",
            },
            follow_redirects=True,
        )
        self.assertIn(b"In Progress", edited.data)
        deleted = self.client.post(
            f"/goals/{goal_id}/delete",
            data={"csrf_token": self._csrf()},
            follow_redirects=True,
        )
        self.assertIn(b"No goals have been recorded yet.", deleted.data)

    def test_goal_requires_a_title_target_date_and_known_status(self):
        self._login("fidelia", "long-password-one")
        response = self.client.post(
            "/goals/add",
            data={
                "csrf_token": self._csrf(),
                "title": "",
                "description": "",
                "target_date": "not-a-date",
                "status": "UNKNOWN",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Enter a goal title", response.data)
        self.assertIn(b"Enter a valid target date.", response.data)
        self.assertIn(b"Choose a valid goal status.", response.data)

    def test_about_us_page_explains_efvs_savings_and_future_community_goal(self):
        self.assertEqual(self.client.get("/about").headers["Location"], "/login")
        self._login("fidelia", "long-password-one")
        response = self.client.get("/about")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"three members saving together every month", response.data)
        self.assertIn(b"start different businesses", response.data)
        self.assertIn(b"support our families", response.data)
        self.assertIn(b"community", response.data)
        self.assertIn(b"welcome-team.svg", response.data)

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
        self.assertIn(b"Enter the company entrance password", response.data)
        self.assertNotIn(b"Total funds on account", response.data)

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
        self.assertIn(b">Username or email<", response.data)
        self.assertNotIn(b"visitor email", response.data.lower())
        self.assertIn(b"Create account", response.data)
        self.assertNotIn(b"visitor access", response.data.lower())
        self.assertIn(b'id="password" type="password"', response.data)
        self.assertIn(b'data-password-toggle', response.data)
        self.assertIn(b'aria-label="Show password"', response.data)

    def test_new_account_requests_are_approved_and_assigned_roles_in_visitors_space(self):
        registration_form = self.client.get("/register")
        self.assertEqual(registration_form.status_code, 200)
        self.assertIn(b">Create account</h1>", registration_form.data)
        self.assertIn(b"Fidelia will review it", registration_form.data)
        self.assertIn(b'name="username"', registration_form.data)
        self.assertIn(b'name="phone"', registration_form.data)
        self.assertIn(b'name="location"', registration_form.data)
        self.assertNotIn(b'name="password_confirmation"', registration_form.data)
        response = self._request_member_account(
            "Aline Visitor",
            "alinevisitor",
            "aline@example.test",
            "aline-visitor-password",
            "+250 788 123 456",
            "Kigali",
        )
        self.assertIn(b"VISITOR REQUEST RECEIVED", response.data)
        self.assertIn(b"Your visitor registration is waiting for Fidelia", response.data)
        self.assertIn(b"Continue to sign in", response.data)
        duplicate_email = self._request_member_account(
            "Another Applicant",
            "anotherapplicant",
            "aline@example.test",
            "another-long-password",
        )
        self.assertIn(b"account request with that email already exists", duplicate_email.data)
        duplicate_username = self._request_member_account(
            "Another Applicant",
            "alinevisitor",
            "another@example.test",
            "another-long-password",
        )
        self.assertIn(b"That username is already in use", duplicate_username.data)
        with self.client.session_transaction() as browser_session:
            token = browser_session["csrf_token"]
        continued = self.client.post(
            "/welcome/continue",
            data={"csrf_token": token},
            follow_redirects=True,
        )
        self.assertIn(b"Welcome back", continued.data)

        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                member_count, visitor_count = connection.execute(
                    """
                    SELECT
                        (SELECT COUNT(*) FROM members),
                        (SELECT COUNT(*) FROM visitors)
                    """
                ).fetchone()
                applicant = connection.execute(
                    """
                    SELECT display_name, username, phone, email, location,
                        is_verified, role_label
                    FROM visitors WHERE username = ?
                    """,
                    ("alinevisitor",),
                ).fetchone()
            finally:
                connection.close()
        self.assertEqual(member_count, 3)
        self.assertEqual(visitor_count, 1)
        self.assertEqual(
            applicant,
            (
                "Aline Visitor",
                "alinevisitor",
                "+250 788 123 456",
                "aline@example.test",
                "Kigali",
                0,
                "Visitor",
            ),
        )
        self.assertEqual(self.client.get("/members").headers["Location"], "/login")

        pending_signin = self.client.post(
            "/login",
            data={
                "csrf_token": self._csrf(),
                "username": "alinevisitor",
                "password": "aline-visitor-password",
            },
            follow_redirects=True,
        )
        self.assertIn(b"awaiting Fidelia&#39;s approval", pending_signin.data)

        self._login("fidelia", "long-password-one")
        directory = self.client.get("/members")
        self.assertNotIn(b"Registration requests", directory.data)
        self.assertNotIn(b"Aline Visitor", directory.data)
        approvals = self.client.get("/visitors")
        self.assertIn(b"Aline Visitor", approvals.data)
        self.assertIn(b"alinevisitor", approvals.data)
        self.assertIn(b"aline@example.test", approvals.data)
        self.assertIn(b'name="role_label"', approvals.data)
        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                visitor_id = connection.execute(
                    "SELECT id FROM visitors WHERE username = ?",
                    ("alinevisitor",),
                ).fetchone()[0]
            finally:
                connection.close()
        invalid_role = self.client.post(
            f"/visitors/{visitor_id}/approve",
            data={"csrf_token": self._csrf(), "role_label": " "},
            follow_redirects=True,
        )
        self.assertIn(b"Enter a visitor role", invalid_role.data)
        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                self.assertEqual(
                    connection.execute(
                        "SELECT is_verified FROM visitors WHERE id = ?", (visitor_id,)
                    ).fetchone()[0],
                    0,
                )
            finally:
                connection.close()
        approved = self.client.post(
            f"/visitors/{visitor_id}/approve",
            data={"csrf_token": self._csrf(), "role_label": "Project observer"},
            follow_redirects=True,
        )
        self.assertIn(b"Visitor registration approved", approved.data)
        self.assertIn(b"Project observer", approved.data)
        signed_in = self._login("alinevisitor", "aline-visitor-password")
        self.assertIn(b"Your role: Project observer", signed_in.data)
        self.assertEqual(self.client.get("/members").status_code, 200)
        self.client.post("/visitor/logout", data={"csrf_token": self._csrf()})
        signed_in_by_email = self.client.post(
            "/login",
            data={
                "csrf_token": self._csrf(),
                "username": "aline@example.test",
                "password": "aline-visitor-password",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Your role: Project observer", signed_in_by_email.data)
        self._login("fidelia", "long-password-one")
        visitor_directory = self.client.get("/visitors")
        self.assertIn(b"Project observer", visitor_directory.data)
        self.assertIn(b"alinevisitor", visitor_directory.data)
        self.assertIn(
            b"There are no visitor registration requests waiting for approval",
            visitor_directory.data,
        )

    def test_registration_rejects_invalid_email_and_short_password(self):
        for email, password, expected_message in (
            ("not-an-email", "visitor-password", b"valid email"),
            ("first..last@example.com", "visitor-password", b"valid email"),
            ("first@example..com", "visitor-password", b"valid email"),
            ("first@-example.com", "visitor-password", b"valid email"),
            ("first@example.c", "visitor-password", b"valid email"),
            ("new@example.test", "short", b"at least 10 characters"),
        ):
            response = self.client.post(
                "/register",
                data={
                    "csrf_token": self._csrf(),
                    "display_name": "New Person",
                    "username": "newperson",
                    "email": email,
                    "password": password,
                },
            )
            self.assertIn(expected_message, response.data)

        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                count = connection.execute(
                    "SELECT COUNT(*) FROM visitors WHERE is_verified = 0"
                ).fetchone()[0]
            finally:
                connection.close()
        self.assertEqual(count, 0)

    def test_registration_form_has_show_password_control_and_email_type(self):
        response = self.client.get("/register")
        self.assertIn(b'type="email" name="email"', response.data)
        self.assertIn(b'name="username"', response.data)
        self.assertIn(b'id="password" type="password"', response.data)
        self.assertIn(b'data-password-toggle', response.data)
        self.assertIn(b'aria-label="Show password"', response.data)

    def test_existing_visitor_table_migrates_with_username_and_role_fields(self):
        database_path = Path(self.temporary_directory.name) / "legacy-visitors.sqlite3"
        connection = sqlite3.connect(database_path)
        try:
            connection.execute(
                """
                CREATE TABLE visitors (
                    id INTEGER PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    email TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    password_hash TEXT NOT NULL,
                    is_verified INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                INSERT INTO visitors
                    (display_name, email, password_hash, is_verified, created_at)
                VALUES ('Old Visitor', 'old@example.test', 'hash', 1, '2026-12-01')
                """
            )
            connection.commit()
        finally:
            connection.close()

        migrated_app = create_app(
            {
                "TESTING": True,
                "DATABASE": str(database_path),
                "TREND_UPLOAD_FOLDER": str(Path(self.temporary_directory.name) / "legacy-trends"),
                "SECRET_KEY": "visitor-migration-key",
            }
        )
        self.assertIn("/visitors", {rule.rule for rule in migrated_app.url_map.iter_rules()})
        connection = sqlite3.connect(database_path)
        try:
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(visitors)")
            }
            old_visitor = connection.execute(
                "SELECT username, phone, location, role_label FROM visitors"
            ).fetchone()
        finally:
            connection.close()
        self.assertTrue({"username", "phone", "location", "role_label"}.issubset(columns))
        self.assertEqual(old_visitor, (None, "", "", "Visitor"))

    def test_legacy_pending_member_requests_do_not_appear_in_members_directory(self):
        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                cursor = connection.execute(
                    """
                    INSERT INTO members (username, display_name, password_hash,
                        is_active, registration_status)
                    VALUES (?, ?, ?, 0, 'PENDING')
                    """,
                    ("old-pending", "Old Pending Member", "unused-hash"),
                )
                member_id = cursor.lastrowid
                connection.commit()
            finally:
                connection.close()

        self._login("fidelia", "long-password-one")
        directory = self.client.get("/members")
        self.assertNotIn(b"Remove registration", directory.data)
        removed = self.client.post(
            f"/members/{member_id}/remove-registration",
            data={"csrf_token": self._csrf()},
            follow_redirects=True,
        )
        self.assertIn(b"Pending member registration removed", removed.data)
        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                self.assertIsNone(
                    connection.execute(
                        "SELECT id FROM members WHERE id = ?", (member_id,)
                    ).fetchone()
                )
            finally:
                connection.close()

        png = bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
            "0000000b49444154789c636000020000050001a5f645400000000049454e44ae426082"
        )
        photo_only = self.client.post(
            "/trends",
            data={
                "csrf_token": self._csrf(),
                "content": "",
                "photo": (io.BytesIO(png), "update.png", "image/png"),
            },
            follow_redirects=True,
        )
        self.assertIn(b"Your trend was posted.", photo_only.data)
        self.assertIn(b"Latest trends", photo_only.data)

    def test_fidelia_can_delete_pending_and_approved_visitors_only(self):
        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                cursor = connection.execute(
                    """
                    INSERT INTO visitors
                        (display_name, email, password_hash, is_verified, created_at)
                    VALUES (?, ?, ?, 0, ?)
                    """,
                    (
                        "Pending Visitor",
                        "pending@example.test",
                        "unused-hash",
                        "2026-12-26T00:00:00+00:00",
                    ),
                )
                visitor_id = cursor.lastrowid
                connection.commit()
            finally:
                connection.close()

        self._login("elisa", "long-password-three")
        self.assertEqual(self.client.get("/visitors").status_code, 403)
        denied = self.client.post(
            f"/visitors/{visitor_id}/remove-pending",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(denied.status_code, 403)

        self._login("fidelia", "long-password-one")
        directory = self.client.get("/visitors")
        self.assertIn(b"Registration requests", directory.data)
        self.assertIn(b"pending@example.test", directory.data)
        self.assertIn(b"Delete request", directory.data)
        removed = self.client.post(
            f"/visitors/{visitor_id}/remove-pending",
            data={"csrf_token": self._csrf()},
            follow_redirects=True,
        )
        self.assertIn(b"Pending visitor signup removed", removed.data)
        self.assertIn(b"There are no visitor registration requests waiting for approval", removed.data)
        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM visitors WHERE id = ?", (visitor_id,)
                    ).fetchone()[0],
                    0,
                )
            finally:
                connection.close()

        self.client.post("/logout", data={"csrf_token": self._csrf()})
        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                cursor = connection.execute(
                    """
                    INSERT INTO visitors
                        (display_name, email, password_hash, is_verified, created_at)
                    VALUES (?, ?, ?, 1, ?)
                    """,
                    (
                        "Verified Visitor",
                        "verified@example.test",
                        "unused-hash",
                        "2026-12-26T00:00:00+00:00",
                    ),
                )
                verified_id = cursor.lastrowid
                connection.commit()
            finally:
                connection.close()
        self._login("fidelia", "long-password-one")
        visitor_directory = self.client.get("/visitors")
        self.assertIn(b"verified@example.test", visitor_directory.data)
        self.assertIn(b"Delete visitor", visitor_directory.data)
        self._login("elisa", "long-password-three")
        denied_approved_delete = self.client.post(
            f"/visitors/{verified_id}/remove-approved",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(denied_approved_delete.status_code, 403)
        self._login("fidelia", "long-password-one")
        forbidden_delete = self.client.post(
            f"/visitors/{verified_id}/remove-pending",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(forbidden_delete.status_code, 404)
        deleted_visitor = self.client.post(
            f"/visitors/{verified_id}/remove-approved",
            data={"csrf_token": self._csrf()},
            follow_redirects=True,
        )
        self.assertIn(b"Approved visitor removed", deleted_visitor.data)
        self.assertNotIn(b"verified@example.test", deleted_visitor.data)
        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM visitors WHERE id = ?", (verified_id,)
                    ).fetchone()[0],
                    0,
                )
            finally:
                connection.close()

    def test_record_manager_can_remove_approver_and_their_own_account(self):
        manager_id = self.member_ids["fidelia"]
        approver_id = self.member_ids["vainqueur"]
        self._login("fidelia", "long-password-one")

        removed_approver = self.client.post(
            "/members/remove",
            data={"csrf_token": self._csrf(), "member_id": str(approver_id)},
            follow_redirects=True,
        )
        self.assertIn(b"IGIRANEZA Vainqueur and their linked records were permanently removed", removed_approver.data)

        removed_manager = self.client.post(
            "/members/remove",
            data={"csrf_token": self._csrf(), "member_id": str(manager_id)},
            follow_redirects=True,
        )
        self.assertIn(b"UFITINEMA Fidelia and their linked records were permanently removed", removed_manager.data)
        self.assertIn(b"Sign in", removed_manager.data)
        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                self.assertIsNone(
                    connection.execute(
                        "SELECT id FROM members WHERE id IN (?, ?)",
                        (approver_id, manager_id),
                    ).fetchone()
                )
            finally:
                connection.close()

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

    def test_only_fidelia_can_remove_members_and_linked_records_are_deleted_atomically(self):
        manager_id = self.member_ids["fidelia"]
        approver_id = self.member_ids["vainqueur"]
        target_id = self.member_ids["elisa"]

        self._login("elisa", "long-password-three")
        denied = self.client.post(
            f"/members/{target_id}/remove",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(denied.status_code, 403)

        self._login("fidelia", "long-password-one")
        directory = self.client.get("/members")
        self.assertIn(b'action="/members/remove"', directory.data)
        self.assertIn(f'<option value="{target_id}">NIYOMUGABO Elisa</option>'.encode(), directory.data)
        self.assertIn(f'<option value="{manager_id}">UFITINEMA Fidelia</option>'.encode(), directory.data)
        self.assertIn(f'<option value="{approver_id}">IGIRANEZA Vainqueur</option>'.encode(), directory.data)
        self.assertNotIn(f'action="/members/{target_id}/remove"'.encode(), directory.data)
        self.assertLess(
            directory.data.rfind(b"</article>"),
            directory.data.index(b"MEMBER MANAGEMENT"),
        )

        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                connection.execute(
                    """
                    INSERT INTO savings
                        (member_id, amount, paid_on, note, status)
                    VALUES (?, 10000, '2026-12-01', 'Member contribution', 'APPROVED')
                    """,
                    (target_id,),
                )
                connection.execute(
                    """
                    INSERT INTO savings
                        (member_id, amount, paid_on, note, status, decision_by)
                    VALUES (?, 5000, '2026-12-02', 'Reviewed by removed member',
                        'APPROVED', ?)
                    """,
                    (approver_id, target_id),
                )
                target_activity = connection.execute(
                    """
                    INSERT INTO activities
                        (activity_on, description, notes, created_by, created_at)
                    VALUES ('2026-12-03', 'Removed member activity', '', ?,
                        '2026-12-03T00:00:00+00:00')
                    """,
                    (target_id,),
                ).lastrowid
                shared_activity = connection.execute(
                    """
                    INSERT INTO activities
                        (activity_on, description, notes, created_by, created_at)
                    VALUES ('2026-12-04', 'Other member activity', '', ?,
                        '2026-12-04T00:00:00+00:00')
                    """,
                    (approver_id,),
                ).lastrowid
                archived_activity = connection.execute(
                    """
                    INSERT INTO activities
                        (activity_on, description, notes, created_by, created_at,
                            deleted_at, deleted_by)
                    VALUES ('2026-12-05', 'Archived activity', '', ?,
                        '2026-12-05T00:00:00+00:00', '2026-12-06T00:00:00+00:00', ?)
                    """,
                    (approver_id, target_id),
                ).lastrowid
                connection.executemany(
                    """
                    INSERT INTO activity_members (activity_id, member_id)
                    VALUES (?, ?)
                    """,
                    [
                        (target_activity, target_id),
                        (shared_activity, target_id),
                        (shared_activity, approver_id),
                        (archived_activity, target_id),
                    ],
                )
                connection.execute(
                    """
                    INSERT INTO outside_funds
                        (amount, received_on, source, note, created_by, created_at)
                    VALUES (20000, '2026-12-05', 'Removed member', '', ?,
                        '2026-12-05T00:00:00+00:00')
                    """,
                    (target_id,),
                )
                connection.execute(
                    """
                    INSERT INTO outside_funds
                        (amount, received_on, source, note, created_by, created_at,
                            deleted_at, deleted_by)
                    VALUES (1000, '2026-12-06', 'Archived record', '',
                        ?, '2026-12-06T00:00:00+00:00', '2026-12-07T00:00:00+00:00', ?)
                    """,
                    (approver_id, target_id),
                )
                first_debt = connection.execute(
                    """
                    INSERT INTO debts
                        (direction, person_name, received_on, amount, repay_by,
                            note, created_by, created_at)
                    VALUES ('LENT', 'Removed member debt', '2026-12-08', 8000,
                        '2027-01-08', '', ?, '2026-12-08T00:00:00+00:00')
                    """,
                    (target_id,),
                ).lastrowid
                second_debt = connection.execute(
                    """
                    INSERT INTO debts
                        (direction, person_name, received_on, amount, repay_by,
                            note, created_by, created_at)
                    VALUES ('BORROWED', 'Other member debt', '2026-12-09', 9000,
                        '2027-01-09', '', ?, '2026-12-09T00:00:00+00:00')
                    """,
                    (approver_id,),
                ).lastrowid
                connection.executemany(
                    """
                    INSERT INTO debt_repayments
                        (debt_id, amount, paid_on, created_by, created_at)
                    VALUES (?, 1000, '2026-12-10', ?, '2026-12-10T00:00:00+00:00')
                    """,
                    [
                        (first_debt, approver_id),
                        (second_debt, target_id),
                    ],
                )
                connection.commit()
            finally:
                connection.close()

        removed = self.client.post(
            "/members/remove",
            data={"csrf_token": self._csrf(), "member_id": str(target_id)},
            follow_redirects=True,
        )
        self.assertIn(b"NIYOMUGABO Elisa and their linked records were permanently removed", removed.data)
        self.assertNotIn(b"NIYOMUGABO Elisa", self.client.get("/members").data)

        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                self.assertIsNone(
                    connection.execute(
                        "SELECT id FROM members WHERE id = ?", (target_id,)
                    ).fetchone()
                )
                for table in (
                    "savings",
                    "outside_funds",
                    "debts",
                    "debt_repayments",
                ):
                    self.assertEqual(
                        connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0],
                        0,
                        table,
                    )
                self.assertEqual(
                    connection.execute(
                        "SELECT description FROM activities"
                    ).fetchall(),
                    [("Other member activity",)],
                )
                self.assertEqual(
                    connection.execute(
                        "SELECT member_id FROM activity_members"
                    ).fetchall(),
                    [(approver_id,)],
                )
            finally:
                connection.close()

    def test_fidelia_cannot_edit_other_profiles_and_inactive_member_cannot_sign_in(self):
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
        directory = self.client.get("/members")
        self.assertNotIn(f'href="/members/{new_member_id}/edit"'.encode(), directory.data)
        self.assertEqual(self.client.get(f"/members/{new_member_id}/edit").status_code, 403)
        self.assertEqual(
            self.client.post(
                f"/members/{new_member_id}/edit",
                data={
                    "csrf_token": self._csrf(),
                    "display_name": "Unauthorized Name Change",
                },
            ).status_code,
            403,
        )
        self.assertEqual(self.client.get("/profile").status_code, 200)
        self._login("newtreasurer", "new-member-password")
        self.assertIn(b"New Treasurer", self.client.get("/members").data)
        self.client.post(
            "/logout",
            data={"csrf_token": self._csrf()},
        )
        with self.app.app_context():
            from flask import current_app
            import sqlite3

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                connection.execute(
                    "UPDATE members SET is_active = 0 WHERE id = ?",
                    (new_member_id,),
                )
                connection.commit()
                updated_credentials = connection.execute(
                    "SELECT username, password_hash FROM members WHERE id = ?",
                    (new_member_id,),
                ).fetchone()
            finally:
                connection.close()
        self.assertEqual(updated_credentials, original_credentials)

        response = self._login("newtreasurer", "new-member-password")
        self.assertIn(b"This account is inactive", response.data)

    def test_each_member_can_edit_only_their_own_profile(self):
        self._login("elisa", "long-password-three")
        directory = self.client.get("/members")
        self.assertIn(b'href="/profile">Edit my profile', directory.data)
        self.assertNotIn(
            f'href="/members/{self.member_ids["fidelia"]}/edit'.encode(),
            directory.data,
        )
        self.assertEqual(self.client.get("/profile").status_code, 200)
        self.assertEqual(
            self.client.get(f"/members/{self.member_ids['fidelia']}/edit").status_code,
            403,
        )

        updated = self.client.post(
            "/profile",
            data={
                "csrf_token": self._csrf(),
                "display_name": "NIYOMUGABO Elisa Updated",
                "phone": "0788000111",
                "email": "elisa.updated@example.test",
                "location": "Musanze",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Your profile was updated.", updated.data)
        self.assertIn(b"NIYOMUGABO Elisa Updated", updated.data)
        self.assertIn(b"elisa.updated@example.test", updated.data)

        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                updated_member = connection.execute(
                    """
                    SELECT username, display_name, phone, email, location,
                        is_approver, is_record_manager, is_active
                    FROM members WHERE id = ?
                    """,
                    (self.member_ids["elisa"],),
                ).fetchone()
            finally:
                connection.close()
        self.assertEqual(
            updated_member,
            (
                "elisa",
                "NIYOMUGABO Elisa Updated",
                "0788000111",
                "elisa.updated@example.test",
                "Musanze",
                0,
                0,
                1,
            ),
        )

        self._login("vainqueur", "long-password-two")
        self.assertIn(
            b'href="/profile">Edit my profile',
            self.client.get("/members").data,
        )
        approver_update = self.client.post(
            "/profile",
            data={
                "csrf_token": self._csrf(),
                "display_name": "IGIRANEZA Vainqueur",
                "phone": "0788000222",
                "email": "vainqueur@example.test",
                "location": "Kigali",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Your profile was updated.", approver_update.data)

        self._login("fidelia", "long-password-one")
        fidelia_id = self.member_ids["fidelia"]
        vainqueur_id = self.member_ids["vainqueur"]
        manager_page = self.client.get("/members")
        self.assertIn(b'href="/profile">Edit my profile', manager_page.data)
        self.assertNotIn(f'href="/members/{vainqueur_id}/edit"'.encode(), manager_page.data)
        self.assertNotIn(f'href="/members/{self.member_ids["elisa"]}/edit"'.encode(), manager_page.data)
        self.assertEqual(self.client.get(f"/members/{vainqueur_id}/edit").status_code, 403)
        manager_update = self.client.post(
            "/profile",
            data={
                "csrf_token": self._csrf(),
                "display_name": "UFITINEMA Fidelia",
                "phone": "0788000333",
                "email": "fidelia@example.test",
                "location": "Huye",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Your profile was updated.", manager_update.data)
        self.assertEqual(
            self.client.get(f"/members/{fidelia_id}/edit").headers["Location"],
            "/profile",
        )

    def test_record_manager_role_is_reserved_for_fidelia_but_all_can_edit_pending_savings(self):
        self._record_savings()
        self._login("elisa", "long-password-three")
        member_savings_page = self.client.get("/savings")
        self.assertIn(b'class="table-wrap savings-history-scroll"', member_savings_page.data)
        self.assertIn(b"Scroll within the payment history to see all entries.", member_savings_page.data)
        self.assertIn(b'href="/savings/1/edit"', member_savings_page.data)
        self.assertIn(b">Archive</button>", member_savings_page.data)
        self._login("vainqueur", "long-password-two")
        approver_savings_page = self.client.get("/savings")
        self.assertNotIn(b'href="/savings/1/edit"', approver_savings_page.data)
        self.assertNotIn(b">Archive</button>", approver_savings_page.data)
        self.assertIn(b">Approve</button>", approver_savings_page.data)
        self.client.post(
            "/savings",
            data={
                "csrf_token": self._csrf(),
                "amount": "25000",
                "paid_on": "2026-12-04",
                "note": "Approver contribution",
            },
        )
        approver_own_page = self.client.get("/savings")
        self.assertIn(b'href="/savings/2/edit"', approver_own_page.data)
        self.assertIn(b'action="/savings/2/archive"', approver_own_page.data)

        self._login("fidelia", "long-password-one")
        approver_entry_edit = self.client.get("/savings/1/edit")
        self.assertEqual(approver_entry_edit.status_code, 200)

        self._login("vainqueur", "long-password-two")
        denied_edit = self.client.get("/savings/1/edit")
        self.assertEqual(denied_edit.status_code, 403)
        denied_archive = self.client.post(
            "/savings/1/archive",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(denied_archive.status_code, 403)
        self._login("fidelia", "long-password-one")
        manager_savings_page = self.client.get("/savings")
        self.assertIn(b'href="/savings/1/edit"', manager_savings_page.data)
        self.assertIn(b">Archive</button>", manager_savings_page.data)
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

    def test_members_can_share_and_manage_their_own_trends_with_private_photos(self):
        self.assertEqual(self.client.get("/trends").headers["Location"], "/login")
        self._login("elisa", "long-password-three")
        self.assertIn(b"Share a trend", self.client.get("/trends").data)
        png = bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
            "0000000b49444154789c636000020000050001a5f645400000000049454e44ae426082"
        )
        posted = self.client.post(
            "/trends",
            data={
                "csrf_token": self._csrf(),
                "content": "A local business opportunity is worth researching.",
                "photo": (io.BytesIO(png), "opportunity.png", "image/png"),
            },
            follow_redirects=True,
        )
        self.assertIn(b"Your trend was posted.", posted.data)
        self.assertIn(b"A local business opportunity is worth researching.", posted.data)
        self.assertIn(b'href="/trends/1/edit">Edit', posted.data)

        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                trend_id, filename = connection.execute(
                    "SELECT id, photo_filename FROM trends"
                ).fetchone()
            finally:
                connection.close()

        photo = self.client.get(f"/trends/photos/{filename}")
        self.assertEqual(photo.status_code, 200)
        self.assertTrue(photo.content_type.startswith("image/png"))
        self.assertIn("private", photo.headers["Cache-Control"])
        photo.close()

        self._login("vainqueur", "long-password-two")
        other_member_view = self.client.get("/trends")
        self.assertIn(b"A local business opportunity is worth researching.", other_member_view.data)
        self.assertIn(b"Shared by NIYOMUGABO Elisa", other_member_view.data)
        self.assertIn(b'class="activity-list trend-feed"', other_member_view.data)
        self.assertIn(b'aria-label="Trends feed"', other_member_view.data)
        self.assertNotIn(f"/trends/{trend_id}/edit".encode(), other_member_view.data)
        self.assertEqual(self.client.get(f"/trends/{trend_id}/edit").status_code, 403)
        self.assertEqual(
            self.client.post(
                f"/trends/{trend_id}/delete",
                data={"csrf_token": self._csrf()},
            ).status_code,
            403,
        )

        self._login("elisa", "long-password-three")
        edited = self.client.post(
            f"/trends/{trend_id}/edit",
            data={"csrf_token": self._csrf(), "content": "Updated opportunity details."},
            follow_redirects=True,
        )
        self.assertIn(b"Your trend was updated.", edited.data)
        self.assertIn(b"Updated opportunity details.", edited.data)
        self.assertIn(filename.encode(), edited.data)

        deleted = self.client.post(
            f"/trends/{trend_id}/delete",
            data={"csrf_token": self._csrf()},
            follow_redirects=True,
        )
        self.assertIn(b"Your trend was deleted.", deleted.data)
        self.assertIn(b"No trends have been shared yet.", deleted.data)
        self.assertEqual(self.client.get(f"/trends/photos/{filename}").status_code, 404)

    def test_trends_reject_empty_posts_and_non_image_uploads(self):
        self._login("fidelia", "long-password-one")
        empty_post = self.client.post(
            "/trends",
            data={"csrf_token": self._csrf(), "content": "  "},
            follow_redirects=True,
        )
        self.assertIn(b"Write a message or attach a photo or file before posting.", empty_post.data)

        invalid_photo = self.client.post(
            "/trends",
            data={
                "csrf_token": self._csrf(),
                "content": "",
                "photo": (io.BytesIO(b"<svg></svg>"), "graphic.svg", "image/svg+xml"),
            },
            follow_redirects=True,
        )
        self.assertIn(b"Choose a valid JPEG, PNG, GIF, or WebP photo.", invalid_photo.data)
        self.assertIn(b"Write a message or attach a photo or file before posting.", invalid_photo.data)

        oversized_photo = self.client.post(
            "/trends",
            data={
                "csrf_token": self._csrf(),
                "content": "Oversized upload",
                "photo": (
                    io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"x" * (25 * 1024 * 1024)),
                    "large.png",
                    "image/png",
                ),
            },
            follow_redirects=True,
        )
        self.assertIn(b"A Trends photo must be 25 MB or smaller.", oversized_photo.data)
        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                self.assertEqual(
                    connection.execute("SELECT COUNT(*) FROM trends").fetchone()[0],
                    0,
                )
            finally:
                connection.close()

    def test_members_can_share_and_read_files_in_trends(self):
        self._login("elisa", "long-password-three")
        pdf_contents = b"%PDF-1.4\nEFVS reading material\n%%EOF"
        posted = self.client.post(
            "/trends",
            data={
                "csrf_token": self._csrf(),
                "content": "Useful reading for our next project.",
                "document": (io.BytesIO(pdf_contents), "research paper.pdf", "application/pdf"),
            },
            follow_redirects=True,
        )
        self.assertIn(b"Your trend was posted.", posted.data)
        self.assertIn(b"Read or download: research_paper.pdf", posted.data)

        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                trend_id, filename = connection.execute(
                    "SELECT id, document_filename FROM trends"
                ).fetchone()
            finally:
                connection.close()
            stored_file = Path(current_app.config["TREND_UPLOAD_FOLDER"]) / filename

        download = self.client.get(f"/trends/{trend_id}/file")
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.mimetype, "application/pdf")
        self.assertIn("inline", download.headers["Content-Disposition"])
        self.assertIn(b"research_paper.pdf", download.headers["Content-Disposition"].encode())
        self.assertEqual(download.data, pdf_contents)
        download.close()

        self._login("vainqueur", "long-password-two")
        shared_post = self.client.get("/trends")
        self.assertIn(b"Read or download: research_paper.pdf", shared_post.data)
        shared_download = self.client.get(f"/trends/{trend_id}/file")
        self.assertEqual(shared_download.status_code, 200)
        shared_download.close()
        self.client.post("/logout", data={"csrf_token": self._csrf()})
        self.assertEqual(
            self.client.get(f"/trends/{trend_id}/file").headers["Location"],
            "/login",
        )

        self._login("elisa", "long-password-three")
        replaced_contents = b"Updated notes for members."
        edited = self.client.post(
            f"/trends/{trend_id}/edit",
            data={
                "csrf_token": self._csrf(),
                "content": "Updated project reading.",
                "document": (io.BytesIO(replaced_contents), "notes.txt", "text/plain"),
            },
            follow_redirects=True,
        )
        self.assertIn(b"Your trend was updated.", edited.data)
        self.assertIn(b"Read or download: notes.txt", edited.data)
        self.assertFalse(stored_file.exists())
        replaced = self.client.get(f"/trends/{trend_id}/file")
        self.assertEqual(replaced.data, replaced_contents)
        replaced.close()

        removed = self.client.post(
            f"/trends/{trend_id}/edit",
            data={
                "csrf_token": self._csrf(),
                "content": "The reading is complete.",
                "remove_document": "1",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Your trend was updated.", removed.data)
        self.assertNotIn(b"Read or download:", removed.data)
        self.assertEqual(self.client.get(f"/trends/{trend_id}/file").status_code, 404)

        self.client.post(
            f"/trends/{trend_id}/edit",
            data={
                "csrf_token": self._csrf(),
                "content": "One last paper.",
                "document": (io.BytesIO(pdf_contents), "paper.pdf", "application/pdf"),
            },
        )
        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                latest_filename = connection.execute(
                    "SELECT document_filename FROM trends WHERE id = ?", (trend_id,)
                ).fetchone()[0]
            finally:
                connection.close()
            latest_file = Path(current_app.config["TREND_UPLOAD_FOLDER"]) / latest_filename

        deleted = self.client.post(
            f"/trends/{trend_id}/delete",
            data={"csrf_token": self._csrf()},
            follow_redirects=True,
        )
        self.assertIn(b"Your trend was deleted.", deleted.data)
        self.assertFalse(latest_file.exists())

    def test_existing_trends_table_is_migrated_for_file_attachments(self):
        database_path = Path(self.temporary_directory.name) / "existing.sqlite3"
        connection = sqlite3.connect(database_path)
        try:
            connection.execute(
                """
                CREATE TABLE trends (
                    id INTEGER PRIMARY KEY,
                    member_id INTEGER NOT NULL,
                    content TEXT NOT NULL DEFAULT '',
                    photo_filename TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            connection.commit()
        finally:
            connection.close()

        create_app(
            {
                "TESTING": True,
                "DATABASE": str(database_path),
                "TREND_UPLOAD_FOLDER": str(Path(self.temporary_directory.name) / "existing-trends"),
                "SECRET_KEY": "migration-test-key",
            }
        )
        connection = sqlite3.connect(database_path)
        try:
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(trends)")
            }
        finally:
            connection.close()
        self.assertIn("document_filename", columns)
        self.assertIn("document_name", columns)

    def test_trends_reject_mismatched_and_unsupported_documents(self):
        self._login("elisa", "long-password-three")
        for filename, contents in (
            ("paper.pdf", b"not a PDF"),
            ("program.exe", b"MZ executable"),
        ):
            response = self.client.post(
                "/trends",
                data={
                    "csrf_token": self._csrf(),
                    "content": "Review this file",
                    "document": (io.BytesIO(contents), filename),
                },
                follow_redirects=True,
            )
            expected = (
                b"Choose a PDF, EPUB, DOCX, RTF, or TXT file."
                if filename.endswith(".exe")
                else b"The selected file does not match its file type."
            )
            self.assertIn(expected, response.data)
        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                self.assertEqual(
                    connection.execute("SELECT COUNT(*) FROM trends").fetchone()[0],
                    0,
                )
            finally:
                connection.close()

    def test_request_over_limit_redirects_with_a_clear_upload_message(self):
        self._login("elisa", "long-password-three")
        self.app.config["MAX_CONTENT_LENGTH"] = 1024
        response = self.client.post(
            "/trends",
            data={
                "csrf_token": self._csrf(),
                "content": "A" * 2048,
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            b"An upload is too large. Trends photos and files can be up to 25 MB each.",
            response.data,
        )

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
        empty_page = self.client.get("/activities")
        self.assertIn(b"Record an activity", empty_page.data)
        self.assertIn(b"After it is saved, its card will show the Edit, Archive, and Delete options.", empty_page.data)
        response = self.client.post(
            "/activities",
            data={"csrf_token": self._csrf(), **activity_data},
            follow_redirects=True,
        )
        self.assertIn(b"Cooperative planning", response.data)

        self._login("vainqueur", "long-password-two")
        self.assertIn(b"Cooperative planning", self.client.get("/activities").data)
        self.assertNotIn(b"Record an activity", self.client.get("/activities").data)

    def test_any_member_can_edit_and_archive_pending_payment_but_only_approver_can_restore(self):
        self._record_savings()
        pending_page = self.client.get("/savings")
        self.assertIn(b'href="/savings/1/edit"', pending_page.data)
        self.assertIn(b">Archive</button>", pending_page.data)
        edited = self.client.post(
            "/savings/1/edit",
            data={
                "csrf_token": self._csrf(),
                "amount": "55000",
                "paid_on": "2026-12-03",
                "note": "Edited by member",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Payment updated", edited.data)
        self.assertIn(b"55,000 RWF", edited.data)

        response = self.client.post(
            "/savings/1/archive",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(response.status_code, 302)
        archived_page = self.client.get("/savings?archived=1")
        self.assertIn(b"Edited by member", archived_page.data)
        self.assertEqual(self.client.get("/savings/1/edit").status_code, 404)

        response = self.client.post(
            "/savings/1/restore",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(response.status_code, 403)

        self._login("vainqueur", "long-password-two")
        self.assertIn(b">Restore</button>", self.client.get("/savings?archived=1").data)
        response = self.client.post(
            "/savings/1/restore",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(response.status_code, 302)

    def test_approved_payment_cannot_be_edited_or_archived_by_any_member(self):
        self._record_savings()
        self._login("vainqueur", "long-password-two")
        self.client.post(
            "/savings/1/decision",
            data={"csrf_token": self._csrf(), "decision": "APPROVED"},
        )

        for username, password in (
            ("elisa", "long-password-three"),
            ("vainqueur", "long-password-two"),
            ("fidelia", "long-password-one"),
        ):
            self._login(username, password)
            self.assertEqual(self.client.get("/savings/1/edit").status_code, 404)
            response = self.client.post(
                "/savings/1/archive",
                data={"csrf_token": self._csrf()},
            )
            self.assertEqual(response.status_code, 302)
            self.assertNotIn(b">Archive</button>", self.client.get("/savings").data)
        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                status, deleted_at = connection.execute(
                    "SELECT status, deleted_at FROM savings WHERE id = 1"
                ).fetchone()
            finally:
                connection.close()
        self.assertEqual(status, "APPROVED")
        self.assertIsNone(deleted_at)

    def test_any_member_can_permanently_delete_archived_payment(self):
        self._record_savings()
        response = self.client.post(
            "/savings/1/archive",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(response.status_code, 302)
        archived_page = self.client.get("/savings?archived=1")
        self.assertIn(b">Delete</button>", archived_page.data)
        self.assertNotIn(b">Restore</button>", archived_page.data)
        self._login("fidelia", "long-password-one")
        archived_page = self.client.get("/savings?archived=1")
        self.assertIn(b">Delete</button>", archived_page.data)
        removed = self.client.post(
            "/savings/1/delete",
            data={"csrf_token": self._csrf()},
            follow_redirects=True,
        )
        self.assertIn(b"Archived payment permanently deleted", removed.data)
        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                self.assertIsNone(
                    connection.execute(
                        "SELECT id FROM savings WHERE id = 1"
                    ).fetchone()
                )
            finally:
                connection.close()

    def test_active_payment_cannot_be_permanently_deleted(self):
        self._record_savings()
        response = self.client.post(
            "/savings/1/delete",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(response.status_code, 404)
        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                self.assertIsNotNone(
                    connection.execute(
                        "SELECT id FROM savings WHERE id = 1"
                    ).fetchone()
                )
            finally:
                connection.close()

    def test_pending_savings_edit_returns_to_approval_and_approved_payment_is_locked(self):
        self._record_savings()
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

        self._login("elisa", "long-password-three")
        self.assertEqual(self.client.get("/savings/1/edit").status_code, 404)

    def test_members_can_archive_multiple_pending_payments_one_by_one(self):
        self._record_savings("50000")
        self._login("vainqueur", "long-password-two")
        self.client.post(
            "/savings",
            data={
                "csrf_token": self._csrf(),
                "amount": "25000",
                "paid_on": "2026-12-02",
                "note": "Second member payment",
            },
        )

        self._login("elisa", "long-password-three")
        response = self.client.post(
            "/savings/1/archive",
            data={"csrf_token": self._csrf()},
            follow_redirects=True,
        )
        self.assertIn(b"25,000 RWF", response.data)
        self.assertNotIn(b"50,000 RWF", response.data)
        self._login("vainqueur", "long-password-two")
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

    def test_only_fidelia_can_permanently_delete_activity_and_participant_links(self):
        self._login("fidelia", "long-password-one")
        created = self.client.post(
            "/activities",
            data={
                "csrf_token": self._csrf(),
                "activity_on": "2026-12-03",
                "description": "Activity to delete",
                "participants": [str(self.member_ids["elisa"])],
                "notes": "",
            },
            follow_redirects=True,
        )
        self.assertIn(b'href="/activities/1/edit"', created.data)
        self.assertIn(b'action="/activities/1/delete"', created.data)

        self._login("vainqueur", "long-password-two")
        self.assertNotIn(b'action="/activities/1/delete"', self.client.get("/activities").data)
        denied = self.client.post(
            "/activities/1/delete",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(denied.status_code, 403)

        self._login("fidelia", "long-password-one")
        deleted = self.client.post(
            "/activities/1/delete",
            data={"csrf_token": self._csrf()},
            follow_redirects=True,
        )
        self.assertIn(b"Activity permanently deleted.", deleted.data)
        self.assertNotIn(b"Activity to delete", deleted.data)
        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                self.assertIsNone(
                    connection.execute(
                        "SELECT id FROM activities WHERE id = 1"
                    ).fetchone()
                )
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM activity_members WHERE activity_id = 1"
                    ).fetchone()[0],
                    0,
                )
            finally:
                connection.close()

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

        response = self.client.post(
            "/outside-funds/1/archive",
            data={"csrf_token": self._csrf()},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(b"0 RWF", self.client.get("/outside-funds").data)
        self.assertIn(b"Community supporter", self.client.get("/outside-funds?archived=1").data)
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

    def test_only_approver_can_edit_archive_restore_and_delete_outside_funds(self):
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
        self.assertEqual(self.client.get("/outside-funds/1/edit").status_code, 200)

        self._login("fidelia", "long-password-one")
        active_page = self.client.get("/outside-funds")
        self.assertNotIn(b'href="/outside-funds/1/edit"', active_page.data)
        self.assertNotIn(b'action="/outside-funds/1/archive"', active_page.data)
        self.assertEqual(self.client.get("/outside-funds/1/edit").status_code, 403)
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
        self.assertEqual(
            self.client.post(
                "/outside-funds/1/archive",
                data={"csrf_token": self._csrf()},
            ).status_code,
            403,
        )

        self._login("vainqueur", "long-password-two")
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
        self.client.post(
            "/outside-funds/1/archive",
            data={"csrf_token": self._csrf()},
        )

        self._login("fidelia", "long-password-one")
        archived_page = self.client.get("/outside-funds?archived=1")
        self.assertNotIn(b'action="/outside-funds/1/restore"', archived_page.data)
        self.assertNotIn(b'action="/outside-funds/1/delete"', archived_page.data)
        self.assertEqual(
            self.client.post(
                "/outside-funds/1/restore",
                data={"csrf_token": self._csrf()},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                "/outside-funds/1/delete",
                data={"csrf_token": self._csrf()},
            ).status_code,
            403,
        )

        self._login("vainqueur", "long-password-two")
        self.assertIn(b'action="/outside-funds/1/restore"', self.client.get("/outside-funds?archived=1").data)
        self.assertIn(b'action="/outside-funds/1/delete"', self.client.get("/outside-funds?archived=1").data)
        self.client.post(
            "/outside-funds/1/restore",
            data={"csrf_token": self._csrf()},
        )
        self.client.post(
            "/outside-funds/1/archive",
            data={"csrf_token": self._csrf()},
        )
        deleted = self.client.post(
            "/outside-funds/1/delete",
            data={"csrf_token": self._csrf()},
            follow_redirects=True,
        )
        self.assertIn(b"Archived outside-fund entry permanently deleted.", deleted.data)
        self.assertNotIn(b"Updated source", deleted.data)
        with self.app.app_context():
            from flask import current_app

            connection = sqlite3.connect(current_app.config["DATABASE"])
            try:
                self.assertIsNone(
                    connection.execute(
                        "SELECT id FROM outside_funds WHERE id = 1"
                    ).fetchone()
                )
            finally:
                connection.close()

    def test_posts_without_csrf_token_are_rejected(self):
        response = self.client.post(
            "/login", data={"username": "fidelia", "password": "long-password-one"}
        )
        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
