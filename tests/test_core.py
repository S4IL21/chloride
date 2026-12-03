from unittest.mock import MagicMock

import discord
import pytest
import typer

from chloride.core import required_intents, run_client


def test_required_privileged_intents_are_enabled():
    intents = required_intents()

    assert intents.members
    assert intents.presences
    assert intents.message_content


@pytest.mark.parametrize('error', [
    discord.LoginFailure('bad token'),
    discord.PrivilegedIntentsRequired(0),
])
def test_discord_startup_errors_are_actionable(error):
    client = MagicMock()
    client.run.side_effect = error

    with pytest.raises(typer.Exit):
        run_client(client, 'token')
