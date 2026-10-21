import argparse
from pathlib import Path

from .config import load_config
from .constants import DEFAULT_CONFIG_PATH, DEFAULT_DB_PATH
from .exporters import (
    default_html_output_path,
    default_image_output_path,
    export_html_calendar,
    export_image_calendar,
    print_summary,
    print_terminal_calendar,
    write_schedule_csv,
)
from .scheduler import build_schedule, stats_to_plain_dict
from .storage import save_month_to_db
from .planning_history import load_planning_history
from .telegram_bot.repository import BotRepository, schedule_person_key
from .telegram_bot.settings import Member


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build a monthly bug day / adhoc schedule."
    )
    parser.add_argument(
        "--config",
        default=DEFAULT_CONFIG_PATH,
        help=f"Path to a TOML or JSON config file. Default: {DEFAULT_CONFIG_PATH}",
    )
    parser.add_argument(
        "--csv",
        help="Optional path for writing the generated schedule as CSV.",
    )
    parser.add_argument(
        "--html",
        help="Optional path for writing the generated calendar HTML.",
    )
    parser.add_argument(
        "--image",
        help="Optional path for writing the generated calendar image as SVG.",
    )
    parser.add_argument(
        "--db",
        default=DEFAULT_DB_PATH,
        help=f"SQLite history database path. Default: {DEFAULT_DB_PATH}",
    )
    parser.add_argument(
        "--no-db-history",
        action="store_true",
        help="Ignore previously saved SQLite history when scoring this month.",
    )
    parser.add_argument(
        "--save-history",
        action="store_true",
        help="Save this generated month into the SQLite history database.",
    )
    return parser.parse_args()


def resolve_html_path(config: dict, cli_path: str | None) -> Path:
    html_path = default_html_output_path(config["year"], config["month"])
    if config.get("output", {}).get("html"):
        html_path = Path(config["output"]["html"])
    if cli_path:
        html_path = Path(cli_path)
    return html_path


def resolve_image_path(config: dict, cli_path: str | None) -> Path:
    image_path = default_image_output_path(config["year"], config["month"])
    if config.get("output", {}).get("image"):
        image_path = Path(config["output"]["image"])
    if cli_path:
        image_path = Path(cli_path)
    return image_path


def main() -> None:
    args = parse_args()
    config = load_config(Path(args.config))

    db_path = Path(args.db)
    repository = BotRepository(db_path)
    database_members = repository.list_schedule_members(active_only=True)
    if not config["people"]:
        config["people"] = [
            {
                "name": member.name,
                "role": member.role,
                "schedule_level": member.schedule_level,
                "unavailable_dates": [],
                "unavailable_weekdays": [],
            }
            for member in database_members
        ]
        if len(config["people"]) < 2:
            raise SystemExit(
                "No team members found in config or SQLite. "
                "Add users with python -m adhoc_assistant.telegram_bot --upsert-user first."
            )

    members_by_name = {member.name: member for member in database_members}
    members_by_name.update({schedule_person_key(member): member for member in database_members})
    labels = {}
    aliases = {}
    identities = repository.list_members(active_only=False)
    policy_members = []
    for person in config["people"]:
        old_name = person["name"]
        member = members_by_name.get(old_name)
        if member:
            person["name"] = schedule_person_key(member)
            person["schedule_level"] = member.schedule_level
        else:
            member = Member(old_name, -1, "", person.get("role", ""), True,
                            schedule_level=person.get("schedule_level", "normal"))
            identities.append(member)
        policy_members.append(member)
        aliases[old_name] = person["name"]
        labels[person["name"]] = member.name
    config["history"] = {aliases.get(key, key): value for key, value in config.get("history", {}).items()}
    context = load_planning_history(
        db_path, config["year"], config["month"], config["calendar"], identities,
        current_members=policy_members,
    )
    config["prior_assignments"] = context["prior_assignments"]
    config["thursday_fairness"] = context["thursday_fairness"]
    for key in ("junior_support_pairs", "last_junior_support", "last_junior_backup"):
        config[key] = context[key]
    db_history = {} if args.no_db_history else context["history"]
    for warning in context["warnings"]:
        print(f"History needs review: {warning}")

    schedule, stats = build_schedule(config, db_history=db_history)
    canonical_stats = stats_to_plain_dict(stats)

    members_by_name = {member.name: member for member in database_members}
    color_key_by_name = {}
    for person in config["people"]:
        member = members_by_name.get(person["name"])
        color_key_by_name[person["name"]] = (
            schedule_person_key(member) if member is not None else person["name"]
        )
    color_by_key = repository.ensure_member_colors(list(color_key_by_name.values()))
    color_by_name = {
        name: color_by_key.get(person_key)
        for name, person_key in color_key_by_name.items()
    }
    schedule = [
        {
            **item,
            "main_color_index": color_by_name.get(item["main"]),
            "backup_color_index": color_by_name.get(item["backup"]),
            "main_key": item["main"],
            "backup_key": item["backup"],
            "main": labels.get(item["main"], item["main"]),
            "backup": labels.get(item["backup"], item["backup"]),
        }
        for item in schedule
    ]
    stats = {labels.get(key, key): value for key, value in canonical_stats.items()}

    print_terminal_calendar(
        schedule,
        config["year"],
        config["month"],
        config["calendar"],
    )
    print_summary(stats, config["calendar"])

    csv_path = args.csv or config.get("output", {}).get("csv")
    if csv_path:
        output_path = Path(csv_path)
        write_schedule_csv(schedule, output_path)
        print(f"\nCSV written to: {output_path}")

    html_path = resolve_html_path(config, args.html)
    export_html_calendar(
        schedule=schedule,
        year=config["year"],
        month=config["month"],
        calendar_type=config["calendar"],
        output_path=html_path,
    )
    print(f"HTML written to: {html_path}")

    image_path = resolve_image_path(config, args.image)
    export_image_calendar(
        schedule=schedule,
        year=config["year"],
        month=config["month"],
        calendar_type=config["calendar"],
        output_path=image_path,
        stats=stats,
    )
    print(f"Image written to: {image_path}")

    if args.save_history:
        save_month_to_db(
            db_path=db_path,
            year=config["year"],
            month=config["month"],
            schedule=schedule,
            stats=canonical_stats,
            calendar_type=config["calendar"],
        )
        print(f"History saved to: {db_path}")
