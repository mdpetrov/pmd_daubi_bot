import unittest
from datetime import datetime, timezone

from pmd_daubi_bot.city_lookup import city_aliases, get_city, search_cities

from pmd_daubi_bot.time_conversion import (
    DEFAULT_TIMEZONE, build_time_reply, find_times, resolve_timezone,
)


# These represent aliases of cities selected by participants, not a global lookup.
SELECTED_CITIES = {
    alias: city['timezone']
    for city in [get_city(city_id) for city_id in ('3128760', '524901', '2643743', '3117735')]
                + search_cities('Paphos')[:1]
    for alias in city_aliases(city)
}


def recognize(text, cities=None):
    return find_times(text, dict(SELECTED_CITIES, **(cities or {})))


def convert(*args, **kwargs):
    return build_time_reply(*args, **kwargs, city_timezones=SELECTED_CITIES)


WINTER = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
SUMMER = datetime(2026, 7, 11, 12, tzinfo=timezone.utc)


class TimeConversionTests(unittest.TestCase):
    def test_numeric_separators(self):
        for expression in ('18:30', '18-30', '18 30', '6:05'):
            with self.subTest(expression=expression):
                self.assertEqual(recognize(expression)[0][1:3],
                                 (6, 5) if expression == '6:05' else (18, 30))

    def test_city_adjacent_hours_and_local_aliases(self):
        for text, hour, zone in [
            ('six at Paphos', 6, 'Asia/Nicosia'),
            ('7 in Barcelona', 7, 'Europe/Madrid'),
            ('seven in Barcelona', 7, 'Europe/Madrid'),
            ('19 в Барселона', 19, 'Europe/Madrid'),
            ('18:30 Moscow', 18, 'Europe/Moscow'),
        ]:
            with self.subTest(text=text):
                self.assertEqual(recognize(text)[0][1::2], (hour, zone))

    def test_invalid_times_dates_and_bare_numbers_are_not_times(self):
        for text in ('24:00', '18:60', '123:45', '12/05/2026', '12-05-2026',
                     '7', 'six', 'seven in Spain', 'hello'):
            with self.subTest(text=text):
                self.assertEqual(recognize(text), [])

    def test_sentence_final_period_is_accepted(self):
        self.assertEqual(recognize('at 18:30.')[0][1:3], (18, 30))
        self.assertEqual(recognize('7 in Barcelona.')[0][1:3], (7, 0))

    def test_city_overrides_personal_timezone(self):
        reply = convert('18:30 in Barcelona', 'Asia/Tbilisi',
                                 ['Europe/Moscow'], now=WINTER)
        self.assertNotIn('Europe/Madrid:', reply)
        self.assertIn('Europe/Moscow: 20:30', reply)

    def test_personal_source_and_moscow_fallback(self):
        reply = convert('18:30', 'Asia/Tbilisi', ['Europe/Moscow'], now=WINTER)
        self.assertIn('Europe/Moscow: 17:30', reply)
        self.assertIn('Europe/London: 15:30',
                      convert('18:30', target_timezones=['Europe/London'], now=WINTER))

    def test_current_season_offsets_and_midnight_are_clocks_only(self):
        self.assertIn('Europe/Moscow: 19:30', convert(
            '18:30 Barcelona', source_timezone='Asia/Tbilisi', target_timezones=['Europe/Moscow'], now=SUMMER))
        reply = convert('23:30 London', source_timezone='Asia/Tbilisi', target_timezones=['Europe/Moscow'], now=WINTER)
        self.assertIn('Europe/Moscow: 02:30', reply)
        self.assertNotIn('2026', reply)
        self.assertNotIn('tomorrow', reply)

    def test_multiple_city_times_are_bound_separately(self):
        matches = recognize('6 in Paphos and 7 in Barcelona')
        self.assertEqual([item[3] for item in matches], ['Asia/Nicosia', 'Europe/Madrid'])

    def test_internal_timezone_validation(self):
        self.assertEqual(resolve_timezone('Asia/Tbilisi'), 'Asia/Tbilisi')
        with self.assertRaises(ValueError):
            resolve_timezone('Unknown/Zone')

    def test_russian_hour_expression(self):
        for expression in ('18 часов', '3 часа', '1 час'):
            self.assertEqual(recognize(expression)[0][1:3], (int(expression.split()[0]), 0))

    def test_saved_city_anywhere_supplies_source(self):
        cities = {'Limassol': 'Asia/Nicosia'}
        self.assertEqual(recognize('In LIMASSOL we meet at 18:30', cities)[0][3], 'Asia/Nicosia')
        self.assertEqual(recognize('18:30 in Limassol', cities)[0][3], 'Asia/Nicosia')
        self.assertIsNone(recognize('Limassolville at 18:30', cities)[0][3])

    def test_city_names_are_regex_escaped(self):
        cities = {'St. Test': 'Asia/Nicosia'}
        self.assertEqual(recognize('18:30 in St. Test', cities)[0][3], 'Asia/Nicosia')
        self.assertNotEqual(recognize('18:30 in StX Test', cities)[0][3], 'Asia/Nicosia')

    def test_one_city_and_one_hour_anywhere(self):
        self.assertEqual(recognize('Барселона играем в 18')[0][1:4], (18, 0, 'Europe/Madrid'))
        self.assertEqual(recognize('Limassol we meet at six', {'Limassol': 'Asia/Nicosia'})[0][1:4],
                         (6, 0, 'Asia/Nicosia'))
        self.assertEqual(recognize('Barcelona we have 2 teams and 7 players'), [])

    def test_multiple_city_context_uses_only_adjacent_city(self):
        cities = {'Limassol': 'Asia/Nicosia'}
        self.assertIsNone(recognize('Limassol and Barcelona: meet at 18:30', cities)[0][3])
        self.assertEqual(recognize('Limassol later; 18:30 in Barcelona', cities)[0][3], 'Europe/Madrid')

    def test_real_catalogue_exact_aliases_work_without_saved_cities(self):
        for text, hour, zone in (
            ('18 in Moscow', 18, 'Europe/Moscow'),
            ('18 Moskva', 18, 'Europe/Moscow'),
            ('six at Paphos', 6, 'Asia/Nicosia'),
            ('шесть Барселона', 6, 'Europe/Madrid'),
            ('семь Мадрид', 7, 'Europe/Madrid'),
            ('six in Madrid', 6, 'Europe/Madrid'),
            ('twenty three in Madrid', 23, 'Europe/Madrid'),
            ('двадцать три Москва', 23, 'Europe/Moscow'),
            ('восемнадцать Paphos', 18, 'Asia/Nicosia'),
        ):
            with self.subTest(text=text):
                self.assertEqual(find_times(text)[0][1:4], (hour, 0, zone))

    def test_only_author_zone_is_excluded_explicit_source_is_retained(self):
        reply = convert('18:30 Barcelona', source_timezone='Asia/Tbilisi',
                        target_timezones=['Asia/Tbilisi', 'Europe/Madrid', 'Europe/Moscow'], now=WINTER)
        self.assertEqual(reply.splitlines(), ['«18:30 Barcelona»', 'Europe/Madrid: 18:30', 'Europe/Moscow: 20:30'])

    def test_explicit_paphos_time_includes_all_other_chat_zones(self):
        reply = convert('18:30 Paphos', source_timezone='Europe/Madrid',
                        target_timezones=['Europe/Madrid', 'Asia/Nicosia', 'Europe/Moscow',
                                          'Europe/Berlin', 'Asia/Nicosia'], now=WINTER)
        self.assertEqual(reply.splitlines(), ['«18:30 Paphos»', 'Asia/Nicosia: 18:30',
                                              'Europe/Moscow: 19:30', 'Europe/Berlin: 17:30'])

    def test_selected_alias_disambiguates_global_dictionary_city(self):
        self.assertEqual(find_times('six in Barcelona')[0][3], 'Europe/Madrid')
        self.assertEqual(find_times('six in Barcelona', {'barcelona': 'America/Caracas'})[0][3],
                         'America/Caracas')

    def test_global_city_matching_uses_exact_aliases_not_search_prefixes(self):
        self.assertEqual(find_times('six in Moskvaaa'), [])
        self.assertEqual(find_times('six in Barcel'), [])
        self.assertEqual(find_times('Moscow'), [])

    def test_same_offset_different_iana_destination_is_retained_once(self):
        reply = convert('18:30 Barcelona', source_timezone='Europe/Madrid',
                        target_timezones=['Europe/Madrid', 'Europe/Berlin', 'Europe/Berlin'], now=WINTER)
        self.assertEqual(reply.splitlines(), ['«18:30 Barcelona»', 'Europe/Berlin: 18:30'])

    def test_no_eligible_target_has_no_conversion_output(self):
        self.assertEqual(convert('18:30', source_timezone='Europe/Moscow',
                                 target_timezones=['Europe/Moscow'], now=WINTER), '')
        self.assertIsNone(convert('hello', target_timezones=['Europe/Moscow'], now=WINTER))


if __name__ == '__main__':
    unittest.main()
