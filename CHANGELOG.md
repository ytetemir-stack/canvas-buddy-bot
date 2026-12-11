# Changelog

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
