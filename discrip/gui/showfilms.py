"""Movies in shows: which of your movies belong in a show, where you want each, and the button that links them on your
server. Also the question DiscRip asks by itself when a new show or movie is done (ShowFilms)."""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from discrip import jellyfin, serverfilms, showlinks
from discrip.jobqueue import DONE, HELD, PENDING, RUNNING
from discrip.logsetup import log
from discrip.showfilm import SEASON, Place

CHOOSE, NOT, OTHER = "choose", "not", "other"
ELSE = ", a story of its own"
MISSING = ", you don't have it yet"


def short(place: Place) -> str:
    """"Last in season 5": the show has its own column."""
    text = place.text()
    if place.where == SEASON:
        return f"Last in season {place.season}"
    return "First, before everything else" if text.startswith("at the start") else f"After S{place.season}.E{place.episode}"


class PlaceBox(QComboBox):
    """The wheel scrolls the list it is in: turned over a box it would have changed your answer, and kept it."""

    def wheelEvent(self, event):
        event.ignore()


def _places(f) -> list[tuple[str, object]]:
    """The places to choose from, the one it is supposed to have first."""
    out = [(f"{short(f.place)} (where it's supposed to be)" if f.sure and f.story else short(f.place), f.place)]
    out += [(f"Last in season {s}", Place(f.show, SEASON, s)) for s in f.seasons if Place(f.show, SEASON, s) != f.place]
    if f.answer and f.answer not in [p for _, p in out]:
        out.append((short(f.answer), f.answer))
    return [*out, ("Another place…", OTHER), ("Not in the show", NOT)]


def _suggestion(f):
    """The place, or NOT when it was left out or may be there already as an episode."""
    return NOT if f.story is False or f.there else f.place


def _other_place(parent, f) -> Place | None:
    from discrip.gui.dialogs import ShowPlaceDialog
    d = ShowPlaceDialog(parent.cfg, parent.queue, f.film, f.answer or f.place, parent)
    d.show_box.setEnabled(False)                              # the show is this one's
    return d.answer() if d.exec() == QDialog.Accepted else None


def _save(parent, f, data) -> bool:
    """Keep the answer: a place, NOT, or CHOOSE for none."""
    try:
        if data == CHOOSE:
            showlinks.forget(parent.cfg.state_dir, f.film, f.year, f.show)
        else:
            showlinks.remember(parent.cfg.state_dir, f.film, f.year, f.show, None if data == NOT else data, f.show_year,
                               tmdb=f.tmdb, show_tmdb=f.show_tmdb)
    except OSError as exc:
        QMessageBox.warning(parent, "Not saved", str(exc))
        return False
    showlinks.share_soon(parent.cfg)
    f.answered, f.answer = data != CHOOSE, None if data in (CHOOSE, NOT) else data
    return True


class AskFilms(QDialog):
    """One movie at a time, with a suggestion. Nothing is kept before you press a button, and more can be added meanwhile."""

    def __init__(self, cfg, queue, found: list, parent=None):
        super().__init__(parent)
        self.cfg, self.queue, self.found, self.at = cfg, queue, list(found), 0
        self.setWindowTitle("A movie in a show")
        self.resize(560, 260)
        lay = QVBoxLayout(self)
        self.count, self.title, self.text, self.hint = QLabel(), QLabel(), QLabel(), QLabel()
        font = self.title.font()
        font.setPointSizeF(font.pointSizeF() * 1.4)
        font.setBold(True)
        self.title.setFont(font)
        for label in (self.count, self.title, self.text, self.hint):
            label.setTextFormat(Qt.PlainText)
            label.setWordWrap(True)
            lay.addWidget(label)
        self.box = PlaceBox()
        self.box.activated.connect(self._chosen)
        lay.addWidget(self.box)
        lay.addStretch(1)
        row = QHBoxLayout()
        self.back_btn, self.later_btn = QPushButton("Back"), QPushButton("Ask me later")
        self.not_btn, self.put_btn = QPushButton("Not in the show"), QPushButton("Put it there")
        self.back_btn.clicked.connect(lambda: self._show(self.at - 1))
        self.later_btn.clicked.connect(lambda: self._show(self.at + 1))
        self.not_btn.clicked.connect(lambda: self._answer(NOT))
        self.put_btn.clicked.connect(lambda: self._answer(self.box.currentData()))
        for b in (self.back_btn, self.later_btn, self.not_btn, self.put_btn):
            b.setAutoDefault(False)                           # it opens by itself: an Enter meant for something else answers nothing
            row.addWidget(b)
        row.insertStretch(1, 1)
        lay.addLayout(row)
        self._show(0)

    def _show(self, at: int):
        if at >= len(self.found):
            self.close()
            return
        self.at, f = at, self.found[at]
        self._number()
        self.title.setText(f.film + (f" ({f.year})" if f.year else ""))
        out = _suggestion(f) == NOT
        self.text.setText(" ".join(x for x in (
            f"Does it belong in {f.show}?", "You don't have the movie yet." if f.missing else "",
            "DiscRip can't tell if it carries on the show." if f.story is None else "", f.says) if x))
        why = f"it may already be there as {f.there}" if f.there else f.why or "it has a story of its own"
        self.hint.setText(f"Suggestion: Not in the show ({why})." if out else
                          f"Suggestion: {short(f.place)}." + ("" if f.sure else " That is a guess; the dates don't tell."))
        self._fill_box(f.answer or (NOT if f.answered else _suggestion(f)))

    def _fill_box(self, want):
        self.box.clear()
        for text, data in _places(self.found[self.at]):
            self.box.addItem(text, data)
        places = [self.box.itemData(i) for i in range(self.box.count())]
        if want not in places:                                # "Another place…", not kept yet
            self.box.insertItem(0, short(want), want)
            places.insert(0, want)
        self.box.setCurrentIndex(places.index(want))
        self._was = want
        self._chosen()

    def _number(self):
        self.count.setText(f"Movie {self.at + 1} of {len(self.found)}")
        self.back_btn.setEnabled(self.at > 0)

    def _chosen(self, *_):
        if self.box.currentData() == OTHER:
            self._fill_box(_other_place(self, self.found[self.at]) or self._was)
            return
        self._was = self.box.currentData()
        self.put_btn.setEnabled(self._was != NOT)

    def _answer(self, data):
        if _save(self, self.found[self.at], data):
            self._show(self.at + 1)

    def more(self, found: list):
        """More to ask about; the one you are looking at stays."""
        have = {showlinks._pair(f.film, f.year, f.show) for f in self.found}
        self.found += [f for f in found if showlinks._pair(f.film, f.year, f.show) not in have]
        self._number()


class ShowFilmsDialog(QDialog):
    """All of them in a list, with the button for the server."""

    def __init__(self, cfg, queue, parent=None, fetch=None):
        super().__init__(parent)
        self.cfg, self.queue, self.fetch = cfg, queue, fetch
        self.found, self.boxes, self._thread, self._done, self._said = [], [], None, None, ""
        self.shared = ""                                      # why the answers couldn't be fetched from your server
        self._now = set()                                     # answered in this list just now: they stay in sight
        self._stop = threading.Event()
        self.setWindowTitle("Movies in shows")
        self.resize(960, 600)
        lay = QVBoxLayout(self)
        hint = QLabel("These movies may carry on one of your shows, or add something to it. Choose where you want to watch each one; nothing happens "
                      "to those you leave. A movie stays under your movies too. After you have moved the movie and the show to "
                      "your server, the button makes the links there. A link takes no extra space.")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        lay.addWidget(self.search)
        self.missing_box = QCheckBox("Also movies I don't have yet (asks TMDB about each of your shows)")
        self.missing_box.toggled.connect(lambda _: self._look_again())
        lay.addWidget(self.missing_box)
        self.own_box = QCheckBox("Show the movies that were left out")
        self.own_box.toggled.connect(self._filter)
        lay.addWidget(self.own_box)
        self.answered_box = QCheckBox("Show the movies I've answered")
        self.answered_box.setToolTip("Your answers are kept. Here you can change one")
        self.answered_box.toggled.connect(self._filter)
        lay.addWidget(self.answered_box)
        self.ask_btn = QPushButton("Ask me one by one")
        self.ask_btn.setToolTip("Goes through the movies in the list that you haven't answered, with a suggestion for each")
        self.ask_btn.clicked.connect(self.ask)
        top = QHBoxLayout()                                   # above the list, where you see it
        top.addWidget(self.ask_btn)
        top.addWidget(QLabel("Goes through those you haven't answered, with the suggested place chosen beforehand."), 1)
        lay.addLayout(top)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Movie", "Show", "Watch it"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        for c in (0, 1):
            self.table.horizontalHeader().setSectionResizeMode(c, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Interactive)
        self.table.setColumnWidth(2, 330)
        lay.addWidget(self.table, 1)
        self.said = QLabel("")
        self.said.setWordWrap(True)
        lay.addWidget(self.said)
        row = QHBoxLayout()
        self.link_btn = QPushButton("Make the links on my server")
        self.link_btn.setToolTip("Opens your server's Movies and TV folders, links the movies you chose into their shows, and "
                                 "turns movies that are stored twice into links. Nothing is ever copied")
        self.link_btn.clicked.connect(self.link)
        self.add_btn = QPushButton("Add a movie…")
        self.add_btn.setToolTip("A movie that isn't in the list, also one you don't have yet: its place is ready for when you get it")
        self.add_btn.clicked.connect(self.add)
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.clicked.connect(self._stop.set)
        self.stop_btn.hide()
        self.close_btn = QPushButton("Close")
        self.close_btn.clicked.connect(self.close)
        row.addWidget(self.link_btn)
        row.addWidget(self.add_btn)
        row.addWidget(self.stop_btn)
        row.addStretch(1)
        row.addWidget(self.close_btn)
        lay.addLayout(row)
        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._poll)
        self._look_again()

    # -- the list
    def _look_again(self):
        self._stop.clear()
        missing = self.missing_box.isChecked()
        self._run(lambda: self._look(missing), self._fill, "Looking through your movies and shows…")

    def _look(self, missing: bool = False):
        self.shared = showlinks.share(self.cfg)               # the answers from your other PC first
        if serverfilms.source(self.cfg):
            serverfilms.refresh(self.cfg)
        return showlinks.look(self.cfg, self.queue, fetch=self.fetch, missing=missing, stop=self._stop.is_set)

    def _fill(self, found):
        if isinstance(found, Exception):
            self.said.setText(f"That didn't work: {found}")
            return
        self.found, self.boxes = found, []
        self.table.setRowCount(len(found))
        for r, f in enumerate(found):
            left = f.story is False and not f.answered
            about = (MISSING if f.missing else "") + ((f", left out: {f.why}" if f.why else ELSE) if left else "") \
                + (f", maybe already there as {f.there}" if f.there and not f.answered else "") + (f"\n{f.says}" if f.says else "")
            for c, text in enumerate((f.film + (f" ({f.year})" if f.year else "") + about, f.show)):
                self.table.setItem(r, c, QTableWidgetItem(text))
            box = PlaceBox()
            self.boxes.append(box)
            self._options(r)
            box.activated.connect(lambda _, r=r: self._picked(r))
            self.table.setCellWidget(r, 2, box)
        self.table.resizeRowsToContents()
        self._filter()
        self._count()

    def _options(self, r: int):
        f, box = self.found[r], self.boxes[r]
        suggested = "Not in the show" if _suggestion(f) == NOT else short(f.place)
        box.clear()
        for text, data in [(f"Choose… (suggestion: {suggested[0].lower() + suggested[1:]})", CHOOSE), *_places(f)]:
            box.addItem(text, data)
        want = CHOOSE if not f.answered else f.answer or NOT
        box.setCurrentIndex(next(i for i in range(box.count()) if box.itemData(i) == want))

    def _picked(self, r: int):
        f, data = self.found[r], self.boxes[r].currentData()
        if data == OTHER:
            data = _other_place(self, f)
        if data is not None and _save(self, f, data):
            self._now.add(showlinks._pair(f.film, f.year, f.show))
        self._options(r)
        self._count()

    def _unanswered(self) -> list:
        """A show's movies after each other, in the order they came out."""
        return sorted((f for r, f in enumerate(self.found) if not f.answered and not self.table.isRowHidden(r)),
                      key=lambda f: (f.show.casefold(), f.year or 0))

    def ask(self):
        AskFilms(self.cfg, self.queue, self._unanswered(), self).exec()
        self._fill(self.found)

    def add(self):
        """A film the list doesn't have, maybe one you don't own yet."""
        from discrip.gui.dialogs import ShowPlaceDialog
        from discrip.library import _name_year
        text, ok = QInputDialog.getText(self, "Add a movie", "The movie's name and year, like Serenity (2005).\n"
                                        "You don't need to have it yet:")
        if not ok or not text.strip():
            return
        film, year = _name_year(text.strip())
        if not year:
            QMessageBox.information(self, "Add a movie", "Write the year too, like Serenity (2005), so DiscRip knows it "
                                    "when it comes.")
            return
        d = ShowPlaceDialog(self.cfg, self.queue, text.strip(), None, self)
        if d.exec() != QDialog.Accepted:
            return
        place = d.answer()
        show, show_year = _name_year(place.show)
        try:
            showlinks.remember(self.cfg.state_dir, film, year, place.show, place, show_year)
        except OSError as exc:
            QMessageBox.warning(self, "Not saved", str(exc))
            return
        showlinks.share_soon(self.cfg)
        key = showlinks._pair(film, year, place.show)
        self._now.add(key)
        kept = [f for f in self.found if showlinks._pair(f.film, f.year, f.show) != key]
        self._fill([showlinks.Found(film, year, place.show, show_year, place, False, [], place, True), *kept])

    def _filter(self, *_):
        text = self.search.text().strip().casefold()
        for r, f in enumerate(self.found):
            own = f.story is False and not f.answered and not self.own_box.isChecked()
            done = f.answered and not self.answered_box.isChecked() and showlinks._pair(f.film, f.year, f.show) not in self._now
            self.table.setRowHidden(r, own or done or text not in f"{f.film} {f.show}".casefold())
        self.ask_btn.setEnabled(bool(self._unanswered()))

    def _count(self):
        self.ask_btn.setEnabled(bool(self._unanswered()))
        done = sum(f.answered for f in self.found)
        self.answered_box.setText(f"Show the {done} movie{'s' * (done != 1)} I've answered" if done else "Show the movies I've answered")
        self.answered_box.setEnabled(bool(done))
        out = sum(f.story is False and not f.answered for f in self.found)
        self.own_box.setText(f"Show the {out} movies that were left out, and why" if out != 1 else "Show the movie that was left out, and why")
        self.own_box.setEnabled(bool(out))
        chosen = sum(f.answer is not None for f in self.found)
        n = sum(f.story is not False and not f.answered for f in self.found)
        self.said.setText((f"{n} movie{'s' * (n != 1)} left to answer." + (f" You have answered {done}." if done else ""))
                          if self.found else "No movie was found that belongs in one of your shows.")
        if jellyfin.is_on(self.cfg):
            self.said.setText(self.said.text() + (" Your answers are kept on this PC, and on your Jellyfin server as soon as it "
                                                  f"can be reached. {self.shared}" if self.shared else
                                                  " Your answers are kept on your Jellyfin server too, for every PC with DiscRip."))

    # -- the button
    def link(self):
        try:
            showlinks.folders(self.cfg)
        except showlinks.Problem as exc:
            QMessageBox.information(self, "Movies in shows", str(exc))
            return
        chosen = self._sure(showlinks.to_do(self.cfg.state_dir))
        if chosen is None:
            return
        self._stop.clear()

        def say(text):
            self._said = text
        self.stop_btn.show()
        self._run(lambda: showlinks.fix(self.cfg, say, self._stop.is_set, chosen), self._linked, "Looking at your server's folders…")

    def _sure(self, answers: list[dict]) -> list[dict] | None:
        """What will be done, before anything is: untick what shouldn't be. None: Cancel."""
        d = QDialog(self)
        d.setWindowTitle("Make these links?")
        d.resize(620, 420)
        lay = QVBoxLayout(d)
        text = QLabel(("Nothing has been changed on your server yet. Untick the ones you don't want now; those that aren't on your server "
                       "yet are left waiting." if answers else "There is no new movie to link.")
                      + " DiscRip also looks for movies that are stored twice, and makes the second one a link when every "
                        "byte is the same.")
        text.setWordWrap(True)
        lay.addWidget(text)
        rows = QListWidget()
        for a in answers:
            what = showlinks.title_of(a) + (f", {Place(**a['place']).text()}" if a["place"] else f", out of {a['show']}")
            row = QListWidgetItem(what + (" (DiscRip chose this place)" if a.get("itself") and a["place"] else ""))
            row.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            row.setCheckState(Qt.Checked)
            rows.addItem(row)
        rows.setVisible(bool(answers))
        lay.addWidget(rows, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(d.accept)
        bb.rejected.connect(d.reject)
        lay.addWidget(bb)
        d.rows = rows
        if d.exec() != QDialog.Accepted:
            return None
        return [a for i, a in enumerate(answers) if rows.item(i).checkState() == Qt.Checked]

    def _linked(self, report):
        self.stop_btn.hide()
        showlinks.share_soon(self.cfg)
        self._count()
        if isinstance(report, Exception):
            QMessageBox.warning(self, "Movies in shows", str(report))
            return
        text = showlinks.told(report)
        log.info("Movies in shows, on your server: %s", text.replace("\n", " "))
        QMessageBox.information(self, "Movies in shows", text)

    # -- in the background
    def _run(self, work, done, text: str):
        out = []

        def run():
            try:
                out.append(work())
            except Exception as exc:  # noqa: BLE001 - shown to you
                log.warning("Movies in shows: %s", exc)
                out.append(exc)
        self._said = text
        self.said.setText(text)
        self.link_btn.setEnabled(False)
        self.missing_box.setEnabled(False)
        self.ask_btn.setEnabled(False)
        self.add_btn.setEnabled(False)
        self.table.setEnabled(False)
        self._done = lambda: done(out[0])
        self._thread = threading.Thread(target=run, name="show-films", daemon=True)
        self._thread.start()
        self._timer.start()

    def _poll(self):
        if self._thread is None:
            return
        if self._thread.is_alive():
            self.said.setText(self._said)
            return
        self._timer.stop()
        self._thread = None
        self.link_btn.setEnabled(True)
        self.missing_box.setEnabled(True)
        self.ask_btn.setEnabled(bool(self._unanswered()))
        self.add_btn.setEnabled(True)
        self.table.setEnabled(True)
        self._done()

    def closeEvent(self, event):
        self._stop.set()                                     # a comparison under way ends; every link is made whole or not
        self._timer.stop()
        super().closeEvent(event)


class ShowFilms:
    """The main window's part. When a movie is done, or the last waiting file of a show, look whether a movie belongs in a
    show. Nothing waits for an answer: you can rip a pile, and every question is in one window when you come back. What
    was done before DiscRip closed, or not answered yet, is looked at again the next time it opens."""

    _films_look = None
    _films_window = None

    def show_films_in_shows(self):
        d = ShowFilmsDialog(self.cfg, self.queue, self)
        d.setAttribute(Qt.WA_DeleteOnClose)
        d.show()
        return d

    def _check_show_films(self, jobs):
        if self._films_look is not None or self._quitting:
            return
        if not hasattr(self, "_films_seen"):
            self._films_seen = set()                         # jobs looked at since DiscRip opened
            self._films_asked = set()                        # and films asked about: not again after every disc
        new = [j for j in jobs if j.status == DONE and not j.review and not j.looked and j.id not in self._films_seen]
        if not new:
            return
        root = Path(self.cfg.paths.series_dir)

        def show_of(job):
            dst = Path(job.dst)
            return dst.relative_to(root).parts[0] if job.kind == "episode" and dst.is_relative_to(root) else ""
        busy = {show_of(j) for j in jobs if j.status in (PENDING, RUNNING, HELD)} - {""}
        todo: dict[tuple, list] = {}
        for j in new:
            if show_of(j) in busy:
                continue
            self._films_seen.add(j.id)
            what = ("show", show_of(j)) if j.kind == "episode" else ("film", j.label)
            if j.kind in ("episode", "movie") and what[1] and not j.place:
                todo.setdefault(what, []).append(j)
        if not todo:
            return
        cfg, queue, out, settled, left = self.cfg, self.queue, [], [], []

        def work():
            showlinks.share(cfg)                             # answered on another PC: not asked again
            serverfilms.films(cfg)                           # the list of your server, looked up again when it is old
            for (kind, name), its in todo.items():
                try:
                    every = [f for f in showlinks.look(cfg, queue, missing=kind == "show", **{kind: name}) if not f.answered and not f.missing]
                    found = [f for f in every if f.story is not False]
                    left.extend(f for f in every if f.story is False and f not in left)
                except Exception as exc:  # noqa: BLE001 - only a question
                    log.info("Is there a movie for %s? %s", name, exc)
                    continue
                out.extend(f for f in found if f not in out)
                if all(f.itself for f in found):
                    settled.extend(its)
        t = self._films_look = threading.Thread(target=work, name="show-films", daemon=True)
        t.start()

        def poll():
            if t.is_alive():
                QTimer.singleShot(300, poll)
                return
            self._films_look = None
            if self._quitting:                               # looked at again when DiscRip opens
                return
            placed = [f for f in out if f.itself and self._place_itself(f)]
            if placed:
                first = placed[0]
                self.notify("A movie in a show", f"{first.film} goes {first.place.text()}."
                            if len(placed) == 1 else f"{len(placed)} movies have their place in a show now. See Disc, Movies in shows.")
            if settled:
                for j in settled:
                    j.looked = True
                self.queue.save()
            ask = [f for f in out if f not in placed and (f.film, f.year, f.show) not in self._films_asked]
            new = [f for f in left if (f.film, f.year, f.show) not in self._films_asked]
            if new:                                          # never left out without a word
                log.info("Left out of a show: %s", "; ".join(f"{f.film} ({f.show}): {f.why}" for f in new))
                self._films_asked |= {(f.film, f.year, f.show) for f in new}
                if not ask:
                    self.notify("Left out of a show", (f"{new[0].film} isn't put in {new[0].show}: {new[0].why}." if len(new) == 1 else
                                f"{len(new)} movies aren't put in {new[0].show if len({f.show for f in new}) == 1 else 'your shows'}.")
                                + " Is that wrong? Change it in Disc, Movies in shows.")
            if ask:
                self._films_asked |= {(f.film, f.year, f.show) for f in ask}
                self._ask_show_films(ask + new)
        QTimer.singleShot(300, poll)

    def _place_itself(self, f) -> bool:
        """A film that is part of the show's story needs no question; Movies in shows can still move it."""
        try:
            showlinks.remember(self.cfg.state_dir, f.film, f.year, f.show, f.place, f.show_year,
                               tmdb=f.tmdb, show_tmdb=f.show_tmdb, itself=True)
        except OSError as exc:
            log.warning("The place of %s wasn't kept: %s", f.film, exc)
            return False
        showlinks.share_soon(self.cfg)
        log.info("%s goes %s. Change it in Disc, Movies in shows.", f.film, f.place.text())
        return True

    def _ask_show_films(self, found):
        """One window that asks about one at a time; more are added to it while you are away."""
        log.info("Movies that seem to belong in a show: %s", ", ".join(f"{f.film} ({f.show})" for f in found))
        if self._films_window is not None:
            self._films_window.more(found)
            return
        self.notify("A movie in a show", f"{found[0].film} seems to belong in {found[0].show}. Where do you want to watch it?"
                    if len(found) == 1 else f"{len(found)} movies seem to belong in a show. Where do you want them?")
        d = self._films_window = AskFilms(self.cfg, self.queue, found, self)
        d.finished.connect(self._films_answered)
        d.show()

    def _films_answered(self, *_):
        if self._films_window is not None:
            self._films_window.deleteLater()
            self._films_window = None
