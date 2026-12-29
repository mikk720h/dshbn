"""The info card in the window's bottom right corner: facts about the film in the drive, or the season's
episode list with the episodes that are on this disc first."""

from __future__ import annotations

from html import escape

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QFrame, QLabel, QScrollArea, QSizePolicy

from discrip.discinfo import FilmFacts, Row, split_season
from discrip.gui.newview import DONE_C, WAIT_C

IDLE = "Facts about the film, or the show's episode list, show here once a disc is scanned."
SCANNING = "Reading the disc… the film's facts or the episode list show here as soon as DiscRip knows what it is."


def film_html(f: FilmFacts) -> str:
    out = [f"<p style='margin:0'><b>{escape(f.name)}</b>{f' ({f.year})' if f.year else ''}</p>"]
    if f.tagline:
        out.append(f"<p style='margin:0; color:{WAIT_C}'><i>{escape(f.tagline)}</i></p>")
    if f.rows:
        out.append("<table cellspacing='0' cellpadding='0' style='margin-top:6px'>" + "".join(
            f"<tr><td style='color:{WAIT_C}; padding:0 10px 3px 0'>{escape(what).replace(' ', '&nbsp;')}</td>"
            f"<td style='padding-bottom:3px'>{escape(text)}</td></tr>" for what, text in f.rows) + "</table>")
    if f.overview:
        out.append(f"<p style='margin:6px 0 0 0'>{escape(f.overview)}</p>")
    return "".join(out)


def scanned_html(name: str, fmt: str, lengths: list[int]) -> str:
    """A disc that is only scanned: what it is and how long its titles are (seconds), longest first."""
    long = sorted((round(n / 60) for n in lengths if n >= 600), reverse=True)
    short = len(lengths) - len(long)
    parts = [", ".join(f"{n} min" for n in long[:12]) + (", …" if len(long) > 12 else "")] if long else []
    if short:
        parts.append(f"{short} short clip{'s' if short != 1 else ''}")
    return (f"<p style='margin:0'><b>{escape(name)}</b></p>"
            f"<p style='margin:0; color:{WAIT_C}'>{escape(fmt)}</p>"
            f"<p style='margin:6px 0 0 0'>On the disc: {' and '.join(parts) or 'nothing to rip'}</p>"
            f"<p style='margin:6px 0 0 0; color:{WAIT_C}'>Press Rip disc to rip it. The film's facts or the "
            "episode list show here then.</p>")


def _episode_rows(rows: list[Row], have: set[int], here: bool, opened: str) -> str:
    out = []
    for r in rows:
        done = bool(r.numbers) and set(r.numbers) <= have
        tick = f"&nbsp;<span style='color:{DONE_C}'>✓</span>" if done else ""
        title = escape(r.title or f"Episode {r.code}")
        title = f"<b>{title}</b>" if here else title
        grey = "" if here else f"color:{WAIT_C};"
        if r.overview:                                # click: what the episode is about
            title = f"<a href='{r.code}' style='text-decoration:none; {grey or 'color:palette(text);'}'>{title}</a>"
        out.append(f"<tr><td align='right' style='{grey} padding:0 8px 3px 0'>{r.code}</td>"
                   f"<td width='100%' style='{grey} padding-bottom:3px'>{title}{tick}</td>"
                   f"<td align='right' style='color:{WAIT_C}; padding:0 0 3px 8px'>"
                   f"{f'{r.minutes}&nbsp;min' if r.minutes else ''}</td></tr>")
        if r.overview and r.code == opened:
            out.append(f"<tr><td></td><td colspan='2' style='color:{WAIT_C}; padding-bottom:6px'>"
                       f"{escape(r.overview)}</td></tr>")
    return "<table width='100%' cellspacing='0' cellpadding='0'>" + "".join(out) + "</table>"


def season_html(season: dict, plans, overviews: dict[int, str], have: set[int], opened: str = "") -> str:
    """plans None: the disc's titles aren't matched to episodes yet. opened: the code of the episode whose
    summary is shown."""
    here, rest = split_season(season, plans, overviews)
    out = [f"<p style='margin:0 0 6px 0'><b>{escape(season['show'])}</b> · Season {season['season']}</p>"]
    if plans is None:
        out.append(f"<p style='margin:0 0 6px 0; color:{WAIT_C}'>Finding out which episodes are on this disc…</p>")
    elif here:
        out += [f"<p style='margin:0 0 4px 0'>On this disc ({sum(len(r.numbers) or 1 for r in here)})</p>",
                _episode_rows(here, have, True, opened)]
    else:
        out.append("<p style='margin:0 0 6px 0'>No episodes found on this disc</p>")
    if rest:
        head = "Episodes" if plans is None else "Not on this disc"
        out += [f"<p style='margin:8px 0 4px 0; color:{WAIT_C}'>{head} ({len(rest)})</p>",
                _episode_rows(rest, have, False, opened)]
    notes = ["Click an episode to read what it's about."] if any(r.overview for r in here + rest) else []
    if any(r.numbers and set(r.numbers) <= have for r in here + rest):
        notes.append(f"<span style='color:{DONE_C}'>✓</span> = in your library")
    if notes:
        out.append(f"<p style='margin:6px 0 0 0; color:{WAIT_C}'>{'<br>'.join(notes)}</p>")
    return "".join(out)


class InfoText(QScrollArea):
    """The card's text: as tall as it needs, and scrolling inside the card when there is less room."""
    LEAST = 170

    def __init__(self, parent=None):
        super().__init__(parent)
        self.label = QLabel("")
        self.label.setTextFormat(Qt.RichText)
        self.label.setWordWrap(True)
        self.label.setContentsMargins(0, 0, 4, 0)     # off the scroll bar
        self.label.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.label.setTextInteractionFlags(Qt.TextBrowserInteraction)
        self.setWidget(self.label)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        self.viewport().setAutoFillBackground(False)
        self.label.setAutoFillBackground(False)
        self._fit()

    def show_html(self, html: str) -> None:
        if html == self.label.text():                  # refreshed every 2 seconds: keep the place scrolled to
            return
        self.label.setText(html)
        self._fit()

    def _needs(self) -> int:
        return max(self.label.heightForWidth(max(self.viewport().width(), 120)), 20) + 2

    def _fit(self) -> None:
        need = self._needs()
        self.setMinimumHeight(min(need, self.LEAST))
        self.setMaximumHeight(need)
        card = self.parentWidget()
        lay = card.layout() if card is not None else None
        if lay is not None:                           # the card around it is never taller than its text either
            m = lay.contentsMargins()
            card.setMaximumHeight(need + m.top() + m.bottom() + lay.spacing() + lay.itemAt(0).sizeHint().height())
        self.updateGeometry()

    def sizeHint(self) -> QSize:
        return QSize(200, min(self._needs(), self.LEAST))   # more when the pane has room for it

    def minimumSizeHint(self) -> QSize:
        return QSize(60, 20)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._fit()
