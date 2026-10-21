"""Monthly workload scoring and ranking, shared by planning and reports."""

from __future__ import annotations


WORKLOAD_POLICY_VERSION = "v2"
# Human-facing scale only. Scheduling and historical balancing continue to use
# the uncapped integer score below.
WORKLOAD_INDEX_REFERENCE = 34
WORKLOAD_INDEX_MAX = 10
# Historical surplus/deficit should be strong enough to move several duties,
# without overwhelming availability, weekly spreading, and the current month.
HISTORY_WORKLOAD_MULTIPLIER = 1
# Scheduling-only preferences: balance assignment roles and avoid stacking a
# person's duties into the same Saturday-Friday week when alternatives exist.
ROLE_BALANCE_WEIGHT = 2
WEEKLY_DUTY_PENALTY = 3
NORMAL_WEEKLY_DUTY_CAP = 2
WORKLOAD_WEIGHTS = {
    "main": 3,
    "backup": 1,
    "thursday_main_extra": 3,
    "thursday_backup_extra": 1,
    "junior_support_extra": 4,
}


def workload_increment(role: str, weekday: str, *, junior_support: bool = False) -> int:
    """Points added by assigning one duty to a person."""
    value = WORKLOAD_WEIGHTS[role]
    if weekday == "Thursday":
        value += WORKLOAD_WEIGHTS[f"thursday_{role}_extra"]
    if role == "backup" and junior_support:
        value += WORKLOAD_WEIGHTS["junior_support_extra"]
    return value


def workload_score(counts: dict) -> int:
    """Compute the auditable monthly score from distinct duty counts."""
    return (
        int(counts.get("main_count", 0)) * WORKLOAD_WEIGHTS["main"]
        + int(counts.get("backup_count", 0)) * WORKLOAD_WEIGHTS["backup"]
        + int(counts.get("thursday_main_count", 0)) * WORKLOAD_WEIGHTS["thursday_main_extra"]
        + int(counts.get("thursday_backup_count", 0)) * WORKLOAD_WEIGHTS["thursday_backup_extra"]
        + int(counts.get("junior_backup_count", 0)) * WORKLOAD_WEIGHTS["junior_support_extra"]
    )


def workload_index(score: int | float) -> float:
    """Map a raw workload score to the capped, human-facing 0–10 scale.

    A raw score of 34 is the reference for 10/10. This is presentation only;
    never feed the index into the scheduler or historical compensation.
    """
    scaled = max(0.0, float(score)) * WORKLOAD_INDEX_MAX / WORKLOAD_INDEX_REFERENCE
    return round(min(float(WORKLOAD_INDEX_MAX), scaled), 1)


def rank_workloads(stats: dict[str, dict], levels: dict[str, str] | None = None) -> dict[str, dict]:
    """Return score/rank metadata. Juniors receive a score but no normal-team rank.

    Ties use competition ranking: 1, 1, 3. A lower rank means less workload.
    """
    levels = levels or {}
    result = {}
    for name, raw in stats.items():
        values = dict(raw)
        level = levels.get(name, values.get("schedule_level", "normal"))
        values["schedule_level"] = level
        values["workload_score"] = workload_score(values)
        values["workload_rank"] = None
        values["workload_rank_population"] = 0
        result[name] = values

    normal = sorted(
        (name for name, values in result.items() if values["schedule_level"] != "junior"),
        key=lambda name: (result[name]["workload_score"], name.casefold()),
    )
    population = len(normal)
    previous_score = None
    previous_rank = None
    for position, name in enumerate(normal, start=1):
        score = result[name]["workload_score"]
        rank = previous_rank if score == previous_score else position
        result[name]["workload_rank"] = rank
        result[name]["workload_rank_population"] = population
        previous_score, previous_rank = score, rank
    return result


def apply_workload_metrics(stats: dict[str, dict], levels: dict[str, str] | None = None) -> None:
    """Add score, policy level, and rank in place to scheduler stats."""
    for name, values in rank_workloads(stats, levels).items():
        stats[name].update(values)
