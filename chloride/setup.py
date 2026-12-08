"""
Per-server setup wizard and settings management.

This is for server admins adding a bot to their server - they may or may not
own/host the bot. Settings here are server-specific, not bot configuration.
"""

import json
import discord
from discord import ui
from sqlmodel import Session
from typing import Optional, Callable
import logging

from .history import GuildSettings

logger = logging.getLogger(__name__)


# Default values for new servers
# These are SERVER-specific settings, not bot config (that's in config.yaml)
DEFAULTS = {
    'public_role_id': None,           # None = use @everyone
    'always_reply_channel_ids': None, # JSON list of channel IDs, None = disabled
    'log_channel_id': None,
    'welcome_channel_id': None,
    'welcome_message': None,
    'goodbye_message': None,
}


SETTING_DESCRIPTIONS = {
    'public_role_id': 'Role that determines "public" channels for shared history (default: @everyone)',
    'always_reply_channel_ids': 'Channels where the bot responds to every message',
    'log_channel_id': 'Channel for moderation action logs',
    'welcome_channel_id': 'Channel for welcome messages',
    'welcome_message': 'Message sent when a member joins (use {user} for mention)',
    'goodbye_message': 'Message sent when a member leaves (use {user} for name)',
}


SETUP_STEPS = [
    {
        'id': 'welcome',
        'title': '👋 Welcome to Setup',
        'description': 'Let\'s configure the bot for your server.\n\nYou can change any of these settings later with `/settings`.',
        'type': 'info',
    },
    {
        'id': 'public_role',
        'title': '🔓 Public Role',
        'description': 'Which role determines if a channel is "public"?\n\nChannels viewable by this role will share conversation history across the server. Private channels keep their history isolated.\n\n**Select @everyone** to use the default Discord behavior, or choose a specific role (like @Verified or @Member).',
        'type': 'public_role',
        'setting': 'public_role_id',
        'optional': True,
    },
    {
        'id': 'always_reply',
        'title': '💬 Always-Reply Channels',
        'description': 'Should the bot automatically respond to **every message** in specific channels?\n\nUseful for dedicated AI chat channels. You can select multiple channels.',
        'type': 'multi_channel',
        'setting': 'always_reply_channel_ids',
        'optional': True,
    },
    {
        'id': 'log_channel',
        'title': '📋 Moderation Log Channel',
        'description': 'Where should the bot log moderation actions?\n\nThis includes kicks, bans, timeouts, warnings, etc.',
        'type': 'channel',
        'setting': 'log_channel_id',
        'optional': True,
    },
    {
        'id': 'welcome_config',
        'title': '👋 Welcome Messages',
        'description': 'Set up automatic welcome/goodbye messages for members.',
        'type': 'welcome_config',
        'optional': True,
    },
    {
        'id': 'done',
        'title': '✅ Setup Complete',
        'description': 'Your server is now configured!\n\nUse `/settings` to change these options anytime.',
        'type': 'info',
    },
]


class PublicRoleSelect(ui.Select):
    """Special select for public role that includes @everyone option."""
    
    def __init__(self, guild: discord.Guild, setting: str):
        self.setting = setting
        self.guild = guild
        
        options = [
            discord.SelectOption(
                value="everyone",
                label="@everyone (default)",
                description="Anyone who can see a channel shares its history",
                emoji="🌐",
                default=True,
            ),
        ]
        
        # Filter out bot-managed and integration roles, then take up to 24 (Discord limit is 25 options)
        valid_roles = [
            role for role in guild.roles[1:]  # Skip @everyone (index 0)
            if not role.is_bot_managed() and not role.is_integration()
        ]
        # Sort by position (highest first) and take top 24
        for role in sorted(valid_roles, key=lambda r: r.position, reverse=True)[:24]:
            options.append(discord.SelectOption(
                value=str(role.id),
                label=f"@{role.name}"[:100],
                description=f"{len(role.members)} members" if hasattr(role, 'members') else None,
            ))
        
        super().__init__(
            placeholder="Select a role...",
            options=options,
            min_values=1,
            max_values=1,
        )
    
    async def callback(self, interaction: discord.Interaction):
        view: SetupWizard = self.view
        value = self.values[0]
        if value == "everyone":
            view.settings[self.setting] = None  # None means @everyone
        else:
            view.settings[self.setting] = int(value)
        await interaction.response.defer()


class MultiChannelSelect(ui.ChannelSelect):
    """Select multiple channels for always-reply."""
    
    def __init__(self, setting: str):
        super().__init__(
            placeholder="Select channels (optional)...",
            min_values=0,
            max_values=25,
            channel_types=[discord.ChannelType.text, discord.ChannelType.voice],
        )
        self.setting = setting
    
    async def callback(self, interaction: discord.Interaction):
        view: SetupWizard = self.view
        if self.values:
            view.settings[self.setting] = json.dumps([ch.id for ch in self.values])
        else:
            view.settings[self.setting] = None
        await interaction.response.defer()


class ChannelSelect(ui.ChannelSelect):
    """Select a single channel."""
    
    def __init__(self, setting: str):
        super().__init__(
            placeholder="Select a channel (optional)...",
            min_values=0,
            max_values=1,
            channel_types=[discord.ChannelType.text],
        )
        self.setting = setting
    
    async def callback(self, interaction: discord.Interaction):
        view: SetupWizard = self.view
        if self.values:
            view.settings[self.setting] = self.values[0].id
        else:
            view.settings[self.setting] = None
        await interaction.response.defer()


class WelcomeConfigButton(ui.Button):
    def __init__(self):
        super().__init__(style=discord.ButtonStyle.primary, label="Configure Messages", emoji="✏️")
    
    async def callback(self, interaction: discord.Interaction):
        view: SetupWizard = self.view
        
        class WelcomeModal(ui.Modal, title="Welcome & Goodbye Messages"):
            welcome_channel = ui.TextInput(
                label="Welcome Channel ID (optional)",
                placeholder="Right-click channel → Copy ID",
                required=False,
                max_length=20,
            )
            welcome_msg = ui.TextInput(
                label="Welcome Message (use {user} for mention)",
                placeholder="Welcome {user} to the server! 🎉",
                style=discord.TextStyle.paragraph,
                max_length=1000,
                required=False,
            )
            goodbye_msg = ui.TextInput(
                label="Goodbye Message (use {user} for name)",
                placeholder="{user} has left the server.",
                style=discord.TextStyle.paragraph,
                max_length=1000,
                required=False,
            )
            
            async def on_submit(modal_self, inter: discord.Interaction):
                if modal_self.welcome_channel.value:
                    try:
                        view.settings['welcome_channel_id'] = int(modal_self.welcome_channel.value)
                    except ValueError:
                        pass
                view.settings['welcome_message'] = modal_self.welcome_msg.value or None
                view.settings['goodbye_message'] = modal_self.goodbye_msg.value or None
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
        
        bot_name = interaction.client.user.display_name if interaction.client.user else "the bot"
        
        embed = discord.Embed(
            title="✅ Setup Complete!",
            description=f"Your server is now configured for {bot_name}.\n\nUse `/settings` to change these options anytime.",
            color=discord.Color.green(),
        )
        
        # Summary
        summary_lines = []
        
        # Public role
        if view.settings.get('public_role_id'):
            role = view.guild.get_role(view.settings['public_role_id'])
            summary_lines.append(f"• **Public Role**: {role.mention if role else 'Unknown'}")
        else:
            summary_lines.append("• **Public Role**: @everyone")
        
        # Always-reply channels
        if view.settings.get('always_reply_channel_ids'):
            try:
                channel_ids = json.loads(view.settings['always_reply_channel_ids'])
                channels = [view.guild.get_channel(cid) for cid in channel_ids]
                channels = [c for c in channels if c]
                if channels:
                    summary_lines.append(f"• **Always-Reply**: {', '.join(c.mention for c in channels[:5])}")
            except (json.JSONDecodeError, TypeError):
                pass
        
        # Log channel
        if view.settings.get('log_channel_id'):
            channel = view.guild.get_channel(view.settings['log_channel_id'])
            summary_lines.append(f"• **Log Channel**: {channel.mention if channel else 'Unknown'}")
        
        # Welcome
        if view.settings.get('welcome_message'):
            summary_lines.append("• **Welcome Messages**: Configured")
        
        if summary_lines:
            embed.add_field(name="Settings", value="\n".join(summary_lines), inline=False)
        
        view.clear_items()
        view.stop()
        await interaction.response.edit_message(embed=embed, view=view)


class SetupWizard(ui.View):
    """Interactive setup wizard with step-by-step configuration."""
    
    def __init__(self, guild: discord.Guild, engine, user: discord.User, bot_name: str = "the bot", timeout: float = 300):
        super().__init__(timeout=timeout)
        self.guild = guild
        self.engine = engine
        self.user = user
        self.bot_name = bot_name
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
        if step['type'] == 'public_role':
            self.add_item(PublicRoleSelect(self.guild, step['setting']))
        elif step['type'] == 'multi_channel':
            self.add_item(MultiChannelSelect(step['setting']))
        elif step['type'] == 'channel':
            self.add_item(ChannelSelect(step['setting']))
        elif step['type'] == 'welcome_config':
            self.add_item(WelcomeConfigButton())
        
        # Navigation buttons
        if self.step_index > 0:
            self.add_item(BackButton())
        
        if self.step_index < len(SETUP_STEPS) - 1:
            self.add_item(NextButton())
            if step.get('optional', False):
                self.add_item(SkipButton())
        else:
            self.add_item(FinishButton())
    
    def build_embed(self) -> discord.Embed:
        """Build embed for current step."""
        step = self.current_step
        
        # Replace "the bot" with actual bot name
        title = step['title'].replace('Setup', f'{self.bot_name} Setup') if 'Setup' in step['title'] else step['title']
        description = step['description']
        
        embed = discord.Embed(
            title=title,
            description=description,
            color=discord.Color.blurple(),
        )
        embed.set_footer(text=f"Step {self.step_index + 1} of {len(SETUP_STEPS)}")
        
        # Show current value if applicable
        if 'setting' in step:
            current = self.settings.get(step['setting'])
            if current is not None:
                if step['type'] == 'public_role':
                    role = self.guild.get_role(current)
                    embed.add_field(name="Current", value=role.mention if role else f"Unknown", inline=False)
                elif step['type'] == 'multi_channel':
                    try:
                        channel_ids = json.loads(current) if isinstance(current, str) else current
                        channels = [self.guild.get_channel(cid) for cid in channel_ids]
                        channels = [c for c in channels if c]
                        if channels:
                            embed.add_field(name="Current", value=", ".join(c.mention for c in channels), inline=False)
                    except (json.JSONDecodeError, TypeError):
                        pass
                elif step['type'] == 'channel':
                    channel = self.guild.get_channel(current)
                    embed.add_field(name="Current", value=channel.mention if channel else f"Unknown", inline=False)
            elif step['type'] == 'public_role':
                embed.add_field(name="Current", value="@everyone (default)", inline=False)
        
        return embed
    
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user.id:
            await interaction.response.send_message("Only the person who started setup can use this.", ephemeral=True)
            return False
        return True


class SettingsView(ui.View):
    """View for browsing and editing individual settings."""
    
    def __init__(self, guild: discord.Guild, engine, user: discord.User, bot_name: str = "the bot", timeout: float = 300):
        super().__init__(timeout=timeout)
        self.guild = guild
        self.engine = engine
        self.user = user
        self.bot_name = bot_name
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
        self.add_item(RunSetupButton())
    
    def build_embed(self) -> discord.Embed:
        embed = discord.Embed(
            title=f"⚙️ {self.bot_name} Settings",
            description="Your server's configuration. Use the button below to reconfigure.",
            color=discord.Color.blurple(),
        )
        
        lines = []
        
        # Public role
        if self.settings.get('public_role_id'):
            role = self.guild.get_role(self.settings['public_role_id'])
            lines.append(f"**Public Role**: {role.mention if role else 'Unknown'}")
        else:
            lines.append("**Public Role**: @everyone")
        
        # Always-reply channels
        if self.settings.get('always_reply_channel_ids'):
            try:
                channel_ids = json.loads(self.settings['always_reply_channel_ids'])
                channels = [self.guild.get_channel(cid) for cid in channel_ids]
                channels = [c for c in channels if c]
                if channels:
                    lines.append(f"**Always-Reply Channels**: {', '.join(c.mention for c in channels[:5])}")
                    if len(channels) > 5:
                        lines.append(f"  *...and {len(channels) - 5} more*")
                else:
                    lines.append("**Always-Reply Channels**: None")
            except (json.JSONDecodeError, TypeError):
                lines.append("**Always-Reply Channels**: None")
        else:
            lines.append("**Always-Reply Channels**: None")
        
        # Log channel
        if self.settings.get('log_channel_id'):
            channel = self.guild.get_channel(self.settings['log_channel_id'])
            lines.append(f"**Log Channel**: {channel.mention if channel else 'Unknown'}")
        else:
            lines.append("**Log Channel**: Not set")
        
        # Welcome
        if self.settings.get('welcome_message'):
            lines.append("**Welcome Message**: ✅ Configured")
        else:
            lines.append("**Welcome Message**: Not set")
        
        if self.settings.get('goodbye_message'):
            lines.append("**Goodbye Message**: ✅ Configured")
        else:
            lines.append("**Goodbye Message**: Not set")
        
        embed.add_field(name="Current Settings", value="\n".join(lines), inline=False)
        
        return embed
    
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user.id:
            await interaction.response.send_message("Only the person who opened settings can use this.", ephemeral=True)
            return False
        return True


class RunSetupButton(ui.Button):
    def __init__(self):
        super().__init__(style=discord.ButtonStyle.primary, label="Run Setup Wizard", emoji="🔧")
    
    async def callback(self, interaction: discord.Interaction):
        view: SettingsView = self.view
        bot_name = interaction.client.user.display_name if interaction.client.user else "the bot"
        wizard = SetupWizard(view.guild, view.engine, view.user, bot_name)
        await interaction.response.edit_message(embed=wizard.build_embed(), view=wizard)


def is_setup_complete(engine, guild_id: int) -> bool:
    """Return whether a server finished setup.

    A lookup error fails closed. An unconfigured or unreadable server must not
    receive a normal response.
    """
    try:
        with Session(engine) as session:
            settings = session.get(GuildSettings, guild_id)
            return bool(settings and settings.setup_complete)
    except Exception:
        logger.exception("Failed to read setup state for guild %s", guild_id)
        return False


def get_guild_settings(engine, guild_id: int) -> GuildSettings:
    """Get settings for a guild, creating defaults if needed."""
    with Session(engine) as session:
        settings = session.get(GuildSettings, guild_id)
        if settings is None:
            settings = GuildSettings(guild_id=guild_id)
            session.add(settings)
            session.commit()
            session.refresh(settings)
        return settings


def is_always_reply_channel(engine, guild_id: int, channel_id: int) -> bool:
    """Check if a channel is configured for always-reply.

    Fail closed: a settings lookup error must not make every channel look addressed.
    """
    try:
        with Session(engine) as session:
            settings = session.get(GuildSettings, guild_id)
            raw = settings.always_reply_channel_ids if settings else None
        if not raw:
            return False
        channel_ids = json.loads(raw)
        return channel_id in channel_ids
    except (json.JSONDecodeError, TypeError, ValueError):
        return False
    except Exception:
        logger.exception("Failed to check always-reply for guild %s", guild_id)
        return False
