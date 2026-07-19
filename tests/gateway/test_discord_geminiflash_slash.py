"""Guard test: the Discord adapter registers a /geminiflash slash command.

The gateway handler _handle_geminiflash_command is covered by
test_geminiflash_command.py. This test guards the thin Discord slash shell
that forwards /geminiflash to _run_simple_slash, so the registration can't
be silently dropped by a future refactor of the plugin adapter.
"""

import re
from pathlib import Path


ADAPTER = Path(__file__).resolve().parents[2] / "plugins" / "platforms" / "discord" / "adapter.py"


def _adapter_source() -> str:
    return ADAPTER.read_text(encoding="utf-8")


def test_geminiflash_slash_is_registered():
    src = _adapter_source()
    assert 'tree.command(name="geminiflash"' in src, (
        "Discord adapter must register a /geminiflash slash command"
    )


def test_geminiflash_slash_forwards_to_gateway_command():
    """The registered handler must forward to the /geminiflash gateway command."""
    src = _adapter_source()
    # Find the slash_geminiflash handler body and assert it forwards correctly.
    m = re.search(
        r'async def slash_geminiflash\(.*?\):\s*\n\s*await self\._run_simple_slash\(interaction,\s*"(/geminiflash)"\)',
        src,
        re.DOTALL,
    )
    assert m is not None, (
        "slash_geminiflash must call _run_simple_slash(interaction, '/geminiflash')"
    )
    assert m.group(1) == "/geminiflash"
