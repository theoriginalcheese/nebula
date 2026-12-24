"""The iOS app contains the build-spec screens and keeps secrets off the phone binary.

    python tests/test_ios_screens.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IOS = os.path.join(ROOT, "ios")

results = []


def check(name, passed, detail=""):
    results.append((name, bool(passed), str(detail)))


def files():
    found = []
    for dirpath, _dirs, names in os.walk(IOS):
        for name in names:
            if name.endswith(".swift"):
                found.append(os.path.join(dirpath, name))
    return found


TEXT = "\n".join(open(path, encoding="utf-8").read() for path in files())

for phrase in (
    "Pair with your PC",
    "No game in focus",
    "Is this a game?",
    "Stream to this phone",
    "Save part",
    "Stop recording?",
    "Nebula knew it from Steam",
    "When a game opens",
    "It’s a game —",
    "isn’t answering",
    "OBS isn’t open on",
    "Nothing recorded yet",
    "Moves slowly",
    "kSecClassGenericPassword",
    "session.start",
    "app.classify",
):
    check("ios app contains %s" % phrase, phrase in TEXT)

# The app is built like the window: words on the scene, nothing of the old glass.
check("nothing of the first look is left",
      not any(word in TEXT for word in ("Theme.", "GlassCircle", "PrimaryPill", "ultraThinMaterial")))
check("the phone never asks to delete or trim a recording", "clip.delete" not in TEXT and "clip.trim" not in TEXT)
# A shared video's temporary copy, old widget pictures, the widget's cached feed.
check("the phone only removes its own three temporary files", TEXT.count("removeItem") == 3, TEXT.count("removeItem"))
# A picture's address ends in ?v=..., which must not be sent as part of its name.
check("a query in the PC's address stays a query", "percentEncodedQuery = " in TEXT)
check("phone preferences are not in the keychain store", "UserDefaults" not in TEXT)

# Remote: the stream control opens the Moonlight app, never an App Store search,
# and the Stream tile is this phone's panel rather than a typed-in number.
check("the stream control opens moonlight://", 'URL(string: "moonlight://")' in TEXT)
check("no App Store search for Moonlight", "apps.apple.com" not in TEXT and "Get Moonlight" not in TEXT)
check("the stream tile is not a hardcoded 1080p", "1080p" not in TEXT and "nativeBounds" in TEXT)
PLIST = open(os.path.join(IOS, "Nebula", "Info.plist"), encoding="utf-8").read()
check("the plist lists the moonlight query scheme",
      "LSApplicationQueriesSchemes" in PLIST and "<string>moonlight</string>" in PLIST)
PROJECT = open(os.path.join(IOS, "project.yml"), encoding="utf-8").read()
check("the app ships its own plist unmerged", "GENERATE_INFOPLIST_FILE: NO" in PROJECT)

passed_all = all(ok for _, ok, _ in results)
for name, ok, detail in results:
    print("%s  %-62s %s" % ("PASS" if ok else "FAIL", name, detail))
print("\n%s (%d checks)" % ("ALL PASS" if passed_all else "FAILURES PRESENT", len(results)))
sys.exit(0 if passed_all else 1)
