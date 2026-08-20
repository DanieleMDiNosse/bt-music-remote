# bt-music-remote

Search for Android tablets/phones on your network, connect to one, and control its
music (play/pause, next, previous, volume) with a small Python CLI.

Transport: **ADB over Wi‑Fi** ("wireless debugging"), the practical channel Android
exposes for media-key injection from a PC. No Bluetooth pairing needed — the device
just has to be reachable on your Wi‑Fi.

## Setup (Ubuntu / Linux)

```bash
git clone <this repo> && cd bt-music-remote
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
bash scripts/get-adb.sh          # fetches Google's platform-tools into ./platform-tools
```

## One-time setup on the Android device

1. Settings → About phone → tap **Build number** 7× (enables Developer options).
2. Settings → Developer options → enable **Wireless debugging** (Android 11+)
   or **ADB over Wi‑Fi** (Android 10).
3. Phone and PC on the same Wi‑Fi.

## Usage

```bash
py() { .venv/bin/python -m bt_music_remote "$@"; }

py scan                          # discover available Android devices
py connect 192.168.1.25          # connect (or pass host:5555)
py play-pause 192.168.1.25       # toggle playback
py next 192.168.1.25             # next track
py prev 192.168.1.25             # previous track
py vol-up 192.168.1.25           # volume up 1 step
py vol-down 192.168.1.25         # volume down 1 step
```

Every command auto-connects, so `scan` is optional once you know the device IP.

## Tests

```bash
.venv/bin/pytest -v
```

## Notes

- Volume uses `input keyevent 125/25`; if an OEM ROM ignores those, see
  `bt_music_remote/media.py` (`_keyevent`) for a one-line switch to the
  `input volumeup/volumedown` form.
- `scan` combines `adb devices` with a best-effort LAN probe; the definitive
  input is always an explicit IP.
