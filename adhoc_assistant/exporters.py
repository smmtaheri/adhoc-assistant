import csv
import html
import shutil
import subprocess
import tempfile
from datetime import date
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from .calendars import (
    display_day,
    format_date,
    format_month_title,
    format_weekday,
    month_days,
)
from .constants import (
    GREGORIAN_CALENDAR_WEEKDAYS,
    JALALI_CALENDAR_WEEKDAYS,
    PERSIAN_WEEKDAY_NAMES,
    WEEKDAY_NAMES,
)
from .telegram_bot.messages import normalize_language
from .workload import workload_index


DAY_PALETTE = [
    "#fff8df",
    "#edf7ff",
    "#effaf0",
    "#fff0f1",
    "#f4f1ff",
    "#eef8f6",
]

PERSON_BACKGROUND_PALETTE = [
    "#fff8df",
    "#edf7ff",
    "#effaf0",
    "#fff0f1",
    "#f4f1ff",
    "#eef8f6",
    "#fff4e5",
    "#eef2ff",
    "#f4f8e8",
    "#fff1f7",
    "#eaf8fb",
    "#f6efe8",
    "#f0f1ff",
    "#eef8ed",
    "#fff0e8",
    "#eaf6f1",
    "#f7efff",
    "#eef5ff",
    "#f5f7e7",
    "#fff2ec",
]

OFF_DAY_BACKGROUND = "#eef1f3"
OFF_DAY_BORDER = "#c5cbd1"


GREGORIAN_MONTH_NAMES_BY_LANGUAGE = {
    "en": {
        1: "January",
        2: "February",
        3: "March",
        4: "April",
        5: "May",
        6: "June",
        7: "July",
        8: "August",
        9: "September",
        10: "October",
        11: "November",
        12: "December",
    },
    "fa": {
        1: "ژانویه",
        2: "فوریه",
        3: "مارس",
        4: "آوریل",
        5: "مه",
        6: "ژوئن",
        7: "ژوئیه",
        8: "اوت",
        9: "سپتامبر",
        10: "اکتبر",
        11: "نوامبر",
        12: "دسامبر",
    },
    "ar": {
        1: "يناير",
        2: "فبراير",
        3: "مارس",
        4: "أبريل",
        5: "مايو",
        6: "يونيو",
        7: "يوليو",
        8: "أغسطس",
        9: "سبتمبر",
        10: "أكتوبر",
        11: "نوفمبر",
        12: "ديسمبر",
    },
    "ru": {
        1: "Январь",
        2: "Февраль",
        3: "Март",
        4: "Апрель",
        5: "Май",
        6: "Июнь",
        7: "Июль",
        8: "Август",
        9: "Сентябрь",
        10: "Октябрь",
        11: "Ноябрь",
        12: "Декабрь",
    },
}

JALALI_MONTH_NAMES_BY_LANGUAGE = {
    "en": {
        1: "Farvardin",
        2: "Ordibehesht",
        3: "Khordad",
        4: "Tir",
        5: "Mordad",
        6: "Shahrivar",
        7: "Mehr",
        8: "Aban",
        9: "Azar",
        10: "Dey",
        11: "Bahman",
        12: "Esfand",
    },
    "fa": {
        1: "فروردین",
        2: "اردیبهشت",
        3: "خرداد",
        4: "تیر",
        5: "مرداد",
        6: "شهریور",
        7: "مهر",
        8: "آبان",
        9: "آذر",
        10: "دی",
        11: "بهمن",
        12: "اسفند",
    },
    "ar": {
        1: "فروردين",
        2: "أرديبهشت",
        3: "خرداد",
        4: "تير",
        5: "مرداد",
        6: "شهريور",
        7: "مهر",
        8: "آبان",
        9: "آذر",
        10: "دي",
        11: "بهمن",
        12: "إسفند",
    },
    "ru": {
        1: "Фарвардин",
        2: "Ордибехешт",
        3: "Хордад",
        4: "Тир",
        5: "Мордад",
        6: "Шахривар",
        7: "Мехр",
        8: "Абан",
        9: "Азар",
        10: "Дей",
        11: "Бахман",
        12: "Эсфанд",
    },
}

WEEKDAY_NAMES_BY_LANGUAGE = {
    "en": WEEKDAY_NAMES,
    "fa": PERSIAN_WEEKDAY_NAMES,
    "ar": {
        0: "الاثنين",
        1: "الثلاثاء",
        2: "الأربعاء",
        3: "الخميس",
        4: "الجمعة",
        5: "السبت",
        6: "الأحد",
    },
    "ru": {
        0: "Понедельник",
        1: "Вторник",
        2: "Среда",
        3: "Четверг",
        4: "Пятница",
        5: "Суббота",
        6: "Воскресенье",
    },
}

IMAGE_TEXTS = {
    "en": {
        "title": "Adhoc Schedule - {month}",
        "summary_title": "Monthly summary",
        "main": "Bug Day",
        "backup": "Helper",
        "total": "Total",
        "workload": "Workload / 10",
        "subtitle": "Team calendar from Saturday through Friday.",
    },
    "fa": {
        "title": "برنامه ادهاک {month}",
        "summary_title": "آمار ماهانه",
        "main": "روز باگ",
        "backup": "پشتیبان",
        "total": "کل",
        "workload": "لود کاری / 10",
        "subtitle": "تقویم تیم از شنبه تا جمعه.",
    },
    "ar": {
        "title": "جدول Adhoc - {month}",
        "summary_title": "الملخص الشهري",
        "main": "المسؤول الأساسي",
        "backup": "الاحتياطي",
        "total": "المجموع",
        "workload": "العبء / 10",
        "subtitle": "تقويم الفريق من السبت إلى الجمعة.",
    },
    "ru": {
        "title": "График Adhoc - {month}",
        "summary_title": "Месячная сводка",
        "main": "Основной",
        "backup": "Резерв",
        "total": "Всего",
        "workload": "Нагрузка / 10",
        "subtitle": "Календарь команды с субботы по пятницу.",
    },
}


def legacy_default_language_for_calendar(calendar_type: str) -> str:
    return "fa" if calendar_type == "jalali" else "en"


def export_language(language: str | None, calendar_type: str) -> str:
    if language is None:
        return legacy_default_language_for_calendar(calendar_type)
    return normalize_language(language, calendar_type)


def text_direction(language: str) -> str:
    return "rtl" if language in {"fa", "ar"} else "ltr"


def localized_year(year: int, language: str) -> str:
    if language == "fa":
        return str(year).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))
    if language == "ar":
        return str(year).translate(str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩"))
    return str(year)


def localized_month_title(
    year: int,
    month: int,
    calendar_type: str,
    language: str | None = None,
) -> str:
    lang = export_language(language, calendar_type)
    if calendar_type == "jalali":
        month_name = JALALI_MONTH_NAMES_BY_LANGUAGE[lang][month]
    else:
        month_name = GREGORIAN_MONTH_NAMES_BY_LANGUAGE[lang][month]
    year_label = localized_year(year, lang)
    if lang == "fa" and calendar_type == "jalali":
        return f"{month_name} ماه {year_label}"
    return f"{month_name} {year_label}"


def calendar_weekday_names(
    calendar_type: str,
    language: str | None = None,
) -> dict[int, str]:
    if language is None and calendar_type == "jalali":
        return PERSIAN_WEEKDAY_NAMES
    lang = export_language(language, calendar_type)
    return WEEKDAY_NAMES_BY_LANGUAGE[lang]


def visual_weekdays(
    calendar_type: str,
    *,
    include_friday: bool = False,
) -> list[int]:
    if calendar_type == "jalali":
        weekdays = list(JALALI_CALENDAR_WEEKDAYS)
        return [4, *weekdays] if include_friday else weekdays
    weekdays = list(GREGORIAN_CALENDAR_WEEKDAYS)
    return [*weekdays, 4] if include_friday else weekdays


def internal_date(item: dict) -> date:
    return date.fromisoformat(item.get("gregorian_date", item["date"]))


def print_terminal_calendar(
    schedule: list[dict],
    year: int,
    month: int,
    calendar_type: str,
) -> None:
    weekdays = visual_weekdays(calendar_type)
    rows = build_calendar_rows(schedule, calendar_type)
    cell_width = 19
    separator = "-" * ((cell_width + 3) * len(weekdays) - 3)
    weekday_names = calendar_weekday_names(calendar_type)

    print(f"Bug Day Schedule - {format_month_title(year, month, calendar_type)}")
    print(
        " | ".join(
            weekday_names[weekday].center(cell_width)
            for weekday in weekdays
        )
    )
    print(separator)

    for row in rows:
        day_line = []
        helper_line = []
        for item in row:
            if item is None:
                day_line.append(" " * cell_width)
                helper_line.append(" " * cell_width)
                continue

            day_number = str(item.get("day", item["date"].split("-")[-1]))
            owner = f"{day_number.zfill(2)} {item['main']}"
            helper = f"   {item['backup']}"
            day_line.append(owner[:cell_width].ljust(cell_width))
            helper_line.append(helper[:cell_width].ljust(cell_width))

        print(" | ".join(day_line))
        print(" | ".join(helper_line))
        print(separator)


def print_summary(stats: dict, calendar_type: str) -> None:
    thursday_label = "پنجشنبه" if calendar_type == "jalali" else "Thursday"

    print("\n\n## Summary")
    print(f"| Person | Main | Backup | Total | {thursday_label} |")
    print("|---|---:|---:|---:|---:|")

    for name, stat in sorted(stats.items()):
        print(
            f"| {name} | "
            f"{stat['main_count']} | "
            f"{stat['backup_count']} | "
            f"{stat['total_count']} | "
            f"{stat['thursday_count']} |"
        )


def write_schedule_csv(schedule: list[dict], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["date", "weekday", "holiday", "main", "backup"],
        )
        writer.writeheader()
        writer.writerows(
            {
                "date": item["date"],
                "weekday": item["weekday"],
                "holiday": item["holiday"],
                "main": item["main"],
                "backup": item["backup"],
            }
            for item in schedule
        )


def default_html_output_path(year: int, month: int) -> Path:
    return Path(f"adhoc_schedule_{year}_{month:02d}.html")


def default_image_output_path(year: int, month: int) -> Path:
    return Path(f"adhoc_schedule_{year}_{month:02d}.jpg")


def build_calendar_rows(
    schedule: list[dict],
    calendar_type: str,
    *,
    year: int | None = None,
    month: int | None = None,
    include_friday: bool = False,
) -> list[list[dict | None]]:
    weekdays = visual_weekdays(calendar_type, include_friday=include_friday)
    weekday_columns = {weekday: index for index, weekday in enumerate(weekdays)}
    rows = []
    current_row = [None] * len(weekdays)

    if include_friday:
        if year is None or month is None:
            raise ValueError("year and month are required when rendering Friday")

        schedule_by_date = {internal_date(item): item for item in schedule}
        days = month_days(year, month, calendar_type)
        for current_day in days:
            if current_day.weekday() == 5 and any(current_row):
                rows.append(current_row)
                current_row = [None] * len(weekdays)

            item = schedule_by_date.get(current_day)
            if current_day.weekday() == 4:
                item = {
                    "gregorian_date": current_day.isoformat(),
                    "date": format_date(current_day, calendar_type),
                    "day": display_day(current_day, calendar_type),
                    "weekday": format_weekday(current_day, calendar_type),
                    "holiday": "",
                    "main": "",
                    "backup": "",
                    "is_off_day": True,
                }
            if item is not None:
                current_row[weekday_columns[current_day.weekday()]] = item

        if any(current_row):
            rows.append(current_row)
        return rows

    for item in schedule:
        current_day = internal_date(item)
        if current_day.weekday() == 5 and any(current_row):
            rows.append(current_row)
            current_row = [None] * len(weekdays)

        column = weekday_columns[current_day.weekday()]
        current_row[column] = item

    if any(current_row):
        rows.append(current_row)

    return rows


def render_calendar_card(
    item: dict | None,
) -> str:
    if item is None:
        return '<div class="day-card day-card--empty"></div>'

    current_day = internal_date(item)
    day_number = html.escape(str(item.get("day", current_day.day)))
    if item.get("is_off_day"):
        return f"""
        <article class="day-card day-card--off" style="--card-bg: {OFF_DAY_BACKGROUND}">
            <div class="day-card__top">
                <span class="day-number day-number--off">{day_number}</span>
            </div>
        </article>
    """

    color_index = item.get("main_color_index")
    if not isinstance(color_index, int) or not 0 <= color_index < len(PERSON_BACKGROUND_PALETTE):
        color_index = current_day.day % len(DAY_PALETTE)
        background = DAY_PALETTE[color_index]
    else:
        background = PERSON_BACKGROUND_PALETTE[color_index]
    main_lines = svg_text_lines(item["main"], max_chars=11, max_lines=2)
    main_markup = []
    for index, line in enumerate(main_lines):
        indent = ""
        if index == 1:
            indent_em = min(len(main_lines[0]) * 0.28, 3.2)
            indent = f' style="margin-inline-start: {indent_em:.2f}em"'
        main_markup.append(
            f'<span class="bug-day-name__line"{indent}>{html.escape(line)}</span>'
        )
    main = "".join(main_markup)
    backup = html.escape(item["backup"])
    holiday = html.escape(item.get("holiday", ""))
    holiday_badge = f'<div class="holiday-badge">{holiday}</div>' if holiday else ""

    return f"""
        <article class="day-card" style="--card-bg: {background}">
            <div class="day-card__top">
                <span class="day-number">{day_number}</span>
                {holiday_badge}
            </div>
            <strong class="bug-day-name">{main}</strong>
            <div class="helper-pill">
                <strong>{backup}</strong>
            </div>
        </article>
    """


def export_html_calendar(
    schedule: list[dict],
    year: int,
    month: int,
    calendar_type: str,
    output_path: Path,
    language: str | None = None,
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    lang = export_language(language, calendar_type)
    direction = text_direction(lang)
    weekdays = visual_weekdays(calendar_type, include_friday=True)
    rows = build_calendar_rows(
        schedule,
        calendar_type,
        year=year,
        month=month,
        include_friday=True,
    )
    weekday_names = calendar_weekday_names(calendar_type, lang)
    weekday_headers = "\n".join(
        f"<div class=\"weekday-heading\">{html.escape(weekday_names[index])}</div>"
        for index in weekdays
    )
    week_rows = "\n".join(
        f"""
        <section class="calendar-row">
            {"".join(render_calendar_card(item) for item in row)}
        </section>
        """
        for row in rows
    )
    month_title = localized_month_title(year, month, calendar_type, lang)
    title = html.escape(IMAGE_TEXTS[lang]["title"].format(month=month_title))
    subtitle = IMAGE_TEXTS[lang]["subtitle"]

    document = f"""<!doctype html>
<html lang="{lang}" dir="{direction}">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>{title}</title>
    <style>
        :root {{
            --bg: #f7f7f4;
            --text: #202124;
            --muted: #696b70;
            --line: #deded8;
            --card: #fff8df;
            --accent: #19766d;
            --accent-soft: #dff1ed;
            --week-line: #d0d5d3;
        }}

        * {{
            box-sizing: border-box;
        }}

        body {{
            margin: 0;
            background: var(--bg);
            color: var(--text);
            font-family: Inter, "Segoe UI", Tahoma, sans-serif;
            line-height: 1.6;
        }}

        .page {{
            width: min(1380px, calc(100% - 32px));
            margin: 0 auto;
            padding: 32px 0 40px;
        }}

        .page-header {{
            display: flex;
            align-items: end;
            justify-content: space-between;
            gap: 16px;
            margin-bottom: 20px;
            border-bottom: 1px solid var(--line);
            padding-bottom: 16px;
        }}

        h1 {{
            margin: 0;
            font-size: clamp(1.6rem, 3vw, 2.4rem);
            font-weight: 800;
        }}

        .subtitle {{
            margin: 6px 0 0;
            color: var(--muted);
            font-size: 0.95rem;
        }}

        .calendar {{
            display: grid;
            gap: 14px;
            direction: ltr;
        }}

        .weekday-row,
        .calendar-row {{
            display: grid;
            grid-template-columns: repeat(7, minmax(0, 1fr));
            gap: 10px;
        }}

        .weekday-row {{
            padding: 0 0 8px;
            border-bottom: 2px solid var(--week-line);
        }}

        .calendar-row {{
            padding-bottom: 14px;
            border-bottom: 1px solid var(--week-line);
        }}

        .calendar-row:last-child {{
            border-bottom: 0;
        }}

        .weekday-heading {{
            color: var(--muted);
            font-size: 0.9rem;
            font-weight: 700;
            padding: 0 4px;
        }}

        .day-card {{
            min-height: 150px;
            position: relative;
            background: var(--card-bg, var(--card));
            border: 1px solid #e6b64d;
            border-radius: 8px;
            padding: 12px;
            display: flex;
            flex-direction: column;
            gap: 12px;
            box-shadow: 0 1px 2px rgba(20, 20, 20, 0.04);
        }}

        .day-card--empty {{
            background: transparent;
            border-style: dashed;
            box-shadow: none;
        }}

        .day-card--off {{
            color: #59636d;
            border-color: {OFF_DAY_BORDER};
            box-shadow: none;
        }}

        .day-number--off {{
            background: #dfe4e8;
            color: #59636d;
        }}

        .day-card__top {{
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 8px;
            min-height: 28px;
        }}

        .day-number {{
            width: 32px;
            height: 32px;
            border-radius: 50%;
            background: var(--accent-soft);
            color: var(--accent);
            display: inline-flex;
            align-items: center;
            justify-content: center;
            font-weight: 800;
        }}

        .holiday-badge {{
            color: #7a4e00;
            font-size: 0.78rem;
            font-weight: 700;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }}

        .bug-day-name {{
            display: grid;
            gap: 2px;
            padding-top: 8px;
            border-top: 1px solid var(--line);
            font-size: 1.18rem;
            font-weight: 850;
            overflow-wrap: anywhere;
        }}

        .bug-day-name__line {{
            min-width: 0;
        }}

        .helper-pill {{
            position: absolute;
            inset-inline-end: 10px;
            bottom: 10px;
            max-width: calc(100% - 20px);
            display: inline-flex;
            align-items: center;
            color: var(--muted);
            background: rgba(255, 255, 255, 0.66);
            border: 1px solid rgba(120, 120, 120, 0.16);
            border-radius: 999px;
            padding: 3px 8px;
            font-size: 0.68rem;
            white-space: normal;
            text-align: end;
            line-height: 1.25;
        }}

        .helper-pill strong {{
            color: var(--text);
            font-size: clamp(0.52rem, 0.72rem, 0.72rem);
            font-weight: 650;
            overflow-wrap: anywhere;
        }}

        @media (max-width: 820px) {{
            .page {{
                width: min(100% - 20px, 680px);
                padding-top: 20px;
            }}

            .page-header {{
                display: block;
            }}

            .weekday-row {{
                display: none;
            }}

            .calendar-row {{
                grid-template-columns: repeat(2, minmax(0, 1fr));
            }}

            .day-card--empty {{
                display: none;
            }}
        }}

        @media (max-width: 520px) {{
            .calendar-row {{
                grid-template-columns: 1fr;
            }}

            .day-card {{
                min-height: 0;
            }}
        }}
    </style>
</head>
<body>
    <main class="page">
        <header class="page-header">
            <div>
                <h1>{title}</h1>
                <p class="subtitle">{html.escape(subtitle)}</p>
            </div>
        </header>
        <div class="calendar">
            <section class="weekday-row">
                {weekday_headers}
            </section>
            {week_rows}
        </div>
    </main>
</body>
</html>
"""
    output_path.write_text(document, encoding="utf-8")


def svg_text_lines(
    value: str,
    *,
    max_chars: int,
    max_lines: int,
) -> list[str]:
    lines = wrap_svg_text(value, max_chars)
    if len(lines) <= max_lines:
        return lines

    clipped = lines[:max_lines]
    clipped[-1] = clipped[-1][: max(max_chars - 1, 1)].rstrip() + "…"
    return clipped


def svg_font_size_for_lines(
    lines: list[str],
    *,
    base_size: int,
    min_size: int,
    comfortable_chars: int,
) -> int:
    longest = max((len(line) for line in lines), default=0)
    if longest <= comfortable_chars:
        return base_size
    shrink = longest - comfortable_chars
    return max(min_size, base_size - shrink)


def svg_tspans(
    lines: list[str],
    *,
    x: int,
    line_height: int,
    x_values: list[int] | None = None,
) -> str:
    return "".join(
        f'<tspan x="{(x_values[index] if x_values else x)}" '
        f'dy="{0 if index == 0 else line_height}">{html.escape(line)}</tspan>'
        for index, line in enumerate(lines)
    )


def svg_name_line_x_values(
    lines: list[str],
    *,
    left: int,
    right: int,
    font_size: int,
) -> list[int]:
    if len(lines) <= 1:
        return [left]

    # Keep the second line visually indented under the first line while
    # guaranteeing that its estimated right edge stays inside the card.
    average_char_width = font_size * 0.56
    first_width = len(lines[0]) * average_char_width
    second_width = len(lines[1]) * average_char_width
    preferred = left + int(first_width * 0.5)
    latest_safe_start = right - int(second_width)
    return [left, max(left, min(preferred, latest_safe_start))]


def render_svg_day(
    item: dict | None,
    x: int,
    y: int,
    width: int,
    height: int,
) -> str:
    if item is None:
        return ""

    current_day = internal_date(item)
    day_number = html.escape(str(item.get("day", current_day.day)))
    if item.get("is_off_day"):
        return f"""
    <g>
        <rect x="{x}" y="{y}" width="{width}" height="{height}" rx="8"
              fill="{OFF_DAY_BACKGROUND}" stroke="{OFF_DAY_BORDER}" stroke-width="1"/>
        <circle cx="{x + 26}" cy="{y + 26}" r="16" fill="#dfe4e8"/>
        <text x="{x + 26}" y="{y + 31}" text-anchor="middle" class="day-number day-number--off">{day_number}</text>
        <line x1="{x + 12}" y1="{y + 52}" x2="{x + width - 12}" y2="{y + 52}"
              stroke="#d2d7dc"/>
    </g>
    """

    color_index = item.get("main_color_index")
    if not isinstance(color_index, int) or not 0 <= color_index < len(PERSON_BACKGROUND_PALETTE):
        color_index = current_day.day % len(DAY_PALETTE)
        bg = DAY_PALETTE[color_index]
    else:
        bg = PERSON_BACKGROUND_PALETTE[color_index]

    main_lines = svg_text_lines(item["main"], max_chars=11, max_lines=2)
    backup_lines = svg_text_lines(item["backup"], max_chars=23, max_lines=2)
    main_size = 25
    backup_size = svg_font_size_for_lines(
        backup_lines,
        base_size=13,
        min_size=9,
        comfortable_chars=18,
    )
    main_line_height = max(17, main_size + 4)
    backup_line_height = max(11, backup_size + 3)
    main_y = y + 76 if len(main_lines) > 1 else y + 92
    helper_box_height = 31 if len(backup_lines) == 1 else 44
    helper_box_y = y + height - helper_box_height - 10
    helper_text_y = helper_box_y + 19 if len(backup_lines) == 1 else helper_box_y + 16
    main_left = x + 18
    main_right = x + width - 18
    main_x_values = svg_name_line_x_values(
        main_lines,
        left=main_left,
        right=main_right,
        font_size=main_size,
    )
    main_markup = svg_tspans(
        main_lines,
        x=main_left,
        x_values=main_x_values,
        line_height=main_line_height,
    )
    backup_markup = svg_tspans(
        backup_lines,
        x=x + width - 26,
        line_height=backup_line_height,
    )
    holiday = html.escape(item.get("holiday", ""))
    holiday_text = (
        f'<text x="{x + width - 14}" y="{y + 26}" text-anchor="end" '
        f'class="holiday">{holiday}</text>'
        if holiday
        else ""
    )

    return f"""
    <g>
        <rect x="{x}" y="{y}" width="{width}" height="{height}" rx="8"
              fill="{bg}" stroke="#e6b64d" stroke-width="1"/>
        <circle cx="{x + 26}" cy="{y + 26}" r="16" fill="#dff1ed"/>
        <text x="{x + 26}" y="{y + 31}" text-anchor="middle" class="day-number">{day_number}</text>
        {holiday_text}
        <line x1="{x + 12}" y1="{y + 52}" x2="{x + width - 12}" y2="{y + 52}"
              stroke="#deded8"/>
        <text x="{main_left}" y="{main_y}" class="owner" font-size="{main_size}px">{main_markup}</text>
        <rect x="{x + 14}" y="{helper_box_y}" width="{width - 28}" height="{helper_box_height}"
              rx="13.5" fill="#ffffff" fill-opacity="0.78" stroke="#dddddd"/>
        <text x="{x + width - 26}" y="{helper_text_y}" text-anchor="end"
              class="helper" font-size="{backup_size}px">{backup_markup}</text>
    </g>
    """


def svg_title(year: int, month: int, calendar_type: str) -> str:
    return svg_title_for_language(year, month, calendar_type)


def svg_title_for_language(
    year: int,
    month: int,
    calendar_type: str,
    language: str | None = None,
) -> str:
    lang = export_language(language, calendar_type)
    month_title = localized_month_title(year, month, calendar_type, lang)
    return IMAGE_TEXTS[lang]["title"].format(month=month_title)


def summary_values(stats: dict | None) -> list[tuple[str, dict]]:
    if not stats:
        return []
    from .workload import rank_workloads

    ranked = rank_workloads(stats)
    rows = [
        (
            name,
            {
                "main_count": int(values.get("main_count", 0)),
                "backup_count": int(values.get("backup_count", 0)),
                "total_count": int(values.get("total_count", 0)),
                "workload_score": values["workload_score"],
                "schedule_level": values["schedule_level"],
            },
        )
        for name, values in ranked.items()
    ]
    return sorted(rows, key=lambda item: (
        -ranked[item[0]]["workload_score"],
        item[0].casefold(),
    ))


def wrap_svg_text(value: str, max_chars: int) -> list[str]:
    words = value.split()
    if not words:
        return [""]

    lines: list[str] = []
    current = ""
    for word in words:
        chunks = [
            word[index : index + max_chars]
            for index in range(0, len(word), max_chars)
        ]
        for chunk in chunks:
            candidate = chunk if not current else f"{current} {chunk}"
            if len(candidate) <= max_chars:
                current = candidate
            else:
                if current:
                    lines.append(current)
                current = chunk
    if current:
        lines.append(current)
    return lines


def render_svg_summary(
    stats: dict | None,
    calendar_type: str,
    left: int,
    start_y: int,
    width: int,
    language: str | None = None,
) -> tuple[str, int]:
    rows = summary_values(stats)
    if not rows:
        return "", 0

    lang = export_language(language, calendar_type)
    direction = text_direction(lang)
    labels = (
        IMAGE_TEXTS[lang]["main"],
        IMAGE_TEXTS[lang]["backup"],
        IMAGE_TEXTS[lang]["total"],
        IMAGE_TEXTS[lang]["workload"],
    )
    title = IMAGE_TEXTS[lang]["summary_title"]
    anchor = "start"
    if direction == "rtl":
        safe_inset = 96
        title_x = width - left - safe_inset
        name_x = width - left - 18 - safe_inset
        value_columns = (left + 105, left + 255, left + 405, left + 555)
    else:
        title_x = left
        name_x = left + 18
        value_columns = (
            width - left - 550, width - left - 400,
            width - left - 250, width - left - 100,
        )

    line_height = 16
    row_gap = 12
    wrapped_rows = [(name, wrap_svg_text(name, 24), values) for name, values in rows]
    row_heights = [max(26, len(name_lines) * line_height) + row_gap for _, name_lines, _ in wrapped_rows]
    summary_height = 62 + sum(row_heights)
    main_x, backup_x, total_x, workload_x = value_columns
    header_y = start_y + 40

    parts = [
        f'<text x="{title_x}" y="{start_y + 24}" text-anchor="{anchor}" '
        f'direction="{direction}" unicode-bidi="plaintext" class="summary-title">{html.escape(title)}</text>',
        f'<text x="{main_x}" y="{header_y}" text-anchor="middle" class="summary-head">{html.escape(labels[0])}</text>',
        f'<text x="{backup_x}" y="{header_y}" text-anchor="middle" class="summary-head">{html.escape(labels[1])}</text>',
        f'<text x="{total_x}" y="{header_y}" text-anchor="middle" class="summary-head">{html.escape(labels[2])}</text>',
        f'<text x="{workload_x}" y="{header_y}" text-anchor="middle" class="summary-head">{html.escape(labels[3])}</text>',
    ]

    current_y = header_y + 26
    for (name, name_lines, values), row_height in zip(wrapped_rows, row_heights):
        value_y = current_y + max(0, (row_height - row_gap - 26) // 2)
        line_parts = [
            f'<tspan x="{name_x}" dy="{0 if index == 0 else line_height}">'
            f"{html.escape(line)}</tspan>"
            for index, line in enumerate(name_lines)
        ]
        parts.append(
            f'<text x="{name_x}" y="{current_y}" text-anchor="{anchor}" direction="{direction}" '
            f'unicode-bidi="plaintext" class="summary-name">{"".join(line_parts)}</text>'
        )
        parts.append(
            f'<text x="{main_x}" y="{value_y}" text-anchor="middle" class="summary-value">{values["main_count"]}</text>'
        )
        parts.append(
            f'<text x="{backup_x}" y="{value_y}" text-anchor="middle" class="summary-value">{values["backup_count"]}</text>'
        )
        parts.append(
            f'<text x="{total_x}" y="{value_y}" text-anchor="middle" class="summary-value">{values["total_count"]}</text>'
        )
        workload_label = f"{workload_index(values['workload_score']):.1f}/10"
        parts.append(
            f'<text x="{workload_x}" y="{value_y}" text-anchor="middle" class="summary-value">'
            f'{html.escape(workload_label)}</text>'
        )
        current_y += row_height

    return "\n".join(parts), summary_height


def export_image_calendar(
    schedule: list[dict],
    year: int,
    month: int,
    calendar_type: str,
    output_path: Path,
    stats: dict | None = None,
    language: str | None = None,
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    svg = build_calendar_svg(schedule, year, month, calendar_type, stats, language)
    if output_path.suffix.lower() in {".jpg", ".jpeg"}:
        write_svg_as_jpg(svg, output_path)
        return
    output_path.write_text(svg, encoding="utf-8")


def ensure_jpg_export_support() -> None:
    """Fail fast when the runtime cannot render JPG previews."""
    if shutil.which("rsvg-convert") is None:
        raise RuntimeError(
            "rsvg-convert is required to export JPG calendar images. "
            "Install librsvg2-bin (or run via the provided Docker/Compose image)."
        )


def build_calendar_svg(
    schedule: list[dict],
    year: int,
    month: int,
    calendar_type: str,
    stats: dict | None = None,
    language: str | None = None,
) -> str:
    lang = export_language(language, calendar_type)
    direction = text_direction(lang)
    weekdays = visual_weekdays(calendar_type, include_friday=True)
    rows = build_calendar_rows(
        schedule,
        calendar_type,
        year=year,
        month=month,
        include_friday=True,
    )
    weekday_names = calendar_weekday_names(calendar_type, lang)
    cell_width = 198
    cell_height = 174
    gap = 12
    rtl_canvas_gutter = 480 if direction == "rtl" else 0
    rtl_content_shift = rtl_canvas_gutter // 2
    left = 40 + rtl_content_shift
    top = 150
    base_width = 40 * 2 + len(weekdays) * cell_width + (len(weekdays) - 1) * gap
    width = base_width + rtl_canvas_gutter
    calendar_height = len(rows) * cell_height + max(len(rows) - 1, 0) * gap
    summary_markup, summary_height = render_svg_summary(
        stats=stats,
        calendar_type=calendar_type,
        left=left,
        start_y=top + calendar_height + 28,
        width=width,
        language=lang,
    )
    height = top + calendar_height + 48 + summary_height
    title = html.escape(svg_title_for_language(year, month, calendar_type, lang))
    rtl_safe_inset = 96 if direction == "rtl" else 0
    title_x = width - left - rtl_safe_inset if direction == "rtl" else left
    title_anchor = "start"
    title_direction = direction

    weekday_labels = []
    for index, weekday in enumerate(weekdays):
        x = left + index * (cell_width + gap) + cell_width / 2
        weekday_labels.append(
            f'<text x="{x}" y="104" text-anchor="middle" class="weekday">'
            f"{html.escape(weekday_names[weekday])}</text>"
        )

    cards = []
    for row_index, row in enumerate(rows):
        y = top + row_index * (cell_height + gap)
        for column_index, item in enumerate(row):
            x = left + column_index * (cell_width + gap)
            cards.append(
                render_svg_day(
                    item,
                    x,
                    y,
                    cell_width,
                    cell_height,
                )
            )

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}"
     viewBox="0 0 {width} {height}" style="background:#ffffff">
    <style>
        .title {{ font: 900 38px "Noto Sans Arabic", "Iranian Sans", "Noto Sans", sans-serif; fill: #202124; }}
        .weekday {{ font: 850 17px "Noto Sans Arabic", "Iranian Sans", "Noto Sans", sans-serif; fill: #55585f; }}
        .day-number {{ font: 900 17px "Noto Sans", sans-serif; fill: #19766d; }}
        .day-number--off {{ fill: #59636d; }}
        .holiday {{ font: 800 13px "Noto Sans Arabic", "Iranian Sans", "Noto Sans", sans-serif; fill: #7a4e00; }}
        .owner {{ font-family: "Noto Sans", sans-serif; font-weight: 900; fill: #202124; }}
        .helper {{ font-family: "Noto Sans", sans-serif; font-weight: 800; fill: #4f5358; }}
        .summary-title {{ font: 900 22px "Noto Sans Arabic", "Iranian Sans", "Noto Sans", sans-serif; fill: #202124; }}
        .summary-head {{ font: 850 15px "Noto Sans Arabic", "Iranian Sans", "Noto Sans", sans-serif; fill: #55585f; }}
        .summary-name {{ font: 800 16px "Noto Sans", sans-serif; fill: #202124; }}
        .summary-value {{ font: 900 16px "Noto Sans", sans-serif; fill: #202124; }}
    </style>
    <rect x="0" y="0" width="{width}" height="{height}" fill="#ffffff"/>
    <text x="{title_x}" y="66" text-anchor="{title_anchor}" direction="{title_direction}"
          unicode-bidi="plaintext" class="title">{title}</text>
    {"".join(weekday_labels)}
    <line x1="{left}" y1="118" x2="{width - left}" y2="118" stroke="#d0d5d3" stroke-width="2"/>
    {"".join(cards)}
    {summary_markup}
</svg>
"""


def write_svg_as_jpg(svg: str, output_path: Path) -> None:
    ensure_jpg_export_support()
    converter = shutil.which("rsvg-convert")
    if converter is None:
        raise RuntimeError("rsvg-convert is required to export JPG calendar images.")
    temp_root = output_path.parent / ".render-tmp"
    temp_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=temp_root) as tmp_dir:
        svg_path = Path(tmp_dir) / f"{output_path.stem}.svg"
        png_path = Path(tmp_dir) / f"{output_path.stem}.png"
        svg_path.write_text(svg, encoding="utf-8")

        result = subprocess.run(
            [converter, "-z", "2", "-f", "png", "-o", str(png_path), str(svg_path)],
            check=True,
            capture_output=True,
            text=True,
        )
        if not png_path.is_file() or png_path.stat().st_size == 0:
            raise RuntimeError(
                "rsvg-convert did not produce a PNG preview. "
                f"stdout={result.stdout.strip()!r} stderr={result.stderr.strip()!r}"
            )
        try:
            with Image.open(png_path) as image:
                background = Image.new("RGB", image.size, "#ffffff")
                if image.mode == "RGBA":
                    background.paste(image, mask=image.split()[3])
                else:
                    background.paste(image)
                background.save(output_path, format="JPEG", quality=94, optimize=True)
        except UnidentifiedImageError as exc:
            header = png_path.read_bytes()[:32].hex()
            raise RuntimeError(
                "rsvg-convert produced an unreadable PNG preview. "
                f"path={png_path} size={png_path.stat().st_size} header={header!r} "
                f"stdout={result.stdout.strip()!r} stderr={result.stderr.strip()!r}"
            ) from exc
