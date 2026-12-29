"""A film ripped while TMDB couldn't be reached goes by the disc's own name. When TMDB answers again it is looked up
once more, and the film gets its right name by itself."""

from __future__ import annotations

from discrip import lookup
from discrip.logsetup import log
from discrip.naming import format_name


def answers(cfg, fetch=None) -> bool:
    """TMDB can be reached (an answer that says no counts: then it knows nothing, now or later)."""
    import urllib.error

    from discrip.series import TMDB_API, _tmdb_auth
    from discrip.thediscdb import _download
    if not cfg.tmdb.api_key:
        return True
    headers, key = _tmdb_auth(cfg.tmdb.api_key)
    try:
        q = "&".join(f"{k}={v}" for k, v in key.items())
        (fetch or _download)(f"{TMDB_API}/configuration" + (f"?{q}" if q else ""), None, headers, 8)
        return True
    except urllib.error.HTTPError as exc:
        return exc.code < 500 and exc.code not in (403, 407)
    except Exception:  # noqa: BLE001 - no internet
        return False


def look_again(cfg, queue, fetch=None) -> int:
    """The films that wait for their name. Only a film of that name and the disc's length is taken. Returns how many
    got theirs."""
    waiting = [j for j in list(queue.jobs) if j.name_later]
    if not waiting or not answers(cfg, fetch):
        return 0
    from discrip import pipeline
    done = 0
    for job in waiting:
        old, query = job.name_later["display"], job.name_later["query"]
        found = lookup.find_movie(cfg, query, job.expected_duration, fetch)
        queue.update(job, name_later={})                 # TMDB answered: asked once
        if not found or not found.year or not lookup.fits(found.minutes, job.expected_duration):
            log.info("%s: TMDB is back, but knows no film of that name and length. Wrong film? names it", job.label)
            continue
        if job.renamed or not job.label.startswith(pipeline.safe_name(old)):
            continue                                     # you named it meanwhile
        choice = {"id": found.tmdb_id, "name": found.name, "year": found.year}
        if format_name(cfg.behavior.naming, found.name, found.year) == old:
            continue
        try:
            log.info("TMDB is back: %s", pipeline.rename_film(cfg, queue, job, old, choice))
            pipeline.remember_film(cfg, job, choice)
            done += 1
        except (OSError, ValueError) as exc:
            log.warning("%s didn't get its right name: %s", job.label, exc)
    return done
