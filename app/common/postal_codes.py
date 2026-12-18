"""International postal rules supplied by google-i18n-address (no custom country table)."""
import re
import pycountry
from fastapi import HTTPException
from i18naddress import get_validation_rules


def _country_code(country: str) -> str:
    value = (country or '').strip()
    if not value:
        raise HTTPException(status_code=422, detail='Country is required for postal validation')
    if len(value) == 2:
        result = pycountry.countries.get(alpha_2=value.upper())
    else:
        try:
            result = pycountry.countries.lookup(value)
        except LookupError:
            result = None
    if result is None:
        raise HTTPException(status_code=422, detail='Unsupported country')
    return result.alpha_2


def postal_rules(country: str) -> dict:
    code = _country_code(country)
    try:
        rules = get_validation_rules({'country_code': code})
    except Exception as exc:
        raise HTTPException(status_code=503, detail='Postal validation rules unavailable') from exc
    allowed = 'postal_code' in rules.allowed_fields
    required = 'postal_code' in rules.required_fields
    # Expose the primary country-wide matcher, not subdivision-specific restrictions.
    matchers = rules.postal_code_matchers or []
    pattern = matchers[0].pattern if allowed and matchers else None
    examples = rules.postal_code_examples or []
    return {
        'country_code': code,
        'usage': 'not_used' if not allowed else ('required' if required else 'optional'),
        'pattern': pattern,
        'example': examples[0] if examples else None,
        'label': 'ZIP code' if rules.postal_code_type == 'zip' else 'Postal code',
    }


def validate_postal_code(country: str | None, postal_code: str | None) -> str | None:
    value = (postal_code or '').strip() or None
    if not country:
        if value:
            raise HTTPException(status_code=422, detail='Country is required when postal code is supplied')
        return None
    rules = postal_rules(country)
    if rules['usage'] == 'not_used':
        if value:
            raise HTTPException(status_code=422, detail='Postal code is not used for the selected country')
        return None
    if value is None:
        if rules['usage'] == 'required':
            raise HTTPException(status_code=422, detail='Postal code is required for the selected country')
        return None
    if len(value) > 20:
        raise HTTPException(status_code=422, detail='Postal code exceeds 20 characters')
    if rules['pattern'] and not re.fullmatch(rules['pattern'], value, flags=re.IGNORECASE):
        raise HTTPException(status_code=422, detail='Invalid postal code format for the selected country')
    return value
