# 🎓 Canvas Buddy: a study assistant for Canvas LMS (Telegram bot)

![Canvas Buddy: day plan, grades, GPA and homework help in one Telegram chat](docs/media/cover-en.jpg)

**English** · [Русский](README.ru.md)

[![CI](https://github.com/ytetemir-stack/canvas-buddy-bot/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ytetemir-stack/canvas-buddy-bot/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/ytetemir-stack/canvas-buddy-bot)](https://github.com/ytetemir-stack/canvas-buddy-bot/releases)
[![Telegram](https://img.shields.io/badge/Telegram-@canvas__buddy__kz__bot-26A5E4?logo=telegram&logoColor=white)](https://t.me/canvas_buddy_kz_bot)

**Try it:** [@canvas_buddy_kz_bot](https://t.me/canvas_buddy_kz_bot) (for students on Innotech's Canvas)

Canvas Buddy is a Telegram bot for university students who use Canvas LMS. Each student connects their own Canvas account. The bot then shows today's work and upcoming deadlines, tracks grades and messages the student when a new grade or teacher comment appears, estimates GPA, and reports attendance. It also has an AI assistant built on Claude: students can simply message the bot and it solves problems, writes and reviews code, drafts work and explains each step.

## Demo

[![Watch the video with sound (54 s)](docs/media/canvas-buddy-demo-en.gif)](docs/media/canvas-buddy-demo-en.mp4)

[Watch the video with sound (54 s)](docs/media/canvas-buddy-demo-en.mp4)

![Screens: day plan, new grades, score needed, AI help, file submission](docs/media/screens-en.jpg)

<sub>Rendered mockups, not phone recordings. The messages were produced by the bot's own code on made-up data and translated into English for this demo; the bot itself speaks Russian. The AI answer is a hand-written sample. More screens: [menu](docs/media/menu-en.jpg), [GPA](docs/media/gpa-en.jpg).</sub>

## What's new

**v1.3.3 (11 Dec 2026):** GPA on the official Innotech syllabus scale (A 95+ = 4.0, A- 3.67, B+ 3.33 … D- 1.0, FX 0.5), "All assignments by subject" in Homework, attendance warning at 70%.

**v1.3.2 (11 Dec 2026):** the token encryption key lives in a read-only secret file instead of `.env`, a server hardening script, a threat model in this README, CI on every push, and a GPA fix for courses that Canvas lists without a code.

**v1.3.1 (11 Dec 2026):** flood protection, limits on `/connect` and AI requests, Canvas tokens sent only to the university's host, `/privacy`, and a locked-down container.

**v1.3.0 (11 Dec 2026):** deadline reminders, announcements and teacher messages in Telegram, “what score do I need”, Sunday summary, course materials search and homework submission from Telegram.

**v1.2.0 (11 Dec 2026):** academic calendar 2026–27 with Kazakhstan holidays, a “Suggest an idea” button, teachers by group, auto-deploy, and the Innotech GPA method with 2.0 / 3.0 thresholds.

**v1.1.0 (11 Dec 2026):** settings menu, exam timetable by group, GPA with real course credits, older overdue homework behind a button, direct AI help by default.

Full history: [CHANGELOG.md](CHANGELOG.md) · [Releases](https://github.com/ytetemir-stack/canvas-buddy-bot/releases)

## Features

| Feature | What it does | Uses AI |
|---|---|---|
| 📅 Today | What's due today, what's overdue and unsubmitted, what's coming in the next 3 days | no |
| ⏰ Deadlines | All assignments, quizzes and discussions for the next 2 weeks (or N days), with submitted / missing status | no |
| 📊 Grades | Current score in every course, GPA estimate, latest graded work | no |
| 🔔 New grade alerts | Background polling. The student gets a message when a grade appears or changes, including the teacher's comment | no |
| ☀️ Morning plan | A daily digest at a time each student chooses (`/morning 07:30`) | no |
| 🎓 GPA | Credit-weighted estimate the way Innotech calculates it: the syllabus scale with pluses and minuses (A 95+ = 4.0, A- 90+ = 3.67, B+ 85+ = 3.33 … D- 50+ = 1.0, FX 30+ = 0.5, F = 0), GPA = Σ(points × credits) / Σ credits. It uses the course's own letter grade when Canvas has one and shows how far the student is from the 2.0 diploma minimum and the 3.0 needed to transfer to ASU | no |
| 🗓 Calendar | Official academic calendar and national holidays; Add/Drop/Withdrawal deadlines, assessment windows, breaks and holidays show up in the morning plan | no |
| 👩‍🏫 Teachers | The student's group teachers by subject with their emails | no |
| 💡 Suggest an idea | Students send ideas and bug reports; they reach the admin in Telegram, who can answer with `/reply` | no |
| ⏰ Deadline reminders | A reminder before each unsubmitted deadline (2 h by default, configurable) | no |
| 📢 Announcements | New course announcements and Canvas Inbox messages in Telegram | no |
| 🎯 What score do I need | Average needed on the remaining work for each letter grade, using Canvas assignment weights | no |
| 🗓 Weekly summary | Sunday evening: grades, missed work, next week's deadlines and dates | no |
| 📁 Materials | Search a course's files by name and get the file in Telegram | no |
| 📤 Submit from Telegram | Submit a file to the selected assignment after confirmation, with format and deadline checks | no |
| 📝 Exams | Students pick their group (1–7) once; the bot shows that group's exam timetable (date, time, room, examiner) and flags exams today/tomorrow in the morning plan | no |
| 🙋 Attendance | Attendance % per course, taken from Roll Call Attendance assignments | no |
| 📚 Homework help | Pick an assignment; the bot pulls its description, rubric and due date from Canvas. It solves the task with you, writes and reviews code, makes a draft, explains the theory, or checks your solution (text, photo or PDF). Work overdue by more than a week is hidden behind a separate button | yes |
| 💬 Just write | Students can message the bot like a normal chat with any study question | yes |
| 🧠 Study analysis | Where you're at risk and what to do first this week, based on grades and deadlines | yes |

### AI use policy
At Innotech AI is allowed in every class, so by default (`TUTOR_MODE=direct`) the assistant helps directly: it solves tasks, writes and checks code, prepares drafts and explains the steps. It still will **not** answer quizzes or exams that are still open in Canvas (it helps the student prepare instead), invent sources, or rewrite text to get past plagiarism detectors. Open quizzes and exams are detected from Canvas metadata (`online_quiz`, `quiz_id`, due and lock dates) and from the assignment title. For universities with stricter rules, `TUTOR_MODE=strict` switches to a tutor that only explains and gives hints, with a temporary `/ai` mode for classes where the teacher allows AI.

## Tech stack

- **Python 3.12**, async **python-telegram-bot 22**
- **Canvas LMS REST API** through **httpx**: `planner/items`, `courses?include[]=total_scores`, `students/submissions`, assignments with rubrics, and `Link` header pagination
- **Claude API** (Anthropic SDK): Claude Haiku 5.5 by default, switchable to Sonnet or Opus. It uses adaptive thinking with an `effort` setting, prompt caching, the server-side `web_search` tool for explanations, multimodal input (photos, PDFs), and server-side refusal fallbacks
- **SQLite** for users, settings, seen grades and AI usage counters
- **cryptography (Fernet)**: students' Canvas tokens are encrypted at rest
- **Docker** for VPS deployment

## Architecture

```
exams.py    Exam session timetable (per group), updated each session
academic.py Academic calendar and national holidays, updated each year
teachers.py Teacher emails per group, matched to the exam timetable
bot.py      Telegram handlers, menus, per-user background jobs (grade polling, morning digest),
            attendance logic, AI rate limiting, admin commands
gpa.py      GPA: Innotech grading scale, credits from the curriculum, weighted average (pure, unit-tested)
tghtml.py   Telegram HTML: repairs broken markup in AI answers, splits long texts without breaking tags
canvas.py   Async Canvas REST client: pagination, error mapping (401 → token invalid), HTML → text
db.py       SQLite storage; Fernet encryption of Canvas tokens
backup.py   Database backups: daily and pre-deploy copies, rotation, restore
tutor.py    Claude calls: tutor (system prompt with the AI use policy + assignment context) and analysis
```

Tests: `pip install pytest -r requirements.txt && python -m pytest` (GPA logic and database backups, run in CI on every push).

How it works:
- **Multi-user and private.** A student sends a personal Canvas access token. The bot validates it against `/users/self`, stores it encrypted and deletes the student's message from the chat right away. `/disconnect` wipes the token and all stored grade data; backups that still contain them are deleted within 30 days.
- **Grade alerts without spam.** On the first poll the bot silently records existing grades. After that it compares `score|grade|graded_at` per submission and only notifies about real changes. A revoked token is detected (HTTP 401), notifications pause, and the student is asked to reconnect.
- **Abuse protection.** Per-user rate limits with automatic temporary mute, limited `/connect` attempts, one AI request per user at a time and a global AI concurrency cap, size caps on AI input, and a registration cap. Tokens are only sent to the Canvas host over HTTPS. The container runs unprivileged and read-only with resource limits. `/privacy` explains what is stored.
- **Cost control.** Everything except the tutor and the analysis runs without an LLM. AI requests have a daily limit per student (`DAILY_AI_LIMIT`). Tutor history is trimmed, and older images in the conversation are replaced with placeholders.

## Security and threat model

The bot works in the background (morning plan, grade alerts, reminders), so it has to decrypt students' tokens without them being online. That means the encryption key necessarily lives on the same server as the database. Encryption protects against a leak of the **database file** (a copy, a backup, a screenshot), not against someone with full access to the server: they can read the database, the key and the process memory.

| Threat | Covered? | How |
|---|---|---|
| Secrets in the repository | yes | `.env`, `data/` and the key are git-ignored; none are in the history |
| Leak of `bot.db` or a copy of `data/` | yes | tokens are Fernet-encrypted; the key is stored apart from `data/` |
| Key exposed via `docker inspect`, `/proc/*/environ`, copies of `.env` | yes | the key is not in `.env` but in `secrets/secret_key` (mode 400, bot user only), mounted read-only as `/run/secrets/secret_key` |
| A bug in the bot | partly | non-root, read-only container with no capabilities and resource limits; tokens are only sent to the Canvas host |
| SSH brute force, scanners | yes | key-only SSH, ufw (SSH only), fail2ban, automatic security updates ([deploy/harden-server.sh](deploy/harden-server.sh)) |
| The key itself leaks | yes | [deploy/rotate-key.sh](deploy/rotate-key.sh) replaces the key and re-encrypts every token; students do not reconnect |
| Root access to the server (attacker or owner) | **no** | not possible with this design; students are advised to set a token expiry and revoke the token in Canvas when they disconnect |

The only way to remove the server owner's access to tokens entirely is Canvas OAuth (a Developer Key issued by the university IT team): short-lived tokens that can be revoked centrally. That is a possible next step.

## Running it

```bash
cp .env.example .env     # fill in TELEGRAM_BOT_TOKEN, ANTHROPIC_API_KEY, ADMIN_IDS
mkdir -m 700 secrets && python3 -c "import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode())" > secrets/secret_key
sudo chown 10001 secrets/secret_key && sudo chmod 400 secrets/secret_key   # readable by the bot user only
docker build -t canvas-buddy .
docker run -d --name canvas-buddy --restart unless-stopped --env-file .env -v "$PWD/data:/app/data" \
  -v "$PWD/secrets/secret_key:/run/secrets/secret_key:ro" canvas-buddy
```

To use another university's Canvas, set `CANVAS_URL` in `.env`. All settings are documented in [.env.example](.env.example).

### Auto-deploy

Every push to `main` that touches the code runs [`.github/workflows/deploy.yml`](.github/workflows/deploy.yml): it checks that the code compiles, copies the files to the server over SSH with a dedicated deploy key, and runs [`deploy/deploy.sh`](deploy/deploy.sh). The script backs up the current version, rebuilds the Docker image, recreates the container, waits for the bot to report "Application started" and rolls back to the previous image if it doesn't. `.env` is left alone, and the database is copied before the container is replaced (see below). Server address, user, key and host fingerprint live in GitHub Actions secrets (`SSH_HOST`, `SSH_USER`, `SSH_KEY`, `SSH_KNOWN_HOSTS`).

### Database backups

The bot copies its own database, so nothing has to be set up in cron:

| Copy | When | How many are kept |
|---|---|---|
| `daily` | every 24 hours, checked hourly; a failure is reported to the admins in Telegram | 7 (`BACKUP_KEEP`) |
| `deploy` | by `deploy.sh`, right before the container is replaced; if the copy fails, the update is cancelled and the old bot keeps running | 5 |
| `restore` | the current database, right before a restore | 3 |

Copies are in `data/backups` (names use UTC). They are made with the SQLite backup API while the bot runs and pass an integrity check before older ones are deleted. Copies older than 30 days are deleted too. `/stats` shows the time of the latest one.

**A copy is useless without the key.** Canvas tokens in it are encrypted with `secrets/secret_key`, and the key is never put into the copies. Keep the key somewhere off the server, such as a password manager, and never next to the copies. If the key is lost, settings and ideas can still be restored, but every student has to `/connect` again.

**Copies are on the same disk as the database.** They help with a bad update, a corrupted file or a mistake, not with the loss of the server. Download them from time to time, running this on your own computer: `scp -r <user>@<server>:study-bot/data/backups .`

**Restoring** (paths and names as used by `deploy.sh`):

```bash
cd ~/study-bot
# which copies exist and whether the current key fits them
docker exec study-bot python backup.py list
# stop the bot, restore the chosen copy, start the bot
docker stop study-bot
docker run --rm --network none -v "$PWD/data:/app/data" \
  -v "$PWD/secrets/secret_key:/run/secrets/secret_key:ro" \
  study-bot python backup.py restore bot-20261222T030000Z-daily.db
docker start study-bot
```

If the container does not start and `docker exec` fails, run `list` through the same `docker run` command. If the copy came from another machine, put it in `data/backups` first and run `chown -R 10001:10001 data`.

- Everything after the copy was made is lost: new students, tokens and settings. Students who used `/disconnect` after that moment come back, so ask them to disconnect again.
- If the key does not fit the copy, the restore stops and changes nothing. Put the old key back, or add `--force` to restore without working tokens.
- After `rotate-key.sh` the older copies only fit the old key. Delete them, especially if the key was replaced because it leaked.

## Commands

`/today` · `/deadlines [days]` · `/grades` · `/gpa` · `/credits CODE N` · `/attendance` · `/exams` · `/calendar` · `/need` · `/files` · `/teachers` · `/idea` · `/hw` · `/analyze` · `/new` · `/settings` (⚙️ menu: morning plan on/off and time, grade alerts, Canvas connection) · `/morning HH:MM|off` · `/connect` · `/disconnect`
Admin: `/stats` · `/ideas` · `/reply ID text` · `/block ID` · `/unblock ID`

## License

[MIT](LICENSE)
