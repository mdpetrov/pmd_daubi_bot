import unittest
from datetime import datetime, timezone

from pmd_daubi_bot.time_conversion import (
    DEFAULT_TIMEZONE, build_time_reply, find_times, resolve_timezone,
)


# These represent aliases of cities selected by participants, not a global lookup.
SELECTED_CITIES = {
    'paphos': 'Asia/Nicosia', 'barcelona': 'Europe/Madrid',
    'барселоне': 'Europe/Madrid', 'moscow': 'Europe/Moscow', 'london': 'Europe/London',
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
            ('19 в Барселоне', 19, 'Europe/Madrid'),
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
        self.assertIn('Europe/Madrid: 18:30', reply)
        self.assertIn('Europe/Moscow: 20:30', reply)

    def test_personal_source_and_moscow_fallback(self):
        reply = convert('18:30', 'Asia/Tbilisi', ['Europe/Moscow'], now=WINTER)
        self.assertIn('Europe/Moscow: 17:30', reply)
        self.assertIn('Europe/London: 15:30',
                      convert('18:30', target_timezones=['Europe/London'], now=WINTER))

    def test_current_season_offsets_and_midnight_are_clocks_only(self):
        self.assertIn('Europe/Moscow: 19:30', convert(
            '18:30 Barcelona', target_timezones=['Europe/Moscow'], now=SUMMER))
        reply = convert('23:30 London', target_timezones=['Europe/Moscow'], now=WINTER)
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
        self.assertIsNone(recognize('18:30 in StX Test', cities)[0][3])

    def test_one_city_and_one_hour_anywhere(self):
        self.assertEqual(recognize('В Барселоне играем в 18')[0][1:4], (18, 0, 'Europe/Madrid'))
        self.assertEqual(recognize('Limassol we meet at six', {'Limassol': 'Asia/Nicosia'})[0][1:4],
                         (6, 0, 'Asia/Nicosia'))
        self.assertEqual(recognize('Barcelona we have 2 teams and 7 players'), [])

    def test_multiple_city_context_uses_only_adjacent_city(self):
        cities = {'Limassol': 'Asia/Nicosia'}
        self.assertIsNone(recognize('Limassol and Barcelona: meet at 18:30', cities)[0][3])
        self.assertEqual(recognize('Limassol later; 18:30 in Barcelona', cities)[0][3], 'Europe/Madrid')


if __name__ == '__main__':
    unittest.main()
