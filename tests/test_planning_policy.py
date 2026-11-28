"""Offline policy regressions. Every database and exported artifact is temporary."""

import json
import sqlite3
import tempfile
import unittest
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import test_bot_business as fixtures
from adhoc_assistant.calendars import month_days
from adhoc_assistant.planning_history import (
    load_planning_history, thursday_fairness_policy, week_start,
)
from adhoc_assistant.planning_optimizer import workload_targets
from adhoc_assistant.scheduler import build_schedule, empty_person_stats, score_candidate
from adhoc_assistant.telegram_bot.repository import AvailabilityResponse, BotRepository
from adhoc_assistant.telegram_bot.service import (
    assignment_summary_message, build_review_report, handle_user_admin_command,
    parse_args, summary_text,
)
from adhoc_assistant.telegram_bot.settings import Member
from adhoc_assistant.workload import HISTORY_WORKLOAD_MULTIPLIER, rank_workloads, workload_score


class PlanningPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = BotRepository(self.root / "adhoc.sqlite3")

    def config(self, people, **overrides):
        return {"calendar": "gregorian", "year": 2026, "month": 8,
                "people": people, **overrides}

    def add(self, name, level="normal", telegram_id=None):
        self.repo.upsert_user(username=name, display_name=name.title(), role="backend",
                              access_level="member", telegram_id=telegram_id,
                              schedule_level=level)

    def test_workload_formula_and_normal_only_competition_ranks(self):
        counts = {
            "main_count": 1, "backup_count": 1,
            "thursday_main_count": 1, "thursday_backup_count": 1,
            "junior_backup_count": 1,
        }
        self.assertEqual(workload_score(counts), 12)
        ranked = rank_workloads({
            "light": {"main_count": 1},
            "tie": {"main_count": 1},
            "loaded": {"main_count": 2},
            "junior": {"main_count": 1, "schedule_level": "junior"},
        })
        self.assertEqual((ranked["light"]["workload_rank"], ranked["tie"]["workload_rank"]), (1, 1))
        self.assertEqual(ranked["loaded"]["workload_rank"], 3)
        self.assertIsNone(ranked["junior"]["workload_rank"])
        self.assertEqual(ranked["junior"]["workload_score"], 3)

    def test_personal_schedule_message_includes_workload_and_monthly_rank(self):
        normal = Member("Member", 1, "member", "backend", True)
        junior = Member("Junior", 2, "junior", "backend", True, schedule_level="junior")
        survey = fixtures.seed_collecting_survey(
            self.repo, year=2026, month=8, participants=[normal, junior],
        )
        members = {member.username: member for member in self.repo.list_survey_participants(survey.id)}
        stats = {
            "member": {"main_count": 1},
            "junior": {"main_count": 1, "schedule_level": "junior"},
        }
        normal_message = assignment_summary_message(members["member"], survey, [], "fa", stats)
        junior_message = assignment_summary_message(members["junior"], survey, [], "fa", stats)
        self.assertIn("لود کاری: 0.9 از ۱۰", normal_message)
        self.assertIn("رتبه 1 از 1", normal_message)
        self.assertIn("لود کاری: 0.9 از ۱۰", junior_message)
        self.assertIn("در رتبه‌بندی اعضای نرمال نیست", junior_message)

    def test_monthly_preview_report_shows_workload_and_rank(self):
        stats = {
            "light": {"main_count": 1, "backup_count": 0, "total_count": 1},
            "junior": {"main_count": 1, "backup_count": 0, "total_count": 1,
                       "schedule_level": "junior"},
        }
        report = summary_text(stats, "gregorian", "fa")
        self.assertIn("لود کاری", report)
        self.assertEqual(report.count("0.9 از ۱۰"), 2)
        self.assertIn("رتبه 1 از 1", report)
        self.assertIn("جونیور (در رتبه‌بندی اعضای نرمال نیست)", report)

    def legacy_entries(self, rows, year=2026, month=7):
        with self.repo.connect() as conn:
            conn.executemany(
                "INSERT INTO schedule_entries VALUES (?, ?, ?, ?, '', ?, ?)",
                [(year, month, day, "Thursday" if date.fromisoformat(day).weekday() == 3 else "Saturday", main, backup)
                 for day, main, backup in rows],
            )

    def test_old_schema_migration_preserves_live_schedule_and_reminder_marks(self):
        self.add("ali")
        self.legacy_entries([("2026-07-02", "Ali", "Ali")])
        self.repo.set_active_schedule_source(2026, 7)
        self.repo.mark_daily_sent("2026-07-02")
        # Remove the new columns to reproduce a pre-feature schema on this fixture only.
        with self.repo.connect() as conn:
            conn.execute("ALTER TABLE bot_users DROP COLUMN schedule_level")
            conn.execute("ALTER TABLE survey_participants DROP COLUMN schedule_level")
        migrated = BotRepository(self.repo.db_path)
        self.assertEqual(migrated.get_user_by_username("ali")["schedule_level"], "normal")
        self.assertEqual(migrated.get_schedule_entry("2026-07-02"), ("Ali", "Ali"))
        self.assertTrue(migrated.daily_was_sent("2026-07-02"))
        self.assertEqual(migrated.get_active_schedule_source(), (2026, 7))
        BotRepository(self.repo.db_path)  # Migration must also be repeatable.

    def test_cli_creation_preservation_and_promotion_only_change_policy(self):
        handle_user_admin_command(self.repo, parse_args([
            "--upsert-user", "trainee", "--user-display-name", "New Person",
            "--user-role", "frontend", "--user-schedule-level", "junior",
        ]))
        original = self.repo.get_user_by_username("trainee")
        self.assertEqual(original["schedule_level"], "junior")
        self.repo.upsert_user(username="trainee", display_name="New Person", role="frontend", access_level="member")
        self.assertEqual(self.repo.get_user_by_username("trainee")["schedule_level"], "junior")
        handle_user_admin_command(self.repo, parse_args([
            "--set-user-schedule-level", "trainee", "--user-schedule-level", "normal",
        ]))
        promoted = self.repo.get_user_by_username("trainee")
        for key in original:
            if key not in {"schedule_level", "updated_at"}:
                self.assertEqual(original[key], promoted[key])
        self.assertEqual(promoted["schedule_level"], "normal")

    def test_juniors_never_backup_and_have_one_main_per_saturday_week(self):
        people = [{"name": f"normal{i}"} for i in range(4)] + [
            {"name": f"junior{i}", "schedule_level": "junior"} for i in range(2)
        ]
        for calendar, year, month in (("gregorian", 2026, 8), ("jalali", 1405, 8)):
            with self.subTest(calendar=calendar):
                schedule, _ = build_schedule(self.config(people, calendar=calendar, year=year, month=month))
                counts = Counter()
                for row in schedule:
                    self.assertFalse(row["backup"].startswith("junior"))
                    if date.fromisoformat(row["gregorian_date"]).weekday() == 3:
                        self.assertFalse(row["main"].startswith("junior"))
                    if row["main"].startswith("junior"):
                        counts[(row["main"], week_start(date.fromisoformat(row["gregorian_date"])))] += 1
                self.assertTrue(all(count <= 1 for count in counts.values()))
                self.assertTrue(counts)

    def test_junior_week_cap_includes_previous_month(self):
        people = [{"name": "junior", "schedule_level": "junior"}]
        schedule, stats = build_schedule(self.config(
            people, month=9, prior_assignments=[{"date": "2026-08-29", "main": "junior"}],
        ))
        for row in schedule:
            if date.fromisoformat(row["gregorian_date"]) < date(2026, 9, 5):
                self.assertEqual(row["main"], "NO_AVAILABLE_PERSON")
            self.assertEqual(row["backup"], "NO_AVAILABLE_BACKUP")
        self.assertEqual(stats["junior"]["backup_count"], 0)

    def test_junior_support_rotates_and_juniors_never_take_thursdays(self):
        normal = [{"name": f"mentor{i}"} for i in range(4)]
        people = normal + [{"name": "trainee", "schedule_level": "junior"}]
        history = {p["name"]: {"main_count": 100} for p in normal}
        schedule, stats = build_schedule(self.config(people), history)
        duties = [row for row in schedule if row["main"] == "trainee"]
        self.assertGreaterEqual(len(duties), 4)
        self.assertTrue(all(date.fromisoformat(row["gregorian_date"]).weekday() != 3 for row in duties))
        counts = Counter(row["backup"] for row in duties)
        self.assertEqual(set(counts), {p["name"] for p in normal})
        self.assertLessEqual(max(counts.values()) - min(counts.values()), 1)
        self.assertTrue(all(left["backup"] != right["backup"] for left, right in zip(duties, duties[1:])))
        for name, count in counts.items():
            self.assertEqual(stats[name]["junior_backup_count"], count)

    def test_normal_main_assignments_spread_once_per_week_when_feasible(self):
        people = [{"name": f"normal{i}"} for i in range(5)] + [
            {"name": f"junior{i}", "schedule_level": "junior"} for i in range(2)
        ]
        schedule, _ = build_schedule(self.config(people))
        counts = Counter()
        duty_counts = Counter()
        for row in schedule:
            day = date.fromisoformat(row["gregorian_date"])
            if not row["main"].startswith("NO_AVAILABLE"):
                counts[(row["main"], week_start(day))] += 1
            for role in ("main", "backup"):
                name = row[role]
                if name.startswith("NO_AVAILABLE") or name.startswith("junior"):
                    continue
                duty_counts[(name, week_start(day))] += 1
        self.assertTrue(all(count <= 1 for count in counts.values()))
        self.assertTrue(all(count <= 2 for count in duty_counts.values()))

    def test_only_juniors_available_on_thursday_does_not_assign_them(self):
        junior = {"name": "trainee", "schedule_level": "junior"}
        schedule, _ = build_schedule(self.config([junior]))
        thursdays = [
            row for row in schedule
            if date.fromisoformat(row["gregorian_date"]).weekday() == 3
        ]
        self.assertTrue(thursdays)
        self.assertTrue(all(row["main"] == "NO_AVAILABLE_PERSON" for row in thursdays))
        self.assertTrue(all(row["backup"] == "NO_AVAILABLE_BACKUP" for row in thursdays))

    def test_junior_support_can_repeat_when_only_one_normal_is_available(self):
        people = [{"name": "only_mentor"}, {"name": "trainee", "schedule_level": "junior"}]
        schedule, stats = build_schedule(self.config(people))
        duties = [row for row in schedule if row["main"] == "trainee"]
        self.assertGreater(len(duties), 1)
        self.assertTrue(all(row["backup"] == "only_mentor" for row in duties))
        self.assertEqual(stats["only_mentor"]["junior_backup_count"], len(duties))

    def test_junior_support_history_changes_backup_selection(self):
        from collections import defaultdict
        from adhoc_assistant.scheduler import choose_junior_backup, empty_person_stats
        people = [{"name": "overloaded"}, {"name": "available"},
                  {"name": "trainee", "schedule_level": "junior"}]
        stats = {p["name"]: empty_person_stats() for p in people}
        chosen = choose_junior_backup(
            people, people[-1], date(2026, 8, 6), stats,
            {"overloaded": {"junior_backup_count": 5}},
            defaultdict(int), {}, {}, None, "fixture",
        )
        self.assertEqual(chosen["name"], "available")

    def test_promotion_does_not_erase_historical_junior_support(self):
        self.add("trainee", "junior", 1)
        self.add("mentor", telegram_id=2)
        self.add("other", telegram_id=3)
        survey = fixtures.seed_collecting_survey(self.repo, year=2026, month=7,
                                                participants=self.repo.list_members(), status="approved")
        self.repo.update_survey(survey.id, schedule_json=json.dumps([{
            "date": "2026-07-02", "gregorian_date": "2026-07-02",
            "main": "Trainee", "backup": "Mentor",
            "main_key": "trainee", "backup_key": "mentor", "main_schedule_level": "junior",
        }]))
        self.legacy_entries([("2026-07-02", "trainee", "mentor")])
        self.repo.set_user_schedule_level("trainee", "normal")
        context = load_planning_history(self.repo.db_path, 2026, 8, "gregorian", self.repo.list_members())
        self.assertGreater(context["history"]["mentor"]["junior_backup_count"], 0)
        self.assertEqual(context["last_junior_support"]["trainee"]["backup"], "mentor")
        self.assertGreater(context["junior_support_pairs"]["trainee"]["mentor"], 0)

    def test_complete_thursday_matching_avoids_greedy_repeat(self):
        thursdays = [d for d in month_days(2026, 8, "gregorian") if d.weekday() == 3]
        people = [
            {"name": "scarce", "unavailable_dates": [d.isoformat() for d in thursdays[1:]]},
            {"name": "b"}, {"name": "c"}, {"name": "d"},
        ]
        schedule, _ = build_schedule(self.config(people))
        owners = [row["main"] for row in schedule if date.fromisoformat(row["gregorian_date"]).weekday() == 3]
        self.assertEqual(len(set(owners)), 4)
        self.assertEqual(owners[0], "scarce")

    def test_required_thursday_is_assigned_even_if_only_one_is_available(self):
        thursdays = [d for d in month_days(2026, 8, "gregorian") if d.weekday() == 3]
        available_thursday = thursdays[-1]
        people = [
            {"name": "must", "unavailable_dates": [
                day.isoformat() for day in thursdays if day != available_thursday
            ]},
            {"name": "other"},
            {"name": "trainee", "schedule_level": "junior"},
        ]
        schedule, stats = build_schedule(self.config(
            people,
            thursday_fairness={"window_months": 2, "due_names": ["must"]},
        ))
        thursday_rows = [
            row for row in schedule
            if date.fromisoformat(row["gregorian_date"]).weekday() == 3
        ]
        self.assertTrue(any("must" in (row["main"], row["backup"]) for row in thursday_rows))
        self.assertEqual(stats["must"]["thursday_count"], 1)
        self.assertTrue(all("trainee" not in (row["main"], row["backup"]) for row in thursday_rows))

    def test_thursday_fairness_window_and_junior_exemption(self):
        small_team = [
            Member(name.title(), i, name, "backend", True,
                   schedule_level="junior" if name == "j" else "normal")
            for i, name in enumerate(("a", "b", "c", "d", "j"), 1)
        ]
        one_month_history = [{
            "levels": {"j": "junior"},
            "thursday_counts": {"a": 1, "b": 1},
        }]
        policy = thursday_fairness_policy(
            2026, 8, "gregorian", small_team, one_month_history,
        )
        self.assertEqual(policy["window_months"], 2)
        self.assertEqual(set(policy["due_names"]), {"c", "d"})

        large_team = [
            Member(f"Member {i}", i, f"member{i}", "backend", True)
            for i in range(1, 10)
        ]
        two_month_history = [
            {"levels": {}, "thursday_counts": {}},
            {"levels": {}, "thursday_counts": {"member1": 1}},
        ]
        policy = thursday_fairness_policy(
            2026, 8, "gregorian", large_team, two_month_history,
        )
        self.assertEqual(policy["window_months"], 3)
        self.assertNotIn("member1", policy["due_names"])
        self.assertIn("member2", policy["due_names"])

    def test_junior_slot_is_reserved_for_a_weekday_without_normal_coverage(self):
        people = [
            {"name": "normal", "unavailable_dates": ["2026-08-03"]},
            {"name": "trainee", "schedule_level": "junior"},
        ]
        schedule, _ = build_schedule(self.config(people))
        by_date = {row["gregorian_date"]: row for row in schedule}
        self.assertEqual(by_date["2026-08-03"]["main"], "trainee")
        self.assertEqual(by_date["2026-08-06"]["main"], "normal")

    def test_history_protects_previously_overloaded_thursday_owners(self):
        people = [{"name": name} for name in ("abolfazlb3", "admirer135", "c", "d", "e", "f")]
        history = {name: {"thursday_main_count": 2, "thursday_count": 2, "main_count": 3}
                   for name in ("abolfazlb3", "admirer135")}
        schedule, _ = build_schedule(self.config(people), history)
        owners = [r["main"] for r in schedule if date.fromisoformat(r["gregorian_date"]).weekday() == 3]
        self.assertEqual(set(owners), {"c", "d", "e", "f"})

    def test_ordinary_main_history_reduces_current_month_workload(self):
        people = [{"name": name} for name in ("abolfazlb3", "admirer135", "c", "d", "e", "f")]
        _, baseline = build_schedule(self.config(people))
        _, adjusted = build_schedule(self.config(people), {
            "abolfazlb3": {"workload_score": 20},
            "admirer135": {"workload_score": 20},
            **{name: {"workload_score": 0} for name in ("c", "d", "e", "f")},
        })
        for name in ("abolfazlb3", "admirer135"):
            self.assertLess(
                adjusted[name]["workload_score"],
                baseline[name]["workload_score"],
            )

    def test_monthly_targets_conserve_work_and_bound_history_without_newcomer_debt(self):
        targets, balances, corrections = workload_targets(
            ["over", "under", "peer", "new"], 120,
            {"over": {"workload_score": 1000}, "under": {"workload_score": -100},
             "peer": {"workload_score": 1}},
        )
        self.assertAlmostEqual(sum(targets.values()), 120)
        self.assertAlmostEqual(sum(corrections.values()), 0)
        self.assertTrue(all(abs(v) <= 6 for v in corrections.values()))
        self.assertEqual((targets["new"], balances["new"], corrections["new"]), (30, 0, 0))
        self.assertLess(targets["over"], targets["peer"])
        self.assertGreater(targets["under"], targets["over"])
        self.assertEqual(workload_targets([], 0, {}), ({}, {}, {}))

    def test_history_adjusts_weighted_monthly_work_despite_asymmetric_availability(self):
        # Anonymous identities, then renamed: no special treatment of real users.
        for prefix in ("person", "renamed"):
            names = [f"{prefix}_{i}" for i in range(5)]
            people = [
                {"name": names[0], "unavailable_weekdays": ["Saturday"]},
                {"name": names[1], "unavailable_weekdays": ["Sunday"]},
                {"name": names[2], "unavailable_weekdays": ["Sunday", "Monday"]},
                {"name": names[3], "unavailable_dates": ["2026-10-25", "2026-10-26"]},
                {"name": names[4], "unavailable_weekdays": ["Saturday", "Thursday"]},
                {"name": "trainee_a", "schedule_level": "junior"},
                {"name": "trainee_b", "schedule_level": "junior"},
            ]
            history = {n: {"workload_score": value} for n, value in zip(names, [6, 2, -2, 0, -4])}
            config = self.config(people, calendar="jalali", year=1405, month=8)
            schedule, stats = build_schedule(config, history)
            self.assertLess(stats[names[0]]["workload_score"], stats[names[2]]["workload_score"])
            self.assertLess(stats[names[1]]["workload_score"], stats[names[4]]["workload_score"])
            for name in names:
                self.assertLessEqual(abs(stats[name]["workload_score"] - stats[name]["workload_target"]), 2)
                self.assertEqual(stats[name]["workload_score"], workload_score(stats[name]))
            self.assertEqual(stats[names[4]]["thursday_main_count"], 0)
            self.assertEqual(stats[names[4]]["thursday_backup_count"], 0)
            for row in schedule:
                from adhoc_assistant.scheduler import is_available
                day = date.fromisoformat(row["gregorian_date"])
                roster = {p["name"]: p for p in people}
                self.assertTrue(is_available(roster[row["main"]], day))
                self.assertTrue(is_available(roster[row["backup"]], day))
            # Input ordering cannot systematically favor the first entries.
            if prefix == "person":
                reversed_schedule, reversed_stats = build_schedule({**config, "people": list(reversed(people))}, history)
                self.assertEqual(schedule, reversed_schedule)
                self.assertEqual(stats, reversed_stats)

    def test_final_stats_are_rebuilt_after_global_role_and_mentor_exchanges(self):
        from adhoc_assistant.scheduler import stats_to_plain_dict
        people = [{"name": f"mentor{i}"} for i in range(5)] + [
            {"name": "junior", "schedule_level": "junior"},
        ]
        schedule, stats = build_schedule(self.config(people), {
            p["name"]: {"workload_score": i - 2} for i, p in enumerate(people[:-1])
        })
        for person in people:
            name = person["name"]
            for role in ("main", "backup"):
                self.assertEqual(stats[name][f"{role}_count"], sum(r[role] == name for r in schedule))
                self.assertEqual(stats[name][f"thursday_{role}_count"], sum(
                    r[role] == name and date.fromisoformat(r["gregorian_date"]).weekday() == 3 for r in schedule))
            self.assertEqual(stats[name]["junior_backup_count"], sum(
                r["backup"] == name and r.get("main_schedule_level") == "junior" for r in schedule))
        plain = stats_to_plain_dict(stats)
        for name in (p["name"] for p in people[:-1]):
            self.assertEqual(plain[name]["workload_target"], stats[name]["workload_target"])
        self.assertNotIn("workload_target", plain["junior"])

    def test_optimizer_trial_rollback_and_incremental_cost_match_full_recount(self):
        from adhoc_assistant.planning_optimizer import _MonthlyPlan
        from adhoc_assistant.scheduler import _build_initial_schedule, is_available
        people = [{"name": f"normal{i}"} for i in range(4)] + [
            {"name": "junior", "schedule_level": "junior"},
        ]
        config = self.config(people, start_date=date(2026, 8, 1), end_date=date(2026, 8, 13),
                             prior_assignments=[{"date": "2026-07-30", "main": "normal0", "backup": "normal1"}],
                             junior_support_pairs={"junior": {"normal0": 3}},
                             last_junior_support={"junior": {"backup": "normal0"}},
                             last_junior_backup="normal0")
        rows, _ = _build_initial_schedule(config)
        state = _MonthlyPlan(rows, people, {}, config, is_available)

        def full_cost():
            return (sum(state.cost(k, v) for k, v in state.features.items()) + state.sequence_cost()
                    + sum(state.spacing_cost(state.plan[i], state.plan[j], (state.days[j] - state.days[i]).days)
                          for i, j in state.nearby)
                    + sum(state.spacing_cost(pair, state.plan[i], (state.days[i] - day).days)
                          for i, day, pair in state.prior_edges))

        tested = 0
        for i in range(len(rows)):
            for pair in sorted(state.valid[i]):
                before = full_cost()
                counts, plan, totals = +state.features, list(state.plan), state.constraint_totals
                delta = state.try_move({i: pair})
                self.assertEqual((+state.features, state.plan, state.constraint_totals), (counts, plan, totals))
                if delta is None:
                    continue
                state.try_move({i: pair}, commit=True)
                self.assertAlmostEqual(full_cost() - before, delta)
                self.assertEqual(state.constraint_totals, state.thursday_penalties(state.features) + state.weekly_penalties(state.features))
                recounted = Counter()
                for j, assigned in enumerate(state.plan):
                    recounted.update(state.day_features(j, assigned))
                for key in [k for k in state.features if k[0] not in ("wm", "wd")]:
                    self.assertEqual(state.features[key], recounted[key])
                tested += 1
                if tested == 20:
                    break
            if tested == 20:
                break
        self.assertGreaterEqual(tested, 5)

    def test_historical_workload_adjustment_uses_moderate_multiplier(self):
        person = {"name": "abolfazlb3"}
        stats = {"abolfazlb3": empty_person_stats()}
        day = date(2026, 8, 1)
        current_only = score_candidate(person, day, "main", stats, {}, None)
        with_history = score_candidate(
            person, day, "main", stats,
            {"abolfazlb3": {"workload_score": 2}}, None,
        )
        self.assertEqual(
            with_history - current_only,
            2 * HISTORY_WORKLOAD_MULTIPLIER,
        )

    def test_forced_thursday_repeat_is_reported_by_name(self):
        roster = [Member(name.upper(), i, name, "backend", True) for i, name in enumerate(("a", "b", "c"), 1)]
        config = self.config([{"name": member.username} for member in roster])
        schedule, stats = build_schedule(config)
        for language in ("en", "fa"):
            from adhoc_assistant.telegram_bot.service import review_text
            report = build_review_report(schedule, stats, roster, {}, "gregorian", 2026, 8)
            repeated = [member for member in roster if stats[member.username]["thursday_main_count"] > 1]
            rendered = review_text(report, "gregorian", language)
            self.assertTrue(repeated)
            for member in repeated:
                self.assertIn(member.name, rendered)
            self.assertIn("review_warning_repeated_thursday", [w["key"] for w in report["warning_items"]])

    def test_unmet_required_thursday_is_named_in_admin_review(self):
        member = Member("Solo", 1, "solo", "backend", True)
        people = [{"name": "solo", "unavailable_weekdays": ["Thursday"]}]
        schedule, stats = build_schedule(self.config(
            people,
            thursday_fairness={"window_months": 2, "due_names": ["solo"]},
        ))
        response = AvailabilityResponse(
            1, "Solo", [], ["Thursday"], confirmed=True, mode="custom",
        )
        report = build_review_report(
            schedule, stats, [member], {1: response}, "gregorian", 2026, 8,
            thursday_fairness={"window_months": 2, "due_names": ["solo"]},
        )
        from adhoc_assistant.telegram_bot.service import review_text

        self.assertEqual(report["thursday_fairness_unmet_names"], ["Solo"])
        self.assertIn(
            "review_warning_thursday_fairness",
            [warning["key"] for warning in report["warning_items"]],
        )
        self.assertIn("Solo", review_text(report, "gregorian", "fa"))

    def test_renamed_user_keeps_legacy_history_without_rewriting_old_schedule(self):
        self.add("old_user", telegram_id=1)
        self.add("other_user", telegram_id=2)
        self.legacy_entries([("2026-07-02", "old_user", "other_user")])
        before = load_planning_history(
            self.repo.db_path, 2026, 8, "gregorian", self.repo.list_members(active_only=False),
        )
        self.repo.rename_user("old_user", "new_user", expected_telegram_id=1)
        after = load_planning_history(
            self.repo.db_path, 2026, 8, "gregorian", self.repo.list_members(active_only=False),
        )
        self.assertEqual(after["history"]["new_user"], before["history"]["old_user"])
        self.assertNotIn("old_user", after["history"])
        self.assertFalse(any("unresolved history identity" in warning for warning in after["warnings"]))
        with self.repo.connect() as conn:
            self.assertEqual(conn.execute("SELECT main FROM schedule_entries").fetchone()[0], "old_user")

    def test_display_name_history_resolves_and_unknown_names_are_reported(self):
        self.add("abolfazlb3", telegram_id=1)
        self.add("admirer135", telegram_id=2)
        self.legacy_entries([
            ("2026-07-02", "Abolfazlb3", "Admirer135"),
            ("2026-07-09", "Abolfazlb3", "Admirer135"),
            ("2026-07-16", "Someone Unknown", "Admirer135"),
        ])
        before = self.repo.db_path.read_bytes()
        context = load_planning_history(self.repo.db_path, 2026, 8, "gregorian", self.repo.list_members())
        self.assertGreater(context["history"]["abolfazlb3"]["thursday_main_count"], 0)
        self.assertLess(context["history"]["admirer135"]["thursday_main_count"], 0)
        self.assertTrue(any("Someone Unknown" in warning for warning in context["warnings"]))
        self.assertEqual(self.repo.db_path.read_bytes(), before)

    def test_history_window_excludes_old_months_and_does_not_create_newcomer_debt(self):
        self.add("a")
        self.add("b")
        self.add("new")
        self.legacy_entries([("2026-04-02", "A", "B")], month=4)
        context = load_planning_history(self.repo.db_path, 2026, 8, "gregorian", self.repo.list_members())
        self.assertEqual(context["history"], {})
        self.legacy_entries([("2026-07-02", "A", "B")])
        context = load_planning_history(self.repo.db_path, 2026, 8, "gregorian", self.repo.list_members())
        self.assertNotIn("new", context["history"])

    def test_thursday_fairness_uses_previous_month_assignments_and_exempts_juniors(self):
        for index, name in enumerate(("a", "b", "c", "d", "trainee"), 1):
            self.add(name, "junior" if name == "trainee" else "normal", index)
        self.legacy_entries([("2026-07-02", "a", "b")])

        context = load_planning_history(
            self.repo.db_path, 2026, 8, "gregorian", self.repo.list_members(),
        )

        self.assertEqual(context["thursday_fairness"]["window_months"], 2)
        self.assertEqual(set(context["thursday_fairness"]["due_names"]), {"c", "d"})

    def test_historical_snapshot_recovers_a_changed_display_name(self):
        self.add("abolfazlb3", telegram_id=1)
        self.add("admirer135", telegram_id=2)
        fixtures.seed_collecting_survey(self.repo, year=2026, month=7,
                                        participants=self.repo.list_members(), status="approved")
        self.legacy_entries([("2026-07-02", "Abolfazlb3", "Admirer135")])
        self.repo.upsert_user(username="abolfazlb3", display_name="Changed Display", role="backend", access_level="member")
        context = load_planning_history(self.repo.db_path, 2026, 8, "gregorian", self.repo.list_members())
        self.assertFalse(context["warnings"])
        self.assertGreater(context["history"]["abolfazlb3"]["thursday_main_count"], 0)

    def test_aggregate_only_history_reports_missing_thursday_role_split(self):
        self.add("a")
        with self.repo.connect() as conn:
            conn.execute("INSERT INTO monthly_stats VALUES (2026, 7, 'A', 8, 3, 11, 2)")
        context = load_planning_history(self.repo.db_path, 2026, 8, "gregorian", self.repo.list_members())
        self.assertTrue(any("split unavailable" in warning for warning in context["warnings"]))

    def test_duplicate_display_names_are_not_silently_misattributed(self):
        for key in ("one", "two"):
            self.repo.upsert_user(username=key, display_name="Same", role="backend", access_level="member")
        self.legacy_entries([("2026-07-02", "Same", "Same")])
        context = load_planning_history(self.repo.db_path, 2026, 8, "gregorian", self.repo.list_members())
        self.assertTrue(context["warnings"])
        self.assertEqual(context["history"], {})

    def test_junior_snapshot_and_add_participant_preserve_level(self):
        self.add("trainee", "junior", 11)
        member = self.repo.list_members()[0]
        survey = fixtures.seed_collecting_survey(self.repo, participants=[member])
        self.assertEqual(self.repo.list_survey_participants(survey.id)[0].schedule_level, "junior")
        self.add("second", "junior", 12)
        second = next(m for m in self.repo.list_members() if m.username == "second")
        self.repo.add_survey_participants(survey.id, [second])
        self.assertTrue(all(m.schedule_level == "junior" for m in self.repo.list_survey_participants(survey.id)))
        self.repo.set_user_schedule_level("trainee", "normal")
        self.assertEqual(next(m for m in self.repo.planning_participants(survey.id) if m.username == "trainee").schedule_level, "normal")

    def test_offline_copy_reuses_day_numbers_and_weekdays_without_inventing_junior_responses(self):
        from tools.offline_preview import copy_availability
        self.add("existing", telegram_id=1)
        survey = fixtures.seed_collecting_survey(self.repo, year=2026, month=7,
                                                participants=self.repo.list_members(), status="approved")
        self.repo.save_survey_response(survey.id, fixtures.AvailabilityResponse(
            1, "Existing", [5, 31], ["thursday"], True,
        ))
        self.add("trainee", "junior", 2)
        responses, copied, warnings = copy_availability(
            self.repo, survey, self.repo.list_members(), 2026, 9, "gregorian",
        )
        self.assertEqual(responses[1].unavailable_days, [5])
        self.assertEqual(responses[1].unavailable_weekdays, ["thursday"])
        self.assertNotIn(2, responses)
        self.assertEqual(copied, ["existing"])
        self.assertTrue(any("31" in warning for warning in warnings))

    def test_unregistered_junior_keeps_policy_after_first_telegram_start(self):
        self.add("trainee", "junior")
        member = self.repo.list_members()[0]
        self.assertLess(member.telegram_id, 0)
        survey = fixtures.seed_collecting_survey(self.repo, participants=[member])
        self.repo.authorize_user_from_start("trainee", 12345, "New Display Name")
        participant = self.repo.list_survey_participants(survey.id)[0]
        self.assertEqual(participant.telegram_id, 12345)
        self.assertEqual(participant.schedule_level, "junior")

    def test_prior_junior_assignment_is_recovered_from_daily_history(self):
        self.add("trainee", "junior")
        self.add("mentor")
        self.legacy_entries([("2026-08-29", "Trainee", "Mentor")], month=8)
        context = load_planning_history(self.repo.db_path, 2026, 9, "gregorian", self.repo.list_members())
        self.assertEqual(context["prior_assignments"], [{
            "date": "2026-08-29", "main": "trainee", "backup": "mentor",
        }])

    def test_missing_daily_history_cannot_silently_break_junior_boundary_cap(self):
        self.add("trainee", "junior")
        with self.repo.connect() as conn:
            conn.execute("INSERT INTO monthly_stats VALUES (2026, 8, 'Trainee', 4, 0, 4, 1)")
        context = load_planning_history(self.repo.db_path, 2026, 9, "gregorian", self.repo.list_members())
        self.assertTrue(context["prior_assignments"])
        self.assertTrue(any("conservatively reserved" in warning for warning in context["warnings"]))

    def test_lower_junior_load_does_not_trigger_normal_member_spread_warning(self):
        from adhoc_assistant.scheduler import empty_person_stats
        roster = [Member("A", 1, "a", "backend", True), Member("B", 2, "b", "backend", True),
                  Member("J", 3, "j", "backend", True, schedule_level="junior")]
        stats = {member.username: empty_person_stats() for member in roster}
        stats["a"]["main_count"] = stats["b"]["main_count"] = 10
        stats["j"]["main_count"] = 4
        report = build_review_report([], stats, roster, {}, "gregorian", 2026, 8)
        self.assertEqual(report["main_spread"], 0)
        self.assertNotIn("review_warning_main_assignment_spread", [w["key"] for w in report["warning_items"]])

    def test_preview_stores_canonical_history_and_preserves_current_reminders(self):
        bot, repo, fake, _ = fixtures.make_bot(self.root, repo=self.repo)
        repo.set_telegram_destination(group_chat_id=-100123, topic_id=456)
        with repo.connect() as conn:
            conn.execute("INSERT INTO schedule_entries VALUES (2026, 7, '2026-07-02', 'Thursday', '', 'Ali', 'Sara')")
        repo.set_active_schedule_source(2026, 7)
        repo.mark_daily_sent("2026-07-02")
        before = repo.get_schedule_entry("2026-07-02")
        repo.set_user_schedule_level("ali_user", "junior")
        survey = fixtures.seed_collecting_survey(repo)

        def export(schedule, year, month, calendar, output, **kwargs):
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(b"fixture")

        with mock.patch("adhoc_assistant.telegram_bot.service.export_image_calendar", side_effect=export):
            bot.create_preview(2026, 8, survey.id)
        stored = repo.get_survey(survey.id)
        self.assertEqual(set(json.loads(stored.stats_json)), {"ali_user", "sara_user"})
        self.assertTrue(all("main_key" in row for row in json.loads(stored.schedule_json)))
        self.assertEqual(repo.get_schedule_entry("2026-07-02"), before)
        self.assertTrue(repo.daily_was_sent("2026-07-02"))
        self.assertEqual(repo.get_active_schedule_source(), (2026, 7))
        with mock.patch("adhoc_assistant.telegram_bot.service.current_calendar_month", return_value=(2026, 7)):
            bot.publish_survey(stored)
        with repo.connect() as conn:
            names = {row[0] for row in conn.execute("SELECT person FROM monthly_stats WHERE year=2026 AND month=8")}
            workload = conn.execute(
                "SELECT person, workload_score, workload_rank, schedule_level FROM monthly_workload "
                "WHERE calendar_type='gregorian' AND year=2026 AND month=8"
            ).fetchall()
        self.assertEqual(names, {"ali_user", "sara_user"})
        self.assertEqual({row[0] for row in workload}, names)
        self.assertTrue(all(row[1] >= 0 for row in workload))
        context = load_planning_history(repo.db_path, 2026, 9, "gregorian", repo.list_members(active_only=False))
        self.assertFalse(any("unresolved history identity" in warning for warning in context["warnings"]))
        self.assertEqual(repo.get_active_schedule_source(), (2026, 7))
        # Published schedules keep working after a policy update; explicitly simulate one DM.
        repo.clear_daily_reminder("2026-07-02")
        bot.send_daily_reminder(datetime(2026, 7, 2, 9, tzinfo=ZoneInfo("Asia/Tehran")))
        self.assertIn("@ali_user", fake.messages[-1]["text"])
        self.assertIn("@sara_user", fake.messages[-1]["text"])


if __name__ == "__main__":
    unittest.main()
