import telebot
from telebot import types 
from telebot.util import quick_markup
import random
import time
import json
import os
import numpy as np
import pandas as pd
import re
import logging
import secrets
from datetime import datetime, timedelta

# Custom packages

from pmd_daubi_bot.config import config
from pmd_daubi_bot.params_operation import ParamsOperations
from pmd_daubi_bot.log_operation import LogOperations
from pmd_daubi_bot.bot_operation import BotOperations
from pmd_daubi_bot.chat_message_store import ChatMessageStore
from pmd_daubi_bot.phrase_operation import PhraseOperations
from pmd_daubi_bot.reply_retrieval import classify_message
from pmd_daubi_bot.ready_poll_helpers import next_poll_unpin_time, prune_ready_poll_pins
from pmd_daubi_bot.time_conversion import DEFAULT_TIMEZONE, build_time_reply
from pmd_daubi_bot.city_lookup import search_cities, get_city, user_city, user_timezone, city_label

from pmd_daubi_bot.lfp_helpers import (
    lfp_parse_time_and_quorum,
    lfp_build_keyboard,
    lfp_render_text,
    lfp_update_vote,
    lfp_prune_and_autoclose,
    lfp_post_summary,
)

os.chdir(os.path.dirname(os.path.abspath(__file__)))

path = config.path
# Open bot
token = os.environ["TELEGRAM_BOT_TOKEN"]
if not token:
    raise RuntimeError("TELEGRAM_BOT_TOKEN is not set")

bot = telebot.TeleBot(token, threaded=False)
BOT_USER_ID = int(token.split(":", 1)[0])

PO = ParamsOperations(config=config)
LO = LogOperations(config=config)
BO = BotOperations(bot=bot)
chat_messages = ChatMessageStore(path['data_dir'])

# systemd captures stderr in the journal, so general logs go to journalctl.
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(name)s: %(message)s',
    force=True,
)
PhO = PhraseOperations(config=config)


random.seed(datetime.now().timestamp())

ACTIVE_CHAT_MEMBER_STATUSES = {'creator', 'administrator', 'member'}
CITY_SEARCHES = {}


def show_settings(chat_id, user_id):
    CITY_SEARCHES.pop(user_id, None)
    bot.clear_step_handler_by_chat_id(chat_id)
    params = PO.load_params(chat_id)
    city = user_city(params)
    label = city_label(city) if city else 'не выбран (по умолчанию Москва)'
    markup = quick_markup({'Изменить город': {'callback_data': 'settings:change'}})
    BO.send_message(chat_id, text=f'Настройки\nТвой город: {label}\nЧасовой пояс: {user_timezone(params)}', params=params, reply_markup=markup)
    PO.save_params(chat_id, params)


def is_city_search_message(message):
    if message.chat.type != 'private' or message.from_user.id not in CITY_SEARCHES:
        return False
    if (message.text or '').startswith('/'):
        CITY_SEARCHES.pop(message.from_user.id, None)
        return False
    return True


@bot.message_handler(content_types=['text', 'photo', 'sticker', 'document', 'voice', 'audio',
                                    'video', 'animation', 'contact', 'location', 'video_note', 'poll', 'dice'],
                     func=is_city_search_message)
def get_message_city_search(message):
    user_id = message.from_user.id
    params = PO.load_params(message.chat.id)
    state = CITY_SEARCHES[user_id]
    token = secrets.token_hex(4)
    state.update(token=token, candidates=[])
    candidates = search_cities(message.text) if message.text else []
    markup = types.InlineKeyboardMarkup()
    for city in candidates:
        city_id = str(city['geonameid'])
        state['candidates'].append(city_id)
        markup.add(types.InlineKeyboardButton(
            city_label(city),
            callback_data=f'settings:select:{token}:{city_id}',
        ))
    markup.add(types.InlineKeyboardButton('Отмена', callback_data=f'settings:cancel:{token}'))
    text = ('Выбери свой город или напиши другое название. Для уточнения можно добавить код страны и региона через запятую:'
            if candidates else 'Город не найден. Напиши другое название города текстом.')
    BO.send_message(message.chat.id, text=text, params=params, reply_markup=markup)
    PO.save_params(message.chat.id, params)


def register_bot_commands():
    bot.set_my_commands([
        types.BotCommand('start', 'Информация о боте'),
        types.BotCommand('settings', 'Настройки города'),
        types.BotCommand('timezone', 'Мой часовой пояс'),
        types.BotCommand('add_phrase', 'Добавить фразу'),
    ], scope=types.BotCommandScopeAllPrivateChats())
    bot.set_my_commands([
        types.BotCommand('ready_check', 'Проверка готовности'),
        types.BotCommand('ready_poll', 'Опрос готовности'),
        types.BotCommand('timezones', 'Часовые пояса участников'),
    ], scope=types.BotCommandScopeAllGroupChats())


def _coerce_chat_id(chat_id):
    try:
        return int(chat_id)
    except (TypeError, ValueError):
        return chat_id


def user_has_current_chat_access(user_id, chat_id):
    """Check current Telegram membership instead of trusting cached chat history."""
    try:
        member = bot.get_chat_member(_coerce_chat_id(chat_id), user_id)
    except Exception as e:
        logging.warning('Failed to verify user %s membership in chat %s: %s', user_id, chat_id, e)
        return False

    status = getattr(member, 'status', None)
    if status in ACTIVE_CHAT_MEMBER_STATUSES:
        return True
    if status == 'restricted':
        return bool(getattr(member, 'is_member', False))
    return False


def get_current_user_group_chats(user_id):
    user_group_chats = PO.get_user_group_chats(user_id)
    if not user_group_chats:
        return None

    current_group_chats = {}
    for chat_id, chat_name in user_group_chats.items():
        if user_has_current_chat_access(user_id, chat_id):
            current_group_chats[str(chat_id)] = chat_name
    return current_group_chats if current_group_chats else None


@bot.message_handler(commands=['start'], chat_types=['private'], func=lambda m: (time.time() - m.date <= 10))
def get_message_start(message):
    CITY_SEARCHES.pop(message.from_user.id, None)
    bot.clear_step_handler_by_chat_id(message.chat.id)
    # Track user in chat
    local_params = PO.load_params(message.chat.id)
    start_text = '''ДАУБИ БОТ 
Список команд:
    /start - вывести стартовое сообщение
    /ready_check - Провести проверку готовности (только в групповых чатах)
    /ready_poll - Проверка готовности с опросом "Буду играть сегодня?" (только в групповых чатах)
    /add_phrase - Добавить фразу (только в ЛС)
    /settings - выбрать свой город в меню (в ЛС)
    /timezone - посмотреть часовой пояс и выбрать город (в ЛС)
    /timezones - часовые пояса участников группы
'''
    markup = quick_markup({'Настройки': {'callback_data': 'settings:open'}})
    BO.send_message(message.chat.id, text=start_text, params=local_params, reply_markup=markup)
    PO.save_params(message.chat.id, local_params)

@bot.message_handler(commands=['add_phrase'], chat_types=['private'], func=lambda m: (time.time() - m.date <= 5))
def get_message_add_phrase(message):
    local_params = PO.load_params(message.chat.id)
    user_group_chats = get_current_user_group_chats(message.from_user.id)
    if not user_group_chats:
        BO.send_message(message.chat.id, text='Ошибка: ты не состоишь ни в одной группе, где работает бот. Фразы можно добавлять только в групповые чаты.', params=local_params)
        return
    BO.send_message(message.chat.id, text='''Ты можешь добавить новую фразу в генератор ответов. 
Фразы добавляются анонимно.''', params=local_params)
    markup = telebot.types.InlineKeyboardMarkup()
    for chat_id, chat_name in user_group_chats.items():
        callback_data = f"phrase_chat:{chat_id}"
        markup.add(telebot.types.InlineKeyboardButton(text=str(chat_name), callback_data=callback_data))
    BO.send_message(message.chat.id, text='Выбери группу для добавления фразы:', params=local_params, reply_markup=markup)
    
    PO.save_params(message.chat.id, local_params)

def handle_settings_interrupt(message):
    command = (message.text or '').split(maxsplit=1)
    command = command[0].split('@', 1)[0].lower() if command else ''
    if command == '/start':
        get_message_start(message)
        return True
    if command in {'/settings', '/city', '/timezone', '/cancel'}:
        get_message_settings(message)
        return True
    return False


def check_phrase(message, target_chat_id):
    if handle_settings_interrupt(message):
        return
    local_params = PO.load_params(message.chat.id)
    if message.text:
        phrase = message.text
        BO.send_message(message.chat.id, text=f'Добавить фразу? (Да/Нет): "{phrase}"', params=local_params)
        bot.register_next_step_handler(message, add_phrase, phrase=phrase, target_chat_id=target_chat_id)
        PO.save_params(message.chat.id, local_params)

def add_phrase(message, phrase, target_chat_id):
    if handle_settings_interrupt(message):
        return
    local_params = PO.load_params(message.chat.id)
    if message.text:
        answer = message.text.strip()
        if answer.lower() not in ['да', 'нет']:
            BO.send_message(message.chat.id, text='Я не понял твой ответ. Начни заново.', params=local_params)
        elif answer.lower() in ['нет']:
            BO.send_message(message.chat.id, text='Нет, так нет.', params=local_params)
        elif answer.lower() in ['да']:
            # Verify user still has access to the selected chat
            user_group_chats = get_current_user_group_chats(message.from_user.id)
            if (
                not user_group_chats
                or target_chat_id not in user_group_chats
                or not user_has_current_chat_access(message.from_user.id, target_chat_id)
            ):
                BO.send_message(message.chat.id, text='Ошибка: ты не состоишь в выбранной группе, где работает бот. Фразы можно добавлять только в групповые чаты.', params=local_params)
            else:
                BO.send_message(message.chat.id, text='ПОЕХАЛИ', params=local_params)
                result = PhO.add_phrase(phrase=phrase, chat_id=target_chat_id)
                BO.send_message(message.chat.id, text=result, params=local_params)
        else:
            raise ValueError('Cannot understand users answer')
    PO.save_params(message.chat.id, local_params)
    
@bot.message_handler(commands=['ready_check'], chat_types=['group', 'supergroup'], func=lambda m: (time.time() - m.date <= 10))
def get_message_readycheck(message):
    do_ready_check(message, with_poll=False)

@bot.message_handler(commands=['ready_poll'], chat_types=['group', 'supergroup'], func=lambda m: (time.time() - m.date <= 10))
def get_message_readypoll(message):
    do_ready_check(message, with_poll=True)

def do_ready_check(message, with_poll):
    '''Tag chat members; with_poll also posts a non-anonymous "will I play today" poll. Cooldown is shared by both commands.'''
    # Track user in chat
    PO.update_user_chat(message.from_user.id, message.chat.id, bot=bot)
    local_params = PO.load_params(message.chat.id)
    PO.track_chat_user(message.chat.id, message.from_user.id, local_params)
    readycheck_cd = config.param_value['readycheck_cd']
    
    LO.write_log(message.chat.id, 'Trying to perform a ready check')
    cur_time = time.time()
    prune_ready_poll_pins(bot, LO, message.chat.id, local_params, cur_time)
    LO.write_log(message.chat.id, local_params)
    time_diff = cur_time - local_params['last_ready_check']
    time_remain = readycheck_cd - time_diff
    on_cooldown = time_remain > 0
    if time_remain >= 60:
        text = f'Ready Check Cooldown: {int(time_remain / 60)} min'
    elif on_cooldown:
        text = f'Ready Check Cooldown: {int(time_remain)} sec'
    else:
        chat_members = []
        for member in bot.get_chat_administrators(message.chat.id):
            if not member.user.is_bot:
                if member.user.username:
                    chat_members.append(f'@{member.user.username}')
                else:
                    chat_members.append(f'<a href="tg://user?id={member.user.id}">{member.user.first_name}</a>')
        text = PhO.random_readycheck_phrase(chat_id=message.chat.id)
        text = f'{text} {" ".join(chat_members)}'
        local_params['last_ready_check'] = cur_time
        # text = f'Объявите время гейминга! {" ".join(chat_members)}'
    tag_message = BO.send_message(message.chat.id, text=text, params=local_params, parse_mode='HTML')
    if with_poll and not on_cooldown:
        LO.write_log(message.chat.id, 'Sending ready poll')
        # Failure here must not skip saving the cooldown below
        try:
            poll_message = bot.send_poll(
                message.chat.id,
                question=config.param_value['readypoll_question'],
                options=config.param_value['readypoll_options'],
                is_anonymous=False,
                allow_adding_options=True,
                reply_to_message_id=tag_message.message_id
            )
        except Exception as e:
            LO.write_log(message.chat.id, f'Failed to send ready poll: {e}')
        else:
            try:
                bot.pin_chat_message(
                    chat_id=message.chat.id,
                    message_id=poll_message.message_id,
                    disable_notification=True
                )
                local_params.setdefault('ready_poll_pins', []).append({
                    'message_id': poll_message.message_id,
                    'unpin_at': next_poll_unpin_time(time.time())
                })
            except Exception as e:
                LO.write_log(message.chat.id, f'Failed to pin ready poll: {e}')
    PO.save_params(message.chat.id, local_params)
    
#@bot.message_handler(commands=['looking_for_play', 'lfp'], chat_types=['group', 'supergroup'], func=lambda m: (time.time() - m.date <= 10))
def get_message_lfp(message):
    # Track user in chat
    PO.update_user_chat(message.from_user.id, message.chat.id, bot=bot)
    LO.write_log(chat_id=message.chat.id, text=f"LFP command received from user {message.from_user.id} ({getattr(message.from_user, 'username', None)})")
    local_params = PO.load_params(message.chat.id)
    PO.track_chat_user(message.chat.id, message.from_user.id, local_params)
    LO.write_log(chat_id=message.chat.id, text="Loaded local_params for LFP")
    lfp_prune_and_autoclose(bot, BO, PO, LO, message.chat.id, local_params, config.param_value)
    LO.write_log(chat_id=message.chat.id, text="Pruned and autoclosing expired LFP sessions if any")
    args_text = message.text.split(maxsplit=1)
    args_text = args_text[1] if len(args_text) > 1 else ''
    LO.write_log(chat_id=message.chat.id, text=f"Parsed args_text for LFP: '{args_text}'")
    target_ts, time_str, quorum = lfp_parse_time_and_quorum(args_text, time.time(), config.param_value)
    LO.write_log(chat_id=message.chat.id, text=f"lfp_parse_time_and_quorum result: target_ts={target_ts}, time_str={time_str}, quorum={quorum}")
    if target_ts is None:
        LO.write_log(chat_id=message.chat.id, text="LFP time parsing failed, sending usage hint")
        BO.send_message(message.chat.id, text=config.param_value['lfp_usage_hint'], params=local_params)
        PO.save_params(message.chat.id, local_params)
        return

    session = {
        'session_id': '',
        'chat_id': message.chat.id,
        'message_id': 0,
        'creator_id': message.from_user.id,
        'time_str': time_str,
        'time_ts': target_ts,
        'quorum': quorum,
        'created_ts': time.time(),
        'closed': False,
        'votes': {'yes':{}, 'no':{}, 'earlier':{}, 'later':{}}
    }
    LO.write_log(chat_id=message.chat.id, text=f"Created new LFP session: {session}")
    text = lfp_render_text(session)
    msg = BO.send_message(
        message.chat.id,
        text=text,
        params=local_params,
        parse_mode='HTML',
        reply_markup=lfp_build_keyboard(session, config.param_value)
    )
    LO.write_log(chat_id=message.chat.id, text=f"LFP message sent, message_id={msg.message_id}")
    session['message_id'] = msg.message_id
    session['session_id'] = f"{message.chat.id}_{msg.message_id}"
    # Rebuild keyboard with real session_id
    bot.edit_message_reply_markup(
        chat_id=message.chat.id,
        message_id=msg.message_id,
        reply_markup=lfp_build_keyboard(session, config.param_value)
    )
    LO.write_log(chat_id=message.chat.id, text=f"Edited message reply markup for LFP session_id={session['session_id']}")
    # Pin the vote message (may require admin rights)
    try:
        bot.pin_chat_message(chat_id=message.chat.id, message_id=msg.message_id, disable_notification=True)
        LO.write_log(chat_id=message.chat.id, text=f"Pinned LFP message_id={msg.message_id}")
    except Exception as e:
        LO.write_log(chat_id=message.chat.id, text=f"Failed to pin LFP message: {e}")
    # Save session
    if 'lfp_sessions' not in local_params:
        local_params['lfp_sessions'] = {}
    local_params['lfp_sessions'][session['session_id']] = session
    LO.write_log(chat_id=message.chat.id, text=f"Saved LFP session to local_params under session_id={session['session_id']}")
    PO.save_params(message.chat.id, local_params)
    LO.write_log(chat_id=message.chat.id, text="Params saved after LFP session creation")

@bot.message_handler(commands=['settings', 'city', 'timezone', 'cancel'], chat_types=['private'])
def get_message_settings(message):
    show_settings(message.chat.id, message.from_user.id)


@bot.message_handler(commands=['settings'], chat_types=['group', 'supergroup'])
def get_message_group_settings(message):
    PO.update_user_chat(message.from_user.id, message.chat.id)
    params = PO.load_params(message.chat.id)
    PO.track_chat_user(message.chat.id, message.from_user.id, params)
    BO.send_message(message.chat.id, text='Открой личный чат с ботом и выбери /settings в меню команд.', params=params)
    PO.save_params(message.chat.id, params)


@bot.callback_query_handler(func=lambda c: c.data and c.data.startswith('settings:'))
def handle_settings_callback(call):
    user_id = call.from_user.id
    message = call.message
    if not message or message.chat.type != 'private' or message.chat.id != user_id:
        bot.answer_callback_query(call.id, 'Открой настройки в личном чате с ботом.')
        return
    action = call.data.split(':')
    if action == ['settings', 'open']:
        bot.answer_callback_query(call.id)
        show_settings(message.chat.id, user_id)
        return
    if action == ['settings', 'change']:
        bot.clear_step_handler_by_chat_id(message.chat.id)
        token = secrets.token_hex(4)
        CITY_SEARCHES[user_id] = {'token': token, 'candidates': []}
        params = PO.load_params(message.chat.id)
        markup = quick_markup({'Отмена': {'callback_data': f'settings:cancel:{token}'}})
        bot.answer_callback_query(call.id)
        BO.send_message(message.chat.id, text='Напиши название своего города:', params=params, reply_markup=markup)
        PO.save_params(message.chat.id, params)
        return
    state = CITY_SEARCHES.get(user_id)
    if not state or len(action) < 3 or action[2] != state['token']:
        bot.answer_callback_query(call.id, 'Этот поиск уже закрыт. Открой /settings.')
        return
    if action[1] == 'cancel':
        bot.answer_callback_query(call.id)
        show_settings(message.chat.id, user_id)
        return
    if action[1] != 'select' or len(action) != 4 or action[3] not in state['candidates']:
        bot.answer_callback_query(call.id, 'Выбери город из результатов поиска.')
        return
    city = get_city(action[3])
    if not city:
        bot.answer_callback_query(call.id, 'Город не найден. Повтори поиск.')
        return
    params = PO.load_params(message.chat.id)
    params.update(city_id=str(city['geonameid']), city=city['name'], timezone=city['timezone'])
    PO.save_params(message.chat.id, params)
    for chat_id in params.get('chats', {}):
        PO.register_chat_user(chat_id, user_id)
    bot.answer_callback_query(call.id, 'Город сохранён')
    show_settings(message.chat.id, user_id)


@bot.message_handler(commands=['timezones'], chat_types=['group', 'supergroup'])
def get_message_timezones(message):
    PO.update_user_chat(message.from_user.id, message.chat.id)
    params = PO.load_params(message.chat.id)
    PO.track_chat_user(message.chat.id, message.from_user.id, params)
    zones, _ = PO.get_chat_time_preferences(message.chat.id, params)
    text = 'Часовые пояса участников: ' + ', '.join(zones)
    if len(message.text.split(maxsplit=1)) > 1:
        text += '\nСписок собирается по городам участников. Выбери свой город в /settings в ЛС.'
    for start in range(0, len(text), 4000):
        BO.send_message(message.chat.id, text=text[start:start + 4000], params=params)
    PO.save_params(message.chat.id, params)


@bot.message_handler(chat_types=['group', 'supergroup'], content_types=['text'])
def get_message_group(message):
    is_fresh = time.time() - message.date <= 10
    try:
        chat_messages.append(message)
    except OSError:
        logging.exception('Failed to save message %s from chat %s', message.message_id, message.chat.id)
    if not is_fresh:
        return

    # Track user in chat
    PO.update_user_chat(message.from_user.id, message.chat.id, bot=bot)
    # Lazy auto-close expired LFP sessions on any group text
    local_params = PO.load_params(message.chat.id)
    if not getattr(message.from_user, 'is_bot', False):
        PO.track_chat_user(message.chat.id, message.from_user.id, local_params)
    prune_ready_poll_pins(bot, LO, message.chat.id, local_params, time.time())
    lfp_prune_and_autoclose(bot, BO, PO, LO, message.chat.id, local_params, config.param_value)
    PO.save_params(message.chat.id, local_params)
    # Reload to continue normal processing with freshest params
    local_params = PO.load_params(message.chat.id)
    excluded, is_reply = classify_message(message, BOT_USER_ID)
    conversion = None
    if not excluded and not message.text.startswith('/') and not getattr(message.from_user, 'is_bot', False):
        user_params = PO.load_user_params(message.from_user.id)
        zones, cities = PO.get_chat_time_preferences(message.chat.id, local_params)
        conversion = build_time_reply(
            message.text, user_timezone(user_params), zones,
            city_timezones=cities,
        )
        if conversion:
            for start in range(0, len(conversion), 4000):
                BO.send_message(message.chat.id, text=conversion[start:start + 4000], params=local_params,
                                reply_to_message_id=message.message_id)
    if not excluded and conversion is None:
        should_respond, reason, phrase = PhO.decide_free_speech(
            message.text, message.chat.id, is_reply=is_reply
        )
        if should_respond:
            reply_options = {'reply_to_message_id': message.id} if is_reply or reason.startswith('tfidf_') else {}
            BO.send_message(message.chat.id, text=phrase, params=local_params,
                            sleep=0.5, **reply_options)

    local_params['last_time_message_received'] = time.time()
    PO.save_params(message.chat.id, local_params)

@bot.callback_query_handler(func=lambda c: c.data and c.data.startswith('phrase_chat:'))
def handle_phrase_chat_selection(call):
    """Handle chat selection callback when adding a phrase"""
    # Track user in chat
    chat_id = call.message.chat.id
    local_params = PO.load_params(chat_id)
    
    # Parse callback data: phrase_chat:<target_chat_id>
    data = call.data.split(':')
    if len(data) != 2:
        bot.answer_callback_query(call.id, 'Техническая ошибка')
        return
    
    target_chat_id = data[1]
    
    # Verify user has access to this chat
    user_group_chats = get_current_user_group_chats(call.from_user.id)
    if (
        not user_group_chats
        or target_chat_id not in user_group_chats
        or not user_has_current_chat_access(call.from_user.id, target_chat_id)
    ):
        bot.answer_callback_query(call.id, 'Ошибка: нет доступа к этой группе')
        return
    
    # Answer the callback query
    bot.answer_callback_query(call.id, f'Выбрана группа: {target_chat_id}')
    
    # Edit the message to show selection
    bot.delete_message(chat_id=chat_id, message_id=call.message.message_id)
    
    # Request phrase input
    BO.send_message(chat_id, text='Введи фразу для добавления:', params=local_params)
    bot.register_next_step_handler(call.message, check_phrase, target_chat_id=target_chat_id)
    PO.save_params(chat_id, local_params)

@bot.callback_query_handler(func=lambda c: c.data and c.data.startswith(config.param_value['lfp_callback_prefix']+':'))
def handle_lfp_callback(call):
    # Track user in chat
    PO.update_user_chat(call.from_user.id, call.message.chat.id, bot=bot)
    chat_id = call.message.chat.id
    local_params = PO.load_params(chat_id)
    PO.track_chat_user(chat_id, call.from_user.id, local_params)
    lfp_prune_and_autoclose(bot, BO, PO, LO, chat_id, local_params, config.param_value)
    data = call.data.split(':')
    if len(data) != 3:
        bot.answer_callback_query(call.id, 'Ошибка')
        return
    _, action, session_id = data
    sessions = local_params.get('lfp_sessions', {})
    session = sessions.get(session_id)
    if not session:
        bot.answer_callback_query(call.id, 'Сессия не найдена')
        return
    if session.get('closed'):
        bot.answer_callback_query(call.id, 'Сессия закрыта')
        return
    # Auto-close if time passed
    if session['time_ts'] <= time.time():
        session['closed'] = True
        sessions[session_id] = session
        bot.edit_message_reply_markup(chat_id=chat_id, message_id=session['message_id'], reply_markup=None)
        bot.unpin_chat_message(chat_id=chat_id, message_id=session['message_id'])
        lfp_post_summary(BO, PO, LO, chat_id, session)
        local_params['lfp_sessions'] = sessions
        PO.save_params(chat_id, local_params)
        bot.answer_callback_query(call.id, 'Сессия закрыта')
        return

    user_tag = lfp_update_vote(session, call.from_user)
    if action == 'yes':
        session['votes']['yes'][call.from_user.id] = user_tag
        bot.answer_callback_query(call.id, 'Голос учтён')
    elif action == 'no':
        session['votes']['no'][call.from_user.id] = user_tag
        bot.answer_callback_query(call.id, 'Голос учтён')
    elif action == 'earlier':
        session['votes']['earlier'][call.from_user.id] = user_tag
        bot.answer_callback_query(call.id, 'Голос учтён')
    elif action == 'later':
        session['votes']['later'][call.from_user.id] = user_tag
        bot.answer_callback_query(call.id, 'Голос учтён')
    elif action == 'close':
        session['closed'] = True
        bot.edit_message_reply_markup(chat_id=chat_id, message_id=session['message_id'], reply_markup=None)
        bot.unpin_chat_message(chat_id=chat_id, message_id=session['message_id'])
        lfp_post_summary(BO, PO, LO, chat_id, session)
        bot.answer_callback_query(call.id, 'Закрыто')
    else:
        bot.answer_callback_query(call.id, 'Неизвестное действие')
    # Update rendered text
    bot.edit_message_text(lfp_render_text(session), chat_id=chat_id, message_id=session['message_id'], parse_mode='HTML', reply_markup=lfp_build_keyboard(session, config.param_value) if not session['closed'] else None)
    # Persist
    sessions[session_id] = session
    local_params['lfp_sessions'] = sessions
    PO.save_params(chat_id, local_params)
        
if __name__ == '__main__':
    logging.info('Start the bot')
    try:
        register_bot_commands()
    except Exception:
        logging.exception('Cannot update bot command menu')
    bot.polling(none_stop=True, interval=1) #обязательная для работы бота
