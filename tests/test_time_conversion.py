import ast
import logging
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock
from datetime import datetime, timezone

from pmd_daubi_bot.params_operation import ParamsOperations
from pmd_daubi_bot.time_conversion import (
    DEFAULT_TIMEZONE, build_time_reply, find_times, resolve_timezone,
)


WINTER = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
SUMMER = datetime(2026, 7, 11, 12, tzinfo=timezone.utc)


class TimeConversionTests(unittest.TestCase):
    def test_numeric_separators(self):
        for expression in ('18:30', '18-30', '18 30', '6:05'):
            with self.subTest(expression=expression):
                self.assertEqual(find_times(expression)[0][1:3],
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
                self.assertEqual(find_times(text)[0][1::2], (hour, zone))

    def test_invalid_times_dates_and_bare_numbers_are_not_times(self):
        for text in ('24:00', '18:60', '123:45', '12/05/2026', '12-05-2026',
                     '7', 'six', 'seven in Spain', 'hello'):
            with self.subTest(text=text):
                self.assertEqual(find_times(text), [])

    def test_sentence_final_period_is_accepted(self):
        self.assertEqual(find_times('at 18:30.')[0][1:3], (18, 30))
        self.assertEqual(find_times('7 in Barcelona.')[0][1:3], (7, 0))

    def test_city_overrides_personal_timezone(self):
        reply = build_time_reply('18:30 in Barcelona', 'Asia/Tbilisi',
                                 ['Europe/Moscow'], now=WINTER)
        self.assertIn('Europe/Madrid: 18:30', reply)
        self.assertIn('Europe/Moscow: 20:30', reply)

    def test_personal_source_and_moscow_fallback(self):
        reply = build_time_reply('18:30', 'Asia/Tbilisi', ['Europe/Moscow'], now=WINTER)
        self.assertIn('Europe/Moscow: 17:30', reply)
        self.assertIn('Europe/London: 15:30',
                      build_time_reply('18:30', target_timezones=['Europe/London'], now=WINTER))

    def test_current_season_offsets_and_midnight_are_clocks_only(self):
        self.assertIn('Europe/Moscow: 19:30', build_time_reply(
            '18:30 Barcelona', target_timezones=['Europe/Moscow'], now=SUMMER))
        reply = build_time_reply('23:30 London', target_timezones=['Europe/Moscow'], now=WINTER)
        self.assertIn('Europe/Moscow: 02:30', reply)
        self.assertNotIn('2026', reply)
        self.assertNotIn('tomorrow', reply)

    def test_multiple_city_times_are_bound_separately(self):
        matches = find_times('6 in Paphos and 7 in Barcelona')
        self.assertEqual([item[3] for item in matches], ['Asia/Nicosia', 'Europe/Madrid'])

    def test_timezone_validation(self):
        self.assertEqual(resolve_timezone(' Barcelona '), 'Europe/Madrid')
        self.assertEqual(resolve_timezone('Asia/Tbilisi'), 'Asia/Tbilisi')
        with self.assertRaises(ValueError):
            resolve_timezone('Unknown/Zone')

    def test_russian_hour_expression(self):
        for expression in ('18 часов', '3 часа', '1 час'):
            self.assertEqual(find_times(expression)[0][1:3], (int(expression.split()[0]), 0))

    def test_saved_city_anywhere_supplies_source(self):
        cities = {'Limassol': 'Asia/Nicosia'}
        self.assertEqual(find_times('In LIMASSOL we meet at 18:30', cities)[0][3], 'Asia/Nicosia')
        self.assertEqual(find_times('18:30 in Limassol', cities)[0][3], 'Asia/Nicosia')
        self.assertIsNone(find_times('Limassolville at 18:30', cities)[0][3])

    def test_city_names_are_regex_escaped(self):
        cities = {'St. Test': 'Asia/Nicosia'}
        self.assertEqual(find_times('18:30 in St. Test', cities)[0][3], 'Asia/Nicosia')
        self.assertIsNone(find_times('18:30 in StX Test', cities)[0][3])

    def test_one_city_and_one_hour_anywhere(self):
        self.assertEqual(find_times('В Барселоне играем в 18')[0][1:4], (18, 0, 'Europe/Madrid'))
        self.assertEqual(find_times('Limassol we meet at six', {'Limassol': 'Asia/Nicosia'})[0][1:4],
                         (6, 0, 'Asia/Nicosia'))
        self.assertEqual(find_times('Barcelona we have 2 teams and 7 players'), [])

    def test_multiple_city_context_uses_only_adjacent_city(self):
        cities = {'Limassol': 'Asia/Nicosia'}
        self.assertIsNone(find_times('Limassol and Barcelona: meet at 18:30', cities)[0][3])
        self.assertEqual(find_times('Limassol later; 18:30 in Barcelona', cities)[0][3], 'Europe/Madrid')


class TimeSettingsAndHandlerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config = NS(path={'data_dir': self.directory.name},
                         param_value={'readycheck_cd': 300})
        self.po = ParamsOperations(self.config)
        self.bot, self.bo, self.phrases = Mock(), Mock(), Mock()
        self.bot.get_chat.return_value = NS(title='Group')
        self.phrases.decide_free_speech.return_value = (False, 'random_no_match', '')
        self.scope = dict(PO=self.po, BO=self.bo, bot=self.bot, logging=logging,
                          DEFAULT_TIMEZONE=DEFAULT_TIMEZONE, resolve_timezone=resolve_timezone,
                          build_time_reply=build_time_reply, time=time, BOT_USER_ID=999,
                          chat_messages=Mock(), LO=Mock(), PhO=self.phrases, config=self.config,
                          prune_ready_poll_pins=Mock(), lfp_prune_and_autoclose=Mock(),
                          classify_message=lambda message, bot_id: (False, False))
        # Execute actual handler bodies without starting the bot or loading its NLP model.
        tree = ast.parse((Path(__file__).resolve().parents[1] / 'main.py').read_text(encoding='utf-8'))
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in {
                'get_message_timezone', 'get_message_city', 'get_message_timezones', 'get_message_group',
            }:
                node.decorator_list = []
                exec(compile(ast.Module(body=[node], type_ignores=[]), 'main.py', 'exec'), self.scope)

    def message(self, text, chat_id=-10):
        return NS(text=text, chat=NS(id=chat_id), from_user=NS(id=20, is_bot=False),
                  date=time.time(), id=100, message_id=100)

    def test_defaults_are_independent_between_chats(self):
        self.po.save_user_params(20, {'timezone': 'Europe/Madrid', 'chats': {}})
        first = self.po.load_params(-1)
        self.po.track_chat_user(-1, 20, first)
        self.po.save_params(-1, first)
        self.assertEqual(self.po.get_chat_time_preferences(-1, self.po.load_params(-1))[0], ['Europe/Madrid'])
        self.assertEqual(self.po.get_chat_time_preferences(-2, self.po.load_params(-2))[0], [DEFAULT_TIMEZONE])

    def test_personal_command_survives_reload_and_preserves_chat_history(self):
        self.po.save_user_params(20, {'chats': {'-10': 'Group'}})
        self.scope['get_message_timezone'](self.message('/timezone Barcelona', chat_id=20))
        stored = self.po.load_user_params(20)
        self.assertEqual(stored['timezone'], 'Europe/Madrid')
        self.assertEqual(stored['chats'], {'-10': 'Group'})

    def test_personal_city_command_preserves_history_without_admin(self):
        self.po.save_user_params(20, {'chats': {'-10': 'Group'}})
        self.scope['get_message_city'](self.message('/city Limassol, Asia/Nicosia', chat_id=20))
        stored = self.po.load_user_params(20)
        self.assertEqual(stored['city'], 'Limassol')
        self.assertEqual(stored['timezone'], 'Asia/Nicosia')
        self.assertEqual(stored['chats'], {'-10': 'Group'})
        self.bot.get_chat_member.assert_not_called()

    def test_known_city_command(self):
        self.scope['get_message_city'](self.message('/city Barcelona', chat_id=20))
        self.assertEqual(self.po.load_user_params(20)['timezone'], 'Europe/Madrid')

    def test_timezone_change_clears_old_city(self):
        self.scope['get_message_city'](self.message('/city Barcelona', chat_id=20))
        self.scope['get_message_timezone'](self.message('/timezone Asia/Tbilisi', chat_id=20))
        self.assertNotIn('city', self.po.load_user_params(20))

    def test_invalid_city_update_preserves_saved_preferences(self):
        self.scope['get_message_city'](self.message('/city Barcelona', chat_id=20))
        self.scope['get_message_city'](self.message('/city Limassol, Unknown/Zone', chat_id=20))
        self.assertEqual(self.po.load_user_params(20)['city'], 'Barcelona')
        self.assertEqual(self.po.load_user_params(20)['timezone'], 'Europe/Madrid')

    def test_observed_users_deduplicate_and_unknown_user_uses_moscow(self):
        params = self.po.load_params(-10)
        for uid in (20, 21, 22):
            self.po.track_chat_user(-10, uid, params)
        for uid in (20, 21):
            self.po.save_user_params(uid, {'timezone': 'Europe/Madrid', 'city': 'Barcelona', 'chats': {}})
        zones, cities = self.po.get_chat_time_preferences(-10, params)
        self.assertEqual(set(zones), {'Europe/Madrid', DEFAULT_TIMEZONE})
        self.assertEqual(len(zones), 2)
        self.assertEqual(cities['barcelona'], 'Europe/Madrid')

    def test_saved_city_change_refreshes_observed_chat_after_reload(self):
        params = self.po.load_params(-10)
        self.po.track_chat_user(-10, 20, params)
        self.po.save_params(-10, params)
        self.scope['get_message_city'](self.message('/city Barcelona', chat_id=20))
        zones, cities = self.po.get_chat_time_preferences(-10, self.po.load_params(-10))
        self.assertEqual(zones, ['Europe/Madrid'])
        self.scope['get_message_city'](self.message('/city Limassol, Asia/Nicosia', chat_id=20))
        zones, cities = self.po.get_chat_time_preferences(-10, self.po.load_params(-10))
        self.assertEqual(zones, ['Asia/Nicosia'])
        self.assertNotIn('barcelona', cities)
        self.assertEqual(cities['limassol'], 'Asia/Nicosia')

    def test_conflicting_saved_city_does_not_choose_arbitrary_zone(self):
        params = self.po.load_params(-10)
        for uid, zone in ((20, 'Europe/Madrid'), (21, 'Asia/Tbilisi')):
            self.po.save_user_params(uid, {'timezone': zone, 'city': 'Customtown', 'chats': {}})
            self.po.track_chat_user(-10, uid, params)
        _, cities = self.po.get_chat_time_preferences(-10, params)
        self.assertIsNone(find_times('18:30 Customtown', cities)[0][3])

    def test_timezones_command_is_read_only_without_admin_checks(self):
        self.scope['get_message_city'](self.message('/city Barcelona', chat_id=20))
        self.scope['get_message_timezones'](self.message('/timezones London'))
        self.bot.get_chat_member.assert_not_called()
        self.assertIn('Europe/Madrid', self.bo.send_message.call_args.kwargs['text'])
        self.assertNotIn('Europe/London', self.bo.send_message.call_args.kwargs['text'])

    def test_group_entry_point_uses_saved_settings_and_sends_one_reply(self):
        self.po.save_user_params(20, {'timezone': 'Asia/Tbilisi', 'chats': {}})
        self.po.update_user_chat(21, -10)
        self.bot.get_chat.return_value = NS(title='Group')
        self.scope['get_message_group'](self.message('18:30'))
        self.bo.send_message.assert_called_once()
        options = self.bo.send_message.call_args.kwargs
        self.assertIn('Europe/Moscow: 17:30', options['text'])
        self.assertEqual(options['reply_to_message_id'], 100)
        self.phrases.decide_free_speech.assert_not_called()
        self.scope['chat_messages'].append.assert_called_once()
        self.scope['prune_ready_poll_pins'].assert_called_once()

    def test_next_message_uses_other_users_updated_city(self):
        self.po.update_user_chat(21, -10)
        params = self.po.load_params(-10)
        self.po.track_chat_user(-10, 21, params)
        self.po.save_params(-10, params)
        other_user = self.message('/city Customtown, Asia/Tbilisi', chat_id=21)
        other_user.from_user.id = 21
        self.scope['get_message_city'](other_user)
        self.bo.reset_mock()
        self.scope['get_message_group'](self.message('18:30 Customtown'))
        reply = self.bo.send_message.call_args.kwargs['text']
        self.assertIn('Asia/Tbilisi: 18:30', reply)
        self.assertIn('Europe/Moscow: 17:30', reply)

    def test_ordinary_message_keeps_existing_free_speech_path(self):
        self.scope['get_message_group'](self.message('hello'))
        self.phrases.decide_free_speech.assert_called_once()
        self.bo.send_message.assert_not_called()


if __name__ == '__main__':
    unittest.main()
