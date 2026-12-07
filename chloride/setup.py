"""
Per-server setup wizard and settings management for Chloride.
"""

import discord
from discord import ui
from sqlmodel import Session
from typing import Optional, Callable, Awaitable
import logging

from .history import GuildSettings

logger = logging.getLogger(__name__)


# Default values for new servers
# NOTE: Bot admin access is NOT per-server — it's controlled globally via config.yaml
# Servers cannot grant themselves elevated bot permissions
DEFAULTS = {
    'public_role_id': None,           # None = use @everyone
    'always_reply_channel_id': None,
    'bot_channel_ids': None,          # None = all channels, else JSON list
    'prefix': None,                   # None = use global default
    'language': 'en',
    'rate_limit': None,               # None = use global default, e.g. "5/m"
    'disabled_commands': None,        # JSON list of command names
    'log_channel_id': None,
    'welcome_channel_id': None,
    'welcome_message': None,
    'goodbye_message': None,
    'auto_mod_enabled': False,
    'history_retention_days': None,   # None = forever
    'embed_responses': True,
    'show_typing': True,
    'delete_command_messages': False,
}


SETTING_DESCRIPTIONS = {
    'public_role_id': 'Role that determines "public" channels for shared history (default: @everyone)',
    'always_reply_channel_id': 'Channel where the bot responds to every message',
    'bot_channel_ids': 'Restrict bot to these channels only (empty = all channels)',
    'prefix': 'Custom command prefix for this server',
    'language': 'Bot response language',
    'rate_limit': 'Rate limit for users (e.g. "5/m" = 5 per minute)',
    'disabled_commands': 'Commands disabled in this server',
    'log_channel_id': 'Channel for bot action logs',
    'welcome_channel_id': 'Channel for welcome messages',
    'welcome_message': 'Message sent when a member joins (use {user} for mention)',
    'goodbye_message': 'Message sent when a member leaves (use {user} for name)',
    'auto_mod_enabled': 'Enable automatic content moderation',
    'history_retention_days': 'Days to keep conversation history (empty = forever)',
    'embed_responses': 'Use rich embeds for responses',
    'show_typing': 'Show typing indicator while processing',
    'delete_command_messages': 'Delete user command messages after processing',
}


SETUP_STEPS = [
    {
        'id': 'welcome',
        'title': '👋 Welcome to Chloride Setup',
        'description': 'Let\'s configure the bot for your server. You can change any of these settings later with `/settings`.',
        'type': 'info',
    },
    {
        'id': 'public_role',
        'title': '🔓 Public Role',
        'description': 'Which role should determine if a channel is "public"?\n\nChannels viewable by this role will share conversation history across the server. Private channels will keep their history isolated.',
        'type': 'role',
        'setting': 'public_role_id',
        'optional': True,
        'default_label': '@everyone (default)',
    },

    {
        'id': 'always_reply',
        'title': '💬 Always-Reply Channel',
        'description': 'Should the bot automatically respond to every message in a specific channel?\n\nUseful for dedicated AI chat channels.',
        'type': 'channel',
        'setting': 'always_reply_channel_id',
        'optional': True,
        'default_label': 'Disabled (default)',
    },
    {
        'id': 'bot_channels',
        'title': '📍 Restrict to Channels',
        'description': 'Should the bot only work in specific channels?\n\nLeave empty to allow the bot everywhere.',
        'type': 'channels',
        'setting': 'bot_channel_ids',
        'optional': True,
        'default_label': 'All channels (default)',
    },
    {
        'id': 'prefix',
        'title': '⌨️ Command Prefix',
        'description': 'Set a custom prefix for text commands in this server.\n\nExample: `!` or `?` or `chloride `',
        'type': 'text',
        'setting': 'prefix',
        'optional': True,
        'placeholder': 'Leave empty for default',
        'max_length': 10,
    },
    {
        'id': 'language',
        'title': '🌐 Language',
        'description': 'What language should the bot respond in?',
        'type': 'select',
        'setting': 'language',
        'options': [
            ('en', '🇺🇸 English'),
            ('es', '🇪🇸 Español'),
            ('fr', '🇫🇷 Français'),
            ('de', '🇩🇪 Deutsch'),
            ('pt', '🇧🇷 Português'),
            ('ja', '🇯🇵 日本語'),
            ('zh', '🇨🇳 中文'),
            ('ko', '🇰🇷 한국어'),
            ('ru', '🇷🇺 Русский'),
            ('ar', '🇸🇦 العربية'),
        ],
    },
    {
        'id': 'rate_limit',
        'title': '⏱️ Rate Limiting',
        'description': 'Limit how often users can interact with the bot.\n\nFormat: `number/unit` (e.g. `5/m` = 5 per minute, `10/h` = 10 per hour)',
        'type': 'text',
        'setting': 'rate_limit',
        'optional': True,
        'placeholder': 'e.g. 5/m or 10/h',
        'max_length': 10,
    },
    {
        'id': 'log_channel',
        'title': '📋 Log Channel',
        'description': 'Where should the bot log its actions?\n\nUseful for moderation and debugging.',
        'type': 'channel',
        'setting': 'log_channel_id',
        'optional': True,
        'default_label': 'Disabled (default)',
    },
    {
        'id': 'welcome_config',
        'title': '👋 Welcome Messages',
        'description': 'Set up automatic welcome messages for new members.',
        'type': 'welcome_config',
        'settings': ['welcome_channel_id', 'welcome_message'],
        'optional': True,
    },
    {
        'id': 'behavior',
        'title': '⚙️ Bot Behavior',
        'description': 'Configure how the bot behaves.',
        'type': 'toggles',
        'settings': [
            ('embed_responses', 'Use rich embeds for responses'),
            ('show_typing', 'Show typing indicator while processing'),
            ('delete_command_messages', 'Delete command messages after processing'),
            ('auto_mod_enabled', 'Enable automatic content moderation'),
        ],
    },
    {
        'id': 'done',
        'title': '✅ Setup Complete',
        'description': 'Your server is now configured! You can change these settings anytime with `/settings`.',
        'type': 'info',
    },
]


class SetupWizard(ui.View):
    """Interactive setup wizard with step-by-step configuration."""
    
    def __init__(self, guild: discord.Guild, engine, user: discord.User, timeout: float = 300):
        super().__init__(timeout=timeout)
        self.guild = guild
        self.engine = engine
        self.user = user
        self.step_index = 0
        self.settings: dict = {}
        self._load_current_settings()
        self._update_view()
    
    def _load_current_settings(self):
        """Load existing settings or defaults."""
        with Session(self.engine) as session:
            existing = session.get(GuildSettings, self.guild.id)
            if existing:
                for key in DEFAULTS:
                    self.settings[key] = getattr(existing, key, DEFAULTS[key])
            else:
                self.settings = DEFAULTS.copy()
    
    def _save_settings(self, mark_complete: bool = True):
        """Save current settings to database."""
        with Session(self.engine) as session:
            settings = session.get(GuildSettings, self.guild.id) or GuildSettings(guild_id=self.guild.id)
            for key, value in self.settings.items():
                if hasattr(settings, key):
                    setattr(settings, key, value)
            if mark_complete:
                settings.setup_complete = True
            session.add(settings)
            session.commit()
        logger.info("Settings saved for guild=%s by user=%s (complete=%s)", self.guild.id, self.user.id, mark_complete)
    
    @property
    def current_step(self) -> dict:
        return SETUP_STEPS[self.step_index]
    
    def _update_view(self):
        """Update buttons and components for current step."""
        self.clear_items()
        step = self.current_step
        
        # Add step-specific components
        if step['type'] == 'role':
            self.add_item(RoleSelect(
                setting=step['setting'],
                optional=step.get('optional', False),
                default_label=step.get('default_label'),
            ))
        elif step['type'] == 'channel':
            self.add_item(ChannelSelect(
                setting=step['setting'],
                optional=step.get('optional', False),
                default_label=step.get('default_label'),
            ))
        elif step['type'] == 'channels':
            self.add_item(MultiChannelSelect(
                setting=step['setting'],
                optional=step.get('optional', False),
            ))
        elif step['type'] == 'select':
            self.add_item(OptionSelect(
                setting=step['setting'],
                options=step['options'],
            ))
        elif step['type'] == 'text':
            self.add_item(TextInputButton(
                setting=step['setting'],
                placeholder=step.get('placeholder', ''),
                max_length=step.get('max_length', 100),
                optional=step.get('optional', False),
            ))
        elif step['type'] == 'toggles':
            for setting, label in step['settings']:
                self.add_item(ToggleButton(setting=setting, label=label, current=self.settings.get(setting, False)))
        elif step['type'] == 'welcome_config':
            self.add_item(WelcomeConfigButton())
        
        # Navigation buttons
        if self.step_index > 0:
            self.add_item(BackButton())
        
        if self.step_index < len(SETUP_STEPS) - 1:
            self.add_item(NextButton())
            self.add_item(SkipButton())
        else:
            self.add_item(FinishButton())
    
    def build_embed(self) -> discord.Embed:
        """Build embed for current step."""
        step = self.current_step
        embed = discord.Embed(
            title=step['title'],
            description=step['description'],
            color=discord.Color.blurple(),
        )
        embed.set_footer(text=f"Step {self.step_index + 1} of {len(SETUP_STEPS)}")
        
        # Show current value if applicable
        if 'setting' in step:
            current = self.settings.get(step['setting'])
            if current is not None:
                if step['type'] == 'role':
                    role = self.guild.get_role(current)
                    embed.add_field(name="Current", value=role.mention if role else f"Unknown ({current})", inline=False)
                elif step['type'] == 'channel':
                    channel = self.guild.get_channel(current)
                    embed.add_field(name="Current", value=channel.mention if channel else f"Unknown ({current})", inline=False)
                else:
                    embed.add_field(name="Current", value=str(current), inline=False)
        
        return embed
    
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user.id:
            await interaction.response.send_message("Only the person who started setup can use this.", ephemeral=True)
            return False
        return True


class RoleSelect(ui.RoleSelect):
    def __init__(self, setting: str, optional: bool = False, default_label: str = None):
        super().__init__(placeholder="Select a role...", min_values=0 if optional else 1, max_values=1)
        self.setting = setting
        self.default_label = default_label
    
    async def callback(self, interaction: discord.Interaction):
        view: SetupWizard = self.view
        if self.values:
            view.settings[self.setting] = self.values[0].id
        else:
            view.settings[self.setting] = None
        await interaction.response.defer()


class ChannelSelect(ui.ChannelSelect):
    def __init__(self, setting: str, optional: bool = False, default_label: str = None):
        super().__init__(
            placeholder="Select a channel...",
            min_values=0 if optional else 1,
            max_values=1,
            channel_types=[discord.ChannelType.text],
        )
        self.setting = setting
        self.default_label = default_label
    
    async def callback(self, interaction: discord.Interaction):
        view: SetupWizard = self.view
        if self.values:
            view.settings[self.setting] = self.values[0].id
        else:
            view.settings[self.setting] = None
        await interaction.response.defer()


class MultiChannelSelect(ui.ChannelSelect):
    def __init__(self, setting: str, optional: bool = False):
        super().__init__(
            placeholder="Select channels...",
            min_values=0 if optional else 1,
            max_values=25,
            channel_types=[discord.ChannelType.text],
        )
        self.setting = setting
    
    async def callback(self, interaction: discord.Interaction):
        view: SetupWizard = self.view
        if self.values:
            import json
            view.settings[self.setting] = json.dumps([ch.id for ch in self.values])
        else:
            view.settings[self.setting] = None
        await interaction.response.defer()


class OptionSelect(ui.Select):
    def __init__(self, setting: str, options: list[tuple[str, str]]):
        super().__init__(
            placeholder="Select an option...",
            options=[discord.SelectOption(value=val, label=label) for val, label in options],
        )
        self.setting = setting
    
    async def callback(self, interaction: discord.Interaction):
        view: SetupWizard = self.view
        view.settings[self.setting] = self.values[0]
        await interaction.response.defer()


class ToggleButton(ui.Button):
    def __init__(self, setting: str, label: str, current: bool):
        emoji = "✅" if current else "❌"
        style = discord.ButtonStyle.success if current else discord.ButtonStyle.secondary
        super().__init__(style=style, label=label, emoji=emoji)
        self.setting = setting
        self.current = current
    
    async def callback(self, interaction: discord.Interaction):
        view: SetupWizard = self.view
        self.current = not self.current
        view.settings[self.setting] = self.current
        self.emoji = "✅" if self.current else "❌"
        self.style = discord.ButtonStyle.success if self.current else discord.ButtonStyle.secondary
        await interaction.response.edit_message(view=view)


class TextInputModal(ui.Modal):
    def __init__(self, setting: str, title: str, placeholder: str, max_length: int, callback: Callable):
        super().__init__(title=title)
        self.setting = setting
        self._callback = callback
        self.text_input = ui.TextInput(
            label="Value",
            placeholder=placeholder,
            max_length=max_length,
            required=False,
        )
        self.add_item(self.text_input)
    
    async def on_submit(self, interaction: discord.Interaction):
        await self._callback(interaction, self.setting, self.text_input.value or None)


class TextInputButton(ui.Button):
    def __init__(self, setting: str, placeholder: str, max_length: int, optional: bool):
        super().__init__(style=discord.ButtonStyle.primary, label="Set Value", emoji="✏️")
        self.setting = setting
        self.placeholder = placeholder
        self.max_length = max_length
    
    async def callback(self, interaction: discord.Interaction):
        view: SetupWizard = self.view
        step = view.current_step
        
        async def on_submit(inter: discord.Interaction, setting: str, value: Optional[str]):
            view.settings[setting] = value
            await inter.response.edit_message(embed=view.build_embed(), view=view)
        
        modal = TextInputModal(
            setting=self.setting,
            title=step['title'],
            placeholder=self.placeholder,
            max_length=self.max_length,
            callback=on_submit,
        )
        await interaction.response.send_modal(modal)


class WelcomeConfigButton(ui.Button):
    def __init__(self):
        super().__init__(style=discord.ButtonStyle.primary, label="Configure Welcome", emoji="👋")
    
    async def callback(self, interaction: discord.Interaction):
        view: SetupWizard = self.view
        
        class WelcomeModal(ui.Modal, title="Welcome Message Configuration"):
            message = ui.TextInput(
                label="Welcome Message",
                placeholder="Welcome {user} to the server!",
                style=discord.TextStyle.paragraph,
                max_length=1000,
                required=False,
            )
            
            async def on_submit(modal_self, inter: discord.Interaction):
                view.settings['welcome_message'] = modal_self.message.value or None
                await inter.response.defer()
        
        await interaction.response.send_modal(WelcomeModal())


class BackButton(ui.Button):
    def __init__(self):
        super().__init__(style=discord.ButtonStyle.secondary, label="Back", emoji="⬅️")
    
    async def callback(self, interaction: discord.Interaction):
        view: SetupWizard = self.view
        view.step_index = max(0, view.step_index - 1)
        view._update_view()
        await interaction.response.edit_message(embed=view.build_embed(), view=view)


class NextButton(ui.Button):
    def __init__(self):
        super().__init__(style=discord.ButtonStyle.primary, label="Next", emoji="➡️")
    
    async def callback(self, interaction: discord.Interaction):
        view: SetupWizard = self.view
        view.step_index = min(len(SETUP_STEPS) - 1, view.step_index + 1)
        view._update_view()
        await interaction.response.edit_message(embed=view.build_embed(), view=view)


class SkipButton(ui.Button):
    def __init__(self):
        super().__init__(style=discord.ButtonStyle.secondary, label="Skip", emoji="⏭️")
    
    async def callback(self, interaction: discord.Interaction):
        view: SetupWizard = self.view
        view.step_index = min(len(SETUP_STEPS) - 1, view.step_index + 1)
        view._update_view()
        await interaction.response.edit_message(embed=view.build_embed(), view=view)


class FinishButton(ui.Button):
    def __init__(self):
        super().__init__(style=discord.ButtonStyle.success, label="Finish Setup", emoji="✅")
    
    async def callback(self, interaction: discord.Interaction):
        view: SetupWizard = self.view
        view._save_settings()
        
        embed = discord.Embed(
            title="✅ Setup Complete!",
            description="Your server is now configured. Use `/settings` to change these options anytime.",
            color=discord.Color.green(),
        )
        
        # Summary
        summary_lines = []
        for key, value in view.settings.items():
            if value is not None and key in SETTING_DESCRIPTIONS:
                if key.endswith('_id') and isinstance(value, int):
                    if 'role' in key:
                        role = view.guild.get_role(value)
                        value = role.mention if role else f"Unknown ({value})"
                    elif 'channel' in key:
                        channel = view.guild.get_channel(value)
                        value = channel.mention if channel else f"Unknown ({value})"
                summary_lines.append(f"• **{key.replace('_', ' ').title()}**: {value}")
        
        if summary_lines:
            embed.add_field(name="Configured Settings", value="\n".join(summary_lines[:10]), inline=False)
        
        view.clear_items()
        view.stop()
        await interaction.response.edit_message(embed=embed, view=view)


class SettingsView(ui.View):
    """View for browsing and editing individual settings."""
    
    def __init__(self, guild: discord.Guild, engine, user: discord.User, timeout: float = 300):
        super().__init__(timeout=timeout)
        self.guild = guild
        self.engine = engine
        self.user = user
        self.settings: dict = {}
        self._load_settings()
        self._update_view()
    
    def _load_settings(self):
        with Session(self.engine) as session:
            existing = session.get(GuildSettings, self.guild.id)
            if existing:
                for key in DEFAULTS:
                    self.settings[key] = getattr(existing, key, DEFAULTS[key])
            else:
                self.settings = DEFAULTS.copy()
    
    def _update_view(self):
        self.clear_items()
        self.add_item(SettingsCategorySelect())
        self.add_item(RunSetupButton())
    
    def build_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title="⚙️ Server Settings",
            description="View and modify your server's Chloride configuration.",
            color=discord.Color.blurple(),
        )
        
        # Group settings by category
        # NOTE: Bot admin permissions are global (config.yaml), not per-server
        categories = {
            "🔐 History Sharing": ['public_role_id'],
            "💬 Channels": ['always_reply_channel_id', 'bot_channel_ids', 'log_channel_id'],
            "⌨️ Commands": ['prefix', 'disabled_commands', 'delete_command_messages'],
            "🌐 Localization": ['language'],
            "⏱️ Limits": ['rate_limit', 'history_retention_days'],
            "👋 Welcome/Goodbye": ['welcome_channel_id', 'welcome_message', 'goodbye_message'],
            "🤖 Behavior": ['embed_responses', 'show_typing', 'auto_mod_enabled'],
        }
        
        for category, keys in categories.items():
            lines = []
            for key in keys:
                value = self.settings.get(key)
                if value is None:
                    display = "*Not set*"
                elif key.endswith('_id') and isinstance(value, int):
                    if 'role' in key:
                        role = self.guild.get_role(value)
                        display = role.mention if role else f"Unknown"
                    elif 'channel' in key:
                        channel = self.guild.get_channel(value)
                        display = channel.mention if channel else f"Unknown"
                    else:
                        display = str(value)
                elif isinstance(value, bool):
                    display = "✅ Enabled" if value else "❌ Disabled"
                else:
                    display = str(value)[:50]
                
                label = key.replace('_id', '').replace('_', ' ').title()
                lines.append(f"**{label}**: {display}")
            
            embed.add_field(name=category, value="\n".join(lines), inline=True)
        
        return embed
    
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user.id:
            await interaction.response.send_message("Only the person who opened settings can use this.", ephemeral=True)
            return False
        return True


class SettingsCategorySelect(ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(value="permissions", label="🔐 Permissions", description="Roles and access control"),
            discord.SelectOption(value="channels", label="💬 Channels", description="Channel restrictions and logging"),
            discord.SelectOption(value="commands", label="⌨️ Commands", description="Prefix and command settings"),
            discord.SelectOption(value="limits", label="⏱️ Limits", description="Rate limits and retention"),
            discord.SelectOption(value="welcome", label="👋 Welcome", description="Join/leave messages"),
            discord.SelectOption(value="behavior", label="🤖 Behavior", description="Bot behavior options"),
        ]
        super().__init__(placeholder="Select a category to edit...", options=options)
    
    async def callback(self, interaction: discord.Interaction):
        # TODO: Show category-specific editing view
        await interaction.response.send_message(f"Editing **{self.values[0]}** settings coming soon! Use `/setup` to reconfigure.", ephemeral=True)


class RunSetupButton(ui.Button):
    def __init__(self):
        super().__init__(style=discord.ButtonStyle.primary, label="Run Setup Wizard", emoji="🔧")
    
    async def callback(self, interaction: discord.Interaction):
        view: SettingsView = self.view
        wizard = SetupWizard(view.guild, view.engine, view.user)
        await interaction.response.edit_message(embed=wizard.build_embed(), view=wizard)


def get_guild_settings(engine, guild_id: int) -> GuildSettings:
    """Get settings for a guild, creating defaults if needed."""
    with Session(engine) as session:
        settings = session.get(GuildSettings, guild_id)
        if settings is None:
            settings = GuildSettings(guild_id=guild_id)
            for key, value in DEFAULTS.items():
                if hasattr(settings, key):
                    setattr(settings, key, value)
            session.add(settings)
            session.commit()
            session.refresh(settings)
        return settings


def is_channel_allowed(engine, guild_id: int, channel_id: int) -> bool:
    """Check if the bot is allowed to respond in this channel."""
    settings = get_guild_settings(engine, guild_id)
    if settings.bot_channel_ids is None:
        return True
    import json
    try:
        allowed = json.loads(settings.bot_channel_ids)
        return channel_id in allowed
    except (json.JSONDecodeError, TypeError):
        return True
