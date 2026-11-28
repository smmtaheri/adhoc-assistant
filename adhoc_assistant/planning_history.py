"""Read legacy and canonical production history without rewriting past schedules."""

import json
import sqlite3
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from .calendars import month_days
from .workload import WORKLOAD_POLICY_VERSION, workload_score


COUNT_KEYS = (
    "main_count", "backup_count", "total_count", "thursday_count",
    "thursday_main_count", "thursday_backup_count",
    "junior_backup_count",
)
HISTORY_KEYS = COUNT_KEYS + ("workload_score",)


def week_start(day: date) -> date:
    """Iranian calendar week: Saturday through Friday, including month boundaries."""
    return day - timedelta(days=(day.weekday() - 5) % 7)


def previous_months(year: int, month: int, count: int = 3) -> list[tuple[int, int]]:
    index = year * 12 + month - 1
    return [divmod(index - step, 12) for step in range(1, count + 1)]


def thursday_fairness_policy(
    year: int,
    month: int,
    calendar: str,
    members: list,
    monthly_history: list[dict] | None = None,
) -> dict:
    """Require normal members to get a Thursday duty in a rolling 2/3 months.

    A two-month window is used while the month's Thursday main/backup slots
    can cover the normal roster in one month; otherwise use three months.
    Historical junior months do not count as missed opportunities.
    """
    current = {}
    for member in members:
        if not getattr(member, "active", True) or not getattr(member, "participates_in_schedule", True):
            continue
        username = str(getattr(member, "username", "") or "").strip().lower().lstrip("@")
        name = username or str(getattr(member, "name", "")).strip()
        if name:
            current[name] = getattr(member, "schedule_level", "normal")
    normal_names = sorted(name for name, level in current.items() if level != "junior")
    thursdays = sum(day.weekday() == 3 for day in month_days(year, month, calendar))
    monthly_slots = 2 * thursdays
    window_months = 2 if len(normal_names) <= monthly_slots else 3

    recent = (monthly_history or [])[:window_months - 1]
    due_names = []
    for name in normal_names:
        had_recent_normal_thursday = False
        for record in recent:
            if record.get("levels", {}).get(name) == "junior":
                continue
            if record.get("thursday_counts", {}).get(name, 0) > 0:
                had_recent_normal_thursday = True
                break
        if not had_recent_normal_thursday:
            due_names.append(name)

    return {
        "window_months": window_months,
        "due_names": due_names,
        "normal_member_count": len(normal_names),
        "monthly_thursday_slots": monthly_slots,
    }


def load_planning_history(
    db_path: Path,
    year: int,
    month: int,
    calendar: str,
    members: list,
    current_members: list | None = None,
) -> dict:
    """Use daily production entries, workload snapshots, approved JSON, then legacy stats.

    History is centered within each historical month's eligible roster. Someone
    who joins now starts with no historical surplus or debt, not a catch-up load.
    Missing/ambiguous identities are reported rather than silently discarded.
    """
    result = {"history": {}, "prior_assignments": [], "warnings": [],
              "junior_support_pairs": {}, "last_junior_support": {}, "last_junior_backup": None}
    policy_members = members if current_members is None else current_members
    monthly_thursday_history = []
    result["thursday_fairness"] = thursday_fairness_policy(
        year, month, calendar, policy_members, monthly_thursday_history,
    )
    if not db_path.is_file():
        return result
    warnings = result["warnings"]
    aliases = defaultdict(set)
    by_id = {}
    canonical_keys = {}
    levels = {}
    for member in members:
        key = member.username.strip().lower().lstrip("@") or member.name
        if member.telegram_id > 0:
            by_id.setdefault(member.telegram_id, key)
        canonical_keys[key] = key
        levels[key] = member.schedule_level
        for label in (key, member.name):
            aliases[label].add(key)

    first_day = month_days(year, month, calendar)[0]
    months = [(y, zero_month + 1) for y, zero_month in previous_months(year, month)]
    history = defaultdict(lambda: dict.fromkeys(HISTORY_KEYS, 0))
    support_pairs = defaultdict(lambda: defaultdict(float))
    last_support_date = None
    with sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "bot_user_username_aliases" in tables:
            for row in conn.execute("SELECT username, telegram_id FROM bot_user_username_aliases"):
                key = by_id.get(row["telegram_id"])
                if key:
                    canonical_keys[row["username"]] = key
                    aliases[row["username"]].add(key)
        for month_index, (hist_year, hist_month) in enumerate(months):
            snapshots = []
            if "surveys" in tables:
                snapshots = conn.execute(
                    """SELECT * FROM surveys WHERE calendar_type=? AND year=? AND month=?
                       AND status='approved' AND kind='production'
                       ORDER BY COALESCE(approved_at, updated_at) DESC, id DESC""",
                    (calendar, hist_year, hist_month),
                ).fetchall()
            month_aliases = defaultdict(set)
            month_keys = dict(canonical_keys)
            for label, keys in aliases.items():
                month_aliases[label].update(keys)
            month_levels = {}
            if snapshots and "survey_participants" in tables:
                for row in conn.execute("SELECT * FROM survey_participants WHERE survey_id=?", (snapshots[0]["id"],)):
                    old_key = row["username"].strip().lower().lstrip("@") or row["name"]
                    key = by_id.get(row["telegram_id"], old_key)
                    month_keys[old_key] = key
                    month_keys[key] = key
                    for label in (old_key, row["name"], key):
                        month_aliases[label].add(key)
                    if row["active"] and row["participates_in_schedule"]:
                        month_levels[key] = row["schedule_level"] if "schedule_level" in row.keys() else "normal"

            def resolve(label, canonical=False):
                if not label or label.startswith("NO_AVAILABLE"):
                    return None
                if canonical and label in month_keys:
                    return month_keys[label]
                keys = month_aliases.get(label, set())
                if len(keys) == 1:
                    return next(iter(keys))
                warnings.append(f"{hist_year}-{hist_month:02d}: unresolved history identity {label!r}")
                return None

            entries = []
            if "schedule_entries" in tables:
                entries = [dict(row) for row in conn.execute(
                    "SELECT * FROM schedule_entries WHERE year=? AND month=? ORDER BY work_date",
                    (hist_year, hist_month),
                )]
                # This legacy table has no calendar column; don't mix calendars.
                if "surveys" in tables and not snapshots and conn.execute(
                    "SELECT 1 FROM surveys WHERE year=? AND month=? AND calendar_type!=? AND status='approved' AND kind='production'",
                    (hist_year, hist_month, calendar),
                ).fetchone():
                    entries = []
            if not entries and snapshots:
                entries = json.loads(snapshots[0]["schedule_json"] or "[]")
            snapshot_entries = {
                entry.get("gregorian_date", entry["date"]): entry
                for entry in json.loads(snapshots[0]["schedule_json"] or "[]")
            } if snapshots else {}
            counts = defaultdict(lambda: dict.fromkeys(HISTORY_KEYS, 0))
            month_pairs = defaultdict(lambda: defaultdict(int))
            # Include zero-assignment participants when computing the monthly mean.
            for key in month_levels:
                counts[key]
            for entry in entries:
                raw_date = entry.get("work_date") or entry.get("gregorian_date") or entry["date"]
                workday = date.fromisoformat(raw_date)
                resolved = {}
                for role in ("main", "backup"):
                    label = entry.get(f"{role}_key", entry[role])
                    saved_key = snapshot_entries.get(raw_date, {}).get(f"{role}_key")
                    key = resolve(label, canonical=f"{role}_key" in entry or saved_key == label)
                    if key is None:
                        continue
                    resolved[role] = key
                    counts[key][f"{role}_count"] += 1
                    counts[key]["total_count"] += 1
                    if workday.weekday() == 3:
                        counts[key]["thursday_count"] += 1
                        counts[key][f"thursday_{role}_count"] += 1
                if week_start(first_day) <= workday < first_day and resolved:
                    result["prior_assignments"].append({
                        "date": workday.isoformat(), **resolved,
                    })
                main_key, backup_key = resolved.get("main"), resolved.get("backup")
                main_level = entry.get("main_schedule_level", snapshot_entries.get(raw_date, {}).get(
                    "main_schedule_level", month_levels.get(main_key, "normal"),
                ))
                if main_key in month_levels:
                    main_level = month_levels[main_key]
                if main_key and backup_key and main_level == "junior":
                    counts[backup_key]["junior_backup_count"] += 1
                    month_pairs[main_key][backup_key] += 1
                    previous = result["last_junior_support"].get(main_key)
                    if previous is None or raw_date > previous["date"]:
                        result["last_junior_support"][main_key] = {"date": raw_date, "backup": backup_key}
                    if last_support_date is None or raw_date > last_support_date:
                        last_support_date = raw_date
                        result["last_junior_backup"] = backup_key
            if not entries and "monthly_stats" in tables:
                for row in conn.execute("SELECT * FROM monthly_stats WHERE year=? AND month=?", (hist_year, hist_month)):
                    key = resolve(row["person"])
                    if key:
                        for field in COUNT_KEYS[:4]:
                            counts[key][field] = row[field]
                        if (
                            (hist_year, hist_month) == months[0]
                            and week_start(first_day) < first_day
                            and levels.get(key) == "junior" and row["main_count"]
                        ):
                            # Without daily dates, don't risk a second junior main
                            # in the week spanning this month boundary.
                            result["prior_assignments"].append({"date": (first_day - timedelta(days=1)).isoformat(), "main": key})
                            warnings.append(f"{hist_year}-{hist_month:02d}: junior boundary-week slot conservatively reserved for {key!r}; daily dates unavailable")
                if counts:
                    warnings.append(f"{hist_year}-{hist_month:02d}: daily history missing; Thursday main/backup split unavailable")
            if "monthly_workload" in tables:
                workload_rows = conn.execute(
                    """SELECT * FROM monthly_workload
                       WHERE calendar_type=? AND year=? AND month=?""",
                    (calendar, hist_year, hist_month),
                ).fetchall()
                for row in workload_rows:
                    key = resolve(row["person"], canonical=True)
                    if not key:
                        continue
                    if "schedule_level" in row.keys():
                        month_levels.setdefault(key, row["schedule_level"])
                    # Published daily rows remain authoritative after a manual
                    # live-schedule edit. The monthly snapshot is a fallback.
                    if not entries:
                        counts[key]
                        for field in (
                            "main_count", "backup_count", "total_count", "thursday_count",
                            "thursday_main_count", "thursday_backup_count", "junior_backup_count",
                        ):
                            if field in row.keys():
                                counts[key][field] = row[field]
                    if not entries and "workload_score" in row.keys():
                        stored_score = row["workload_score"]
                        if (
                            stored_score is not None
                            and "policy_version" in row.keys()
                            and row["policy_version"] == WORKLOAD_POLICY_VERSION
                        ):
                            counts[key]["workload_score"] = stored_score
            monthly_thursday_history.append({
                "year": hist_year,
                "month": hist_month,
                "levels": dict(month_levels),
                "thursday_counts": {
                    key: values["thursday_count"] for key, values in counts.items()
                },
            })
            if not counts:
                continue
            normal_keys = [key for key in counts if month_levels.get(key, levels.get(key, "normal")) == "normal"]
            for junior, mentors in month_pairs.items():
                mean = sum(mentors.values()) / max(len(normal_keys), 1)
                for mentor in normal_keys:
                    support_pairs[junior][mentor] += mentors.get(mentor, 0) - mean
            for key, values in counts.items():
                # Junior months are not a debt to repay after promotion.
                if month_levels.get(key, levels.get(key, "normal")) == "junior":
                    continue
                for field in COUNT_KEYS:
                    mean = sum(counts[name][field] for name in normal_keys) / max(len(normal_keys), 1)
                    history[key][field] += values[field] - mean
            if normal_keys:
                monthly_scores = {
                    key: (
                        counts[key]["workload_score"]
                        if counts[key]["workload_score"]
                        else workload_score(counts[key])
                    )
                    for key in normal_keys
                }
                mean_score = sum(monthly_scores.values()) / len(normal_keys)
                decay = (0.5 ** month_index)
                for key in normal_keys:
                    history[key]["workload_score"] += (monthly_scores[key] - mean_score) * decay
    result["history"] = dict(history)
    result["junior_support_pairs"] = {name: dict(mentors) for name, mentors in support_pairs.items()}
    result["thursday_fairness"] = thursday_fairness_policy(
        year, month, calendar, policy_members, monthly_thursday_history,
    )
    result["warnings"] = sorted(set(warnings))
    return result
