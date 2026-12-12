import re
import os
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

    def test_landing_page_reveals_registration_link(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"YOUR NEXT", response.data)
        self.assertIn(b"mission-intro", response.data)
        self.assertIn(b"mission-skip", response.data)
        self.assertIn(b"MISSION 01 / 06", response.data)
        self.assertIn(b'href="#bit-rocket"', response.data)
        self.assertIn(b"HOW IT WORKS", response.data)
        self.assertIn(b"SCOPE Review", response.data)
        self.assertIn(b"Does taking the test guarantee admission?", response.data)
        self.assertIn(b"/register", response.data)
        self.assertNotIn(b"01 / THE ASSESSMENT", response.data)
        self.assertNotIn(b"Choose your level", response.data)
        self.assertIn(b"SCOPE", response.data)
        self.assertIn(b"/static/scope-logo.png", response.data)
        self.assertIn(b"SCOPE by Ballarpur Institute of Technology", response.data)
        self.assertNotIn(b"Admissions Assessment", response.data)
        self.assertIn(b"https://www.bitedu.co.in/", response.data)
        self.assertNotIn(b"Admin Portal", response.data)
        self.assertIn(b"Developed by SynoraAI Labs", response.data)
        self.assertIn(b"Student Competency &amp; Potential Evaluation", response.data)
        self.assertNotIn(b"Student Assessment Portal", response.data)
        self.assertNotIn(b"Student Login", response.data)
        self.assertIn(b"KNOW", response.data)
        self.assertIn(b"YOUR", response.data)
        self.assertIn(b"POTENTIAL", response.data)
        self.assertNotIn(b"10 / 12", response.data)
        self.assertNotIn(b"ASSESSMENT OPEN", response.data)
        self.assertIn(b"understanding your competency", response.data)
        response = self.client.get("/register")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Student information", response.data)

    def test_relative_instance_and_database_paths_are_normalized(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            previous_cwd = os.getcwd()
            os.chdir(temp_dir)
            try:
                app = create_app(
                    {
                        "TESTING": True,
                        "SECRET_KEY": "test-key-not-for-production",
                        "INSTANCE_PATH": "instance",
                        "DATABASE": "instance/test.sqlite3",
                    }
                )
                self.assertTrue(Path(app.config["DATABASE"]).is_absolute())
                self.assertTrue(Path(app.instance_path).is_absolute())
                self.assertEqual(
                    Path(app.config["DATABASE"]),
                    Path(temp_dir).resolve() / "instance" / "test.sqlite3",
                )
            finally:
                os.chdir(previous_cwd)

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
        token = self.token(client, "/register")
        return client.post(
            "/",
            data={
                "csrf_token": token,
                "full_name": "Aanya Sharma",
                "class_level": class_level,
                "mobile": "9876543210",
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
        self.assertIn(b"1/1", response.data)
        self.assertIn(b"100.00%", response.data)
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

    def test_mobile_number_must_contain_exactly_ten_digits(self):
        token = self.token(self.client, "/register")
        response = self.client.post(
            "/",
            data={
                "csrf_token": token,
                "full_name": "Test Student",
                "class_level": "10th",
                "mobile": "98765",
                "email": "ten-digit@example.com",
                "school_name": "Test School",
                "school_address": "Test Address",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"10-digit mobile number", response.data)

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

    def test_duplicate_student_information_is_rejected(self):
        token = self.token(self.client, "/register")
        first = self.client.post(
            "/",
            data={
                "csrf_token": token,
                "full_name": "Identical Student",
                "class_level": "10th",
                "mobile": "9000000001",
                "email": "identical-one@example.com",
                "school_name": "Identical School",
                "school_address": "Identical Address",
            },
        )
        self.assertIn(first.status_code, (302, 409))

        token = self.token(self.app.test_client(), "/register")
        second = self.app.test_client()
        token = self.token(second, "/register")
        response = second.post(
            "/",
            data={
                "csrf_token": token,
                "full_name": "Identical Student",
                "class_level": "10th",
                "mobile": "9000000002",
                "email": "identical-two@example.com",
                "school_name": "Identical School",
                "school_address": "Identical Address",
            },
        )
        self.assertEqual(response.status_code, 409)

    def test_duplicate_submission_does_not_double_count_or_change_answers(self):
        self.create_admin()
        quiz_id = self.create_quiz()
        student = self.app.test_client()
        response = self.register_student(student)
        with self.app.app_context():
            question_id = get_db().execute(
                "SELECT id FROM questions WHERE quiz_id = ?", (quiz_id,)
            ).fetchone()["id"]
        token = TOKEN_RE.search(response.get_data(as_text=True)).group(1)
        student.post(
            "/quiz/submit",
            data={"csrf_token": token, f"answer_{question_id}": "1"},
        )
        student.post(
            "/quiz/submit",
            data={"csrf_token": token, f"answer_{question_id}": "0"},
        )
        with self.app.app_context():
            result = get_db().execute("SELECT * FROM attempts").fetchone()
            answer_count = get_db().execute("SELECT COUNT(*) FROM attempt_answers").fetchone()[0]
            self.assertEqual(result["correct_count"], 1)
            self.assertEqual(answer_count, 1)

    def test_student_routes_are_protected_in_admin_directory(self):
        anonymous = self.app.test_client()
        students_response = anonymous.get("/admin/students")
        detail_response = anonymous.get("/admin/students/1")
        self.assertEqual(students_response.status_code, 302)
        self.assertIn("/admin/login", students_response.headers["Location"])
        self.assertEqual(detail_response.status_code, 302)
        self.assertIn("/admin/login", detail_response.headers["Location"])

    def test_admin_can_filter_results_by_name_score_grade_and_fastest(self):
        self.create_admin()
        quiz_id = self.create_quiz()
        student = self.app.test_client()
        response = self.register_student(student)
        with self.app.app_context():
            question_id = get_db().execute(
                "SELECT id FROM questions WHERE quiz_id = ?", (quiz_id,)
            ).fetchone()["id"]
        token = TOKEN_RE.search(response.get_data(as_text=True)).group(1)
        student.post(
            "/quiz/submit",
            data={"csrf_token": token, f"answer_{question_id}": "1"},
            follow_redirects=True,
        )
        response = self.client.get(
            "/admin/results",
            query_string={
                "student_name": "Aanya",
                "class_level": "10th",
                "min_score": "1",
                "max_score": "1",
                "sort": "fastest",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Aanya Sharma", response.data)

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
        self.assertIn(b"9876543210", response.data)
        self.assertIn(b"Northstar High School", response.data)

    def test_admin_can_search_and_view_complete_student_record(self):
        self.create_admin()
        student = self.app.test_client()
        self.register_student(student)
        response = self.client.get("/admin/students?search=Northstar")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Aanya Sharma", response.data)
        self.assertIn(b"9876543210", response.data)
        with self.app.app_context():
            student_id = get_db().execute("SELECT id FROM students").fetchone()["id"]
        response = self.client.get(f"/admin/students/{student_id}")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"12 Main Road, Pune", response.data)
        self.assertIn(b"No test attempts yet", response.data)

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
