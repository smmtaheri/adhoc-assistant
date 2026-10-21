"""Build a chained, offline three-month schedule preview from a local DB snapshot.

The input snapshot is opened read-only and copied to a disposable database.
Simulated schedules/history and user-level changes are written only to that
temporary copy. No Telegram client, survey delivery, approval, or deployment is
performed. Only requested local images, JSON reports, and a CSV are written.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
from unittest import mock


def month_at(year: int, month: int, offset: int) -> tuple[int, int]:
    index = year * 12 + month - 1 + offset
    result_year, zero_month = divmod(index, 12)
    return result_year, zero_month + 1


def parse_month(value: str) -> tuple[int, int]:
    try:
        year, month = (int(part) for part in value.split("-", 1))
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("month must be YYYY-MM") from exc
    if year < 1 or not 1 <= month <= 12:
        raise argparse.ArgumentTypeError("month must be a valid YYYY-MM")
    return year, month


def select_survey(repo, calendar: str, year: int, month: int):
    candidates = [
        survey for survey in repo.list_surveys()
        if (survey.calendar_type, survey.year, survey.month, survey.kind)
        == (calendar, year, month, "production")
        and survey.status != "canceled"
    ]
    candidates.sort(
        key=lambda survey: (survey.status == "approved", survey.created_at),
        reverse=True,
    )
    return candidates[0] if candidates else None


def copy_availability(repo, source_survey, roster, target_year, target_month, calendar):
    from adhoc_assistant.calendars import month_days
    from adhoc_assistant.telegram_bot.repository import AvailabilityResponse

    source_responses = repo.list_survey_responses(source_survey.id)
    source_members = repo.list_survey_participants(source_survey.id)
    source_ids = {
        member.username: member.telegram_id
        for member in source_members if member.username
    }
    last_day = len(month_days(target_year, target_month, calendar))
    copied, warnings = {}, []
    for member in roster:
        old_id = source_ids.get(member.username, member.telegram_id)
        old = source_responses.get(old_id)
        if old is None:
            continue
        days = [day for day in old.unavailable_days if 1 <= day <= last_day]
        removed = sorted(set(old.unavailable_days) - set(days))
        if removed:
            warnings.append(
                f"{member.username}: unavailable day(s) {removed} do not exist "
                f"in {target_year}-{target_month:02d} and were omitted"
            )
        copied[member.telegram_id] = AvailabilityResponse(
            telegram_id=member.telegram_id,
            name=member.name,
            unavailable_days=days,
            unavailable_weekdays=list(old.unavailable_weekdays),
            confirmed=old.confirmed,
            mode=old.mode,
        )
    return copied, warnings


def main() -> None:
    if sys.version_info < (3, 11):
        raise SystemExit("Use Python 3.11+.")

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, help="Local SQLite snapshot; opened read-only")
    parser.add_argument("--calendar", choices=("jalali", "gregorian"), default="jalali")
    parser.add_argument("--start-month", type=parse_month, default=parse_month("1405-08"))
    parser.add_argument("--availability-from", type=parse_month, required=True,
                        help="Existing production survey used as the availability template")
    parser.add_argument("--months", type=int, default=3, help="Number of consecutive months (default: 3)")
    parser.add_argument("--junior", action="append", default=[], metavar="USERNAME",
                        help="Add/tag a junior in the disposable DB before month 1; repeatable")
    parser.add_argument("--assume-available", action="append", default=[], metavar="USERNAME",
                        help="Give a fully available confirmed response; repeatable")
    parser.add_argument("--promote", action="append", default=[], metavar="USERNAME",
                        help="Promote a junior to normal in --promote-in-month; repeatable")
    parser.add_argument("--promote-in-month", type=int, default=3,
                        help="1-based month position for promotions (default: 3)")
    parser.add_argument("--output-dir", required=True, help="Directory for new local outputs; existing files are not overwritten")
    args = parser.parse_args()

    if args.months < 1:
        parser.error("--months must be at least 1")
    if not 1 <= args.promote_in_month <= args.months and args.promote:
        parser.error("--promote-in-month must fall within the simulated range")

    source = Path(args.database).expanduser().resolve(strict=True)
    output_dir = Path(args.output_dir).expanduser().resolve()
    start_year, start_month = args.start_month
    availability_year, availability_month = args.availability_from
    output_paths = [
        output_dir / f"schedule-{month_at(start_year, start_month, offset)[0]}-"
        f"{month_at(start_year, start_month, offset)[1]:02d}.{suffix}"
        for offset in range(args.months)
        for suffix in ("jpg", "json")
    ] + [output_dir / "summary.csv"]
    if source in output_paths:
        parser.error("An output path must not point to the input snapshot")
    existing = [path for path in output_paths if path.exists()]
    if existing:
        parser.error(f"Refusing to overwrite existing output: {existing[0]}")

    project = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(project))
    sys.dont_write_bytecode = True

    def blocked_network(*_args, **_kwargs):
        raise RuntimeError("Offline chained preview: network access is disabled")

    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="adhoc-chain-preview-") as temp_dir:
        temp_db = Path(temp_dir) / "simulation.sqlite3"
        with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as original:
            with sqlite3.connect(temp_db) as copied_db:
                original.backup(copied_db)

        os.chdir(temp_dir)
        with mock.patch.object(socket.socket, "connect", side_effect=blocked_network), \
             mock.patch("socket.getaddrinfo", side_effect=blocked_network), \
             mock.patch("urllib.request.urlopen", side_effect=blocked_network):
            from adhoc_assistant.config import normalize_holidays
            from adhoc_assistant.exporters import export_image_calendar
            from adhoc_assistant.planning_history import load_planning_history
            from adhoc_assistant.scheduler import build_schedule, stats_to_plain_dict
            from adhoc_assistant.telegram_bot.repository import (
                BotRepository,
                normalize_username,
                schedule_person_key,
            )
            from adhoc_assistant.telegram_bot.service import (
                build_review_report,
                build_schedule_config,
            )
            from adhoc_assistant.workload import workload_index
            from adhoc_assistant.storage import save_month_to_db

            repo = BotRepository(temp_db)
            source_survey = select_survey(
                repo, args.calendar, availability_year, availability_month
            )
            if source_survey is None:
                parser.error(
                    f"No non-canceled production survey for availability source "
                    f"{availability_year}-{availability_month:02d}"
                )

            for username in args.junior:
                username = normalize_username(username)
                if not username:
                    parser.error("Junior usernames must not be empty")
                if not repo.set_user_schedule_level(username, "junior"):
                    repo.upsert_user(
                        username=username,
                        display_name=username,
                        role="backend",
                        access_level="member",
                        active=True,
                        participates_in_schedule=True,
                        schedule_level="junior",
                    )

            promotions = {normalize_username(name) for name in args.promote}
            assumed = {normalize_username(name) for name in args.assume_available}
            roster = repo.list_schedule_members(active_only=True)
            roster_by_username = {member.username: member for member in roster}
            unknown_promotions = promotions - set(roster_by_username)
            unknown_assumptions = assumed - set(roster_by_username)
            if unknown_promotions:
                parser.error(f"Unknown promotion username(s): {sorted(unknown_promotions)}")
            if unknown_assumptions:
                parser.error(f"Unknown --assume-available username(s): {sorted(unknown_assumptions)}")
            if any(roster_by_username[name].schedule_level != "junior" for name in promotions):
                parser.error("Every --promote user must be junior before the promotion month")
            if not roster:
                parser.error("No active scheduling participants in the source snapshot")

            raw_settings = repo.get_runtime_settings_raw()
            results = []
            csv_rows = []

            for offset in range(args.months):
                year, month = month_at(start_year, start_month, offset)
                position = offset + 1
                if promotions and position == args.promote_in_month:
                    for username in sorted(promotions):
                        if not repo.set_user_schedule_level(username, "normal"):
                            raise RuntimeError(f"Promotion failed for {username}")

                roster = repo.list_schedule_members(active_only=True)
                responses, copy_warnings = copy_availability(
                    repo, source_survey, roster, year, month, args.calendar
                )
                assumed_for_month = sorted(assumed & {member.username for member in roster})
                for member in roster:
                    if member.username in assumed:
                        from adhoc_assistant.telegram_bot.repository import AvailabilityResponse

                        responses[member.telegram_id] = AvailabilityResponse(
                            telegram_id=member.telegram_id,
                            name=member.name,
                            unavailable_days=[],
                            unavailable_weekdays=[],
                            confirmed=True,
                            mode="full",
                        )

                context = load_planning_history(
                    temp_db, year, month, args.calendar,
                    repo.list_members(active_only=False),
                    current_members=roster,
                )
                base_config = {
                    "holidays": normalize_holidays(
                        raw_settings.get("holidays", []),
                        year, month, args.calendar, None, None,
                    ),
                    "history": {},
                }
                config = build_schedule_config(
                    base_config, roster, responses, args.calendar, year, month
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

                color_indexes = repo.ensure_member_colors(
                    [schedule_person_key(member) for member in roster]
                )
                color_by_name = {}
                for member in roster:
                    color_index = color_indexes[schedule_person_key(member)]
                    for label in (schedule_person_key(member), member.username, member.name):
                        if label:
                            color_by_name[label] = color_index
                colored_schedule = [
                    {
                        **row,
                        "main_color_index": color_by_name.get(row["main"]),
                        "backup_color_index": color_by_name.get(row["backup"]),
                    }
                    for row in schedule
                ]

                image_path = output_dir / f"schedule-{year}-{month:02d}.jpg"
                report_path = output_dir / f"schedule-{year}-{month:02d}.json"
                export_image_calendar(
                    colored_schedule, year, month, args.calendar,
                    image_path, stats=plain_stats,
                )
                report = {
                    "offline": True,
                    "month_position": position,
                    "target_month": f"{year}-{month:02d}",
                    "availability_source_survey": source_survey.id,
                    "availability_assumed_fully_available": assumed_for_month,
                    "promoted_this_month": sorted(promotions)
                    if promotions and position == args.promote_in_month else [],
                    "copied_availability_warnings": copy_warnings,
                    "history_warnings": context["warnings"],
                    "members": [
                        {
                            "username": member.username,
                            "name": member.name,
                            "schedule_level": member.schedule_level,
                            "color_index": color_indexes[schedule_person_key(member)],
                        }
                        for member in roster
                    ],
                    "schedule": schedule,
                    "stats": plain_stats,
                    "review": review,
                    "rendered_image": str(image_path),
                }
                report_path.write_text(
                    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
                )

                save_month_to_db(
                    temp_db, year, month, schedule, stats, args.calendar
                )
                survey = repo.create_survey(
                    survey_id=f"OFFLINE-{args.calendar}-{year}-{month:02d}",
                    calendar_type=args.calendar,
                    year=year,
                    month=month,
                    status="approved",
                    kind="production",
                    starts_at="2000-01-01T00:00:00+00:00",
                    closes_at="2000-01-02T00:00:00+00:00",
                    created_by="offline-three-month-preview",
                    participants=roster,
                    replace_active=True,
                )
                repo.update_survey(
                    survey.id,
                    schedule_json=json.dumps(schedule, ensure_ascii=False),
                    stats_json=json.dumps(plain_stats, ensure_ascii=False),
                    review_json=json.dumps(review, ensure_ascii=False),
                )

                for member in roster:
                    name = schedule_person_key(member)
                    values = plain_stats[name]
                    csv_rows.append([
                        name,
                        member.schedule_level,
                        f"{year}-{month:02d}",
                        values["workload_score"],
                        f"{workload_index(values['workload_score']):.1f}/10",
                        values["main_count"],
                        values["backup_count"],
                        values["thursday_main_count"],
                        values["thursday_backup_count"],
                        values["junior_backup_count"],
                        values["workload_rank"],
                        values["workload_rank_population"],
                    ])
                results.append(report)
                print(
                    f"Built month {position}/{args.months}: {year}-{month:02d}; "
                    f"promoted={','.join(report['promoted_this_month']) or '-'}; "
                    f"image={image_path}",
                    flush=True,
                )

            summary_path = output_dir / "summary.csv"
            with summary_path.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow([
                    "username", "level", "month", "raw_workload_score",
                    "workload_index", "main", "backup", "thursday_main",
                    "thursday_backup", "junior_support", "rank", "rank_population",
                ])
                writer.writerows(csv_rows)

            print(f"Summary: {summary_path}")
            print("Raw workload scores in JSON/CSV remain uncapped; image and index use /10.")


if __name__ == "__main__":
    main()
