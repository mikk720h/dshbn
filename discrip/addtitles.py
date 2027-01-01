"""Titles you add to a disc's rip while it runs (right-click in This disc, "Add to the queue").

The window puts them in an AddTitles; the rip takes them one at a time when its own titles are done, so
nothing that was already planned waits for them. The window and the rip run in different threads."""

from __future__ import annotations

import threading
from dataclasses import dataclass

from discrip.series import EpisodePlan


@dataclass
class Added:
    title: object                       # makemkv's Title (or a piece of one)
    plan: EpisodePlan | None = None     # a series disc: what it becomes; None on a film disc (an extra)
    before: dict | None = None          # the plan as it was, to take the title out again (None: a new plan)


class AddTitles:
    def __init__(self):
        self._lock = threading.Lock()
        self._waiting: list[Added] = []
        self._taken: list[Added] = []
        self._over = False
        self._count = 0

    # ---- the window
    def add_film_title(self, title) -> bool:
        """An extra of the film. False: too late, the rip is over."""
        return self._add(Added(title))

    def add_to_series(self, plans: list, title, season: int, episode: int | None = None,
                      whole_show: bool = False) -> bool:
        """As episode `episode`, or as an extra (None; of the whole show or its season). `plans` is the rip's own list: its plan changes at once,
        so the window shows the title as waiting. False: too late, the rip is over."""
        plan = next((p for p in plans if p.title.id == title.id), None)
        before = dict(vars(plan)) if plan is not None else None
        new = plan if plan is not None else EpisodePlan(title, False, season)
        with self._lock:
            if self._over:
                return False
            self._count += 1
            if episode is None:
                if new.kind != "extra":                     # an episode's name is not the extra's
                    new.episode_title, new.title_from = "", ""
                new.kind, new.episode = "extra", None
            else:
                if new.kind != "episode" or new.episode != episode:
                    new.episode_title, new.title_from = "", ""
                new.kind, new.season, new.episode = "episode", season, episode
            new.episode_last, new.note, new.whole_show = None, "added by you", whole_show
            new.added, new.include = self._count, True
            if plan is None:
                plans.append(new)
            self._waiting.append(Added(title, new, before))
        return True

    def undo(self, title_id: int, plans: list) -> bool:
        """Take an added title out again. False: it is being ripped already."""
        with self._lock:
            item = next((a for a in self._waiting if a.title.id == title_id), None)
            if item is None:
                return False
            self._waiting.remove(item)
            if item.plan is not None:
                if item.before is None:
                    plans[:] = [p for p in plans if p is not item.plan]
                else:
                    vars(item.plan).update(item.before)
        return True

    def _add(self, item: Added) -> bool:
        with self._lock:
            if self._over:
                return False
            if not any(a.title.id == item.title.id for a in self._waiting + self._taken):
                self._waiting.append(item)
            return True

    def titles(self) -> list:
        """Every title added, in turn: also the ones ripped already."""
        with self._lock:
            return [a.title for a in self._taken + self._waiting]

    # ---- the rip
    def begin(self) -> None:
        """A rip starts, or starts over (the disc came out): what was added counts again."""
        with self._lock:
            self._waiting, self._taken, self._over = self._taken + self._waiting, [], False

    def waiting(self) -> list[Added]:
        with self._lock:
            return list(self._waiting)

    def holds(self, plan) -> bool:
        return any(a.plan is plan for a in self.waiting())

    def take(self) -> Added | None:
        """The next one. None: there is none, and from now on it is too late to add any."""
        with self._lock:
            if not self._waiting:
                self._over = True
                return None
            self._taken.append(self._waiting.pop(0))
            return self._taken[-1]

    def take_pieces(self, parent_id: int) -> list[Added]:
        """Added pieces of a long title that is ripped now: cut out along with its other pieces."""
        with self._lock:
            mine = [a for a in self._waiting if getattr(a.title, "parent_id", None) == parent_id]
            self._waiting = [a for a in self._waiting if not any(a is m for m in mine)]
            self._taken += mine
            return mine
