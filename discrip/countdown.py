"""The XXX warning, made into a still card with a burning countdown.

Your warning video's card is held still (no repeats, no jumps) and a red ring under it burns down
second by second, a glowing spark at its tip like a fuse, the seconds left in its middle. It fades in
at the start and out at the end. Drawn with Qt and written to a video file with Qt's own encoder;
the sound is the warning video's own, repeated to the length.

Built once per warning video and length, then reused (see xxx.warning_source)."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QUrl
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QRadialGradient

FPS = 25
FADE_IN, FADE_OUT = 0.5, 1.0        # seconds

# Colours shift on the way: Qt reads the warning video's frames, and HandBrake reads Qt's video, as
# BT.709 while they were written as BT.601, which turns red orange (#ff1f20 -> #ff351d each time).
# The card is corrected for both steps, the drawn ring for the second, so the film shows your red.


def unshift(r: float, g: float, b: float, times: int = 1) -> tuple[float, float, float]:
    """The colour that comes out as (r, g, b) (0..1) after `times` BT.601-written, BT.709-read steps."""
    for _ in range(times):
        y = 0.2126 * r + 0.7152 * g + 0.0722 * b                  # as BT.709 YUV ...
        u, v = (b - y) / 1.8556, (r - y) / 1.5748
        r, b = y + 1.402 * v, y + 1.772 * u                       # ... back as BT.601
        g = (y - 0.299 * r - 0.114 * b) / 0.587
    return r, g, b


def _q(r: int, g: int, b: int, a: int = 255) -> QColor:
    fr, fg, fb = unshift(r / 255, g / 255, b / 255)
    return QColor(*(max(0, min(255, round(c * 255))) for c in (fr, fg, fb)), a)


RED, BURNT = _q(255, 38, 38), _q(90, 20, 20)
GLOW = (_q(255, 240, 180), _q(255, 150, 40, 220), _q(255, 40, 0, 0))


def corrected(card: QImage, times: int = 2) -> QImage:
    """The card with its colour shift undone in advance (see above)."""
    img = card.convertToFormat(QImage.Format_RGB32)
    data = bytearray(img.constBits().tobytes())
    cache: dict[bytes, bytes] = {}
    for i in range(0, len(data), 4):
        px = bytes(data[i:i + 3])                                 # B, G, R
        out = cache.get(px)
        if out is None:
            r, g, b = unshift(px[2] / 255, px[1] / 255, px[0] / 255, times)
            out = bytes(max(0, min(255, round(c * 255))) for c in (b, g, r))
            cache[px] = out
        data[i:i + 3] = out
    fixed = QImage(bytes(data), img.width(), img.height(), img.bytesPerLine(), QImage.Format_RGB32)
    return fixed.copy()


def grab_card(src, at_share: float = 0.4, timeout_ms: int = 15000) -> QImage | None:
    """A still of the warning video's card, from `at_share` of its length (after a fade-in, before
    a fade-out)."""
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtMultimedia import QMediaPlayer, QVideoSink
    player, sink = QMediaPlayer(), QVideoSink()
    player.setVideoSink(sink)
    got: list[QImage] = []
    loop = QEventLoop()

    def frame(f):
        dur = player.duration()
        if dur > 0 and player.position() >= dur * at_share and not got:
            img = f.toImage()
            if not img.isNull():
                got.append(img.convertToFormat(QImage.Format_RGB32))
                loop.quit()
    sink.videoFrameChanged.connect(frame)
    player.setSource(QUrl.fromLocalFile(str(src)))
    player.play()
    QTimer.singleShot(timeout_ms, loop.quit)
    loop.exec()
    player.stop()
    sink.videoFrameChanged.disconnect(frame)
    player.setVideoSink(None)
    _free(player, sink, loop)
    return got[0] if got else None


def _free(*objs) -> None:
    """Delete Qt objects now, in this thread: left to Python's garbage collector they may be deleted
    from the window's thread later, which hangs it."""
    import shiboken6
    for o in objs:
        if o is not None and shiboken6.isValid(o):
            shiboken6.delete(o)


def draw_frame(card: QImage, t: float, seconds: int) -> QImage:
    """The card at time t (s) with the countdown ring under it."""
    w, h = card.width(), card.height()
    img = QImage(w, h, QImage.Format_RGB32)
    img.fill(Qt.black)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    fade = min(1.0, t / FADE_IN) if t < FADE_IN else min(1.0, max(0.0, (seconds - t) / FADE_OUT))
    p.setOpacity(fade)
    p.drawImage(0, 0, card)

    s = h / 1080                                  # sizes are for 1080p
    r = 62 * s
    c = QPointF(w / 2, h - 125 * s)
    box = QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r)
    left = max(0.0, seconds - t)
    share = left / seconds
    p.setPen(QPen(BURNT, 9 * s, Qt.SolidLine, Qt.RoundCap))
    p.drawEllipse(box)                            # the ring that is burnt already
    if share > 0:
        p.setPen(QPen(RED, 9 * s, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(box, 90 * 16, -int(share * 360 * 16))   # what's left: clockwise from 12 o'clock
        a = math.radians(90 - share * 360)        # the spark at the burning tip
        tip = QPointF(c.x() + r * math.cos(a), c.y() - r * math.sin(a))
        flicker = 1 + 0.25 * math.sin(t * 31) + 0.15 * math.sin(t * 53)
        glow = QRadialGradient(tip, 22 * s * flicker)
        glow.setColorAt(0, GLOW[0])
        glow.setColorAt(0.35, GLOW[1])
        glow.setColorAt(1, GLOW[2])
        p.setPen(Qt.NoPen)
        p.setBrush(glow)
        p.drawEllipse(tip, 22 * s * flicker, 22 * s * flicker)
    n = max(1, math.ceil(left)) if left > 0 else 0
    if n:
        into = 1 - (left - (n - 1))               # 0 -> 1 through each second
        pulse = 1 + 0.18 * max(0.0, 1 - into * 4)   # the number pops a little as it changes
        f = QFont("Arial")
        f.setBold(True)
        f.setPixelSize(int(52 * s * pulse))
        p.setFont(f)
        p.setPen(QColor(255, 255, 255))
        p.drawText(box, Qt.AlignCenter, str(n))
    p.end()
    return img


def render(card: QImage, seconds: int, out, timeout_s: int = 300) -> bool:
    """Write the countdown video (no sound) to `out` (.mp4). True when it was written."""
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtMultimedia import (QMediaCaptureSession, QMediaFormat, QMediaRecorder, QVideoFrame,
                                      QVideoFrameInput)
    session = QMediaCaptureSession()
    vin = QVideoFrameInput()
    session.setVideoFrameInput(vin)
    rec = QMediaRecorder()
    session.setRecorder(rec)
    fmt = QMediaFormat(QMediaFormat.MPEG4)
    fmt.setVideoCodec(QMediaFormat.VideoCodec.H264)
    rec.setMediaFormat(fmt)
    rec.setQuality(QMediaRecorder.VeryHighQuality)
    rec.setVideoFrameRate(FPS)
    rec.setVideoResolution(QSize(card.width(), card.height()))
    rec.setOutputLocation(QUrl.fromLocalFile(str(out)))
    card = corrected(card)
    total = seconds * FPS
    state = {"i": 0, "error": ""}
    loop = QEventLoop()
    tick = QTimer()
    tick.setInterval(8)            # one frame at a time: sent faster, the encoder drops frames silently

    def send():
        if rec.recorderState() != QMediaRecorder.RecordingState:
            return
        i = state["i"]
        if i >= total:
            tick.stop()
            rec.stop()
            return
        frame = QVideoFrame(draw_frame(card, i / FPS, seconds))
        frame.setStartTime(i * 1_000_000 // FPS)
        frame.setEndTime((i + 1) * 1_000_000 // FPS)
        if vin.sendVideoFrame(frame):
            state["i"] += 1                       # not taken: the same frame again on the next tick

    def changed(st):
        if st == QMediaRecorder.RecordingState:
            QTimer.singleShot(300, tick.start)    # give the encoder a moment to start
        elif st == QMediaRecorder.StoppedState:
            loop.quit()

    def failed(_err, text):
        state["error"] = text
        loop.quit()
    tick.timeout.connect(send)
    rec.recorderStateChanged.connect(changed)
    rec.errorOccurred.connect(failed)
    rec.record()
    QTimer.singleShot(timeout_s * 1000, loop.quit)
    loop.exec()
    tick.stop()
    for sig in (tick.timeout, rec.recorderStateChanged, rec.errorOccurred):
        try:
            sig.disconnect()
        except (RuntimeError, TypeError):
            pass
    _free(tick, rec, vin, session, loop)
    if state["error"]:
        from discrip.logsetup import log
        log.warning("The XXX countdown couldn't be written: %s", state["error"])
    return not state["error"] and state["i"] >= total
