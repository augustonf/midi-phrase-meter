#!/usr/bin/env python3
# MIDI Phrase Meter — developed with AI assistance (OpenAI ChatGPT).
# See README.md for development notes and attribution.
"""
Forello Phrase Meter — desktop prototype

USB MIDI clock / transport -> beat-in-bar / 8-bar / 32-bar counters
One aspect-ratio-preserving virtual display with circular progress indicators.

Behavior:
- Boot/reset state: hold at 1 / 1 / 1 and ignore MIDI Clock until START
- MIDI Clock (F8): 24 ticks = one beat
- MIDI Start (FA): reset to 1 / 1 / 1
- MIDI Continue (FB): resume without resetting
- First MIDI Stop (FC): keep counting
    * if F8 continues, follow it
    * if F8 stops, free-run from the measured MIDI-clock period
- Second consecutive MIDI Stop: reset to 1 / 1 / 1 and hold there
- 32-bar phrase -> bar 1: full-white flash

Keyboard test controls:
    M       toggle mock-clock mode
    SPACE   START (resets to 1 / 1 / 1)
    S       STOP
    UP/DOWN change mock BPM
    R       manual reset to 1 / 1 / 1
    F       test white flash
    F11     toggle fullscreen
    F10     toggle MIDI toolbar
    F5      refresh MIDI ports
    F1/H    show/hide keyboard shortcut help
    ESC/Q   close help, close menu, or quit
"""

from __future__ import annotations

import argparse
import math
import os
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass

import pygame
import rtmidi


TIMING_CLOCK = 0xF8
START = 0xFA
CONTINUE = 0xFB
STOP = 0xFC

PPQN = 24
BEATS_PER_BAR = 4
BARS_PER_PHRASE = 32
BEATS_PER_PHRASE = BEATS_PER_BAR * BARS_PER_PHRASE
DEFAULT_BPM = 120.0
FLASH_SECONDS = 0.090

# 4:3 landscape, matching the 320x240 physical TFT orientation.
CANVAS_SIZE = (480, 360)
INITIAL_WINDOW_SIZE = (960, 720)
TEMPO_LONG_BEATS = 16
TEMPO_SHORT_BEATS = 2
TEMPO_DETECT_BEATS = 1
TEMPO_WINDOW_TICKS = PPQN * TEMPO_LONG_BEATS
MIN_TEMPO_SAMPLES = PPQN  # first useful estimate after one beat
TEMPO_CHANGE_THRESHOLD_BPM = 0.40
TEMPO_STABLE_THRESHOLD_BPM = 0.15
TEMPO_STABLE_TICKS_REQUIRED = PPQN * 2


@dataclass(frozen=True)
class MeterSnapshot:
    beat: int
    bar8: int
    bar32: int
    beat_progress: float
    bar8_progress: float
    bar32_progress: float
    bpm: float
    transport_running: bool
    freewheel: bool
    reset_hold: bool
    flashing: bool
    midi_ticks_in_beat: int


class PhraseEngine:
    def __init__(self, default_bpm: float = DEFAULT_BPM):
        self.lock = threading.RLock()

        self.beat_index = 0          # 0..127 = 32 bars of 4/4
        self.tick_in_beat = 0       # 0..23

        self.transport_running = False
        self.freewheel_active = False
        # Initial condition: stopped and parked at 1 / 1 / 1.
        self.reset_hold = True

        self.clock_period = 60.0 / (default_bpm * PPQN)
        # Keep absolute timestamps of recent real MIDI clocks.  A linear
        # regression over tick index vs. arrival time rejects most USB/OS
        # scheduling jitter far better than averaging instantaneous BPM.
        self.clock_times = deque(maxlen=TEMPO_WINDOW_TICKS)
        self.last_real_clock: float | None = None
        self.next_freewheel_tick: float | None = None

        # Adaptive tempo-estimator state. FAST mode follows the most recent
        # one-beat regression during real tempo changes; steady mode uses the
        # long regression for maximum USB-jitter rejection.
        self.tempo_fast_mode = False
        self.tempo_stable_ticks = 0

        self.flash_until = 0.0

    @property
    def bpm(self) -> float:
        return 60.0 / (self.clock_period * PPQN)

    def _advance_tick(self, now: float) -> None:
        self.tick_in_beat += 1

        if self.tick_in_beat >= PPQN:
            self.tick_in_beat = 0
            previous = self.beat_index
            self.beat_index = (self.beat_index + 1) % BEATS_PER_PHRASE

            # The large white flash now marks the full 32-bar phrase boundary.
            if previous == BEATS_PER_PHRASE - 1 and self.beat_index == 0:
                self.flash_until = now + FLASH_SECONDS

    @staticmethod
    def _regression_period(times) -> float | None:
        """Return seconds-per-MIDI-tick from a least-squares fit."""
        n = len(times)
        if n < 3:
            return None

        t0 = times[0]
        x_mean = (n - 1) / 2.0
        y_mean = sum(t - t0 for t in times) / n

        numerator = 0.0
        denominator = 0.0
        for i, t in enumerate(times):
            dx = i - x_mean
            numerator += dx * ((t - t0) - y_mean)
            denominator += dx * dx

        if denominator <= 0.0:
            return None

        period = numerator / denominator
        if 0.005 <= period <= 0.080:
            return period
        return None

    @staticmethod
    def _period_to_bpm(period: float | None) -> float | None:
        if period is None or period <= 0.0:
            return None
        return 60.0 / (period * PPQN)

    def _update_tempo_estimate(self, now: float) -> None:
        """Adaptive MIDI-clock estimator.

        NORMAL mode:
            Use the long regression for excellent rejection of USB/OS jitter.

        FAST mode:
            If the most recent one-beat regression disagrees materially with
            the long estimate, treat it as a real tempo change and immediately
            follow the recent one-beat regression.  Stay in FAST mode until
            the one- and two-beat estimates agree closely for two beats.

        Live phrase position is still advanced ONLY by real F8 messages.
        This estimate is only used for BPM display / STOP freewheel timing.
        """
        self.clock_times.append(now)

        n = len(self.clock_times)
        if n < MIN_TEMPO_SAMPLES:
            return

        all_times = list(self.clock_times)

        long_times = all_times[-min(len(all_times), PPQN * TEMPO_LONG_BEATS):]
        short_times = all_times[-min(len(all_times), PPQN * TEMPO_SHORT_BEATS):]
        detect_times = all_times[-min(len(all_times), PPQN * TEMPO_DETECT_BEATS):]

        long_period = self._regression_period(long_times)
        short_period = self._regression_period(short_times)
        detect_period = self._regression_period(detect_times)

        if detect_period is None:
            return

        detect_bpm = self._period_to_bpm(detect_period)
        long_bpm = self._period_to_bpm(long_period)
        short_bpm = self._period_to_bpm(short_period)

        # Enter FAST mode on a clear recent-vs-long disagreement.
        if (
            not self.tempo_fast_mode
            and long_bpm is not None
            and detect_bpm is not None
            and abs(detect_bpm - long_bpm) >= TEMPO_CHANGE_THRESHOLD_BPM
        ):
            self.tempo_fast_mode = True
            self.tempo_stable_ticks = 0

        if self.tempo_fast_mode:
            # During a real tempo movement, the last beat is the best predictor
            # of what the Digitakt is doing NOW. A full-beat regression still
            # averages 24 F8 messages, so it is far less noisy than raw intervals.
            self.clock_period = detect_period

            # Exit FAST mode only after recent one- and two-beat estimates agree
            # closely for a sustained period. This adds hysteresis and prevents
            # USB packet jitter from toggling modes.
            if short_bpm is not None and detect_bpm is not None:
                if abs(detect_bpm - short_bpm) <= TEMPO_STABLE_THRESHOLD_BPM:
                    self.tempo_stable_ticks += 1
                else:
                    self.tempo_stable_ticks = 0

                if self.tempo_stable_ticks >= TEMPO_STABLE_TICKS_REQUIRED:
                    # The new tempo is now stable. Discard pre-change history so
                    # NORMAL mode cannot be pulled back toward the old tempo.
                    recent = list(short_times)
                    self.clock_times.clear()
                    self.clock_times.extend(recent)

                    self.tempo_fast_mode = False
                    self.tempo_stable_ticks = 0
                    if short_period is not None:
                        self.clock_period = short_period
            return

        # NORMAL / steady tempo.
        if long_period is not None:
            self.clock_period = long_period
        elif short_period is not None:
            self.clock_period = short_period
        else:
            self.clock_period = detect_period

    def on_clock(self, now: float | None = None) -> None:
        now = time.perf_counter() if now is None else now

        with self.lock:
            # Boot/reset-hold state: MIDI Clock may already be present, but the
            # phrase meter must remain parked at 1 / 1 / 1 until START arrives.
            if self.reset_hold and not self.transport_running:
                return

            self._update_tempo_estimate(now)
            self.last_real_clock = now

            # Once freewheel has engaged after STOP, keep it authoritative until
            # START/CONTINUE. This prevents a late isolated F8 from double-counting.
            if not (not self.transport_running and self.freewheel_active):
                self._advance_tick(now)

            if not self.transport_running:
                self.next_freewheel_tick = now + self.clock_period

    def on_start(self, now: float | None = None) -> None:
        now = time.perf_counter() if now is None else now
        with self.lock:
            self.beat_index = 0
            self.tick_in_beat = 0
            self.transport_running = True
            self.freewheel_active = False
            self.reset_hold = False
            self.next_freewheel_tick = None
            self.clock_times.clear()
            self.last_real_clock = None
            self.tempo_fast_mode = False
            self.tempo_stable_ticks = 0
            self.flash_until = 0.0

    def on_continue(self, now: float | None = None) -> None:
        with self.lock:
            self.transport_running = True
            self.freewheel_active = False
            self.reset_hold = False
            self.next_freewheel_tick = None
            self.clock_times.clear()
            self.last_real_clock = None
            self.tempo_fast_mode = False
            self.tempo_stable_ticks = 0

    def on_stop(self, now: float | None = None) -> None:
        now = time.perf_counter() if now is None else now

        with self.lock:
            # If already parked at the initial condition, additional STOPs do nothing.
            if not self.transport_running and self.reset_hold:
                return

            # Second consecutive STOP:
            # reset to 1 / 1 / 1 and HOLD there.
            if not self.transport_running:
                self.beat_index = 0
                self.tick_in_beat = 0
                self.freewheel_active = False
                self.reset_hold = True
                self.next_freewheel_tick = None
                self.flash_until = 0.0
                return

            # First STOP while running:
            # transport stops, but the phrase meter keeps counting.
            self.transport_running = False
            self.freewheel_active = False
            self.reset_hold = False

            if self.last_real_clock is None:
                # We have no measured phase yet. Start free-running from STOP.
                self.freewheel_active = True
                self.next_freewheel_tick = now + self.clock_period
            else:
                self.next_freewheel_tick = self.last_real_clock + self.clock_period

    def manual_reset(self) -> None:
        with self.lock:
            self.beat_index = 0
            self.tick_in_beat = 0
            self.flash_until = 0.0

            if not self.transport_running:
                self.freewheel_active = False
                self.reset_hold = True
                self.next_freewheel_tick = None

    def test_flash(self, now: float | None = None) -> None:
        now = time.perf_counter() if now is None else now
        with self.lock:
            self.flash_until = now + FLASH_SECONDS

    def update_freewheel(self, now: float | None = None) -> None:
        """Call frequently from the UI loop."""
        now = time.perf_counter() if now is None else now

        with self.lock:
            if self.transport_running or self.reset_hold:
                return

            # While stopped, prefer real F8 if it is still arriving.
            # Only declare it gone after ~2.5 expected clock periods.
            if not self.freewheel_active:
                if self.last_real_clock is None:
                    self.freewheel_active = True
                    self.next_freewheel_tick = now + self.clock_period
                elif now - self.last_real_clock >= self.clock_period * 2.5:
                    self.freewheel_active = True
                    # Preserve phase by beginning where the missing F8 ticks
                    # should have occurred, then catch up below.
                    self.next_freewheel_tick = self.last_real_clock + self.clock_period

            if not self.freewheel_active or self.next_freewheel_tick is None:
                return

            # Catch up without accumulating UI-loop timing error.
            # Limit protects us from pathological long stalls.
            catchups = 0
            while now >= self.next_freewheel_tick and catchups < 256:
                tick_time = self.next_freewheel_tick
                self._advance_tick(tick_time)
                self.next_freewheel_tick += self.clock_period
                catchups += 1

            if catchups >= 256:
                self.next_freewheel_tick = now + self.clock_period

    def snapshot(self, now: float | None = None) -> MeterSnapshot:
        now = time.perf_counter() if now is None else now
        with self.lock:
            beat_zero = self.beat_index % BEATS_PER_BAR
            bar_zero = self.beat_index // BEATS_PER_BAR

            # Stepped progress indicators show the CURRENT position as a
            # completed portion of the cycle, but only once playback has begun.
            #
            # Parked / await-START state:
            #   all pies are empty (0%)
            #
            # Running/stopped after START:
            #   Beat:    1 -> 25%,   2 -> 50%,   3 -> 75%,   4 -> 100%
            #   8 bars:  1 -> 12.5% ... 8 -> 100%
            #   32 bars: 1 -> 1/32 ... 16 -> 50% ... 32 -> 100%
            #
            # This gives the visual behavior you asked for:
            #   - start at 0 before PLAY
            #   - as soon as the cycle is on "1", the pie shows the first slice
            #   - half phrase is 50%
            #   - end of phrase is fully filled
            beat_progress = (beat_zero + 1) / BEATS_PER_BAR
            bar8_progress = ((bar_zero % 8) + 1) / 8.0
            bar32_progress = (bar_zero + 1) / BARS_PER_PHRASE

            # In the parked / await-START state, force all pies empty.
            if self.reset_hold:
                beat_progress = 0.0
                bar8_progress = 0.0
                bar32_progress = 0.0

            return MeterSnapshot(
                # Numeric counter 1: beat within the current 4/4 bar.
                beat=beat_zero + 1,

                # Numeric counters 2 and 3 count bars.
                bar8=(bar_zero % 8) + 1,
                bar32=bar_zero + 1,

                # Pies step only when their corresponding number changes.
                beat_progress=beat_progress,
                bar8_progress=bar8_progress,
                bar32_progress=bar32_progress,

                bpm=self.bpm,
                transport_running=self.transport_running,
                freewheel=self.freewheel_active,
                reset_hold=self.reset_hold,
                flashing=now < self.flash_until,
                midi_ticks_in_beat=self.tick_in_beat,
            )


class MidiInput:
    """Re-selectable USB/ALSA MIDI input. Only the selected port is opened."""

    def __init__(self, engine: PhraseEngine):
        self.engine = engine
        self.midi = None
        self.opened_port: str | None = None
        self.last_error = ""

    @staticmethod
    def available_ports() -> list[str]:
        probe = rtmidi.MidiIn()
        try:
            return list(probe.get_ports())
        finally:
            del probe

    def open(self, name: str) -> bool:
        self.close()
        try:
            candidate = rtmidi.MidiIn()
            candidate.ignore_types(sysex=True, timing=False, active_sense=True)
            ports = candidate.get_ports()
            if name not in ports:
                raise RuntimeError("MIDI device is no longer available; press Refresh")
            candidate.open_port(ports.index(name))
            candidate.set_callback(self._callback)
            self.midi = candidate
            self.opened_port = name
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = str(exc)
            if 'candidate' in locals():
                try:
                    candidate.close_port()
                except Exception:
                    pass
            return False

    def _callback(self, event, _data=None) -> None:
        message, _delta = event
        if not message:
            return
        status = message[0]
        now = time.perf_counter()
        if status == TIMING_CLOCK:
            self.engine.on_clock(now)
        elif status == START:
            self.engine.on_start(now)
        elif status == CONTINUE:
            self.engine.on_continue(now)
        elif status == STOP:
            self.engine.on_stop(now)

    def close(self) -> None:
        if self.midi is not None:
            try:
                self.midi.cancel_callback()
            except Exception:
                pass
            try:
                self.midi.close_port()
            except Exception:
                pass
            self.midi = None
        self.opened_port = None


class MockClock:
    def __init__(self, engine: PhraseEngine, bpm: float = DEFAULT_BPM):
        self.engine = engine
        self.bpm = bpm
        self.enabled = False
        self.running = False
        self.next_tick: float | None = None

    @property
    def period(self) -> float:
        return 60.0 / (self.bpm * PPQN)

    def start(self, now: float | None = None) -> None:
        now = time.perf_counter() if now is None else now
        self.engine.on_start(now)
        self.running = True
        self.next_tick = now + self.period

    def stop(self, now: float | None = None) -> None:
        now = time.perf_counter() if now is None else now
        self.running = False
        self.next_tick = None
        self.engine.on_stop(now)

    def update(self, now: float) -> None:
        if not self.enabled or not self.running:
            return

        if self.next_tick is None:
            self.next_tick = now + self.period

        catchups = 0
        while now >= self.next_tick and catchups < 256:
            self.engine.on_clock(self.next_tick)
            self.next_tick += self.period
            catchups += 1

    def change_bpm(self, delta: float) -> None:
        self.bpm = max(30.0, min(300.0, self.bpm + delta))


def draw_pie_progress(
    screen: pygame.Surface,
    center: tuple[int, int],
    radius: int,
    progress: float,
    color: tuple[int, int, int],
) -> None:
    """Draw a pie at native resolution, with antialiased circular outlines."""
    import pygame.gfxdraw

    progress = max(0.0, min(1.0, progress))
    radius = max(2, radius)
    pygame.gfxdraw.filled_circle(screen, *center, radius, (18, 18, 23))
    pygame.gfxdraw.aacircle(screen, *center, radius, (105, 105, 115))

    if progress >= 1.0:
        pygame.gfxdraw.filled_circle(screen, *center, radius - 1, color)
        pygame.gfxdraw.aacircle(screen, *center, radius, (105, 105, 115))
    elif progress > 0.0:
        # Polygon coordinates are calculated directly in physical pixels.
        count = max(12, int(radius * 2.0 * math.pi * progress))
        start = -math.pi / 2
        points = [center]
        for i in range(count + 1):
            angle = start + (math.tau * progress * i / count)
            points.append((
                round(center[0] + (radius - 1) * math.cos(angle)),
                round(center[1] + (radius - 1) * math.sin(angle)),
            ))
        pygame.gfxdraw.filled_polygon(screen, points, color)
        pygame.gfxdraw.aapolygon(screen, points[1:], color)
        pygame.gfxdraw.aacircle(screen, *center, radius, (105, 105, 115))


def draw_mock_display(
    screen: pygame.Surface,
    rect: pygame.Rect,
    snap: MeterSnapshot,
    fonts: dict[str, pygame.font.Font],
) -> None:
    if snap.flashing:
        pygame.draw.rect(screen, (255, 255, 255), rect, border_radius=10)
        return

    pygame.draw.rect(screen, (6, 6, 8), rect, border_radius=10)

    values = (snap.beat, snap.bar8, snap.bar32)
    labels = ("BEAT", "8 BARS", "32 BARS")
    progresses = (
        snap.beat_progress,
        snap.bar8_progress,
        snap.bar32_progress,
    )

    # Distinct colors make the three time scales easy to identify peripherally.
    colors = (
        (45, 190, 220),   # cyan
        (190, 80, 215),   # violet
        (235, 150, 45),   # amber
    )

    centers_x = (
        rect.left + int(rect.width * 0.18),
        rect.left + int(rect.width * 0.50),
        rect.left + int(rect.width * 0.82),
    )

    # Pies are intentionally smaller and sit ABOVE the numbers so the numeric
    # counters remain the strongest / clearest cue on stage.
    pie_y = rect.top + int(rect.height * 0.23)
    pie_radius = max(3, int(rect.height * 0.075))

    number_y = rect.top + int(rect.height * 0.57)
    label_y = rect.top + int(rect.height * 0.83)

    for value, label, progress, color, cx in zip(
        values, labels, progresses, colors, centers_x
    ):
        draw_pie_progress(
            screen,
            (cx, pie_y),
            pie_radius,
            progress,
            color,
        )

        value_surface = fonts["big"].render(str(value), True, (245, 245, 245))
        value_rect = value_surface.get_rect(center=(cx, number_y))
        screen.blit(value_surface, value_rect)

        label_surface = fonts["label"].render(label, True, (145, 145, 155))
        label_rect = label_surface.get_rect(center=(cx, label_y))
        screen.blit(label_surface, label_rect)


def reset_for_input_change(engine: PhraseEngine, default_bpm: float) -> None:
    """Changing the source must not inherit another device's MIDI phase."""
    with engine.lock:
        engine.beat_index = 0
        engine.tick_in_beat = 0
        engine.transport_running = False
        engine.freewheel_active = False
        engine.reset_hold = True
        engine.clock_times.clear()
        engine.last_real_clock = None
        engine.next_freewheel_tick = None
        engine.tempo_fast_mode = False
        engine.tempo_stable_ticks = 0
        engine.clock_period = 60.0 / (default_bpm * PPQN)
        engine.flash_until = 0.0


def fit_rect(area: pygame.Rect, aspect: float = 4.0 / 3.0) -> pygame.Rect:
    """Largest centered 4:3 rectangle inside a given area."""
    w = min(area.width, int(area.height * aspect))
    h = min(area.height, int(w / aspect))
    w = min(area.width, int(h * aspect))
    return pygame.Rect(area.centerx - w // 2, area.centery - h // 2, w, h)


def render_meter(snap: MeterSnapshot, size: tuple[int, int]) -> pygame.Surface:
    """Draw at native window resolution: never resize a rendered text bitmap.

    Font rasterization happens at the exact final pixel size. This keeps
    small captions crisp at any window size, unlike smoothing down a larger
    framebuffer containing pre-rendered text.
    """
    w, h = size
    surface = pygame.Surface((w, h), depth=32)
    surface.fill((6, 6, 8))
    fonts = {
        "big": pygame.font.SysFont("arial,helvetica,dejavusans", max(18, round(h * 0.31)), bold=True),
        "label": pygame.font.SysFont("arial,helvetica,dejavusans", max(12, round(h * 0.070)), bold=True),
    }
    draw_mock_display(surface, pygame.Rect(0, 0, w, h), snap, fonts)
    return surface


def blit_optically_centered_text(
    screen: pygame.Surface,
    text_surface: pygame.Surface,
    left: int,
    center_y: int,
) -> None:
    """Vertically center the visible glyphs, not the font's line-height box.

    Font ascent/descent padding is asymmetric, particularly in macOS font
    fallbacks, so centering a text Surface's bounding rectangle can look off.
    Use the bounding rectangle of actual drawn glyph pixels instead.  The
    helper does not scale the text: rasterization remains pixel-sharp.
    """
    ink_rect = text_surface.get_bounding_rect()
    if ink_rect.height == 0:
        return
    screen.blit(text_surface, (left, round(center_y - ink_rect.centery)))


def ui_px(value: float, scale: float) -> int:
    return max(1, round(value * scale))


def toolbar_rects(width: int, scale: float):
    """Physical-pixel hitboxes shared by drawing and mouse handling."""
    p = lambda n: ui_px(n, scale)
    selector = pygame.Rect(p(10), p(8),
        max(p(60), min(max(p(60), width - p(118)), p(380))), p(34))
    refresh = pygame.Rect(selector.right + p(8), p(8),
        min(p(90), max(0, width - selector.right - p(16))), p(34))
    return selector, refresh


def draw_toolbar(screen: pygame.Surface, font, small_font, selected: str,
                 menu_open: bool, ports: list[str], status: str,
                 bar_height: int = 50, scale: float = 1.0
                 ) -> tuple[pygame.Rect, pygame.Rect, list[tuple[pygame.Rect, str]]]:
    p = lambda n: ui_px(n, scale)
    width = screen.get_width()
    pygame.draw.rect(screen, (23, 24, 30), (0, 0, width, bar_height))
    pygame.draw.line(screen, (54, 56, 65), (0, bar_height - 1), (width, bar_height - 1))
    selector, refresh = toolbar_rects(width, scale)
    pygame.draw.rect(screen, (42, 44, 53), selector, border_radius=p(6))
    pygame.draw.rect(screen, (88, 92, 110), selector, p(1), border_radius=p(6))
    label = selected if selected else "Select MIDI input..."
    max_width = selector.width - p(44)
    while len(label) > 1 and font.size(label)[0] > max_width:
        label = label[:-2] + "…" if not label.endswith("…") else label[:-2] + "…"
    blit_optically_centered_text(screen, font.render(label, True, (245, 245, 250)),
                                 selector.x + p(10), selector.centery)
    arrow_x = selector.right - p(17)
    arrow_y = selector.centery + p(1)
    pygame.draw.polygon(screen, (235, 235, 240),
        [(arrow_x-p(6), arrow_y-p(3)), (arrow_x+p(6), arrow_y-p(3)),
         (arrow_x, arrow_y+p(4))])
    pygame.draw.rect(screen, (50, 78, 93), refresh, border_radius=p(6))
    if refresh.width >= p(65):
        blit_optically_centered_text(screen, font.render("Refresh", True, (242,242,248)),
                                     refresh.x + p(10), refresh.centery)
    elif refresh.width >= p(20):
        blit_optically_centered_text(screen, font.render("R", True, (242,242,248)),
                                     refresh.x + p(6), refresh.centery)
    dropdown_items = []
    if menu_open:
        for i, name in enumerate((["Mock clock"] + ports)[:12]):
            r = pygame.Rect(selector.x, bar_height + p(2 + i*31), selector.width, p(30))
            pygame.draw.rect(screen, (35,38,47), r)
            pygame.draw.rect(screen, (65,69,80), r, p(1))
            text = name
            while len(text)>1 and small_font.size(text)[0] > r.width-p(20):
                text = text[:-2] + "…" if not text.endswith("…") else text[:-2] + "…"
            blit_optically_centered_text(screen, small_font.render(text, True, (240,241,245)),
                                         r.x+p(10), r.centery)
            dropdown_items.append((r,name))
    elif status and width > p(610):
        status_start = refresh.right + p(15)
        available = max(0, width - status_start - p(12))
        info = status
        while len(info)>1 and small_font.size(info)[0] > available:
            info = info[:-2] + "…" if not info.endswith("…") else info[:-2] + "…"
        if available > 0:
            blit_optically_centered_text(screen, small_font.render(info, True, (200,204,214)),
                                         status_start, bar_height//2)
    return selector, refresh, dropdown_items


def draw_hover_tooltip(screen: pygame.Surface, lines: list[str], at: tuple[int, int],
                       font: pygame.font.Font, scale: float = 1.0) -> None:
    """Crisp pixel-resolution hover card; keep it inside the application window."""
    if not lines:
        return
    p = lambda n: ui_px(n, scale)
    padding = p(12)
    line_gap = p(6)
    line_height = font.get_linesize()
    width = max(font.size(line)[0] for line in lines) + 2 * padding
    height = len(lines) * line_height + (len(lines) - 1) * line_gap + 2 * padding
    sw, sh = screen.get_size()
    width = min(width, max(p(20), sw - p(12)))
    x = max(p(6), min(at[0], sw - width - p(6)))
    y = at[1] + p(14)
    if y + height > sh - p(6):
        y = at[1] - height - p(14)
    y = max(p(6), min(y, sh - height - p(6)))
    panel = pygame.Rect(x, y, width, height)
    pygame.draw.rect(screen, (38, 41, 53), panel, border_radius=p(8))
    pygame.draw.rect(screen, (115, 126, 150), panel, 1, border_radius=p(8))
    for i, line in enumerate(lines):
        surface = font.render(line, True, (246, 247, 250))
        screen.blit(surface, (panel.left + padding, panel.top + padding + i * (line_height + line_gap)))



def draw_help_overlay(screen: pygame.Surface, scroll: int = 0, scale: float = 1.0) -> int:
    """Render keyboard help directly at screen pixel resolution.

    Returns the maximum scroll offset. On small windows, we scroll instead of
    shrinking text to an unreadable point size.
    """
    p = lambda n: ui_px(n, scale)
    sw, sh = screen.get_size()
    veil = pygame.Surface((sw, sh), pygame.SRCALPHA)
    veil.fill((0, 0, 0, 205))
    screen.blit(veil, (0, 0))

    shortcuts = [
        ("F1 / H", "Show or hide this help"),
        ("F11", "Toggle fullscreen"),
        ("F10", "Show or hide MIDI toolbar"),
        ("F5", "Refresh MIDI input list"),
        ("M", "Select internal mock clock"),
        ("SPACE", "Start / reset to 1-1-1"),
        ("S", "Stop (twice to reset and hold)"),
        ("R", "Manually reset counters"),
        ("F", "Test white flash"),
        ("UP / DOWN", "Adjust mock tempo by 1 BPM"),
        ("ESC / Q", "Close help or quit"),
    ]

    # Readability takes priority over fitting all rows at once.
    panel_width = min(sw - p(20), p(780))
    panel_height = min(sh - p(20), p(680))
    panel = pygame.Rect(0, 0, max(1, panel_width), max(1, panel_height))
    panel.center = (sw // 2, sh // 2)
    pygame.draw.rect(screen, (27, 29, 38), panel, border_radius=p(12))
    pygame.draw.rect(screen, (91, 96, 113), panel, width=p(2), border_radius=p(12))

    # Never render an entire overlay at a low virtual resolution and scale it.
    # Fonts retain a practical minimum size on smaller windows.
    compact = sw < p(550)
    title_font = pygame.font.SysFont("arial,helvetica,dejavusans", p(22) if compact else p(27), bold=True)
    key_font = pygame.font.SysFont("arial,helvetica,dejavusans", p(16) if compact else p(19), bold=True)
    detail_font = pygame.font.SysFont("arial,helvetica,dejavusans", p(15) if compact else p(19))
    footer_font = pygame.font.SysFont("arial,helvetica,dejavusans", p(14) if compact else p(16))

    pad = p(14) if compact else p(30)
    x = panel.left + pad
    heading_y = panel.top + p(18)
    heading = title_font.render("KEYBOARD SHORTCUTS", True, (255, 255, 255))
    screen.blit(heading, (x, heading_y))

    list_top = heading_y + heading.get_height() + p(16)
    footer_height = p(46)
    list_bottom = panel.bottom - footer_height
    row_h = max(p(31), detail_font.get_height() + p(12))
    max_scroll = max(0, len(shortcuts) * row_h - max(0, list_bottom - list_top))
    scroll = max(0, min(scroll, max_scroll))
    desc_x = x + (p(122) if compact else p(195))

    # Clip only the scrolling list, not the header/footer.
    old_clip = screen.get_clip()
    clip = pygame.Rect(panel.left + p(4), list_top, panel.width - p(8), max(0, list_bottom - list_top))
    screen.set_clip(clip)
    for i, (key, desc) in enumerate(shortcuts):
        y = list_top + i * row_h - scroll
        if y + row_h < list_top or y >= list_bottom:
            continue
        screen.blit(key_font.render(key, True, (105, 212, 235)), (x, y))
        # On narrow windows, show the description in the remaining width;
        # native clipping is preferable to blurring/shrinking the font.
        screen.blit(detail_font.render(desc, True, (240, 240, 245)), (desc_x, y))
    screen.set_clip(old_clip)

    hint = "Mouse wheel to scroll  •  F1 / H / Esc to close" if max_scroll else "F1 / H / Esc to close"
    foot = footer_font.render(hint, True, (185, 190, 207))
    # Keep footer inside the panel even for compact window dimensions.
    screen.blit(foot, (x, panel.bottom - footer_height + p(10)))
    return max_scroll


class DisplayBackend:
    """Native Retina drawable when supported; normal software display otherwise.

    SDL window coordinates (mouse, window size) remain in logical points,
    whereas the framebuffer is allocated in the renderer's physical pixels.
    """
    def __init__(self, size, force_standard=False):
        self.hidpi = False
        self.window = None
        self.renderer = None
        self.video = None
        if not force_standard:
            try:
                from pygame._sdl2 import video
                self.video = video
                self.window = video.Window("Phrase Meter", size=size,
                                           resizable=True, allow_highdpi=True)
                self.renderer = video.Renderer(self.window)
                self.hidpi = True
            except Exception as exc:
                print(f"High-DPI backend unavailable ({exc}); using standard Pygame.")
                if self.window is not None:
                    self.window.destroy()
                self.window = None
                self.renderer = None
        if not self.hidpi:
            self.surface = pygame.display.set_mode(size, pygame.RESIZABLE)
        self.refresh()

    @property
    def window_size(self):
        return tuple(self.window.size) if self.hidpi else self.surface.get_size()

    def refresh(self):
        if self.hidpi:
            # SDL_RenderGetViewport returns drawable pixels when logical_size
            # has not been set. This is 2x the point size on most Retina Macs.
            size = self.renderer.get_viewport().size
            if size[0] <= 0 or size[1] <= 0:
                size = self.window_size
            self.pixel_size = tuple(size)
            self.scale = self.pixel_size[0] / max(1, self.window_size[0])
            if getattr(self, 'surface', None) is None or self.surface.get_size() != self.pixel_size:
                self.surface = pygame.Surface(self.pixel_size, depth=32)
        else:
            self.pixel_size = self.surface.get_size()
            self.scale = 1.0
        return self.surface

    def physical(self, point):
        wx, wy = self.window_size
        px, py = self.pixel_size
        return round(point[0] * px / max(1, wx)), round(point[1] * py / max(1, wy))

    def fullscreen(self, enabled, saved_size):
        if self.hidpi:
            if enabled:
                self.window.set_fullscreen(desktop=True)
            else:
                self.window.set_windowed()
                self.window.size = saved_size
        else:
            self.surface = pygame.display.set_mode((0, 0) if enabled else saved_size,
                pygame.FULLSCREEN if enabled else pygame.RESIZABLE)
        self.refresh()

    def present(self):
        if self.hidpi:
            # Pixel-for-pixel upload. NEVER smoothscale the final frame.
            texture = self.video.Texture.from_surface(self.renderer, self.surface)
            self.renderer.draw_color = (0, 0, 0, 255)
            self.renderer.clear()
            texture.draw(dstrect=pygame.Rect((0, 0), self.pixel_size))
            self.renderer.present()
        else:
            pygame.display.flip()

    def set_caption(self, text):
        if self.hidpi:
            self.window.title = text
        else:
            pygame.display.set_caption(text)

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--list-midi", action="store_true", help="List MIDI inputs and exit")
    parser.add_argument("--midi-port", help="Preferred MIDI input port name/substring")
    parser.add_argument("--mock", action="store_true", help="Start in mock clock mode")
    parser.add_argument("--bpm", type=float, default=DEFAULT_BPM, help="Initial mock BPM")
    parser.add_argument("--standard-display", action="store_true",
                        help="Use standard Pygame display instead of SDL2 Retina backend")
    args = parser.parse_args()

    if args.list_midi:
        for name in MidiInput.available_ports():
            print(name)
        return 0

    pygame.init()
    backend = DisplayBackend(INITIAL_WINDOW_SIZE,
                             args.standard_display or sys.platform != "darwin")
    screen = backend.surface
    ui_clock = pygame.time.Clock()
    font_scale = None
    toolbar_font = small_font = None
    print(f"Display: {backend.window_size} points, {backend.pixel_size} pixels, "
          f"scale={backend.scale:.2f}x, SDL2 HiDPI={backend.hidpi}")
    engine = PhraseEngine(default_bpm=args.bpm)
    midi = MidiInput(engine)
    mock = MockClock(engine, bpm=args.bpm)
    fullscreen = False
    windowed_size = INITIAL_WINDOW_SIZE
    toolbar_visible = True
    menu_open = False
    help_visible = False
    help_scroll = 0
    help_max_scroll = 0
    dropdown_offset = 0
    ports: list[str] = []
    selected = ""
    error = ""
    cached_surface = None
    cached_key = None

    def refresh_ports():
        nonlocal ports, error
        try:
            ports = MidiInput.available_ports()
            error = "Found %d MIDI input(s)" % len(ports)
            if selected and selected != "Mock clock" and selected not in ports:
                error += " — current input disconnected; select another"        except Exception as exc:
            ports = []
            error = "MIDI scan failed: " + str(exc)

    def choose(name: str):
        nonlocal selected, error, cached_key, menu_open
        menu_open = False
        # Stop the mock before selecting the external device.
        mock.running = False
        mock.next_tick = None
        mock.enabled = False
        midi.close()
        reset_for_input_change(engine, args.bpm)
        cached_key = None
        selected = name
        if name == "Mock clock":
            mock.enabled = True
            error = "Mock selected — press SPACE to start"
        else:
            if midi.open(name):
                error = "Connected: " + name + " — awaiting MIDI START"
            else:
                error = "Could not open device: " + midi.last_error

    refresh_ports()
    if args.mock:
        choose("Mock clock")
    else:
        preference = args.midi_port.lower() if args.midi_port else "digitakt"
        preferred = next((n for n in ports if preference in n.lower()), None)
        if preferred is None and len(ports) == 1 and not args.midi_port:
            preferred = ports[0]
        if preferred:
            choose(preferred)
        else:
            error = "Choose a MIDI input, or select Mock clock"

    running = True
    while running:
        now = time.perf_counter()
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                running = False
            elif event.type == pygame.KEYDOWN:
                if event.key in (pygame.K_F1, pygame.K_h):
                    help_visible = not help_visible
                    if help_visible:
                        menu_open = False
                        help_scroll = 0
                    continue
                if help_visible:
                    if event.key in (pygame.K_ESCAPE, pygame.K_q):
                        help_visible = False
                    elif event.key in (pygame.K_DOWN, pygame.K_PAGEDOWN):
                        help_scroll = min(help_max_scroll, help_scroll + ui_px(70, backend.scale))
                    elif event.key in (pygame.K_UP, pygame.K_PAGEUP):
                        help_scroll = max(0, help_scroll - ui_px(70, backend.scale))
                    # No transport, mock clock or UI commands while Help is open.
                    continue
                if event.key in (pygame.K_ESCAPE, pygame.K_q):
                    if menu_open:
                        menu_open = False
                    else:
                        running = False
                elif event.key == pygame.K_F11:
                    if not fullscreen:
                        windowed_size = backend.window_size
                    fullscreen = not fullscreen
                    backend.fullscreen(fullscreen, windowed_size)
                    screen = backend.surface
                elif event.key == pygame.K_F10:
                    toolbar_visible = not toolbar_visible
                    menu_open = False
                elif event.key == pygame.K_F5:
                    refresh_ports()
                elif event.key == pygame.K_m:
                    choose("Mock clock")
                elif event.key == pygame.K_SPACE:
                    if mock.enabled:
                        mock.start(now)
                    else:
                        engine.on_start(now)
                elif event.key == pygame.K_s:
                    if mock.enabled:
                        mock.stop(now)
                    else:
                        engine.on_stop(now)
                elif event.key == pygame.K_r:
                    engine.manual_reset()
                elif event.key == pygame.K_f:
                    engine.test_flash(now)
                elif event.key == pygame.K_UP:
                    mock.change_bpm(+1.0)
                elif event.key == pygame.K_DOWN:
                    mock.change_bpm(-1.0)
            elif help_visible and event.type == pygame.MOUSEWHEEL:
                help_scroll = max(0, min(help_max_scroll, help_scroll - event.y * ui_px(35, backend.scale)))
                continue
            elif help_visible and event.type == pygame.MOUSEBUTTONDOWN:
                continue
            elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1 and toolbar_visible:
                x, y = backend.physical(event.pos)
                w = screen.get_width()
                scale = backend.scale
                selector, refresh = toolbar_rects(w, scale)
                if selector.collidepoint(x, y):
                    menu_open = not menu_open
                elif refresh.collidepoint(x, y):
                    refresh_ports()
                    menu_open = False
                elif menu_open:
                    choices = ["Mock clock"] + ports
                    for i, name in enumerate(choices[dropdown_offset: dropdown_offset + 12]):
                        r = pygame.Rect(selector.x, ui_px(52 + i * 31, scale),
                                        selector.width, ui_px(30, scale))
                        if r.collidepoint(x, y):
                            choose(name)
                            break
                    else:
                        menu_open = False
            elif event.type == pygame.MOUSEWHEEL and menu_open:
                dropdown_offset = max(0, min(max(0, len(ports) + 1 - 12), dropdown_offset - event.y))

        mock.update(now)
        engine.update_freewheel(now)
        snap = engine.snapshot(now)
        screen = backend.refresh()
        scale = backend.scale
        if font_scale != scale:
            toolbar_font = pygame.font.SysFont("arial,helvetica,dejavusans", ui_px(20, scale))
            small_font = pygame.font.SysFont("arial,helvetica,dejavusans", ui_px(17, scale))
            font_scale = scale
        width, height = screen.get_size()
        bar_h = ui_px(50, scale) if toolbar_visible else 0
        area = pygame.Rect(0, bar_h, width, max(1, height - bar_h))
        target = fit_rect(area)
        render_key = (target.size, snap.beat, snap.bar8, snap.bar32,
                      snap.beat_progress, snap.bar8_progress, snap.bar32_progress,
                      snap.flashing)
        if render_key != cached_key:
            cached_surface = render_meter(snap, target.size)
            cached_key = render_key

        screen.fill((0, 0, 0))
        if cached_surface is not None:
            screen.blit(cached_surface, target.topleft)
        if toolbar_visible:
            transport = ("RUN" if snap.transport_running else
                         "HOLD" if snap.reset_hold else
                         "FREEWHEEL" if snap.freewheel else "STOP")
            status_detail = "Mock clock" if selected == "Mock clock" else error
            status = f"{transport}  |  {snap.bpm:.2f} BPM  |  {status_detail}"
            draw_toolbar(screen, toolbar_font, small_font, selected, False,
                         ports, status, bar_height=bar_h, scale=scale)
            if menu_open:
                # Dropdown must be drawn last so it overlays the meter area.
                selector, _ = toolbar_rects(width, scale)
                for i, name in enumerate((["Mock clock"] + ports)[dropdown_offset: dropdown_offset + 12]):
                    r = pygame.Rect(selector.x, ui_px(52 + i * 31, scale),
                                    selector.width, ui_px(30, scale))
                    pygame.draw.rect(screen, (35, 38, 47), r)
                    pygame.draw.rect(screen, (78, 82, 95), r, ui_px(1, scale))
                    text = name
                    while len(text) > 1 and small_font.size(text)[0] > r.width - ui_px(20,scale):
                        text = text[:-2]+"…" if not text.endswith("…") else text[:-2]+"…"
                    blit_optically_centered_text(
                        screen, small_font.render(text, True, (240, 241, 245)),
                        r.x + ui_px(10,scale), r.centery,
                    )

        # Hover explanation replaces the truncated inline mock-clock status.
        # Draw it above the meter but below Help; it never alters clock state.
        if toolbar_visible and not help_visible and not menu_open:
            mx, my = backend.physical(pygame.mouse.get_pos())
            if 0 <= my < bar_h:
                selector_rect, refresh_rect = toolbar_rects(width, scale)
                status_x = refresh_rect.right + ui_px(15, scale)
                status_rect = pygame.Rect(status_x, 0, max(0, width - status_x), bar_h)
                if selected == "Mock clock" and (status_rect.collidepoint(mx, my) or selector_rect.collidepoint(mx, my)):
                    draw_hover_tooltip(
                        screen,
                        ["MOCK CLOCK (internal test mode)",
                         "SPACE: start/reset  |  S: stop",
                         "UP / DOWN: change BPM",
                         "No external MIDI device is required."],
                        (mx, my), small_font, scale,
                    )
                elif status_rect.collidepoint(mx, my) and status_x < width:
                    # The full diagnostic string remains available even if
                    # the toolbar had to abbreviate it in a narrow window.
                    draw_hover_tooltip(screen, [status], (mx, my), small_font, scale)

        if help_visible:
            help_max_scroll = draw_help_overlay(screen, help_scroll, scale)
            help_scroll = min(help_scroll, help_max_scroll)

        source = selected or "No MIDI input"
        backend.set_caption(f"Phrase Meter | {source} | {snap.bpm:.3f} BPM")
        backend.present()
        ui_clock.tick(60)

    midi.close()
    pygame.quit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())