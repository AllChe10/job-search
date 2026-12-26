"""Unit tests for search.py."""

import json
import sys
from datetime import date, datetime

import pytest

import search


def make_item(**overrides):
    values = {
        "source": "hh: QA",
        "title": "QA-инженер",
        "url": "https://hh.ru/vacancy/1",
        "kind": "qa",
    }
    values.update(overrides)
    return search.Item(**values)


def make_config(tmp_path, **overrides):
    config = {
        "output": str(tmp_path / "digest.md"),
        "funnel_output": str(tmp_path / "funnel.md"),
        "seen": "seen.json",
        "applications": "applications.json",
        "items_cache": "items_cache.json",
        "follow_up_days": 7,
        "max_items_per_source": 10,
        "include": {"qa": ["qa"], "dev": ["python"], "freelance": ["парс"]},
        "services": [{"name": "Парсинг", "keywords": ["парс"]}],
        "exclude": ["senior"],
        "exclude_by_kind": {},
        "sources": [
            {
                "name": "hh: QA",
                "parser": "hh",
                "url": "https://example.test/rss",
            }
        ],
    }
    config.update(overrides)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    return path


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def read(self):
        return self.payload


def test_clean_unescapes_html_and_collapses_spaces():
    assert (
        search.clean("<p>Hello &amp; <b>world</b></p>\n  again")
        == "Hello & world again"
    )


def test_normalize_url_removes_query_fragment_and_spaces():
    assert (
        search.normalize_url(" https://hh.ru/vacancy/1?from=rss#top ")
        == "https://hh.ru/vacancy/1"
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-12-23T10:15:00Z", "2026-12-23"),
        ("Wed, 23 Dec 2026 10:15:00 +0300", "2026-12-23"),
        ("", ""),
        ("abc", "abc"),
    ],
)
def test_parse_date_supports_iso_and_rfc_formats(raw, expected):
    assert search.parse_date(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("от 3 000 до 5 000 ₽", 5000),
        ("1000 ₽", 1000),
        ("бюджет не указан", 0),
        ("", 0),
    ],
)
def test_parse_budget_returns_largest_number(raw, expected):
    assert search.parse_budget(raw) == expected


def test_parse_hh_extracts_company_location_and_salary():
    description = (
        "Вакансия компании: ООО Ромашка Создана: 23.12.2026 "
        "Регион: Казань Предполагаемый уровень месячного дохода: от 50 000 ₽"
    )

    assert search.parse_hh(description) == (
        "ООО Ромашка",
        "Казань",
        "от 50 000 ₽",
    )


def test_parse_hh_returns_empty_fields_when_text_does_not_match():
    assert search.parse_hh("") == ("", "", "")


def test_parse_habr_extracts_company_salary_remote_and_cleans_title():
    title = "Требуется QA-инженер (от 60 000 до 90 000 ₽)"
    description = "Компания «Ромашка». Можно удалённо. Доход от 60 000 до 90 000 ₽."

    assert search.parse_habr(title, description) == (
        "QA-инженер",
        "Ромашка",
        "удалённо",
        "от 60 000 до 90 000 ₽",
    )


def test_parse_habr_takes_salary_from_title_when_description_has_none():
    title = "Требуется «Тестировщик» (50 000 ₽)"
    description = "Компания «Бета»."

    assert search.parse_habr(title, description) == (
        "Тестировщик",
        "Бета",
        "",
        "50 000 ₽",
    )


def test_parse_fl_extracts_budget_from_title_and_remote():
    title = "Сделать парсер сайта (бюджет: 5 000 ₽)"
    description = "Нужно собрать данные. Удалённая работа."

    assert search.parse_fl(title, description) == (
        "Сделать парсер сайта",
        "FL.ru",
        "удалённо",
        "5 000 ₽",
    )


def test_parse_fl_takes_budget_from_description_when_title_has_none():
    title = "Нужен бот для Telegram"
    description = "Бюджет: 3000 руб. Удалённо."

    assert search.parse_fl(title, description) == (
        "Нужен бот для Telegram",
        "FL.ru",
        "удалённо",
        "3000 руб",
    )


def test_parse_rss_reads_items_and_applies_parser(monkeypatch):
    rss = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <item>
      <title>QA-инженер</title>
      <link>https://hh.ru/vacancy/1?from=rss</link>
      <description>&lt;p&gt;Вакансия компании: Ромашка Создана: 23.12.2026 Регион: Москва Предполагаемый уровень месячного дохода: 80 000 ₽&lt;/p&gt;</description>
      <pubDate>Wed, 23 Dec 2026 10:00:00 +0300</pubDate>
    </item>
    <item>
      <title></title>
      <link>https://hh.ru/vacancy/2</link>
    </item>
  </channel>
</rss>"""
    monkeypatch.setattr(search, "fetch", lambda url: rss.encode("utf-8"))

    items = search.parse_rss("hh: QA", "hh", "https://example.test/rss", "qa")

    assert len(items) == 1
    item = items[0]
    assert item.source == "hh: QA"
    assert item.title == "QA-инженер"
    assert item.url == "https://hh.ru/vacancy/1?from=rss"
    assert item.kind == "qa"
    assert item.company == "Ромашка"
    assert item.location == "Москва"
    assert item.salary == "80 000 ₽"
    assert item.published == "2026-12-23"
    assert item.summary.startswith("Вакансия компании: Ромашка")


def test_fetch_sends_user_agent_and_returns_bytes(monkeypatch):
    captured = {}

    def fake_urlopen(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return FakeResponse(b"<rss />")

    monkeypatch.setattr(search, "urlopen", fake_urlopen)

    assert search.fetch("https://example.test/rss") == b"<rss />"
    assert captured["timeout"] == search.TIMEOUT
    request = captured["request"]
    assert request.full_url == "https://example.test/rss"
    headers = {key.lower(): value for key, value in request.header_items()}
    assert "Mozilla" in headers["user-agent"]
    assert "application/rss+xml" in headers["accept"]


@pytest.mark.parametrize(
    ("text", "word", "expected"),
    [
        ("работа и тестирование", "тест", True),
        ("протест", "тест", False),
        ("бот", "бот", True),
        ("работа", "бот", False),
        ("QA-инженер", "qa", True),
    ],
)
def test_starts_word_matches_only_from_word_start(text, word, expected):
    assert search.starts_word(text, word) is expected


def test_service_keywords_deduplicates_words():
    services = [
        {"keywords": ["парс", "тест"]},
        {"keywords": ["тест", "бот"]},
    ]

    assert search.service_keywords(services) == ["парс", "тест", "бот"]


def test_match_services_rewards_title_hits_more_than_summary():
    services = [
        {"name": "Парсинг", "keywords": ["парс", "сбор данн"]},
        {"name": "Боты", "keywords": ["бот", "telegram"]},
        {"name": "Пустая услуга", "keywords": []},
    ]

    item = make_item(title="Нужен парсинг каталога")
    assert search.match_services(item, services) == (["Парсинг"], 4)

    item = make_item(title="Нужна автоматизация", summary="Настроить telegram бота")
    assert search.match_services(item, services) == (["Боты"], 1)

    item = make_item(title="Нужна автоматизация", summary="Нужен бот")
    assert search.match_services(item, services) == ([], 0)


def test_score_item_bonuses_remote_junior_and_penalizes_senior():
    assert (
        search.score_item(make_item(title="Junior QA", summary="удалённо"), ["qa"]) == 7
    )
    assert search.score_item(make_item(title="Senior QA"), ["qa"]) == -4
    assert search.score_item(make_item(title="Стажёр QA"), ["qa"]) == 4


def test_score_freelance_adds_remote_and_service_bonus():
    item = make_item(title="Парсер каталога", summary="удалённо")

    assert search.score_freelance(item, ["парс"], service_bonus=4) == 8


def test_is_relevant_uses_word_start_and_checks_exclude_first():
    assert search.is_relevant(make_item(title="Протест против"), ["тест"], []) is False
    assert (
        search.is_relevant(
            make_item(title="Инженер", summary="Ручное тестирование"), ["тест"], []
        )
        is True
    )
    assert search.is_relevant(make_item(title="QA-инженер"), ["qa"], ["senior"]) is True
    assert (
        search.is_relevant(
            make_item(title="QA-инженер", summary="Senior QA"), ["qa"], ["senior"]
        )
        is False
    )


def test_is_relevant_checks_kind_specific_fields():
    freelance = make_item(kind="freelance", title="Нужен бот", summary="python")
    assert search.is_relevant(freelance, ["python"], []) is False
    assert search.is_relevant(freelance, ["python"], [], service_words=("бот",)) is True

    dev = make_item(kind="dev", title="Инженер", summary="Python")
    assert search.is_relevant(dev, ["python"], []) is False
    assert (
        search.is_relevant(
            make_item(kind="dev", title="Python разработчик"), ["python"], []
        )
        is True
    )

    qa = make_item(kind="qa", title="Инженер", location="QA-отдел")
    assert search.is_relevant(qa, ["qa"], []) is True


def test_load_json_returns_empty_dict_on_missing_or_broken_file(tmp_path):
    assert search.load_json(tmp_path / "missing.json") == {}

    broken = tmp_path / "broken.json"
    broken.write_text("{not valid", encoding="utf-8")

    assert search.load_json(broken) == {}


def test_save_json_writes_utf8_with_trailing_newline(tmp_path):
    path = tmp_path / "data.json"
    data = {"ключ": "значение"}

    search.save_json(path, data)

    raw = path.read_text(encoding="utf-8")
    assert raw.endswith("\n")
    assert "значение" in raw
    assert search.load_json(path) == data


def test_resolve_path_keeps_absolute_and_resolves_relative(tmp_path, monkeypatch):
    monkeypatch.setattr(search, "BASE_DIR", tmp_path)

    assert search.resolve_path(str(tmp_path / "digest.md")) == tmp_path / "digest.md"
    assert search.resolve_path("digest.md") == tmp_path / "digest.md"


def test_excerpt_collapses_whitespace_and_shortens_long_text():
    assert search.excerpt("  a\n b  ") == "a b"

    result = search.excerpt("x" * 300, limit=20)

    assert len(result) == 20
    assert result.endswith("…")


def test_render_digest_groups_items_and_shows_errors():
    freelance = make_item(
        source="FL.ru: задачи",
        title="Парсер каталога",
        url="https://www.fl.ru/projects/1",
        kind="freelance",
        company="FL.ru",
        salary="5 000 ₽",
        published="2026-12-24",
        summary="Нужно собрать данные с сайта. " * 12,
        services=["Парсинг и сбор данных"],
    )
    hh = make_item(
        title="QA-инженер",
        url="https://hh.ru/vacancy/1",
        company="Ромашка",
        salary="60 000 ₽",
        location="Москва",
        published="2026-12-23",
    )
    habr = make_item(
        source="Хабр Карьера: QA",
        title="Тестировщик",
        url="https://career.habr.com/vacancies/2",
        company="Бета",
        location="удалённо",
        published="2026-12-22",
    )

    text = search.render_digest(
        [freelance, hh, habr],
        total_found=5,
        errors=["FL.ru: timeout"],
        generated_at=datetime(2026, 12, 26, 9, 15),
        funnel_note_name="Отклики — воронка",
    )

    assert "updated: 2026-12-26" in text
    assert "# Вакансии — дайджест" in text
    assert "Обновлено: 2026-12-26 09:15. Новых: 3. Проверено: 5." in text
    assert "## Ошибки источников\n\n- FL.ru: timeout" in text
    assert (
        "## Фриланс под услуги\n\n- **Парсер каталога** — 5 000 ₽ · 2026-12-24" in text
    )
    assert "  Подходит: Парсинг и сбор данных" in text
    assert f"  Коротко: {search.excerpt(freelance.summary)}" in text
    assert "  [Открыть](https://www.fl.ru/projects/1)" in text
    assert "## Работа: вакансии и стажировки" in text
    assert (
        "### hh: QA\n\n"
        "- **QA-инженер** — Ромашка · 60 000 ₽ · Москва · 2026-12-23" in text
    )
    assert (
        "### Хабр Карьера: QA\n\n"
        "- **Тестировщик** — Бета · удалённо · 2026-12-22" in text
    )
    assert text.count("[Открыть]") == 3
    assert "Повторы не показываются: они записаны в `seen.json`." in text
    assert "Воронка откликов: [[Отклики — воронка]]" in text


def test_render_digest_empty_state_mentions_seen_and_funnel():
    text = search.render_digest(
        [],
        total_found=4,
        errors=[],
        generated_at=datetime(2026, 12, 26, 9, 0),
    )

    assert "Новых: 0. Проверено: 4." in text
    assert "Новых вакансий и задач нет." in text
    assert "## Ошибки источников" not in text
    assert "Повторы не показываются: они записаны в `seen.json`." in text
    assert "Воронка откликов: [[Отклики — воронка]]" in text


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("sent", "отправлен"),
        ("Отправлено", "отправлен"),
        ("reply", "ответ"),
        ("invite", "приглашение"),
        ("offer", "оффер"),
        ("reject", "отказ"),
        ("archive", "архив"),
        ("закрыт", "архив"),
        ("Приглашение", "приглашение"),
    ],
)
def test_normalize_status_accepts_aliases(raw, expected):
    assert search.normalize_status(raw) == expected


def test_normalize_status_rejects_unknown_value():
    with pytest.raises(ValueError, match="Неизвестный статус"):
        search.normalize_status("жду")


def test_mark_applied_creates_entry_from_cache_and_updates_note():
    cache = {
        "https://hh.ru/vacancy/1": {
            "url": "https://hh.ru/vacancy/1",
            "title": "QA-инженер",
            "source": "hh.ru",
            "kind": "qa",
        }
    }
    applications = {}
    today = date.today().isoformat()

    entry, created = search.mark_applied(
        applications,
        cache,
        "https://hh.ru/vacancy/1?from=feed",
        note="отправил резюме",
    )

    assert created is True
    assert list(applications) == ["https://hh.ru/vacancy/1"]
    assert entry["url"] == "https://hh.ru/vacancy/1"
    assert entry["title"] == "QA-инженер"
    assert entry["source"] == "hh.ru"
    assert entry["kind"] == "qa"
    assert entry["status"] == "отправлен"
    assert entry["added"] == today
    assert entry["note"] == "отправил резюме"
    assert entry["history"] == [{"date": today, "status": "отправлен"}]

    entry, created = search.mark_applied(
        applications,
        cache,
        "https://hh.ru/vacancy/1?from=other",
        note="новый комментарий",
    )

    assert created is False
    assert len(applications) == 1
    assert entry["note"] == "новый комментарий"


def test_mark_applied_without_cache_uses_normalized_url_as_title():
    applications = {}

    entry, created = search.mark_applied(
        applications,
        {},
        "https://hh.ru/vacancy/2?from=feed",
    )

    assert created is True
    assert entry["url"] == "https://hh.ru/vacancy/2"
    assert entry["title"] == "https://hh.ru/vacancy/2"
    assert entry["source"] == ""


def test_set_status_updates_fields_and_history():
    applications = {
        "https://hh.ru/vacancy/1": {
            "url": "https://hh.ru/vacancy/1",
            "title": "QA-инженер",
            "status": "отправлен",
            "updated": "2026-12-10T09:00:00",
            "note": "",
            "next_step": "",
            "history": [{"date": "2026-12-10", "status": "отправлен"}],
        }
    }

    entry = search.set_status(
        applications,
        "https://hh.ru/vacancy/1?query=1",
        "приглашение",
        note="позвали на созвон",
        next_step="созвон",
    )

    assert entry["status"] == "приглашение"
    assert entry["note"] == "позвали на созвон"
    assert entry["next_step"] == "созвон"
    assert entry["history"][-1] == {
        "date": date.today().isoformat(),
        "status": "приглашение",
    }
    assert search.set_status({}, "https://hh.ru/vacancy/1", "ответ") is None


def test_status_since_uses_last_record_with_current_status():
    entry = {
        "status": "отправлен",
        "updated": "2026-12-15T10:00:00",
        "history": [
            {"date": "2026-12-01", "status": "отправлен"},
            {"date": "2026-12-05", "status": "ответ"},
            {"date": "2026-12-10", "status": "отправлен"},
        ],
    }

    assert search.status_since(entry) == date(2026, 12, 10)

    entry_without_history = {
        "status": "отправлен",
        "added": "2026-12-02",
        "updated": "2026-12-03T10:00:00",
    }
    assert search.status_since(entry_without_history) == date(2026, 12, 3)


def test_is_follow_up_due_only_for_unreminded_sent_after_threshold():
    entry = {
        "status": "отправлен",
        "history": [{"date": "2026-12-10", "status": "отправлен"}],
    }

    assert search.is_follow_up_due(entry, date(2026, 12, 17), 7) is True
    assert search.is_follow_up_due(entry, date(2026, 12, 16), 7) is False
    assert (
        search.is_follow_up_due(
            {**entry, "reminded": "2026-12-17"}, date(2026, 12, 25), 7
        )
        is False
    )
    assert (
        search.is_follow_up_due({**entry, "status": "ответ"}, date(2026, 12, 25), 7)
        is False
    )


def test_next_step_hint_for_sent_applications():
    entry = {"status": "отправлен", "updated": "2026-12-15T09:00:00"}

    assert (
        search.next_step_hint(entry, date(2026, 12, 17), 7)
        == "ждать ответ; если тишина 7 дн. — коротко напомнить"
    )
    assert (
        search.next_step_hint(entry, date(2026, 12, 25), 7)
        == "пора напомнить о себе: 10 дн. без ответа"
    )
    assert (
        search.next_step_hint(
            {**entry, "reminded": "2026-12-25"}, date(2026, 12, 26), 7
        )
        == "напоминание отправлено; ждать ответ"
    )


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("ответ", "уточнить детали и договориться о следующем шаге"),
        ("приглашение", "подготовиться к интервью или тестовому"),
        ("отказ", "записать причину, если она названа"),
        ("оффер", "оценить условия и ответить"),
        ("архив", "закрыто; вернуться, если появится ответ"),
        ("неизвестный", "—"),
    ],
)
def test_next_step_hint_for_other_statuses(status, expected):
    entry = {"status": status, "updated": "2026-12-15T09:00:00"}

    assert search.next_step_hint(entry, date(2026, 12, 20), 7) == expected


def test_md_cell_escapes_pipes_and_handles_empty_values():
    assert search.md_cell(" a | b\n c ") == "a \\| b c"
    assert search.md_cell("") == "—"
    assert search.md_cell(None) == "—"


def test_render_funnel_builds_summary_table_and_reminders():
    applications = {
        "https://hh.ru/vacancy/1": {
            "url": "https://hh.ru/vacancy/1",
            "title": "QA инженер",
            "source": "hh.ru",
            "status": "отправлен",
            "added": "2026-12-10",
            "updated": "2026-12-10T09:00:00",
            "note": "куда отправил",
            "next_step": "",
            "history": [{"date": "2026-12-10", "status": "отправлен"}],
        },
        "https://hh.ru/vacancy/2": {
            "url": "https://hh.ru/vacancy/2",
            "title": "Python-тестировщик",
            "source": "hh.ru",
            "status": "приглашение",
            "added": "2026-12-18",
            "updated": "2026-12-19T10:00:00",
            "note": "созвон",
            "next_step": "подготовиться к созвону",
            "history": [{"date": "2026-12-19", "status": "приглашение"}],
        },
        "https://hh.ru/vacancy/3": {
            "url": "https://hh.ru/vacancy/3",
            "title": "Стажёр QA",
            "source": "Хабр Карьера",
            "status": "отказ",
            "added": "2026-12-05",
            "updated": "2026-12-06T11:00:00",
            "note": "",
            "next_step": "",
            "history": [{"date": "2026-12-06", "status": "отказ"}],
        },
    }

    text = search.render_funnel(applications, 7, datetime(2026, 12, 20, 9, 0))

    assert "updated: 2026-12-20" in text
    assert "# Отклики — воронка" in text
    assert "Обновлено: 2026-12-20 09:00. Всего откликов: 3. Пора напомнить: 1." in text
    assert "- отправлен: 1" in text
    assert "- ответ: 0" in text
    assert "- приглашение: 1" in text
    assert "- оффер: 0" in text
    assert "- отказ: 1" in text
    assert "- архив: 0" in text
    assert "| Дата | Статус | Что | Источник | Следующий шаг | Заметка |" in text
    assert (
        "| 2026-12-10 | отправлен ⏰ | **QA инженер** · "
        "[Открыть](https://hh.ru/vacancy/1) | hh.ru | "
        "пора напомнить о себе: 10 дн. без ответа | куда отправил |"
    ) in text
    assert (
        "| 2026-12-18 | приглашение | **Python-тестировщик** · "
        "[Открыть](https://hh.ru/vacancy/2) | hh.ru | "
        "подготовиться к созвону | созвон |"
    ) in text
    assert (
        "| 2026-12-05 | отказ | **Стажёр QA** · "
        "[Открыть](https://hh.ru/vacancy/3) | Хабр Карьера | "
        "записать причину, если она названа | — |"
    ) in text

    table_and_reminders = text.split("## Пора напомнить о себе")
    assert len(table_and_reminders) == 2
    reminders = table_and_reminders[1]
    assert (
        "- **QA инженер** — без ответа с 2026-12-10 (10 дн.) · "
        "[Открыть](https://hh.ru/vacancy/1) — одно короткое сообщение, "
        "без повторных напоминаний."
    ) in reminders
    assert "Python-тестировщик" not in reminders
    assert "## Как обновлять" in text

    assert text.index("QA инженер") < text.index("Python-тестировщик")
    assert text.index("Python-тестировщик") < text.index("Стажёр QA")


def test_render_funnel_without_applications_shows_command_hint():
    text = search.render_funnel({}, 7, datetime(2026, 12, 20, 9, 0))

    assert "Всего откликов: 0. Пора напомнить: 0." in text
    assert "Откликов пока нет." in text
    assert 'python search.py --applied URL --note "куда отправил"' in text
    assert "## Пора напомнить о себе" not in text
    assert "- отправлен: 0" in text


def test_main_writes_digest_and_updates_state(tmp_path, monkeypatch, capsys):
    config_path = make_config(tmp_path)
    monkeypatch.setattr(search, "BASE_DIR", tmp_path)
    first = make_item(
        title="QA инженер",
        url="https://hh.ru/vacancy/1?from=rss",
        company="Ромашка",
        salary="60 000 ₽",
        location="Москва",
        published="2026-12-23",
    )
    duplicate = make_item(
        title="QA инженер",
        url="https://hh.ru/vacancy/2",
        company="Ромашка",
        location="Москва",
        published="2026-12-23",
    )
    irrelevant = make_item(title="Senior QA", url="https://hh.ru/vacancy/3")
    items = [first, duplicate, irrelevant]
    monkeypatch.setattr(search, "parse_rss", lambda name, parser, url, kind="": items)
    monkeypatch.setattr(sys, "argv", ["search.py", "--config", str(config_path)])

    assert search.main() == 0

    out = capsys.readouterr().out
    assert "hh: QA: получено 3, после фильтра 2" in out
    assert "Всего уникальных: 2; новых: 2; к показу: 1" in out

    digest = (tmp_path / "digest.md").read_text(encoding="utf-8")
    assert "Новых: 1. Проверено: 2." in digest
    assert "**QA инженер** — Ромашка · 60 000 ₽ · Москва · 2026-12-23" in digest
    assert "[Открыть](https://hh.ru/vacancy/1?from=rss)" in digest
    assert "vacancy/2" not in digest
    assert "Senior QA" not in digest

    seen = search.load_json(tmp_path / "seen.json")
    assert set(seen) == {
        "https://hh.ru/vacancy/1",
        "https://hh.ru/vacancy/2",
    }
    cache = search.load_json(tmp_path / "items_cache.json")
    assert cache["https://hh.ru/vacancy/1"]["title"] == "QA инженер"
    assert cache["https://hh.ru/vacancy/1"]["salary"] == "60 000 ₽"
    assert cache["https://hh.ru/vacancy/1"]["url"] == "https://hh.ru/vacancy/1?from=rss"
    assert cache["https://hh.ru/vacancy/2"]["url"] == "https://hh.ru/vacancy/2"
    assert search.load_json(tmp_path / "applications.json") == {}
    funnel = (tmp_path / "funnel.md").read_text(encoding="utf-8")
    assert "Откликов пока нет." in funnel

    monkeypatch.setattr(sys, "argv", ["search.py", "--config", str(config_path)])
    assert search.main() == 0
    digest_again = (tmp_path / "digest.md").read_text(encoding="utf-8")
    assert "Новых вакансий и задач нет." in digest_again


def test_main_all_ignores_seen_and_keeps_seen_file(tmp_path, monkeypatch):
    config_path = make_config(tmp_path)
    monkeypatch.setattr(search, "BASE_DIR", tmp_path)
    seen_path = tmp_path / "seen.json"
    search.save_json(seen_path, {"https://hh.ru/vacancy/1": "2026-12-01"})
    items = [make_item(title="QA инженер", url="https://hh.ru/vacancy/1?from=rss")]
    monkeypatch.setattr(search, "parse_rss", lambda name, parser, url, kind="": items)
    monkeypatch.setattr(
        sys,
        "argv",
        ["search.py", "--config", str(config_path), "--all"],
    )

    assert search.main() == 0

    digest = (tmp_path / "digest.md").read_text(encoding="utf-8")
    assert "**QA инженер**" in digest
    assert search.load_json(seen_path) == {"https://hh.ru/vacancy/1": "2026-12-01"}


def test_main_dry_run_prints_new_items_without_writing(tmp_path, monkeypatch, capsys):
    config_path = make_config(tmp_path)
    monkeypatch.setattr(search, "BASE_DIR", tmp_path)
    items = [
        make_item(
            title="QA инженер",
            url="https://hh.ru/vacancy/1",
            salary="60 000 ₽",
        )
    ]
    monkeypatch.setattr(search, "parse_rss", lambda name, parser, url, kind="": items)
    monkeypatch.setattr(
        sys,
        "argv",
        ["search.py", "--config", str(config_path), "--dry-run"],
    )

    assert search.main() == 0

    out = capsys.readouterr().out
    assert "Всего уникальных: 1; новых: 1; к показу: 1" in out
    assert "  - [qa] QA инженер [hh: QA] 60 000 ₽ https://hh.ru/vacancy/1" in out
    for filename in (
        "digest.md",
        "funnel.md",
        "seen.json",
        "applications.json",
        "items_cache.json",
    ):
        assert not (tmp_path / filename).exists()


def test_main_records_source_errors_and_continues(tmp_path, monkeypatch, capsys):
    config_path = make_config(
        tmp_path,
        sources=[
            {"name": "Плохой источник", "parser": "hh", "url": "https://bad.test/rss"},
            {"name": "hh: QA", "parser": "hh", "url": "https://good.test/rss"},
        ],
    )
    monkeypatch.setattr(search, "BASE_DIR", tmp_path)

    def fake_parse_rss(name, parser, url, kind=""):
        if name == "Плохой источник":
            raise RuntimeError("timeout")
        return [make_item(title="QA инженер", url="https://hh.ru/vacancy/1")]

    monkeypatch.setattr(search, "parse_rss", fake_parse_rss)
    monkeypatch.setattr(sys, "argv", ["search.py", "--config", str(config_path)])

    assert search.main() == 0

    captured = capsys.readouterr()
    assert "Плохой источник: ошибка — timeout" in captured.err
    digest = (tmp_path / "digest.md").read_text(encoding="utf-8")
    assert "## Ошибки источников\n\n- Плохой источник: timeout" in digest
    assert "**QA инженер**" in digest


def test_main_funnel_commands_update_applications(tmp_path, monkeypatch, capsys):
    config_path = make_config(tmp_path, sources=[])
    monkeypatch.setattr(search, "BASE_DIR", tmp_path)

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "search.py",
            "--config",
            str(config_path),
            "--applied",
            "https://hh.ru/vacancy/1?from=hh",
            "--title",
            "QA инженер",
            "--source",
            "hh.ru",
            "--note",
            "отправил резюме",
        ],
    )
    assert search.main() == 0
    assert "Добавлено: QA инженер — отправлен" in capsys.readouterr().out
    applications = search.load_json(tmp_path / "applications.json")
    entry = applications["https://hh.ru/vacancy/1"]
    assert entry["url"] == "https://hh.ru/vacancy/1"
    assert entry["title"] == "QA инженер"
    assert entry["source"] == "hh.ru"
    assert entry["status"] == "отправлен"
    assert entry["note"] == "отправил резюме"

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "search.py",
            "--config",
            str(config_path),
            "--status",
            "https://hh.ru/vacancy/1",
            "приглашение",
            "--next-step",
            "созвон",
        ],
    )
    assert search.main() == 0
    assert "Статус обновлён: QA инженер — приглашение" in capsys.readouterr().out
    applications = search.load_json(tmp_path / "applications.json")
    entry = applications["https://hh.ru/vacancy/1"]
    assert entry["status"] == "приглашение"
    assert entry["next_step"] == "созвон"
    assert [record["status"] for record in entry["history"]] == [
        "отправлен",
        "приглашение",
    ]
    funnel = (tmp_path / "funnel.md").read_text(encoding="utf-8")
    assert "**QA инженер**" in funnel
    assert "приглашение" in funnel
    assert "созвон" in funnel

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "search.py",
            "--config",
            str(config_path),
            "--status",
            "https://hh.ru/vacancy/unknown",
            "ответ",
        ],
    )
    assert search.main() == 1
    assert "Ссылка не найдена в воронке" in capsys.readouterr().err

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "search.py",
            "--config",
            str(config_path),
            "--status",
            "https://hh.ru/vacancy/1",
            "жду",
        ],
    )
    assert search.main() == 1
    assert "Неизвестный статус" in capsys.readouterr().err


def test_main_returns_error_for_missing_config(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(search, "BASE_DIR", tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        ["search.py", "--config", str(tmp_path / "missing.json")],
    )

    assert search.main() == 1
    assert "Не найден или пуст конфиг" in capsys.readouterr().err


def test_main_returns_error_when_output_is_not_configured(
    tmp_path, monkeypatch, capsys
):
    config_path = make_config(tmp_path, sources=[])
    config = json.loads(config_path.read_text(encoding="utf-8"))
    del config["output"]
    config_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(search, "BASE_DIR", tmp_path)
    monkeypatch.setattr(sys, "argv", ["search.py", "--config", str(config_path)])

    assert search.main() == 1
    assert "В конфиге не задан путь output" in capsys.readouterr().err
