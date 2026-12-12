import hmac
import json
import os
import re
import secrets
import smtplib
import sqlite3
from datetime import datetime, timezone
from email.message import EmailMessage
from functools import wraps
from pathlib import Path

from flask import (
    Flask,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from database import get_db, init_app as init_database


ROOT = Path(__file__).resolve().parent
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^[0-9]{10}$")
CLASSES = ("10th", "12th")
CHOICE_LABELS = ("A", "B", "C", "D")


class SafeTemplateValues(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def _secret_key(instance_path):
    configured = os.environ.get("FLASK_SECRET_KEY")
    if configured:
        return configured
    key_path = Path(instance_path) / "secret_key"
    key_path.parent.mkdir(parents=True, exist_ok=True)
    if key_path.exists():
        return key_path.read_text(encoding="utf-8").strip()
    value = secrets.token_hex(32)
    key_path.write_text(value, encoding="utf-8")
    return value


def create_app(test_config=None):
    settings = test_config or {}
    instance_path = Path(settings.get("INSTANCE_PATH", ROOT / "instance"))
    if not instance_path.is_absolute():
        instance_path = Path.cwd() / instance_path
    instance_path = instance_path.resolve()
    database_path = Path(settings.get("DATABASE", instance_path / "students.sqlite3"))
    if not database_path.is_absolute():
        database_path = Path.cwd() / database_path
    database_path = database_path.resolve()
    database_path.parent.mkdir(parents=True, exist_ok=True)
    app = Flask(__name__, instance_path=str(instance_path))
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    configured_secret = settings.get("SECRET_KEY")
    app.config.from_mapping(
        SECRET_KEY=configured_secret or _secret_key(app.instance_path),
        DATABASE=str(database_path),
        SMTP_HOST=os.environ.get("SMTP_HOST", ""),
        SMTP_PORT=int(os.environ.get("SMTP_PORT", "587")),
        SMTP_USERNAME=os.environ.get("SMTP_USERNAME", ""),
        SMTP_PASSWORD=os.environ.get("SMTP_PASSWORD", ""),
        SMTP_FROM=os.environ.get("SMTP_FROM", ""),
        SMTP_USE_TLS=os.environ.get("SMTP_USE_TLS", "true").lower() == "true",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    if settings:
        app.config.update(settings)
    final_database_path = Path(app.config["DATABASE"])
    if not final_database_path.is_absolute():
        final_database_path = Path.cwd() / final_database_path
    final_database_path = final_database_path.resolve()
    final_database_path.parent.mkdir(parents=True, exist_ok=True)
    app.config["DATABASE"] = str(final_database_path)
    app.config["SESSION_COOKIE_SECURE"] = (
        os.environ.get("SESSION_COOKIE_SECURE", "false").lower() == "true"
    )
    init_database(app)

    @app.before_request
    def protect_post_requests():
        if request.method == "POST":
            submitted = request.form.get("csrf_token", "")
            expected = session.get("_csrf_token", "")
            if not submitted or not expected or not hmac.compare_digest(submitted, expected):
                abort(400, description="The form expired. Reload the page and try again.")

    @app.context_processor
    def template_context():
        return {"csrf_token": csrf_token, "admin_logged_in": session.get("admin_id") == 1}

    @app.cli.command("init-db")
    def init_db_command():
        from database import init_db

        init_db()
        print("Database initialized.")

    @app.get("/")
    def register():
        return render_template("landing.html")

    @app.get("/register")
    def student_register():
        if session.get("student_id"):
            return redirect(url_for("start_quiz"))
        return render_template("register.html")

    @app.post("/")
    def submit_registration():
        values = {
            "full_name": request.form.get("full_name", "").strip(),
            "class_level": request.form.get("class_level", "").strip(),
            "mobile": request.form.get("mobile", "").strip(),
            "email": request.form.get("email", "").strip().lower(),
            "school_name": request.form.get("school_name", "").strip(),
            "school_address": request.form.get("school_address", "").strip(),
        }
        errors = validate_student(values)
        if errors:
            for error in errors:
                flash(error, "error")
            return render_template("register.html", values=values), 400

        db = get_db()
        existing = db.execute(
            """
            SELECT id FROM students
            WHERE email = ?
               OR mobile = ?
               OR (full_name = ? AND class_level = ? AND school_name = ? AND school_address = ?)
            LIMIT 1
            """,
            (
                values["email"],
                values["mobile"],
                values["full_name"],
                values["class_level"],
                values["school_name"],
                values["school_address"],
            ),
        ).fetchone()
        if existing is not None:
            flash("This student is already registered. Duplicate registrations are not accepted.", "error")
            return render_template("register.html", values=values), 409
        try:
            cursor = db.execute(
                """
                INSERT INTO students
                    (full_name, class_level, mobile, email, school_name, school_address)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                tuple(values[key] for key in (
                    "full_name", "class_level", "mobile", "email",
                    "school_name", "school_address",
                )),
            )
        except sqlite3.IntegrityError:
            flash("This email address is already registered.", "error")
            return render_template("register.html", values=values), 409

        session.clear()
        session["student_id"] = cursor.lastrowid
        return redirect(url_for("start_quiz"))

    @app.get("/quiz/start")
    def start_quiz():
        student = current_student()
        if student is None:
            flash("Please enter your student information first.", "error")
            return redirect(url_for("register"))
        quiz = get_db().execute(
            "SELECT * FROM quizzes WHERE class_level = ? AND is_published = 1",
            (student["class_level"],),
        ).fetchone()
        if quiz is None:
            return render_template("no_quiz.html", student=student)

        db = get_db()
        attempt = db.execute(
            "SELECT * FROM attempts WHERE quiz_id = ? AND student_id = ?",
            (quiz["id"], student["id"]),
        ).fetchone()
        if attempt:
            if attempt["submitted_at"]:
                session.pop("attempt_id", None)
                session.pop("student_id", None)
                return redirect(url_for("thanks"))
            session["attempt_id"] = attempt["id"]
            return redirect(url_for("take_quiz"))

        started = datetime.now(timezone.utc)
        cursor = db.execute(
            "INSERT INTO attempts (quiz_id, student_id, started_at) VALUES (?, ?, ?)",
            (quiz["id"], student["id"], started.isoformat(timespec="seconds")),
        )
        session["attempt_id"] = cursor.lastrowid
        return redirect(url_for("take_quiz"))

    @app.get("/quiz")
    def take_quiz():
        attempt = current_attempt()
        if attempt is None:
            flash("There is no active quiz attempt. Register to begin.", "error")
            return redirect(url_for("register"))
        if attempt["submitted_at"]:
            session["thanks_attempt_id"] = attempt["id"]
            return redirect(url_for("thanks"))

        db = get_db()
        quiz = db.execute("SELECT * FROM quizzes WHERE id = ?", (attempt["quiz_id"],)).fetchone()
        questions = db.execute(
            "SELECT * FROM questions WHERE quiz_id = ? ORDER BY position, id",
            (quiz["id"],),
        ).fetchall()
        started = datetime.fromisoformat(attempt["started_at"])
        deadline = started.timestamp() + quiz["duration_minutes"] * 60
        now = datetime.now(timezone.utc).timestamp()
        if now >= deadline:
            finish_attempt(attempt, quiz, questions, timed_out=True)
            session["thanks_attempt_id"] = attempt["id"]
            session.pop("attempt_id", None)
            session.pop("student_id", None)
            return redirect(url_for("thanks"))
        return render_template(
            "quiz.html",
            quiz=quiz,
            questions=[dict(q, choices=json.loads(q["choices_json"])) for q in questions],
            seconds_left=max(1, int(deadline - now)),
        )

    @app.post("/quiz/submit")
    def submit_quiz():
        attempt = current_attempt()
        if attempt is None:
            abort(403)
        if attempt["submitted_at"]:
            return redirect(url_for("thanks"))
        db = get_db()
        quiz = db.execute("SELECT * FROM quizzes WHERE id = ?", (attempt["quiz_id"],)).fetchone()
        questions = db.execute(
            "SELECT * FROM questions WHERE quiz_id = ? ORDER BY position, id",
            (quiz["id"],),
        ).fetchall()
        started = datetime.fromisoformat(attempt["started_at"])
        timed_out = datetime.now(timezone.utc).timestamp() >= (
            started.timestamp() + quiz["duration_minutes"] * 60
        )
        finish_attempt(attempt, quiz, questions, timed_out=timed_out)
        session["thanks_attempt_id"] = attempt["id"]
        session.pop("attempt_id", None)
        session.pop("student_id", None)
        return redirect(url_for("thanks"))

    @app.get("/thanks")
    def thanks():
        attempt_id = session.pop("thanks_attempt_id", None)
        result = None
        if attempt_id:
            result = get_db().execute(
                """
                SELECT a.correct_count, a.question_count, a.accuracy, a.elapsed_seconds,
                       s.full_name, q.title AS quiz_title
                FROM attempts a
                JOIN students s ON s.id = a.student_id
                JOIN quizzes q ON q.id = a.quiz_id
                WHERE a.id = ? AND a.submitted_at IS NOT NULL
                """,
                (attempt_id,),
            ).fetchone()
        return render_template("thanks.html", result=result)

    @app.get("/admin")
    def admin_home():
        if admin_exists():
            return redirect(url_for("admin_dashboard"))
        return redirect(url_for("admin_setup"))

    @app.route("/admin/setup", methods=["GET", "POST"])
    def admin_setup():
        if admin_exists():
            return redirect(url_for("admin_login"))
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            if len(username) < 3 or len(username) > 80:
                flash("Choose a username between 3 and 80 characters.", "error")
            elif len(password) < 12:
                flash("Choose a password with at least 12 characters.", "error")
            else:
                try:
                    get_db().execute(
                        "INSERT INTO admins (id, username, password_hash) VALUES (1, ?, ?)",
                        (username, generate_password_hash(password)),
                    )
                except sqlite3.IntegrityError:
                    flash("Admin setup has already been completed.", "error")
                    return redirect(url_for("admin_login"))
                session.clear()
                session["admin_id"] = 1
                flash("Admin account created.", "success")
                return redirect(url_for("admin_dashboard"))
        return render_template("admin_setup.html")

    @app.route("/admin/login", methods=["GET", "POST"])
    def admin_login():
        if not admin_exists():
            return redirect(url_for("admin_setup"))
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            admin = get_db().execute(
                "SELECT * FROM admins WHERE username = ?", (username,)
            ).fetchone()
            if admin is None or not check_password_hash(admin["password_hash"], password):
                flash("Incorrect username or password.", "error")
            else:
                session.clear()
                session["admin_id"] = admin["id"]
                return redirect(url_for("admin_dashboard"))
        return render_template("admin_login.html")

    @app.post("/admin/logout")
    @admin_required
    def admin_logout():
        session.clear()
        return redirect(url_for("admin_login"))

    @app.get("/admin/dashboard")
    @admin_required
    def admin_dashboard():
        db = get_db()
        stats = {
            "students": db.execute("SELECT COUNT(*) FROM students").fetchone()[0],
            "quizzes": db.execute("SELECT COUNT(*) FROM quizzes").fetchone()[0],
            "attempts": db.execute(
                "SELECT COUNT(*) FROM attempts WHERE submitted_at IS NOT NULL"
            ).fetchone()[0],
        }
        return render_template("admin_dashboard.html", stats=stats)

    @app.get("/admin/students")
    @admin_required
    def admin_students():
        db = get_db()
        class_level = request.args.get("class_level", "")
        search = request.args.get("search", "").strip()
        filters = []
        params = []
        if class_level in CLASSES:
            filters.append("class_level = ?")
            params.append(class_level)
        if search:
            filters.append(
                "(full_name LIKE ? OR email LIKE ? OR mobile LIKE ? OR school_name LIKE ?)"
            )
            pattern = f"%{search}%"
            params.extend((pattern, pattern, pattern, pattern))
        where = "WHERE " + " AND ".join(filters) if filters else ""
        students = db.execute(
            f"""
            SELECT s.*,
                   COUNT(a.id) AS attempt_count,
                   SUM(CASE WHEN a.submitted_at IS NOT NULL THEN 1 ELSE 0 END) AS completed_count
            FROM students s
            LEFT JOIN attempts a ON a.student_id = s.id
            {where}
            GROUP BY s.id
            ORDER BY s.registered_at DESC
            """,
            params,
        ).fetchall()
        return render_template(
            "admin_students.html",
            students=students,
            filters={"class_level": class_level, "search": search},
        )

    @app.get("/admin/students/<int:student_id>")
    @admin_required
    def admin_student_detail(student_id):
        db = get_db()
        student = db.execute(
            "SELECT * FROM students WHERE id = ?", (student_id,)
        ).fetchone()
        if student is None:
            abort(404)
        attempts = db.execute(
            """
            SELECT a.*, q.title AS quiz_title
            FROM attempts a
            JOIN quizzes q ON q.id = a.quiz_id
            WHERE a.student_id = ?
            ORDER BY COALESCE(a.submitted_at, a.started_at) DESC
            """,
            (student_id,),
        ).fetchall()
        return render_template(
            "admin_student_detail.html",
            student=student,
            attempts=attempts,
        )

    @app.get("/admin/quizzes")
    @admin_required
    def admin_quizzes():
        quizzes = get_db().execute(
            """
            SELECT q.*, COUNT(DISTINCT questions.id) AS question_count,
                   COUNT(DISTINCT attempts.id) AS attempt_count
            FROM quizzes q
            LEFT JOIN questions ON questions.quiz_id = q.id
            LEFT JOIN attempts ON attempts.quiz_id = q.id
            GROUP BY q.id
            ORDER BY q.created_at DESC
            """
        ).fetchall()
        return render_template("admin_quizzes.html", quizzes=quizzes)

    @app.route("/admin/quizzes/new", methods=["GET", "POST"])
    @admin_required
    def create_quiz():
        if request.method == "POST":
            title = request.form.get("title", "").strip()
            class_level = request.form.get("class_level", "")
            duration = parse_int(request.form.get("duration_minutes"))
            if not title or len(title) > 160:
                flash("Enter a quiz title (up to 160 characters).", "error")
            elif class_level not in CLASSES:
                flash("Choose class 10th or 12th.", "error")
            elif duration is None or not 1 <= duration <= 600:
                flash("Set a time limit from 1 to 600 minutes.", "error")
            else:
                cursor = get_db().execute(
                    "INSERT INTO quizzes (title, class_level, duration_minutes) VALUES (?, ?, ?)",
                    (title, class_level, duration),
                )
                return redirect(url_for("edit_quiz", quiz_id=cursor.lastrowid))
        return render_template("quiz_form.html", quiz=None)

    @app.route("/admin/quizzes/<int:quiz_id>/edit", methods=["GET", "POST"])
    @admin_required
    def edit_quiz(quiz_id):
        db = get_db()
        quiz = get_quiz_or_404(quiz_id)
        if quiz_has_attempts(quiz_id):
            flash("This quiz has attempts and its questions/settings are locked.", "error")
            return redirect(url_for("admin_quizzes"))
        if quiz["is_published"]:
            flash("Unpublish the quiz before editing it.", "error")
            return redirect(url_for("admin_quizzes"))
        if request.method == "POST":
            title = request.form.get("title", "").strip()
            class_level = request.form.get("class_level", "")
            duration = parse_int(request.form.get("duration_minutes"))
            if not title or len(title) > 160:
                flash("Enter a quiz title (up to 160 characters).", "error")
            elif class_level not in CLASSES:
                flash("Choose class 10th or 12th.", "error")
            elif duration is None or not 1 <= duration <= 600:
                flash("Set a time limit from 1 to 600 minutes.", "error")
            else:
                db.execute(
                    """
                    UPDATE quizzes SET title = ?, class_level = ?, duration_minutes = ?,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ?
                    """,
                    (title, class_level, duration, quiz_id),
                )
                flash("Quiz settings saved.", "success")
                return redirect(url_for("edit_quiz", quiz_id=quiz_id))
        questions = db.execute(
            "SELECT * FROM questions WHERE quiz_id = ? ORDER BY position, id",
            (quiz_id,),
        ).fetchall()
        return render_template("quiz_form.html", quiz=quiz, questions=questions)

    @app.post("/admin/quizzes/<int:quiz_id>/questions")
    @admin_required
    def add_question(quiz_id):
        quiz = get_quiz_or_404(quiz_id)
        if quiz["is_published"] or quiz_has_attempts(quiz_id):
            abort(409, description="Unpublish a quiz with no attempts before changing questions.")
        prompt = request.form.get("prompt", "").strip()
        choices = [request.form.get(f"choice_{label.lower()}", "").strip() for label in CHOICE_LABELS]
        correct = request.form.get("correct_choice", "")
        if not prompt or len(prompt) > 1000:
            flash("Enter a question (up to 1000 characters).", "error")
        elif any(not choice or len(choice) > 500 for choice in choices):
            flash("Enter all four answer choices (up to 500 characters each).", "error")
        elif correct not in CHOICE_LABELS:
            flash("Select the correct answer.", "error")
        else:
            db = get_db()
            position = db.execute(
                "SELECT COALESCE(MAX(position), 0) + 1 FROM questions WHERE quiz_id = ?",
                (quiz_id,),
            ).fetchone()[0]
            db.execute(
                """
                INSERT INTO questions (quiz_id, prompt, choices_json, correct_choice, position)
                VALUES (?, ?, ?, ?, ?)
                """,
                (quiz_id, prompt, json.dumps(choices), CHOICE_LABELS.index(correct), position),
            )
            flash("Question added.", "success")
        return redirect(url_for("edit_quiz", quiz_id=quiz_id))

    @app.post("/admin/quizzes/<int:quiz_id>/questions/<int:question_id>/delete")
    @admin_required
    def delete_question(quiz_id, question_id):
        quiz = get_quiz_or_404(quiz_id)
        if quiz["is_published"] or quiz_has_attempts(quiz_id):
            abort(409, description="Unpublish a quiz with no attempts before changing questions.")
        get_db().execute(
            "DELETE FROM questions WHERE id = ? AND quiz_id = ?", (question_id, quiz_id)
        )
        return redirect(url_for("edit_quiz", quiz_id=quiz_id))

    @app.post("/admin/quizzes/<int:quiz_id>/publish")
    @admin_required
    def toggle_publish(quiz_id):
        quiz = get_quiz_or_404(quiz_id)
        db = get_db()
        if quiz["is_published"]:
            db.execute("UPDATE quizzes SET is_published = 0 WHERE id = ?", (quiz_id,))
            flash("Quiz unpublished.", "success")
        else:
            question_count = db.execute(
                "SELECT COUNT(*) FROM questions WHERE quiz_id = ?", (quiz_id,)
            ).fetchone()[0]
            if question_count == 0:
                flash("Add at least one MCQ before publishing.", "error")
            else:
                published = db.execute(
                    "SELECT title FROM quizzes WHERE class_level = ? AND is_published = 1",
                    (quiz["class_level"],),
                ).fetchone()
                if published:
                    flash(
                        f"Unpublish “{published['title']}” before publishing another "
                        f"quiz for class {quiz['class_level']}.",
                        "error",
                    )
                else:
                    db.execute("UPDATE quizzes SET is_published = 1 WHERE id = ?", (quiz_id,))
                    flash("Quiz published for class " + quiz["class_level"] + ".", "success")
        return redirect(url_for("admin_quizzes"))

    @app.get("/admin/results")
    @admin_required
    def admin_results():
        db = get_db()
        filters = []
        params = []
        student_name = request.args.get("student_name", "").strip()
        class_level = request.args.get("class_level", "")
        quiz_id = parse_int(request.args.get("quiz_id"))
        min_score = parse_int(request.args.get("min_score"))
        max_score = parse_int(request.args.get("max_score"))
        min_accuracy = parse_float(request.args.get("min_accuracy"))
        max_seconds = parse_int(request.args.get("max_seconds"))
        sort = request.args.get("sort", "recent")
        if student_name:
            filters.append("s.full_name LIKE ?")
            params.append(f"%{student_name}%")
        if class_level in CLASSES:
            filters.append("s.class_level = ?")
            params.append(class_level)
        if quiz_id:
            filters.append("a.quiz_id = ?")
            params.append(quiz_id)
        if min_score is not None and min_score >= 0:
            filters.append("a.correct_count >= ?")
            params.append(min_score)
        if max_score is not None and max_score >= 0:
            filters.append("a.correct_count <= ?")
            params.append(max_score)
        if min_accuracy is not None and 0 <= min_accuracy <= 100:
            filters.append("a.accuracy >= ?")
            params.append(min_accuracy)
        if max_seconds is not None and max_seconds > 0:
            filters.append("a.elapsed_seconds <= ?")
            params.append(max_seconds)
        where = "WHERE a.submitted_at IS NOT NULL"
        if filters:
            where += " AND " + " AND ".join(filters)
        ordering = {
            "accuracy": "a.accuracy DESC, a.elapsed_seconds ASC",
            "fastest": "a.elapsed_seconds ASC, a.accuracy DESC",
            "recent": "a.submitted_at DESC",
        }.get(sort, "a.submitted_at DESC")
        rows = db.execute(
            f"""
            SELECT a.*, s.full_name, s.email, s.mobile, s.school_name,
                   s.school_address, s.class_level, q.title AS quiz_title
            FROM attempts a
            JOIN students s ON s.id = a.student_id
            JOIN quizzes q ON q.id = a.quiz_id
            {where}
            ORDER BY {ordering}
            """,
            params,
        ).fetchall()
        quizzes = db.execute("SELECT id, title, class_level FROM quizzes ORDER BY title").fetchall()
        return render_template(
            "admin_results.html",
            results=rows,
            quizzes=quizzes,
            filters={
                "student_name": student_name,
                "class_level": class_level,
                "quiz_id": request.args.get("quiz_id", ""),
                "min_score": request.args.get("min_score", ""),
                "max_score": request.args.get("max_score", ""),
                "min_accuracy": request.args.get("min_accuracy", ""),
                "max_seconds": request.args.get("max_seconds", ""),
                "sort": sort,
            },
        )

    @app.route("/admin/email-template", methods=["GET", "POST"])
    @admin_required
    def edit_email_template():
        db = get_db()
        template_row = db.execute(
            "SELECT body FROM email_templates WHERE id = 1"
        ).fetchone()
        if request.method == "POST":
            body = request.form.get("body", "").strip()
            if not body or len(body) > 10000:
                flash("Enter an email template up to 10,000 characters.", "error")
            else:
                db.execute("UPDATE email_templates SET body = ? WHERE id = 1", (body,))
                flash("Email template saved.", "success")
                return redirect(url_for("edit_email_template"))
        return render_template(
            "email_template.html",
            body=request.form.get("body", template_row["body"]),
        )

    @app.post("/admin/results/<int:attempt_id>/resend")
    @admin_required
    def resend_result(attempt_id):
        attempt = get_db().execute(
            "SELECT id, submitted_at FROM attempts WHERE id = ?", (attempt_id,)
        ).fetchone()
        if attempt is None or not attempt["submitted_at"]:
            abort(404)
        send_result_email(app, attempt_id)
        return redirect(url_for("admin_results"))

    return app


def csrf_token():
    if "_csrf_token" not in session:
        session["_csrf_token"] = secrets.token_urlsafe(32)
    return session["_csrf_token"]


def validate_student(values):
    errors = []
    if not values["full_name"] or len(values["full_name"]) > 120:
        errors.append("Enter your full name (up to 120 characters).")
    if values["class_level"] not in CLASSES:
        errors.append("Choose class 10th or 12th.")
    if not PHONE_RE.fullmatch(values["mobile"]):
        errors.append("Enter a 10-digit mobile number.")
    if len(values["email"]) > 254 or not EMAIL_RE.fullmatch(values["email"]):
        errors.append("Enter a valid email address.")
    if not values["school_name"] or len(values["school_name"]) > 200:
        errors.append("Enter your school name (up to 200 characters).")
    if not values["school_address"] or len(values["school_address"]) > 1000:
        errors.append("Enter your school address (up to 1000 characters).")
    return errors


def current_student():
    student_id = session.get("student_id")
    if not student_id:
        return None
    return get_db().execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()


def current_attempt():
    attempt_id = session.get("attempt_id")
    student_id = session.get("student_id")
    if not attempt_id or not student_id:
        return None
    return get_db().execute(
        "SELECT * FROM attempts WHERE id = ? AND student_id = ?",
        (attempt_id, student_id),
    ).fetchone()


def finish_attempt(attempt, quiz, questions, timed_out=False):
    db = get_db()
    now = datetime.now(timezone.utc)
    started = datetime.fromisoformat(attempt["started_at"])
    limit_seconds = quiz["duration_minutes"] * 60
    elapsed = max(0, min(int((now - started).total_seconds()), limit_seconds))
    correct_count = 0
    submitted = {}
    if not timed_out:
        for question in questions:
            value = request.form.get(f"answer_{question['id']}", "")
            if value in ("0", "1", "2", "3"):
                selected = int(value)
                submitted[question["id"]] = selected
                if selected == question["correct_choice"]:
                    correct_count += 1
    question_count = len(questions)
    accuracy = round((correct_count / question_count) * 100, 2) if question_count else 0
    db.execute("BEGIN IMMEDIATE")
    try:
        saved = db.execute(
            "SELECT submitted_at FROM attempts WHERE id = ?", (attempt["id"],)
        ).fetchone()
        if saved is None or saved["submitted_at"] is not None:
            db.commit()
            return
        for question_id, choice in submitted.items():
            db.execute(
                "INSERT INTO attempt_answers (attempt_id, question_id, selected_choice) VALUES (?, ?, ?)",
                (attempt["id"], question_id, choice),
            )
        db.execute(
            """
            UPDATE attempts
            SET submitted_at = ?, elapsed_seconds = ?, correct_count = ?,
                question_count = ?, accuracy = ?, email_status = 'pending'
            WHERE id = ? AND submitted_at IS NULL
            """,
            (
                now.isoformat(timespec="seconds"),
                elapsed,
                correct_count,
                question_count,
                accuracy,
                attempt["id"],
            ),
        )
        db.commit()
    except sqlite3.Error:
        db.rollback()
        raise
    send_result_email(current_app._get_current_object(), attempt["id"])


def send_result_email(app, attempt_id):
    with app.app_context():
        db = get_db()
        result = db.execute(
            """
            SELECT a.*, s.full_name, s.email, q.title AS quiz_title
            FROM attempts a
            JOIN students s ON s.id = a.student_id
            JOIN quizzes q ON q.id = a.quiz_id
            WHERE a.id = ? AND a.submitted_at IS NOT NULL
            """,
            (attempt_id,),
        ).fetchone()
        if result is None:
            return
        if not all(
            app.config.get(key)
            for key in ("SMTP_HOST", "SMTP_FROM")
        ):
            db.execute(
                "UPDATE attempts SET email_status = 'pending', email_error = ? WHERE id = ?",
                ("SMTP_HOST and SMTP_FROM must be configured.", attempt_id),
            )
            return
        body = db.execute(
            "SELECT body FROM email_templates WHERE id = 1"
        ).fetchone()["body"]
        values = SafeTemplateValues(
            student_name=result["full_name"],
            quiz_title=result["quiz_title"],
            correct_count=result["correct_count"],
            question_count=result["question_count"],
            accuracy=f"{result['accuracy']:.2f}".rstrip("0").rstrip("."),
            elapsed_seconds=result["elapsed_seconds"],
        )
        try:
            rendered_body = body.format_map(values)
        except ValueError as error:
            db.execute(
                "UPDATE attempts SET email_status = 'failed', email_error = ? WHERE id = ?",
                ("Invalid result email template: " + str(error)[:450], attempt_id),
            )
            app.logger.error("Invalid result email template for attempt %s: %s", attempt_id, error)
            return
        message = EmailMessage()
        message["Subject"] = "Your quiz result: " + result["quiz_title"]
        message["From"] = app.config["SMTP_FROM"]
        message["To"] = result["email"]
        message.set_content(rendered_body)
        try:
            with smtplib.SMTP(
                app.config["SMTP_HOST"], app.config["SMTP_PORT"], timeout=15
            ) as smtp:
                smtp.ehlo()
                if app.config["SMTP_USE_TLS"]:
                    smtp.starttls()
                    smtp.ehlo()
                if app.config["SMTP_USERNAME"]:
                    smtp.login(app.config["SMTP_USERNAME"], app.config["SMTP_PASSWORD"])
                smtp.send_message(message)
        except (OSError, smtplib.SMTPException, ValueError) as error:
            db.execute(
                "UPDATE attempts SET email_status = 'failed', email_error = ? WHERE id = ?",
                (str(error)[:500], attempt_id),
            )
            app.logger.exception("Could not send result email for attempt %s", attempt_id)
        else:
            db.execute(
                "UPDATE attempts SET email_status = 'sent', email_error = NULL WHERE id = ?",
                (attempt_id,),
            )


def admin_exists():
    return get_db().execute("SELECT 1 FROM admins WHERE id = 1").fetchone() is not None


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if session.get("admin_id") != 1:
            return redirect(url_for("admin_login"))
        return view(*args, **kwargs)

    return wrapped


def get_quiz_or_404(quiz_id):
    quiz = get_db().execute("SELECT * FROM quizzes WHERE id = ?", (quiz_id,)).fetchone()
    if quiz is None:
        abort(404)
    return quiz


def quiz_has_attempts(quiz_id):
    return get_db().execute(
        "SELECT 1 FROM attempts WHERE quiz_id = ? LIMIT 1", (quiz_id,)
    ).fetchone() is not None


def parse_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


if __name__ == "__main__":
    app = create_app()
    app.run(host="127.0.0.1", port=5000, debug=False)
