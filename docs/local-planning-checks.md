# Offline planning checks

These commands are for a local checkout. They do not deploy, start a bot, create
a production survey, send Telegram messages, or edit the project database.
The tests use isolated fixtures; offline simulations use a read-only snapshot
and a disposable database copy. Neither substitutes for admin preview review
before publishing a new production schedule.

## Isolated policy tests

Use Python 3.11 or newer with the project dependencies installed:

```bash
.venv/bin/python tests/run_offline.py
```

The runner changes into a fresh temporary directory, rejects SQLite paths
outside that directory, disables network/DNS access, and uses fixture Telegram
objects. It never reads `.env`. Temporary databases and exported fixtures are
removed on exit. It covers migration preservation, workload scoring/ranking and
persistence, personal workload notices, junior creation/promotion, Saturday-Friday
caps across month boundaries, both calendars, historical name resolution,
Thursday matching and compensation, and existing daily reminders.

To run the existing suite as well:

```bash
.venv/bin/python tests/run_offline.py --all
```

If a suitable local `adhoc-assistant:latest` image already exists, these commands
add an OS network boundary and mount the checkout read-only. They do not use
Compose, `.env`, or a live service:

```bash
docker run --rm --network none --read-only \
  --user "$(id -u):$(id -g)" \
  --tmpfs /tmp:rw,nosuid,size=256m \
  --mount "type=bind,src=$PWD,dst=/workspace,readonly" \
  --workdir /workspace --entrypoint /app/.venv/bin/python \
  adhoc-assistant:latest /workspace/tests/run_offline.py
```

Repeat with `--all` appended for the complete suite. Without an existing image,
build a separately named LOCAL image first:

```bash
docker build -t adhoc-assistant-local-check .
```

Then replace `adhoc-assistant:latest` above with `adhoc-assistant-local-check`.
Building needs access to dependency registries; the test container itself has no
network. The image build does not launch the bot.

## Optional preview using a local database snapshot

Use an existing **local SQLite snapshot** (not an SSH path). The tool opens the
source read-only and uses SQLite backup into a temporary database. Migration,
policy overrides, and planning occur only in that temporary copy. There is no
Telegram client or publish/reminder step. It prints JSON to stdout; only explicitly
requested image (`--render-to`) and JSON (`--report-to`) paths are written.

```bash
.venv/bin/python tools/offline_preview.py \
  --database /absolute/path/to/local-snapshot.sqlite3 \
  --calendar jalali --target-month 1405-08 \
  --junior new_username_1 --junior new_username_2
```

To simulate promotion, use `--normal USERNAME`. Neither option edits the source.
Use `--availability-from 1405-07` to simulate last month's answers in a new month.
It selects that month's approved production survey when available, matches users
by ID/username and copies date numbers and recurring weekdays. Nonexistent dates
(e.g. day 31 in a 30-day month) are omitted with an explicit warning.
Use `--assume-available USERNAME` to explicitly simulate a confirmed fully available
answer for a new junior. Add `--format text` for a terminal table of monthly main,
backup, Thursday main/backup counts, junior support, workload score/rank, daily
assignments, and admin warnings. Normal ranks run from 1 (lowest score) through
the eligible normal roster; juniors show `junior` instead of a rank. Check that
junior-support duties rotate among eligible normal users. Juniors must never own
a Thursday; if no normal member can cover one, the preview should leave it
unassigned and flag the coverage gap.

Use `--render-to /absolute/path/to/candidate.jpg` to write a local image from
the same offline plan. This writes only the explicitly named output image; the
snapshot is still opened read-only and planning changes remain in a temporary DB.
Use `--report-to /absolute/path/to/candidate.json` for an auditable JSON report.
Normal-member stats include `workload_target`, `history_workload_balance` and
`history_workload_correction`; text mode shows these alongside actual workload.
Corrections are zero-sum and capped at 20% of the monthly normal-team mean.
Historical surplus lowers the new target, deficit increases it, and newcomers
have no catch-up debt. Juniors are not part of this compensation calculation.

### Chained three-month preview with promotions

The schedule keeps its auditable **raw workload score** for optimization and
history. Calendar images and personal workload notices show a separate
human-facing index: `min(10, raw / 34 * 10)`, rounded to one decimal. Thus 34
raw points is 10/10; larger scores are capped only for display. The raw value
remains in the JSON/CSV and is still what the scheduler uses.

To simulate three consecutive months, with two synthetic juniors available for
all dates and promoted to normal at the start of month 3, run the dedicated
offline chain tool. `--junior` and `--promote` affect only its disposable DB copy.
It reuses the selected source month's availability template, preserves each
generated schedule as history for the following month, and writes one image and
JSON report per month plus a CSV. It refuses to overwrite outputs:

```bash
docker run --rm --network none --read-only \
  --user "$(id -u):$(id -g)" \
  --tmpfs /tmp:rw,nosuid,size=256m \
  --mount "type=bind,src=$PWD,dst=/workspace,readonly" \
  --mount "type=bind,src=$ADHOC_CHAIN_OUT,dst=/out" \
  --workdir /tmp --entrypoint /app/.venv/bin/python \
  adhoc-assistant-local-check /workspace/tools/offline_three_month_preview.py \
  --database /workspace/data/local-test/production-1405-07.xiiVLf.sqlite3 \
  --calendar jalali --start-month 1405-08 --months 3 \
  --availability-from 1405-07 \
  --junior junior_1 --junior junior_2 \
  --assume-available junior_1 --assume-available junior_2 \
  --promote junior_1 --promote junior_2 --promote-in-month 3 \
  --output-dir /out
```

Before running, create a fresh output directory, for example:
`ADHOC_CHAIN_OUT="$(mktemp -d "$PWD/data/local-test/workload-scale.XXXXXX")"`.
Open the resulting `schedule-1405-08.jpg`, `schedule-1405-09.jpg`, and
`schedule-1405-10.jpg`; compare raw scores and `/10` indices in `summary.csv`.
The source snapshot is mounted read-only, the container has no network, and
there is no Telegram client or delivery path in this tool.

With this checkout's existing snapshot and local Docker image, render a new
candidate without rebuilding the image (the latest source is mounted read-only):

```bash
cd /home/nobitex/Desktop/Tasks/Nobitex/adhoc-assistant
mkdir -p data/local-test/fairness-v4
docker run --rm --network none --read-only \
  --user "$(id -u):$(id -g)" \
  --tmpfs /tmp:rw,nosuid,size=256m \
  --mount "type=bind,src=$PWD,dst=/workspace,readonly" \
  --mount "type=bind,src=$PWD/data/local-test/fairness-v4,dst=/out" \
  --workdir /tmp --entrypoint /app/.venv/bin/python \
  adhoc-assistant-local-check /workspace/tools/offline_preview.py \
  --database /workspace/data/local-test/production-1405-07.xiiVLf.sqlite3 \
  --calendar jalali --target-month 1405-08 --availability-from 1405-07 \
  --junior junior_1 --junior junior_2 \
  --assume-available junior_1 --assume-available junior_2 \
  --render-to /out/schedule-1405-08.jpg \
  --report-to /out/schedule-1405-08.json --format text
xdg-open data/local-test/fairness-v4/schedule-1405-08.jpg
```

This is a **1405-08 simulation reusing 1405-07 responses**, not newly submitted
1405-08 availability. The two juniors are synthetic, fully available users only
in the disposable copy. To test submitted answers for another target month, use
a snapshot containing that month's survey and omit `--availability-from`.

For example, with a fresh local production snapshot and an existing local image:

```bash
docker run --rm --network none --read-only \
  --tmpfs /tmp:rw,nosuid,size=256m \
  --mount "type=bind,src=$PWD,dst=/workspace,readonly" \
  --workdir /tmp --entrypoint /app/.venv/bin/python \
  adhoc-assistant-local-check /workspace/tools/offline_preview.py \
  --database /workspace/data/local-test/production-snapshot.sqlite3 \
  --calendar jalali --target-month 1405-08 --availability-from 1405-07 \
  --junior new_junior_1 --junior new_junior_2 \
  --assume-available new_junior_1 --assume-available new_junior_2 \
  --format text
```

`default_availability_used_for` identifies people without a response for the
target month; the simulation uses their saved defaults. This is not a claim that
those people submitted availability. `history.warnings` lists unresolved names
and missing daily history; investigate those before trusting compensation.
If only aggregate history exists for a junior's previous month, the first partial
week is conservatively reserved and reported, rather than risking a second main
assignment in that week.

To compare outputs, run once without overrides and once with junior overrides.
Inspect `stats` for Abolfazl/Admirer, each person's separate Thursday main/backup
counts, and `review.warning_items` for unavoidable Thursday repetitions.

## User management after validation and deployment

### Renaming a Telegram username on the same account

Use the dedicated rename operation, not a new upsert:

```bash
python -m adhoc_assistant.telegram_bot --database /path/to/db.sqlite3 \
  --rename-user OLD_USERNAME --new-username NEW_USERNAME \
  --user-telegram-id EXPECTED_NUMERIC_ID
```

The numeric ID is an optional identity guard. The account must already have a
positive bound ID; the command refuses name/identity/color conflicts. It preserves
role, access, availability, scheduling level and color. No Telegram messages are
sent, and `/start` is not needed again. Existing responses, published snapshots,
daily schedule entries, monthly statistics and reminder markers are not rewritten.
An additive `bot_user_username_aliases` table retains old keys for history and
live lookup: daily mentions use the new username even for old published entries.
Aliases are not login credentials and cannot authorize another Telegram account.
A subsequent preview refreshes the participant's username by numeric ID.
Back up the live SQLite database before deploying/running a rename. No bot restart
is required after the rename itself; the running bot refreshes its roster.

These are actual management operations, **not offline tests**:

```bash
python -m adhoc_assistant.telegram_bot --database /path/to/db.sqlite3 \
  --upsert-user USERNAME --user-display-name "Name" --user-role backend \
  --user-schedule-level junior

python -m adhoc_assistant.telegram_bot --database /path/to/db.sqlite3 \
  --set-user-schedule-level USERNAME --user-schedule-level normal
```

Omitting the level during upsert preserves the existing level. A dedicated
level update preserves display name, access, role, active status and history.
`--list-users` includes the level. New database columns default existing users
and survey participants to `normal`; migration is idempotent. No existing live
schedule or sent-reminder marker is rewritten. Build/rebuild a preview to apply
new policy; published schedules are not automatically regenerated.

For the new month: validate offline, deploy the code, add/tag the two juniors,
collect availability, then build/rebuild and review the target month's preview.
Adding a user after a survey was created still requires explicitly adding them
to that survey's participants; a new roster row alone does not change its snapshot.

### Safely extending a review-pending survey

An allowlisted user still needs to open the bot once so Telegram can bind their
numeric ID. If the bot says they are not allowed, first upsert their username,
then ask them to send `/start` again. Verify both users appear as active junior
schedule participants with positive Telegram IDs in `--list-users` before using
the targeted revision command.

For a production survey still in `pending_admin_review`, the following operation
atomically adds the new juniors, preserves the other submitted answers, clears
only the selected existing member's confirmation, and starts a revision whose
allowlist includes only that member and the newly added juniors. It sends fresh
private forms only to those selected users; it does not post to the group or
publish a schedule:

```bash
python -m adhoc_assistant.telegram_bot --database /path/to/adhoc_history.sqlite3 \
  --extend-survey-revision S-jalali-1405-08-REPLACE_ME \
  --participants elektito,Mahdimlv \
  --revise-participants milade3013
```

To add only a new junior without reopening anyone else's response, omit
`--revise-participants`:

```bash
python -m adhoc_assistant.telegram_bot --database /path/to/adhoc_history.sqlite3 \
  --extend-survey-revision S-jalali-1405-09-REPLACE_ME \
  --participants arshiaaa001
```

Only the new junior receives a form. Existing responses, confirmations,
timestamps and member form records are preserved; the revision allowlist contains
only the new junior. After confirmation, a new preview includes the full roster.

The command refuses to run unless all new juniors are already registered, active,
messageable, and tagged `junior`, and the survey is still `pending_admin_review`.
Inspect the command's `sent`/`failed` counts and then `--survey-report`. If a
Telegram delivery fails, retry only the failed usernames with
`--resend-survey-form` while the survey is in `revision_requested`; do not
restart/cancel the survey or request corrections for everyone.

Upcoming production revisions retain the month-end deadline, regardless of
`revision_collect_for` (e.g. `+1h` is not used for the 1405-08 survey before
Aban starts). Debug and late production corrections can still use short windows.
For an existing revision already shortened by older code, while it remains in
`revision_requested`, repair only its deadline:

```bash
python -m adhoc_assistant.telegram_bot --database /path/to/adhoc_history.sqlite3 \
  --survey-id S-jalali-1405-08-REPLACE_ME \
  --set-survey-closes-at '2026-10-23T00:00:00+03:30'
```

This changes neither responses nor revision targets and sends no Telegram messages.
Check the status and deadline with `--survey-report` afterward. If the revision
already timed out, changing its deadline does not reopen it or restore answers
that were automatically changed to fully available.
