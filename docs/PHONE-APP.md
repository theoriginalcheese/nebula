# Nebula on the iPhone

A native app with Home Screen widgets, a lock-screen card and Control Center
buttons. It talks to Nebula on the PC over Tailscale. Source: `ios/`.

## Put it on the phone

1. Get `Nebula.ipa`: open the newest green **iOS IPA** run under GitHub Actions
   and download `Nebula-unsigned-ipa` or `Nebula-unsigned-ipa-intel`. They are the
   same app, built on two kinds of Mac.
2. Open Sideloadly, plug the phone in, drag the IPA in and press Start. If it
   offers to remove app extensions, say no: the widgets are one.
3. On the phone, trust your Apple ID under Settings > General > VPN & Device
   Management, and switch on Developer Mode if iOS asks.

With a free Apple ID the app stops opening after 7 days. Install it over the top
again; the pairing is kept.

## Pair it

1. Restart Nebula on the PC once it has this version. The phone service it starts
   carries on from then on.
2. Switch Tailscale on, on both.
3. In the folder Nebula runs from: `python tools/pair_phone.py`
4. Point the phone's Camera at the code and agree to the address.

The code holds the phone's key to the PC. Don't share a picture of it.

## Widgets

Hold an empty spot on the Home Screen > Edit > Add Widget > Nebula.

| Widget | Sizes | Shows |
| --- | --- | --- |
| Studio | small, medium, large, Lock Screen | recording state and clock, with Save replay, Pause, Resume or Record |
| Latest clip | small, medium | the newest recording and its picture |
| This week | small, medium | hours recorded per day |
| Storage | small, Lock Screen | room left on the recording drive |

If a widget says **Not paired**, open the app > Settings > Widgets > Copy pairing
code, then hold the widget > Edit Widget and paste it.

The clock on a widget runs by itself. The rest changes when iOS lets a widget
refresh, usually every 15 minutes or more, and at once after a widget button is
pressed or the app is used. The app itself is live while it is open.

## What it can't do

- Delete or change a recording. **Save part** copies a stretch to the phone and
  leaves the recording alone.
- Save more than 20 minutes in one go.
- Send notifications while closed. That needs a paid Apple developer account.
