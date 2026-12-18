
from functools import lru_cache
from importlib import resources
from zoneinfo import available_timezones

import phonenumbers
import pycountry
from fastapi import APIRouter, HTTPException, Query
from phonenumbers.phonenumberutil import country_code_for_region

router = APIRouter(
    prefix="/api/common",
    tags=["Common Reference Data"],
)


# ---------------------------------------------------------
# COUNTRIES
# ---------------------------------------------------------

@lru_cache(maxsize=1)
def _get_country_items() -> tuple[dict, ...]:
    """
    Build and cache country options.
    Country value remains the official country name for
    compatibility with existing Client country fields.
    `code` is ISO alpha-2; `dial_code` is the telephone calling code.
    """

    countries = []

    for country in pycountry.countries:
        country_name = country.name
        display_name = getattr(
            country,
            "common_name",
            country_name,
        )

        # ISO alpha-2 (for example, IN) and telephone calling code
        # (for example, +91) are different values. Keep the existing
        # fields unchanged and append dial_code for phone-number forms.
        calling_code = phonenumbers.country_code_for_region(
            country.alpha_2
        )
        dial_code = f"+{calling_code}" if calling_code else None

        countries.append({
            "value": country_name,
            "label": display_name,
            "code": country.alpha_2,
            "dial_code": dial_code,
        })

    countries.sort(
        key=lambda item: item["label"].casefold()
    )

    return tuple(countries)


@router.get(
    "/countries",
    summary="List all supported countries",
)
def list_countries():
    """
    Returns supported countries with names, ISO alpha-2 codes,
    and international telephone calling codes.
    """

    return {
        "items": [
            dict(country)
            for country in _get_country_items()
        ]
    }


@router.get('/postal-rules/{country_code}', summary='Country-specific postal-code rules')
def get_postal_rules(country_code: str):
    from app.common.postal_codes import postal_rules
    return postal_rules(country_code)


# ---------------------------------------------------------
# TIMEZONES
# ---------------------------------------------------------
@lru_cache(maxsize=1)
def _get_timezone_items() -> tuple[dict, ...]:

    timezones = set(available_timezones())
    timezones.add("UTC")

    # Build timezone -> country ISO code mapping from the IANA tzdata table.
    timezone_country_map: dict[str, list[str]] = {}
    try:
        tzdata_zoneinfo = resources.files("tzdata.zoneinfo")
        table = tzdata_zoneinfo.joinpath("zone.tab").read_text(
            encoding="utf-8"
        )
    except (ModuleNotFoundError, FileNotFoundError, OSError):
        table = ""

    for line in table.splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        country_codes = parts[0].split(",")
        timezone_name = parts[2]
        timezone_country_map.setdefault(timezone_name, []).extend(country_codes)

    timezone_country_map.setdefault("UTC", [])

    sorted_timezones = sorted(
        timezones,
        key=lambda timezone: (
            timezone != "UTC",
            timezone.casefold(),
        ),
    )

    return tuple(
        {
            "value": timezone,
            "label": timezone,
            "country_codes": sorted(
                timezone_country_map.get(timezone, [])
            ),
        }
        for timezone in sorted_timezones
    )
@router.get(
    "/timezones",
    summary="List all supported IANA timezones",
)
def list_timezones():
    """
    Returns supported IANA timezone identifiers.
    """
    return {
        "items": [
            dict(timezone)
            for timezone in _get_timezone_items()
        ]
    }


# ---------------------------------------------------------
# STATES / PROVINCES
# ---------------------------------------------------------

@lru_cache(maxsize=300)
def _get_state_items(country_code: str) -> tuple[dict, ...]:
    """
    Get states, provinces and other ISO subdivisions
    belonging to a country.
    """
    subdivisions = [
        subdivision
        for subdivision in pycountry.subdivisions
        if subdivision.country_code == country_code
    ]

    subdivisions.sort(
        key=lambda item: item.name.casefold()
    )

    return tuple(
        {
            "value": subdivision.name,
            "label": subdivision.name,
            "code": subdivision.code,
            "type": getattr(subdivision, "type", None),
        }
        for subdivision in subdivisions
    )


@router.get(
    "/states",
    summary="List states and provinces by country",
)
def list_states(
    country_code: str = Query(
        ...,
        min_length=2,
        max_length=2,
        description="ISO 3166-1 alpha-2 country code, e.g. IN",
    ),
):
    """
    Returns ISO 3166-2 subdivisions for the selected country.
    """

    normalized_code = country_code.strip().upper()

    if not normalized_code.isalpha():
        raise HTTPException(
            status_code=400,
            detail="Country code must contain two alphabetic characters",
        )

    country = pycountry.countries.get(
        alpha_2=normalized_code
    )

    if country is None:
        raise HTTPException(
            status_code=404,
            detail=f"Country code '{normalized_code}' not found",
        )

    states = _get_state_items(normalized_code)

    return {
        "country_code": normalized_code,
        "country": country.name,
        "total": len(states),
        "items": [
            dict(state)
            for state in states
        ],
    }