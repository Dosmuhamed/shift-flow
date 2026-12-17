"""Native-looking window shell + the image views used by all editors."""
from __future__ import annotations

import sys

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import QLabel, QSizePolicy, QVBoxLayout, QWidget

from . import theme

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
def _checker(p: QPainter, rect: QRectF) -> None:
    """Transparency checkerboard in neutral greys that suit the current appearance."""
    a, b = (QColor(58, 58, 60), QColor(44, 44, 46)) if theme.is_dark() else (QColor(255, 255, 255), QColor(232, 232, 232))
    p.fillRect(rect, a)
    s = 10.0
    y, row = rect.top(), 0
    while y < rect.bottom():
        x, col = rect.left(), 0
        while x < rect.right():
            if (row + col) % 2:
                p.fillRect(QRectF(x, y, min(s, rect.right() - x), min(s, rect.bottom() - y)), b)
            x += s
            col += 1
        y += s
        row += 1


def scaled_for_screen(image: QImage, rect: QRectF, dpr: float) -> QImage:
    """`image` resampled to exactly the device pixels of `rect`, so painting it is a 1:1 blit
    (no second stretch by Qt, which is what makes previews look soft or blocky on Retina)."""
    w, h = max(1, round(rect.width() * dpr)), max(1, round(rect.height() * dpr))
    src = image
    if src.width() > 2 * w or src.height() > 2 * h:   # big step down: halve first so detail averages out
        src = src.scaled(2 * w, 2 * h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    out = src if (src.width() == w and src.height() == h) else src.scaled(w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    out.setDevicePixelRatio(dpr)
    return out


def _snap(v: float, dpr: float) -> float:
    return round(v * dpr) / dpr


class ImageView(QWidget):
    """Shows an image scaled to fit, with helpers to map between widget and image coords.
    Subclasses override `paint_overlay` and the mouse hooks."""

    changed = Signal()

    def __init__(self, image: QImage, parent=None):
        super().__init__(parent)
        self.setMinimumSize(320, 240)
        self.setMouseTracking(True)
        self._scaled: QImage | None = None
        self._key = None
        self.set_image(image)

    def set_image(self, image: QImage):
        self.image = image
        self._key = None
        self.update()

    # geometry
    def target_rect(self) -> QRectF:
        if self.image.isNull():
            return QRectF()
        avail = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        s = min(avail.width() / self.image.width(), avail.height() / self.image.height())
        w, h = self.image.width() * s, self.image.height() * s
        dpr = self.devicePixelRatioF()
        return QRectF(_snap(avail.center().x() - w / 2, dpr), _snap(avail.center().y() - h / 2, dpr), w, h)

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
        a = self.to_widget(r.topLeft())
        b = self.to_widget(r.bottomRight())
        return QRectF(a, b)

    def clamp_image(self, pt: QPointF) -> QPointF:
        return QPointF(min(max(pt.x(), 0), self.image.width()), min(max(pt.y(), 0), self.image.height()))

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        t = self.target_rect()
        if t.isEmpty():
            return
        dpr = self.devicePixelRatioF()
        key = (round(t.width() * dpr), round(t.height() * dpr), self.image.cacheKey(), dpr)
        if key != self._key:
            self._scaled = scaled_for_screen(self.image, t, dpr)
            self._key = key
        p.save()
        clip = theme.rounded_clip(t, 6)
        p.setClipPath(clip)
        if self.image.hasAlphaChannel():
            _checker(p, t)
        p.drawImage(t.topLeft(), self._scaled)
        p.restore()
        p.setPen(QPen(theme.hairline(), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(t.adjusted(-0.5, -0.5, 0.5, 0.5), 6.5, 6.5)
        self.paint_overlay(p, t)

    def paint_overlay(self, p: QPainter, t: QRectF):
        pass


class LivePreview(QWidget):
    """A preview that is re-rendered while a slider moves. The owner renders images sized to
    `target_px()` (the pixels this widget really has), so the final picture is shown 1:1 and sharp;
    quick low-resolution drafts are simply stretched smoothly until the sharp one arrives."""

    MARGIN = 2

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(360, 260)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.image: QImage | None = None

    def target_px(self) -> tuple[int, int]:
        dpr = self.devicePixelRatioF()
        return (max(1, round((self.width() - 2 * self.MARGIN) * dpr)),
                max(1, round((self.height() - 2 * self.MARGIN) * dpr)))

    def set_image(self, image: QImage) -> None:
        self.image = image
        self.update()

    def paintEvent(self, e):
        if self.image is None or self.image.isNull():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        dpr = self.devicePixelRatioF()
        avail = QRectF(self.rect()).adjusted(self.MARGIN, self.MARGIN, -self.MARGIN, -self.MARGIN)
        iw, ih = self.image.width(), self.image.height()
        s = min(avail.width() * dpr / iw, avail.height() * dpr / ih)      # device px per image px
        w, h = iw * s / dpr, ih * s / dpr
        t = QRectF(_snap(avail.center().x() - w / 2, dpr), _snap(avail.center().y() - h / 2, dpr), w, h)
        p.save()
        p.setClipPath(theme.rounded_clip(t, 6))
        if self.image.hasAlphaChannel():
            _checker(p, t)
        p.drawImage(t, self.image)
        p.restore()
        p.setPen(QPen(theme.hairline(), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(t.adjusted(-0.5, -0.5, 0.5, 0.5), 6.5, 6.5)
