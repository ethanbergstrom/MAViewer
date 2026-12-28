#!/usr/bin/env python3
"""Now-playing screen for Music Assistant. Needs only python3-pygame."""
import io, json, os, signal, sys, threading, time
import urllib.request
import pygame

URL = os.environ.get("MA_URL", "http://homeassistant.local:8095").rstrip("/")
TOKEN = os.environ.get("MA_TOKEN", "")
PLAYER = os.environ.get("MA_PLAYER", "").strip().lower()
POLL = float(os.environ.get("MA_POLL", "3"))

state = {"track": None, "art": None, "error": "Connecting to Music Assistant"}
wake = threading.Event()
hold = {"id": None, "until": 0}  # keep the screen on a player just touched


def api(command, **args):
    body = json.dumps({"message_id": "1", "command": command, "args": args}).encode()
    req = urllib.request.Request(URL + "/api", body, {
        "Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        data = json.load(r)
    return data["result"] if isinstance(data, dict) and "result" in data else data


def status(p):
    return p.get("playback_state") or p.get("state")


def name_of(p):
    return p.get("display_name") or p.get("name") or "Player"


def leading(p):
    """Playing on its own or leading, not just following a group."""
    return (status(p) == "playing" and p.get("current_media")
            and not p.get("synced_to") and not p.get("active_group"))


def pick(players, last_id):
    if PLAYER:
        return next((p for p in players if PLAYER in (
            name_of(p).lower(), p["player_id"].lower())), None)
    playing = [p for p in players if leading(p)]
    for p in playing:
        if p["player_id"] == last_id:
            return p
    if playing:
        return playing[0]
    return next((p for p in players if p["player_id"] == last_id), None)


def command(name, player_id):
    hold.update(id=player_id, until=time.time() + 60)
    try:
        api("players/cmd/" + name, player_id=player_id)
    except Exception as e:
        print(name, e, file=sys.stderr)
    time.sleep(0.5)  # give the player a moment to report its new state
    wake.set()


def fetch_art(url):
    if "/imageproxy" in url and "size=" not in url:
        url += ("&" if "?" in url else "?") + "size=512"
    if url.startswith("/"):
        url = URL + url
    with urllib.request.urlopen(url, timeout=15) as r:
        return pygame.image.load(io.BytesIO(r.read()))


def poll():
    last_id, art_url = None, None
    started = {}  # player id -> when it began playing
    while True:
        try:
            players = api("players/all")
            held = hold["id"] if time.time() < hold["until"] else None
            now = time.time()
            started = {x["player_id"]: started.get(x["player_id"], now)
                       for x in players if leading(x)}
            p = next((x for x in players if x["player_id"] == held), None)
            # Playback moved: the held player stopped and another just started
            if p and status(p) != "playing" and any(now - t < 30 for t in started.values()):
                p, held, hold["until"] = None, None, 0
            p = p or pick(players, last_id)
            media = p and p.get("current_media")
            if media and (status(p) in ("playing", "paused") or p["player_id"] == held):
                last_id = p["player_id"]
                elapsed = media.get("elapsed_time")
                stamp = media.get("elapsed_time_last_updated")
                if elapsed is None:
                    elapsed = p.get("elapsed_time")
                    stamp = p.get("elapsed_time_last_updated")
                url = media.get("image_url")
                if url != art_url:
                    try:
                        state["art"] = fetch_art(url) if url else None
                        art_url = url
                    except Exception as e:
                        print("art:", e, file=sys.stderr)
                        state["art"] = None
                state["track"] = {
                    "title": media.get("title") or "Unknown title",
                    "artist": media.get("artist") or "",
                    "album": media.get("album") or "",
                    "duration": media.get("duration") or 0,
                    "elapsed": elapsed, "stamp": stamp or time.time(),
                    "playing": status(p) == "playing", "player": name_of(p), "id": p["player_id"]}
            else:
                state["track"] = None
            state["error"] = None
        except urllib.error.HTTPError as e:
            state["error"] = ("Token rejected. Check MA_TOKEN"
                              if e.code in (401, 403) else f"Server error {e.code}")
        except Exception as e:
            print("poll:", e, file=sys.stderr)
            state["error"] = "Can't reach Music Assistant at " + URL
        wake.wait(POLL)
        wake.clear()


fonts = {}


def font(size, bold=False):
    if (size, bold) not in fonts:
        path = "/usr/share/fonts/truetype/dejavu/DejaVuSans%s.ttf" % ("-Bold" if bold else "")
        fonts[size, bold] = pygame.font.Font(path if os.path.exists(path) else None, size)
    return fonts[size, bold]


def wrap(text, f, width, lines):
    out, cur = [], ""
    for word in text.split():
        test = (cur + " " + word).strip()
        if cur and f.size(test)[0] > width:
            out.append(cur)
            cur = word
        else:
            cur = test
    out.append(cur)
    cut = len(out) > lines
    out = out[:lines]
    for i, line in enumerate(out):
        if f.size(line)[0] > width or (cut and i == lines - 1):
            while line and f.size(line + "…")[0] > width:
                line = line[:-1]
            out[i] = line + "…"
    return out


def mmss(s):
    return "%d:%02d" % divmod(int(s), 60)


def colours(art):
    """Background and accent taken from the cover."""
    if not art:
        return (18, 24, 32), (220, 225, 232)
    r, g, b = pygame.transform.average_color(art)[:3]
    top = max(r, g, b, 1)
    bg = tuple(int(c * min(1, 55 / top)) for c in (r, g, b))
    accent = tuple(int(90 + 165 * c / top) for c in (r, g, b))
    return bg, accent


def draw_icon(surf, name, rect, colour):
    cx, cy = rect.center
    r = rect.height // 4

    def tri(x, d):  # triangle pointing right (d=1) or left (d=-1)
        pygame.draw.polygon(surf, colour, [(x - d * r // 2, cy - r), (x - d * r // 2, cy + r), (x + d * r // 2, cy)])

    def bar(x, y, w, h):
        pygame.draw.rect(surf, colour, (x - w // 2, y - h // 2, w, h))

    t = max(3, r // 3)
    if name == "play":
        tri(cx, 1)
    elif name == "pause":
        bar(cx - r // 2, cy, t, 2 * r)
        bar(cx + r // 2, cy, t, 2 * r)
    elif name in ("next", "previous"):
        d = 1 if name == "next" else -1
        tri(cx - d * r // 3, d)
        bar(cx + d * r // 2, cy, t, 2 * r)


def main():
    pygame.display.init()
    pygame.font.init()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    screen = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
    pygame.mouse.set_visible(False)
    W, H = screen.get_size()
    u = min(H // 36, W // 64)
    size = min(H - 8 * u, W * 45 // 100)
    ax, ay = 3 * u, (H - size) // 2
    tx = ax + size + 3 * u
    tw = W - tx - 3 * u
    threading.Thread(target=poll, daemon=True).start()
    base, key, art, scaled = pygame.Surface((W, H)).convert(), None, None, None
    gap = 2 * u
    bw = (tw - 2 * gap) // 3
    buttons = {n: pygame.Rect(tx + i * (bw + gap), ay + size - 8 * u, bw, 8 * u)
               for i, n in enumerate(("previous", "play_pause", "next"))}
    pressed, pressed_at, drawn = None, 0, None
    white, soft = (255, 255, 255), (200, 204, 210)

    def text(surf, s, f, colour, pos):
        surf.blit(f.render(s, True, colour), pos)

    while True:
        for e in pygame.event.get():
            if e.type == pygame.QUIT or (e.type == pygame.KEYDOWN and e.key == pygame.K_ESCAPE):
                return
            elif e.type in (pygame.MOUSEBUTTONDOWN, pygame.FINGERDOWN):
                if e.type == pygame.FINGERDOWN:  # position is a 0-1 fraction
                    pos = (int(e.x * W), int(e.y * H))
                else:
                    pos = e.pos
                t = state["track"]
                hit = next((n for n, r in buttons.items() if r.collidepoint(pos)), None)
                print("tap", pos, "button:", hit, flush=True)
                # One touch can arrive as both a finger and a mouse event
                if hit and t and not state["error"] and time.time() - pressed_at > 0.25:
                    pressed, pressed_at = hit, time.time()
                    threading.Thread(target=command, args=(hit, t["id"]), daemon=True).start()
        t, err = state["track"], state["error"]
        if time.time() - pressed_at > 0.3:
            pressed = None
        # Redraw once a second, or at once when something changes
        now = (int(time.time()), str(t), err, state["art"], pressed)
        if now == drawn:
            time.sleep(0.05)
            continue
        drawn = now

        if err or not t:
            screen.fill((0, 0, 0))
            clock = font(8 * u, True).render(time.strftime("%H:%M"), True, (150, 155, 165))
            msg = font(u * 3 // 2).render(err or "Nothing playing", True, (100, 105, 115))
            # A few pixels of drift each minute, to vary which pixels stay lit
            dx = int(time.time() // 60) % 9 - 4
            top = (H - clock.get_height() - u - msg.get_height()) // 2
            screen.blit(clock, clock.get_rect(midtop=(W // 2 + dx, top)))
            screen.blit(msg, msg.get_rect(midtop=(W // 2 + dx, top + clock.get_height() + u)))
        else:
            if state["art"] is not art or scaled is None:
                art = state["art"]
                scaled = pygame.Surface((size, size))
                scaled.fill((40, 44, 52))
                if art:
                    w, h = art.get_size()
                    k = size / max(w, h)
                    img = pygame.transform.smoothscale(
                        art.convert(24) if art.get_bitsize() < 24 else art,
                        (int(w * k), int(h * k)))
                    scaled.blit(img, img.get_rect(center=(size // 2, size // 2)))
                key = None
            bg, accent = colours(art)
            new_key = (t["title"], t["artist"], t["album"])
            if new_key != key:  # redraw the static layer only on change
                key = new_key
                base.fill(bg)
                base.blit(scaled, (ax, ay))
                y = ay
                for s, f, c, n in (
                        (t["title"], font(3 * u, True), white, 2),
                        (t["artist"], font(2 * u), accent, 1),
                        (t["album"], font(u * 3 // 2), soft, 1)):
                    if s:
                        for line in wrap(s, f, tw, n):
                            text(base, line, f, c, (tx, y))
                            y += f.get_linesize()
                        y += u
            screen.blit(base, (0, 0))
            where = t["player"] if t["playing"] else "Paused on " + t["player"]
            f = font(u * 5 // 4)
            text(screen, wrap(where, f, tw, 1)[0], f, soft, (tx, ay + 15 * u))
            for n, rect in buttons.items():
                pygame.draw.rect(screen, accent if n == pressed else (48, 52, 60), rect, border_radius=u)
                icon = n if n != "play_pause" else ("pause" if t["playing"] else "play")
                draw_icon(screen, icon, rect, bg if n == pressed else white)
            dur, pos = t["duration"], t["elapsed"]
            if dur and pos is not None:
                if t["playing"]:
                    pos += time.time() - t["stamp"]
                pos = max(0, min(pos, dur))
                y = ay + size - 12 * u
                pygame.draw.rect(screen, (90, 94, 102), (tx, y, tw, u // 3))
                pygame.draw.rect(screen, accent, (tx, y, int(tw * pos / dur), u // 3))
                f = font(u)
                text(screen, mmss(pos), f, soft, (tx, y + u))
                end = f.render(mmss(dur), True, soft)
                screen.blit(end, (tx + tw - end.get_width(), y + u))

        pygame.display.flip()


if __name__ == "__main__":
    main()