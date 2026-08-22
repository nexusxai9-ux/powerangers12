"""
NEXUS AI — Desktop Avatar
============================
A small, frameless, always-on-top "talking head" that floats over whatever
else is on screen (like a corner webcam bubble), so it's visible no matter
what app has focus. Drag it anywhere with the mouse; right-click for a
Quit option.

What makes it feel alive rather than a static image:
  - Eyes: blink on a randomized timer (never perfectly regular — real
    blinks aren't), track your mouse cursor within a small range, with a
    tiny highlight dot for that "wet eye" glint.
  - Mouth: a smooth QPainterPath that morphs continuously between closed
    and open, driven by REAL speech timing — it reads core.speaker's
    is_speaking flag every frame, so the mouth only moves while Nexus is
    actually talking, and for as long as it's actually talking. No fixed
    animation length to guess or get out of sync.
  - Idle motion: a subtle breathing scale + gentle head bob/tilt so it
    never looks frozen even when silent and not being watched.
  - A soft glow ring around the head changes color: calm violet when
    idle, warmer amber while speaking.

Caveat, stated plainly: this is amplitude-free "believable" lip motion
(randomized-but-smoothed mouth openness for the duration speech is
actually playing), not true phoneme-level viseme lip sync — pyttsx3/SAPI
don't expose per-phoneme timing. It reads as natural at a glance, which
is the goal for a corner assistant avatar, but it won't precisely match
individual mouth shapes to individual sounds.

Run standalone for a preview:  python avatar_ui.py
Wired into the full assistant:  see run_avatar_with_nexus() below, used
by main.py when "avatar_enabled" is true in config.json.
"""
import math
import random
import sys
import threading
import time

from PyQt5.QtCore import Qt, QTimer, QPointF, QRectF
from PyQt5.QtGui import (
    QPainter, QPainterPath, QRadialGradient, QColor, QCursor, QBrush, QPen
)
from PyQt5.QtWidgets import QApplication, QWidget, QMenu, QAction, QSystemTrayIcon

SIZE = 220  # widget is SIZE x SIZE px


def _lerp(a, b, t):
    return a + (b - a) * t


class AvatarWindow(QWidget):
    def __init__(self, speaker=None):
        super().__init__()
        self.speaker = speaker  # core.Speaker instance; polled for is_speaking

        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(SIZE, SIZE)
        self._place_bottom_right()

        # --- animation state ---
        self._t0 = time.monotonic()
        self._drag_offset = None

        self._blink_progress = 0.0     # 0 = eyes open, 1 = fully shut
        self._blink_direction = 0      # +1 closing, -1 opening, 0 idle
        self._next_blink_at = self._schedule_next_blink()

        self._mouth_open = 0.0         # smoothed 0..1
        self._mouth_target = 0.0
        self._last_mouth_change = 0.0

        self._eye_target = QPointF(0, 0)  # current pupil offset target
        self._eye_pos = QPointF(0, 0)     # smoothed pupil offset

        self._speaking_glow = 0.0      # smoothed 0..1, for the ring color/pulse

        # ~30 fps is smooth enough for a face this size and cheap on CPU.
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(33)

        self._build_tray()

    # ------------------------------------------------------------------ #
    # window placement / dragging
    # ------------------------------------------------------------------ #
    def _place_bottom_right(self):
        screen = QApplication.primaryScreen().availableGeometry()
        margin = 24
        self.move(screen.right() - SIZE - margin, screen.bottom() - SIZE - margin)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_offset = event.globalPos() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPos() - self._drag_offset)

    def mouseReleaseEvent(self, event):
        self._drag_offset = None

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        quit_action = menu.addAction("Quit Nexus")
        chosen = menu.exec_(event.globalPos())
        if chosen == quit_action:
            QApplication.instance().quit()

    def _build_tray(self):
        # A tray icon isn't essential, but it means the avatar can be
        # minimized/quit even if the little window gets dragged off-screen.
        try:
            self.tray = QSystemTrayIcon(self)
            menu = QMenu()
            show_action = QAction("Show Nexus", self)
            show_action.triggered.connect(lambda: (self._place_bottom_right(), self.show()))
            quit_action = QAction("Quit", self)
            quit_action.triggered.connect(QApplication.instance().quit)
            menu.addAction(show_action)
            menu.addAction(quit_action)
            self.tray.setContextMenu(menu)
            self.tray.setVisible(True)
        except Exception:
            self.tray = None

    # ------------------------------------------------------------------ #
    # animation tick
    # ------------------------------------------------------------------ #
    def _schedule_next_blink(self):
        # Real blinks aren't metronomic — randomize the interval.
        return time.monotonic() + random.uniform(2.2, 6.0)

    def _is_speaking(self):
        if self.speaker is None:
            return False
        try:
            return self.speaker.is_speaking.is_set()
        except Exception:
            return False

    def _tick(self):
        now = time.monotonic()
        t = now - self._t0

        # --- blinking ---
        if self._blink_direction == 0 and now >= self._next_blink_at:
            self._blink_direction = 1
        if self._blink_direction == 1:
            self._blink_progress += 0.22
            if self._blink_progress >= 1.0:
                self._blink_progress = 1.0
                self._blink_direction = -1
        elif self._blink_direction == -1:
            self._blink_progress -= 0.16
            if self._blink_progress <= 0.0:
                self._blink_progress = 0.0
                self._blink_direction = 0
                self._next_blink_at = self._schedule_next_blink()

        # --- eyes follow the cursor, gently ---
        try:
            cursor = self.mapFromGlobal(QCursor.pos())
            center = QPointF(SIZE / 2, SIZE / 2)
            dx, dy = cursor.x() - center.x(), cursor.y() - center.y()
            dist = max(1.0, math.hypot(dx, dy))
            max_offset = 4.5
            self._eye_target = QPointF(dx / dist * max_offset, dy / dist * max_offset)
        except Exception:
            pass
        self._eye_pos = QPointF(
            _lerp(self._eye_pos.x(), self._eye_target.x(), 0.08),
            _lerp(self._eye_pos.y(), self._eye_target.y(), 0.08),
        )

        # --- mouth: only animates while Nexus is genuinely speaking ---
        speaking = self._is_speaking()
        if speaking:
            if now - self._last_mouth_change > random.uniform(0.06, 0.16):
                self._mouth_target = random.uniform(0.25, 1.0)
                self._last_mouth_change = now
        else:
            self._mouth_target = 0.0
        self._mouth_open = _lerp(self._mouth_open, self._mouth_target, 0.35)

        self._speaking_glow = _lerp(self._speaking_glow, 1.0 if speaking else 0.0, 0.12)

        self._phase = t
        self.update()

    # ------------------------------------------------------------------ #
    # painting
    # ------------------------------------------------------------------ #
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        t = getattr(self, "_phase", 0.0)
        cx, cy = SIZE / 2, SIZE / 2

        # Idle breathing (subtle scale) + gentle head bob/tilt.
        breathe = 1.0 + 0.015 * math.sin(t * 1.3)
        bob_y = 2.5 * math.sin(t * 0.9)
        tilt_deg = 1.8 * math.sin(t * 0.5)

        p.translate(cx, cy + bob_y)
        p.rotate(tilt_deg)
        p.scale(breathe, breathe)
        p.translate(-cx, -cy)

        self._draw_glow(p, cx, cy)
        self._draw_head(p, cx, cy)
        self._draw_eyes(p, cx, cy)
        self._draw_eyebrows(p, cx, cy)
        self._draw_mouth(p, cx, cy)

    def _draw_glow(self, p, cx, cy):
        speaking_color = QColor(255, 176, 90)   # warm amber while talking
        idle_color = QColor(150, 130, 255)      # calm violet while idle
        r = idle_color.red() + (speaking_color.red() - idle_color.red()) * self._speaking_glow
        g = idle_color.green() + (speaking_color.green() - idle_color.green()) * self._speaking_glow
        b = idle_color.blue() + (speaking_color.blue() - idle_color.blue()) * self._speaking_glow
        pulse = 1.0 + 0.05 * math.sin(getattr(self, "_phase", 0) * 4.0) * self._speaking_glow

        radius = (SIZE / 2 - 6) * pulse
        grad = QRadialGradient(QPointF(cx, cy), radius)
        glow = QColor(int(r), int(g), int(b), 90)
        transparent = QColor(int(r), int(g), int(b), 0)
        grad.setColorAt(0.75, transparent)
        grad.setColorAt(0.92, glow)
        grad.setColorAt(1.0, transparent)
        p.setBrush(QBrush(grad))
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPointF(cx, cy), radius, radius)

    def _draw_head(self, p, cx, cy):
        radius = SIZE / 2 - 34
        grad = QRadialGradient(QPointF(cx - radius * 0.3, cy - radius * 0.4), radius * 1.6)
        grad.setColorAt(0.0, QColor(255, 224, 200))
        grad.setColorAt(1.0, QColor(240, 190, 165))
        p.setBrush(QBrush(grad))
        p.setPen(QPen(QColor(255, 255, 255, 60), 2))
        p.drawEllipse(QPointF(cx, cy), radius, radius)

        # soft cheek blush for warmth/humanization
        for dx in (-radius * 0.55, radius * 0.55):
            blush = QRadialGradient(QPointF(cx + dx, cy + radius * 0.35), radius * 0.28)
            blush.setColorAt(0.0, QColor(255, 150, 140, 70))
            blush.setColorAt(1.0, QColor(255, 150, 140, 0))
            p.setBrush(QBrush(blush))
            p.setPen(Qt.NoPen)
            p.drawEllipse(QPointF(cx + dx, cy + radius * 0.35), radius * 0.28, radius * 0.22)

    def _draw_eyebrows(self, p, cx, cy):
        # A tiny raise synced to mouth openness reads as "expressive" —
        # like eyebrows lifting slightly on emphasis while talking.
        raise_amt = self._mouth_open * 2.0
        pen = QPen(QColor(90, 60, 50), 4, Qt.SolidLine, Qt.RoundCap)
        p.setPen(pen)
        eye_y = cy - 6
        for dx in (-26, 26):
            y = eye_y - 24 - raise_amt
            p.drawLine(QPointF(cx + dx - 12, y + 2), QPointF(cx + dx + 12, y - 2))

    def _draw_eyes(self, p, cx, cy):
        eye_y = cy - 6
        eye_dx = 26
        eye_w, eye_h = 20, 14

        for side in (-1, 1):
            ex = cx + side * eye_dx

            # sclera
            p.setBrush(QBrush(QColor(255, 255, 255, 235)))
            p.setPen(QPen(QColor(120, 90, 80, 120), 1.5))
            p.drawEllipse(QPointF(ex, eye_y), eye_w / 2, eye_h / 2)

            # iris + pupil, offset toward cursor
            iris_r = eye_h / 2 - 2
            ix = ex + self._eye_pos.x() * 0.6
            iy = eye_y + self._eye_pos.y() * 0.5
            p.setBrush(QBrush(QColor(90, 70, 200)))
            p.setPen(Qt.NoPen)
            p.drawEllipse(QPointF(ix, iy), iris_r, iris_r)
            p.setBrush(QBrush(QColor(20, 15, 30)))
            p.drawEllipse(QPointF(ix, iy), iris_r * 0.5, iris_r * 0.5)

            # glint highlight — the "alive" detail
            p.setBrush(QBrush(QColor(255, 255, 255, 230)))
            p.drawEllipse(QPointF(ix - iris_r * 0.3, iy - iris_r * 0.3), iris_r * 0.22, iris_r * 0.22)

            # eyelid sweeps down to blink, colored to match the skin
            if self._blink_progress > 0.0:
                lid_h = eye_h * self._blink_progress
                p.setBrush(QBrush(QColor(250, 214, 190)))
                p.setPen(Qt.NoPen)
                lid_rect = QRectF(ex - eye_w / 2, eye_y - eye_h / 2, eye_w, lid_h)
                p.drawRect(lid_rect)

    def _draw_mouth(self, p, cx, cy):
        mouth_y = cy + 34
        width = 34
        openness = self._mouth_open  # 0..1, smoothed

        path = QPainterPath()
        top_y = mouth_y - openness * 16
        bottom_y = mouth_y + openness * 20

        path.moveTo(cx - width / 2, mouth_y)
        path.cubicTo(
            cx - width / 4, top_y,
            cx + width / 4, top_y,
            cx + width / 2, mouth_y,
        )
        path.cubicTo(
            cx + width / 4, bottom_y,
            cx - width / 4, bottom_y,
            cx - width / 2, mouth_y,
        )
        path.closeSubpath()

        p.setPen(Qt.NoPen)
        if openness < 0.05:
            # closed / resting mouth — a soft curved line, not a flat gap
            pen = QPen(QColor(150, 80, 70), 3, Qt.SolidLine, Qt.RoundCap)
            p.setPen(pen)
            smile = QPainterPath()
            smile.moveTo(cx - width / 2, mouth_y)
            smile.quadTo(cx, mouth_y + 5, cx + width / 2, mouth_y)
            p.drawPath(smile)
        else:
            p.setBrush(QBrush(QColor(120, 40, 45)))
            p.drawPath(path)
            # a hint of teeth on wider openings
            if openness > 0.45:
                p.setBrush(QBrush(QColor(255, 250, 245, 220)))
                teeth_h = 5 + openness * 4
                p.drawRoundedRect(
                    QRectF(cx - width / 2 + 6, top_y + 3, width - 12, teeth_h), 2, 2
                )


def run_avatar_with_nexus(nexus):
    """
    Starts the assistant's full listen/route loop on a background thread
    and runs the Qt avatar on the main thread (Qt event loops generally
    need to own the main thread). Blocks until the avatar window/tray is
    closed, then shuts the assistant down cleanly.
    """
    import core

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(True)  # window close = quit, so it's obvious the app ended

    window = AvatarWindow(speaker=core.speaker)
    window.show()
    window.raise_()
    window.activateWindow()
    print("[AVATAR] Window shown. If you don't see it, check the bottom-right "
          "corner of your primary monitor — right-click it for a Quit option.")

    worker = threading.Thread(target=nexus.run, daemon=True)
    worker.start()

    exit_code = app.exec_()
    try:
        nexus.shutdown()
    except Exception:
        pass
    sys.exit(exit_code)


if __name__ == "__main__":
    # Standalone preview: mouth "talks" on a fake cycle so you can see the
    # animation without wiring up the whole voice pipeline.
    class _FakeEvent:
        def __init__(self):
            self._set = False

        def is_set(self):
            return self._set

    class _FakeSpeaker:
        def __init__(self):
            self.is_speaking = _FakeEvent()

    app = QApplication(sys.argv)
    speaker = _FakeSpeaker()
    window = AvatarWindow(speaker=speaker)
    window.show()

    def _toggle_talk():
        speaker.is_speaking._set = not speaker.is_speaking._set

    talk_timer = QTimer()
    talk_timer.timeout.connect(_toggle_talk)
    talk_timer.start(2200)

    sys.exit(app.exec_())
