# BIT Student Test Portal

A single-computer Flask application for student registration, timed class-specific MCQ tests, admin quiz management, and local result storage.

## Run locally on Windows

From this project folder in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python app.py
```

Open <http://127.0.0.1:5000/> for student registration. Visit <http://127.0.0.1:5000/admin> to create the single admin account on first use. Choose a password with at least 12 characters.

The first normal local startup also creates published demo MCQ sets for both Class 10th and Class 12th, with five questions in each set. Student mobile numbers must contain exactly 10 digits.

## Admin workflow

1. Create a quiz, assign it to class 10th or 12th, and set its time limit.
2. Add multiple-choice questions with four options and mark the correct option.
3. Publish the quiz when ready. Only one quiz can be published per class at a time.
4. Review completed attempts under **Results**. Filter by class, quiz, minimum accuracy, and maximum completion time, or sort by accuracy/time.
5. Edit the result-email template under **Result email**. Results are not shown on the student's thank-you page.

Quiz questions and settings become locked once a quiz has attempts, preserving submitted results. Unpublish a quiz to stop new attempts.

## Email delivery

Results are stored even when SMTP isn't configured or delivery fails. Configure SMTP in the same PowerShell window before starting the app:

```powershell
$env:SMTP_HOST = "smtp.example.com"
$env:SMTP_PORT = "587"
$env:SMTP_FROM = "results@example.com"
$env:SMTP_USERNAME = "your-smtp-username"
$env:SMTP_PASSWORD = "your-smtp-password"
$env:SMTP_USE_TLS = "true"
python app.py
```

Use the credentials and host supplied by your email provider. Never commit actual credentials. Pending or failed messages are visible in Results and can be retried after SMTP is configured.

## Local data and tests

The SQLite database and generated session secret are stored under `instance/`. This folder is excluded from Git. Stop the app before copying `instance/students.sqlite3` for a backup; protect backups because they contain student personal information.

Run the test suite:

```powershell
python -m unittest discover -s tests -v
```
