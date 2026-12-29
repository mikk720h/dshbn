"""Make things bigger for a moment: drag a column wider, drag the side panes, Ctrl + scroll for
bigger text. It all snaps back when you switch tab, unless Settings → Behaviour "Keep my column
widths, pane sizes and text size" is on: then the sizes are kept, also after a restart
(layout.json in DiscRip's folder).

Columns that fit themselves (to their contents, or to the window's width) keep doing that until the
mouse is over the column headers: then every column can be dragged."""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtWidgets import QApplication, QHeaderView, QLayout, QSplitter, QWidget

ZOOM_STEP = 0.1
ZOOM_MIN, ZOOM_MAX = 0.8, 2.5


class _Header:
    """One table's column headers: how its columns size themselves, and what was changed."""

    def __init__(self, header: QHeaderView):
        self.header = header
        self.modes = [header.sectionResizeMode(i) for i in range(header.count())]
        self.widths: list[int] = []         # the Interactive columns' first widths, to go back to
        self.frozen = False                 # every column draggable right now
        self.changed = False                # the user dragged a column
        self.pressed = False

    def freeze(self):
        """Every column draggable, at the width it has now."""
        h = self.header
        if self.frozen or h.count() != len(self.modes):
            return
        if not self.widths:
            self.widths = [h.sectionSize(i) for i in range(h.count())]
        now = [h.sectionSize(i) for i in range(h.count())]
        last = h.count() - 1
        for i, w in enumerate(now):
            if i == last and h.stretchLastSection():
                continue
            h.setSectionResizeMode(i, QHeaderView.Interactive)
            if w > 0:                       # 0: a hidden column, which keeps its own width
                h.resizeSection(i, w)
        self.frozen = True

    def reset(self):
        """Back to how the columns sized themselves at the start."""
        h = self.header
        if h.count() != len(self.modes):
            return
        for i, mode in enumerate(self.modes):
            h.setSectionResizeMode(i, mode)
            if mode == QHeaderView.Interactive and i < len(self.widths) and self.widths[i] > 0:
                h.resizeSection(i, self.widths[i])
        self.frozen = self.changed = False

    def sizes(self) -> list[int]:
        return [self.header.sectionSize(i) for i in range(self.header.count())]

    def apply(self, sizes: list[int]):
        """Widths kept from last time."""
        if len(sizes) != self.header.count():
            return
        self.freeze()
        for i, w in enumerate(sizes):
            if int(w) > 0 and not (i == len(sizes) - 1 and self.header.stretchLastSection()):
                self.header.resizeSection(i, int(w))
        self.changed = True


class Resizer(QObject):
    """Watches a window's tabs (and its side-pane splitter): drag, zoom, snap back on tab change."""

    def __init__(self, window: QWidget, tabs, keep, path: Path | None, splitter: QSplitter | None = None,
                 split_default: list[int] | None = None):
        super().__init__(window)
        self.window, self.tabs, self.keep, self.path, self.splitter = window, tabs, keep, path, splitter
        self.headers: dict[str, _Header] = {}
        self.zoom: dict[str, float] = {}
        self.fonts: dict[str, float] = {}           # each page's own text size at 100%
        # given, not measured: before the window is shown the panes are still squeezed
        self.split_default = list(split_default or (splitter.sizes() if splitter is not None else []))
        self.share = self._shares(self.split_default)   # the side panes' part of the window's width
        self.saved = self._load()
        self._save_soon = QTimer(self, singleShot=True, interval=500, timeout=self.save)
        tabs.currentChanged.connect(lambda _: self.snap_back())
        if splitter is not None:
            splitter.splitterMoved.connect(self._pane_dragged)
        QApplication.instance().installEventFilter(self)
        if self.keep():
            QTimer.singleShot(0, self.restore)

    # ------------------------------------------------------------------ where a widget is
    def _place(self, w: QWidget) -> tuple[str, QWidget] | None:
        """('tab:Library', the tab's page) / ('pane:0', a side pane) for a widget of the window."""
        for i in range(self.tabs.count()):
            page = self.tabs.widget(i)
            if page is w or page.isAncestorOf(w):
                return f"tab:{self.tabs.tabText(i)}", page
        if self.splitter is not None:
            for i in range(self.splitter.count()):
                pane = self.splitter.widget(i)
                if pane.isAncestorOf(w) and not pane.isAncestorOf(self.tabs):
                    return f"pane:{i}", pane
        return None

    def _header(self, h: QHeaderView) -> _Header | None:
        if h.orientation() != Qt.Horizontal or not self.window.isAncestorOf(h):
            return None
        place = self._place(h)
        if place is None:
            return None
        where, root = place
        mine = [x for x in root.findChildren(QHeaderView) if x.orientation() == Qt.Horizontal]
        key = f"{where}#{mine.index(h) if h in mine else 0}"
        if key not in self.headers or self.headers[key].header is not h:
            self.headers[key] = _Header(h)
            h.sectionResized.connect(lambda *_, k=key: self._dragged(k))
            if self.keep() and key in self.saved.get("headers", {}):
                self.headers[key].apply(self.saved["headers"][key])
        return self.headers[key]

    # ------------------------------------------------------------------ events
    def eventFilter(self, obj, event):
        t = event.type()
        if t == QEvent.Resize and obj is self.splitter:
            self.fit_panes()
        elif t in (QEvent.Enter, QEvent.Leave) and isinstance(obj, QHeaderView):
            rec = self._header(obj)
            if rec is not None:
                if t == QEvent.Enter:
                    rec.freeze()
                elif not rec.changed and not rec.pressed:
                    rec.reset()                     # only looked: the columns fit themselves again
        elif t in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease) \
                and isinstance(obj, QWidget) and isinstance(obj.parent(), QHeaderView):
            rec = self._header(obj.parent())
            if rec is not None:
                rec.pressed = t == QEvent.MouseButtonPress
        elif t == QEvent.Wheel and event.modifiers() & Qt.ControlModifier and isinstance(obj, QWidget):
            place = self._place(obj)
            if place is not None and place[0].startswith("tab:"):
                self.step(place[0], 1 if event.angleDelta().y() > 0 else -1)
                return True
        return False

    def _dragged(self, key: str):
        rec = self.headers.get(key)
        if rec is not None and rec.pressed:
            rec.changed = True
            self._changed()

    def _changed(self):
        if self.keep():
            self._save_soon.start()

    # ------------------------------------------------------------------ side panes
    @staticmethod
    def _shares(sizes: list[int]) -> tuple[float, float] | None:
        """How much of the window the left and right pane take, so it is the same look on any screen."""
        total = sum(sizes)
        return (sizes[0] / total, sizes[2] / total) if len(sizes) == 3 and total > 0 else None

    def _pane_dragged(self, *_):
        now = self._shares(self.splitter.sizes())
        if now and self.share:                      # a pane that isn't shown keeps the share it had
            self.share = (now[0] or self.share[0], now[1] or self.share[1])
        self._changed()

    def fit_panes(self):
        """The window got another size (or screen): the panes keep their share of it."""
        if self.splitter is None or self.share is None:
            return
        shown = [not self.splitter.widget(i).isHidden() for i in range(3)]
        room = self.splitter.contentsRect().width() - self.splitter.handleWidth() * (sum(shown) - 1)
        if room <= 0:
            return
        left, right = (max(self.splitter.widget(i).minimumWidth(), round(room * part)) if shown[i] else 0
                       for i, part in ((0, self.share[0]), (2, self.share[1])))
        self.splitter.setSizes([left, max(1, room - left - right), right])

    # ------------------------------------------------------------------ text size
    def current_tab(self) -> str:
        return f"tab:{self.tabs.tabText(self.tabs.currentIndex())}"

    def _page(self, key: str) -> QWidget | None:
        for i in range(self.tabs.count()):
            if f"tab:{self.tabs.tabText(i)}" == key:
                return self.tabs.widget(i)
        return None

    def step(self, key: str | None = None, direction: int = 1):
        """Bigger (1), smaller (-1) or back to normal (0) text on a tab (the shown one by default)."""
        key = key or self.current_tab()
        z = 1.0 if direction == 0 else self.zoom.get(key, 1.0) + direction * ZOOM_STEP
        self.set_zoom(key, round(min(max(z, ZOOM_MIN), ZOOM_MAX), 2))
        self._changed()

    def set_zoom(self, key: str, z: float):
        page = self._page(key)
        if page is None:
            return
        base = self.fonts.setdefault(key, page.font().pointSizeF())
        f = page.font()
        f.setPointSizeF(base * z)
        page.setFont(f)
        if z == 1.0:
            self.zoom.pop(key, None)
        else:
            self.zoom[key] = z

    # ------------------------------------------------------------------ snap back / keep
    def snap_back(self):
        """Switched tab: everything back to its normal size (not when the sizes are to be kept)."""
        if self.keep():
            return
        self.reset()

    def reset(self):
        for rec in self.headers.values():
            if rec.frozen:
                rec.reset()
        for key in list(self.zoom):
            self.set_zoom(key, 1.0)
        if self.splitter is not None and self.split_default:
            self.share = self._shares(self.split_default)
            if self.share is None:
                self.splitter.setSizes(self.split_default)
            else:
                self.fit_panes()

    def state(self) -> dict:
        return {"headers": {k: r.sizes() for k, r in self.headers.items() if r.changed},
                "zoom": dict(self.zoom),
                "panes": self.splitter.sizes() if self.splitter is not None else []}

    def save(self):
        if self.path is None or not self.keep():
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.state(), indent=1), encoding="utf-8")
        except OSError:
            pass

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8")) if self.path else {}
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def restore(self):
        """The sizes kept from last time (Keep my sizes is on)."""
        for key, z in (self.saved.get("zoom") or {}).items():
            if isinstance(z, (int, float)):
                self.set_zoom(key, float(z))
        panes = self.saved.get("panes") or []
        if self.splitter is not None and len(panes) == self.splitter.count() and all(p > 0 for p in panes):
            self.share = self._shares(panes)            # kept on a bigger screen: the same share of this one
            if self.share is None:
                self.splitter.setSizes([int(p) for p in panes])
            else:
                self.fit_panes()
        for page in [self.tabs.widget(i) for i in range(self.tabs.count())] + \
                ([self.splitter.widget(i) for i in range(self.splitter.count())] if self.splitter else []):
            for h in page.findChildren(QHeaderView):
                self._header(h)                     # registering applies its kept widths

    def keep_changed(self):
        """Settings saved: keeping switched on stores the sizes now; switched off forgets them."""
        if self.keep():
            self.save()
        else:
            if self.path is not None:
                self.path.unlink(missing_ok=True)
            self.saved = {}
            self.reset()


class FitHeight(QWidget):
    """The inside of a scrolling pane: takes just the height there is when that's enough, so it doesn't scroll
    a few pixels for nothing. In a lower window it has the height it likes best, and scrolls."""

    def heightForWidth(self, width):
        likes = super().heightForWidth(width)
        there = self.parentWidget().height() if self.parentWidget() is not None else 0
        if self.layout() is None or likes < 0:
            return likes
        return min(likes, there) if there >= self.layout().minimumHeightForWidth(width) else likes


class FlowLayout(QLayout):
    """A row of buttons that goes on in a second row when the window is too narrow for them all,
    instead of making the window wider (Qt's own flow-layout example, without the extras)."""

    def __init__(self, parent=None, spacing: int = 6):
        super().__init__(parent)
        self._items = []
        self._gap = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientations(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._place(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._place(rect, move=True)

    def sizeHint(self):
        w = sum(i.sizeHint().width() for i in self._items if not i.isEmpty())
        w += self._gap * max(0, sum(not i.isEmpty() for i in self._items) - 1)
        h = max((i.sizeHint().height() for i in self._items if not i.isEmpty()), default=0)
        return QSize(w, h)

    def minimumSize(self):
        size = QSize()
        for i in self._items:
            if not i.isEmpty():
                size = size.expandedTo(i.minimumSize())
        return size

    def _place(self, rect, move):
        x, y, line = rect.x(), rect.y(), 0
        for item in self._items:
            if item.isEmpty():
                continue
            hint = item.sizeHint()
            if x > rect.x() and x + hint.width() > rect.right() + 1:
                x, y, line = rect.x(), y + line + self._gap, 0
            if move:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._gap
            line = max(line, hint.height())
        return y + line - rect.y()


class DialogSizes(QObject):
    """A window that opens as you left it: its size and its columns' widths (window_sizes.json)."""

    FILE = "window_sizes.json"

    def __init__(self, dialog: QWidget, name: str, folder: Path, headers: dict[str, QHeaderView]):
        super().__init__(dialog)
        self.dialog, self.name, self.path, self.headers = dialog, name, Path(folder) / self.FILE, headers
        saved = self._load().get(name) or {}
        self.kept = bool(saved.get("columns"))           # you have dragged a column before
        size = saved.get("size") or []
        if len(size) == 2 and all(isinstance(v, int) and v > 200 for v in size):
            room = dialog.screen().availableGeometry()
            dialog.resize(min(size[0], room.width()), min(size[1], room.height()))
        for key, widths in (saved.get("columns") or {}).items():
            h = headers.get(key)
            if h is not None and isinstance(widths, list) and len(widths) == h.count():
                for i, w in enumerate(widths):
                    if isinstance(w, int) and w > 0:
                        h.resizeSection(i, w)
        for h in headers.values():
            h.viewport().installEventFilter(self)
        dialog.finished.connect(self.save)

    def eventFilter(self, obj, event):
        t = event.type()
        if t == QEvent.MouseButtonPress:
            self._before = self._widths()
        elif t in (QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick) and self._widths() != getattr(
                self, "_before", None):
            self.kept = True
        return False

    def _widths(self) -> dict:
        return {k: [h.sectionSize(i) for i in range(h.count())] for k, h in self.headers.items()}

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self, *_):
        data = self._load()
        mine = {"size": [self.dialog.width(), self.dialog.height()]}
        if self.kept:
            mine["columns"] = self._widths()
        data[self.name] = mine
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(data, indent=1), encoding="utf-8")
        except OSError:
            pass
