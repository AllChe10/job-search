"""Собирает вакансии и задачи из RSS, пишет дайджест и воронку откликов в Obsidian.

Только стандартная библиотека: requests и BeautifulSoup не нужны.
Запуск:
    python search.py --dry-run
    python search.py
    python search.py --applied URL --note "куда отправил"
    python search.py --status URL ответ --next-step "уточнить детали"
    python search.py --funnel
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse, urlunparse
from urllib.request import Request, urlopen

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG = BASE_DIR / "config.json"
TIMEOUT = 30
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

STATUSES = ["отправлен", "ответ", "приглашение", "оффер", "отказ", "архив"]
STATUS_ALIASES = {
    "sent": "отправлен",
    "отправил": "отправлен",
    "отправлен": "отправлен",
    "отправлено": "отправлен",
    "reply": "ответ",
    "ответ": "ответ",
    "ответил": "ответ",
    "ответили": "ответ",
    "reject": "отказ",
    "отказ": "отказ",
    "отказали": "отказ",
    "invite": "приглашение",
    "приглашение": "приглашение",
    "пригласили": "приглашение",
    "offer": "оффер",
    "оффер": "оффер",
    "archive": "архив",
    "архив": "архив",
    "закрыт": "архив",
}
STATUS_ORDER = {
    "приглашение": 0,
    "ответ": 1,
    "отправлен": 2,
    "оффер": 3,
    "отказ": 4,
    "архив": 5,
}


@dataclass
class Item:
    source: str
    title: str
    url: str
    kind: str = ""
    company: str = ""
    salary: str = ""
    location: str = ""
    published: str = ""
    summary: str = ""
    score: int = 0
    services: list[str] = field(default_factory=list)
    budget_value: int = 0

    @property
    def key(self) -> str:
        return normalize_url(self.url)

    @property
    def dedupe_key(self) -> str:
        title = re.sub(r"[^\wа-яё]+", " ", self.title.lower()).strip()
        company = re.sub(r"[^\wа-яё]+", " ", self.company.lower()).strip()
        location = re.sub(r"[^\wа-яё]+", " ", self.location.lower()).strip()
        return f"{title}|{company}|{location}"


def fetch(url: str) -> bytes:
    request = Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/rss+xml, application/xml, text/xml, */*",
        },
    )
    with urlopen(request, timeout=TIMEOUT) as response:
        return response.read()


def text_of(node: ET.Element, tag: str) -> str:
    child = node.find(tag)
    if child is None:
        return ""
    return "".join(child.itertext())


def clean(value: str) -> str:
    value = html.unescape(value or "")
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def normalize_url(url: str) -> str:
    parsed = urlparse((url or "").strip())
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))


def parse_date(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        pass
    try:
        return parsedate_to_datetime(value).date().isoformat()
    except (TypeError, ValueError):
        return value[:10]


def parse_budget(value: str) -> int:
    """Достаёт наибольшее число из строки бюджета: «от 3 000 до 5 000 ₽» → 5000."""
    numbers = []
    for match in re.findall(r"\d[\d\s]*", value or ""):
        digits = re.sub(r"\s+", "", match)
        if digits.isdigit():
            numbers.append(int(digits))
    return max(numbers) if numbers else 0


def parse_hh(description: str) -> tuple[str, str, str]:
    company = ""
    location = ""
    salary = ""

    match = re.search(r"Вакансия компании:\s*(.*?)\s+Создана:", description)
    if match:
        company = match.group(1).strip()

    match = re.search(r"Регион:\s*(.*?)\s+Предполагаемый", description)
    if match:
        location = match.group(1).strip()

    match = re.search(r"Предполагаемый уровень месячного дохода:\s*(.*)$", description)
    if match:
        salary = match.group(1).strip()

    return company, location, salary


def parse_habr(title: str, description: str) -> tuple[str, str, str, str]:
    company = ""
    location = ""
    salary = ""

    match = re.search(r"Компания «(.+?)»", description)
    if match:
        company = match.group(1).strip()

    match = re.search(r"(?:от|до)\s*[\d\s]+(?:до\s*[\d\s]+)?\s*₽", description)
    if match:
        salary = re.sub(r"\s+", " ", match.group(0)).strip()
    elif match := re.search(r"\(([^()]*₽)\)", title):
        salary = match.group(1).strip()

    if "можно удалённо" in description.lower():
        location = "удалённо"

    match = re.search(r"«(.+?)»", title)
    if match:
        title = match.group(1).strip()
    title = re.sub(r"^Требуется\s+", "", title).strip()
    title = re.sub(r"\s*\([^()]*₽\)\s*$", "", title).strip()

    return title, company, location, salary


def parse_fl(title: str, description: str) -> tuple[str, str, str, str]:
    company = "FL.ru"
    location = ""
    salary = ""

    match = re.search(r"\(бюджет:\s*(.+?)\)", title, re.IGNORECASE)
    if match:
        salary = match.group(1).strip()
        title = re.sub(r"\s*\(бюджет:.*?\)", "", title, flags=re.IGNORECASE).strip()

    if not salary:
        match = re.search(r"Бюджет[^:]*:\s*(.+?)(?:\.|$)", description, re.IGNORECASE)
        if match:
            salary = match.group(1).strip()

    if "удалён" in description.lower():
        location = "удалённо"

    return title, company, location, salary


def parse_item(
    source_name: str, parser: str, node: ET.Element, kind: str = ""
) -> Item | None:
    title = clean(text_of(node, "title"))
    url = text_of(node, "link").strip()
    description = clean(text_of(node, "description"))
    published = parse_date(text_of(node, "pubDate"))

    if not title or not url:
        return None

    if parser == "hh":
        company, location, salary = parse_hh(description)
    elif parser == "habr":
        title, company, location, salary = parse_habr(title, description)
    elif parser == "fl":
        title, company, location, salary = parse_fl(title, description)
    else:
        company, location, salary = "", "", ""

    return Item(
        source=source_name,
        title=title,
        url=url,
        kind=kind or ("freelance" if parser == "fl" else "qa"),
        company=company,
        salary=salary,
        location=location,
        published=published,
        summary=description[:500],
    )


def parse_rss(source_name: str, parser: str, url: str, kind: str = "") -> list[Item]:
    root = ET.fromstring(fetch(url))
    items: list[Item] = []
    for node in root.findall(".//item"):
        item = parse_item(source_name, parser, node, kind)
        if item is not None:
            items.append(item)
    return items


def starts_word(text: str, word: str) -> bool:
    pattern = rf"(?<![a-zа-яё]){re.escape(word)}"
    return re.search(pattern, text, re.IGNORECASE) is not None


def service_keywords(services: list[dict]) -> list[str]:
    words: list[str] = []
    for service in services:
        for word in service.get("keywords", []):
            if word not in words:
                words.append(word)
    return words


def match_services(item: Item, services: list[dict]) -> tuple[list[str], int]:
    """Сопоставляет фриланс-задачу с услугами пользователя.

    Название услуги из заголовка весит больше, чем совпадение по описанию:
    в описании слова могут упоминаться случайно.
    """
    matched: list[str] = []
    bonus = 0
    for service in services:
        keywords = service.get("keywords", [])
        if not keywords:
            continue
        title_hits = [word for word in keywords if starts_word(item.title, word)]
        summary_hits = [word for word in keywords if starts_word(item.summary, word)]
        if title_hits:
            matched.append(service.get("name", "без названия"))
            bonus += 3 + len(title_hits)
        elif len(summary_hits) >= 2:
            matched.append(service.get("name", "без названия"))
            bonus += 1
    return matched, bonus


def score_item(item: Item, include: list[str]) -> int:
    haystack = f"{item.title} {item.summary} {item.location}".lower()
    score = 0
    for word in include:
        if starts_word(haystack, word):
            score += 1
    if "удалён" in haystack or "remote" in haystack:
        score += 3
    if "junior" in haystack or "стажер" in haystack or "стажёр" in haystack:
        score += 3
    if "senior" in haystack or "lead" in haystack:
        score -= 5
    return score


def score_freelance(item: Item, include: list[str], service_bonus: int) -> int:
    haystack = f"{item.title} {item.summary} {item.location}".lower()
    score = service_bonus
    for word in include:
        if starts_word(haystack, word):
            score += 1
    if "удалён" in haystack or "remote" in haystack:
        score += 3
    return score


def is_relevant(
    item: Item,
    include: list[str],
    exclude: list[str],
    service_words: list[str] | tuple[str, ...] = (),
) -> bool:
    text = f"{item.title} {item.company} {item.location} {item.summary}"
    if any(starts_word(text, word) for word in exclude):
        return False
    if item.kind == "freelance":
        return any(starts_word(item.title, word) for word in include) or any(
            starts_word(item.title, word) for word in service_words
        )
    if item.kind == "dev":
        return any(starts_word(item.title, word) for word in include)
    haystack = f"{item.title} {item.summary} {item.location}"
    return any(starts_word(haystack, word) for word in include)


def load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def save_json(path: Path, data: dict) -> None:
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def resolve_path(value: str) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    return BASE_DIR / path


def excerpt(text: str, limit: int = 220) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def render_digest(
    new_items: list[Item],
    total_found: int,
    errors: list[str],
    generated_at: datetime,
    funnel_note_name: str = "Отклики — воронка",
) -> str:
    lines = [
        "---",
        "type: dashboard",
        "topic: career",
        "status: active",
        f"updated: {generated_at.date().isoformat()}",
        "tags:",
        "  - career",
        "  - job-search",
        "---",
        "# Вакансии — дайджест",
        "",
        f"Обновлено: {generated_at.strftime('%Y-%m-%d %H:%M')}. "
        f"Новых: {len(new_items)}. Проверено: {total_found}.",
        "",
    ]

    if errors:
        lines.extend(["## Ошибки источников", ""])
        lines.extend(f"- {error}" for error in errors)
        lines.append("")

    if not new_items:
        lines.append("Новых вакансий и задач нет.")
        lines.append("")
        lines.append("Повторы не показываются: они записаны в `seen.json`.")
        lines.append(f"Воронка откликов: [[{funnel_note_name}]]")
        return "\n".join(lines)

    freelance = [item for item in new_items if item.kind == "freelance"]
    jobs = [item for item in new_items if item.kind != "freelance"]

    if freelance:
        lines.extend(["## Фриланс под услуги", ""])
        for item in freelance:
            details = [item.salary or "бюджет не указан", item.published]
            lines.append(
                f"- **{item.title}** — {' · '.join(part for part in details if part)}"
            )
            if item.services:
                lines.append(f"  Подходит: {', '.join(item.services)}")
            if item.summary:
                lines.append(f"  Коротко: {excerpt(item.summary)}")
            lines.append(f"  [Открыть]({item.url})")
        lines.append("")

    if jobs:
        lines.extend(["## Работа: вакансии и стажировки", ""])
        grouped: dict[str, list[Item]] = {}
        for item in jobs:
            grouped.setdefault(item.source, []).append(item)
        for source, items in grouped.items():
            lines.append(f"### {source}")
            lines.append("")
            for item in items:
                details = [
                    value
                    for value in (
                        item.company,
                        item.salary,
                        item.location,
                        item.published,
                    )
                    if value
                ]
                suffix = " · ".join(details)
                lines.append(f"- **{item.title}**" + (f" — {suffix}" if suffix else ""))
                lines.append(f"  [Открыть]({item.url})")
            lines.append("")

    lines.append("Повторы не показываются: они записаны в `seen.json`.")
    lines.append(f"Воронка откликов: [[{funnel_note_name}]]")
    return "\n".join(lines)


def normalize_status(value: str) -> str:
    key = (value or "").strip().lower()
    if key in STATUS_ALIASES:
        return STATUS_ALIASES[key]
    raise ValueError(
        f"Неизвестный статус «{value}». Допустимо: {', '.join(STATUSES)} "
        "(или sent, reply, invite, offer, reject, archive)."
    )


def parse_iso_date(value: str) -> date | None:
    try:
        return date.fromisoformat((value or "")[:10])
    except ValueError:
        return None


def load_applications(path: Path) -> dict:
    data = load_json(path)
    return data if isinstance(data, dict) else {}


def mark_applied(
    applications: dict,
    cache: dict,
    url: str,
    title: str = "",
    source: str = "",
    note: str = "",
) -> tuple[dict, bool]:
    key = normalize_url(url)
    meta = cache.get(key, {}) if isinstance(cache, dict) else {}
    now = datetime.now()
    today = now.date().isoformat()

    if key in applications:
        entry = applications[key]
        if note:
            entry["note"] = note
            entry["updated"] = now.isoformat(timespec="seconds")
        return entry, False

    entry = {
        "url": meta.get("url") or key,
        "title": title or meta.get("title") or key,
        "source": source or meta.get("source") or "",
        "kind": meta.get("kind") or "",
        "added": today,
        "status": "отправлен",
        "updated": now.isoformat(timespec="seconds"),
        "note": note,
        "next_step": "",
        "history": [{"date": today, "status": "отправлен"}],
    }
    applications[key] = entry
    return entry, True


def set_status(
    applications: dict,
    url: str,
    status: str,
    note: str = "",
    next_step: str = "",
) -> dict | None:
    key = normalize_url(url)
    entry = applications.get(key)
    if entry is None:
        return None
    now = datetime.now()
    entry["status"] = status
    entry["updated"] = now.isoformat(timespec="seconds")
    entry.setdefault("history", []).append(
        {"date": now.date().isoformat(), "status": status}
    )
    if note:
        entry["note"] = note
    if next_step:
        entry["next_step"] = next_step
    return entry


def status_since(entry: dict) -> date | None:
    status = entry.get("status", "")
    for record in reversed(entry.get("history") or []):
        if record.get("status") == status:
            parsed = parse_iso_date(record.get("date", ""))
            if parsed:
                return parsed
    return parse_iso_date(entry.get("updated") or entry.get("added") or "")


def is_follow_up_due(entry: dict, today: date, follow_up_days: int) -> bool:
    if entry.get("status") != "отправлен" or entry.get("reminded"):
        return False
    since = status_since(entry)
    return since is not None and (today - since).days >= follow_up_days


def next_step_hint(entry: dict, today: date, follow_up_days: int) -> str:
    status = entry.get("status", "")
    if status == "отправлен":
        if entry.get("reminded"):
            return "напоминание отправлено; ждать ответ"
        since = status_since(entry)
        days = (today - since).days if since else 0
        if days >= follow_up_days:
            return f"пора напомнить о себе: {days} дн. без ответа"
        return f"ждать ответ; если тишина {follow_up_days} дн. — коротко напомнить"
    if status == "ответ":
        return "уточнить детали и договориться о следующем шаге"
    if status == "приглашение":
        return "подготовиться к интервью или тестовому"
    if status == "отказ":
        return "записать причину, если она названа"
    if status == "оффер":
        return "оценить условия и ответить"
    if status == "архив":
        return "закрыто; вернуться, если появится ответ"
    return "—"


def md_cell(value: object) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = text.replace("|", "\\|")
    return text or "—"


def render_funnel(
    applications: dict, follow_up_days: int, generated_at: datetime
) -> str:
    today = generated_at.date()
    records = []
    for key, entry in applications.items():
        if not isinstance(entry, dict):
            continue
        due = is_follow_up_due(entry, today, follow_up_days)
        records.append((key, entry, due))

    records.sort(key=lambda rec: rec[1].get("updated", ""), reverse=True)
    records.sort(
        key=lambda rec: (
            0 if rec[2] else 1,
            STATUS_ORDER.get(rec[1].get("status", ""), 9),
        )
    )

    counts = {status: 0 for status in STATUSES}
    for _, entry, _ in records:
        status = entry.get("status", "")
        counts[status] = counts.get(status, 0) + 1
    due_records = [rec for rec in records if rec[2]]

    lines = [
        "---",
        "type: dashboard",
        "topic: career",
        "status: active",
        f"updated: {generated_at.date().isoformat()}",
        "tags:",
        "  - career",
        "  - job-search",
        "---",
        "# Отклики — воронка",
        "",
        f"Обновлено: {generated_at.strftime('%Y-%m-%d %H:%M')}. "
        f"Всего откликов: {len(records)}. Пора напомнить: {len(due_records)}.",
        "",
        "Статусы: отправлен → ответ → приглашение → оффер (или отказ; архив — закрыто без результата). "
        "Данные хранятся в `applications.json`, заметка пересобирается скриптом.",
        "",
        "## Сводка",
        "",
    ]
    lines.extend(f"- {status}: {counts.get(status, 0)}" for status in STATUSES)
    lines.append("")

    if records:
        lines.extend(
            [
                "## Таблица откликов",
                "",
                "| Дата | Статус | Что | Источник | Следующий шаг | Заметка |",
                "|---|---|---|---|---|---|",
            ]
        )
        for key, entry, due in records:
            url = entry.get("url") or key
            title = entry.get("title") or url
            status = entry.get("status", "")
            status_text = f"{status} ⏰" if due else status
            next_step = entry.get("next_step") or next_step_hint(
                entry, today, follow_up_days
            )
            lines.append(
                "| "
                + " | ".join(
                    [
                        md_cell(entry.get("added", "")),
                        md_cell(status_text),
                        f"**{md_cell(title)}** · [Открыть]({url})",
                        md_cell(entry.get("source", "")),
                        md_cell(next_step),
                        md_cell(entry.get("note", "")),
                    ]
                )
                + " |"
            )
        lines.append("")
    else:
        lines.extend(
            [
                "## Таблица откликов",
                "",
                "Откликов пока нет. Добавить первый:",
                "",
                "```powershell",
                'python search.py --applied URL --note "куда отправил"',
                "```",
                "",
            ]
        )

    if due_records:
        lines.extend(["## Пора напомнить о себе", ""])
        for key, entry, _ in due_records:
            url = entry.get("url") or key
            since = status_since(entry)
            days = (today - since).days if since else 0
            lines.append(
                f"- **{entry.get('title', url)}** — без ответа с "
                f"{since.isoformat() if since else '—'} ({days} дн.) · "
                f"[Открыть]({url}) — одно короткое сообщение, без повторных напоминаний."
            )
        lines.append("")

    lines.extend(
        [
            "## Как обновлять",
            "",
            "```powershell",
            'python search.py --applied URL --note "куда отправил"',
            'python search.py --status URL ответ --note "что ответили" --next-step "созвон"',
            "python search.py --funnel",
            "```",
            "",
            "Ссылку на вакансию или заказ можно взять из `Вакансии — дайджест.md`.",
        ]
    )
    return "\n".join(lines)


def write_funnel(
    path: Path, applications: dict, follow_up_days: int, generated_at: datetime
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        render_funnel(applications, follow_up_days, generated_at),
        encoding="utf-8",
    )


def print_funnel_summary(
    applications: dict, follow_up_days: int, generated_at: datetime
) -> None:
    today = generated_at.date()
    due = [
        (key, entry)
        for key, entry in applications.items()
        if isinstance(entry, dict) and is_follow_up_due(entry, today, follow_up_days)
    ]
    print(f"Воронка: откликов {len(applications)}; пора напомнить: {len(due)}")
    for key, entry in due:
        print(f"  ⏰ {entry.get('title', key)} — {entry.get('url', key)}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Собрать дайджест вакансий из RSS.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument(
        "--dry-run", action="store_true", help="только показать счётчики"
    )
    parser.add_argument(
        "--all", action="store_true", help="показать всё, а не только новое"
    )
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument(
        "--applied", metavar="URL", help="добавить отклик в воронку по ссылке"
    )
    actions.add_argument(
        "--status",
        nargs=2,
        metavar=("URL", "STATUS"),
        help="сменить статус отклика: отправлен, ответ, приглашение, оффер, отказ, архив",
    )
    actions.add_argument(
        "--funnel", action="store_true", help="только пересобрать воронку откликов"
    )
    parser.add_argument(
        "--title", help="название для --applied, если ссылки нет в кэше"
    )
    parser.add_argument("--source", help="источник для --applied")
    parser.add_argument("--note", default="", help="заметка к отклику")
    parser.add_argument(
        "--next-step", dest="next_step", default="", help="следующий шаг по отклику"
    )
    args = parser.parse_args()

    config = load_json(args.config)
    if not config:
        print(f"Не найден или пуст конфиг: {args.config}", file=sys.stderr)
        return 1

    output = resolve_path(config["output"]) if config.get("output") else None
    funnel_output = (
        resolve_path(config["funnel_output"])
        if config.get("funnel_output")
        else (
            output.parent / "Отклики — воронка.md" if output else BASE_DIR / "funnel.md"
        )
    )
    applications_path = BASE_DIR / config.get("applications", "applications.json")
    cache_path = BASE_DIR / config.get("items_cache", "items_cache.json")
    follow_up_days = int(config.get("follow_up_days", 7))
    now = datetime.now()

    if args.funnel:
        applications = load_applications(applications_path)
        write_funnel(funnel_output, applications, follow_up_days, now)
        print(f"Записано: {funnel_output}")
        print_funnel_summary(applications, follow_up_days, now)
        return 0

    if args.applied:
        if not normalize_url(args.applied):
            print("Нужна ссылка на вакансию или заказ.", file=sys.stderr)
            return 1
        applications = load_applications(applications_path)
        cache = load_json(cache_path)
        entry, created = mark_applied(
            applications,
            cache,
            args.applied,
            args.title or "",
            args.source or "",
            args.note,
        )
        save_json(applications_path, applications)
        write_funnel(funnel_output, applications, follow_up_days, now)
        action = "Добавлено" if created else "Уже в воронке"
        print(f"{action}: {entry['title']} — {entry['status']}")
        return 0

    if args.status:
        raw_url, raw_status = args.status
        applications = load_applications(applications_path)
        try:
            status = normalize_status(raw_status)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        entry = set_status(applications, raw_url, status, args.note, args.next_step)
        if entry is None:
            print(
                "Ссылка не найдена в воронке. Сначала добавьте её: "
                "python search.py --applied URL",
                file=sys.stderr,
            )
            return 1
        save_json(applications_path, applications)
        write_funnel(funnel_output, applications, follow_up_days, now)
        print(f"Статус обновлён: {entry['title']} — {entry['status']}")
        return 0

    seen_path = BASE_DIR / config.get("seen", "seen.json")
    seen = {} if args.all else load_json(seen_path)
    include_config = config.get("include", {})
    exclude = config.get("exclude", [])
    exclude_by_kind = dict(config.get("exclude_by_kind", {}) or {})
    if config.get("exclude_freelance"):
        exclude_by_kind["freelance"] = list(
            dict.fromkeys(
                exclude_by_kind.get("freelance", []) + config["exclude_freelance"]
            )
        )
    max_per_source = int(config.get("max_items_per_source", 15))
    services = config.get("services", [])
    service_words = service_keywords(services)

    all_items: list[Item] = []
    errors: list[str] = []

    for source in config.get("sources", []):
        name = source.get("name", "источник")
        try:
            items = parse_rss(
                name,
                source.get("parser", ""),
                source["url"],
                source.get("kind", ""),
            )
        except Exception as exc:  # noqa: BLE001 - источник может упасть целиком
            errors.append(f"{name}: {exc}")
            print(f"{name}: ошибка — {exc}", file=sys.stderr)
            continue

        relevant: list[Item] = []
        for item in items:
            include = (
                include_config.get(item.kind, [])
                if isinstance(include_config, dict)
                else include_config
            )
            item_exclude = exclude + exclude_by_kind.get(item.kind, [])
            if is_relevant(item, include, item_exclude, service_words):
                if item.kind == "freelance":
                    item.services, bonus = match_services(item, services)
                    item.budget_value = parse_budget(item.salary)
                    item.score = score_freelance(item, include, bonus)
                else:
                    item.score = score_item(item, include)
                relevant.append(item)
        relevant.sort(
            key=lambda item: (item.score, item.budget_value, item.published),
            reverse=True,
        )
        all_items.extend(relevant[:max_per_source])
        print(f"{name}: получено {len(items)}, после фильтра {len(relevant)}")

    unique: dict[str, Item] = {}
    for item in all_items:
        unique.setdefault(item.key, item)

    candidates = [item for item in unique.values() if item.key not in seen]
    candidates.sort(
        key=lambda item: (item.score, item.budget_value, item.published),
        reverse=True,
    )

    new_items: list[Item] = []
    displayed: set[str] = set()
    for item in candidates:
        if item.dedupe_key in displayed:
            continue
        displayed.add(item.dedupe_key)
        new_items.append(item)

    print(
        f"Всего уникальных: {len(unique)}; новых: {len(candidates)}; к показу: {len(new_items)}"
    )

    if args.dry_run:
        for item in new_items[:10]:
            extra = f" · {', '.join(item.services)}" if item.services else ""
            print(
                f"  - [{item.kind}] {item.title} [{item.source}] "
                f"{item.salary}{extra} {item.url}"
            )
        return 0

    if output is None:
        print("В конфиге не задан путь output.", file=sys.stderr)
        return 1

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        render_digest(
            new_items,
            len(unique),
            errors,
            now,
            funnel_note_name=funnel_output.stem,
        ),
        encoding="utf-8",
    )

    if not args.all:
        for item in candidates:
            seen[item.key] = now.date().isoformat()

        if len(seen) > 5000:
            seen = dict(list(seen.items())[-5000:])

        save_json(seen_path, seen)

    cache = load_json(cache_path)
    for item in all_items:
        cache[item.key] = {
            "url": item.url,
            "title": item.title,
            "source": item.source,
            "kind": item.kind,
            "company": item.company,
            "salary": item.salary,
            "location": item.location,
        }
    if len(cache) > 5000:
        cache = dict(list(cache.items())[-5000:])
    save_json(cache_path, cache)

    applications = load_applications(applications_path)
    if not applications_path.exists():
        save_json(applications_path, applications)
    write_funnel(funnel_output, applications, follow_up_days, now)
    print(f"Записано: {output}")
    print(f"Воронка: {funnel_output}")
    print_funnel_summary(applications, follow_up_days, now)
    return 0


if __name__ == "__main__":
    sys.exit(main())
