# Chloride

Chloride is a persistent AI agent with Discord integration, configurable tool
permissions, memory, scheduled automations, authored capabilities, and managed
background services.

## Requirements

- Python 3.11 or newer
- Docker with Docker Compose
- A Discord bot token with the required gateway intents
- An API key for the configured model provider

## Installation

From a Chloride source checkout:

```console
python -m venv .venv
.venv\Scripts\activate
python -m pip install -e .
```

On macOS or Linux, activate the environment with `source .venv/bin/activate`.

## Create A Workspace

```console
chloride create my-bot
cd my-bot
```

Edit `config.yaml` and `config.md.j2` before starting the bot. Keep
`config.yaml` private because it contains credentials. The generated workspace
`.gitignore` excludes credentials, databases, memories, services, capabilities,
and other runtime state.

## Run

```console
chloride run
```

The command generates Docker deployment files on first use and starts the bot
through Docker Compose. Docker generation currently requires a local Chloride
source checkout. Use `chloride create-docker --force` to deliberately replace
existing generated deployment files.

Enable the Members, Presence, and Message Content privileged gateway intents
for the bot in the Discord developer portal. Grant the bot Manage Channels if
server administrators should be able to manage channels through Chloride.

## Discord Commands

- `/ask`, `/search`, `/summarize`, `/analyze`, `/preview`, `/image`, `/edit-image`, `/status`, `/permissions`, and `/reset` provide the primary bot controls.
- `/summarize` securely summarizes 10-200 recent messages that the caller can read. `/analyze` handles bounded attachments, and `/preview` fetches public links through DNS-rebinding and SSRF protections. Their isolated analysis model has no tools or access to memory.
- `/search` uses DuckDuckGo and requires the `duckduckgo_search` tool permission. `/image` and `/edit-image` require their corresponding media tools and an OpenAI-compatible image provider.
- Default users can search Discord only within channels they can read and can add, list, edit, or remove only their own time-based prompt reminders. Code and event automations remain privileged.
- Conversation context has two additional safe scopes: public-channel conversations are available across that server, and a user's own conversations follow that user across servers and DMs. Private-channel conversations remain in their source channel. Legacy conversation rows remain available in their original channels.
- Permanent bot memory is `config.md.j2`, the same owner-controlled file injected into the system prompt. Only configured administrators can use `read_memory`, `search_memory`, `write_memory`, or `delete_memory`; legacy `@memory` grants no access. Use `@memory:admin` for a dedicated administrative tier, or `*` for the generated administrator tier.
- `/always-reply #channel` makes Chloride answer every human message in one server channel without a mention or prefix. `/always-reply-disable` turns it off. Only that server's owner or administrators can change this setting.
- Direct messages never require a mention or command prefix, but configured access controls, blocks, and rate limits still apply.
- Rate limiting is disabled by default. Set a tier's `ratelimit` to a value such as `6/m` only when throttling is desired.
- In direct messages, `/reset` clears only that user's conversation. In servers, it requires a globally configured tier with `*`; Discord administrator status alone cannot delete shared assistant history.
- `/channel-list`, `/channel-create`, `/channel-edit`, and `/channel-delete` are available to the server owner, Discord administrators, and globally configured tiers with the corresponding tools.
- Server-derived administrator access applies only to channel management in that server. Host, filesystem, code, service, moderation, capability, and automation tools still require a configured global tier.
- `/reboot` is restricted to a configured global administrator or the Discord application owner. Ordinary server administrators cannot reboot the bot.
- The **Ask Me** message context command analyzes a selected human-authored message with restricted permissions.
- Each request automatically includes up to 10 preceding messages from channels the invoking user can read.
- Bot output globally disables Discord mentions. Model-generated user, role, `@here`, and `@everyone` text cannot notify anyone.
- Public `/ask`, `/image`, `/edit-image`, `/analyze`, `/preview`, and `/summarize` replies identify who invoked the command. `/search` results remain private to the requester.
- Set `SHOW_TIME_TAKEN: false` in `config.yaml` to hide the elapsed-time line in assistant replies (enabled by default for replies taking over five seconds).
- Restart/rebuild the bot after editing `config.yaml`; settings are loaded at startup. `/status` shows whether the running bot has the time-taken footer enabled.

## Operations

- Chloride applies additive database migrations during startup. Back up `memory.db`, `reminders.db`, `config.md.j2`, and `/workspace/services` before updating or changing storage manually.
- Legacy event automations without a guild scope are retained in the database but ignored. Recreate them in the intended server.
- Services are owned by the globally authorized user who creates them. Another user cannot replace, stop, restart, or remove that service by reusing its name.
- Startup logs identify disabled privileged intents, missing baseline Discord permissions, unavailable channel management, command synchronization, and ignored legacy records.
- Never include tokens, API keys, service environment variables, or private message content in issue reports or shared logs.

## Troubleshooting

- If Discord rejects startup, verify `DISCORD_TOKEN` and enable Members, Presence, and Message Content privileged intents in the developer portal.
- If replies fail, grant View Channels, Send Messages, and Read Message History in the target channel.
- If channel commands fail, grant Manage Channels and ensure the bot's highest role is above channels or roles it must manage.
- If a service remains stopped, verify its owner is still globally authorized and inspect its status and log tail.

## Image Generation

Set these values in `config.yaml` to enable `/image` and the `generate_image` agent tool:

```yaml
IMAGE_GENERATION_BASE_URL: https://api.openai.com/v1
IMAGE_GENERATION_API_KEY: your-image-api-key
IMAGE_GENERATION_MODEL: gpt-image-1
```

The endpoint must implement `POST /images/generations` and `POST /images/edits`, returning `data[0].b64_json`. Generated and edited files are limited to 8 MiB and remain in memory only. `AI_API_KEY` is reused only when `IMAGE_GENERATION_BASE_URL` is omitted; a separately configured image host never receives the main model key implicitly.

## Updating

Update the source checkout, reinstall dependencies, and rebuild the workspace:

```console
git pull
python -m pip install -e . -U
chloride run
```

## Development

```console
python -m pip install -e . pytest
python -m pytest -q
python -m compileall -q chloride tests
python -m pip check
```

The GitHub Actions workflow runs these checks on Python 3.11 and 3.13 for pushes and pull requests.
