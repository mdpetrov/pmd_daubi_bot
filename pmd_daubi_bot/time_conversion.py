"""Small, local clock-time recognizer; deliberately does not parse dates."""

import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pmd_daubi_bot.city_lookup import message_city_timezones


DEFAULT_TIMEZONE = 'Europe/Moscow'
_WORDS = dict(zip(
    'zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty'.split(),
    range(21),
))
_WORDS.update(zip(
    'ноль один два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать тринадцать четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать двадцать'.split(),
    range(21),
))
for value, english, russian in [(21, 'one', 'один'), (22, 'two', 'два'), (23, 'three', 'три')]:
    _WORDS['twenty ' + english] = value
    _WORDS['двадцать ' + russian] = value
_WORD_PATTERN = '|'.join(re.escape(word).replace(r'\ ', r'[ \t]+')
                         for word in sorted(_WORDS, key=len, reverse=True))
_HOUR = r'(?:[01]?\d|2[0-3])'
_CLOCK = _HOUR + r'(?:\s*[:\-–—]\s*|[ \t]+)[0-5]\d'


def _city_map(city_timezones):
    cities = {}
    for city, zone in (city_timezones or {}).items():
        name = ' '.join(city.casefold().split())
        if zone is None:
            cities.pop(name, None)
        else:
            cities[name] = zone
    return cities


def resolve_timezone(value):
    """Validate an IANA timezone name (settings derive this from the city record)."""
    name = value.strip()
    try:
        return ZoneInfo(name).key
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError('Unknown city or timezone: ' + value) from exc


def find_times(text, city_timezones=None):
    """Return (original expression, hour, minute, optional city timezone)."""
    if not re.search(r'\d|(?<!\w)(?:' + _WORD_PATTERN + r')(?!\w)', text, re.IGNORECASE):
        return []
    cities = message_city_timezones(text, city_timezones, _WORDS)
    cities.update(_city_map(city_timezones))
    for name, zone in (city_timezones or {}).items():
        if zone is None:
            cities.pop(' '.join(name.casefold().split()), None)
    city_pattern = ('(?:' + '|'.join(re.escape(c) for c in sorted(cities, key=len, reverse=True)) + ')'
                    if cities else r'(?!)')
    city_suffix = r'[ \t]+(?:(?:in|at|в|по)[ \t]+)?(?P<city>' + city_pattern + r')(?!\w)'
    pattern = re.compile(
        r'(?<![\w/.:\-])(?:(?P<clock>' + _CLOCK + r')(?:' + city_suffix + r')?'
        r'|(?P<hour>' + _HOUR + '|' + _WORD_PATTERN + r')'
        + city_suffix.replace('city>', 'hour_city>')
        + r'|(?P<russian_hour>' + _HOUR + r')[ \t]+час(?:ов|а)?\b)(?![\w/:\-]|\.\d)',
        re.IGNORECASE,
    )
    mentioned = {cities[m[0].casefold()] for m in re.finditer(r'(?<!\w)' + city_pattern + r'(?!\w)', text, re.IGNORECASE)}
    unique_zone = next(iter(mentioned)) if len(mentioned) == 1 else None
    results = []
    for match in pattern.finditer(text):
        if match['clock']:
            hour, minute = map(int, re.split(r'\D+', match['clock']))
        else:
            raw_hour = ' '.join((match['hour'] or match['russian_hour']).casefold().split())
            hour = _WORDS[raw_hour] if raw_hour in _WORDS else int(raw_hour)
            minute = 0
        city = match['city'] or match['hour_city']
        results.append((match[0], hour, minute, cities[city.casefold()] if city else unique_zone))
    if not results and unique_zone:
        bare_hours = list(re.finditer(
            r'(?<![\w/.:\-])(' + _HOUR + '|' + _WORD_PATTERN + r')(?![\w/:\-]|\.\d)',
            text, re.IGNORECASE,
        ))
        if len(bare_hours) == 1:
            raw_hour = ' '.join(bare_hours[0][0].casefold().split())
            hour = _WORDS[raw_hour] if raw_hour in _WORDS else int(raw_hour)
            results.append((bare_hours[0][0], hour, 0, unique_zone))
    return results


def build_time_reply(text, source_timezone=DEFAULT_TIMEZONE, target_timezones=None, now=None, city_timezones=None):
    """Return None for no time, empty text for no destinations, or conversions."""
    matches = find_times(text, city_timezones)
    if not matches:
        return None
    now = now or datetime.now(timezone.utc)
    targets = list(dict.fromkeys(target_timezones or [DEFAULT_TIMEZONE]))
    blocks = []
    for expression, hour, minute, city_zone in matches[:3]:
        expression = ' '.join(expression.split())
        source = city_zone or source_timezone or DEFAULT_TIMEZONE
        eligible = [target for target in targets if target not in {source, source_timezone or DEFAULT_TIMEZONE}]
        if not eligible:
            continue
        source_now = now.astimezone(ZoneInfo(source))
        clock = source_now.replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )
        lines = [f'«{expression}»']
        for target in eligible:
            offset = now.astimezone(ZoneInfo(target)).utcoffset() - source_now.utcoffset()
            lines.append(f'{target}: {clock + offset:%H:%M}')
        blocks.append('\n'.join(lines))
    return '\n\n'.join(blocks)
