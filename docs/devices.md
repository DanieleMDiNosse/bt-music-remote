# Connect an Android device

[README](../README.md) · [Player](player.md) · [Troubleshooting](troubleshooting.md)

## Platforms

- **Linux:** the supported desktop platform. The project tests on Ubuntu with Python 3.11 and 3.13. A desktop keyring implementing Secret Service is needed only for [account sync](library.md#sign-in-on-linux).
- **Windows:** `scripts/get-adb.ps1` installs Android platform tools only. It does not make the app Windows-compatible. The terminal interface uses `fcntl` for locking, and account login uses Unix terminal controls and Secret Service.
- **Other systems:** not tested by the project workflow. Do not assume that installing ADB alone is sufficient.
- **Android:** install YouTube Music to open catalog tracks. Basic media keys go to the active Android media session, which can belong to another app. Built-in wireless pairing requires Android 11 or later.

## Install ADB

Android Debug Bridge (ADB) authorizes your computer to control the phone. Use a trusted computer and network. Revoke access in Android developer options when you no longer need it.

On Ubuntu or Debian, the system package is enough for many wired connections:

```bash
sudo apt install adb
adb version
```

For current wireless pairing and discovery support, you can instead install Google's platform tools **inside the checkout**. The Linux installer needs `curl` and either `unzip` or Python 3.

```bash
bash scripts/get-adb.sh
./platform-tools/adb version
```

The script leaves an existing executable in place. The app looks for `ADB_PATH` first, then `platform-tools/` in the source checkout, then `adb` on `PATH`. To select a specific installation, run `export ADB_PATH="$PWD/platform-tools/adb"` from the repository root. In the shell examples below, use `./platform-tools/adb` in place of `adb` if you chose this installation. `ADB_PATH` selects the app's executable; it does not change your shell's `PATH`.

## Enable developer options

On the phone, open **Settings → About phone** and tap **Build number** seven times. On some devices, **Build number** is under **Software information**. Unlock the phone if asked. Return to Settings and open **Developer options**.

### Wired connection

1. Enable **USB debugging**. Connect the phone with a data-capable cable and keep it unlocked.
2. Verify and accept the computer's authorization prompt on Android. Run `adb devices` and look for the state `device`, not `unauthorized` or `offline`.
3. From the project root, run `.venv/bin/bt-music-tui` and select the phone. If the interface is already open, press `d` to return to the selector and `/` to rescan.

### Wireless debugging

Connect the computer and phone to the same trusted Wi-Fi network. Android shows **two different addresses** during setup:

| Where to look | What to use it for |
| --- | --- |
| **Wireless debugging → Pair device with pairing code** | Pairing only, while this dialog is open |
| Main **Wireless debugging** screen, **IP address & port** | Connecting after pairing and targeting shell commands |

1. Enable **Wireless debugging**, open **Pair device with pairing code** and leave the dialog open.
2. Run `.venv/bin/bt-music-tui` and press `p` at the selector. Enter the address and port from the dialog. **Find port** can fill it in; verify it against the phone. If several devices are advertising, enter the address yourself.
3. Type the six digits into the masked field and press `Enter`. `Esc` cancels before submission. The app passes the code to ADB on standard input, not as a command argument.
4. Select the phone when the list refreshes. Pairing alone does not launch a track or connect a music account.

Alternatively, pair from the shell. These addresses are examples; replace **both** ports with the ones shown on Android. Enter the pairing code only at the prompt.

```bash
adb pair 192.168.1.50:40115
adb connect 192.168.1.50:37123
.venv/bin/bt-music-tui 192.168.1.50:37123
```

The connection port may change after a network change or a debugging restart. Port `5555` is a legacy default, not the usual pairing port.

## Device selector and aliases

Click an available device or use `1`–`9`. **CONNECTED** means ADB already has a transport. **DISCOVERED** means the device is advertising or was found by a local check; it may still need authorization. **SAVED · OFFLINE** is a remembered, non-selectable row.

While the selector is active, it checks connected devices and wireless announcements every two seconds. Refreshing does not pair or connect devices. At startup and on `/`, if neither source lists a device, the selector can also check the local network for older devices on port `5555`. The separate [scan command](commands.md#device-commands) includes the legacy check even if devices are already listed.

After connecting, type a **Device alias** and press `Enter` or click **Save alias**. Save an empty field to remove the name. The app uses a stable wireless identity when available, otherwise the transport serial. An alias is a label, not a way to authorize a different phone.

## Reconnecting

If the connection drops, the app suspends queue advancement and retries after 1, 2, 4, 8 and 16 seconds. A known wireless identity lets it follow a changed port. If those attempts fail, press `r` to retry or `d` to choose a device. Check the phone before pressing `n` to continue the local queue. Android can keep playing independently.
