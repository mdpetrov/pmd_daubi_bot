"""Offline city selection from GeoNames, loaded only when first needed."""

from functools import lru_cache
import re

DEFAULT_TIMEZONE = 'Europe/Moscow'


def _normalize(value):
    return ' '.join(value.casefold().split())


@lru_cache(maxsize=1)
def _geonames():
    import geonamescache
    return geonamescache.GeonamesCache()


@lru_cache(maxsize=1)
def _catalog():
    return _geonames().get_cities()


@lru_cache(maxsize=1)
def _countries():
    return _geonames().get_countries()


def city_label(city):
    country = _countries().get(city['countrycode'], {}).get('name', city['countrycode'])
    return f"{city['name']} — {country} ({city.get('admin1code', '')})"


def get_city(city_id):
    return _catalog().get(str(city_id))


def city_aliases(city):
    return {_normalize(name) for name in [city['name'], *city.get('alternatenames', [])]
            if name and len(name) <= 80}


@lru_cache(maxsize=1)
def _exact_alias_index():
    """Use the same exact aliases and population order as the settings search."""
    index = {}
    for city in sorted(_catalog().values(), key=lambda city: (-city.get('population', 0), city['name'])):
        for alias in city_aliases(city):
            if len(alias) >= 2:
                index.setdefault(alias, city)
    return index


def message_city_timezones(text, selected=None, ignored_words=()):
    """Find basic exact city names, without scanning the catalog per word."""
    selected = {_normalize(name): zone for name, zone in (selected or {}).items()}
    ignored = {'at', 'in', 'on', 'to', 'a', 'an', 'the', 'в', 'во', 'по', 'на',
               'we', 'you', 'i', 'they', 'he', 'she', 'it', 'our', 'my', 'time',
               'мы', 'вы', 'я', 'ты', 'они', 'он', 'она', 'время',
               'час', 'часа', 'часов', *ignored_words}
    tokens = list(re.finditer(r"[^\W\d_]+(?:[-’'][^\W\d_]+)*", text))
    found = {}
    position = 0
    while position < len(tokens):
        for length in range(min(4, len(tokens) - position), 0, -1):
            span = tokens[position:position + length]
            if any(not text[a.end():b.start()].isspace() for a, b in zip(span, span[1:])):
                continue
            name = _normalize(text[span[0].start():span[-1].end()])
            if len(name) < 2 or (name not in selected and any(token[0].casefold() in ignored for token in span)):
                continue
            if name in selected:
                zone = selected[name]
                if zone is None:
                    position += length
                    break
            else:
                city = _exact_alias_index().get(name)
                zone = city['timezone'] if city else None
            if zone:
                found[name] = zone
                position += length
                break
        else:
            position += 1
    return found


@lru_cache(maxsize=128)
def _matches(query):
    exact, prefixes = [], []
    for city in _catalog().values():
        names = city_aliases(city)
        if query in names:
            exact.append(city)
        elif any(name.startswith(query) for name in names):
            prefixes.append(city)
    return sorted(exact or prefixes, key=lambda city: (-city.get('population', 0), city['name']))


def search_cities(query, limit=8):
    parts = [_normalize(part) for part in query.split(',')]
    name = parts[0]
    if not 2 <= len(name) <= 80:
        return []
    cities = _matches(name)
    if len(parts) > 1:
        cities = [city for city in cities if city['countrycode'].casefold() == parts[1]]
    if len(parts) > 2:
        cities = [city for city in cities if str(city.get('admin1code', '')).casefold() == parts[2]]
    return cities[:limit]


def user_city(params):
    """Resolve selected IDs, or migrate an unambiguous exact legacy city name."""
    if params.get('city_id'):
        return get_city(params['city_id'])
    old_name = _normalize(params.get('city', ''))
    if not old_name:
        return None
    matches = [city for city in search_cities(old_name, limit=100)
               if old_name in city_aliases(city)]
    return matches[0] if len(matches) == 1 else None


def user_timezone(params):
    city = user_city(params)
    return city['timezone'] if city else DEFAULT_TIMEZONE
