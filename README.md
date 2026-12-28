# Music Assistant now-playing screen

A touchscreen display for Music Assistant on a Raspberry Pi Zero W. It runs from the bare console on Raspberry Pi OS, with no desktop, display manager or browser.

It shows cover art, title, artist, album, speaker name and (when the track has a length) a progress bar, with previous, play/pause and next buttons. When nothing is playing it shows a clock.

## Files

| File | Purpose |
|---|---|
| `ma_viewer.py` | The viewer (Python and pygame) |
| `install.sh` | Installs packages and creates the config and service |
| `/etc/ma-viewer.env` | Your settings, created by the installer |

## Install

1. In Music Assistant, create a long-lived token under Settings → Profile → Security.
2. Put both files in one folder on the Pi and run `sudo sh install.sh`.
3. Edit `/etc/ma-viewer.env`, then run `sudo systemctl restart ma-viewer`.

| Setting | Meaning |
|---|---|
| `MA_URL` | Server address, such as `http://musicassistant:8095` |
| `MA_TOKEN` | The long-lived token |
| `MA_PLAYER` | Speaker to pin the screen to. Empty follows the music |
| `MA_POLL` | Seconds between updates (optional, default 3) |

## How it works

A background thread sends `players/all` to the server's `/api` endpoint over HTTP, with the token in an `Authorization: Bearer` header. The main loop draws the screen and watches for taps, so a slow network doesn't freeze it.

The buttons send `players/cmd/previous`, `players/cmd/play_pause` and `players/cmd/next`.

**Which speaker is shown:** `MA_PLAYER` if set. Otherwise a playing speaker or group leader, preferring the current one. After a tap it stays on that speaker for up to a minute, but moves on if it stops and another has recently started.

**Drawing:** the background, cover and text are prepared only when the track changes. The progress bar, speaker name and buttons are drawn over them as needed.

## Threads and screen updates

The viewer splits network work from drawing, so a slow server doesn't stall the screen.

| Thread | When it runs | What it does |
|---|---|---|
| Main | Continuously | Reads taps and draws the screen |
| Polling | Started once, loops for as long as the viewer runs | Asks the server for players, picks one and fetches new cover art |
| Command | One per accepted tap, then exits | Sends the button's command and wakes the polling thread |

**Polling.** Each pass stores its result in a shared `state` dictionary (`track`, `art` and `error`), then waits `MA_POLL` seconds. The polling thread never draws. Cover art is downloaded only when its address changes. It is a daemon thread, so it ends when the viewer exits.

**Waking early.** The wait is on a `threading.Event` called `wake`. After sending a command, the command thread pauses half a second to let the speaker change state, then sets the event. The polling thread updates right away instead of waiting out the interval.

**Triggering a redraw.** The polling thread doesn't signal the main loop. The main loop checks for input and changes about every 50 ms, and redraws only if one of these differs from the last frame:

- the current second (moves the progress bar and clock)
- the track details, including play state and speaker
- the error message
- the cover art
- which button is lit

A tapped button lights for about 0.3 seconds, before the server has confirmed anything. The play/pause icon changes only once a poll reports the new state.

There is no lock around `state`. The polling thread replaces whole values rather than editing them in place, though a single frame could pair new art with the previous track's text.

## Display stack

From the viewer down to the monitor:

| Layer | Package | Job |
|---|---|---|
| Viewer | `python3-pygame` | Draws the picture |
| SDL2 (`kmsdrm` driver) | installed with pygame | Opens the screen without X11 or Wayland |
| EGL | `libegl1`, `libegl-mesa0` | Creates the drawing surface |
| OpenGL / GLES | `libgl1`, `libglx-mesa0`, `libgles2` | Gets frames onto that surface |
| Buffers | `libgbm1` | Allocates screen buffers |
| Mesa drivers | `libgl1-mesa-dri` | Drivers for the Pi's graphics chip |

`/boot/firmware/config.txt` needs `dtoverlay=vc4-kms-v3d`. Fonts come from `fonts-dejavu-core`.

## Touch stack

HDMI carries only the picture. Touch uses a separate USB data connection (the Zero's **USB** port, not **PWR IN**). The tested panel reports as `WaveShare WS170120`.

The path is: USB touch panel → kernel input driver → `/dev/input/event*` → SDL2 → pygame. No desktop input system is involved. The viewer accepts both finger and mouse events, ignores duplicates, and logs each tap.

## Security

- The token allows whatever its user is allowed to do. Use a non-admin user and revoke the token if the Pi is lost.
- Over `http://`, the token crosses the network unencrypted.
- The config file is readable only by root, but is not encrypted.
- The service runs as root.
- Anyone who can touch the screen can control playback.