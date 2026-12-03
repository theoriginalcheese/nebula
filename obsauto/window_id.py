"""OBS window id strings, with no dependency on the monitor loop.

Game capture, window capture and the per-app audio captures all identify
a window as ``Title:Class:Exe``. The encoder lives here so the audio
router and the monitor can share it without importing each other.
"""


def encode_obs_window_id(title, cls, exe):
    """Build the "Title:Class:Exe" string OBS's capture sources use.

    Escape '#' first, then ':'. Reversing that order mangles the '#'
    just introduced by the colon escape. Verified against a real captured
    string from this OBS install: 'Honkai#3A Star Rail:UnityWndClass:StarRail.exe'
    decodes to title 'Honkai: Star Rail'.
    """
    def encode(part):
        return (part or "").replace("#", "#23").replace(":", "#3A")

    return f"{encode(title)}:{encode(cls)}:{encode(exe)}"
