import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app import create_app
from database import get_db


TOKEN_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


class PortalTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-key-not-for-production",
                "INSTANCE_PATH": self.temp_dir.name,
                "DATABASE": str(Path(self.temp_dir.name) / "test.sqlite3"),
                "SMTP_HOST": "",
                "SMTP_FROM": "",
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def token(self, client, path):
        response = client.get(path)
        match = TOKEN_RE.search(response.get_data(as_text=True))
        self.assertIsNotNone(match, path)
        return match.group(1)

    def create_admin(self):
        token = self.token(self.client, "/admin/setup")
        response = self.client.post(
            "/admin/setup",
            data={
                "csrf_token": token,
                "username": "admin-user",
                "password": "secure-test-password-2026",
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)

    def create_quiz(self, class_level="10th", duration=15):
        token = self.token(self.client, "/admin/quizzes/new")
        response = self.client.post(
            "/admin/quizzes/new",
            data={
                "csrf_token": token,
                "title": "Sample " + class_level + " test",
                "class_level": class_level,
                "duration_minutes": str(duration),
            },
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            quiz_id = get_db().execute(
                "SELECT id FROM quizzes ORDER BY id DESC LIMIT 1"
            ).fetchone()["id"]
        token = self.token(self.client, f"/admin/quizzes/{quiz_id}/edit")
        response = self.client.post(
            f"/admin/quizzes/{quiz_id}/questions",
            data={
                "csrf_token": token,
                "prompt": "What is 2 + 2?",
                "choice_a": "3",
                "choice_b": "4",
                "choice_c": "5",
                "choice_d": "6",
                "correct_choice": "B",
            },
        )
        self.assertEqual(response.status_code, 302)
        token = self.token(self.client, "/admin/quizzes")
        response = self.client.post(
            f"/admin/quizzes/{quiz_id}/publish",
            data={"csrf_token": token},
        )
        self.assertEqual(response.status_code, 302)
        return quiz_id

    def register_student(self, client, class_level="10th", email="student@example.com"):
        token = self.token(client, "/")
        return client.post(
            "/",
            data={
                "csrf_token": token,
                "full_name": "Aanya Sharma",
                "class_level": class_level,
                "mobile": "+91 98765 43210",
                "email": email,
                "school_name": "Northstar High School",
                "school_address": "12 Main Road, Pune",
            },
            follow_redirects=True,
        )

    def test_first_run_admin_is_single_and_password_is_hashed(self):
        self.create_admin()
        with self.app.app_context():
            row = get_db().execute("SELECT * FROM admins").fetchone()
            self.assertEqual(row["username"], "admin-user")
            self.assertNotEqual(row["password_hash"], "secure-test-password-2026")
        response = self.client.get("/admin/setup")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/admin/login", response.headers["Location"])

    def test_admin_routes_require_login_and_login_checks_password(self):
        anonymous = self.app.test_client()
        response = anonymous.get("/admin/dashboard")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/admin/login", response.headers["Location"])
        self.create_admin()

        login = self.app.test_client()
        token = self.token(login, "/admin/login")
        response = login.post(
            "/admin/login",
            data={"csrf_token": token, "username": "admin-user", "password": "wrong-password"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Incorrect username or password", response.data)
        token = TOKEN_RE.search(response.get_data(as_text=True)).group(1)
        response = login.post(
            "/admin/login",
            data={
                "csrf_token": token,
                "username": "admin-user",
                "password": "secure-test-password-2026",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Manage class tests", response.data)

    def test_registration_routes_to_class_quiz_and_hides_score_on_thanks_page(self):
        self.create_admin()
        quiz_id = self.create_quiz()
        student = self.app.test_client()
        response = self.register_student(student)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"What is 2 + 2?", response.data)

        with self.app.app_context():
            question_id = get_db().execute(
                "SELECT id FROM questions WHERE quiz_id = ?", (quiz_id,)
            ).fetchone()["id"]
        token = TOKEN_RE.search(response.get_data(as_text=True)).group(1)
        response = student.post(
            "/quiz/submit",
            data={"csrf_token": token, f"answer_{question_id}": "1"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Thank you for taking the test", response.data)
        self.assertNotIn(b"100%", response.data)
        with self.app.app_context():
            result = get_db().execute("SELECT * FROM attempts").fetchone()
            self.assertEqual(result["correct_count"], 1)
            self.assertEqual(result["accuracy"], 100)
            self.assertEqual(result["email_status"], "pending")

    def test_student_only_gets_quiz_assigned_to_their_class(self):
        self.create_admin()
        self.create_quiz(class_level="10th")
        student = self.app.test_client()
        response = self.register_student(student, class_level="12th", email="twelve@example.com")
        self.assertIn(b"There isn't a published test for class 12th yet", response.data)
        with self.app.app_context():
            self.assertEqual(get_db().execute("SELECT COUNT(*) FROM students").fetchone()[0], 1)
            self.assertEqual(get_db().execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)

    def test_duplicate_email_cannot_create_a_second_attempt(self):
        self.create_admin()
        self.create_quiz()
        student = self.app.test_client()
        self.register_student(student, email="duplicate@example.com")
        second = self.app.test_client()
        response = self.register_student(second, email="duplicate@example.com")
        self.assertEqual(response.status_code, 409)
        with self.app.app_context():
            self.assertEqual(get_db().execute("SELECT COUNT(*) FROM students").fetchone()[0], 1)
            self.assertEqual(get_db().execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 1)

    def test_admin_can_filter_results_by_accuracy_and_completion_time(self):
        self.create_admin()
        self.create_quiz()
        student = self.app.test_client()
        response = self.register_student(student)
        with self.app.app_context():
            question_id = get_db().execute("SELECT id FROM questions").fetchone()["id"]
        token = TOKEN_RE.search(response.get_data(as_text=True)).group(1)
        student.post(
            "/quiz/submit",
            data={"csrf_token": token, f"answer_{question_id}": "1"},
            follow_redirects=True,
        )
        response = self.client.get("/admin/results?min_accuracy=100&max_seconds=900&sort=accuracy")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"student@example.com", response.data)

    def test_smtp_success_marks_result_email_sent(self):
        self.create_admin()
        self.create_quiz()
        student = self.app.test_client()
        response = self.register_student(student)
        with self.app.app_context():
            question_id = get_db().execute("SELECT id FROM questions").fetchone()["id"]
        token = TOKEN_RE.search(response.get_data(as_text=True)).group(1)
        self.app.config.update(
            SMTP_HOST="smtp.test",
            SMTP_PORT=587,
            SMTP_FROM="results@example.test",
            SMTP_USERNAME="",
            SMTP_PASSWORD="",
            SMTP_USE_TLS=True,
        )
        with patch("app.smtplib.SMTP") as smtp_factory:
            student.post(
                "/quiz/submit",
                data={"csrf_token": token, f"answer_{question_id}": "1"},
                follow_redirects=True,
            )
        smtp_factory.assert_called_once()
        with self.app.app_context():
            result = get_db().execute("SELECT email_status FROM attempts").fetchone()
            self.assertEqual(result["email_status"], "sent")

    def test_expired_quiz_is_submitted_without_accepting_late_answers(self):
        self.create_admin()
        self.create_quiz(duration=1)
        student = self.app.test_client()
        self.register_student(student)
        with self.app.app_context():
            get_db().execute(
                "UPDATE attempts SET started_at = ?",
                ((datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat(),),
            )
        response = student.get("/quiz", follow_redirects=True)
        self.assertIn(b"Thank you for taking the test", response.data)
        with self.app.app_context():
            result = get_db().execute("SELECT * FROM attempts").fetchone()
            answer_count = get_db().execute("SELECT COUNT(*) FROM attempt_answers").fetchone()[0]
            self.assertEqual(result["correct_count"], 0)
            self.assertEqual(answer_count, 0)
            self.assertIsNotNone(result["submitted_at"])

    def test_invalid_email_template_does_not_lose_quiz_result(self):
        self.create_admin()
        self.create_quiz()
        student = self.app.test_client()
        response = self.register_student(student)
        with self.app.app_context():
            question_id = get_db().execute("SELECT id FROM questions").fetchone()["id"]
            get_db().execute("UPDATE email_templates SET body = ? WHERE id = 1", ("{",))
        self.app.config.update(SMTP_HOST="smtp.test", SMTP_FROM="results@example.test")
        token = TOKEN_RE.search(response.get_data(as_text=True)).group(1)
        response = student.post(
            "/quiz/submit",
            data={"csrf_token": token, f"answer_{question_id}": "1"},
            follow_redirects=True,
        )
        self.assertIn(b"Thank you for taking the test", response.data)
        with self.app.app_context():
            result = get_db().execute("SELECT * FROM attempts").fetchone()
            self.assertEqual(result["correct_count"], 1)
            self.assertEqual(result["email_status"], "failed")
            self.assertIn("Invalid result email template", result["email_error"])


if __name__ == "__main__":
    unittest.main()
