"""How sure DiscRip is of a disc's name, in one of three words with the reason: Sure, Fairly sure, A guess.

Shown under the name on the Disc card. An encode of a film whose name is a guess says so in the queue too, so
it can be looked at before it ends up in the library."""

from __future__ import annotations

from dataclasses import dataclass

SURE, FAIRLY, GUESS = "Sure", "Fairly sure", "A guess"
CLOSE_MIN = 3                   # minutes: a film's length on the disc and on TMDB, about the same
PAL = 24 / 25                   # a European DVD plays a film this much faster


@dataclass
class Sure:
    word: str
    why: str = ""

    @property
    def text(self) -> str:
        return f"{self.word}: {self.why}" if self.why else self.word


PICKED = Sure(SURE, "you picked it yourself")


def is_guess(text: str) -> bool:
    """Does Job.sure say the name is a guess?"""
    return (text or "").startswith(GUESS)


def same_length(minutes: int | None, seconds: int | None) -> bool:
    """Is the listed length the disc's, give or take a few minutes (or played at a European DVD's speed)?"""
    if not minutes or not seconds:
        return False
    return min(abs(minutes - seconds / 60), abs(minutes * PAL - seconds / 60)) <= CLOSE_MIN


def film(clue: str, *, named: bool, minutes: int | None = None, seconds: int | None = None, short: bool = False,
         doubted: bool = False, box: str = "") -> Sure:
    """`clue`: what named the film (filmguess), "you", "thediscdb", or "before" (saved for the disc, nobody
    knows how). `named`: False when no film was found and the disc's own name is used. `short`: the disc's
    main title is much shorter than the film."""
    from discrip import filmguess as g
    if clue == g.YOU:
        return PICKED
    if not named:
        return Sure(GUESS, "no film was found, so it is named after the disc")
    if short:
        return Sure(GUESS, "the film should be longer than what is on the disc")
    if clue == "thediscdb":
        return Sure(SURE, "TheDiscDB knows this exact disc")
    if doubted:
        return Sure(GUESS, f"it comes from {g.WHAT.get(clue, clue)}, which has been wrong before")
    if clue == g.NAME:
        if same_length(minutes, seconds):
            return Sure(SURE, "the disc's name and the film's length both fit")
        return Sure(FAIRLY, "the disc's name fits, and the length is not far off")
    if clue == g.BOX:
        return Sure(FAIRLY, f"its length fits the {box or 'box'} you're ripping")
    if clue in (g.REGION, g.LOCAL):
        return Sure(FAIRLY, f"it comes from {g.WHAT[clue]}, and the length fits")
    if clue == "before":
        return Sure(FAIRLY, "it is the name this disc got last time")
    if clue == "shorts":
        return Sure(FAIRLY, "the lengths of its short films fit")
    return Sure(GUESS, f"it comes from {g.WHAT.get(clue, 'the disc')}")


def show(session, label: str, *, db: bool, provisional: bool = False) -> Sure:
    """How sure the show's name is (not the episode numbers: those have their own review)."""
    from discrip import series
    if db:
        return Sure(SURE, "TheDiscDB knows this exact disc")
    if provisional or session.show == "Unknown Show":
        return Sure(GUESS, "nobody has said yet which show it is")
    if not session.tmdb_id:
        return Sure(GUESS, "TMDB has not confirmed a show of this name")
    if any(series.same_show(v, session.show) for v in series.show_variants(label)):
        return Sure(FAIRLY, "the disc's name fits the show")
    return Sure(FAIRLY, "it goes on with the show you're ripping; the disc's name doesn't say")
