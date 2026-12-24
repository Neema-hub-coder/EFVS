import tempfile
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
        token = self._csrf()
        return self.client.post(
            "/login",
            data={"csrf_token": token, "username": username, "password": password},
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
        self.assertIn(b"Approved savings total", dashboard.data)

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
        self._login("elisa", "long-password-three")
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
        self._login("elisa", "long-password-three")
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
        self._login("elisa", "long-password-three")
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
