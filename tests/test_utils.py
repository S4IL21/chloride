import pytest

from chloride.utils import chunk_string, sanitize_role_mentions


def test_chunk_string_preserves_plain_text_and_size():
    text = 'abcdef ghijkl'

    chunks = chunk_string(text, 5)

    assert chunks == ['abcde', 'f ghi', 'jkl']
    assert ''.join(chunks) == text
    assert all(len(chunk) <= 5 for chunk in chunks)


@pytest.mark.parametrize(('marker', 'size'), [
    ('`', 10),
    ('**', 12),
    ('*', 10),
    ('__', 12),
    ('_', 10),
    ('~~', 12),
    ('||', 12),
])
def test_chunk_string_closes_and_reopens_inline_markdown(marker, size):
    text = f'{marker}abcdefghijklmno{marker}'

    chunks = chunk_string(text, size)

    assert len(chunks) > 1
    assert all(len(chunk) <= size for chunk in chunks)
    assert all(chunk.startswith(marker) and chunk.endswith(marker) for chunk in chunks)
    assert ''.join(chunk[len(marker):-len(marker)] for chunk in chunks) == 'abcdefghijklmno'


def test_chunk_string_closes_and_reopens_fenced_code_block():
    text = '```py\nabcdefghijk\n```'

    chunks = chunk_string(text, 14)

    assert all(len(chunk) <= 14 for chunk in chunks)
    assert all(chunk.startswith('```') and chunk.endswith('```') for chunk in chunks)
    assert all(not chunk.startswith('```f') for chunk in chunks[1:])
    assert all(chunk.startswith('```\n') for chunk in chunks[1:])


def test_chunk_string_closes_and_reopens_nested_markdown_in_order():
    text = '**bold *abcdefghijk* end**'

    chunks = chunk_string(text, 16)

    assert chunks == ['**bold *abcde***', '***fghijk* end**']
    assert all(len(chunk) <= 16 for chunk in chunks)


def test_chunk_string_preserves_escaped_delimiters():
    text = r'\*\*not bold\*\* and more text'

    chunks = chunk_string(text, 10)

    assert ''.join(chunks) == text
    assert all(len(chunk) <= 10 for chunk in chunks)


class _Role:
    def __init__(self, role_id, name='mods', mentionable=True):
        self.id = role_id
        self.name = name
        self.mentionable = mentionable

    def is_default(self):
        return False


class _Perms:
    mention_everyone = False


class _Channel:
    def permissions_for(self, member):
        return _Perms()


class _Guild:
    def __init__(self, roles):
        self.id = 1
        self._roles = {role.id: role for role in roles}

    def get_role(self, role_id):
        return self._roles.get(role_id)


def test_sanitize_role_mentions_dedupes_repeated_roles():
    role = _Role(123456789012345678)
    text = f'ping <@&{role.id}> and <@&{role.id}> again'

    sanitized, allowed = sanitize_role_mentions(text, _Guild([role]), _Channel(), object())

    assert sanitized == text
    assert allowed == [role]
