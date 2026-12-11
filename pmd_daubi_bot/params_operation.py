import json
import os
import time
from copy import deepcopy
from pathlib import Path
from pmd_daubi_bot.time_conversion import DEFAULT_TIMEZONE
from pmd_daubi_bot.city_lookup import city_aliases, user_city

class ParamsOperations(object):
    def __init__(self, config):
        self.def_params = {'last_time_message_sent':0,
                          'last_time_message_received': 0,
                          'last_ready_check':0,
                          'ready_check_cd':config.param_value['readycheck_cd'],
                          'phrases':{},
                          # Active Looking For Play sessions per chat
                          'lfp_sessions':{}}
        self.config = config

    def load_params(self, chat_id):
        '''Load json with local parameters for the chat'''
        path = self.config.path
        param_dir = path['data_dir']
        param_name = f"{chat_id}.param"
        param_path = os.path.join(param_dir, param_name)
        if os.path.isfile(param_path):
            with open(param_path, 'r') as fp:
                params = json.load(fp)
            if not isinstance(params, dict):
                error_text = f'''Loaded params object has type {type(params)} instead of {type(dict)}
                                    Debug info:
                                    \tChat id: {chat_id}'''
                raise TypeError(error_text)
            params = self.check_params(params)
        else:
            params = deepcopy(self.def_params)
        return params

    def save_params(self, chat_id, params):
        '''Save json with local parameters for the chat'''
        if not isinstance(params, dict):
            error_text = f'''Params object has type {type(params)} instead of {type(dict)}
    Debug info:
    \tChat id: {chat_id}'''
    # \tChat name: {chat_id} # Will be added in future
            raise TypeError(error_text)
        param_dir = self.config.path['data_dir']
        param_name = f"{chat_id}.param"
        param_path = os.path.join(param_dir, param_name)
        with open(param_path, 'w') as fp:
            json.dump(params, fp)
    
    def check_params(self, params):
        def_params = self.def_params
        for k,v in def_params.items():
            if k not in params.keys():
                params[k] = deepcopy(v)
        return params
    
    def load_user_params(self, user_id):
        '''Load json with user-specific parameters'''
        path = self.config.path
        param_dir = path['data_dir']
        param_name = f"{user_id}.param"
        param_path = os.path.join(param_dir, param_name)
        if os.path.isfile(param_path):
            with open(param_path, 'r') as fp:
                user_params = json.load(fp)
            if not isinstance(user_params, dict):
                error_text = f'''Loaded user params object has type {type(user_params)} instead of {type(dict)}
                                    Debug info:
                                    \tUser id: {user_id}'''
                raise TypeError(error_text)
            # Migrate old format (chat_ids + chat_names) to new format (chats dict)
            if 'chat_ids' in user_params or 'chat_names' in user_params:
                chats = {}
                # Get existing chat_ids
                chat_ids = user_params.get('chat_ids', [])
                chat_names = user_params.get('chat_names', {})
                # Merge into new format
                for cid in chat_ids:
                    # Convert chat_id to int if it's in the list
                    cid_int = int(cid) if isinstance(cid, (str, int)) else cid
                    chats[cid_int] = chat_names.get(cid_int, chat_names.get(str(cid_int), str(cid_int)))
                user_params['chats'] = chats
                # Remove old keys
                user_params.pop('chat_ids', None)
                user_params.pop('chat_names', None)
            # Ensure chats dict exists
            if 'chats' not in user_params:
                user_params['chats'] = {}
        else:
            user_params = {'chats': {}}
        return user_params
    
    def save_user_params(self, user_id, user_params):
        '''Save json with user-specific parameters'''
        if not isinstance(user_params, dict):
            error_text = f'''User params object has type {type(user_params)} instead of {type(dict)}
    Debug info:
    \tUser id: {user_id}'''
            raise TypeError(error_text)
        param_dir = self.config.path['data_dir']
        param_name = f"{user_id}.param"
        param_path = os.path.join(param_dir, param_name)
        # Ensure directory exists
        os.makedirs(param_dir, exist_ok=True)
        with open(param_path, 'w') as fp:
            json.dump(user_params, fp)
    
    def update_user_chat(self, user_id, chat_id, bot=None):
        '''Update user's chats dictionary to include the given chat_id. Stores chat name if bot is provided or if not already stored.'''
        user_params = self.load_user_params(user_id)
        if 'chats' not in user_params:
            user_params['chats'] = {}
        
        # Get and store chat name if not already stored or if bot is provided (to update existing)
        if chat_id not in user_params['chats'] or bot is not None:
            if bot is not None:
                try:
                    chat_info = bot.get_chat(chat_id)
                    chat_name = getattr(chat_info, 'title', None) or getattr(chat_info, 'first_name', None) or str(chat_id)
                    user_params['chats'][chat_id] = chat_name
                except Exception:
                    # If we can't get chat info and name not stored, use chat_id as name
                    if chat_id not in user_params['chats']:
                        user_params['chats'][chat_id] = str(chat_id)
            else:
                # If bot not provided and chat not in dict, use chat_id as name
                user_params['chats'][chat_id] = str(chat_id)
        
        self.save_user_params(user_id, user_params)
    
    def get_user_group_chats(self, user_id):
        '''
        Get list of group chat IDs that the user belongs to.
        Returns list of chat_ids (all are assumed to be group/supergroup chats).
        '''
        user_params = self.load_user_params(user_id)
        chats = user_params.get('chats', {})
        return chats if chats else None

    def register_chat_user(self, chat_id, user_id):
        '''Keep the chat-side index in sync when a user/chat association is saved.'''
        if not str(chat_id).startswith('-'):
            return
        params = self.load_params(chat_id)
        if not params.get('timezone_users_indexed') or user_id not in params.get('timezone_user_ids', []):
            self.track_chat_user(chat_id, user_id, params)
            self.save_params(chat_id, params)

    def track_chat_user(self, chat_id, user_id, params):
        '''Remember observed users, bootstrapping old user/chat associations once.'''
        if not params.get('timezone_users_indexed'):
            users = list(params.get('timezone_user_ids', []))
            for entry in Path(self.config.path['data_dir']).glob('*.param'):
                if not entry.stem.isdigit() or int(entry.stem) <= 0:
                    continue
                try:
                    user = self.load_user_params(int(entry.stem))
                    if str(chat_id) in {str(cid) for cid in user['chats']}:
                        if int(entry.stem) not in users:
                            users.append(int(entry.stem))
                except (OSError, ValueError, TypeError):
                    continue
            params['timezone_user_ids'] = users
            params['timezone_users_indexed'] = True
        if user_id not in params['timezone_user_ids']:
            params['timezone_user_ids'].append(user_id)

    def get_chat_time_preferences(self, chat_id, params):
        '''Load current settings of users observed in this chat, without member APIs.'''
        zones, cities = [], {}
        for user_id in params.get('timezone_user_ids', []):
            user = self.load_user_params(user_id)
            selected = user_city(user)
            zone = selected['timezone'] if selected else DEFAULT_TIMEZONE
            if zone not in zones:
                zones.append(zone)
            for alias in city_aliases(selected) if selected else []:
                if alias in cities and cities[alias] != zone:
                    cities[alias] = None
                else:
                    cities[alias] = zone
        return zones or [DEFAULT_TIMEZONE], cities
