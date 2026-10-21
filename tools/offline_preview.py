"""Preview a local SQLite snapshot. Open source read-only; migrate a temporary copy.

No Telegram client, survey creation, approval or reminder is performed.
Only explicitly requested local image/JSON outputs are written.
"""

import argparse
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
from unittest import mock


def copy_availability(repo, survey, roster, year, month, calendar):
    """Copy day NUMBERS and recurring weekdays, never shift Gregorian dates."""
    from adhoc_assistant.calendars import month_days
    from adhoc_assistant.telegram_bot.repository import AvailabilityResponse

    old_responses = repo.list_survey_responses(survey.id)
    old_members = repo.list_survey_participants(survey.id)
    by_username = {member.username: member.telegram_id for member in old_members if member.username}
    last_day = len(month_days(year, month, calendar))
    responses, copied, warnings = {}, [], []
    for member in roster:
        old = old_responses.get(member.telegram_id)
        if old is None:
            old = old_responses.get(by_username.get(member.username))
        if old is None:
            continue
        days = [day for day in old.unavailable_days if 1 <= day <= last_day]
        removed = sorted(set(old.unavailable_days) - set(days))
        if removed:
            warnings.append(f"{member.username}: days {removed} do not exist in target month and were omitted")
        responses[member.telegram_id] = AvailabilityResponse(
            telegram_id=member.telegram_id, name=member.name,
            unavailable_days=days, unavailable_weekdays=list(old.unavailable_weekdays),
            confirmed=old.confirmed, mode=old.mode,
        )
        copied.append(member.username)
    return responses, copied, warnings


def main():
    if sys.version_info < (3, 11):
        raise SystemExit("Use Python 3.11+.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, help="Existing LOCAL SQLite snapshot, opened read-only")
    parser.add_argument("--target-month", required=True, help="YYYY-MM in the chosen calendar")
    parser.add_argument("--calendar", choices=["jalali", "gregorian"], default="jalali")
    parser.add_argument("--availability-from", metavar="YYYY-MM", help="Simulate using another month's responses; prefers its approved production survey")
    parser.add_argument("--assume-available", action="append", default=[], metavar="USERNAME", help="Simulate a fully available confirmed response for this user")
    parser.add_argument("--render-to", metavar="PATH", help="Write the offline schedule image to this local path")
    parser.add_argument("--report-to", metavar="PATH", help="Write the full offline JSON report, including workload targets")
    parser.add_argument("--format", choices=["json", "text"], default="json")
    parser.add_argument("--junior", action="append", default=[], metavar="USERNAME", help="Simulate adding or tagging a junior in the temporary copy only")
    parser.add_argument("--normal", action="append", default=[], metavar="USERNAME", help="Simulate promotion in the temporary copy only")
    args = parser.parse_args()
    source = Path(args.database).resolve(strict=True)
    render_path = Path(args.render_to).expanduser().resolve() if args.render_to else None
    report_path = Path(args.report_to).expanduser().resolve() if args.report_to else None
    outputs = [path for path in (render_path, report_path) if path is not None]
    if source in outputs or (len(outputs) == 2 and outputs[0] == outputs[1]):
        parser.error("Output paths must differ from the source database and from each other")
    year, month = map(int, args.target_month.split("-"))
    if not 1 <= month <= 12:
        parser.error("Month must be between 1 and 12")
    project = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(project))
    sys.dont_write_bytecode = True

    def blocked(*args, **kwargs):
        raise RuntimeError("Offline preview: network access is disabled")

    with tempfile.TemporaryDirectory(prefix="adhoc-preview-") as directory:
        temporary_db = Path(directory) / "copy.sqlite3"
        # SQLite backup gives a consistent snapshot, including committed WAL data.
        with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as original:
            with sqlite3.connect(temporary_db) as copy:
                original.backup(copy)
        os.chdir(directory)
        with mock.patch.object(socket.socket, "connect", side_effect=blocked), \
             mock.patch("socket.getaddrinfo", side_effect=blocked), \
             mock.patch("urllib.request.urlopen", side_effect=blocked):
            from adhoc_assistant.planning_history import load_planning_history
            from adhoc_assistant.scheduler import build_schedule, stats_to_plain_dict
            from adhoc_assistant.telegram_bot.repository import (
                AvailabilityResponse,
                BotRepository,
                normalize_username,
                schedule_person_key,
            )
            from adhoc_assistant.telegram_bot.service import build_schedule_config, build_review_report, review_text

            repo = BotRepository(temporary_db)
            for username in args.junior:
                if not repo.set_user_schedule_level(username, "junior"):
                    repo.upsert_user(username=username, display_name=username.lstrip("@"),
                                     role="backend", access_level="member", schedule_level="junior")
            for username in args.normal:
                if not repo.set_user_schedule_level(username, "normal"):
                    parser.error(f"Unknown user for promotion: {username}")
            roster = repo.list_schedule_members(active_only=True)
            if not roster:
                parser.error("No active scheduling participants in the source snapshot")
            color_indexes = repo.ensure_member_colors(
                [schedule_person_key(member) for member in roster]
            )
            color_by_name = {}
            for member in roster:
                color_index = color_indexes[schedule_person_key(member)]
                for name in (schedule_person_key(member), member.username, member.name):
                    if name:
                        color_by_name[name] = color_index
            survey = repo.get_latest_survey_for_month(args.calendar, year, month, kind="production")
            responses = repo.list_survey_responses(survey.id) if survey else {}
            copied, copy_warnings = [], []
            if args.availability_from:
                source_year, source_month = map(int, args.availability_from.split("-"))
                candidates = [s for s in repo.list_surveys()
                              if (s.calendar_type, s.year, s.month, s.kind) == (args.calendar, source_year, source_month, "production")
                              and s.status != "canceled"]
                candidates.sort(key=lambda s: (s.status == "approved", s.created_at), reverse=True)
                if not candidates:
                    parser.error(f"No production survey for availability source {args.availability_from}; obtain a newer snapshot")
                survey = candidates[0]
                responses, copied, copy_warnings = copy_availability(repo, survey, roster, year, month, args.calendar)
            assumed = {normalize_username(name) for name in args.assume_available}
            unknown = assumed - {m.username for m in roster}
            if unknown:
                parser.error(f"Unknown/inactive users for --assume-available: {sorted(unknown)}")
            for member in roster:
                if member.username in assumed:
                    responses[member.telegram_id] = AvailabilityResponse(
                        member.telegram_id, member.name, [], [], confirmed=True, mode="full",
                    )
            context = load_planning_history(
                temporary_db, year, month, args.calendar,
                repo.list_members(active_only=False), current_members=roster,
            )
            config = build_schedule_config(
                {"holidays": {}, "history": {}}, roster, responses, args.calendar, year, month,
            )
            config["prior_assignments"] = context["prior_assignments"]
            config["thursday_fairness"] = context["thursday_fairness"]
            for key in ("junior_support_pairs", "last_junior_support", "last_junior_backup"):
                config[key] = context[key]
            schedule, stats = build_schedule(config, context["history"])
            plain_stats = stats_to_plain_dict(stats)
            review = build_review_report(
                schedule, stats, roster, responses, args.calendar, year, month,
                thursday_fairness=context["thursday_fairness"],
            )
            if render_path:
                from adhoc_assistant.exporters import export_image_calendar

                colored_schedule = [
                    {
                        **row,
                        "main_color_index": color_by_name.get(row["main"]),
                        "backup_color_index": color_by_name.get(row["backup"]),
                    }
                    for row in schedule
                ]
                export_image_calendar(
                    colored_schedule, year, month, args.calendar, render_path,
                    stats=plain_stats,
                )
            result = {
                "offline": True,
                "source_survey": survey.id if survey else None,
                "availability_from": args.availability_from,
                "copied_availability_for": copied,
                "availability_copy_warnings": copy_warnings,
                "assumed_fully_available": sorted(assumed),
                "default_availability_used_for": [m.username for m in roster if m.telegram_id not in responses],
                "members": [{"username": m.username, "name": m.name, "schedule_level": m.schedule_level} for m in roster],
                "member_colors": {
                    schedule_person_key(member): color_indexes[schedule_person_key(member)]
                    for member in roster
                },
                "history": context,
                "schedule": schedule,
                "stats": plain_stats,
                "review": review,
            }
            if render_path:
                result["rendered_image"] = str(render_path)
            if report_path:
                report_path.parent.mkdir(parents=True, exist_ok=True)
                report_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            if args.format == "json":
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(f"OFFLINE SIMULATION | target {args.calendar} {args.target_month}")
                print(f"Availability source: {result['source_survey']}")
                print(f"Copied responses: {', '.join(copied) or '-'}")
                print(f"Assumed fully available: {', '.join(sorted(assumed)) or '-'}")
                print(f"Saved defaults used (no response): {', '.join(result['default_availability_used_for']) or '-'}")
                print("\nUsername                 Level    Main Backup Thu-main Thu-backup Jr-support Workload Rank")
                for member in roster:
                    values = result["stats"][member.username or member.name]
                    rank = (
                        f"{values['workload_rank']}/{values['workload_rank_population']}"
                        if values["workload_rank"] is not None else "junior"
                    )
                    print(f"{member.username:24} {member.schedule_level:8} {values['main_count']:4} {values['backup_count']:6} {values['thursday_main_count']:8} {values['thursday_backup_count']:10} {values['junior_backup_count']:10} {values['workload_score']:8} {rank:>8}")
                print("\nMonthly workload targets (history compensation capped at 20%):")
                for member in roster:
                    values = plain_stats[member.username or member.name]
                    if "workload_target" in values:
                        print(f"{member.username:24} history={values['history_workload_balance']:+6.2f} "
                              f"correction={values['history_workload_correction']:+6.2f} "
                              f"target={values['workload_target']:6.2f} actual={values['workload_score']:3}")
                print("\nDate         Weekday        Main                      Backup")
                for row in schedule:
                    print(f"{row['date']:12} {row['weekday']:14} {row['main']:25} {row['backup']}")
                print("\n" + review_text(review, args.calendar, "fa" if args.calendar == "jalali" else "en"))
                for warning in context["warnings"] + copy_warnings:
                    print(f"WARNING: {warning}")
                if render_path:
                    print(f"\nRendered image: {render_path}")
                if report_path:
                    print(f"JSON report: {report_path}")


if __name__ == "__main__":
    main()
