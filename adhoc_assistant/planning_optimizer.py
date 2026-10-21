"""Whole-month workload balancing, independent of storage and delivery.

The chronological scheduler supplies a feasible seed. This optimizer can change
both roles, mentoring pairs and dates together; local candidate filters must not
override the monthly historical workload target. Search is deterministic and
bounded, not a claim of a mathematically optimal schedule.
"""

from collections import Counter
from datetime import date
from heapq import nsmallest

from .planning_history import week_start
from .workload import HISTORY_WORKLOAD_MULTIPLIER, workload_increment


MAX_HISTORY_CORRECTION = 0.20
MAX_SEARCH_PASSES = 32
# Scheduling preferences only; published workload points remain policy v2.
OBJECTIVE_WEIGHTS = {
    "workload_target": 100,
    "main_role_balance": 100,
    "weekly_main_excess": 300,
    "weekly_duty_excess": 180,
    "thursday_main_history": 60,
    "thursday_backup_history": 25,
    "mentor_load": 15,
    "mentor_pair": 12,
    "same_weekday": 2,
    "adjacent_duty": 20,
    "nearby_duty": 6,
    "consecutive_main": 100,
    "repeated_personal_mentor": 30,
    "consecutive_mentor": 20,
}


def workload_targets(names, total, history):
    """Zero-sum, bounded compensation; newcomers have no catch-up debt.

    Center only established members, then project their balances onto a box
    with zero sum. Clipping each member independently would lose conservation.
    """
    if not names:
        return {}, {}, {}
    mean = total / len(names)
    known = [n for n in names if "workload_score" in history.get(n, {})]
    center = sum(history[n]["workload_score"] for n in known) / len(known) if known else 0
    balance = {n: (history[n]["workload_score"] - center) if n in known else 0.0 for n in names}
    cap = mean * MAX_HISTORY_CORRECTION
    correction = dict.fromkeys(names, 0.0)
    if known and cap:
        values = {n: balance[n] * HISTORY_WORKLOAD_MULTIPLIER for n in known}
        low, high = min(values.values()) - cap, max(values.values()) + cap
        for _ in range(60):
            shift = (low + high) / 2
            if sum(max(-cap, min(cap, v - shift)) for v in values.values()) > 0:
                low = shift
            else:
                high = shift
        for name in known:
            correction[name] = max(-cap, min(cap, values[name] - (low + high) / 2))
    return {n: mean - correction[n] for n in names}, balance, correction


class _MonthlyPlan:
    def __init__(self, schedule, people, history, config, available):
        self.people = {p["name"]: p for p in people}
        self.order = {name: index for index, name in enumerate(self.people)}
        self.normal = {n for n, p in self.people.items() if p.get("schedule_level") != "junior"}
        self.juniors = set(self.people) - self.normal
        self.history = history
        self.pair_history = config.get("junior_support_pairs", {})
        self.last_support = config.get("last_junior_support", {})
        self.last_backup = config.get("last_junior_backup")
        self.required_thursday_names = set(config.get("required_thursday_names", []))
        self.days = [date.fromisoformat(row["gregorian_date"]) for row in schedule]
        self.weeks = [week_start(day) for day in self.days]
        self.plan = [(row["main"], row["backup"]) for row in schedule]
        self.features = Counter()
        # Costs at zero may be nonzero (target/history offsets). Keep those
        # keys even for unused members/pairs so a full audit of the objective
        # agrees with incremental move deltas, including first assignments.
        for name in self.normal:
            for kind in ("load", "main", "tm", "tb", "support"):
                self.features[(kind, name)] = 0
            for junior in self.juniors:
                self.features[("pair", junior, name)] = 0
        self.valid = []
        for i, day in enumerate(self.days):
            main, backup = self.plan[i]
            # Keep unavoidable gaps visible, rather than buy fairness with gaps.
            if main not in self.people:
                self.valid.append({(main, backup)})
                continue
            mains = [n for n in self.people if available(self.people[n], day)
                     and not (day.weekday() == 3 and n in self.juniors)]
            backups = [n for n in self.normal if available(self.people[n], day)]
            if backup not in self.people:
                backups = [backup]
            self.valid.append({(m, b) for m in mains for b in backups
                               if m != b or (m in self.normal and len(backups) == 1)})
            for key, count in self.day_features(i, (main, backup)).items():
                self.features[key] += count
        # Previous-month duties affect boundary spacing and weekly limits only.
        self.prior = []
        for row in config.get("prior_assignments", []):
            day = date.fromisoformat(row["date"])
            if not self.days or day >= self.days[0]:
                continue
            pair = (row.get("main"), row.get("backup"))
            self.prior.append((day, pair))
            for role, name in zip(("main", "backup"), pair):
                if name in self.normal:
                    self.features[("wd", name, week_start(day))] += 1
                    if role == "main":
                        self.features[("wm", name, week_start(day))] += 1
        total = sum(self.features[("load", n)] for n in self.normal)
        self.targets, self.balances, self.corrections = workload_targets(sorted(self.normal), total, history)
        self.ideal_main = sum(self.features[("main", n)] for n in self.normal) / max(1, len(self.normal))
        self.thursday_limits = self.thursday_penalties(self.features)
        # Do not purchase a better monthly score by introducing extra weekly
        # stacking. These are team-wide bounds, not frozen per-person quotas:
        # exchanges may move the unavoidable excess between people and weeks.
        self.weekly_limits = self.weekly_penalties(self.features)
        self.limits = self.thursday_limits + self.weekly_limits
        self.constraint_totals = self.limits
        self.nearby = [(i, j) for i, a in enumerate(self.days) for j in range(i + 1, len(self.days))
                       if 0 < (self.days[j] - a).days <= 2]
        self.prior_edges = [(i, old, pair) for i, day in enumerate(self.days) for old, pair in self.prior
                            if 0 < (day - old).days <= 2]

    def day_features(self, i, pair):
        result = Counter()
        day, week = self.days[i], self.weeks[i]
        main, backup = pair
        junior = main in self.juniors
        for role, name in zip(("main", "backup"), pair):
            if name not in self.people:
                continue
            result[(role, name)] += 1
            if name in self.juniors:
                result[("jm", name, week)] += 1
                continue
            result[("load", name)] += workload_increment(role, "Thursday" if day.weekday() == 3 else "Other",
                                                         junior_support=junior and role == "backup")
            result[("wd", name, week)] += 1
            result[("weekday", name, day.weekday())] += 1
            if role == "main":
                result[("wm", name, week)] += 1
            if day.weekday() == 3:
                result[("tm" if role == "main" else "tb", name)] += 1
                result[("tt", name)] += 1
            if role == "backup" and junior:
                result[("support", name)] += 1
                result[("pair", main, name)] += 1
        return result

    def cost(self, key, value):
        kind, name = key[:2]
        if kind == "load":
            return OBJECTIVE_WEIGHTS["workload_target"] * (value - self.targets[name]) ** 2
        if kind in ("wm", "wd"):
            weight = OBJECTIVE_WEIGHTS["weekly_main_excess" if kind == "wm" else "weekly_duty_excess"]
            return weight * max(0, value - (1 if kind == "wm" else 2)) ** 2
        if kind in ("tm", "tb"):
            old = self.history.get(name, {}).get("thursday_main_count" if kind == "tm" else "thursday_backup_count", 0)
            return OBJECTIVE_WEIGHTS["thursday_main_history" if kind == "tm" else "thursday_backup_history"] * (value + old) ** 2
        if kind == "support":
            return OBJECTIVE_WEIGHTS["mentor_load"] * (value + self.history.get(name, {}).get("junior_backup_count", 0)) ** 2
        if kind == "pair":
            return OBJECTIVE_WEIGHTS["mentor_pair"] * (value + self.pair_history.get(name, {}).get(key[2], 0)) ** 2
        if kind == "main" and name in self.normal:
            return OBJECTIVE_WEIGHTS["main_role_balance"] * (value - self.ideal_main) ** 2
        if kind == "weekday":
            return OBJECTIVE_WEIGHTS["same_weekday"] * value ** 2
        return 0

    def thursday_penalties(self, features):
        # Preserve the seed matching's minimum repetition and total dispersion.
        return tuple(sum(max(0, features[(kind, n)] - 1) for n in self.normal)
                     for kind in ("tm", "tb")) + (sum(features[("tt", n)] ** 2 for n in self.normal),)

    @staticmethod
    def weekly_penalties(features):
        return tuple(sum(max(0, value - cap) ** 2 for key, value in features.items() if key[0] == kind)
                     for kind, cap in (("wm", 1), ("wd", 2)))

    def projected_constraints(self, delta):
        totals = list(self.constraint_totals)
        for key, change in delta.items():
            if not change:
                continue
            kind = key[0]
            value = self.features[key]
            if kind in ("tm", "tb"):
                index = 0 if kind == "tm" else 1
                totals[index] += max(0, value + change - 1) - max(0, value - 1)
            elif kind == "tt":
                totals[2] += (value + change) ** 2 - value ** 2
            elif kind in ("wm", "wd"):
                index, cap = (3, 1) if kind == "wm" else (4, 2)
                totals[index] += max(0, value + change - cap) ** 2 - max(0, value - cap) ** 2
        return tuple(totals)

    @staticmethod
    def spacing_cost(a, b, distance):
        shared = (set(a) & set(b)) - {None, "NO_AVAILABLE_PERSON", "NO_AVAILABLE_BACKUP"}
        weight = OBJECTIVE_WEIGHTS["adjacent_duty" if distance == 1 else "nearby_duty"]
        consecutive = a[0] == b[0] and a[0] in shared and distance == 1
        return len(shared) * weight + OBJECTIVE_WEIGHTS["consecutive_main"] * consecutive

    def sequence_cost(self):
        last = {n: item["backup"] for n, item in self.last_support.items()}
        previous = self.last_backup
        cost = 0
        for main, backup in self.plan:
            if main in self.juniors and backup in self.normal:
                cost += (OBJECTIVE_WEIGHTS["repeated_personal_mentor"] * (last.get(main) == backup)
                         + OBJECTIVE_WEIGHTS["consecutive_mentor"] * (previous == backup))
                last[main], previous = backup, backup
        return cost

    def try_move(self, changes, commit=False):
        changes = {i: pair for i, pair in changes.items() if pair != self.plan[i]}
        if not changes or any(pair not in self.valid[i] for i, pair in changes.items()):
            return None
        delta = Counter()
        for i, pair in changes.items():
            delta.update(self.day_features(i, pair))
            delta.subtract(self.day_features(i, self.plan[i]))
        for name in self.required_thursday_names:
            thursday_count = (
                self.features[("tm", name)] + self.features[("tb", name)]
                + delta[("tm", name)] + delta[("tb", name)]
            )
            if thursday_count < 1:
                return None
        # Preserve each junior's seed participation per week, not specific days.
        if any(change and key[0] == "jm" for key, change in delta.items()):
            return None
        projected = self.projected_constraints(delta)
        if any(new > limit for new, limit in zip(projected, self.limits)):
            return None
        difference = sum(self.cost(key, self.features[key] + change) - self.cost(key, self.features[key])
                         for key, change in delta.items() if change)
        self.features.update(delta)
        edges = [(i, j) for i, j in self.nearby if i in changes or j in changes]
        old = {i: self.plan[i] for i in changes}
        difference -= self.sequence_cost()
        for i, j in edges:
            difference -= self.spacing_cost(self.plan[i], self.plan[j], (self.days[j] - self.days[i]).days)
        for i, day, pair in self.prior_edges:
            if i in changes:
                difference -= self.spacing_cost(pair, self.plan[i], (self.days[i] - day).days)
        for i, pair in changes.items():
            self.plan[i] = pair
        difference += self.sequence_cost()
        for i, j in edges:
            difference += self.spacing_cost(self.plan[i], self.plan[j], (self.days[j] - self.days[i]).days)
        for i, day, pair in self.prior_edges:
            if i in changes:
                difference += self.spacing_cost(pair, self.plan[i], (self.days[i] - day).days)
        if not commit:
            for i, pair in old.items():
                self.plan[i] = pair
            self.features.subtract(delta)
        else:
            self.constraint_totals = projected
        return difference

    def improve(self):
        # A sweep optimizes entire daily pairs, then swaps roles across dates.
        # This permits trading a Thursday/mentoring duty for ordinary duties.
        for _ in range(MAX_SEARCH_PASSES):
            changed = False
            for i in range(len(self.plan)):
                best, move = -1e-7, None
                for pair in sorted(self.valid[i], key=lambda p: tuple(self.order.get(n, -1) for n in p)):
                    candidate = {i: pair}
                    delta = self.try_move(candidate)
                    if delta is not None and delta < best:
                        best, move = delta, candidate
                if move:
                    self.try_move(move, commit=True)
                    changed = True
            # Select the best two-date exchange, including moving junior dates
            # within their week and exchanging a main with another day's backup.
            best, move = -1e-7, None
            for i in range(len(self.plan)):
                for j in range(i + 1, len(self.plan)):
                    a, b = self.plan[i], self.plan[j]
                    candidates = [{i: b, j: a}]
                    for r in range(2):
                        for s in range(2):
                            x, y = list(a), list(b)
                            x[r], y[s] = y[s], x[r]
                            candidates.append({i: tuple(x), j: tuple(y)})
                    for candidate in candidates:
                        delta = self.try_move(candidate)
                        if delta is not None and delta < best:
                            best, move = delta, candidate
            if move:
                self.try_move(move, commit=True)
                changed = True
            if not changed:
                # A mentor transfer may be bad alone but good when compensated
                # by an independent main/backup reassignment on another date.
                # Plain swaps cannot express all of these workload trades.
                move = self.compensating_move()
                if move is None:
                    break
                self.try_move(move, commit=True)

    def compensating_move(self):
        options = []
        for i, current in enumerate(self.plan):
            buckets = {}
            before = self.day_features(i, current)
            for pair in sorted(self.valid[i], key=lambda p: tuple(self.order.get(n, -1) for n in p)):
                if pair == current:
                    continue
                delta = self.day_features(i, pair)
                delta.subtract(before)
                delta = {key: value for key, value in delta.items() if value}
                if any(key[0] == "jm" for key in delta):
                    continue
                cost = sum(self.cost(k, self.features[k] + v) - self.cost(k, self.features[k])
                           for k, v in delta.items())
                kind = (pair[0] != current[0], pair[1] != current[1])
                buckets.setdefault(kind, []).append((cost, pair, delta))
            for bucket in buckets.values():
                # Keep role-changing alternatives even when a cheap backup-only
                # move would otherwise occupy every beam slot. No temporary
                # violation is committed; combined moves are validated together.
                for cost, pair, delta in sorted(bucket, key=lambda item: item[0])[:2]:
                    options.append((i, pair, delta, cost))
        promising = []
        for index, (i, a, da, ca) in enumerate(options):
            for j, b, db, cb in options[index + 1:]:
                if i == j:
                    continue
                cost = ca + cb
                for key in sorted(da.keys() & db.keys()):
                    value = self.features[key]
                    cost += (self.cost(key, value + da[key] + db[key]) + self.cost(key, value)
                             - self.cost(key, value + da[key]) - self.cost(key, value + db[key]))
                delta = Counter(da)
                delta.update(db)
                if any(new > limit for new, limit in zip(self.projected_constraints(delta), self.limits)):
                    continue
                promising.append((cost, i, a, j, b))
        best, move = -1e-7, None
        for _, i, a, j, b in nsmallest(64, promising, key=lambda item: item[0]):
            candidate = {i: a, j: b}
            delta = self.try_move(candidate)
            if delta is not None and delta < best:
                best, move = delta, candidate
        return move


def optimize_month(schedule, people, history, config, available):
    """Return new entries plus auditable per-normal workload targets."""
    state = _MonthlyPlan(schedule, people, history, config, available)
    state.improve()
    result = []
    for entry, (main, backup) in zip(schedule, state.plan):
        row = {**entry, "main": main, "backup": backup}
        if main in state.people:
            row["main_schedule_level"] = state.people[main].get("schedule_level", "normal")
        result.append(row)
    audit = {n: {"workload_target": round(state.targets[n], 4),
                 "history_workload_balance": round(state.balances[n], 4),
                 "history_workload_correction": round(state.corrections[n], 4)} for n in state.targets}
    return result, audit
