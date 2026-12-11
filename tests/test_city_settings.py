import ast
import logging
from pathlib import Path
import secrets
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from telebot import TeleBot, types
from telebot.util import quick_markup

from pmd_daubi_bot.city_lookup import _catalog, _countries, city_aliases, city_label, get_city, search_cities, user_city, user_timezone
from pmd_daubi_bot.params_operation import ParamsOperations
from pmd_daubi_bot.time_conversion import DEFAULT_TIMEZONE, build_time_reply


BARCELONA = '3128760'
LIMASSOL = '146384'
TBILISI = '611717'
PAPHOS = '146214'
MADRID = '3117735'
BERLIN = '2950159'


class CityLookupTests(unittest.TestCase):
    def test_repeated_profile_reads_reuse_catalogue_and_country_data(self):
        city = get_city(BARCELONA)
        reader = Mock()
        reader.get_cities.return_value = {BARCELONA: city}
        reader.get_countries.return_value = {'ES': {'name': 'Spain'}}
        _catalog.cache_clear()
        _countries.cache_clear()
        try:
            with patch('pmd_daubi_bot.city_lookup._geonames', return_value=reader):
                for _ in range(3):
                    city_label(get_city(BARCELONA))
                reader.get_cities.assert_called_once()
                reader.get_countries.assert_called_once()
        finally:
            _catalog.cache_clear()
            _countries.cache_clear()

    def test_all_catalogue_timezones_are_available(self):
        zones = {city['timezone'] for city in _catalog().values()}
        self.assertGreater(len(zones), 300)
        for zone in zones:
            with self.subTest(zone=zone):
                self.assertEqual(ZoneInfo(zone).key, zone)

    def test_real_catalogue_resolves_city_outside_old_small_dictionary(self):
        rows = search_cities('Limassol')
        self.assertIn(LIMASSOL, [str(row['geonameid']) for row in rows])
        self.assertEqual(get_city(LIMASSOL)['timezone'], 'Asia/Nicosia')

    def test_ambiguous_names_return_country_choices(self):
        self.assertEqual({row['countrycode'] for row in search_cities('Barcelona')}, {'ES', 'VE'})

    def test_cyrillic_alias_and_case_insensitive_search(self):
        self.assertIn(BARCELONA, [str(row['geonameid']) for row in search_cities(' БАРСЕЛОНА ')])

    def test_invalid_queries_and_raw_zone_input_are_not_cities(self):
        for value in ('', 'x', 'DefinitelyNoSuchCity123456789', 'Europe/Madrid', 'City, Asia/Nicosia'):
            with self.subTest(value=value):
                self.assertEqual(search_cities(value), [])

    def test_city_id_derives_zone_ignoring_conflicting_raw_preference(self):
        self.assertEqual(user_timezone({'city_id': BARCELONA, 'timezone': 'Asia/Tbilisi'}), 'Europe/Madrid')
        self.assertEqual(user_timezone({'timezone': 'Asia/Tbilisi'}), DEFAULT_TIMEZONE)
        self.assertEqual(user_timezone({'city_id': 'invalid'}), DEFAULT_TIMEZONE)

    def test_unambiguous_legacy_city_migrates_but_ambiguous_does_not(self):
        self.assertEqual(user_timezone({'city': 'Limassol'}), 'Asia/Nicosia')
        self.assertIsNone(user_city({'city': 'Barcelona', 'timezone': 'Europe/Madrid'}))


class CitySettingsHandlerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config = NS(path={'data_dir': self.directory.name}, param_value={'readycheck_cd': 300})
        self.po = ParamsOperations(self.config)
        self.bot, self.bo, self.phrases = Mock(), Mock(), Mock()
        self.bot.get_chat.return_value = NS(title='Group')
        self.phrases.decide_free_speech.return_value = (False, 'random_no_match', '')
        self.scope = dict(PO=self.po, BO=self.bo, bot=self.bot, logging=logging, types=types,
                          quick_markup=quick_markup, CITY_SEARCHES={}, secrets=secrets,
                          search_cities=search_cities, get_city=get_city, user_city=user_city,
                          user_timezone=user_timezone, city_aliases=city_aliases,
                          city_label=city_label,
                          DEFAULT_TIMEZONE=DEFAULT_TIMEZONE, build_time_reply=build_time_reply,
                          time=time, BOT_USER_ID=999, chat_messages=Mock(), LO=Mock(),
                          PhO=self.phrases, config=self.config, prune_ready_poll_pins=Mock(),
                          lfp_prune_and_autoclose=Mock(),
                          classify_message=lambda message, bot_id: (False, False))
        self.tree = ast.parse((Path(__file__).resolve().parents[1] / 'main.py').read_text(encoding='utf-8'))
        names = {'show_settings', 'is_city_search_message', 'get_message_city_search',
                 'get_message_settings', 'handle_settings_callback', 'get_message_timezones',
                 'get_message_group', 'register_bot_commands', 'get_message_start',
                 'handle_settings_interrupt', 'check_phrase', 'add_phrase'}
        for node in self.tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in names:
                node.decorator_list = []
                exec(compile(ast.Module(body=[node], type_ignores=[]), 'main.py', 'exec'), self.scope)

    def message(self, text='/settings', user_id=20, chat_id=None, chat_type='private'):
        return NS(text=text, chat=NS(id=user_id if chat_id is None else chat_id, type=chat_type),
                  from_user=NS(id=user_id, is_bot=False), date=time.time(), id=100, message_id=100,
                  content_type='text')

    def callback(self, data, user_id=20, chat_id=None, chat_type='private'):
        return NS(id='callback-id', data=data, from_user=NS(id=user_id),
                  message=self.message(user_id=user_id, chat_id=chat_id, chat_type=chat_type))

    def change_city(self, query='Barcelona'):
        self.scope['handle_settings_callback'](self.callback('settings:change'))
        self.scope['get_message_city_search'](self.message(query))
        return self.scope['CITY_SEARCHES'][20]

    def select_city(self, city_id=BARCELONA):
        state = self.change_city('Barcelona' if city_id == BARCELONA else 'Limassol')
        self.scope['handle_settings_callback'](self.callback(f"settings:select:{state['token']}:{city_id}"))

    def test_settings_menu_shows_current_city_and_change_button(self):
        self.po.save_user_params(20, {'city_id': BARCELONA, 'chats': {}})
        self.scope['get_message_settings'](self.message())
        options = self.bo.send_message.call_args.kwargs
        self.assertIn('Barcelona', options['text'])
        self.assertIn('settings:change', str(options['reply_markup'].to_dict()))

    def test_search_offers_explicit_ambiguity_without_saving(self):
        state = self.change_city()
        self.assertIn(BARCELONA, state['candidates'])
        self.assertGreater(len(state['candidates']), 1)
        self.assertNotIn('city_id', self.po.load_user_params(20))
        markup = self.bo.send_message.call_args.kwargs['reply_markup'].to_dict()
        labels = [button['text'] for row in markup['inline_keyboard'] for button in row]
        self.assertIn(city_label(get_city(BARCELONA)), labels)
        self.assertTrue(any('Barcelona' in label and label != city_label(get_city(BARCELONA)) for label in labels))

    def test_selection_persists_city_and_derives_zone_without_admin(self):
        self.po.save_user_params(20, {'chats': {'-10': 'Group'}})
        self.select_city()
        stored = self.po.load_user_params(20)
        self.assertEqual(stored['city_id'], BARCELONA)
        self.assertEqual(user_timezone(stored), 'Europe/Madrid')
        self.assertEqual(stored['chats'], {'-10': 'Group'})
        self.assertNotIn(20, self.scope['CITY_SEARCHES'])
        self.bot.get_chat_member.assert_not_called()

    def test_selecting_city_adds_known_chat_user_to_existing_participant_list(self):
        params = self.po.load_params(-10)
        params['timezone_user_ids'] = [99]
        self.po.save_params(-10, params)
        self.po.save_user_params(20, {'chats': {'-10': 'Group'}})
        self.select_city()
        params = self.po.load_params(-10)
        self.assertEqual(set(params['timezone_user_ids']), {20, 99})
        self.assertEqual(set(self.po.get_chat_time_preferences(-10, params)[0]),
                         {'Europe/Madrid', DEFAULT_TIMEZONE})

    def test_retry_after_unknown_or_nontext(self):
        self.change_city('DefinitelyNoSuchCity123456789')
        self.assertEqual(self.scope['CITY_SEARCHES'][20]['candidates'], [])
        self.scope['get_message_city_search'](self.message(None))
        self.assertIn(20, self.scope['CITY_SEARCHES'])
        self.scope['get_message_city_search'](self.message('Limassol'))
        self.assertIn(LIMASSOL, self.scope['CITY_SEARCHES'][20]['candidates'])

    def test_pending_filter_ignores_group_and_clears_for_commands(self):
        self.change_city()
        self.assertFalse(self.scope['is_city_search_message'](self.message('Limassol', chat_id=-10, chat_type='group')))
        self.assertIn(20, self.scope['CITY_SEARCHES'])
        for command in ('/cancel', '/start', '/settings', '/add_phrase'):
            self.change_city()
            self.assertFalse(self.scope['is_city_search_message'](self.message(command)))
            self.assertNotIn(20, self.scope['CITY_SEARCHES'])

    def test_cancel_and_stale_selection_preserve_preference(self):
        self.po.save_user_params(20, {'city_id': LIMASSOL, 'chats': {}})
        state = self.change_city()
        token = state['token']
        self.scope['handle_settings_callback'](self.callback(f'settings:cancel:{token}'))
        self.scope['handle_settings_callback'](self.callback(f'settings:select:{token}:{BARCELONA}'))
        self.assertEqual(self.po.load_user_params(20)['city_id'], LIMASSOL)

    def test_wrong_user_group_scope_unoffered_and_old_token_cannot_select(self):
        state = self.change_city()
        token = state['token']
        for call in (self.callback(f'settings:select:{token}:{BARCELONA}', user_id=21),
                     self.callback(f'settings:select:{token}:{BARCELONA}', chat_id=-10, chat_type='group'),
                     self.callback(f'settings:select:{token}:{LIMASSOL}'),
                     self.callback(f'settings:select:oldtoken:{BARCELONA}')):
            with self.subTest(data=call.data, user=call.from_user.id, chat=call.message.chat.id):
                self.scope['handle_settings_callback'](call)
                self.assertNotIn('city_id', self.po.load_user_params(20))

    def test_old_selection_is_invalidated_by_a_new_search(self):
        token = self.change_city()['token']
        self.scope['get_message_city_search'](self.message('Limassol'))
        self.scope['handle_settings_callback'](self.callback(f'settings:select:{token}:{BARCELONA}'))
        self.assertNotIn('city_id', self.po.load_user_params(20))

    def test_old_raw_timezone_commands_redirect_without_saving_input(self):
        for command in ('/timezone Asia/Tbilisi', '/city Limassol, Asia/Nicosia'):
            self.scope['get_message_settings'](self.message(command))
            self.assertNotIn('city_id', self.po.load_user_params(20))
            self.assertNotIn('timezone', self.po.load_user_params(20))

    def test_zone_aggregation_deduplicates_and_is_chat_local(self):
        for uid, values in ((20, {'city_id': BARCELONA}), (21, {'city_id': BARCELONA}),
                            (22, {'timezone': 'Asia/Tbilisi'})):
            self.po.save_user_params(uid, dict(values, chats={}))
        params = self.po.load_params(-10)
        for uid in (20, 21, 22):
            self.po.track_chat_user(-10, uid, params)
        zones, aliases = self.po.get_chat_time_preferences(-10, params)
        self.assertEqual(set(zones), {'Europe/Madrid', DEFAULT_TIMEZONE})
        self.assertEqual(len(zones), 2)
        self.assertIn('barcelona', aliases)
        self.assertEqual(self.po.get_chat_time_preferences(-11, self.po.load_params(-11))[0], [DEFAULT_TIMEZONE])

    def test_next_message_uses_changed_city_for_other_observed_user(self):
        self.po.update_user_chat(21, -10)
        params = self.po.load_params(-10)
        self.po.track_chat_user(-10, 21, params)
        self.po.save_params(-10, params)
        self.po.save_user_params(21, {'city_id': TBILISI, 'chats': {'-10': 'Group'}})
        self.po.save_user_params(22, {'city_id': BARCELONA, 'chats': {'-10': 'Group'}})
        self.po.update_user_chat(22, -10)
        params = self.po.load_params(-10)
        self.po.track_chat_user(-10, 22, params)
        self.po.save_params(-10, params)
        self.scope['get_message_group'](self.message('18:30 Tbilisi', chat_id=-10, chat_type='group'))
        reply = self.bo.send_message.call_args.kwargs['text']
        self.assertIn('Europe/Madrid:', reply)
        self.assertIn('Asia/Tbilisi:', reply)
        self.assertNotIn('Europe/Moscow:', reply)
        self.phrases.decide_free_speech.assert_not_called()
        self.scope['prune_ready_poll_pins'].assert_called_once()

    def test_legacy_timezone_only_sender_uses_moscow(self):
        self.po.save_user_params(20, {'timezone': 'Asia/Tbilisi', 'chats': {}})
        self.scope['get_message_group'](self.message('18:30', chat_id=-10, chat_type='group'))
        self.bo.send_message.assert_not_called()
        self.phrases.decide_free_speech.assert_not_called()

    def test_only_author_zone_sends_neither_conversion_nor_random_phrase(self):
        self.po.save_user_params(20, {'city_id': BARCELONA, 'chats': {}})
        self.phrases.decide_free_speech.return_value = (True, 'random_no_match', 'Random phrase')
        self.scope['get_message_group'](self.message('18:30', chat_id=-10, chat_type='group'))
        self.bo.send_message.assert_not_called()
        self.phrases.decide_free_speech.assert_not_called()

    def test_group_city_word_time_uses_real_aliases_and_excludes_author(self):
        self.po.save_user_params(20, {'city_id': TBILISI, 'chats': {}})
        self.po.save_user_params(21, {'city_id': BARCELONA, 'chats': {'-10': 'Group'}})
        self.po.update_user_chat(22, -10)
        self.scope['get_message_group'](self.message('шесть Барселона', chat_id=-10, chat_type='group'))
        reply = self.bo.send_message.call_args.kwargs['text']
        self.assertIn('Europe/Moscow:', reply)
        self.assertIn('Europe/Madrid:', reply)
        self.assertNotIn('Asia/Tbilisi:', reply)
        self.phrases.decide_free_speech.assert_not_called()

    def test_group_entry_bootstraps_other_users_and_outputs_every_other_zone(self):
        self.po.save_user_params(20, {'city_id': MADRID, 'chats': {}})
        for uid, city_id in ((21, PAPHOS), (23, BERLIN), (24, PAPHOS), (25, MADRID)):
            self.po.save_user_params(uid, {'city_id': city_id, 'chats': {'-10': 'Group'}})
        self.po.save_user_params(22, {'chats': {'-10': 'Group'}})
        self.po.save_user_params(26, {'city_id': TBILISI, 'chats': {'-11': 'Other Group'}})
        for text in ('18:30 Paphos', '18:30'):
            with self.subTest(text=text):
                self.bo.reset_mock()
                self.scope['get_message_group'](self.message(text, chat_id=-10, chat_type='group'))
                self.bo.send_message.assert_called_once()
                reply = self.bo.send_message.call_args.kwargs['text']
                labels = [line.split(': ', 1)[0] for line in reply.splitlines()[1:]]
                self.assertEqual(set(labels), {'Asia/Nicosia', 'Europe/Moscow', 'Europe/Berlin'})
                self.assertEqual(len(labels), 3)
                self.assertNotIn('Europe/Madrid:', reply)
                self.phrases.decide_free_speech.assert_not_called()
        tracked = self.po.load_params(-10)['timezone_user_ids']
        self.assertEqual(set(tracked), {20, 21, 22, 23, 24, 25})
        self.assertEqual(len(tracked), 6)

    def test_bot_sender_is_not_collected_as_timezone_participant(self):
        message = self.message('18:30', user_id=30, chat_id=-10, chat_type='group')
        message.from_user.is_bot = True
        self.scope['get_message_group'](message)
        self.assertNotIn(30, self.po.load_params(-10).get('timezone_user_ids', []))

    def test_existing_partial_participant_list_reconciles_saved_associations_once(self):
        params = self.po.load_params(-10)
        params['timezone_user_ids'] = [20]
        self.po.save_user_params(21, {'city_id': PAPHOS, 'chats': {'-10': 'Group'}})
        self.po.track_chat_user(-10, 20, params)
        self.assertEqual(params['timezone_user_ids'], [20, 21])
        self.po.save_params(-10, params)
        params = self.po.load_params(-10)
        with patch('pmd_daubi_bot.params_operation.Path.glob', side_effect=AssertionError('repeated global scan')):
            self.po.track_chat_user(-10, 22, params)
        self.assertEqual(params['timezone_user_ids'], [20, 21, 22])

    def test_register_commands_uses_private_and_group_scopes(self):
        self.bot.set_my_commands.assert_not_called()
        self.scope['register_bot_commands']()
        private, group = self.bot.set_my_commands.call_args_list
        self.assertEqual(private.kwargs['scope'].type, 'all_private_chats')
        self.assertEqual(group.kwargs['scope'].type, 'all_group_chats')
        self.assertIn('settings', [entry.command for entry in private.args[0]])
        self.assertNotIn('settings', [entry.command for entry in group.args[0]])
        self.assertIn('timezone', [entry.command for entry in private.args[0]])
        self.assertNotIn('timezone', [entry.command for entry in group.args[0]])
        self.assertIn('timezones', [entry.command for entry in group.args[0]])

    def test_real_dispatch_settings_interrupts_phrase_nextstep(self):
        real_bot = TeleBot('123:TEST', threaded=False)
        self.scope['bot'] = real_bot
        real_bot.register_message_handler(self.scope['get_message_city_search'],
                                          func=self.scope['is_city_search_message'], content_types=['text'])
        real_bot.register_message_handler(self.scope['get_message_settings'], commands=['settings'])
        real_bot.register_next_step_handler_by_chat_id(20, self.scope['check_phrase'], -10)
        real_bot.process_new_messages([self.message('/settings')])
        self.assertIn('Настройки', self.bo.send_message.call_args.kwargs['text'])
        self.assertIsNone(real_bot.next_step_backend.get_handlers(20))

    def test_real_dispatch_city_button_clears_old_phrase_nextstep(self):
        real_bot = TeleBot('123:TEST', threaded=False)
        self.scope['bot'] = real_bot
        real_bot.answer_callback_query = Mock()
        real_bot.register_message_handler(self.scope['get_message_city_search'],
                                          func=self.scope['is_city_search_message'], content_types=['text'])
        old_phrase_callback = Mock()
        real_bot.register_next_step_handler_by_chat_id(20, old_phrase_callback)
        self.scope['handle_settings_callback'](self.callback('settings:change'))
        real_bot.process_new_messages([self.message('Limassol')])
        old_phrase_callback.assert_not_called()
        self.assertIn(LIMASSOL, self.scope['CITY_SEARCHES'][20]['candidates'])


if __name__ == '__main__':
    unittest.main()
