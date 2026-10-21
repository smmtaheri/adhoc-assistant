from collections import defaultdict
import hashlib
from datetime import date, timedelta
from typing import Any

from .calendars import display_day, format_date, format_weekday, month_days
from .config import add_history
from .constants import SCORE_WEIGHTS, WEEKDAY_NAMES
from .planning_history import week_start
from .workload import (
    HISTORY_WORKLOAD_MULTIPLIER,
    NORMAL_WEEKLY_DUTY_CAP,
    ROLE_BALANCE_WEIGHT,
    WEEKLY_DUTY_PENALTY,
    apply_workload_metrics,
    workload_increment,
    workload_score,
)


def empty_person_stats() -> dict[str, Any]:
    return {
        "main_count": 0,
        "backup_count": 0,
        "total_count": 0,
        "thursday_count": 0,
        "thursday_main_count": 0,
        "thursday_backup_count": 0,
        "junior_backup_count": 0,
        "weekday_count": defaultdict(int),
    }


def month_workdays(year: int, month: int, calendar_type: str) -> list[date]:
    """Return all days in the month except Fridays."""
    days = []
    for current in month_days(year, month, calendar_type):
        # Python: Monday=0 ... Friday=4 ... Sunday=6
        if current.weekday() == 4:
            continue

        days.append(current)

    return days


def range_workdays(start_date: date, end_date: date) -> list[date]:
    """Return all days in an inclusive custom range except Fridays."""
    if end_date < start_date:
        raise ValueError("end_date must be on or after start_date.")

    days = []
    current = start_date
    while current <= end_date:
        if current.weekday() != 4:
            days.append(current)
        current += timedelta(days=1)
    return days


def is_available(person: dict, current_day: date) -> bool:
    date_str = current_day.isoformat()
    weekday = WEEKDAY_NAMES[current_day.weekday()].lower()

    unavailable_dates = set(person.get("unavailable_dates", []))
    unavailable_weekdays = set(
        day.lower() for day in person.get("unavailable_weekdays", [])
    )

    if date_str in unavailable_dates:
        return False

    if weekday in unavailable_weekdays:
        return False

    return True


def score_candidate(
    person: dict,
    current_day: date,
    role: str,
    stats: dict,
    history: dict,
    previous_main: str | None,
    junior_support: bool = False,
    weekly_duty_count: int = 0,
) -> float:
    """Lower score means a fairer candidate."""
    name = person["name"]
    weekday = WEEKDAY_NAMES[current_day.weekday()]
    person_stats = stats[name]
    person_history = history.get(name, {})

    score = workload_score(person_stats)
    score += person_history.get("workload_score", 0) * HISTORY_WORKLOAD_MULTIPLIER
    score += workload_increment(role, weekday, junior_support=junior_support)
    role_gap = person_stats["backup_count"] - person_stats["main_count"]
    score += (-role_gap if role == "main" else role_gap) * ROLE_BALANCE_WEIGHT
    score += weekly_duty_count * WEEKLY_DUTY_PENALTY

    if role == "main" and previous_main == name:
        score += SCORE_WEIGHTS["consecutive_main"]

    score += person_stats["weekday_count"][weekday] * SCORE_WEIGHTS["same_weekday"]

    return score


def choose_person(
    people: list[dict],
    current_day: date,
    role: str,
    stats: dict,
    history: dict,
    previous_main: str | None = None,
    exclude_names: set[str] | None = None,
    rotation: str = "",
    avoid_names: set[str] | None = None,
    weekly_duty_counts: dict | None = None,
) -> dict | None:
    exclude_names = exclude_names or set()

    candidates = [
        person
        for person in people
        if person["name"] not in exclude_names and is_available(person, current_day)
        and not (role == "backup" and person.get("schedule_level") == "junior")
    ]

    if not candidates:
        return None

    weekly_duty_counts = weekly_duty_counts or {}
    under_weekly_cap = [
        person for person in candidates
        if person.get("schedule_level") == "junior"
        or weekly_duty_counts.get(
            (person["name"], week_start(current_day)), 0,
        ) < NORMAL_WEEKLY_DUTY_CAP
    ]
    if under_weekly_cap:
        candidates = under_weekly_cap

    # Consecutive/near-consecutive duties are a soft constraint: use a nearby
    # alternative when available, but never make an otherwise coverable day empty.
    avoid_names = avoid_names or set()
    alternatives = [person for person in candidates if person["name"] not in avoid_names]
    if alternatives:
        candidates = alternatives

    weekday = WEEKDAY_NAMES[current_day.weekday()]

    def candidate_sort_key(person: dict) -> tuple:
        if weekday == "Thursday":
            person_stats = stats[person["name"]]
            role_thursday_key = (
                "thursday_main_count" if role == "main" else "thursday_backup_count"
            )
            return (
                person_stats[role_thursday_key],
                person_stats["thursday_count"],
                score_candidate(
                    person=person,
                    current_day=current_day,
                    role=role,
                    stats=stats,
                    history=history,
                    previous_main=previous_main,
                    weekly_duty_count=weekly_duty_counts.get(
                        (person["name"], week_start(current_day)), 0,
                    ),
                ),
                rotation_key(person["name"], rotation),
            )
        return (
            score_candidate(
                person=person,
                current_day=current_day,
                role=role,
                stats=stats,
                history=history,
                previous_main=previous_main,
                weekly_duty_count=weekly_duty_counts.get(
                    (person["name"], week_start(current_day)), 0,
                ),
            ),
            rotation_key(person["name"], rotation),
        )

    candidates.sort(
        key=candidate_sort_key
    )

    return candidates[0]


def rotation_key(name: str, rotation: str) -> str:
    """Stable within a preview, rotated between months; no alphabetical preference."""
    return hashlib.sha256(f"{rotation}:{name}".encode()).hexdigest()


def choose_junior_backup(people, main, day, stats, history, pairs, pair_history,
                         last_for_junior, last_backup, rotation, avoid_names=None,
                         weekly_duty_counts=None):
    """Rotate mentoring work, including Thursdays, without relaxing availability."""
    candidates = [p for p in people if p.get("schedule_level") != "junior"
                  and p["name"] != main["name"] and is_available(p, day)]
    if not candidates:
        return None
    weekly_duty_counts = weekly_duty_counts or {}
    under_weekly_cap = [
        p for p in candidates
        if weekly_duty_counts.get((p["name"], week_start(day)), 0)
        < NORMAL_WEEKLY_DUTY_CAP
    ]
    if under_weekly_cap:
        candidates = under_weekly_cap
    avoid_names = avoid_names or set()
    alternatives = [p for p in candidates if p["name"] not in avoid_names]
    if alternatives:
        candidates = alternatives
    # Keep a junior from repeatedly relying on the same mentor, and avoid
    # consecutive junior-support duties for a mentor when another choice exists.
    for previous in (last_for_junior.get(main["name"]), last_backup):
        alternatives = [p for p in candidates if p["name"] != previous]
        if alternatives:
            candidates = alternatives

    def key(person):
        name = person["name"]
        return (
            stats[name]["junior_backup_count"] + history.get(name, {}).get("junior_backup_count", 0),
            pairs[(main["name"], name)] + pair_history.get(main["name"], {}).get(name, 0),
            stats[name]["thursday_backup_count"] if day.weekday() == 3 else 0,
            score_candidate(
                person, day, "backup", stats, history, None,
                junior_support=True,
                weekly_duty_count=weekly_duty_counts.get(
                    (name, week_start(day)), 0,
                ),
            ),
            rotation_key(name, rotation),
        )

    return min(candidates, key=key)


def match_junior_days(people, days, weekly_counts, excluded=()):
    """Reserve scarce weekdays using one junior slot per person/week."""
    juniors = [p for p in people if p.get("schedule_level") == "junior"]
    owners = {}
    people_by_name = {p["name"]: p for p in juniors}

    def assign(day, seen):
        for person in sorted(juniors, key=lambda p: rotation_key(p["name"], str(week_start(day)))):
            slot = (person["name"], week_start(day))
            if slot in seen or slot in excluded or weekly_counts[slot] or not is_available(person, day):
                continue
            seen.add(slot)
            if slot not in owners or assign(owners[slot], seen):
                owners[slot] = day
                return True
        return False

    for day in days:
        assign(day, set())
    return {day: people_by_name[name] for (name, _), day in owners.items()}


def _match_required_thursday_slots(people, thursdays, due_names, rotation, history):
    """Match each feasible due member to one distinct Thursday role/date slot."""
    normal = [p for p in people if p.get("schedule_level") != "junior"]
    people_by_name = {p["name"]: p for p in normal}
    slots_by_name = {}
    for name in due_names:
        person = people_by_name.get(name)
        if person is None:
            continue
        options = []
        for day in thursdays:
            if not is_available(person, day):
                continue
            options.append((day, "main"))
            if any(other["name"] != name and is_available(other, day) for other in normal):
                options.append((day, "backup"))
        old = history.get(name, {})
        options.sort(key=lambda slot: (
            old.get(f"thursday_{slot[1]}_count", 0),
            rotation_key(name, f"{rotation}:thursday:{slot[0]}:{slot[1]}"),
        ))
        slots_by_name[name] = options

    slot_owners = {}

    def assign(name, seen_slots):
        for slot in slots_by_name.get(name, []):
            if slot in seen_slots:
                continue
            seen_slots.add(slot)
            owner = slot_owners.get(slot)
            if owner is None or assign(owner, seen_slots):
                slot_owners[slot] = name
                return True
        return False

    ordered_names = sorted(
        slots_by_name,
        key=lambda name: (
            len(slots_by_name[name]),
            rotation_key(name, f"{rotation}:required-thursday"),
        ),
    )
    for name in ordered_names:
        assign(name, set())

    forced_main, forced_backup = {}, {}
    for (day, role), name in slot_owners.items():
        (forced_main if role == "main" else forced_backup)[day] = people_by_name[name]
    return forced_main, forced_backup


def plan_thursdays(
    people, days, role, history, rotation, weekly_counts, main_plan=None,
    forced_days=(), forced_assignments=None, reserved_other_role=None,
):
    """Minimum-cost maximum matching across ALL Thursdays, with convex repeat cost.

    Source->person slots penalize repeat ownership ahead of historical costs.
    Junior person->week edges enforce one assignment per Saturday-Friday week.
    Residual edges allow earlier choices to move when later dates are constrained.
    """
    thursdays = [day for day in days if day.weekday() == 3]
    eligible = [p for p in people if p.get("schedule_level") != "junior"]
    forced_assignments = forced_assignments or {}
    reserved_other_role = reserved_other_role or {}
    graph = defaultdict(list)

    def edge(start, end, capacity, cost):
        forward = [end, len(graph[end]), capacity, cost]
        reverse = [start, len(graph[start]), 0, -cost]
        graph[start].append(forward)
        graph[end].append(reverse)
        return forward

    source, sink = ("source",), ("sink",)
    candidates = []
    ranks = {p["name"]: rank for rank, p in enumerate(sorted(eligible, key=lambda p: rotation_key(p["name"], rotation)))}
    for person in eligible:
        name = person["name"]
        old = history.get(name, {})
        historical = (
            old.get(f"thursday_{role}_count", 0) * 1000
            + old.get("thursday_count", 0) * 100
            + old.get(f"{role}_count", 0) * 20
            + old.get("workload_score", 0) * 10 * HISTORY_WORKLOAD_MULTIPLIER
        )
        if role == "backup":
            historical += sum(p["name"] == name for p in (main_plan or {}).values()) * 100
        cost = round(historical * (len(eligible) + 1)) + ranks[name]
        candidates.append((person, cost))
    # A single repeat must cost more than any complete rearrangement of history costs.
    repeat_cost = (max((abs(cost) for _, cost in candidates), default=0) + 1) * (len(thursdays) + 1) * 4
    assignments = []
    for person, cost in candidates:
        name = person["name"]
        node = ("person", name)
        for slot in range(len(thursdays)):
            edge(source, node, 1, slot * repeat_cost + cost)
        weeks = set()
        for day in thursdays:
            forced_name = forced_assignments.get(day, {}).get("name")
            if forced_name is not None and forced_name != name:
                continue
            if reserved_other_role.get(day, {}).get("name") == name:
                continue
            if not is_available(person, day):
                continue
            if role == "backup" and (main_plan or {}).get(day, {}).get("name") == name:
                continue
            start = node
            if person.get("schedule_level") == "junior":
                week = week_start(day)
                if weekly_counts[(name, week)] >= 1:
                    continue
                scarce = [d for d in forced_days if week_start(d) == week]
                if scarce and any(p.get("schedule_level") != "junior" and is_available(p, day) for p in people):
                    before = match_junior_days(people, scarce, weekly_counts)
                    after = match_junior_days(people, scarce, weekly_counts, {(name, week)})
                    if len(after) < len(before):
                        continue
                start = ("week", name, week)
                if week not in weeks:
                    edge(node, start, 1, 0)
                    weeks.add(week)
            assignments.append((day, person, edge(start, ("date", day), 1, 0)))
    for day in thursdays:
        edge(("date", day), sink, 1, 0)
    while True:
        distance, previous = {source: 0}, {}
        for _ in range(len(graph) - 1):
            changed = False
            for start in list(graph):
                if start not in distance:
                    continue
                for index, item in enumerate(graph[start]):
                    end, _, capacity, cost = item
                    if capacity and distance[start] + cost < distance.get(end, float("inf")):
                        distance[end] = distance[start] + cost
                        previous[end] = (start, index)
                        changed = True
            if not changed:
                break
        if sink not in previous:
            break
        end = sink
        while end != source:
            start, index = previous[end]
            item = graph[start][index]
            item[2] -= 1
            graph[end][item[1]][2] += 1
            end = start
    return {day: person for day, person, item in assignments if item[2] == 0}


def _build_initial_schedule(config: dict, db_history: dict | None = None) -> tuple[list[dict], dict]:
    calendar_type = config["calendar"]
    year = config["year"]
    month = config["month"]
    people = config["people"]
    history = add_history(db_history or {}, config.get("history", {}))
    holidays = config.get("holidays", {})

    if config.get("start_date") and config.get("end_date"):
        days = range_workdays(config["start_date"], config["end_date"])
    else:
        days = month_workdays(year, month, calendar_type)

    stats = defaultdict(empty_person_stats)
    for person in people:
        stats[person["name"]]

    schedule = []
    previous_main = None
    rotation = f"{calendar_type}:{year}-{month:02d}"
    weekly_counts = defaultdict(int)
    weekly_duty_counts = defaultdict(int)
    duty_dates = defaultdict(set)
    junior_pairs = defaultdict(int)
    pair_history = config.get("junior_support_pairs", {})
    last_for_junior = {name: item["backup"] for name, item in config.get("last_junior_support", {}).items()}
    last_junior_backup = config.get("last_junior_backup")
    for entry in config.get("prior_assignments", []):
        workday = date.fromisoformat(entry["date"])
        if days and workday < days[0]:
            key = week_start(workday)
            main_name = entry.get("main")
            backup_name = entry.get("backup")
            if main_name and not main_name.startswith("NO_AVAILABLE"):
                weekly_counts[(main_name, key)] += 1
                weekly_duty_counts[(main_name, key)] += 1
                duty_dates[main_name].add(workday)
            if backup_name and not backup_name.startswith("NO_AVAILABLE"):
                weekly_duty_counts[(backup_name, key)] += 1
                duty_dates[backup_name].add(workday)
    forced_days = [day for day in days if day.weekday() != 3 and not any(
        p.get("schedule_level") != "junior" and is_available(p, day) for p in people
    )]
    thursdays = [day for day in days if day.weekday() == 3]
    forced_thursday_main, forced_thursday_backup = _match_required_thursday_slots(
        people,
        thursdays,
        config.get("thursday_fairness", {}).get("due_names", []),
        rotation,
        history,
    )
    thursday_main = plan_thursdays(
        people, days, "main", history, rotation, weekly_counts,
        forced_days=forced_days,
        forced_assignments=forced_thursday_main,
        reserved_other_role=forced_thursday_backup,
    )
    thursday_backup = plan_thursdays(
        people, days, "backup", history, rotation, weekly_counts, thursday_main,
        forced_assignments=forced_thursday_backup,
        reserved_other_role=forced_thursday_main,
    )
    thursday_backup = {
        day: person for day, person in thursday_backup.items()
        if day in thursday_main
    }
    config["required_thursday_names"] = sorted({
        person["name"]
        for day, person in forced_thursday_main.items()
        if thursday_main.get(day, {}).get("name") == person["name"]
    } | {
        person["name"]
        for day, person in forced_thursday_backup.items()
        if thursday_backup.get(day, {}).get("name") == person["name"]
    })
    # Reserve Thursday duties before assigning earlier days, so a person is
    # not greedily selected on Wednesday and then again on Thursday.
    for day, person in thursday_main.items():
        name = person["name"]
        key = week_start(day)
        weekly_counts[(name, key)] += 1
        weekly_duty_counts[(name, key)] += 1
        duty_dates[name].add(day)
    for day, person in thursday_backup.items():
        name = person["name"]
        weekly_duty_counts[(name, week_start(day))] += 1
        duty_dates[name].add(day)
    reserved_weeks = {
        (person["name"], week_start(day)): day
        for day, person in thursday_main.items()
        if person.get("schedule_level") == "junior"
    }
    forced_main = match_junior_days(people, forced_days, weekly_counts, set(reserved_weeks))
    reserved_weeks.update({(person["name"], week_start(day)): day for day, person in forced_main.items()})

    for current_day in days:
        weekday = WEEKDAY_NAMES[current_day.weekday()]
        gregorian_date = current_day.isoformat()
        display_date = format_date(current_day, calendar_type)
        display_weekday = format_weekday(current_day, calendar_type)
        holiday_name = holidays.get(gregorian_date, "")

        main_candidates = [
            person for person in people
            if person.get("schedule_level") != "junior" or (
                weekly_counts[(person["name"], week_start(current_day))] == 0
                and reserved_weeks.get((person["name"], week_start(current_day)), current_day) == current_day
            )
        ]
        # Prefer a junior main if otherwise the only normal member would have to
        # fill both roles, provided this does not break a reserved junior week.
        available = [p for p in main_candidates if is_available(p, current_day)]
        if weekday != "Thursday":
            under_weekly_cap = [
                p for p in available
                if p.get("schedule_level") == "junior"
                or weekly_duty_counts[(p["name"], week_start(current_day))]
                < NORMAL_WEEKLY_DUTY_CAP
            ]
            if under_weekly_cap:
                available = under_weekly_cap
            unused_this_week = [
                p for p in available
                if weekly_counts[(p["name"], week_start(current_day))] == 0
            ]
            if unused_this_week:
                available = unused_this_week
        normal_available = [p for p in available if p.get("schedule_level") != "junior"]
        junior_available = [p for p in available if p.get("schedule_level") == "junior"]
        if len(normal_available) <= 1 and junior_available:
            available = junior_available
        main = thursday_main.get(current_day) if weekday == "Thursday" else forced_main.get(current_day) or choose_person(
            people=available,
            current_day=current_day,
            role="main",
            stats=stats,
            history=history,
            previous_main=previous_main,
            rotation=rotation,
            avoid_names={
                name for name, dates in duty_dates.items()
                if any(0 < abs((current_day - assigned).days) <= 2 for assigned in dates)
            },
            weekly_duty_counts=weekly_duty_counts,
        )

        if main is None:
            schedule.append(
                {
                    "gregorian_date": gregorian_date,
                    "date": display_date,
                    "day": display_day(current_day, calendar_type),
                    "weekday": display_weekday,
                    "holiday": holiday_name,
                    "main": "NO_AVAILABLE_PERSON",
                    "backup": "NO_AVAILABLE_BACKUP",
                }
            )
            continue

        backup = thursday_backup.get(current_day) if weekday == "Thursday" else choose_person(
            people=people,
            current_day=current_day,
            role="backup",
            stats=stats,
            history=history,
            previous_main=previous_main,
            exclude_names={main["name"]},
            rotation=rotation,
            avoid_names={
                name for name, dates in duty_dates.items()
                if any(0 < abs((current_day - assigned).days) <= 2 for assigned in dates)
            },
            weekly_duty_counts=weekly_duty_counts,
        )
        if main.get("schedule_level") == "junior":
            backup = choose_junior_backup(
                people, main, current_day, stats, history, junior_pairs, pair_history,
                last_for_junior, last_junior_backup, rotation,
                avoid_names={
                    name for name, dates in duty_dates.items()
                    if any(0 < abs((current_day - assigned).days) <= 2 for assigned in dates)
                },
                weekly_duty_counts=weekly_duty_counts,
            )

        main_name = main["name"]
        backup_name = (
            backup["name"] if backup else
            main_name if main.get("schedule_level") != "junior" else "NO_AVAILABLE_BACKUP"
        )

        schedule.append(
            {
                "gregorian_date": gregorian_date,
                "date": display_date,
                "day": display_day(current_day, calendar_type),
                "weekday": display_weekday,
                "holiday": holiday_name,
                "main": main_name,
                "backup": backup_name,
                "main_schedule_level": main.get("schedule_level", "normal"),
            }
        )

        stats[main_name]["main_count"] += 1
        if weekday != "Thursday":
            weekly_counts[(main_name, week_start(current_day))] += 1
            weekly_duty_counts[(main_name, week_start(current_day))] += 1
        stats[main_name]["total_count"] += 1
        stats[main_name]["weekday_count"][weekday] += 1

        if weekday == "Thursday":
            stats[main_name]["thursday_count"] += 1
            stats[main_name]["thursday_main_count"] += 1

        if backup_name != "NO_AVAILABLE_BACKUP":
            stats[backup_name]["backup_count"] += 1
            stats[backup_name]["total_count"] += 1
            stats[backup_name]["weekday_count"][weekday] += 1
            if main.get("schedule_level") == "junior":
                stats[backup_name]["junior_backup_count"] += 1
                junior_pairs[(main_name, backup_name)] += 1
                last_for_junior[main_name] = backup_name
                last_junior_backup = backup_name
            if weekday != "Thursday":
                weekly_duty_counts[(backup_name, week_start(current_day))] += 1

        if weekday == "Thursday" and backup_name != "NO_AVAILABLE_BACKUP":
            stats[backup_name]["thursday_count"] += 1
            stats[backup_name]["thursday_backup_count"] += 1

        previous_main = main_name
        duty_dates[main_name].add(current_day)
        if backup_name != "NO_AVAILABLE_BACKUP":
            duty_dates[backup_name].add(current_day)

    apply_workload_metrics(
        stats,
        {person["name"]: person.get("schedule_level", "normal") for person in people},
    )
    return schedule, stats


def build_schedule(config: dict, db_history: dict | None = None) -> tuple[list[dict], dict]:
    """Seed hard constraints, then balance weighted workload across the month."""
    from .planning_optimizer import optimize_month

    rotation = f"{config['calendar']}:{config['year']}-{config['month']:02d}"
    people = sorted(config["people"], key=lambda p: rotation_key(p["name"], rotation))
    config = {**config, "people": people}
    schedule, _ = _build_initial_schedule(config, db_history)
    history = add_history(db_history or {}, config.get("history", {}))
    schedule, audit = optimize_month(schedule, people, history, config, is_available)
    # Derive all counts from the final plan, not the chronological seed.
    stats = {p["name"]: empty_person_stats() for p in people}
    levels = {p["name"]: p.get("schedule_level", "normal") for p in people}
    for row in schedule:
        day = date.fromisoformat(row["gregorian_date"])
        weekday = WEEKDAY_NAMES[day.weekday()]
        for role in ("main", "backup"):
            name = row[role]
            if name not in stats:
                continue
            values = stats[name]
            values[f"{role}_count"] += 1
            values["total_count"] += 1
            values["weekday_count"][weekday] += 1
            if day.weekday() == 3:
                values["thursday_count"] += 1
                values[f"thursday_{role}_count"] += 1
            if role == "backup" and levels.get(row["main"]) == "junior":
                values["junior_backup_count"] += 1
    apply_workload_metrics(stats, levels)
    for name, values in audit.items():
        stats[name].update(values)
    return schedule, stats


def stats_to_plain_dict(stats: dict) -> dict[str, dict]:
    plain = {
        name: {
            "main_count": stat["main_count"],
            "backup_count": stat["backup_count"],
            "total_count": stat["total_count"],
            "thursday_count": stat.get("thursday_count", 0),
            "thursday_main_count": stat.get("thursday_main_count", 0),
            "thursday_backup_count": stat.get("thursday_backup_count", 0),
            "junior_backup_count": stat.get("junior_backup_count", 0),
            "schedule_level": stat.get("schedule_level", "normal"),
        }
        for name, stat in stats.items()
    }
    return apply_plain_workload_metrics(plain, stats)


def apply_plain_workload_metrics(plain: dict, raw_stats: dict | None = None) -> dict:
    """Fill derived fields while preserving any already-snapshotted rank."""
    from .workload import rank_workloads

    computed = rank_workloads(plain)
    if raw_stats is not None:
        for name, values in computed.items():
            original = raw_stats.get(name, {})
            for key in ("workload_score", "workload_rank", "workload_rank_population",
                        "workload_target", "history_workload_balance", "history_workload_correction"):
                if key in original:
                    values[key] = original[key]
    return computed
