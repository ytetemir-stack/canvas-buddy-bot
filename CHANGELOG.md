# Changelog

## Unreleased

### Added
- **Database backups.** The bot copies `bot.db` to `data/backups` every day, and `deploy.sh` does it right before replacing the container (the update is cancelled if the copy fails). Copies are integrity-checked, rotated and deleted after 30 days. `python backup.py list` and `restore` show and restore them; the README has step-by-step instructions. Previously `deploy.sh` saved only the code.
- `/stats` shows the time of the latest copy, and admins get a message if the daily copy fails.

### Changed
- `/privacy` and `/disconnect` say that backups may keep a student's data for up to 30 days.
- `rotate-key.sh` reminds you to delete copies encrypted with the old key.

## v1.3.3 (2026-12-11)

### Changed
- **GPA uses the official Innotech grading scale** from the syllabus (8. Grading policy): A 95–100 = 4.0, A- 90–94 = 3.67, B+ 85–89 = 3.33, B 80–84 = 3.0, B- 75–79 = 2.67, C+ 70–74 = 2.33, C 65–69 = 2.0, C- 60–64 = 1.67, D+ 55–59 = 1.33, D- 50–54 = 1.0, FX 30–49 = 0.5, F 0–29 = 0. Previously it used plain letters with 90/80/70/60 boundaries. `/need` shows the main thresholds, with 50% marked as the minimum to pass.
- Attendance warning threshold is 70% (more than 30% absence means F).

### Added
- "📚 All assignments by subject" in Homework: the full assignment list of a course, including undated and far-future work that the planner does not show.

## v1.3.2 (2026-12-11)

### Security
- The token encryption key moved out of `.env` into `secrets/secret_key` (mode 400, bot user only), mounted read-only into the container as `/run/secrets/secret_key`. It no longer shows up in `docker inspect`, the process environment or copies of `.env`, and is removed from the bot's environment after loading. `deploy.sh` migrates an existing key automatically and warns about old `.env` backups that still contain it. `SECRET_KEY` in `.env` still works as a fallback.
- `deploy/harden-server.sh`: key-only SSH, ufw with only SSH open, fail2ban and automatic security updates, with a confirmation before each step.
- README: honest threat model (what encryption at rest does and does not protect against).

### Added
- **CI**: every push and pull request runs `ruff` and a Docker image build (`.github/workflows/ci.yml`), with a status badge in the README.

### Fixed
- **GPA missed courses without a course code.** Canvas often has only a course name (frequently in English), so credits from the curriculum were not found and the course dropped out of the GPA. Credits are now also matched by course name (English, Russian and Kazakh keywords). A graded course that still isn't in the curriculum counts with the typical number of credits and is marked `кр.?` instead of being left out; orientation, advising, library and sandbox courses are excluded.

## v1.3.1 (2026-12-11)

### Security
- Flood protection: more than 20 messages a minute gets a warning, repeated flooding mutes the user for an hour and alerts the admin.
- Up to 5 `/connect` attempts per hour; one AI question at a time per student and at most 5 parallel AI requests for the whole bot.
- Canvas tokens are only ever sent to the university's Canvas host over HTTPS (checked on every request, download and upload redirect).
- Size caps on text and files sent to the AI; `MAX_USERS` cap on registrations.
- `/privacy`: what the bot stores, where data goes and how to delete it; the connect guide now recommends a token expiry date.
- The container runs as an unprivileged user with a read-only filesystem, no capabilities, and memory/CPU/process limits; `data/` and `.env` permissions are tightened on deploy.

## v1.3.0 (2026-12-11)

### Added
- **⏰ Deadline reminders**: a message before each unsubmitted deadline, 2 hours ahead by default. Students pick one or several times (1 h to 2 days) in ⚙️ Settings.
- **📢 Announcements and teacher messages**: new course announcements and unread Canvas Inbox messages are forwarded to Telegram with a link back to Canvas.
- **🎯 What score do I need** (`/need`, button under grades and GPA): using the course's assignment group weights, shows the average needed on the remaining work for A, B, C and D, or that a grade is already secured or out of reach.
- **🗓 Weekly summary**: every Sunday evening, new grades, missed work, next week's deadlines, calendar dates and exams.
- **📁 Materials** (`/files`): pick a subject, type what you need ("lecture 5", "week 3 lab"), get the file itself in Telegram. Falls back to module files when the Files tab is hidden. "Latest files" button.
- **📤 Submit homework from Telegram**: only from an assignment opened in 📚 Homework; checks that it accepts file uploads, allowed formats and lock date, asks for confirmation, uploads to Canvas and verifies the submission.

## v1.2.0 (2026-12-11)

### Added
- **🗓 Academic calendar** (`/calendar`, menu button): the official Innotech 2026–27 calendar and Kazakhstan national holidays, by semester, with past dates crossed out. The morning plan and `/today` remind about Add/Drop/Withdrawal deadlines (3 days ahead), assessment windows (a week ahead), holidays with no classes, and breaks.
- **💡 Suggest an idea** (`/idea`, menu button): students send feature ideas or bug reports; they go straight to the admins in Telegram and are stored. Admin commands `/ideas` (latest ideas) and `/reply ID text` (answer a student). Up to 5 ideas per student per day.
- **👩‍🏫 Teachers** (`/teachers`, menu button): each group's teachers by subject (taken from the exam timetable) with their university emails.
- **🚀 Auto-deploy**: GitHub Actions deploys every push to `main` to the server over SSH, with a backup, health check and automatic rollback.

### Changed
- **🎓 GPA uses the Innotech method**: A = 4, B = 3, C = 2, D = 1, F = 0 (percent cutoffs 90/80/70/60), GPA = Σ(points × credits) / Σ credits. `/gpa` now shows the 2.0 diploma minimum and the 3.0 needed to transfer to ASU, and how much is missing. Thresholds are configurable (`GPA_DIPLOMA`, `GPA_ASU`).

## v1.1.0 (2026-12-11)

### Added
- **⚙️ Settings menu** (`/settings`): pick the morning plan time with buttons, turn the morning plan and grade alerts on or off, connect or disconnect Canvas. The morning plan itself now has a "🔕 Don't send the plan" button.
- **📝 Exams**: students pick their group (1–7) once and get their exam timetable (date, time, room, examiner). Exams today and tomorrow are flagged in the morning plan and in `/today`. Autumn 2026–27 session included.
- **🎓 GPA with real credits**: course credits from the Innotech year-1 curriculum are built in and matched by course code. They can still be overridden with `/credits` or `CREDITS_MAP`.
- **📂 Older overdue homework**: `/hw` shows work overdue by up to 7 days at the top; anything older is hidden behind a separate "Overdue more than 7 days" button.
- **💬 "Just write to me" hints**: input placeholder, welcome text, `/help` and the bot description now tell students they can simply message the bot.

### Changed
- **AI assistant helps directly by default** (`TUTOR_MODE=direct`): AI is allowed in every class at Innotech, so the bot solves tasks, writes and reviews code, drafts work and explains each step. It still won't answer quizzes or exams that are open in Canvas, invent sources, or help get past plagiarism checks. `TUTOR_MODE=strict` brings back the hints-only tutor with a temporary `/ai` mode.

## v1.0.0 (2026-12-10)

First release: multi-user Canvas connection with encrypted tokens, today/deadlines/grades, new grade alerts, morning plan, GPA estimate, attendance, homework tutor and study analysis on Claude, admin commands, Docker deployment.
