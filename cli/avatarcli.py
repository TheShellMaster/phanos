#!/usr/bin/env python3
"""
avatarcli — Phanos, an animated phoenix in the terminal.
Improved with natural easing, spring physics, and more expressive states.
"""

import argparse
import math
import os
import random
import shutil
import struct
import sys
import time
import zlib

# ANSI sequences
RESET = "\x1b[0m"
HOME = "\x1b[H"
CLEAR = "\x1b[2J"
HIDE = "\x1b[?25l"
SHOW = "\x1b[?25h"
ALT_ON = "\x1b[?1049h"
ALT_OFF = "\x1b[?1049l"

# Color palette — warm gold/white phoenix on teal/green background
GOLD_DEEP = (214, 94, 18)
GOLD = (255, 184, 48)
GOLD_LIGHT = (255, 222, 118)
GOLD_PALE = (255, 238, 180)
WHITE_WARM = (255, 248, 228)
WHITE_HOT = (255, 255, 245)
EMBER = (255, 140, 30)
EMBER_DIM = (180, 70, 12)
ASH = (48, 34, 16)
ASH_LIGHT = (80, 60, 30)

# Background stops (deep teal → forest green)
BG_STOPS = (
    (0.00, (4, 10, 34)),
    (0.22, (5, 22, 52)),
    (0.48, (6, 42, 60)),
    (0.72, (8, 58, 56)),
    (1.00, (11, 64, 40)),
)


def lerp(a, b, t):
    """Linear interpolation."""
    return a + (b - a) * t


def lerp_color(a, b, t):
    """Linear interpolate RGB color."""
    return (
        lerp(a[0], b[0], t),
        lerp(a[1], b[1], t),
        lerp(a[2], b[2], t),
    )


def ease_out_cubic(t):
    """Strong ease-out: cubic-bezier(0.23, 1, 0.32, 1) equivalent."""
    return 1 - pow(1 - t, 3)


def ease_in_out_cubic(t):
    """Strong ease-in-out: cubic-bezier(0.77, 0, 0.175, 1) equivalent."""
    return 4 * t * t * t if t < 0.5 else 1 - pow(-2 * t + 2, 3) / 2


def ease_out_expo(t):
    """Exponential ease-out for snappy UI feel."""
    return 1 - pow(2, -10 * t) if t < 1 else 1


def ease_out_back(t):
    """Back ease-out with slight overshoot for playful feel."""
    c1 = 1.70158
    c3 = c1 + 1
    return c3 * pow(t, 3) - c1 * pow(t, 2)


def spring_step(current, target, dt, stiffness=30, damping=8):
    """Single step of a damped spring. Returns new position and velocity."""
    # Critically damped spring approximation
    force = stiffness * (target - current)
    # We track velocity implicitly through the exponential approach
    k = 1 - math.exp(-dt * damping)
    return current + (target - current) * k


# Color gradients for different phoenix parts
def feather_color(u):
    """Main feather gradient: deep gold → gold → pale gold → warm white."""
    if u < 0.30:
        return lerp_color(GOLD_DEEP, GOLD, u / 0.30), lerp(0.75, 1.0, u / 0.30)
    if u < 0.65:
        return lerp_color(GOLD, GOLD_LIGHT, (u - 0.30) / 0.35), 1.0
    if u < 0.90:
        return lerp_color(GOLD_LIGHT, GOLD_PALE, (u - 0.65) / 0.25), 1.0
    return lerp_color(GOLD_PALE, WHITE_WARM, (u - 0.90) / 0.10), lerp(1.0, 0.6, (u - 0.90) / 0.10)


def white_gold_color(u):
    """White-gold for secondary feathers."""
    if u < 0.45:
        return lerp_color(GOLD_PALE, WHITE_WARM, u / 0.45), 1.0
    return lerp_color(WHITE_WARM, WHITE_HOT, (u - 0.45) / 0.55), lerp(1.0, 0.4, (u - 0.45) / 0.55)


def aurora_color(u):
    """Tail feather gradient: deep → bright → pale."""
    if u < 0.35:
        return lerp_color(GOLD_DEEP, GOLD, u / 0.35), 1.0
    if u < 0.70:
        return lerp_color(GOLD, GOLD_LIGHT, (u - 0.35) / 0.35), 1.0
    return lerp_color(GOLD_LIGHT, WHITE_WARM, (u - 0.70) / 0.30), lerp(1.0, 0.5, (u - 0.70) / 0.30)


def ember_color(u):
    """Ember particles for 'hurle' state."""
    if u < 0.5:
        return lerp_color(EMBER, GOLD, u / 0.5), lerp(1.0, 0.3, u / 0.5)
    return lerp_color(GOLD, GOLD_LIGHT, (u - 0.5) / 0.5), lerp(0.3, 0.05, (u - 0.5) / 0.5)


# Disc stamp cache for fast circular drawing
_STAMPS = {}


def disc_stamp(radius):
    """Generate a circular stamp with soft falloff."""
    key = round(radius * 4.0) / 4.0
    stamp = _STAMPS.get(key)
    if stamp is not None:
        return stamp
    r = max(0.25, key)
    ir = int(math.ceil(r))
    points = []
    minx = miny = 10**9
    maxx = maxy = -10**9
    for dy in range(-ir, ir + 1):
        for dx in range(-ir, ir + 1):
            d2 = dx * dx + dy * dy
            if d2 > r * r:
                continue
            # Smooth falloff with slight curve
            a = (1.0 - math.sqrt(d2) / r) ** 1.3 * 1.8
            if a <= 0.0:
                continue
            a = min(1.0, a)
            points.append((dx, dy, a))
            minx = min(minx, dx)
            maxx = max(maxx, dx)
            miny = min(miny, dy)
            maxy = max(maxy, dy)
    stamp = (tuple(points), minx, maxx, miny, maxy)
    _STAMPS[key] = stamp
    return stamp


class Scene:
    """Off-screen RGB buffer with half-block rendering."""

    def __init__(self, w, h):
        self.w = w
        self.h = h
        self.px = [0.0] * (w * h * 3)
        self.base = [0.0] * (w * h * 3)
        self.build_background()

    def build_background(self):
        for y in range(self.h):
            v = y / max(1, self.h - 1)
            for x in range(self.w):
                u = x / max(1, self.w - 1)
                # Interpolate background stops
                for i in range(len(BG_STOPS) - 1):
                    v0, c0 = BG_STOPS[i]
                    v1, c1 = BG_STOPS[i + 1]
                    if v <= v1 or i == len(BG_STOPS) - 2:
                        k = 0.0 if v1 == v0 else (v - v0) / (v1 - v0)
                        k = max(0.0, min(1.0, k))
                        r, g, b = lerp_color(c0, c1, k)
                        break
                # Subtle vignette
                vignette = 1.0 - 0.28 * ((u - 0.5) ** 2 + (v - 0.5) ** 2) * 2.2
                idx = (y * self.w + x) * 3
                self.base[idx] = r * vignette
                self.base[idx + 1] = g * vignette
                self.base[idx + 2] = b * vignette

    def refresh_background(self):
        self.px[:] = self.base

    def disc(self, cx, cy, radius, color, alpha=1.0, mode="add"):
        if radius <= 0 or alpha <= 0:
            return
        points, minx, maxx, miny, maxy = disc_stamp(radius)
        ix = int(cx + 0.5) if cx >= 0 else int(cx - 0.5)
        iy = int(cy + 0.5) if cy >= 0 else int(cy - 0.5)
        w = self.w
        px = self.px
        c0, c1, c2 = color
        inside = (
            ix + minx >= 0 and ix + maxx < w
            and iy + miny >= 0 and iy + maxy < self.h
        )
        if mode == "blend":
            for dx, dy, a in points:
                aa = a * alpha
                x = ix + dx
                y = iy + dy
                if not inside and (x < 0 or y < 0 or x >= w or y >= self.h):
                    continue
                i = (y * w + x) * 3
                inv = 1.0 - aa
                px[i] = px[i] * inv + c0 * aa
                px[i + 1] = px[i + 1] * inv + c1 * aa
                px[i + 2] = px[i + 2] * inv + c2 * aa
            return
        for dx, dy, a in points:
            aa = a * alpha
            x = ix + dx
            y = iy + dy
            if not inside and (x < 0 or y < 0 or x >= w or y >= self.h):
                continue
            i = (y * w + x) * 3
            px[i] += c0 * aa
            px[i + 1] += c1 * aa
            px[i + 2] += c2 * aa

    def ellipse(self, cx, cy, rx, ry, color, alpha=1.0, mode="add"):
        if rx <= 0 or ry <= 0:
            return
        px = self.px
        w = self.w
        c0, c1, c2 = color
        y0 = max(0, int(cy - ry - 1))
        y1 = min(self.h - 1, int(cy + ry + 1))
        sqrt = math.sqrt
        for y in range(y0, y1 + 1):
            dy = (y - cy) / ry
            inside = 1.0 - dy * dy
            if inside <= 0.0:
                continue
            half = rx * sqrt(inside)
            xa = max(0, int(cx - half - 1))
            xb = min(w - 1, int(cx + half + 1))
            ibase = y * w * 3
            for x in range(xa, xb + 1):
                gap = half - abs(x - cx)
                if gap < -1.0:
                    continue
                a = min(1.0, max(0.0, (gap + 1.0) * 0.55)) * alpha
                j = ibase + x * 3
                if mode == "blend":
                    inv = 1.0 - a
                    px[j] = px[j] * inv + c0 * a
                    px[j + 1] = px[j + 1] * inv + c1 * a
                    px[j + 2] = px[j + 2] * inv + c2 * a
                    continue
                px[j] += c0 * a
                px[j + 1] += c1 * a
                px[j + 2] += c2 * a

    def feather(self, x0, y0, angle, length, thickness, color_fn,
                droop=0.0, sway=0.0, phase=0.0, t=0.0, rim=False):
        """Draw a curved feather with optional rim glow."""
        spacing = max(0.4, thickness * 0.55)
        steps = max(10, int(length / spacing))
        c = math.cos(angle)
        s = math.sin(angle)
        path = []
        for j in range(steps + 1):
            u = j / steps
            # Wave motion along feather
            wave = sway * math.sin(u * math.pi * 2.0 + t * 2.8 + phase)
            d = length * u
            x = x0 + c * d
            y = y0 + s * d + droop * math.sin(math.pi * u) + wave
            # Taper toward tip
            rad = thickness * (1.0 - 0.78 * u) + 0.18
            path.append((x, y, rad))

        if rim:
            # Dark rim along first 85% of feather
            rim_path = path[: max(3, int(len(path) * 0.85))]
            for x, y, rad in rim_path[::2]:
                self.disc(x, y, rad + 0.75, (3, 7, 16), 0.55, mode="blend")

        # Subtle glow at 30% and 75% along feather
        glow_a = int(steps * 0.28)
        glow_b = int(steps * 0.72)
        for j, (x, y, rad) in enumerate(path):
            color, a = color_fn(j / steps)
            if j == glow_a or j == glow_b:
                self.disc(x, y, rad * 2.2, color, 0.06 * a)
            self.disc(x, y, rad, color, a * 0.92, mode="blend")

    def render(self):
        """Render to half-block ANSI (▀ upper half, ▄ lower half combined)."""
        w = self.w
        h = self.h
        prev_fg = None
        prev_bg = None
        fg_cache = {}
        bg_cache = {}
        out = [HOME]
        for y in range(0, h - 1, 2):
            line = []
            top = y
            bottom = y + 1
            append = line.append
            px = self.px
            for x in range(w):
                i1 = (top * w + x) * 3
                i2 = (bottom * w + x) * 3

                # Upper half pixel (foreground)
                r = int(max(0, min(255, px[i1])))
                g = int(max(0, min(255, px[i1 + 1])))
                b = int(max(0, min(255, px[i1 + 2])))
                # Quantize to 32 levels for cache efficiency
                r &= -8
                g &= -8
                b &= -8
                key = r * 1024 + g * 32 + b
                fg = fg_cache.get(key)
                if fg is None:
                    fg = "\x1b[38;2;%d;%d;%dm" % (r, g, b)
                    fg_cache[key] = fg
                if key != prev_fg:
                    append(fg)
                    prev_fg = key

                # Lower half pixel (background)
                r = int(max(0, min(255, px[i2])))
                g = int(max(0, min(255, px[i2 + 1])))
                b = int(max(0, min(255, px[i2 + 2])))
                r &= -8
                g &= -8
                b &= -8
                key = r * 1024 + g * 32 + b
                bg = bg_cache.get(key)
                if bg is None:
                    bg = "\x1b[48;2;%d;%d;%dm" % (r, g, b)
                    bg_cache[key] = bg
                if key != prev_bg:
                    append(bg)
                    prev_bg = key

                append("\u2580")  # Upper half block
            out.append("".join(line))
            out.append("\n")
        out.append(RESET)
        return "".join(out)


# State labels shown under the phoenix
LABELS = {
    "dort": "dort  z z z",
    "reveil": "se réveille",
    "regarde": "regarde",
    "bat": "bat des ailes",
    "hurle": "hurle !",
    "vole": "s'envole",
}

# Animation profiles: (amplitude, eye_openness, drop, wing_rate, beak_open)
PROFILES = {
    "dort": (0.08, 0.0, 1.0, 0.8, 0.0),
    "reveil": (1.10, 1.0, 0.0, 7.0, 0.0),
    "regarde": (0.45, 1.0, 0.0, 3.0, 0.0),
    "bat": (1.35, 1.0, 0.0, 9.5, 0.0),
    "hurle": (1.25, 1.0, 0.0, 7.5, 1.0),
    "vole": (1.15, 1.0, 0.0, 10.0, 0.0),
}

# ZZZ pattern for sleeping
Z_ROWS = ("111", "001", "010", "100", "111")


class Phoenix:
    """Phoenix state machine with spring-driven transitions."""

    def __init__(self, rng):
        self.rng = rng
        self.t = 0.0
        # Position in normalized space (-1..1)
        self.x = 0.0
        self.y = 0.2
        self.tx = 0.0
        self.ty = 0.0
        self.state = "reveil"
        self.timer = 0.0
        self.duration = 1.4
        # Animation parameters (spring targets)
        self.phase = 0.0
        self.amp = 0.2
        self.eye = 0.3
        self.drop = 0.6
        self.beak = 0.0
        self.look = 0.0
        self.look_timer = 0.0
        self.ztimer = 0.0
        self.shake = 0.0
        self.rings = []      # Shockwave rings for hurle
        self.zzz = []        # ZZZ bubbles for dort
        self.event = None    # One-shot events
        # Spring velocities for smoother interpolation
        self._vel_amp = 0.0
        self._vel_eye = 0.0
        self._vel_drop = 0.0
        self._vel_beak = 0.0
        self._vel_phase = 0.0
        self._vel_look = 0.0

    def enter(self, state):
        """Transition to a new state with spring initialization."""
        self.state = state
        self.timer = 0.0
        r = self.rng
        if state == "regarde":
            self.duration = r.uniform(2.5, 4.5)
            self.look_timer = 0.0
        elif state == "vole":
            for _ in range(8):
                self.tx = r.uniform(-1.0, 1.0)
                self.ty = r.uniform(-0.75, 0.75)
                if (self.tx - self.x) ** 2 + (self.ty - self.y) ** 2 > 0.45:
                    break
            self.duration = 7.0
        elif state == "bat":
            self.duration = r.uniform(1.6, 2.8)
        elif state == "hurle":
            self.duration = 1.8
            self.event = "hurle"
            for i in range(5):
                self.rings.append([-0.15 * i, (i - 2.0) * 0.16])
        elif state == "dort":
            self.duration = r.uniform(5.5, 10.0)
            self.ztimer = 0.5
        elif state == "reveil":
            self.duration = r.uniform(1.4, 2.0)
        # Reset spring velocities on state change
        self._vel_amp = self._vel_eye = self._vel_drop = self._vel_beak = 0.0

    def next_state(self):
        """Autonomous state transitions with weighted probabilities."""
        if self.state in ("dort", "reveil"):
            self.enter("reveil" if self.state == "dort" else "regarde")
            return
        if self.state == "vole":
            self.enter("regarde")
            return
        r = self.rng.random()
        if r < 0.32:
            self.enter("vole")
        elif r < 0.50:
            self.enter("bat")
        elif r < 0.64:
            self.enter("hurle")
        elif r < 0.82:
            self.enter("regarde")
        else:
            self.enter("dort")

    def _spring(self, current, target, dt, stiffness=28, damping=7):
        """Spring interpolation with velocity tracking."""
        # Simple spring: x += (target - x) * (1 - exp(-dt * damping))
        # with adaptive stiffness based on distance
        dist = abs(target - current)
        k = 1.0 - math.exp(-dt * (damping + stiffness * 0.02 * dist))
        return current + (target - current) * k

    def update(self, dt):
        if dt <= 0:
            return
        dt = min(dt, 0.05)  # Cap at 50ms for stability
        self.t += dt
        self.timer += dt

        amp_t, eye_t, drop_t, rate, beak_t = PROFILES[self.state]

        # Spring-driven parameter interpolation (feels more alive)
        self.amp = self._spring(self.amp, amp_t, dt, 30, 8)
        self.eye = self._spring(self.eye, eye_t, dt, 25, 7)
        self.drop = self._spring(self.drop, drop_t, dt, 20, 6)
        self.beak = self._spring(self.beak, beak_t, dt, 35, 10)

        # Phase advances with amplitude modulation
        self.phase += dt * rate * (0.55 + 0.85 * self.amp)

        # State-specific behaviors
        if self.state == "regarde":
            self.look_timer -= dt
            if self.look_timer <= 0.0:
                # Smooth look transition with spring
                self.look = self._spring(self.look, self.rng.uniform(-1.0, 1.0), dt, 15, 4)
                self.look_timer = self.rng.uniform(0.8, 2.0)
            else:
                # Gentle return to center
                self.look = self._spring(self.look, 0.0, dt, 8, 3)

        elif self.state == "vole":
            # Move toward target with spring
            k2 = 1.0 - math.exp(-dt * 1.8)
            self.x += (self.tx - self.x) * k2
            self.y += (self.ty - self.y) * k2
            vx = self.tx - self.x
            vy = self.ty - self.y
            # Look toward movement direction
            want = max(-1.0, min(1.0, vx * 2.8))
            self.look = self._spring(self.look, want, dt, 20, 6)
            # Arrive at target
            if abs(vx) < 0.04 and abs(vy) < 0.04:
                self.next_state()
                return

        elif self.state == "bat":
            # Gentle hover upward
            self.y = self._spring(self.y, -0.08, dt, 12, 4)

        elif self.state == "hurle":
            # Shockwave decay with cubic easing
            progress = min(1.0, self.timer / self.duration)
            self.shake = (1.0 - progress) ** 1.8 * 0.95
            # Beak pulses
            self.beak = max(self.beak, 0.7 + 0.3 * math.sin(self.t * 25.0))

        elif self.state == "dort":
            self.ztimer -= dt
            if self.ztimer <= 0.0:
                self.ztimer = 0.9
                if len(self.zzz) < 8:
                    self.zzz.append([self.rng.uniform(-0.35, 0.35), 0.0])
            # Very subtle breathing
            self.amp = max(self.amp, 0.05 + 0.03 * math.sin(self.t * 0.7))

        # Decay shake
        if self.shake > 0:
            self.shake = max(0.0, self.shake - dt * 2.5)

        # Update rings
        for ring in self.rings:
            ring[0] += dt
        self.rings = [r for r in self.rings if r[0] < 1.4]

        # Update ZZZ bubbles
        for z in self.zzz:
            z[1] += dt
        self.zzz = [z for z in self.zzz if z[1] < 2.8]

        # Check for state timeout
        if self.timer >= self.duration:
            self.next_state()


def draw_z(scene, x, y, size, alpha):
    """Draw a ZZZ bubble."""
    for r, row in enumerate(Z_ROWS):
        for c, ch in enumerate(row):
            if ch == "1":
                scene.disc(
                    x + (c - 1) * size, y + (r - 2) * size, size * 0.55,
                    (255, 246, 214), alpha * 0.85,
                )


def draw_phoenix(scene, ph):
    """Draw the phoenix using layered feathers and shapes."""
    w = scene.w
    h = scene.h
    s = min(w / 46.0, h / 36.0) * 1.35
    if s <= 0:
        return

    t = ph.t
    # Body center with subtle position offset
    cx = w * 0.5 + ph.x * w * 0.18
    cy = h * 0.45 + ph.y * h * 0.18
    # Subtle body bob from wing flaps
    cy += math.sin(ph.phase) * 0.12 * s * min(1.0, ph.amp)
    cy += ph.drop * 0.32 * s
    # Shake offset for hurle
    cx += math.sin(ph.t * 55.0) * 0.12 * s * ph.shake

    flap = math.sin(ph.phase) * ph.amp
    fold = max(0.0, 1.0 - ph.amp / 0.8)

    # === Glow halo behind phoenix ===
    scene.disc(cx, cy + 0.3 * s, 9.0 * s, (3, 7, 14), 0.4, mode="blend")
    scene.disc(cx, cy + 0.3 * s, 13.0 * s, (255, 160, 40), 0.04, mode="blend")

    # === Tail feathers (5 layered) ===
    n_tail = 5
    for i in range(n_tail):
        k = i - (n_tail - 1) / 2.0
        sway = 0.12 * math.sin(t * 1.6 + i * 0.85)
        angle = math.pi / 2.0 + k * 0.22 + sway
        rootx = cx + k * 0.32 * s
        rooty = cy + 2.1 * s
        length = (12.5 - abs(k) * 1.8) * s
        droop = 1.2 * s * math.sin(t * 1.2 + i * 0.65)
        scene.feather(
            rootx, rooty, angle, length, 0.8 * s, aurora_color,
            droop=droop, sway=0.35 * s, phase=i * 0.55, t=t, rim=True,
        )

    # === Wings (two sides) ===
    for side in (-1, 1):
        # Primary feathers (4) - outer wing
        base = -0.08 - 0.65 * flap + fold * 1.45
        for i in range(4):
            f = i / 3.0
            rootx = cx + side * (1.1 + 0.6 * f) * s
            rooty = cy - (2.3 - 1.2 * f) * s
            angle = base - 0.48 + f * 0.58
            if side < 0:
                angle = math.pi - angle
            length = (4.2 + 1.6 * f) * (1.0 - 0.48 * fold) * s
            scene.feather(
                rootx, rooty, angle, length, 0.68 * s, white_gold_color,
                droop=0.55 * s, sway=0.12 * s, phase=f, t=t, rim=True,
            )

        # Secondary feathers (7) - inner wing
        for i in range(7):
            f = i / 6.0
            rootx = cx + side * (1.4 + 0.85 * f) * s
            rooty = cy - (1.7 - 1.35 * f) * s
            angle = base - 0.55 + f * 0.95
            if side < 0:
                angle = math.pi - angle
            length = (11.0 - 3.5 * abs(f - 0.5)) * (1.0 - 0.55 * fold) * s
            thickness = (0.9 - 0.4 * f) * s
            droop = (0.25 + 0.45 * f) * s * (1.0 + 0.25 * flap)
            scene.feather(
                rootx, rooty, angle, length, thickness, feather_color,
                droop=droop, sway=0.22 * s, phase=f * 2.2, t=t, rim=True,
            )

    # === Body ===
    scene.ellipse(cx, cy + 0.35 * s, 2.9 * s, 3.7 * s, (4, 8, 16), 0.7, mode="blend")
    scene.ellipse(cx, cy + 0.30 * s, 2.4 * s, 3.15 * s, (220, 105, 16), 0.92, mode="blend")
    scene.ellipse(cx, cy + 0.05 * s, 2.0 * s, 2.7 * s, (255, 180, 48), 0.92, mode="blend")

    # Chest highlight
    scene.ellipse(cx - 0.38 * s, cy - 0.05 * s, 0.9 * s, 1.65 * s, (255, 228, 145), 0.7, mode="blend")
    # Belly shadow
    scene.ellipse(cx + 1.0 * s, cy + 0.8 * s, 1.0 * s, 1.95 * s, (210, 88, 12), 0.4, mode="blend")

    # === Neck ===
    neckx = cx - 0.14 * s + ph.look * 0.38 * s
    necky = cy - 3.25 * s + ph.drop * 0.62 * s
    scene.ellipse(neckx, necky, 1.5 * s, 2.3 * s, (4, 8, 14), 0.7, mode="blend")
    scene.ellipse(neckx, necky, 1.1 * s, 1.85 * s, (255, 184, 48), 0.92, mode="blend")
    scene.ellipse(neckx - 0.22 * s, necky - 0.12 * s, 0.65 * s, 1.3 * s, (255, 245, 218), 0.9, mode="blend")

    # === Head ===
    headx = cx - 0.55 * s + ph.look * 0.7 * s
    heady = cy - 4.7 * s + ph.drop * 1.2 * s - ph.beak * 0.48 * s
    scene.disc(headx, heady, 1.95 * s, (4, 8, 14), 0.7, mode="blend")
    scene.disc(headx, heady, 1.5 * s, (242, 148, 28), 0.92, mode="blend")
    scene.disc(headx - 0.07 * s, heady - 0.09 * s, 1.18 * s, (255, 249, 228), 1.0, mode="blend")
    # Cheek highlight
    scene.ellipse(headx + 0.16 * s, heady - 0.9 * s, 1.0 * s, 0.58 * s, (255, 172, 38), 0.75, mode="blend")

    # === Beak ===
    beakx = headx - 1.0 * s
    beaky = heady + 0.2 * s
    scene.feather(
        beakx, beaky, math.pi - 0.14 - ph.beak * 0.42,
        (1.9 + 0.35 * ph.beak) * s, 0.45 * s, lambda u: (GOLD, 1.0),
        droop=0.16 * s, t=t, rim=True,
    )
    if ph.beak > 0.08:
        scene.feather(
            beakx, beaky + 0.14 * s, math.pi - 0.14 + ph.beak * 0.52,
            1.4 * s, 0.32 * s, lambda u: (GOLD_DEEP, 1.0),
            droop=0.18 * s, t=t, rim=True,
        )

    # === Eye ===
    ex = headx - 0.45 * s + ph.look * 0.12 * s
    ey = heady - 0.04 * s
    if ph.eye < 0.5:
        # Closed/squinting eye - small line
        scene.feather(
            ex - 0.3 * s, ey + 0.06 * s, 0.0, 0.62 * s, 0.17 * s,
            lambda u: (ASH, 1.0), t=t,
        )
    else:
        # Open eye with highlight
        scene.disc(ex, ey, 0.33 * s, ASH, 1.0, mode="blend")
        scene.disc(ex - 0.09 * s, ey - 0.08 * s, 0.11 * s, (255, 255, 255), 1.0)

    # === Crown feathers (3) ===
    for i in range(3):
        angle = -math.pi / 2.0 + 0.88 + i * 0.24 + ph.drop * 0.58 + 0.12 * math.sin(t * 2.2 + i)
        rootx = headx + 0.22 * s + i * 0.15 * s
        rooty = heady - 0.8 * s
        length = (2.0 + 0.55 * i) * s
        scene.feather(
            rootx, rooty, angle, length, 0.45 * s, white_gold_color,
            droop=0.6 * s, sway=0.14 * s, phase=i * 1.4, t=t, rim=True,
        )

    # === Shockwave rings (hurle) ===
    for age, dx in ph.rings:
        if age < 0.0:
            continue
        rr = (0.9 + age * 12.0) * s
        alpha = max(0.0, 1.0 - age / 1.2) * 0.8
        bx = beakx - 0.55 * s + dx * s
        by = beaky
        n = max(18, int(2.0 * math.pi * rr / 1.4))
        for j in range(n):
            a = 2.0 * math.pi * j / n
            scene.disc(
                bx + math.cos(a) * rr, by + math.sin(a) * rr * 0.68,
                0.42 * s, (255, 244, 185), alpha,
            )

    # === ZZZ bubbles (dort) ===
    for dx, age in ph.zzz:
        zx = headx + dx * s + age * 1.1 * s
        zy = heady - 1.4 * s - age * 1.6 * s
        draw_z(scene, zx, zy, 0.62 * s, max(0.0, 1.0 - age / 2.8) * 1.0)


def draw_scene(scene, ph):
    scene.refresh_background()
    draw_phoenix(scene, ph)


def render_frame(scene, ph):
    draw_scene(scene, ph)
    return scene.render()


def write_png(path, scene, scale=4):
    """Write scene to PNG file."""
    w = scene.w
    h = scene.h
    raw = bytearray()
    for y in range(h):
        row = bytearray()
        for x in range(w):
            i = (y * w + x) * 3
            r = min(255, max(0, int(scene.px[i])))
            g = min(255, max(0, int(scene.px[i + 1])))
            b = min(255, max(0, int(scene.px[i + 2])))
            row.extend(bytes((r, g, b)) * scale)
        for _ in range(scale):
            raw.append(0)  # PNG filter byte
            raw.extend(row)

    def chunk(tag, data):
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", w * scale, h * scale, 8, 2, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )
    with open(path, "wb") as f:
        f.write(png)


def terminal_size(cols, rows):
    size = shutil.get_terminal_size(fallback=(100, 32))
    if cols > 0:
        size = (cols, size[1])
    if rows > 0:
        size = (size[0], rows)
    return max(20, size[0]), max(8, size[1])


def run_snapshot(args):
    cols, rows = terminal_size(args.cols or 120, args.rows or 40)
    scene = Scene(cols, (rows - 1) * 2)
    rng = random.Random(args.seed if args.seed is not None else 7)
    ph = Phoenix(rng)
    if args.state:
        ph.enter(args.state)
    dt = 1.0 / 60.0
    elapsed = 0.0
    while elapsed < args.time:
        ph.update(dt)
        elapsed += dt
    draw_scene(scene, ph)
    write_png(args.snapshot, scene, max(1, args.scale))
    sys.stdout.write("%s (%dx%d px)\n" % (
        args.snapshot, scene.w * max(1, args.scale), scene.h * max(1, args.scale)
    ))


def animate(args):
    out = sys.stdout
    tty = out.isatty()
    out.write("\x1b]0;PHANOS \u2014 avatarcli\x07")
    if tty:
        out.write(ALT_ON + HIDE + CLEAR)
    start = time.monotonic()
    target = 1.0 / max(1.0, args.fps)
    ph = Phoenix(random.Random(args.seed))
    if args.state:
        ph.enter(args.state)
    scene = None
    size = None
    rows_now = 0
    cols_now = 0
    last = 0.0
    debug_path = os.environ.get("PHANOS_DEBUG")
    last_debug = 0.0
    try:
        while True:
            cols, rows = terminal_size(args.cols, args.rows)
            if (cols, rows) != size:
                size = (cols, rows)
                cols_now, rows_now = cols, rows
                scene = Scene(cols, max(4, rows - 1) * 2)
            t = time.monotonic() - start
            dt = t - last
            last = t
            if debug_path and t - last_debug >= 1.0:
                last_debug = t
                with open(debug_path, "a") as dbg:
                    dbg.write("%.2f %s x=%.2f y=%.2f amp=%.2f\n" % (
                        t, ph.state, ph.x, ph.y, ph.amp,
                    ))
            if ph.event == "hurle":
                if args.sound:
                    out.write("\a")
                ph.event = None
            frame = render_frame(scene, ph)
            if rows_now >= 6 and cols_now >= 22:
                label = "P H A N O S \u2014 " + LABELS[ph.state]
                pad = max(0, (cols_now - len(label)) // 2)
                frame += "\x1b[%d;1H\x1b[2K\x1b[38;2;255;216;124m%s%s\x1b[0m" % (
                    rows_now, " " * pad, label,
                )
            out.write(frame)
            out.flush()
            if args.duration and t >= args.duration:
                break
            spent = time.monotonic() - start - t
            time.sleep(max(0.0, target - spent))
    except KeyboardInterrupt:
        pass
    finally:
        if tty:
            out.write(RESET + SHOW + ALT_OFF)
        out.flush()


def main():
    parser = argparse.ArgumentParser(
        prog="avatarcli",
        description="Phanos, un phénix d'or et de blanc animé dans le terminal.",
    )
    parser.add_argument("--fps", type=float, default=30.0,
                        help="Target frames per second (default: 30)")
    parser.add_argument("--duration", type=float, default=0.0,
                        help="Run for N seconds then exit (0 = infinite)")
    parser.add_argument("--cols", type=int, default=0,
                        help="Force terminal columns (0 = auto)")
    parser.add_argument("--rows", type=int, default=0,
                        help="Force terminal rows (0 = auto)")
    parser.add_argument("--snapshot", metavar="PNG",
                        help="Write a single PNG frame and exit")
    parser.add_argument("--time", type=float, default=1.8,
                        help="Simulation time before snapshot (seconds)")
    parser.add_argument("--scale", type=int, default=4,
                        help="PNG pixel scale multiplier (default: 4)")
    parser.add_argument("--seed", type=int, default=None,
                        help="Random seed for reproducible runs")
    parser.add_argument("--sound", action="store_true",
                        help="Emit BEL (beep) on hurle state")
    parser.add_argument("--state", default=None, choices=sorted(LABELS),
                        help="Force initial state: dort, reveil, regarde, bat, hurle, vole")
    args = parser.parse_args()
    if args.snapshot:
        run_snapshot(args)
    else:
        animate(args)


if __name__ == "__main__":
    main()