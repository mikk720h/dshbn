"""Which of your films belong in a show, where, and the links on the server."""

import json
import os
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from discrip import showlinks
from discrip.jobqueue import DONE, PENDING, EncodeQueue, Job
from discrip.showfilm import AFTER, MARK, SEASON, START, Place
from tests.helpers import make_config
from tests.test_gui import HAVE_QT


def item(name, year, tmdb=None, **more):
    return {"name": name, "year": year, "tmdb": tmdb, **more}


def show(name, year, tmdb=None, seasons=(1,), **more):
    return item(name, year, tmdb, seasons={str(s): {"1": ["DVD"]} for s in seasons}, **more)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.movies, self.tv = self.dir / "srv" / "movies", self.dir / "srv" / "tv"
        for d in (self.movies, self.tv):
            d.mkdir(parents=True)
        cfg = make_config(self.dir, series={"naming": "S{season}.E{episode} ∙ {episode_title}"})
        self.cfg = replace(cfg, behavior=replace(cfg.behavior, server_movies_folder=str(self.movies),
                                                 server_tv_folder=str(self.tv)))
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        for name in (showlinks.FILE, "server_films.json"):
            (self.cfg.state_dir / name).unlink(missing_ok=True)
            self.addCleanup((self.cfg.state_dir / name).unlink, missing_ok=True)

    def listed(self, films, shows):
        (self.cfg.state_dir / "server_films.json").write_text(json.dumps({"films": films, "shows": shows}), encoding="utf-8")

    def film(self, name, data=b"film"):
        f = self.movies / name / f"{name}.mkv"
        f.parent.mkdir()
        f.write_bytes(data)
        return f

    def episodes(self, folder, *names):
        d = self.tv / folder
        d.mkdir(exist_ok=True)
        for n in names:
            (d / n).parent.mkdir(exist_ok=True)
            (d / n).write_bytes(n.encode())
        return d

    def answer(self, film, year, its_show, place):
        showlinks.remember(self.cfg.state_dir, film, year, its_show, place)


class AlreadyAnEpisode(Base):
    """Daria's Is It Fall Yet? is a film of its own, and an episode of season 4 on some discs."""
    film = item("Daria: Is It Fall Yet?", 2000, 1, seconds=4500)

    def found(self, film, each, queue=None):
        self.listed([film], [show("Daria", 1997, 2, each=each)])
        return [(f.film, f.there, f.itself) for f in showlinks.look(self.cfg, queue)]

    def test_by_title_and_length(self):
        name = self.film["name"]
        for each, want in (({"4.14": ["Episode 14 | Is It Fall Yet？", 4480]}, []),
                           ({f"4.{n}": [f"Is It Fall Yet? ({n - 13})", 1300] for n in (14, 15, 16)}, []),       # in parts
                           ({"4.14": ["Is It Fall Yet?", 1300]}, [(name, "", False)]),                      # only the same name
                           ({**{f"4.{n}": [f"E{n}", 1300] for n in range(1, 14)}, "4.14": ["Special", 4480]}, [(name, "S4.E14", False)])):
            self.assertEqual(self.found(self.film, each), want, each)

    def test_an_episode_with_the_films_name(self):
        self.listed([item("Serenity", 2005, 1, seconds=7140)], [show("Firefly", 2002, 2, each={"1.1": ["Serenity", 5160]})])
        self.assertEqual([(f.there, f.itself) for f in showlinks.look(self.cfg)], [("", True)])

    def test_the_episodes_on_this_pc(self):
        """No length is known there: it is asked, and it says which episode."""
        root = Path(self.cfg.paths.series_dir)
        q = EncodeQueue(self.dir / "q.json")
        q.add(Job(src="a", dst=str(root / "Daria (1997)" / "S4.E14 ∙ Is It Fall Yet.mkv"), label="x", preset_file="p", preset_name="n", kind="episode", status=PENDING))
        self.assertEqual(self.found(self.film, {}, q), [(self.film["name"], "S4.E14", False)])

    def test_the_button_looks_again(self):
        """The show got the episode after DiscRip chose the place by itself. A place you chose stays."""
        name = "Teen Titans: Trouble in Tokyo"
        self.listed([item(name, 2006, seconds=4500)], [show("Teen Titans", 2003, each={"5.14": ["Trouble in Tokyo", 4490]})])
        Base.film(self, "Teen Titans - Trouble in Tokyo (2006)")
        self.episodes("Teen Titans (2003)", "S5.E14 ∙ Trouble in Tokyo.mkv")
        place = Place("Teen Titans", SEASON, 5)
        showlinks.remember(self.cfg.state_dir, name, 2006, "Teen Titans", place, 2003, itself=True)
        report = showlinks.fix(self.cfg)
        self.assertEqual(report.linked, [])
        self.assertIn("S5.E14", " ".join(report.waiting))
        showlinks.remember(self.cfg.state_dir, name, 2006, "Teen Titans", place, 2003)
        self.assertEqual(len(showlinks.fix(self.cfg).linked), 1)


class MoreEpisodes(unittest.TestCase):
    def test_more_than_tmdb_knows(self):
        film, place, tmdb = item("Daria: Is It Fall Yet?", 2000, seconds=4500), Place("Daria", SEASON, 4), {"seasons": [{"season_number": 4, "episode_count": 13}]}

        def more(count, each):
            its = {"name": "Daria", "seasons": {"4": {str(n): ["DVD"] for n in range(1, count + 1)}}, "each": each}
            return showlinks._more_than_tmdb(film, its, place, tmdb)
        self.assertEqual(more(13, {}), "")
        self.assertEqual(more(14, {}), "S4.E14")                                                 # no titles yet: it may be
        self.assertEqual(more(16, {f"4.{n}": [f"Camp {n}", 1400] for n in (14, 15, 16)}), "S4.E14")      # as long as the film
        self.assertEqual(more(14, {"4.14": ["Episode 14", 1400]}), "S4.E14")
        self.assertEqual(more(14, {"4.14": ["Lost Girls", 1400]}), "")

    def test_an_episode_on_imdb(self):
        tmdb, film = {"seasons": [{"season_number": 4, "episode_count": 13}]}, item("Daria: Is It Fall Yet?", 2000)
        its = {"name": "Daria", "seasons": {"4": {str(n): ["DVD"] for n in range(0, 15)}}}
        here = lambda f, **has: showlinks._by_imdb(f, its, tmdb, {(4, int(k[1:])): [v] for k, v in has.items()})
        self.assertEqual(here(film, e13="Dye!", e14="Is It Fall Yet?"), "S4.E14")
        self.assertEqual(here(film, e0="Is It Fall Yet?"), "S4.E0")
        self.assertEqual(here(film, e11="Is It Fall Yet?", e15="Is It Fall Yet?"), "")       # an ordinary one; one you don't have
        more = lambda has: showlinks._more_than_tmdb(film, {**its, "seasons": {"4": {str(n): [] for n in range(1, 15)}}}, Place("Daria", SEASON, 4), tmdb, 0, has)
        self.assertEqual((more({}), more({(4, 14): ["Another"]})), ("S4.E14", ""))

    def test_what_the_summary_says(self):
        its, film = show("Firefly", 2002, 2), item("Firefly: Dawn", 2030, 1)
        crew = {"cast": [{"roles": [{"character": "Malcolm Reynolds", "episode_count": 14}]}]}
        says = lambda text, *names: showlinks._says(film, its, {"tv/2/aggregate_credits": crew, "movie/1": {"overview": text}, "tv/2/season/0": {"episodes": [{"name": n} for n in names]}})
        self.assertIn("Twenty years after", says("The crew is back. Twenty years after the war, all is new."))
        self.assertIn("Malcolm", says("A young Captain Malcolm meets his crew."))
        for text in ("The crew is back.", "They find a young girl named Pansy.", "They meet Wheelo, who died fifty years before.", "20 years after his escape, the pirate Shiki is back."):
            self.assertEqual(says(text), "")
        self.assertIn("specials", says("The crew is back.", "Firefly: Dawn"))


class NewActors(Base):
    def test_the_same_makers(self):
        cfg = replace(self.cfg, tmdb=replace(self.cfg.tmdb, api_key="k"))
        cast = lambda *ids: [{"id": i, "character": who, "roles": [{"character": who, "episode_count": 9}]} for i, who in zip(ids, ("Gus", "Shawn"))]
        asked = {"tv/1/aggregate_credits": {"cast": cast(1, 2), "crew": [{"id": 9, "jobs": [{"job": "Writer"}]}]}}
        self.listed([item("Psych: The Movie", 2007, 5)], [show("Psych", 2006, 1)])
        with mock.patch.object(showlinks, "_tmdb", lambda k, path, f, **p: asked.get(path, {})):
            for crew, want in (([{"id": 9, "job": "Director"}], [True]), ([{"id": 9, "job": "Characters"}], [False]), ([{"id": 8, "job": "Writer"}], [False])):
                asked["movie/5/credits"] = {"cast": cast(3, 4), "crew": crew}
                found = showlinks.look(cfg)
                self.assertEqual([f.story for f in found], want, crew)
                self.assertFalse(found[0].itself)
                self.assertEqual("Other actors" in found[0].says, want[0])
                self.assertEqual(found[0].why, "" if want[0] else "other actors")
            asked["movie/5/keywords"] = {"keywords": [{"name": "based on tv series"}]}                     # quite other people made it
            self.assertIn("made from a TV show", showlinks.look(cfg)[0].says)
            asked["movie/5/keywords"]["keywords"].append({"name": "reboot"})
            self.assertIs(showlinks.look(cfg)[0].story, False)


class NotItsTime(Base):
    def test_the_grown_up_aang(self):
        its = show("Avatar: The Last Airbender", 2005)
        self.listed([item("Avatar Aang: The Last Airbender", 2026)], [its])
        self.assertEqual([(f.story, f.itself) for f in showlinks.look(self.cfg)], [(False, False)])
        self.listed([], [its])
        self.assertEqual(showlinks.look(self.cfg, missing=True), [])


class Pairs(unittest.TestCase):
    def test_another_shows_film(self):
        """Dragon Ball Super's films aren't Dragon Ball's, also when you don't have Super."""
        films, shows = [item("Dragon Ball Super: Broly", 2018), item("Dragon Ball Super: Super Hero", 2022)], [show("Dragon Ball", 1986), show("Dragon Ball Z", 1989)]
        self.assertEqual(self.names(films, shows), [])
        self.assertEqual(len(self.names(films, [*shows, show("Dragon Ball Super", 2015)])), 2)

    def test_known_under_another_name(self):
        self.assertEqual(self.names([item("The Gold of Valhalla", 2007, 25173)], [show("Jul i Valhal", 2005)]),
                         [("The Gold of Valhalla", "Jul i Valhal")])

    def names(self, films, shows):
        return [(f["name"], s["name"]) for f, s in showlinks.pairs(films, shows)]

    def test_by_name(self):
        shows = [show("Batman", 1966), show("Batman Beyond", 1999), show("24", 2001), show("Teen Titans", 2003),
                 show("Battlestar Galactica", 1978), show("Battlestar Galactica", 2003), show("The X-Files", 1993),
                 show("The Inbetweeners", 2008)]
        for film, its in ((item("Batman Beyond: Return of the Joker", 2000), ["Batman Beyond"]),
                          # only a beginning: look() wants two of the actors too
                          (item("Batman Begins", 2005), ["Batman"]), (item("24 Hour Party People", 2002), ["24"]),
                          (item("24: Redemption", 2008), ["24"]), (item("24 12 - The Loner", 2008), ["24"]), (item("Teen Titans: Trouble in Tokyo", 2006), ["Teen Titans"]),
                          (item("X-Files", 1998), ["The X-Files"]), (item("The Inbetweeners Movie", 2011), ["The Inbetweeners"]),
                          (item("Teen Titans Before", 1990), [])):
            self.assertEqual(self.names([film], shows), [(film["name"], s) for s in its])
        got = showlinks.pairs([item("Battlestar Galactica: Razor", 2007)], shows)
        self.assertEqual([s["year"] for _, s in got], [2003])

    def test_the_name_comes_before_the_actors(self):
        self.assertEqual(self.names([item("Spider-Man: Into the Spider-Verse", 2018), item("Spider-Man: Later", 2027)],
                                    [show("Spider-Noir", 2018)]), [])        # Nicolas Cage is in both, as Spider-Noir

    def test_known_ones_the_name_doesnt_tell(self):
        shows = [show("Firefly", 2002), show("Batman: The Animated Series", 1992), show("Star Trek", 1966),
                 show("Star Trek: The Next Generation", 1987), show("Columbo", 1968), show("Jesus & Josefine", 2003),
                 show("Avatar: The Last Airbender", 2005)]
        films = [item("Serenity", 2005), item("Serenity", 2019), item("Batman: Mask of the Phantasm", 1993),
                 item("Star Trek II: The Wrath of Khan", 1982), item("Star Trek: First Contact", 1996),
                 item("Prescription: Murder", 1968), item("Oskar og Josefine - Heksen fra nutiden", 2005),
                 item("Avatar Aang: The Last Airbender", 2026)]
        self.assertEqual([s for _, s in self.names(films, shows)], ["Firefly", "Batman: The Animated Series", "Star Trek",
                                                                    "Star Trek: The Next Generation", "Columbo", "Jesus & Josefine",
                                                                    "Avatar: The Last Airbender"])

    def test_not_one_that_is_in_the_show_already_nor_a_chronological_show(self):
        film = item("Teen Titans: Trouble in Tokyo", 2006, seconds=4500)
        self.assertEqual(self.names([film], [show("Teen Titans", 2003, long=[4501])]), [])
        self.assertEqual(self.names([item("Star Wars: The Clone Wars", 2008)],
                                    [show("star wars the clone wars - chronological order", 2008)]), [])


class Places(Base):
    def test_by_the_day_it_came_out(self):
        answers = {"tv/1": {"seasons": [{"season_number": 1, "air_date": "2000-01-01"}, {"season_number": 2, "air_date": "2001-01-01"}]},
                   "tv/1/season/1": {"episodes": [{"episode_number": n, "air_date": f"2000-0{n}-01"} for n in (1, 2, 3)]}}
        cfg = replace(self.cfg, tmdb=replace(self.cfg.tmdb, api_key="k"))

        def place(day, seasons=(1, 2)):
            with mock.patch.object(showlinks, "_tmdb", lambda k, path, f: {"release_date": day} if path == "movie/9" else answers.get(path, {})):
                return showlinks.supposed(cfg, item("F", 2000, 9), show("S", 2000, 1, seasons))[:2]
        self.assertEqual(place("1999-06-01"), (Place("S", START, 1), True))
        self.assertEqual(place("2000-02-15"), (Place("S", AFTER, 1, 2), True))
        self.assertEqual(place("2000-08-01"), (Place("S", SEASON, 1), True))
        self.assertEqual(place("2000-08-01", (4, 5)), (Place("S", SEASON, 5), False))     # your own season numbers
        self.assertEqual(place("2011-01-01")[1], False)                                   # ten years later
        self.assertEqual(place(""), (Place("S", SEASON, 2), False))
        answers["tv/1"]["seasons"][1]["air_date"] = None                                  # only its episodes have days
        self.assertEqual(place("2002-01-01"), (Place("S", SEASON, 2), False))
        answers["tv/1/season/2"] = {"episodes": [{"episode_number": 1, "air_date": "2001-01-01"}]}
        self.assertEqual(place("2002-01-01"), (Place("S", SEASON, 2), True))

    def test_looking_and_what_was_answered(self):
        self.listed([item("Serenity", 2005), item("Teen Titans: Trouble in Tokyo", 2006)],
                    [show("Firefly", 2002), show("Teen Titans", 2003, seasons=(1, 5))])
        found = showlinks.look(self.cfg)
        self.assertEqual([(f.film, f.place.text(), f.answered) for f in found], [
            ("Serenity", "at the end of Firefly season 1", False),
            ("Teen Titans: Trouble in Tokyo", "at the end of Teen Titans season 5", False)])
        self.answer("Serenity", 2005, "Firefly", None)
        self.answer("Own Choice", 1999, "Firefly", Place("Firefly", AFTER, 1, 3))
        found = {f.film: f for f in showlinks.look(self.cfg)}
        self.assertEqual((found["Serenity"].answered, found["Serenity"].answer), (True, None))
        self.assertEqual(found["Own Choice"].answer.episode, 3)
        self.assertEqual([f.film for f in showlinks.look(self.cfg, show="Firefly (2002) [tmdbid-1437]")], ["Serenity"])
        self.assertEqual([f.show for f in showlinks.look(self.cfg, film="Serenity (2005)")], ["Firefly"])


class NoQuestion(Base):
    def test_only_the_middle_of_a_season_and_what_isnt_sure_is_asked(self):
        cfg = replace(self.cfg, tmdb=replace(self.cfg.tmdb, api_key="k"))
        regular = [{"id": 1, "roles": [{"character": "Lee Adama", "episode_count": 70}]},
                   {"id": 8, "roles": [{"character": "Guard", "episode_count": 1}]}]

        def look(day, actors):
            self.listed([item("Battlestar Galactica: Something", 2007, 9)], [show("Battlestar Galactica", 2003, 1, (3, 4))])
            answers = {"tv/1": {"seasons": [{"season_number": 3, "air_date": "2006-10-06"}, {"season_number": 4, "air_date": "2008-04-04"}]},
                       "tv/1/season/3": {"episodes": [{"episode_number": 1, "air_date": "2006-10-06"}, {"episode_number": 2, "air_date": "2007-03-25"}]},
                       "movie/9": {"release_date": day}, "tv/1/aggregate_credits": {"cast": regular},
                       "movie/9/credits": {"cast": [{"id": n, "character": c} for n, c in actors]}}
            with mock.patch.object(showlinks, "_tmdb", lambda k, path, f, **p: answers.get(path, {})):
                found, = showlinks.look(cfg)
            return found.place.text(), found.itself, found.story
        end = "at the end of Battlestar Galactica season 3"
        self.assertEqual(look("2007-11-24", [(1, "Lee Adama (voice)"), (5, "X")]), (end, False, True))     # the same people, but is it the story? Asked
        self.assertEqual(look("2007-11-24", [(1, "Batman"), (8, "Guard"), (5, "Lee Adama")]), (end, False, False))
        self.assertEqual(look("2007-11-24", []), (end, False, None))
        self.assertEqual(look("2007-01-01", [(1, "Lee Adama")]), ("after Battlestar Galactica S3.E1", False, True))

    def test_the_same_role_written_in_another_way(self):
        same = lambda a, b: showlinks._plays_same(showlinks._roles(a), showlinks._roles(b))
        for a, b, how in (("James T. Kirk", "Admiral James T. Kirk", "same"), ("Mal Reynolds", "Malcolm 'Mal' Reynolds", "like"),
                          ("Spock", "Captain Spock", "same"), ("Data", "Lt. Commander Data (voice)", "same"),
                          ("Spock", "Spock Prime", "like"), ("Spock", "Spock (archive footage)", ""), ("Himself", "Self - Host", ""),
                          ("Captain", "Doctor", ""), ("", "", ""), ("Batman / Bruce Wayne", "Bruce Wayne", "same")):
            self.assertEqual(same(a, b), how, (a, b))

    def test_a_known_one(self):
        self.assertEqual(showlinks._known(item("Doctor Who - The Movie", 1996), show("Doctor Who", 1963)), (SEASON, 26))
        self.listed([item("Serenity", 2005)], [show("Firefly", 2002)])
        self.assertTrue(showlinks.look(self.cfg)[0].itself)


class NotHad(Base):
    def test_not_one_that_is_an_episode(self):
        got = {"movie/5": {"release_date": "2001-02-03"}, "tv/1/season/2": {"episodes": [{"air_date": "2001-02-03"}]}}
        got["tv/1/season/2"]["episodes"].append({"name": "The Loner", "air_date": "2001-09-01"})
        got["movie/6"] = {"release_date": "2002-01-01"}
        about = {}
        known = lambda name, n: showlinks._an_episode(self.cfg, item(name, 2001, n), {"name": "Beck", "tmdb": 1}, None, {**got, "tv/1": about})
        self.assertEqual([known("Beck", 5), known("Beck", 6), known("Beck 12 - The Loner", 6)], [True, False, True])
        got["movie/6"]["release_date"] = "2010-01-01"                 # years later: only the same name
        self.assertFalse(known("Beck 12 - The Loner", 6))
        got["tv/1/season/2"]["episodes"][0]["runtime"] = 24           # One Piece's weekly episode, the day a film came out
        got["tv/1/season/2"]["episodes"].append({"name": "Scorpion (1)", "air_date": "1997-05-21"})
        video = item("Voyager - Scorpion", 2010, 6, few=True)         # its episodes on a tape of their own, years later
        self.assertTrue(showlinks._an_episode(self.cfg, video, {"name": "Voyager", "tmdb": 1}, None, {**got, "tv/1": {}}))
        special = {**got, "tv/1": about, "tv/1/season/0": {"episodes": [{"name": "Film Z", "air_date": "2009-12-12"}]}, "movie/9": {"release_date": "2009-12-12"}}
        self.assertFalse(showlinks._an_episode(self.cfg, item("Film Z", 2009, 9), {"name": "Beck", "tmdb": 1}, None, special))
        self.assertTrue(known("The Broken Ear", 5))                    # Tintin's episodes are short too
        about |= {"original_language": "ja", "genres": [{"id": 16}]}
        self.assertFalse(known("Chopper's Kingdom", 5))

    def test_not_a_film(self):
        its = show("RWBY", 2012, 1)
        for name, about, want in (("RWBY: Volume 1", {}, True), ("RWBY: Party", {"runtime": 7}, True), ("RWBY: Film", {"runtime": 80}, False),
                                  ("RWBY: Look Back", {"runtime": 60, "genres": [{"id": 99}]}, True)):
            self.assertEqual(showlinks._not_a_film(item(name, 2013), its, about), want, name)
        self.assertFalse(showlinks._known(item("Sex and the City: Fergie in the Studio", 2008), show("Sex and the City", 1998)))

    def test_a_new_film_has_few_votes(self):
        """Two of the show's actors in their own roles tell it from a fan film. More than one page is read."""
        cfg = replace(self.cfg, tmdb=replace(self.cfg.tmdb, api_key="k"))
        self.listed([], [show("The Apothecary Diaries", 2023, 7)])
        hit = lambda i, title: {"id": i, "title": title, "release_date": "2024-12-11", "vote_count": 5}
        cast = [{"id": n, "character": f"Role {n}", "roles": [{"character": f"Role {n}", "episode_count": 9}]} for n in (1, 2)]

        def asked(key, path, fetch, **params):
            if path == "search/movie":
                return {"total_pages": 2, "results": [hit(1, "The Apothecary Diaries: Fan")] if "page" not in params else [hit(2, "The Apothecary Diaries: Film")]}
            return {"tv/7/aggregate_credits": {"cast": cast}, "movie/1/credits": {"cast": cast[:1]}, "movie/2/credits": {"cast": cast}}.get(path, {})
        with mock.patch.object(showlinks, "_tmdb", asked):
            self.assertEqual([f.film for f in showlinks.look(cfg, missing=True)], ["The Apothecary Diaries: Film"])

    def test_films_you_dont_have(self):
        cfg = replace(self.cfg, tmdb=replace(self.cfg.tmdb, api_key="k"))
        hit = lambda i, title, day, votes=100, **m: {"id": i, "title": title, "release_date": day, "vote_count": votes, **m}
        hits = [hit(1, "Teen Titans: Trouble in Tokyo", "2006-09-15"), hit(2, "Teen Titans Go! To the Movies", "2018-07-27"),
                hit(3, "Teen Titans: A Fan Film", "2010-01-01", 2), hit(4, "Something Else", "2010-01-01"), hit(5, "Teen Titans: X", ""), hit(6, "Teen Titans: With Others", "2012-01-01")]
        self.listed([item("Teen Titans Go! To the Movies", 2018, 2)], [show("Teen Titans", 2003, 7), show("Firefly", 2002)])

        def asked(key, path, fetch, **params):
            robin = {"id": 5, "character": "Robin (voice)", "roles": [{"character": "Robin", "episode_count": 65}]}
            other = {"id": 6, "character": "Robin"}
            return {"results": hits} if params.get("query") == "Teen Titans" else {
                "tv/7/aggregate_credits": {"cast": [robin]}, "movie/1/credits": {"cast": [robin]},
                "movie/6/credits": {"cast": [other]}}.get(path, {})
        with mock.patch.object(showlinks, "_tmdb", asked):
            found = showlinks.look(cfg, missing=True)
            self.assertEqual([(f.film, f.missing) for f in found], [
                ("Serenity", True), ("Teen Titans: Trouble in Tokyo", True), ("Teen Titans Go! To the Movies", False)])
            self.assertEqual([f.film for f in showlinks.look(cfg, show="Firefly", missing=True)], ["Serenity"])
            self.assertEqual([f.film for f in showlinks.look(cfg)], ["Teen Titans Go! To the Movies"])
        self.answer("Serenity", 2005, "Firefly", Place("Firefly", SEASON, 1))          # ... and then it comes
        self.episodes("Firefly", "S1.E1 ∙ A.mkv")
        self.film("Serenity (2005) [tmdbid-16320]")
        self.assertEqual(len(showlinks.fix(cfg).linked), 1)


    def test_found_by_who_is_in_it(self):
        cfg = replace(self.cfg, tmdb=replace(self.cfg.tmdb, api_key="k"))
        names = {1: "Mal", 2: "Zoe", 3: "Wash", 4: "Kaylee"}
        crew = [{"id": n, "total_episode_count": 14, "roles": [{"character": c, "episode_count": 14}]} for n, c in names.items()]

        def film(i, title, n, who=None, votes=900):
            return {"id": i, "title": title, "release_date": "2005-09-30", "vote_count": votes, "character": who or names[n]}
        asked = {"tv/3/aggregate_credits": {"cast": crew}}
        for n in names:
            asked[f"person/{n}/movie_credits"] = {"cast": [film(1, "Another Name", n), film(3, "Same Actors", n, "X"),
                                                           film(4, "Fan Film", n, votes=1)]
                                                  + ([film(2, "One Star", n)] if n == 1 else [])}
        self.listed([item("Own Name For It", 2005, 1)], [show("Ship Show", 2002, 3)])
        with mock.patch.object(showlinks, "_tmdb", lambda k, path, f, **p: asked.get(path, {})):
            self.assertEqual([(f.film, f.missing, f.story, f.itself) for f in showlinks.look(cfg, missing=True)],
                             [("Own Name For It", False, True, False)])                   # always a question
            asked["tv/4/aggregate_credits"] = {"cast": crew[:1]}          # its name and an actor tell of the other show
            asked["movie/1/credits"] = {"cast": [{"id": 1, "character": "Mal"}]}
            self.listed([item("Ship Show Too: Own", 2005, 1)], [show("Ship Show", 2002, 3), show("Ship Show Too", 2002, 4)])
            self.assertEqual([f.show for f in showlinks.look(cfg, missing=True)], ["Ship Show Too"])
            self.listed([], [show("Ship Show", 2002, 3)])
            self.assertEqual([(f.film, f.missing) for f in showlinks.look(cfg, missing=True)], [("Another Name", True)])

    def test_a_show_of_one_word_needs_two_actors(self):
        cfg = replace(self.cfg, tmdb=replace(self.cfg.tmdb, api_key="k"))
        me = lambda *ids, who="Role": {"cast": [{"id": n, "character": f"{who} {n}", "roles": [{"character": f"{who} {n}", "episode_count": 9}]} for n in ids]}
        asked = {"tv/1/aggregate_credits": me(1, 2, 3), "movie/1/credits": me(1, 2), "movie/2/credits": me(1, 8)}
        self.listed([item("Psych 2: Gus", 2006, 1), item("Psych in Translation", 2003, 2), item("Psych Unknown", 2004)],
                    [show("Psych", 2000, 1)])
        with mock.patch.object(showlinks, "_tmdb", lambda k, path, f, **p: asked.get(path, {})):
            self.assertEqual([(f.film, f.story, f.certain) for f in showlinks.look(cfg)],
                             [("Psych 2: Gus", True, False)])
            asked["tv/1/aggregate_credits"] = asked["movie/1/credits"] = me(1, 2, 3, who="Self")      # Jackass: nobody plays a role
            self.assertEqual(showlinks.look(cfg), [])

    def test_a_story_of_its_own_isnt_asked_about(self):
        cfg = replace(self.cfg, tmdb=replace(self.cfg.tmdb, api_key="k"))
        role = {"cast": [{"id": 1, "character": "Luffy", "roles": [{"character": "Luffy", "episode_count": 99}]}]}
        asked = {"tv/1/aggregate_credits": role, "tv/1": {"last_air_date": "2006-01-01"}}
        asked |= {f"movie/{n}/credits": role for n in range(1, 9)}

        def stories(*films):
            self.listed(list(films), [show("One Piece", 1999, 1)])
            with mock.patch.object(showlinks, "_tmdb", lambda k, path, f, **p: asked.get(path, {})):
                return [f.story for f in showlinks.look(cfg)]
        some = [item(f"One Piece: Film {n}", 2001 + n, n) for n in range(1, 5)]
        self.assertEqual(stories(*some[:3]), [True] * 3)
        self.assertEqual(stories(*some), [False] * 4)                                    # many: none is needed for the show
        self.assertEqual(stories(item("One Piece: Late", 2012, 5)), [False])             # Justice League: Doom
        asked["tv/1"] |= {"original_language": "ja", "genres": [{"id": 16}]}
        asked |= {f"movie/{n}": {"genres": [{"id": 16 if n != 2 else 28}]} for n in range(1, 9)}
        self.assertEqual(stories(*some, item("One Piece: Late", 2012, 5)), [True, True, True, True, False])      # 2 has real people

    def test_a_new_film_finds_its_show_by_its_actors(self):
        cfg = replace(self.cfg, tmdb=replace(self.cfg.tmdb, api_key="k"))
        plays = lambda n, **m: {"id": 3, "character": f"Role {n}", **m}
        asked = {"movie/1/credits": {"cast": [{"id": n, "character": f"Role {n}"} for n in (1, 2, 3)]}}
        for n in (1, 2, 3):
            asked[f"person/{n}/tv_credits"] = {"cast": [plays(n, episode_count=14)]}
        self.listed([item("Another Name", 2005, 1)], [show("Ship Show", 2002, 3)])
        with mock.patch.object(showlinks, "_tmdb", lambda k, path, f, **p: asked.get(path, {})):
            self.assertEqual([(f.show, f.story) for f in showlinks.look(cfg, film="Another Name (2005)")], [("Ship Show", True)])
            asked["person/3/tv_credits"] = {"cast": [plays(3, episode_count=1)]}
            self.assertEqual(showlinks.look(cfg, film="Another Name (2005)"), [])

    def test_one_you_have_under_another_spelling(self):
        films = [item("Star Trek II: The Wrath of Khan", 1982), item("Oskar & Josefine", 2005)]
        new = showlinks.not_had(self.cfg, [show("Star Trek", 1966), show("Jesus & Josefine", 2003)], films)
        self.assertEqual(len(new), 5)
        self.assertEqual(len(showlinks.not_had(self.cfg, [show("Doctor Who", 1963)], [])), 1)
        self.assertEqual(showlinks.not_had(self.cfg, [show("Doctor Who", 1963)], [item("Doctor Who - The Movie", 1996)]), [])
        self.assertNotIn(1982, [f["year"] for f in new])


class Links(Base):
    def test_a_link_is_made_and_moved_and_taken_out(self):
        film = self.film("Serenity (2005) [tmdbid-16320]")
        film.with_name(f"{film.stem}.da.srt").write_text("hej")
        folder = self.episodes("Firefly (2002) [tmdbid-1437]", "S1.E1 ∙ Serenity.mkv", "S0.E101 ∙ Other.mkv")
        self.answer("Serenity", 2005, "Firefly", Place("Firefly", SEASON, 1))
        r = showlinks.fix(self.cfg)
        self.assertEqual((len(r.linked), r.failed, r.waiting), (1, [], []))
        new = folder / "S0.E102 ∙ Serenity.mkv"
        self.assertTrue(os.path.samefile(film, new))
        self.assertTrue((folder / "S0.E102 ∙ Serenity.da.srt").is_file())
        self.assertIn("<airsafter_season>1<", new.with_suffix(".nfo").read_text("utf-8"))
        r = showlinks.fix(self.cfg)
        self.assertEqual((r.linked, len(r.there)), ([], 1))
        self.answer("Serenity", 2005, "Firefly", Place("Firefly", AFTER, 1, 3))
        self.assertEqual(len(showlinks.fix(self.cfg).moved), 1)
        self.assertIn("<airsbefore_episode>4<", new.with_suffix(".nfo").read_text("utf-8"))
        self.answer("Serenity", 2005, "Firefly", None)
        self.assertEqual(len(showlinks.fix(self.cfg).out), 1)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["S0.E101 ∙ Other.mkv", "S1.E1 ∙ Serenity.mkv"])
        self.assertEqual(film.read_bytes(), b"film")

    def test_the_oldest_film_gets_the_first_number(self):
        """Whatever order you answered in: Jellyfin plays those last in a season by their numbers."""
        folder = self.episodes("Show", "S1.E1 ∙ A.mkv")
        for n, year in (("Late", 2009), ("Early", 2001), ("Middle", 2005)):
            self.film(f"{n} ({year})", n.encode())
            self.answer(n, year, "Show", Place("Show", SEASON, 1))
        self.assertEqual(len(showlinks.fix(self.cfg).linked), 3)
        self.assertEqual(sorted(p.name for p in folder.glob("S0*.mkv")),
                         ["S0.E101 ∙ Early.mkv", "S0.E102 ∙ Middle.mkv", "S0.E103 ∙ Late.mkv"])

    def test_found_by_its_number_whatever_the_folder_is_called(self):
        self.film("Doctor Who - The Movie (1996) [tmdbid-12691]")
        self.episodes("Doctor Who (1963) [tmdbid-121]", "S1.E1 ∙ A.mkv")
        showlinks.remember(self.cfg.state_dir, "Doctor Who", 1996, "Dr Who", Place("Dr Who", SEASON, 26), tmdb=12691, show_tmdb=121)
        self.assertEqual(len(showlinks.fix(self.cfg).linked), 1)

    def test_it_waits_until_both_are_there(self):
        self.answer("Serenity", 2005, "Firefly", Place("Firefly", SEASON, 1))
        self.assertIn("the movie and Firefly", showlinks.fix(self.cfg).waiting[0])
        self.film("Serenity (2005)")
        self.assertNotIn("the movie", showlinks.fix(self.cfg).waiting[0])
        self.episodes("Firefly", "Season 01/S1.E1 ∙ A.mkv")
        self.assertEqual(len(showlinks.fix(self.cfg).linked), 1)
        self.assertTrue((self.tv / "Firefly" / "Season 00" / "S0.E101 ∙ Serenity.mkv").is_file())

    def test_never_a_copy(self):
        self.film("Serenity (2005)")
        folder = self.episodes("Firefly", "S1.E1 ∙ A.mkv")
        self.answer("Serenity", 2005, "Firefly", Place("Firefly", SEASON, 1))
        with mock.patch.object(showlinks.os, "link", side_effect=OSError("no links here")):
            r = showlinks.fix(self.cfg)
        self.assertEqual((len(r.failed), r.linked), (1, []))
        self.assertEqual([p.name for p in folder.iterdir()], ["S1.E1 ∙ A.mkv"])

    def test_a_chronological_show_is_never_touched(self):
        name = "star wars the clone wars - chronological order"
        film = self.film("Star Wars - The Clone Wars (2008)", b"x" * 100)
        folder = self.episodes(name)
        (folder / "S1.E3 ∙ The Clone Wars.mkv").write_bytes(film.read_bytes())
        self.answer("Star Wars - The Clone Wars", 2008, name, Place(name, SEASON, 1))
        with mock.patch.object(showlinks, "BIG", 1):
            r = showlinks.fix(self.cfg)
        self.assertEqual((r.linked, r.freed), ([], []))
        self.assertFalse(os.path.samefile(film, folder / "S1.E3 ∙ The Clone Wars.mkv"))
        self.assertEqual(len(list(folder.iterdir())), 1)

    def test_only_the_same_bytes_become_a_link(self):
        film = self.film("Teen Titans - Trouble in Tokyo (2006)", b"x" * 100)
        folder = self.episodes("Teen Titans")
        same, other = folder / "S5.E14 ∙ Trouble in Tokyo.mkv", folder / "S5.E13 ∙ Just As Big.mkv"
        same.write_bytes(b"x" * 100)
        other.write_bytes(b"x" * 99 + b"y")
        with mock.patch.object(showlinks, "BIG", 1):
            r = showlinks.fix(self.cfg)
            self.assertEqual((len(r.freed), r.size, r.failed), (1, 100, []))
            self.assertEqual(showlinks.fix(self.cfg).freed, [])
        self.assertTrue(os.path.samefile(film, same))
        self.assertEqual(other.read_bytes(), b"x" * 99 + b"y")
        self.assertEqual(len(list(folder.iterdir())), 2)

    def test_two_that_fit_and_no_folder(self):
        self.film("Serenity (2005)")
        self.episodes("Firefly (2002)")
        self.episodes("Firefly [tmdbid-1]")
        self.answer("Serenity", 2005, "Firefly", Place("Firefly", SEASON, 1))
        self.assertEqual(len(showlinks.fix(self.cfg).waiting), 1)
        with self.assertRaises(showlinks.Problem):
            showlinks.fix(replace(self.cfg, behavior=replace(self.cfg.behavior, server_tv_folder="")))
        with self.assertRaises(showlinks.Problem):
            showlinks.fix(replace(self.cfg, behavior=replace(self.cfg.behavior, server_tv_folder=str(self.dir / "off"))))


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class WindowTests(Base):
    def setUp(self):
        super().setUp()
        from PySide6.QtWidgets import QApplication
        self.app = QApplication.instance() or QApplication([])
        self.before = self.app.topLevelWidgets()
        self.addCleanup(self.no_windows_left)
        self.queue = EncodeQueue(self.dir / "queue.json")
        self.listed([item("Serenity", 2005)], [show("Firefly", 2002)])

    def no_windows_left(self):
        """Python could crash on Windows when it ended with windows still there."""
        from PySide6.QtCore import QEvent
        for w in [w for w in self.app.topLevelWidgets() if w not in self.before]:
            w.close()
            w.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.app.processEvents()

    def wait(self, until):
        import time
        end = time.monotonic() + 10
        while not until() and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertTrue(until())

    def test_choosing_and_the_button(self):
        from discrip.gui import showfilms
        d = showfilms.ShowFilmsDialog(self.cfg, self.queue)
        self.wait(lambda: d._thread is None)
        box = d.boxes[0]
        self.assertEqual([box.itemText(i) for i in range(box.count())],
                         ["Choose… (suggestion: last in season 1)", "Last in season 1 (where it's supposed to be)", "Another place…", "Not in the show"])
        self.assertEqual((box.currentIndex(), showlinks.load(self.cfg.state_dir)), (0, []))      # nothing is chosen for you
        box.setCurrentIndex(1)
        d._picked(0)
        self.assertEqual(showlinks.load(self.cfg.state_dir)[0]["place"]["season"], 1)
        self.film("Serenity (2005)")
        self.episodes("Firefly", "S1.E1 ∙ A.mkv")
        seen = []

        def press(tick, answer):
            def ex(s):
                seen.extend(s.rows.item(i).text() for i in range(s.rows.count()))
                for i in range(s.rows.count()):
                    s.rows.item(i).setCheckState(tick)
                return answer
            with mock.patch.object(showfilms.QMessageBox, "information") as told, \
                    mock.patch.object(showfilms.QDialog, "exec", ex):
                d.link()
                if answer:
                    self.wait(lambda: told.called)
                return told.call_args[0][2] if told.called else None
        from PySide6.QtCore import Qt
        folder = self.tv / "Firefly"
        self.assertIsNone(press(Qt.Checked, 0))                                  # Cancel
        self.assertEqual(press(Qt.Unchecked, 1), "There was nothing to do.")     # unticked
        self.assertEqual(len(list(folder.iterdir())), 1)
        self.assertIn("Linked:", press(Qt.Checked, 1))
        self.assertEqual(len(list(folder.iterdir())), 3)
        self.assertEqual(seen, ["Serenity (2005), at the end of Firefly season 1"] * 3)
        self.assertEqual(showlinks.to_do(self.cfg.state_dir), [])
        d.close()

    def test_the_middle_of_a_season_is_asked(self):
        from types import SimpleNamespace
        from discrip.gui import showfilms
        asked = []
        win = showfilms.ShowFilms()
        win.cfg, win.queue, win._quitting, win._ask_show_films = self.cfg, SimpleNamespace(jobs=[], save=lambda: None), False, asked.extend
        job = Job(src="a", dst=str(self.cfg.paths.series_dir / "Firefly" / "S1.E1 ∙ A.mkv"), preset_file="p", preset_name="n",
                  kind="episode", status=PENDING)
        win._check_show_films([job])
        job.status = DONE
        middle = showlinks.Found("F", 2002, "Firefly", 2002, Place("Firefly", AFTER, 1, 1), True)
        with mock.patch.object(showlinks, "look", return_value=[middle]):
            win._check_show_films([job])
            self.wait(lambda: win._films_look is None)
        self.assertEqual((asked, showlinks.load(self.cfg.state_dir)), ([middle], []))
        self.assertFalse(job.looked)                        # not answered: asked again when DiscRip opens

    def test_left_out_is_told(self):
        from types import SimpleNamespace
        from discrip.gui import showfilms
        asked, told = [], []
        win = showfilms.ShowFilms()
        win.cfg, win.queue, win._quitting, win._ask_show_films = self.cfg, SimpleNamespace(jobs=[], save=lambda: None), False, asked.extend
        win.notify = lambda *text: told.append(text[1])
        out = showlinks.Found("Psych: X", 2007, "Psych", 2006, Place("Psych", SEASON, 1), True, story=False, why="other actors")
        one = showlinks.Found("Psych: Y", 2008, "Psych", 2006, Place("Psych", SEASON, 1), True, story=True)
        for n, found in enumerate(([out], [out], [out, one])):
            job = Job(src="a", dst=str(self.dir / f"{n}.mkv"), label=f"{n} (2007)", preset_file="p", preset_name="n", kind="movie", status=DONE)
            with mock.patch.object(showlinks, "look", return_value=found):
                win._check_show_films([job])
                self.wait(lambda: win._films_look is None)
        self.assertEqual((len(told), asked), (1, [one]))
        self.assertIn("isn't put in Psych: other actors", told[0])
        d = showfilms.AskFilms(self.cfg, self.queue, [one, out])
        self.assertEqual((d.box.currentData(), d.hint.text()), (one.place, "Suggestion: Last in season 1."))
        d.put_btn.click()
        self.assertEqual(d.box.currentData(), showfilms.NOT)
        self.assertIn("other actors", d.hint.text())
        self.assertFalse(d.put_btn.isEnabled())
        d.close()
        self.assertEqual([a["film"] for a in showlinks.load(self.cfg.state_dir)], ["Psych: Y"])      # the other needs no answer

    def test_the_wheel_answers_nothing(self):
        from PySide6.QtCore import QPoint, QPointF, Qt
        from PySide6.QtGui import QWheelEvent
        from discrip.gui import showfilms
        d = showfilms.ShowFilmsDialog(self.cfg, self.queue)
        self.wait(lambda: d._thread is None)
        for box in (d.boxes[0], showfilms.AskFilms(self.cfg, self.queue, d.found).box):
            was = box.currentIndex()
            self.app.sendEvent(box, QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(), QPoint(0, -120), Qt.NoButton, Qt.NoModifier,
                                                Qt.ScrollPhase.NoScrollPhase, False))
            self.assertEqual(box.currentIndex(), was)
        self.assertEqual(showlinks.load(self.cfg.state_dir), [])

    def test_an_answered_movie_leaves_the_list(self):
        from discrip.gui import showfilms
        showlinks.remember(self.cfg.state_dir, "Serenity", 2005, "Firefly", None)             # remembered, and out of sight
        d = showfilms.ShowFilmsDialog(self.cfg, self.queue)
        self.wait(lambda: d._thread is None)
        self.assertTrue(d.table.isRowHidden(0))
        self.assertEqual((d.answered_box.text(), d.said.text()), ("Show the 1 movie I've answered", "0 movies left to answer. You have answered 1."))
        d.answered_box.setChecked(True)
        self.assertEqual((d.table.isRowHidden(0), d.boxes[0].currentData()), (False, showfilms.NOT))
        d.answered_box.setChecked(False)
        d.found[0].story = False
        d.own_box.setChecked(True)                                                            # nor among the left-out ones
        self.assertTrue(d.table.isRowHidden(0))

    def test_one_by_one_from_the_list(self):
        from discrip.gui import showfilms
        d = showfilms.ShowFilmsDialog(self.cfg, self.queue)
        self.wait(lambda: d._thread is None)
        self.assertTrue(d.ask_btn.isEnabled())

        def answer(s):
            s.back_btn.isEnabled() or s.put_btn.click()
        with mock.patch.object(showfilms.AskFilms, "exec", answer):
            d.ask()
        self.assertEqual((d.boxes[0].currentIndex(), d.ask_btn.isEnabled()), (1, False))
        ask = showfilms.AskFilms(self.cfg, self.queue, [d.found[0]])
        elsewhere = Place("Firefly", AFTER, 1, 9)
        with mock.patch.object(showfilms, "_other_place", side_effect=[None, elsewhere]):
            for want in (d.found[0].place, elsewhere):                            # Cancel, then a place
                ask.box.setCurrentIndex(ask.box.findText("Another place…"))
                ask._chosen()
                self.assertEqual(ask.box.currentData(), want)
        ask.put_btn.click()
        self.assertEqual(showlinks.load(self.cfg.state_dir)[0]["place"]["episode"], 9)

    def test_a_pile_is_one_window(self):
        from PySide6.QtWidgets import QWidget
        from discrip.gui import showfilms

        class Win(QWidget, showfilms.ShowFilms):
            told = 0

            def notify(self, *_):
                self.told += 1
        win = Win()
        win.cfg, win.queue = self.cfg, self.queue
        one, two = (showlinks.Found(n, 2002, "Firefly", 2002, Place("Firefly", AFTER, 1, 1), True) for n in ("One", "Two"))
        win._ask_show_films([one])
        d = win._films_window
        self.assertEqual(d.count.text(), "Movie 1 of 1")
        d.box.setCurrentIndex(d.box.count() - 1)
        win._ask_show_films([one, two])
        self.assertIs(win._films_window, d)
        self.assertEqual((d.count.text(), d.box.currentData(), win.told), ("Movie 1 of 2", showfilms.NOT, 1))       # what you chose stays
        d.later_btn.click()
        self.assertEqual((d.title.text(), showlinks.load(self.cfg.state_dir)), ("Two (2002)", []))
        d.close()
        self.assertIsNone(win._films_window)

    def test_a_film_you_dont_have_yet(self):
        from discrip.gui import dialogs, showfilms
        d = showfilms.ShowFilmsDialog(self.cfg, self.queue)
        self.wait(lambda: d._thread is None)

        def choose(s):
            s.show_box.setCurrentText("Firefly")
            s.where_box.setCurrentIndex(s.where_box.count() - 1)
            return showfilms.QDialog.Accepted
        with mock.patch.object(showfilms.QInputDialog, "getText", return_value=("Later Film (2030)", True)), \
                mock.patch.object(dialogs.ShowPlaceDialog, "exec", choose):
            d.add()
        self.assertEqual((d.found[0].film, d.boxes[0].currentText(), len(d.found)), ("Later Film", "Last in season 1", 2))
        self.episodes("Firefly", "S1.E1 ∙ A.mkv")
        self.assertEqual(len(showlinks.fix(self.cfg).waiting), 1)
        self.film("Later Film (2030)")
        self.assertEqual(len(showlinks.fix(self.cfg).linked), 1)
        self.assertEqual([f.film for f in showlinks.look(self.cfg) if f.answer], ["Later Film"])
        d.close()

    def test_a_new_show_is_asked_about_once(self):
        from types import SimpleNamespace
        from discrip.gui import showfilms

        class Win(showfilms.ShowFilms):
            _quitting, asked = False, None
            told = ()

            def notify(self, *text):
                self.told = text

            def _ask_show_films(self, found):
                self.asked = (self.asked or []) + [f.film for f in found]
        win = Win()
        win.cfg, win.queue = self.cfg, SimpleNamespace(jobs=[], save=lambda: None)
        root = self.cfg.paths.series_dir / "Firefly (2002)"
        jobs = [Job(src="a", dst=str(root / f"S1.E{n} ∙ A.mkv"), preset_file="p", preset_name="n", kind="episode", status=PENDING)
                for n in (1, 2)]
        win._check_show_films(jobs)
        jobs[0].status = DONE
        win._check_show_films(jobs)                         # one is still waiting
        self.assertIsNone(win._films_look)
        jobs[1].status = DONE
        win._check_show_films(jobs)
        self.wait(lambda: win._films_look is None)
        self.assertIsNone(win.asked)                        # right after the show: no question
        self.assertIn("at the end of Firefly season 1", win.told[1])
        self.assertEqual(showlinks.load(self.cfg.state_dir)[0]["place"]["season"], 1)
        self.assertEqual([j.looked for j in jobs], [True, True])                 # not again after a restart either
        win._check_show_films(jobs)
        self.assertIsNone(win._films_look)


if __name__ == "__main__":
    unittest.main()
