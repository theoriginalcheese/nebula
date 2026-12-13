"""See the game running inside an emulator, not the emulator itself.

An emulator is one process whatever it plays. Classifying it by exe name
would file every Switch game under "Lichii", and would record the bare
library window too. The game being played is only in the window title:

    Lichii | build-650 | Clang 22.1.8 | Pokemon Legends Z-A Switch 2 Edition (64-bit) | 6.0.0 | Nvidia...
    Lichii | build-650 | Clang 22.1.8                     <- library, no game

Lichii (and the yuzu family it forks from: Eden, Citron, Suyu, Sudachi)
puts the running game in the one " | " segment that ends "(64-bit)" or
"(32-bit)". No such segment means no game is running: never a game, never
asked about.
"""

import re

# Exe basenames (lower case) whose window title names the running game.
EMULATOR_EXES = frozenset({
    "lichii.exe",
    "eden.exe",
    "yuzu.exe",
    "citron.exe",
    "suyu.exe",
    "sudachi.exe",
})

_GAME_SEGMENT = re.compile(r"^(?P<name>.+?)\s*\((?:64|32)-bit\)$")


def is_emulator(basename):
    return (basename or "").lower() in EMULATOR_EXES


def game_from_title(title):
    """The game named in an emulator window title, or None when idle."""
    for part in (title or "").split("|"):
        match = _GAME_SEGMENT.match(part.strip())
        if match:
            name = match.group("name").strip()
            if name:
                return name
    return None
