import json
import sqlite3

from flask import current_app, g


SCHEMA = """
CREATE TABLE IF NOT EXISTS admins (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY,
    full_name TEXT NOT NULL,
    class_level TEXT NOT NULL CHECK (class_level IN ('10th', '12th')),
    mobile TEXT NOT NULL,
    email TEXT NOT NULL COLLATE NOCASE UNIQUE,
    school_name TEXT NOT NULL,
    school_address TEXT NOT NULL,
    registered_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS quizzes (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    class_level TEXT NOT NULL CHECK (class_level IN ('10th', '12th')),
    duration_minutes INTEGER NOT NULL CHECK (duration_minutes BETWEEN 1 AND 600),
    is_published INTEGER NOT NULL DEFAULT 0 CHECK (is_published IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS one_published_quiz_per_class
ON quizzes(class_level) WHERE is_published = 1;

CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY,
    quiz_id INTEGER NOT NULL REFERENCES quizzes(id) ON DELETE CASCADE,
    prompt TEXT NOT NULL,
    choices_json TEXT NOT NULL,
    correct_choice INTEGER NOT NULL CHECK (correct_choice BETWEEN 0 AND 3),
    position INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY,
    quiz_id INTEGER NOT NULL REFERENCES quizzes(id),
    student_id INTEGER NOT NULL REFERENCES students(id),
    started_at TEXT NOT NULL,
    submitted_at TEXT,
    elapsed_seconds INTEGER,
    correct_count INTEGER,
    question_count INTEGER,
    accuracy REAL,
    email_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (email_status IN ('pending', 'sent', 'failed')),
    email_error TEXT,
    UNIQUE (quiz_id, student_id)
);

CREATE TABLE IF NOT EXISTS attempt_answers (
    attempt_id INTEGER NOT NULL REFERENCES attempts(id) ON DELETE CASCADE,
    question_id INTEGER NOT NULL REFERENCES questions(id),
    selected_choice INTEGER NOT NULL CHECK (selected_choice BETWEEN 0 AND 3),
    PRIMARY KEY (attempt_id, question_id)
);

CREATE TABLE IF NOT EXISTS email_templates (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    body TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS attempts_submitted_idx ON attempts(submitted_at);
CREATE INDEX IF NOT EXISTS attempts_quiz_student_idx ON attempts(quiz_id, student_id);
"""

DEFAULT_EMAIL_TEMPLATE = """Hello {student_name},

Your quiz result for {quiz_title}:
Score: {correct_count} out of {question_count}
Accuracy: {accuracy}%
Completion time: {elapsed_seconds} seconds

Thank you."""


def get_db():
    if "db" not in g:
        connection = sqlite3.connect(
            current_app.config["DATABASE"],
            timeout=10,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        connection.execute("PRAGMA journal_mode = WAL")
        g.db = connection
    return g.db


def close_db(_error=None):
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


def init_db():
    db = get_db()
    db.executescript(SCHEMA)
    db.execute(
        "INSERT OR IGNORE INTO email_templates (id, body) VALUES (1, ?)",
        (DEFAULT_EMAIL_TEMPLATE,),
    )
    if not current_app.testing:
        seed_demo_quizzes(db)


DEMO_QUIZZES = {
    "10th": (
        "Class 10th General Knowledge Demo",
        [
            ("Which planet is known as the Red Planet?", ["Venus", "Mars", "Jupiter", "Mercury"], 1),
            ("What is the chemical symbol for water?", ["O2", "H2O", "CO2", "NaCl"], 1),
            ("How many continents are there?", ["5", "6", "7", "8"], 2),
            ("Who wrote 'Romeo and Juliet'?", ["Charles Dickens", "William Shakespeare", "Mark Twain", "Jane Austen"], 1),
            ("What is 12 multiplied by 4?", ["46", "48", "52", "56"], 1),
        ],
    ),
    "12th": (
        "Class 12th General Knowledge Demo",
        [
            ("Which gas is most abundant in Earth's atmosphere?", ["Oxygen", "Nitrogen", "Carbon dioxide", "Hydrogen"], 1),
            ("What is the SI unit of electric current?", ["Volt", "Ohm", "Ampere", "Watt"], 2),
            ("Who is known as the Father of the Constitution of India?", ["Mahatma Gandhi", "Jawaharlal Nehru", "Dr. B. R. Ambedkar", "Sardar Patel"], 2),
            ("The process of plants making food is called?", ["Respiration", "Transpiration", "Photosynthesis", "Fermentation"], 2),
            ("What is the derivative of x squared?", ["x", "2x", "x squared", "2"], 1),
        ],
    ),
}


def seed_demo_quizzes(db):
    for class_level, (title, questions) in DEMO_QUIZZES.items():
        existing = db.execute(
            "SELECT id FROM quizzes WHERE class_level = ?", (class_level,)
        ).fetchone()
        if existing is not None:
            continue
        cursor = db.execute(
            """
            INSERT INTO quizzes (title, class_level, duration_minutes, is_published)
            VALUES (?, ?, ?, 1)
            """,
            (title, class_level, 10),
        )
        quiz_id = cursor.lastrowid
        for position, (prompt, choices, correct_choice) in enumerate(questions, start=1):
            db.execute(
                """
                INSERT INTO questions
                    (quiz_id, prompt, choices_json, correct_choice, position)
                VALUES (?, ?, ?, ?, ?)
                """,
                (quiz_id, prompt, json.dumps(choices), correct_choice, position),
            )


def init_app(app):
    app.teardown_appcontext(close_db)
    with app.app_context():
        init_db()
