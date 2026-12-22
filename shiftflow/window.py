"""Native-looking window shell + the image views used by all editors."""
from __future__ import annotations

import math
import sys

from PySide6.QtCore import QEasingCurve, QEvent, QPointF, QRectF, Qt, QVariantAnimation, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QImage, QKeySequence, QPainter, QPen, QPixmap,
                           QShortcut)
from PySide6.QtWidgets import QLabel, QSizePolicy, QVBoxLayout, QWidget

from . import theme
from .util import ui_family

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"


class AppWindow(QWidget):
    """A normal top-level window (real title bar and traffic lights on macOS). Put content in
    `self.body`. The file name goes in the title bar's subtitle via `set_subtitle()`."""

    def __init__(self, title: str, parent=None, size=(760, 640)):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setStyleSheet(theme.QSS)
        self.resize(*size)
        self._subtitle = ""
        self._sub_label: QLabel | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 14, 20, 18)
        outer.setSpacing(0)
        self.body = QVBoxLayout()
        self.body.setSpacing(12)
        outer.addLayout(self.body, 1)
        QShortcut(QKeySequence(QKeySequence.StandardKey.Close), self, activated=self.close)
        self._repolisher = theme.Repolisher(self)

    # ---- title bar subtitle (native on macOS, a quiet line at the top elsewhere)
    def set_subtitle(self, text: str) -> None:
        self._subtitle = text
        if self.isVisible():
            self._apply_subtitle()

    def _apply_subtitle(self) -> None:
        if IS_MAC:
            from . import platform_mac
            if platform_mac.set_subtitle(self, self._subtitle):
                if self._sub_label is not None:
                    self._sub_label.hide()
                return
        if self._sub_label is None:
            self._sub_label = QLabel()
            self._sub_label.setObjectName("dim")
            self.body.insertWidget(0, self._sub_label)
            theme.polish(self)
        self._sub_label.setText(self._subtitle)
        self._sub_label.setVisible(bool(self._subtitle))

    # ---- window behaviour
    def present(self):
        """Centre on the cursor's screen, then show and bring forward."""
        from PySide6.QtGui import QCursor, QGuiApplication
        scr = (QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()).availableGeometry()
        self.resize(min(self.width(), scr.width() - 40), min(self.height(), scr.height() - 40))
        self.move(scr.center() - self.rect().center())
        self._placed = True
        self.show()
        if IS_MAC:
            from . import platform_mac
            platform_mac.activate()   # menu-bar apps aren't brought forward automatically
        self.raise_()
        self.activateWindow()

    def showEvent(self, e):
        super().showEvent(e)
        if not getattr(self, "_placed", False):
            scr = self.screen().availableGeometry()
            self.move(scr.center() - self.rect().center())
            self._placed = True
        theme.polish(self)
        if self._subtitle:
            self._apply_subtitle()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(e)


GlassWindow = AppWindow      # old name, kept for any external imports


# ---------------------------------------------------------------- image drawing helpers
def backdrop_is_dark(image: QImage) -> bool:
    """Should the transparency checkerboard be dark for this picture? White artwork needs a dark
    one, black artwork a light one; anything in between follows the system appearance."""
    if image.isNull() or not image.hasAlphaChannel():
        return theme.is_dark()
    import numpy as np
    s = image.scaled(96, 96, Qt.IgnoreAspectRatio, Qt.FastTransformation).convertToFormat(QImage.Format_RGBA8888)
    a = np.frombuffer(bytes(s.constBits()), "uint8").reshape(s.height(), s.bytesPerLine())[:, :s.width() * 4]
    a = a.reshape(-1, 4).astype("float32")
    weight = a[:, 3].sum()
    if weight <= 0:
        return theme.is_dark()
    lum = float((a[:, :3].mean(axis=1) * a[:, 3]).sum() / weight)
    return True if lum > 170 else False if lum < 85 else theme.is_dark()


def _checker(p: QPainter, rect: QRectF, dark: bool) -> None:
    """Transparency checkerboard in neutral greys."""
    a, b = (QColor(58, 58, 60), QColor(44, 44, 46)) if dark else (QColor(255, 255, 255), QColor(232, 232, 232))
    tile = QPixmap(20, 20)
    tile.fill(a)
    tp = QPainter(tile)
    tp.fillRect(10, 0, 10, 10, b)
    tp.fillRect(0, 10, 10, 10, b)
    tp.end()
    p.save()
    p.setBrushOrigin(rect.topLeft())
    p.fillRect(rect, QBrush(tile))
    p.restore()


def scaled_for_screen(image: QImage, rect: QRectF, dpr: float) -> QImage:
    """`image` resampled to exactly the device pixels of `rect`, so painting it is a 1:1 blit
    (no second stretch by Qt, which is what makes previews look soft or blocky on Retina)."""
    w, h = max(1, round(rect.width() * dpr)), max(1, round(rect.height() * dpr))
    if image.width() == w and image.height() == h:
        out = image.copy()
    else:
        tiny = w >= 4 * image.width()      # icons & co: show honest pixels instead of a blur
        out = image.scaled(w, h, Qt.IgnoreAspectRatio, Qt.FastTransformation if tiny else Qt.SmoothTransformation)
    out.setDevicePixelRatio(dpr)
    return out


def _snap(v: float, dpr: float) -> float:
    return round(v * dpr) / dpr


def _frame(p: QPainter, t: QRectF) -> None:
    p.setPen(QPen(theme.hairline(), 1))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(t.adjusted(-0.5, -0.5, 0.5, 0.5), 6.5, 6.5)


class ImageView(QWidget):
    """Shows an image scaled to fit, with helpers to map between widget and image coords.
    Pinch (or ⌘-scroll) zooms in on the cursor, two-finger scroll moves around, a two-finger
    double-tap toggles. Subclasses override `paint_overlay` and the mouse hooks."""

    changed = Signal()
    MARGIN = 10          # room for handles that sit on the picture's edge
    MAX_ZOOM = 12.0

    def __init__(self, image: QImage, parent=None):
        super().__init__(parent)
        self.setMinimumSize(320, 240)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)
        self.image = QImage()
        self.zoom = 1.0
        self.pan = QPointF()
        self._cache: dict[str, tuple[tuple, QImage]] = {}
        self.set_image(image)

    def set_image(self, image: QImage):
        if image.size() != self.image.size():
            self.zoom, self.pan = 1.0, QPointF()
            self._dark = backdrop_is_dark(image)
        self.image = image
        self.update()

    # ---- geometry
    def _avail(self) -> QRectF:
        m = self.MARGIN
        return QRectF(self.rect()).adjusted(m, m, -m, -m)

    def target_rect(self) -> QRectF:
        """Where the whole picture is on the widget (larger than the widget when zoomed in)."""
        if self.image.isNull():
            return QRectF()
        a = self._avail()
        s = min(a.width() / self.image.width(), a.height() / self.image.height()) * self.zoom
        w, h = self.image.width() * s, self.image.height() * s
        dpr = self.devicePixelRatioF()
        return QRectF(_snap(a.center().x() + self.pan.x() - w / 2, dpr),
                      _snap(a.center().y() + self.pan.y() - h / 2, dpr), w, h)

    def scale(self) -> float:
        t = self.target_rect()
        return t.width() / max(1, self.image.width())

    def to_image(self, pt: QPointF) -> QPointF:
        t = self.target_rect()
        s = self.scale() or 1
        return QPointF((pt.x() - t.left()) / s, (pt.y() - t.top()) / s)

    def to_widget(self, pt: QPointF) -> QPointF:
        t = self.target_rect()
        s = self.scale()
        return QPointF(t.left() + pt.x() * s, t.top() + pt.y() * s)

    def rect_to_widget(self, r: QRectF) -> QRectF:
        return QRectF(self.to_widget(r.topLeft()), self.to_widget(r.bottomRight()))

    def clamp_image(self, pt: QPointF) -> QPointF:
        return QPointF(min(max(pt.x(), 0), self.image.width()), min(max(pt.y(), 0), self.image.height()))

    # ---- zoom
    def set_zoom(self, z: float, anchor: QPointF | None = None) -> None:
        """Zoom keeping the picture point under `anchor` (widget coords) where it is."""
        anchor = anchor or QPointF(self.rect().center())
        keep = self.to_image(anchor)
        self.zoom = min(self.MAX_ZOOM, max(1.0, z))
        self.pan += anchor - self.to_widget(keep)
        self._clamp_pan()

    def _clamp_pan(self) -> None:
        a, t = self._avail(), self.target_rect()
        mx, my = max(0.0, (t.width() - a.width()) / 2), max(0.0, (t.height() - a.height()) / 2)
        self.pan = QPointF(min(max(self.pan.x(), -mx), mx), min(max(self.pan.y(), -my), my))
        self.update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._clamp_pan()

    def wheelEvent(self, e):
        d = QPointF(e.pixelDelta()) if not e.pixelDelta().isNull() else QPointF(e.angleDelta()) / 4
        if e.modifiers() & Qt.ControlModifier:                 # ⌘ on macOS
            self.set_zoom(self.zoom * math.exp(d.y() * 0.006), e.position())
        elif self.zoom > 1:
            self.pan += d
            self._clamp_pan()
        else:
            e.ignore()
            return
        e.accept()

    def event(self, e):
        if e.type() == QEvent.NativeGesture:
            if e.gestureType() == Qt.ZoomNativeGesture:
                self.set_zoom(self.zoom * (1 + e.value()), e.position())
                return True
            if e.gestureType() == Qt.SmartZoomNativeGesture:
                self.set_zoom(1.0 if self.zoom > 1 else 3.0, e.position())
                return True
        return super().event(e)

    # ---- painting
    def draw_picture(self, p: QPainter, image: QImage, t: QRectF, slot: str = "main") -> None:
        """`image` filling `t` (its size may differ from self.image), sharp on Retina."""
        view = t.intersected(QRectF(self.rect()))
        if view.isEmpty() or image.isNull():
            return
        if image.hasAlphaChannel():
            _checker(p, view if self.zoom > 1 else t, self._dark)
        if self.zoom > 1:                       # only the visible part: stays fast at any zoom
            kx, ky = image.width() / t.width(), image.height() / t.height()
            src = QRectF((view.left() - t.left()) * kx, (view.top() - t.top()) * ky,
                         view.width() * kx, view.height() * ky)
            p.setRenderHint(QPainter.SmoothPixmapTransform, 1 / kx < 4)
            p.drawImage(view, image, src)
            return
        dpr = self.devicePixelRatioF()
        key = (round(t.width() * dpr), round(t.height() * dpr), image.cacheKey(), dpr)
        hit = self._cache.get(slot)
        if hit is None or hit[0] != key:
            hit = self._cache[slot] = (key, scaled_for_screen(image, t, dpr))
        p.drawImage(t.topLeft(), hit[1])

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        t = self.target_rect()
        if t.isEmpty():
            return
        p.save()
        p.setClipPath(theme.rounded_clip(t, 6))
        self.draw_picture(p, self.image, t)
        p.restore()
        _frame(p, t)
        self.paint_overlay(p, t)

    def paint_overlay(self, p: QPainter, t: QRectF):
        pass


def pill(p: QPainter, text: str, center: QPointF, bounds: QRectF | None = None) -> QRectF:
    """A small dark caption (sizes, 'Original'…) that stays readable on any picture."""
    f = QFont(ui_family(False))
    f.setPixelSize(12)
    f.setWeight(QFont.Weight.DemiBold)
    p.save()
    p.setFont(f)
    w = p.fontMetrics().horizontalAdvance(text) + 18
    r = QRectF(center.x() - w / 2, center.y() - 11, w, 22)
    if bounds is not None:
        r.moveLeft(min(max(r.left(), bounds.left()), bounds.right() - w))
        r.moveTop(min(max(r.top(), bounds.top()), bounds.bottom() - 22))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(28, 28, 30, 205))
    p.drawRoundedRect(r, 11, 11)
    p.setPen(QColor(255, 255, 255))
    p.drawText(r, Qt.AlignCenter, text)
    p.restore()
    return r


def handle(p: QPainter, c: QPointF, r: float = 5.5) -> None:
    """A round grab handle."""
    p.setPen(QPen(QColor(0, 0, 0, 90), 1))
    p.setBrush(QColor(255, 255, 255))
    p.drawEllipse(c, r, r)


class CompareView(ImageView):
    """Before/after of the whole picture with a divider to drag: left = original, right = result."""

    def __init__(self, before: QImage, labels=("Original", "Result"), parent=None):
        super().__init__(before, parent)
        self.after: QImage | None = None
        self.labels = labels
        self.split = 0.5
        self.setCursor(Qt.SplitHCursor)

    def set_after(self, image: QImage) -> None:
        self.after = image
        self.update()

    def _split_x(self) -> float:
        v = self.target_rect().intersected(QRectF(self.rect()))
        return v.left() + v.width() * self.split

    def _drag(self, e):
        v = self.target_rect().intersected(QRectF(self.rect()))
        self.split = min(1.0, max(0.0, (e.position().x() - v.left()) / max(1.0, v.width())))
        self.update()

    def mousePressEvent(self, e):
        self._drag(e)

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.LeftButton:
            self._drag(e)

    def paint_overlay(self, p, t):
        v = t.intersected(QRectF(self.rect()))
        x = self._split_x()
        if self.after is not None:
            p.save()
            p.setClipPath(theme.rounded_clip(t, 6))
            p.setClipRect(QRectF(x, v.top(), v.right() - x, v.height()), Qt.IntersectClip)
            self.draw_picture(p, self.after, t, "after")
            p.restore()
        p.setPen(QPen(QColor(0, 0, 0, 90), 3.5))
        p.drawLine(QPointF(x, v.top()), QPointF(x, v.bottom()))
        p.setPen(QPen(QColor(255, 255, 255), 2))
        p.drawLine(QPointF(x, v.top()), QPointF(x, v.bottom()))
        c = QPointF(x, v.center().y())
        handle(p, c, 11)
        p.setPen(QPen(QColor(60, 60, 60), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        for d in (-1, 1):
            p.drawPolyline([QPointF(c.x() + d * 3, c.y() - 3.5), QPointF(c.x() + d * 6.5, c.y()),
                            QPointF(c.x() + d * 3, c.y() + 3.5)])
        # captions just below/above the picture would steal room: keep them inside, at the bottom
        whole = QRectF(self.rect())
        y = v.bottom() - 20
        fm_w = 90
        if x - v.left() > fm_w or v.width() < 2 * fm_w:
            pill(p, self.labels[0], QPointF(min(v.left() + 48, x - 48), y), whole)
        if v.right() - x > fm_w or v.width() < 2 * fm_w:
            pill(p, self.labels[1], QPointF(max(v.right() - 56, x + 56), y), whole)


class ResizeView(QWidget):
    """The picture at its new size next to an outline of the original. Corners scale it, edges
    stretch one side, Shift frees a corner from the proportions. `size_px` is the exact result."""

    resized = Signal(int, int, bool)       # width, height, proportions kept
    MAX_SIDE = 30000

    def __init__(self, image: QImage, orig: tuple[int, int], parent=None):
        super().__init__(parent)
        self.setMinimumSize(360, 260)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)
        self.image = image
        self._dark = backdrop_is_dark(image)
        self.orig = orig
        self.cur = (float(orig[0]), float(orig[1]))
        self._scale: float | None = None      # points per output pixel (None: not laid out yet)
        self._mode: str | None = None
        self._start = (0.0, 0.0)
        self._hover: str | None = None
        self._anim = QVariantAnimation(self, duration=180, easingCurve=QEasingCurve.OutCubic)
        self._anim.valueChanged.connect(self._set_scale)

    def size_px(self) -> tuple[int, int]:
        return max(1, round(self.cur[0])), max(1, round(self.cur[1]))

    def set_size(self, w: int, h: int) -> None:
        self.cur = (float(w), float(h))
        self._refit()

    # ---- geometry
    def _avail(self) -> QRectF:
        return QRectF(self.rect()).adjusted(16, 16, -16, -34)

    def _fit(self, room: float = 0.84) -> float:
        a = self._avail()
        w, h = max(self.orig[0], self.cur[0]), max(self.orig[1], self.cur[1])
        # room to pull outwards, except when the picture is already larger than the original
        return max(1e-6, min(a.width() / w, a.height() / h) * room)

    def _refit(self) -> None:
        f = self._fit()
        self._anim.stop()
        if self._scale is None or not self.isVisible():
            self._set_scale(f)
        elif abs(f - self._scale) > 1e-9:
            self._anim.setStartValue(float(self._scale))
            self._anim.setEndValue(float(f))
            self._anim.start()
        self.update()

    def _set_scale(self, v) -> None:
        self._scale = float(v)
        self.update()

    def _rect(self, size) -> QRectF:
        s = self._scale or self._fit()
        c = self._avail().center()
        w, h = size[0] * s, size[1] * s
        return QRectF(c.x() - w / 2, c.y() - h / 2, w, h)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._anim.stop()
        self._set_scale(self._fit())

    def _points(self) -> dict[str, QPointF]:
        r = self._rect(self.cur)
        c = r.center()
        return {"tl": r.topLeft(), "tr": r.topRight(), "bl": r.bottomLeft(), "br": r.bottomRight(),
                "l": QPointF(r.left(), c.y()), "r": QPointF(r.right(), c.y()),
                "t": QPointF(c.x(), r.top()), "b": QPointF(c.x(), r.bottom())}

    def _hit(self, pos: QPointF) -> str | None:
        near = [(math.hypot(pos.x() - q.x(), pos.y() - q.y()), i, k)
                for i, (k, q) in enumerate(self._points().items())]
        d, _, k = min(near)                      # corners win ties on tiny pictures
        if d <= 14:
            return k
        r, m = self._rect(self.cur), 7           # anywhere along an edge works too
        if r.top() <= pos.y() <= r.bottom():
            if abs(pos.x() - r.left()) <= m: return "l"
            if abs(pos.x() - r.right()) <= m: return "r"
        if r.left() <= pos.x() <= r.right():
            if abs(pos.y() - r.top()) <= m: return "t"
            if abs(pos.y() - r.bottom()) <= m: return "b"
        return None

    CURSORS = {"tl": Qt.SizeFDiagCursor, "br": Qt.SizeFDiagCursor, "tr": Qt.SizeBDiagCursor,
               "bl": Qt.SizeBDiagCursor, "t": Qt.SizeVerCursor, "b": Qt.SizeVerCursor,
               "l": Qt.SizeHorCursor, "r": Qt.SizeHorCursor}

    # ---- mouse
    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        self._mode = self._hit(e.position())
        if self._mode:
            self._anim.stop()
            q = self._points()[self._mode]
            self._grab = e.position() - q        # no jump when the handle is not hit dead centre
            self._start = self.cur

    def mouseMoveEvent(self, e):
        if not self._mode:
            h = self._hit(e.position())
            if h != self._hover:
                self._hover = h
                self.setCursor(self.CURSORS.get(h, Qt.ArrowCursor))
            return
        c = self._avail().center()
        d = e.position() - self._grab - c
        s = self._scale or 1.0
        w0, h0 = self._start
        # the picture stays centred, so the size is twice the distance from the centre
        w = max(1.0, 2 * (d.x() if "r" in self._mode else -d.x()) / s)
        h = max(1.0, 2 * (d.y() if "b" in self._mode else -d.y()) / s)
        corner = len(self._mode) == 2
        free = bool(e.modifiers() & Qt.ShiftModifier)
        if corner and not free:
            k = (w * w0 + h * h0) / (w0 * w0 + h0 * h0)       # projection on the diagonal
            k = max(k, 1.0 / min(w0, h0))
            w, h = w0 * k, h0 * k
        elif self._mode in ("l", "r"):
            h = h0
        elif self._mode in ("t", "b"):
            w = w0
        # settle on the original size when close to it
        near_w, near_h = abs(w - self.orig[0]) * s < 5, abs(h - self.orig[1]) * s < 5
        if corner and not free:
            if near_w and near_h:
                w, h = map(float, self.orig)
        else:
            if near_w and self._mode not in ("t", "b"):
                w = float(self.orig[0])
            if near_h and self._mode not in ("l", "r"):
                h = float(self.orig[1])
        over = max(w, h) / self.MAX_SIDE
        if over > 1:
            w, h = w / over, h / over
        self.cur = (w, h)
        W, H = self.size_px()
        self.resized.emit(W, H, corner and not free)
        self.update()

    def mouseReleaseEvent(self, e):
        if self._mode:
            self._mode = None
            self._refit()

    # ---- painting
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r, o = self._rect(self.cur), self._rect(self.orig)
        p.setPen(QPen(theme.fg(110), 1, Qt.DashLine))
        p.setBrush(theme.fg(8))
        p.drawRect(o)
        dpr = self.devicePixelRatioF()
        r = QRectF(_snap(r.left(), dpr), _snap(r.top(), dpr), max(r.width(), 1 / dpr), max(r.height(), 1 / dpr))
        view = r.intersected(QRectF(self.rect()))
        if self.image.hasAlphaChannel():
            _checker(p, view, self._dark)
        if view == r:
            p.drawImage(r.topLeft(), scaled_for_screen(self.image, r, dpr))
        else:                                    # pulled beyond the window
            kx, ky = self.image.width() / r.width(), self.image.height() / r.height()
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawImage(view, self.image, QRectF((view.left() - r.left()) * kx, (view.top() - r.top()) * ky,
                                                 view.width() * kx, view.height() * ky))
        p.setPen(QPen(theme.accent(), 1.5))
        p.setBrush(Qt.NoBrush)
        p.drawRect(r)
        small = min(r.width(), r.height()) < 40
        for k, q in self._points().items():
            if len(k) == 2 or not small:
                handle(p, q, 5.5 if len(k) == 2 else 4.5)
        W, H = self.size_px()
        px, py = 100 * W / self.orig[0], 100 * H / self.orig[1]
        same = abs(px - py) < 0.6
        txt = f"{W} × {H}  ·  " + (f"{px:.0f}%" if same else f"{px:.0f}% × {py:.0f}%")
        pill(p, txt, QPointF(r.center().x(), r.bottom() + 22), QRectF(self.rect()))


class LivePreview(QWidget):
    """A preview that is re-rendered while a slider moves. The owner renders images sized to
    `target_px()` (the pixels this widget really has), so the final picture is shown 1:1 and sharp;
    quick low-resolution drafts are simply stretched smoothly until the sharp one arrives.
    Holding the mouse button on it emits `held` (used for before/after)."""

    MARGIN = 2
    held = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(360, 260)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.image: QImage | None = None
        self._dark = theme.is_dark()

    def target_px(self) -> tuple[int, int]:
        dpr = self.devicePixelRatioF()
        return (max(1, round((self.width() - 2 * self.MARGIN) * dpr)),
                max(1, round((self.height() - 2 * self.MARGIN) * dpr)))

    def set_image(self, image: QImage) -> None:
        if self.image is None:                 # decided once: must not flip while a slider moves
            self._dark = backdrop_is_dark(image)
        self.image = image
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.held.emit(True)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.held.emit(False)

    def paintEvent(self, e):
        if self.image is None or self.image.isNull():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        dpr = self.devicePixelRatioF()
        avail = QRectF(self.rect()).adjusted(self.MARGIN, self.MARGIN, -self.MARGIN, -self.MARGIN)
        iw, ih = self.image.width(), self.image.height()
        s = min(avail.width() * dpr / iw, avail.height() * dpr / ih)      # device px per image px
        p.setRenderHint(QPainter.SmoothPixmapTransform, s < 4)
        w, h = iw * s / dpr, ih * s / dpr
        t = QRectF(_snap(avail.center().x() - w / 2, dpr), _snap(avail.center().y() - h / 2, dpr), w, h)
        p.save()
        p.setClipPath(theme.rounded_clip(t, 6))
        if self.image.hasAlphaChannel():
            _checker(p, t, self._dark)
        p.drawImage(t, self.image)
        p.restore()
        _frame(p, t)
