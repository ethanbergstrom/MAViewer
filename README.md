# Music Assistant Viewer

A fullscreen touchscreen display for Music Assistant on a Raspberry Pi Zero W. It runs from the Raspberry Pi OS console without a desktop, display manager, or browser.

The viewer shows cover art, title, artist, album, and the active speaker. It shows a progress bar when the server supplies both track duration and elapsed time. The touchscreen buttons control previous track, play/pause, and next track. A clock appears when there is no track to display or when the viewer encounters a server error.

![Photograph of a Raspberry Pi-based display demoing this project, sitting on top of a simple speaker bar](demo.jpg?raw=true "Music Assistant Viewer Demo")

## Install

| File | Purpose |
|---|---|
| `ma_viewer.py` | Python viewer that runs on the Pi |
| `install.sh` | Installs packages and creates the settings file and systemd service |
| `/etc/ma-viewer.env` | Server address, token, and optional viewer settings |

1. In Music Assistant, create a long-lived token under **Settings → Profile → Security**.
2. Save the viewer script as `ma_viewer.py`. Put it and `install.sh` in the same directory on the Pi.
3. From that directory, run `sudo sh install.sh`.
4. Edit `/etc/ma-viewer.env` and run `sudo systemctl restart ma-viewer`.

| Setting | Value |
|---|---|
| `MA_URL` | Music Assistant server address, such as `http://musicassistant:8095`. Defaults to `http://homeassistant.local:8095`. |
| `MA_TOKEN` | Your long-lived Music Assistant token. |
| `MA_PLAYER` | Optional speaker name or player ID. The match is case-insensitive. Leave empty to follow playback. |
| `MA_POLL` | Seconds to wait after a poll finishes before polling again. Defaults to 3. A playback command can shorten the wait. |

## How the viewer picks a speaker

With `MA_PLAYER` set, the viewer looks for that speaker. Otherwise it prefers the current speaker while it is playing independently or leading a group. If that speaker stops, the viewer looks for another active speaker or group leader. If none is active, it falls back to the previous speaker, so a paused track can stay visible.

After a tap, the viewer keeps the controlled speaker selected for up to 60 seconds. It releases the hold early if that speaker stops playing and the viewer first saw another speaker playing within the last 30 seconds.

## Threads and screen updates

| Thread | Lifetime | Work |
|---|---|---|
| Main | Entire session | Reads input, takes a snapshot of display state, and draws the screen. |
| Polling | One daemon thread for the session | Calls `players/all`, selects a speaker, fetches cover art as needed, and publishes the display state. |
| Command | One daemon thread per accepted tap | Sends the playback command, waits half a second, and requests an early poll. |

The polling and command threads send commands to the server's `/api` endpoint with the token in an `Authorization: Bearer` header. Keeping this work in background threads lets the main thread continue reading taps and drawing during network requests.

### From tap to updated playback state

The command thread sends `players/cmd/previous`, `players/cmd/play_pause`, or `players/cmd/next`. When a tap is accepted, the button lights for about 0.3 seconds. The play/pause icon reflects the state returned by a poll.

```mermaid
sequenceDiagram
    participant Main as Main thread
    participant Command as Command thread
    participant Poll as Polling thread
    participant Server as Music Assistant

    Main->>Command: Start thread for accepted tap
    Note over Main: Highlight button
    Command->>Server: Send playback command
    Server-->>Command: Return response
    Note over Command: Wait 0.5 seconds
    Command->>Poll: Set poll_now event
    Poll->>Server: Request players/all
    Server-->>Poll: Return player states
    Note over Poll: Select speaker, update display_state
    Note over Main: Read display_state on next loop
```

If the poller is waiting between requests, setting `poll_now` wakes it early. If it is already fetching data, the event lets it skip the wait after that pass. After fetching cover art successfully, the poller remembers its URL and reuses the image until the URL changes. A failed fetch can be retried on the next poll.

### What triggers a redraw

The polling thread updates `display_state` with the track, artwork, and any error. The main thread takes a shallow copy each loop. It redraws when the current second, track data, artwork, error message, or highlighted button changes. Between changes it waits about 50 ms before checking again.

```mermaid
flowchart TD
    Check["Read display state and handle input"] --> Changed{"Frame changed?"}
    Changed -->|No| Wait["Wait 50 ms"]
    Wait --> Check
    Changed -->|Yes| Active{"Track available without an error?"}
    Active -->|No| Clock["Draw clock and status message"]
    Active -->|Yes| Cache{"Cover or track text changed?"}
    Cache -->|Yes| Static["Rebuild background, cover, and text"]
    Cache -->|No| Controls["Draw cached layer, status, controls, and progress"]
    Static --> Controls
    Clock --> Present["Show frame"]
    Controls --> Present
    Present --> Check
```

While a track is playing, the progress bar estimates the current position from the last reported elapsed time and timestamp. A paused track uses the elapsed time from the server.

## Console display

The viewer uses pygame and SDL2's `kmsdrm` video driver to draw directly from the console. The Pi setup uses `dtoverlay=vc4-kms-v3d` in `/boot/firmware/config.txt`.

| Component | Packages |
|---|---|
| Viewer and SDL2 | `python3-pygame` and its SDL2 dependencies |
| EGL | `libegl1`, `libegl-mesa0` |
| OpenGL and GLES support | `libgl1`, `libglx-mesa0`, `libgles2` |
| Graphics buffers and drivers | `libgbm1`, `libgl1-mesa-dri` |
| Fonts | `fonts-dejavu-core` |

## Touchscreen

Connect HDMI for the picture and a separate USB data cable for touch. On the Pi Zero W, connect the touchscreen to the port labeled **USB**. The tested panel identifies itself as `WaveShare WS170120`.

The kernel exposes the panel as a device under `/dev/input/event*`. SDL2 passes its events to pygame. The viewer accepts both finger and mouse events and logs tap coordinates and the button hit. It accepts button presses more than 250 ms apart to avoid sending two commands when a single touch generates both event types.

## Security

- The token carries the permissions of the Music Assistant account that created it. Use a non-admin account and revoke the token if the Pi is lost.
- With an `http://` server URL, the token travels over the network in plaintext.
- In this installer setup, the service runs as root and `/etc/ma-viewer.env` is a plaintext file readable only by root.
- Anyone with physical access to the touchscreen can control playback.
