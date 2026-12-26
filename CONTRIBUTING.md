# Contributing to ytmusic-connect

[README](README.md) · [Changelog](CHANGELOG.md) · [Rights and permissions](LICENSE)

These instructions are for authorized collaborators. Work on a focused branch and open a pull request describing the user-visible change, the checks you ran and anything that still needs a physical phone.

## Report a problem

Include the expected and actual behavior, the shortest sequence of keys or commands that reproduces it, the Linux distribution, Python version, terminal dimensions and `.venv/bin/ytmusic-connect --version`. For a connection or playback problem, include the Android and Android Debug Bridge (ADB) versions, wired versus wireless, and whether Android reported playback.

Use synthetic examples. Do not attach browser headers, pairing codes, device identifiers, private titles, network addresses, raw media-session dumps, databases or Takeout archives. Report suspected security problems privately to the maintainer, not in a public issue.

## Development setup

Use Linux and Python 3.11 or later. From the project root:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt -e '.[dev]'
.venv/bin/python -m pip check
.venv/bin/ytmusic-connect --help
.venv/bin/ytmusic --help
```

The project metadata and entry points live in `pyproject.toml`. `requirements.txt` pins the tested dependencies, including pytest and Ruff. Use the project's Ruff executable: default rule sets can change between versions. When updating dependencies, regenerate the file with the command in its header and review the resulting diff.

## Before submitting

```bash
.venv/bin/ruff check ytmusic_connect tests
ADB_PATH=/bin/false YTMUSIC_CONNECT_OFFLINE_ART=1 .venv/bin/python -m pytest -q
.venv/bin/python -m pip wheel --no-deps . -w dist
git diff --check
```

The [GitHub Actions workflow](.github/workflows/checks.yml) builds and installs a wheel, checks both entry points, runs Ruff and executes the suite on Ubuntu with Python 3.11 and 3.13. Local test paths are redirected by [tests/conftest.py](tests/conftest.py). Keep device calls, the desktop keyring and network services simulated. Use temporary folders, including a separate Takeout inbox. Never use your personal library as a fixture.

Add a regression test for behavior changes. For interface work, exercise the actual Textual screen with `app.run_test()` and inspect the rendered rows, focus, selection and outgoing commands, not just individual labels. For screenshots, use the same headless approach with fictional metadata, `YTMUSIC_CONNECT_OFFLINE_ART=1` and no real device. Check the final image at README width.

## Architecture

| Responsibility | Start here |
| --- | --- |
| Command-line interface and Textual screens | [cli.py](ytmusic_connect/cli.py), [tui.py](ytmusic_connect/tui.py), [browser.py](ytmusic_connect/browser.py) |
| Discovery, pairing, connection and recovery | [devices.py](ytmusic_connect/devices.py), [pairing.py](ytmusic_connect/pairing.py), [connect.py](ytmusic_connect/connect.py), [session.py](ytmusic_connect/session.py) |
| Android commands and observations | [client.py](ytmusic_connect/client.py), [media.py](ytmusic_connect/media.py), [monitor.py](ytmusic_connect/monitor.py), [playback.py](ytmusic_connect/playback.py) |
| Queue order, persistence and playback decisions | [queue.py](ytmusic_connect/queue.py), [controller.py](ytmusic_connect/controller.py) |
| Catalog and account library | [ytmusic.py](ytmusic_connect/ytmusic.py), [browser_session.py](ytmusic_connect/browser_session.py), [library_fetch.py](ytmusic_connect/library_fetch.py), [online.py](ytmusic_connect/online.py) |
| Local imports | [takeout.py](ytmusic_connect/takeout.py), [sync.py](ytmusic_connect/sync.py) |
| Artwork and listening views | [artwork.py](ytmusic_connect/artwork.py), [visualizer.py](ytmusic_connect/visualizer.py), [turntable.py](ytmusic_connect/turntable.py), [horizon.py](ytmusic_connect/horizon.py) |
| Winamp-style Tkinter desktop GUI | [gui/app.py](ytmusic_connect/gui/app.py), [gui/controller.py](ytmusic_connect/gui/controller.py), [gui/winamp_deck.py](ytmusic_connect/gui/winamp_deck.py), [gui/panels.py](ytmusic_connect/gui/panels.py) |

### Behavioral boundaries

- Keep the selected row, the Android launch request, observed playback and pending queue distinct. Normalize catalog data before rendering. Do not infer playback from a successful `ACTION_VIEW` intent, even with `START_PLAYBACK=true`.
- Target `com.google.android.apps.youtube.music` for launches and the selected transport for device commands. Read `dumpsys media_session` for observed state. Monitor events can trigger a read; periodic polling remains a fallback. A status timeout can permit one repeat read, never an automatic retry of a launch. Retain the deadline only for the same confirmed playing track and unchanged position and timestamp.
- Keep blocking work off the event loop. Animation can interpolate the Android clock for display but cannot send commands or advance the queue. Reject stale device observations and overlapping handoffs.
- Preserve the original Takeout export and independent per-channel caches. A failed or partial library read is not a deletion list. Never put account state in public artwork requests or diagnostics.
- Keep interface text and documentation in English. Update [the guides](README.md#guides) and [changelog](CHANGELOG.md) with visible behavior changes.

## Optional physical-device checks

Use an authorized device and music you are permitted to play. These checks are separate from the simulated test suite.

1. Compare title, artist and state with the phone. Start a short collection, lock the screen and observe several transitions.
2. Pause near the end of a track. Check that the local queue holds, then resume and confirm that the next item starts only once.
3. Interrupt wireless debugging, then restore it. Check the device identity and pending entries. The remote must not launch automatically on reconnection. Android playback is independent.
4. Quit and reopen. Check that the selected device's pending tracks return without autoplay. If available, switch to another phone and verify that it has its own queue.
