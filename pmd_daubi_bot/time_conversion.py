"""Small, local clock-time recognizer; deliberately does not parse dates."""

import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


DEFAULT_TIMEZONE = 'Europe/Moscow'
CITY_TIMEZONES = {
    'moscow': DEFAULT_TIMEZONE, 'москва': DEFAULT_TIMEZONE,
    'москве': DEFAULT_TIMEZONE, 'мск': DEFAULT_TIMEZONE,
    'paphos': 'Asia/Nicosia', 'пафос': 'Asia/Nicosia', 'пафосе': 'Asia/Nicosia',
    'barcelona': 'Europe/Madrid', 'барселона': 'Europe/Madrid',
    'барселоне': 'Europe/Madrid', 'madrid': 'Europe/Madrid',
    'мадрид': 'Europe/Madrid', 'мадриде': 'Europe/Madrid',
    'london': 'Europe/London', 'лондон': 'Europe/London', 'лондоне': 'Europe/London',
    'berlin': 'Europe/Berlin', 'берлин': 'Europe/Berlin', 'берлине': 'Europe/Berlin',
    'tbilisi': 'Asia/Tbilisi', 'тбилиси': 'Asia/Tbilisi',
    'yerevan': 'Asia/Yerevan', 'ереван': 'Asia/Yerevan', 'ереване': 'Asia/Yerevan',
}
_WORDS = dict(zip(
    'one two three four five six seven eight nine ten eleven twelve'.split(), range(1, 13)
))
_WORDS.update(zip(
    'один два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать'.split(), range(1, 13)
))
_HOUR = r'(?:[01]?\d|2[0-3])'
_CLOCK = _HOUR + r'(?:\s*[:\-–—]\s*|[ \t]+)[0-5]\d'


def _city_map(city_timezones):
    cities = dict(CITY_TIMEZONES)
    for city, zone in (city_timezones or {}).items():
        name = ' '.join(city.casefold().split())
        if zone is None:
            cities.pop(name, None)
        else:
            cities[name] = zone
    return cities


def resolve_timezone(value):
    """Accept a supported city alias or an IANA timezone name."""
    name = CITY_TIMEZONES.get(value.strip().casefold(), value.strip())
    try:
        return ZoneInfo(name).key
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError('Unknown city or timezone: ' + value) from exc


def find_times(text, city_timezones=None):
    """Return (original expression, hour, minute, optional city timezone)."""
    cities = _city_map(city_timezones)
    city_pattern = '(?:' + '|'.join(re.escape(c) for c in sorted(cities, key=len, reverse=True)) + ')'
    city_suffix = r'[ \t]+(?:(?:in|at|в|по)[ \t]+)?(?P<city>' + city_pattern + r')(?!\w)'
    pattern = re.compile(
        r'(?<![\w/.:\-])(?:(?P<clock>' + _CLOCK + r')(?:' + city_suffix + r')?'
        r'|(?P<hour>' + _HOUR + '|' + '|'.join(_WORDS) + r')'
        + city_suffix.replace('city>', 'hour_city>')
        + r'|(?P<russian_hour>' + _HOUR + r')[ \t]+час(?:ов|а)?\b)(?![\w/:\-]|\.\d)',
        re.IGNORECASE,
    )
    mentioned = {m[0].casefold() for m in re.finditer(r'(?<!\w)' + city_pattern + r'(?!\w)', text, re.IGNORECASE)}
    unique_zone = cities[next(iter(mentioned))] if len(mentioned) == 1 else None
    results = []
    for match in pattern.finditer(text):
        if match['clock']:
            hour, minute = map(int, re.split(r'\D+', match['clock']))
        else:
            raw_hour = (match['hour'] or match['russian_hour']).casefold()
            hour = _WORDS[raw_hour] if raw_hour in _WORDS else int(raw_hour)
            minute = 0
        city = match['city'] or match['hour_city']
        results.append((match[0], hour, minute, cities[city.casefold()] if city else unique_zone))
    if not results and unique_zone:
        bare_hours = list(re.finditer(
            r'(?<![\w/.:\-])(' + _HOUR + '|' + '|'.join(_WORDS) + r')(?![\w/:\-]|\.\d)',
            text, re.IGNORECASE,
        ))
        if len(bare_hours) == 1:
            raw_hour = bare_hours[0][0].casefold()
            hour = _WORDS[raw_hour] if raw_hour in _WORDS else int(raw_hour)
            results.append((bare_hours[0][0], hour, 0, unique_zone))
    return results


def build_time_reply(text, source_timezone=DEFAULT_TIMEZONE, target_timezones=None, now=None, city_timezones=None):
    """Convert clocks using current UTC offsets; display clocks only."""
    matches = find_times(text, city_timezones)
    if not matches:
        return None
    now = now or datetime.now(timezone.utc)
    targets = list(dict.fromkeys(target_timezones or [DEFAULT_TIMEZONE]))
    blocks = []
    for expression, hour, minute, city_zone in matches[:3]:
        expression = ' '.join(expression.split())
        source = city_zone or source_timezone or DEFAULT_TIMEZONE
        source_now = now.astimezone(ZoneInfo(source))
        clock = source_now.replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )
        lines = [f'«{expression}» — {source}: {hour:02d}:{minute:02d}']
        for target in targets:
            offset = now.astimezone(ZoneInfo(target)).utcoffset() - source_now.utcoffset()
            lines.append(f'{target}: {clock + offset:%H:%M}')
        blocks.append('\n'.join(lines))
    return '\n\n'.join(blocks)
