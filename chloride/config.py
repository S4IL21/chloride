from pydantic import BaseModel, ConfigDict, Field
from pathlib import Path
from typing import *
import yaml, logging, re

logger = logging.getLogger(__name__)

TOOL_GROUPS = {
    'web':            ['duckduckgo_search', 'web_fetch', 'native_web_search', 'native_web_fetch', 'browse_page', 'browse_screenshot', 'browse_click'],
    'media':          ['analyse_file', 'generate_image', 'edit_image'],
    'discord':        ['get_user_info', 'search_discord'],
    'discord:admin':  [],
    'discord:channels': ['list_guild_channels', 'create_guild_channel', 'edit_guild_channel', 'delete_guild_channel'],
    'reminders':      ['add_reminder', 'list_reminders', 'edit_reminder', 'remove_reminder'],
    'planning':       ['write_plan', 'read_plan', 'add_task', 'update_task_status', 'update_task_statuses', 'remove_task', 'add_subtask', 'set_dependency', 'get_available_tasks', 'delegate_task'],
    'bot_admin':      [
                        'read_file', 'write_file', 'edit_file', 'list_files', 'grep', 'attach_file', # filesystem
                        'shell', 'run_shell', 'run_code', 'trigger_reboot', # code execution
                        'create_service', 'list_services', 'service_status', 'stop_service', 'restart_service', 'remove_service', # services
                        'author_capability', 'list_authored_capabilities', 'disable_authored_capability', 'read_pyai_docs', # capability writing
                        'set_automation', 'cancel_automation', 'list_automations', # automations
                        'timeout_user', 'ban_user', 'unban_user', 'cancel_timeout', # moderation (bot-level bans, not Discord bans)
                      ],
    'memory:admin':   ['read_memory', 'search_memory', 'write_memory', 'delete_memory'],
}

_UNITS = {
    'seconds': 1, 'second': 1, 'secs': 1, 'sec': 1, 's': 1,
    'minutes': 60, 'minute': 60, 'mins': 60, 'min': 60, 'm': 60,
    'hours': 3600, 'hour': 3600, 'hrs': 3600, 'hr': 3600, 'h': 3600,
    'days': 86400, 'day': 86400, 'd': 86400,
}

def parse_limit(limit: str) -> tuple[int, int]:
    if not isinstance(limit, str):
        raise ValueError(f"Invalid rate limit: {limit!r}")

    count_part, sep, period = limit.replace(' per ', '/').partition('/')
    if not sep:
        raise ValueError(f"Invalid rate limit: {limit!r} (expected a form like '5/m' or '10 per 30s')")

    try:
        count = int(count_part.strip())
    except ValueError:
        raise ValueError(f"Invalid rate limit count: {count_part.strip()!r}") from None

    match = re.fullmatch(r'(\d+)?\s*([a-z]+)', period.strip().lower())
    if not match:
        raise ValueError(f"Invalid rate limit period: {period.strip()!r}")

    multiplier = int(match.group(1) or 1)
    unit = match.group(2)
    if unit not in _UNITS:
        raise ValueError(f"Invalid rate limit unit: {unit!r} (expected one of s, m, h, d or their full names)")
    if count <= 0 or multiplier <= 0:
        raise ValueError("Rate limit count and period must be positive")

    return count, multiplier * _UNITS[unit]

class Tier(BaseModel):
    model_config = ConfigDict(extra='forbid')

    allowed_roles_or_user_ids: Optional[List[int]] = None
    allowed_tools: List[str] = Field(default_factory=list)
    allow_chat: bool = True
    allow_ping_everyone: bool = False
    ratelimit: Optional[str] = None

    def can_use_tool(self, tool_name: str) -> bool:
        if tool_name in ('read_tool_result',): return True # always allowed

        kanuze = False # kanuze = can use. get it? no? ok..

        for rule in self.allowed_tools:
            neg = rule.startswith('!')
            body = rule[1:] if neg else rule
            if body == '*': # wildcard, match all
                match = True # don't return yet, there could be a neg of this underneath
            elif body.startswith('@'): # group
                match = tool_name in TOOL_GROUPS.get(body[1:], ())
            else:
                match = body == tool_name

            if match:
                kanuze = not neg

        return kanuze

    def parsed_ratelimit(self) -> Optional[tuple[int, int]]:
        return parse_limit(self.ratelimit) if self.ratelimit else None


class Config(BaseModel):
    model_config = ConfigDict(extra='forbid')

    DISCORD_TOKEN: Optional[str] = None
    DISCORD_PREFIX: str | List[str] = '-- '
    RESPOND_TO_BOTS: bool = False  # If True, respond to other bots when they ping this bot
    SHOW_TIME_TAKEN: bool = True  # Include elapsed time in assistant response footers
    TIERS: Optional[Dict[str, Tier]] = None

    @property
    def prefixes(self) -> tuple[str, ...]:
        """Return prefixes as a tuple for use with str.startswith()."""
        if isinstance(self.DISCORD_PREFIX, list):
            return tuple(self.DISCORD_PREFIX)
        return (self.DISCORD_PREFIX,)

    AI_MODEL_NAME: str
    AI_API_KEY: Optional[str] = None
    AI_OPENAI_RESPONSES_COMPATIBLE_BASE_URL: Optional[str] = None
    AI_OPENAI_COMPATIBLE_BASE_URL: Optional[str] = None
    AI_ANTHROPIC_COMPATIBLE_BASE_URL: Optional[str] = None
    AI_EXTRA_CONTEXT_PATH: str = 'config.md.j2'
    AI_EXTRA_CONFIG: dict[str, Any] = Field(default_factory=dict)

    IMAGE_GENERATION_BASE_URL: Optional[str] = None
    IMAGE_GENERATION_API_KEY: Optional[str] = None
    IMAGE_GENERATION_MODEL: str = 'gpt-image-1'

    DB_PATH: str = 'sqlite:///memory.db'

    def resolve_tier(self, user_id: int, role_ids: Optional[Iterable[int]] = None) -> Tier:
        if not self.TIERS: return Tier()

        candidate_ids = {user_id, *(role_ids or [])}

        for name, tier in self.TIERS.items():
            if name == 'default':
                continue
            ids = tier.allowed_roles_or_user_ids
            if ids and candidate_ids.intersection(ids):
                return tier

        return self.TIERS.get('default') or Tier()



def load_config(path: str | Path = 'config.yaml') -> Config:
    logger.debug("Loading config from %s", path)

    path = Path(path)

    if not path.exists():
        raise FileNotFoundError(f"'{path}' does not exist. Please created it and add the required fields. Quickstart: `chloride create {path.parent}`")

    config = Config.model_validate(yaml.safe_load(path.read_text()))
    if config.AI_EXTRA_CONTEXT_PATH:
        root = path.resolve().parent
        context_path = (root / config.AI_EXTRA_CONTEXT_PATH).resolve()
        if root != context_path and root not in context_path.parents:
            raise ValueError("AI_EXTRA_CONTEXT_PATH must stay inside the workspace")
        if not context_path.is_file():
            raise FileNotFoundError(f"Extra context file does not exist: {context_path}")

    return config
