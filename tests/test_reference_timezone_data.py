from types import SimpleNamespace

import pytest

from app.common.reference_data import router


@pytest.fixture(autouse=True)
def clear_timezone_cache():
    router._get_timezone_items.cache_clear()
    yield
    router._get_timezone_items.cache_clear()


def test_timezone_reference_parses_country_codes_and_sorts_utc_first(monkeypatch):
    table = (
        "# comment\n"
        "IN\t+0000+0000\tAsia/Kolkata\n"
        "US\t+0000+0000\tAmerica/Los_Angeles\n"
        "US,CA\t+0000+0000\tAmerica/New_York\n"
        "malformed\ttoo-short\n"
    )
    tzdata = SimpleNamespace(
        joinpath=lambda _name: SimpleNamespace(
            read_text=lambda encoding: table if encoding == "utf-8" else ""
        )
    )
    monkeypatch.setattr(router.resources, "files", lambda _package: tzdata)
    monkeypatch.setattr(
        router,
        "available_timezones",
        lambda: {"UTC", "Asia/Kolkata", "America/Los_Angeles", "America/New_York"},
    )

    items = router.list_timezones()["items"]

    assert items[0] == {"value": "UTC", "label": "UTC", "country_codes": []}
    assert items[1]["value"] == "America/Los_Angeles"
    assert next(item for item in items if item["value"] == "Asia/Kolkata")[
        "country_codes"
    ] == ["IN"]
    assert next(item for item in items if item["value"] == "America/New_York")[
        "country_codes"
    ] == ["CA", "US"]


@pytest.mark.parametrize(
    "error",
    [ModuleNotFoundError(), FileNotFoundError(), OSError("tzdata unavailable")],
)
def test_timezone_reference_falls_back_when_tzdata_table_cannot_be_read(
    monkeypatch, error
):
    monkeypatch.setattr(
        router.resources,
        "files",
        lambda _package: (_ for _ in ()).throw(error),
    )
    monkeypatch.setattr(
        router,
        "available_timezones",
        lambda: {"UTC", "Asia/Kolkata"},
    )

    items = router._get_timezone_items()

    assert items[0]["value"] == "UTC"
    assert next(item for item in items if item["value"] == "Asia/Kolkata")[
        "country_codes"
    ] == []
