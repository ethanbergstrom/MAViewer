#!/usr/bin/env python3
"""Fullscreen now-playing screen for Music Assistant. Requires pygame."""

import io
import json
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.request

import pygame


SERVER_URL = os.environ.get("MA_URL", "http://homeassistant.local:8095").rstrip("/")
ACCESS_TOKEN = os.environ.get("MA_TOKEN", "")
PREFERRED_PLAYER = os.environ.get("MA_PLAYER", "").strip().lower()
POLL_INTERVAL_SECONDS = float(os.environ.get("MA_POLL", "3"))

WHITE = (255, 255, 255)
SECONDARY_TEXT = (200, 204, 210)
BUTTON_BACKGROUND = (48, 52, 60)
PROGRESS_BACKGROUND = (90, 94, 102)

display_state = {
    "track": None,
    "artwork": None,
    "error": "Connecting to Music Assistant",
}
poll_now = threading.Event()
player_hold = {"player_id": None, "expires_at": 0}
font_cache = {}


def call_api(command, **arguments):
    """Send a command to Music Assistant and return its result."""
    request_body = json.dumps({
        "message_id": "1",
        "command": command,
        "args": arguments,
    }).encode()
    request = urllib.request.Request(
        SERVER_URL + "/api",
        data=request_body,
        headers={
            "Authorization": "Bearer " + ACCESS_TOKEN,
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        payload = json.load(response)
    if isinstance(payload, dict) and "result" in payload:
        return payload["result"]
    return payload


def playback_state(player):
    return player.get("playback_state") or player.get("state")


def player_name(player):
    return player.get("display_name") or player.get("name") or "Player"


def is_playing_independently(player):
    """Include standalone players and group leaders, excluding group followers."""
    return (
        playback_state(player) == "playing"
        and player.get("current_media")
        and not player.get("synced_to")
        and not player.get("active_group")
    )


def choose_player(players, previous_player_id):
    if PREFERRED_PLAYER:
        for player in players:
            if PREFERRED_PLAYER in (
                player_name(player).lower(),
                player["player_id"].lower(),
            ):
                return player
        return None

    # Keep the current player if it is still playing. Otherwise prefer another
    # active player, falling back to the previous one so paused tracks stay visible.
    active_players = [player for player in players if is_playing_independently(player)]
    for player in active_players:
        if player["player_id"] == previous_player_id:
            return player
    if active_players:
        return active_players[0]
    return next(
        (player for player in players if player["player_id"] == previous_player_id),
        None,
    )


def send_player_command(command, player_id):
    # Keep showing the player the user touched for up to a minute.
    player_hold.update(player_id=player_id, expires_at=time.time() + 60)
    try:
        call_api("players/cmd/" + command, player_id=player_id)
    except Exception as error:
        print(command, error, file=sys.stderr)

    # Give the player time to report its new state before polling again.
    time.sleep(0.5)
    poll_now.set()


def fetch_artwork(artwork_url):
    if "/imageproxy" in artwork_url and "size=" not in artwork_url:
        query_separator = "&" if "?" in artwork_url else "?"
        artwork_url += query_separator + "size=512"
    if artwork_url.startswith("/"):
        artwork_url = SERVER_URL + artwork_url
    with urllib.request.urlopen(artwork_url, timeout=15) as response:
        return pygame.image.load(io.BytesIO(response.read()))


def read_track(player, media):
    # Some players report timing on the player itself instead of on the media.
    elapsed_seconds = media.get("elapsed_time")
    updated_at = media.get("elapsed_time_last_updated")
    if elapsed_seconds is None:
        elapsed_seconds = player.get("elapsed_time")
        updated_at = player.get("elapsed_time_last_updated")

    return {
        "title": media.get("title") or "Unknown title",
        "artist": media.get("artist") or "",
        "album": media.get("album") or "",
        "duration_seconds": media.get("duration") or 0,
        "elapsed_seconds": elapsed_seconds,
        "elapsed_updated_at": updated_at or time.time(),
        "is_playing": playback_state(player) == "playing",
        "player_name": player_name(player),
        "player_id": player["player_id"],
    }


def poll_music_assistant():
    previous_player_id = None
    cached_artwork_url = None
    playing_since = {}

    while True:
        try:
            players = call_api("players/all")
            held_player_id = None
            if time.time() < player_hold["expires_at"]:
                held_player_id = player_hold["player_id"]

            current_time = time.time()
            # Remember when each active player first appeared to be playing.
            playing_since = {
                player["player_id"]: playing_since.get(player["player_id"], current_time)
                for player in players
                if is_playing_independently(player)
            }
            held_player = next(
                (player for player in players if player["player_id"] == held_player_id),
                None,
            )

            # Release the hold when this player stops and playback has moved.
            if held_player and playback_state(held_player) != "playing":
                another_player_just_started = any(
                    current_time - started_at < 30 for started_at in playing_since.values()
                )
                if another_player_just_started:
                    held_player = None
                    held_player_id = None
                    player_hold["expires_at"] = 0

            player = held_player or choose_player(players, previous_player_id)
            media = player.get("current_media") if player else None
            track = None
            artwork = display_state["artwork"]
            if media and (
                playback_state(player) in ("playing", "paused")
                or player["player_id"] == held_player_id
            ):
                previous_player_id = player["player_id"]
                artwork_url = media.get("image_url")
                if artwork_url != cached_artwork_url:
                    try:
                        artwork = fetch_artwork(artwork_url) if artwork_url else None
                        cached_artwork_url = artwork_url
                    except Exception as error:
                        print("art:", error, file=sys.stderr)
                        artwork = None  # Leave the URL uncached so the next poll retries.
                track = read_track(player, media)

            display_state.update(track=track, artwork=artwork, error=None)
        except urllib.error.HTTPError as error:
            if error.code in (401, 403):
                display_state["error"] = "Token rejected. Check MA_TOKEN"
            else:
                display_state["error"] = f"Server error {error.code}"
        except Exception as error:
            print("poll:", error, file=sys.stderr)
            display_state["error"] = "Can't reach Music Assistant at " + SERVER_URL

        poll_now.wait(POLL_INTERVAL_SECONDS)
        poll_now.clear()


def get_font(pixel_size, bold=False):
    font_key = (pixel_size, bold)
    if font_key not in font_cache:
        suffix = "-Bold" if bold else ""
        font_path = f"/usr/share/fonts/truetype/dejavu/DejaVuSans{suffix}.ttf"
        if not os.path.exists(font_path):
            font_path = None  # Use pygame's default font.
        font_cache[font_key] = pygame.font.Font(font_path, pixel_size)
    return font_cache[font_key]


def wrap_text(value, typeface, max_width, max_lines):
    lines = []
    current_line = ""
    for word in value.split():
        candidate = (current_line + " " + word).strip()
        if current_line and typeface.size(candidate)[0] > max_width:
            lines.append(current_line)
            current_line = word
        else:
            current_line = candidate
    lines.append(current_line)

    # Reserve room for an ellipsis when a word or the remaining lines are cut.
    has_hidden_lines = len(lines) > max_lines
    visible_lines = lines[:max_lines]
    for line_index, line in enumerate(visible_lines):
        is_last_line = line_index == max_lines - 1
        if typeface.size(line)[0] > max_width or (has_hidden_lines and is_last_line):
            while line and typeface.size(line + "…")[0] > max_width:
                line = line[:-1]
            visible_lines[line_index] = line + "…"
    return visible_lines


def draw_text(surface, value, typeface, color, position):
    surface.blit(typeface.render(value, True, color), position)


def format_playback_time(seconds):
    minutes, remaining_seconds = divmod(int(seconds), 60)
    return f"{minutes}:{remaining_seconds:02d}"


def artwork_colors(artwork):
    if not artwork:
        return (18, 24, 32), (220, 225, 232)

    channels = pygame.transform.average_color(artwork)[:3]
    brightest_channel = max(*channels, 1)
    # Cap the background brightness and make the accent brighter for contrast.
    background_scale = min(1, 55 / brightest_channel)
    background = tuple(int(channel * background_scale) for channel in channels)
    accent = tuple(int(90 + 165 * channel / brightest_channel) for channel in channels)
    return background, accent


def draw_control_icon(surface, icon, button_rect, color):
    center_x, center_y = button_rect.center
    icon_radius = button_rect.height // 4
    bar_width = max(3, icon_radius // 3)

    def draw_triangle(triangle_x, direction):
        # A positive direction points right and a negative direction points left.
        base_x = triangle_x - direction * icon_radius // 2
        tip_x = triangle_x + direction * icon_radius // 2
        points = [
            (base_x, center_y - icon_radius),
            (base_x, center_y + icon_radius),
            (tip_x, center_y),
        ]
        pygame.draw.polygon(surface, color, points)

    def draw_vertical_bar(bar_center_x):
        bar_rect = (
            bar_center_x - bar_width // 2,
            center_y - icon_radius,
            bar_width,
            2 * icon_radius,
        )
        pygame.draw.rect(surface, color, bar_rect)

    if icon == "play":
        draw_triangle(center_x, 1)
    elif icon == "pause":
        draw_vertical_bar(center_x - icon_radius // 2)
        draw_vertical_bar(center_x + icon_radius // 2)
    elif icon in ("next", "previous"):
        direction = 1 if icon == "next" else -1
        draw_triangle(center_x - direction * icon_radius // 3, direction)
        draw_vertical_bar(center_x + direction * icon_radius // 2)


def draw_idle_screen(screen, unit, error):
    screen.fill((0, 0, 0))
    clock_font = get_font(8 * unit, bold=True)
    clock_label = clock_font.render(time.strftime("%H:%M"), True, (150, 155, 165))
    message_font = get_font(3 * unit // 2)
    message_label = message_font.render(error or "Nothing playing", True, (100, 105, 115))

    # Shift the labels a few pixels each minute to vary which pixels stay lit.
    horizontal_drift = int(time.time() // 60) % 9 - 4
    center_x = screen.get_width() // 2 + horizontal_drift
    total_height = clock_label.get_height() + unit + message_label.get_height()
    top = (screen.get_height() - total_height) // 2
    message_top = top + clock_label.get_height() + unit
    screen.blit(clock_label, clock_label.get_rect(midtop=(center_x, top)))
    screen.blit(message_label, message_label.get_rect(midtop=(center_x, message_top)))


def draw_album_cover(surface, artwork, cover_rect):
    pygame.draw.rect(surface, (40, 44, 52), cover_rect)
    if not artwork:
        return

    # Fit the entire cover into the square while keeping its aspect ratio.
    image_width, image_height = artwork.get_size()
    scale = cover_rect.width / max(image_width, image_height)
    scaled_size = (int(image_width * scale), int(image_height * scale))
    if artwork.get_bitsize() < 24:
        artwork = artwork.convert(24)  # smoothscale requires a 24- or 32-bit surface.
    scaled_artwork = pygame.transform.smoothscale(artwork, scaled_size)
    surface.blit(scaled_artwork, scaled_artwork.get_rect(center=cover_rect.center))


def draw_track_details(surface, track, details_rect, unit, accent):
    text_rows = (
        (track["title"], get_font(3 * unit, bold=True), WHITE, 2),
        (track["artist"], get_font(2 * unit), accent, 1),
        (track["album"], get_font(3 * unit // 2), SECONDARY_TEXT, 1),
    )
    line_top = details_rect.top
    for value, typeface, color, max_lines in text_rows:
        if not value:
            continue
        for line in wrap_text(value, typeface, details_rect.width, max_lines):
            draw_text(surface, line, typeface, color, (details_rect.left, line_top))
            line_top += typeface.get_linesize()
        line_top += unit


def draw_player_status(surface, track, details_rect, unit):
    label = track["player_name"]
    if not track["is_playing"]:
        label = "Paused on " + label

    label_font = get_font(5 * unit // 4)
    label_line = wrap_text(label, label_font, details_rect.width, max_lines=1)[0]
    label_position = (details_rect.left, details_rect.top + 15 * unit)
    draw_text(surface, label_line, label_font, SECONDARY_TEXT, label_position)


def draw_playback_controls(surface, buttons, pressed_button, is_playing, unit, background, accent):
    for command, button_rect in buttons.items():
        is_pressed = command == pressed_button
        button_color = accent if is_pressed else BUTTON_BACKGROUND
        icon_color = background if is_pressed else WHITE
        pygame.draw.rect(surface, button_color, button_rect, border_radius=unit)

        icon = command
        if command == "play_pause":
            icon = "pause" if is_playing else "play"
        draw_control_icon(surface, icon, button_rect, icon_color)


def draw_playback_progress(surface, track, details_rect, unit, accent):
    duration_seconds = track["duration_seconds"]
    elapsed_seconds = track["elapsed_seconds"]
    if not duration_seconds or elapsed_seconds is None:
        return

    # Advance the displayed time between polls while playback is active.
    if track["is_playing"]:
        elapsed_seconds += time.time() - track["elapsed_updated_at"]
    elapsed_seconds = max(0, min(elapsed_seconds, duration_seconds))

    bar_top = details_rect.bottom - 12 * unit
    bar_rect = pygame.Rect(details_rect.left, bar_top, details_rect.width, unit // 3)
    pygame.draw.rect(surface, PROGRESS_BACKGROUND, bar_rect)

    # Fill only the fraction of the bar that has played.
    played_fraction = elapsed_seconds / duration_seconds
    played_rect = bar_rect.copy()
    played_rect.width = int(bar_rect.width * played_fraction)
    pygame.draw.rect(surface, accent, played_rect)

    # Put elapsed time at the left edge and total duration at the right edge.
    time_font = get_font(unit)
    label_top = bar_top + unit
    elapsed_label = format_playback_time(elapsed_seconds)
    draw_text(surface, elapsed_label, time_font, SECONDARY_TEXT, (bar_rect.left, label_top))
    duration_label = time_font.render(format_playback_time(duration_seconds), True, SECONDARY_TEXT)
    surface.blit(duration_label, duration_label.get_rect(topright=(bar_rect.right, label_top)))


def make_control_buttons(details_rect, unit):
    button_gap = 2 * unit
    button_width = (details_rect.width - 2 * button_gap) // 3
    button_height = 8 * unit
    button_top = details_rect.bottom - button_height
    buttons = {}
    for index, command in enumerate(("previous", "play_pause", "next")):
        button_left = details_rect.left + index * (button_width + button_gap)
        buttons[command] = pygame.Rect(button_left, button_top, button_width, button_height)
    return buttons


def main():
    pygame.display.init()
    pygame.font.init()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    screen = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
    pygame.mouse.set_visible(False)

    screen_width, screen_height = screen.get_size()
    # Scale the layout with the screen. Keep a square cover on the left and
    # give the remaining width to track details and controls.
    unit = min(screen_height // 36, screen_width // 64)
    cover_size = min(screen_height - 8 * unit, screen_width * 45 // 100)
    cover_left = 3 * unit
    cover_top = (screen_height - cover_size) // 2
    cover_rect = pygame.Rect(cover_left, cover_top, cover_size, cover_size)
    details_left = cover_rect.right + 3 * unit
    details_width = screen_width - details_left - 3 * unit
    details_rect = pygame.Rect(details_left, cover_top, details_width, cover_size)
    buttons = make_control_buttons(details_rect, unit)

    static_layer = pygame.Surface(screen.get_size()).convert()
    cached_details = None
    cached_artwork = None
    pressed_button = None
    pressed_at = 0
    last_frame = None

    threading.Thread(target=poll_music_assistant, daemon=True).start()
    while True:
        frame_state = display_state.copy()
        track = frame_state["track"]
        error = frame_state["error"]
        artwork = frame_state["artwork"]

        for event in pygame.event.get():
            if event.type == pygame.QUIT or (
                event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE
            ):
                return
            if event.type == pygame.FINGERDOWN:
                # Finger coordinates are fractions of the screen size.
                touch_position = (int(event.x * screen_width), int(event.y * screen_height))
            elif event.type == pygame.MOUSEBUTTONDOWN:
                touch_position = event.pos
            else:
                continue

            hit_button = next(
                (command for command, rect in buttons.items() if rect.collidepoint(touch_position)),
                None,
            )
            print("tap", touch_position, "button:", hit_button, flush=True)
            # A touchscreen may send both a finger event and a mouse event.
            current_time = time.time()
            if hit_button and track and not error and current_time - pressed_at > 0.25:
                pressed_button = hit_button
                pressed_at = current_time
                threading.Thread(
                    target=send_player_command,
                    args=(hit_button, track["player_id"]),
                    daemon=True,
                ).start()

        if time.time() - pressed_at > 0.3:
            pressed_button = None

        # Redraw when a value changes or when the next second begins.
        frame = (int(time.time()), track, error, artwork, pressed_button)
        if frame == last_frame:
            time.sleep(0.05)
            continue
        last_frame = frame

        if error or not track:
            draw_idle_screen(screen, unit, error)
        else:
            track_details = (track["title"], track["artist"], track["album"])
            # Cache the cover and text separately from the changing controls and timer.
            if artwork is not cached_artwork or track_details != cached_details:
                background, accent = artwork_colors(artwork)
                static_layer.fill(background)
                draw_album_cover(static_layer, artwork, cover_rect)
                draw_track_details(static_layer, track, details_rect, unit, accent)
                cached_artwork = artwork
                cached_details = track_details

            screen.blit(static_layer, (0, 0))
            draw_player_status(screen, track, details_rect, unit)
            draw_playback_controls(
                screen, buttons, pressed_button, track["is_playing"], unit, background, accent
            )
            draw_playback_progress(screen, track, details_rect, unit, accent)

        pygame.display.flip()


if __name__ == "__main__":
    main()
