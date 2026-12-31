"""Tests on small made-up pages with the markup of the real sites.

    python3 -m unittest discover tests
"""

import contextlib
import csv
import io
import json
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import trasownik as t  # noqa: E402

SETTINGS = """
url = "http://example.trasownik.net"
voivodeship = "24"
publisher_url = "https://example.org"
agency_id = "EX"
agency_name = "Example"
info_notes = ['możliwość dojazdu do ']
[day_types]
"Dni robocze" = "WEEKDAY"
"Soboty" = "SATURDAY"
"Dni szkolne" = "SCHOOL"
"""


# The dates below are from this school year. A copy, so that the tests still work without it.
SCHOOL_YEARS = t.SCHOOL_YEARS
SCHOOL_YEAR = {
    "start": date(2026, 9, 1),
    "end": date(2027, 8, 31),
    "breaks": [(date(2026, 12, 23), date(2026, 12, 31)), (date(2027, 3, 25), date(2027, 3, 30))],
    "winter": {date(2027, 1, 18): ["24"], date(2027, 2, 1): ["14"], date(2027, 2, 15): ["32"]},
    "summer": (date(2027, 6, 26), date(2027, 8, 31)),
}


def setUpModule():
    patch = mock.patch.object(t, "SCHOOL_YEARS", [SCHOOL_YEAR])
    patch.start()
    unittest.addModuleCleanup(patch.stop)


def load_settings(text=SETTINGS):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "trasownik.toml"
        path.write_text(text, encoding="utf-8")
        return t.Settings.load(path)


# --- Pages ------------------------------------------------------------------

def index_page(*rows):
    """rows: (version, shown number, extra text)"""
    return "<table>" + "".join(
        f'<tr><td><a href="start-{version}-1.html" class="main-route-number block">{shown}</a></td>'
        f'<td><a href="start-{version}-1.html" class="block">A - B</a>{extra}</td></tr>'
        for version, shown, extra in rows) + "</table>"


def future(day):
    return f'<div style="text-align: right;">Rozkład jazdy ważny od: <strong>{day}</strong></div>'


def validity(first, last=None):
    until = f" do <b>{last}</b>" if last else ""
    return f'<div class="validity">Rozkład jazdy ważny od: <b>{first}</b>{until}</div>'


def line_page(version, stops, footer="", header="<tr><th>Przystanki:</th></tr>"):
    """stops: names; the last one has no page, because no trip departs there"""
    rows = "".join(f'<tr><td><div class="sprite pd">&nbsp;</div>'
                   f'<a href="rozklad-{version}-{n}-1.html">{name}</a></td></tr>'
                   for n, name in enumerate(stops[:-1], 1))
    last = f'<tr><td><div class="sprite pd">&nbsp;</div>{stops[-1]}</td></tr>'
    return (f'<table class="route"><tr><th>Trasa:</th></tr></table>'
            f'<table class="route">{header}{rows}{last}</table>{footer}')


def link(trip, text, codes=""):
    codes = codes and f'<span class="codes">{codes}</span>'
    return f"""<a href="#" onclick="kurs('X', 1, 1, {trip}); return false;">{text}{codes}</a>"""


def stop_page(place, name, timetable, legend="", remarks="", before="", after=""):
    remarks = remarks and f'<div id="timetable_remarks">{remarks}</div>'
    return (f'<div class="current-stop"><div class="field">Przystanek:</div>{before}'
            f'<a href="przystanek-{place}.html">{name}</a>{after}</div>'
            f'{timetable}{remarks}<div id="descriptions">{legend}</div><div id="back"></div>')


def blocks(days):
    """days: {label: [link, ...]}"""
    return "".join(f'<div class="day_type" style="background: #EEE;">{label}</div>'
                   + "".join(f'<div class="one">{one}</div>' for one in links) for label, links in days.items())


def table(labels, rows):
    """rows: [(hour, [links under the first label], [links under the second], ...)]"""
    head = "".join(f'<td colspan="2"><div class="day_type" style="background: #EEE;">{label}</div></td>'
                   for label in labels)
    body = "".join("<tr>" + "".join(
        f'<td style="width: 34px;"><div class="h">{hour}</div></td><td>'
        + "".join(f'<div class="m">{one}</div>' for one in links) + "&nbsp;</td>" for links in columns) + "</tr>"
        for hour, *columns in rows)
    return f'<table class="table-three" cellspacing="0"><tr>{head}</tr>{body}</table>'


def note(code, text):
    return f'<div class="desc"><div class="codes">{code}</div> &minus; {text}</div>'


def trip_page(calls):
    """calls: (place, name, time) or (place, name, time, pole number)"""
    return "".join((f'<div class="sprite-nr-slupka"><a href="#">{pole[0]}</a></div>' if pole else "")
                   + f'<a href="przystanek-{place}.html">{name}</a><font>{clock}</font>'
                   for place, name, clock, *pole in calls)


class PageTests(unittest.TestCase):
    def test_front_page(self):
        page = index_page(("004_20261027", "4", ""), ("CH07_20240102", "7", ""), ("B07_20260901", "7", ""),
                          ("007_20260101", "07", ""), ("002_20261218_2", "2", ""),
                          ("002_20260814", "2", future("07.01.2027")))
        found = {x.version: (x.line, x.name, x.valid_from) for x in t.parse_index(page)}
        self.assertEqual(found, {
            "004_20261027": ("4", "4", None),
            "CH07_20240102": ("CH07", "7", None),
            "B07_20260901": ("B07", "7", None),
            "007_20260101": ("7", "07", None),
            "002_20261218_2": ("2", "2", None),
            "002_20260814": ("2", "2", date(2027, 1, 7))})

    def test_front_page_with_a_timetable_that_cannot_be_read(self):
        page = index_page(("004_20261027", "4", "")) + '<a href="start-Ż1_20260101-1.html">Ż1</a>'
        with self.assertRaisesRegex(t.ScrapeError, "Ż1_20260101"):
            t.parse_index(page)

    def test_validity(self):
        self.assertEqual(t.parse_validity(validity("01.01.2026"), "X"), (date(2026, 1, 1), None))
        self.assertEqual(t.parse_validity(validity("01.01.2026", "31.12.2026"), "X"), (date(2026, 1, 1), date(2026, 12, 31)))
        self.assertEqual(t.parse_validity("no footer", "X"), (None, None))
        with self.assertRaisesRegex(t.ScrapeError, "unknown validity"):
            t.parse_validity('<div class="validity">Do odwołania</div>', "X")

    def test_line_page(self):
        page = line_page("X_20260101", ["Rynek", "Szkoła", "Pętla"])
        self.assertEqual(t.parse_overview(page, "X_20260101"),
                         {1: {1: ("Rynek", True), 2: ("Szkoła", True), 3: ("Pętla", False)}})

    def test_line_page_with_distances_poles_zones_and_detours(self):
        header = '<tr><th>Przystanki:</th><th colspan="1">Km:</th></tr>'
        page = line_page("X_20260101", ["Rynek", "Pętla"], header=header)
        page = page.replace("</div><a", '</div><div class="sprite-nr-slupka"><a href="http://x/183">183</a></div>'
                            '<div class="sprite-objazd">&nbsp;</div><div class="strefa strefa-0"><a href="">A</a></div><a')
        page = page.replace("</div>Pętla</td>", '</div><div class="strefa strefa-0"><a href="">A</a></div>Pętla</td>'
                            '<td class="km">1,2</td>')
        self.assertEqual(t.parse_overview(page, "X_20260101"), {1: {1: ("Rynek", True), 2: ("Pętla", False)}})

    def test_stop_page_with_blocks(self):
        page = stop_page(76, "Rynek", blocks({"Dni robocze": [link(1, "06:59"), link(2, "08:09", "A")],
                                               "Soboty": [link(3, "23:50")]}),
                         note("A", "nie kursuje w dniu 24 grudnia (Wigilia)"),
                         after=' &nbsp;<span title="Numer słupka"><i>1</i></span>')
        stop = t.parse_stop_page(page, "page", load_settings())
        self.assertEqual((stop["place"], stop["name"], stop["pole"]), ("76", "Rynek", "1"))
        self.assertEqual(stop["departures"], [(1, "WEEKDAY", "06:59", set(), set()), (2, "WEEKDAY", "08:09", {"1224"}, set()),
                                              (3, "SATURDAY", "23:50", set(), set())])

    def test_stop_page_with_a_table(self):
        timetable = table(["Dni robocze", "Soboty"], [
            (5, [link(1, "25", "A"), link(2, "55")], []),
            (6, ["&minus;"], [link(3, "08")])])
        page = stop_page(3843, "Rynek", timetable, note("A", "kurs przez: Strefa"),
                         before='&nbsp;<div class="sprite-nr-slupka"><a href="http://x/263">263</a></div>')
        stop = t.parse_stop_page(page, "page", load_settings())
        self.assertEqual((stop["place"], stop["name"], stop["pole"]), ("3843", "Rynek", "263"))
        self.assertEqual([d[:3] for d in stop["departures"]],
                         [(1, "WEEKDAY", "05:25"), (2, "WEEKDAY", "05:55"), (3, "SATURDAY", "06:08")])

    def test_bullets_are_told_apart_by_colour(self):
        red, blue = (f"<font color={colour}><strong>&#149</strong></font>" for colour in ("#ff0000", "#0099FF"))
        page = stop_page(1, "Rynek", blocks({"Soboty": [link(1, "06:59", "P" + red), link(2, "07:59", blue)]}),
                         note("P", "kurs do: Pętla") + note(red, "nie kursuje 25 grudnia 2026 roku")
                         + note(blue, "nie kursuje 24 grudnia 2026 roku"))
        stop = t.parse_stop_page(page, "page", load_settings())
        self.assertEqual([d[3] for d in stop["departures"]], [{"20261225"}, {"20261224"}])

    def test_stop_page_that_cannot_be_read_in_full(self):
        settings = load_settings()
        broken = link(2, "8 rano")
        for timetable in (blocks({"Soboty": [link(1, "06:59"), broken]}), table(["Soboty"], [(6, [link(1, "59"), broken])])):
            with self.assertRaisesRegex(t.ScrapeError, "read 1 of 2 departures"):
                t.parse_stop_page(stop_page(1, "Rynek", timetable), "page", settings)
        with self.assertRaisesRegex(t.ScrapeError, "unknown day type 'Wigilia'"):
            t.parse_stop_page(stop_page(1, "Rynek", blocks({"Wigilia": [link(1, "06:59")]})), "page", settings)
        with self.assertRaisesRegex(t.ScrapeError, "unknown footnote"):
            t.parse_stop_page(stop_page(1, "Rynek", blocks({"Soboty": [link(1, "06:59", "A")]}), note("A", "tylko czasem")),
                              "page", settings)


class NoteTests(unittest.TestCase):
    def parse(self, text):
        return t.parse_note(text, "Rynek", load_settings().info_note)

    def test_notes(self):
        self.assertEqual(self.parse("kurs przez: Kosy"), (set(), []))
        self.assertEqual(self.parse("możliwość dojazdu do Zawiercia"), (set(), []))
        self.assertEqual(self.parse("nie kursuje w dniach 25 grudnia i 1 stycznia"), ({"1225", "0101"}, []))
        self.assertEqual(self.parse("nie kursuje w dniach: Święta Wielkanocne"),
                         ({"easter0", "easter1"}, []))
        self.assertEqual(self.parse("nie kursuje 24, 25 grudnia 2026 roku i 1 stycznia 2027 roku"),
                         ({"20261224", "20261225", "20270101"}, []))
        self.assertEqual(self.parse("nie kursuje w piątki"), ({"weekday4"}, []))
        self.assertEqual(self.parse("kursuje w okresie od 01.05. do 30.09."), ({"outside0501to0930"}, []))

    def test_notes_that_cannot_be_read_in_full(self):
        for text in ("nie kursuje w ferie", "nie kursuje 24 grudnia 2026 roku po godzinie 17", "nie kursuje 24 grudnia 26 roku"):
            with self.assertRaises(t.ScrapeError, msg=text):
                self.parse(text)

    def test_dates_with_and_without_a_year(self):
        for keys, day, expected in (({"1224"}, date(2027, 12, 24), True), ({"20261224"}, date(2026, 12, 24), True),
                                    ({"20261224"}, date(2027, 12, 24), False), ({"holiday"}, date(2026, 12, 25), True),
                                    ({"holiday"}, date(2026, 12, 27), False)):
            self.assertEqual(t.matches(keys, day), expected, (keys, day))

    def test_part_of_the_year(self):
        summer, winter = {"outside0501to0930"}, {"outside1001to0430"}
        for day, in_summer in ((date(2027, 4, 30), False), (date(2027, 5, 1), True), (date(2027, 9, 30), True),
                               (date(2027, 10, 1), False), (date(2027, 1, 1), False)):
            self.assertEqual(t.matches(summer, day), not in_summer, day)
            self.assertEqual(t.matches(winter, day), in_summer, day)

    def test_remarks(self):
        self.assertEqual(t.parse_remarks("W dniu 25 grudnia (Boże Narodzenie) - linia nie kursuje."), {"1225"})
        self.assertEqual(t.parse_remarks("W soboty, niedziele i święta linia nie kursuje."),
                         {"weekday5", "weekday6", "holiday"})
        sundays = ("Niedziele handlowe w 2026 roku : 25 stycznia, 29 marca, 26 kwietnia, 28 czerwca, 30 sierpnia "
                   "oraz 6, 13 i 20 grudnia")
        self.assertEqual(t.parse_remarks(sundays), set())
        with self.assertRaisesRegex(t.ScrapeError, "trading Sundays of 2026"):
            t.parse_remarks(sundays.replace("25 stycznia, ", ""))
        with self.assertRaisesRegex(t.ScrapeError, "unknown remark"):
            t.parse_remarks("Rozkład może ulec zmianie")


class CalendarTests(unittest.TestCase):
    def test_every_school_year_is_complete(self):
        codes = [f"{n:02d}" for n in range(2, 34, 2)]
        for year in SCHOOL_YEARS:
            self.assertEqual(sorted(code for part in year["winter"].values() for code in part), codes)
            for first, last in [*year["breaks"], year["summer"], *((day, day) for day in year["winter"])]:
                self.assertTrue(year["start"] <= first <= last <= year["end"])
            self.assertTrue(all(day.weekday() == 0 for day in year["winter"]))
        for one, following in zip(SCHOOL_YEARS, SCHOOL_YEARS[1:]):
            self.assertEqual(following["start"] - one["end"], timedelta(days=1))

    def test_winter_holidays_depend_on_the_voivodeship(self):
        for day, free in ((date(2027, 1, 18), "24"), (date(2027, 1, 29), "24"), (date(2027, 2, 1), "14"),
                          (date(2027, 2, 12), "14"), (date(2027, 2, 15), "32"), (date(2027, 2, 26), "32")):
            for code in ("24", "14", "32"):
                self.assertEqual(t.kind_of(day, code), "NONSCHOOL" if code == free else "SCHOOL", (day, code))

    def test_kinds(self):
        for day, kind in ((date(2026, 12, 20), "TRADING"), (date(2026, 12, 27), "NONTRADING"),
                          (date(2026, 12, 25), "NONTRADING"), (date(2027, 1, 2), "SATURDAY"),
                          (date(2026, 12, 28), "NONSCHOOL"), (date(2027, 1, 4), "SCHOOL"),
                          (date(2027, 7, 1), "NONSCHOOL")):
            self.assertEqual(t.kind_of(day, "24"), kind, day)
        self.assertTrue(t.runs_on("SATURDAY+TRADING", date(2026, 12, 20), "24"))
        self.assertFalse(t.runs_on("SATURDAY+TRADING", date(2026, 12, 27), "24"))
        self.assertFalse(t.runs_on("WEEKDAY.TERM", date(2027, 7, 1), "24"))


class SettingsTests(unittest.TestCase):
    def test_mistakes(self):
        for old, new, message in (('"24"', '"śląskie"', "unknown voivodeship"), ('"SCHOOL"', '"SCHOL"', "unknown kind of day"),
                                  ('"SCHOOL"', '"SCHOOL.MAY"', "unknown kind of day"), ("agency_id", "agency", "agency"),
                                  ("[day_types]", "[day_types", "trasownik.toml"),
                                  ("[day_types]", "[poles]\n1 = [50, 19]\n[day_types]", "pole '1' needs"),
                                  ("[day_types]", "[poles]\n1 = [50.0]\n[day_types]", "pole '1' needs"),
                                  ("[day_types]", "[positions]\n1 = [50.0]\n[day_types]", "stop '1' needs")):
            with self.assertRaisesRegex(t.SettingsError, message):
                load_settings(SETTINGS.replace(old, new))

    def test_mistakes_in_closed_stops(self):
        for closures, message in ((["stop_ids = [1]"], "list of strings"), (['stop_ids = "12"'], "list of strings"),
                                  (['stop_ids = ["1"]\nexcept_lines = [7]'], "list of strings"),
                                  (['stop_ids = ["1"]\ninsted = "2"'], "insted"), (['instead = "2"'], "stop_ids"),
                                  (['stop_ids = ["1"]\ninstead = 2'], "2 cannot replace"),
                                  (['stop_ids = ["1"]', 'stop_ids = ["2", "1"]'], "closed twice: .'1'"),
                                  (['stop_ids = ["1"]\ninstead = "2"', 'stop_ids = ["2"]'], "'2' cannot replace")):
            with self.assertRaisesRegex(t.SettingsError, message):
                load_settings(SETTINGS + "".join(f"[[closed_stops]]\n{closure}\n" for closure in closures))


class FeedTests(unittest.TestCase):
    """Builds whole feeds from saved pages."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)
        self.site = t.Site("http://example.trasownik.net", self.work / "cache", offline=True)
        markers = {str(n): {"id_s": str(n), "id_p": str(n), "nr": "1", "lat": "50.0", "lng": f"19.{n}"} for n in (1, 2)}
        self.save("mapa.html", f"var markers_json = {json.dumps(markers)};")

    def save(self, name, page):
        (self.work / "cache" / name).write_text(page, encoding="utf-8")

    def line(self, version, footer="", label="Dni robocze"):
        """A line with one trip from Rynek to Pętla."""
        self.save(f"start-{version}-1.html", line_page(version, ["Rynek", "Pętla"], footer))
        self.save(f"rozklad-{version}-1-1.html", stop_page(1, "Rynek", blocks({label: [link(1, "23:50")]})))
        self.save(f"kurs-{version}-1-1.html", trip_page([(1, "Rynek", "23:50"), (2, "Pętla", "00:10")]))

    def markers(self, *markers):
        """markers: (stop_id, place, pole number, name)"""
        self.save("mapa.html", "var markers_json = " + json.dumps({
            stop_id: {"id_s": stop_id, "id_p": place, "nr": pole, "name": name, "lat": "50.0", "lng": "19.0"}
            for stop_id, place, pole, name in markers}) + ";")

    def line_with_poles(self, version, *calls):
        """A line with one trip. calls: (place on the stop page, place on the trip page, name, time, pole number)"""
        self.save(f"start-{version}-1.html", line_page(version, [name for _, _, name, _, _ in calls]))
        for n, (place, _, name, clock, pole) in enumerate(calls[:-1], 1):
            self.save(f"rozklad-{version}-{n}-1.html", stop_page(
                place, name, blocks({"Dni robocze": [link(1, clock)]}),
                before=f'<div class="sprite-nr-slupka"><a href="#">{pole}</a></div>'))
        self.save(f"kurs-{version}-1-1.html", trip_page([(place, name, clock, pole) for _, place, name, clock, pole in calls]))

    def build(self, *rows, lines=(), settings=SETTINGS):
        self.save("index.html", index_page(*rows))
        with contextlib.redirect_stdout(io.StringIO()):
            t.build_feed(self.site, load_settings(settings), set(lines), self.work / "gtfs")
        feed = {}
        for path in (self.work / "gtfs").iterdir():
            with open(path, encoding="utf-8", newline="") as f:
                feed[path.stem] = list(csv.DictReader(f))
        return feed

    @staticmethod
    def dates(feed, version):
        services = {trip["service_id"] for trip in feed["trips"] if trip["trip_id"].startswith(f"{version}-1-")}
        return sorted(row["date"] for row in feed["calendar_dates"] if row["service_id"] in services)

    def test_a_trip_past_midnight(self):
        self.line("00A_20260101")
        feed = self.build(("00A_20260101", "A", ""))
        self.assertEqual([r["departure_time"] for r in feed["stop_times"]], ["23:50:00", "24:10:00"])
        self.assertEqual([(r["route_id"], r["route_short_name"], r["agency_id"]) for r in feed["routes"]], [("A", "A", "EX")])
        self.assertEqual(feed["trips"][0]["trip_headsign"], "Pętla")

    def test_a_timetable_ends_when_the_next_one_starts(self):
        self.line("007_20260901", validity("01.09.2026"))
        self.line("007_20270201", validity("01.02.2027"))
        feed = self.build(("007_20260901", "07", ""), ("007_20270201", "07", future("01.02.2027")))
        old, new = self.dates(feed, "007_20260901"), self.dates(feed, "007_20270201")
        self.assertEqual((old[0], old[-1], new[0], new[-1]), ("20260901", "20270129", "20270201", "20270831"))
        self.assertEqual([(r["route_id"], r["route_short_name"]) for r in feed["routes"]], [("7", "07")])

    def test_a_timetable_that_returns_after_a_diversion(self):
        self.line("002_20260814")
        self.line("002_20261218_2")
        feed = self.build(("002_20260814", "2", future("07.01.2027")), ("002_20261218_2", "2", ""))
        detour, normal = self.dates(feed, "002_20261218_2"), self.dates(feed, "002_20260814")
        self.assertEqual((detour[0], detour[-1], normal[0]), ("20261218", "20270105", "20270107"))

    def test_a_timetable_with_a_last_day(self):
        self.line("001_20260901", validity("01.09.2026", "31.12.2026"))
        self.line("002_20260901", validity("01.09.2026"))
        feed = self.build(("001_20260901", "1", ""), ("002_20260901", "2", ""))
        self.assertEqual(self.dates(feed, "001_20260901")[-1], "20261231")
        self.assertEqual(self.dates(feed, "002_20260901")[-1], "20270831")

    def test_an_expired_timetable_is_left_out(self):
        self.line("001_20250901", validity("01.09.2025", "30.06.2026"))
        self.line("002_20260901", validity("01.09.2026"))
        feed = self.build(("001_20250901", "1", ""), ("002_20260901", "2", ""))
        self.assertEqual([r["route_id"] for r in feed["routes"]], ["2"])

    def test_lines_with_the_same_number(self):
        for version in ("CH07_20260901", "B07_20260901", "010_20260901", "009_20260901"):
            self.line(version)
        feed = self.build(("CH07_20260901", "7", ""), ("B07_20260901", "7", ""),
                          ("010_20260901", "10", ""), ("009_20260901", "9", ""))
        self.assertEqual([(r["route_id"], r["route_short_name"]) for r in feed["routes"]],
                         [("9", "9"), ("10", "10"), ("B07", "7"), ("CH07", "7")])

    def test_ambiguous_front_pages(self):
        self.line("007_20260901")
        self.line("07_20260901")
        with self.assertRaisesRegex(t.ScrapeError, "leading zeros"):
            self.build(("007_20260901", "7", ""), ("07_20260901", "07", ""))
        self.line("007_20260801", validity("01.09.2026"))
        with self.assertRaisesRegex(t.ScrapeError, "two timetables that start on 2026-09-01"):
            self.build(("007_20260901", "7", ""), ("007_20260801", "7", ""))

    def test_places_with_a_new_id_are_found_by_pole_number(self):
        self.markers(("10", "1", "80", "Rynek"), ("11", "2", "81", "Pogodna - Szkoła"), ("12", "3", "81", "Długa"),
                     ("13", "4", "99", "Pętla - początkowy"))
        self.line_with_poles("001_20260901", (1, 101, "Rynek", "10:00", 80), (102, 2, "Pogodna", "10:05", 81),
                             (0, 104, "Pętla - końcowy", "10:09", 99))
        feed = self.build(("001_20260901", "1", ""))
        self.assertEqual([r["stop_id"] for r in feed["stop_times"]], ["10", "11", "13"])
        self.assertEqual([r["stop_name"] for r in feed["stops"]], ["Rynek", "Pogodna", "Pętla - końcowy"])

    def test_a_pole_number_at_another_stop_is_not_enough(self):
        self.markers(("10", "1", "80", "Rynek"), ("11", "2", "81", "Długa"))
        self.line_with_poles("001_20260901", (1, 1, "Rynek", "10:00", 80), (0, 3, "Pogodna", "10:05", 81))
        rows = ("001_20260901", "1", "")
        with self.assertRaisesRegex(t.ScrapeError, "problems with lines: 1$"):
            self.build(rows)
        feed = self.build(rows, settings=SETTINGS.replace("[day_types]", "[poles]\n81 = [50.5, 19.5]\n[day_types]"))
        self.assertEqual([(r["stop_id"], r["stop_code"], r["stop_name"], r["stop_lat"], r["stop_lon"]) for r in feed["stops"]],
                         [("10", "80", "Rynek", "50.0", "19.0"), ("pole-81", "81", "Pogodna", "50.5", "19.5")])

    def test_a_misplaced_stop_is_moved(self):
        self.markers(("10", "1", "80", "Rynek"), ("11", "2", "81", "Pętla"))
        self.line_with_poles("001_20260901", (1, 1, "Rynek", "10:00", 80), (0, 2, "Pętla", "10:05", 81))
        feed = self.build(("001_20260901", "1", ""), settings=SETTINGS + "[positions]\n11 = [50.5, 19.5]\n99 = [50.0, 19.0]\n")
        self.assertEqual([(r["stop_id"], r["stop_name"], r["stop_lat"], r["stop_lon"]) for r in feed["stops"]],
                         [("10", "Rynek", "50.0", "19.0"), ("11", "Pętla", "50.5", "19.5")])

    def closed(self, *calls, closure, version="001_20260901"):
        """The (stop_id, stop_sequence) of a trip at some of the stops 1 to 5, and the feed."""
        self.markers(*((str(n), str(n), str(n), f"Przystanek {n}") for n in range(1, 6)))
        self.line_with_poles(version, *((n, n, f"Przystanek {n}", f"10:0{i}", n) for i, n in enumerate(calls)))
        feed = self.build((version, "1", ""), settings=f"{SETTINGS}[[closed_stops]]\n{closure}\n")
        return [(int(r["stop_id"]), int(r["stop_sequence"])) for r in feed["stop_times"]], feed

    def test_a_closed_stop_is_replaced(self):
        closure = 'stop_ids = ["2"]\ninstead = "4"\ninstead_at_start = "5"'
        calls, feed = self.closed(1, 2, 3, closure=closure)
        self.assertEqual(calls, [(1, 1), (4, 2), (3, 3)])
        self.assertEqual([r["departure_time"] for r in feed["stop_times"]], ["10:00:00", "10:01:00", "10:02:00"])
        self.assertEqual([r["stop_name"] for r in feed["stops"]], ["Przystanek 1", "Przystanek 3", "Przystanek 4"])
        self.assertEqual(self.closed(2, 1, closure=closure)[0], [(5, 1), (1, 2)])
        calls, feed = self.closed(1, 2, closure=closure)
        self.assertEqual((calls, feed["trips"][0]["trip_headsign"]), ([(1, 1), (4, 2)], "Przystanek 4"))
        # Without a stop of its own for the start
        self.assertEqual(self.closed(2, 1, closure='stop_ids = ["2"]\ninstead = "4"')[0], [(4, 1), (1, 2)])

    def test_a_closed_stop_is_left_out(self):
        self.assertEqual(self.closed(1, 2, 3, closure='stop_ids = ["2"]')[0], [(1, 1), (3, 3)])
        # The trip calls at the other stop anyway
        closure = 'stop_ids = ["2", "3"]\ninstead = "4"\ninstead_at_start = "5"'
        for calls, expected in (((1, 2, 4), [(1, 1), (4, 3)]), ((1, 5, 2, 1), [(1, 1), (5, 2), (1, 4)]),
                                ((1, 2, 3, 1), [(1, 1), (4, 2), (1, 4)])):
            self.assertEqual(self.closed(*calls, closure=closure)[0], expected)
        with self.assertRaisesRegex(t.ScrapeError, "too many stops are closed"):
            self.closed(1, 2, closure='stop_ids = ["2"]')

    def test_a_line_can_still_use_a_closed_stop(self):
        closure = 'stop_ids = ["2"]\ninstead = "4"\nexcept_lines = ["1"]'
        self.assertEqual(self.closed(1, 2, 3, closure=closure)[0], [(1, 1), (2, 2), (3, 3)])
        self.assertEqual(self.closed(1, 2, 3, closure=closure, version="002_20260901")[0], [(1, 1), (4, 2), (3, 3)])

    def test_the_stop_used_instead_must_be_on_the_map(self):
        with self.assertRaisesRegex(t.ScrapeError, "stop 9 is not on the map"):
            self.closed(1, 2, 3, closure='stop_ids = ["2"]\ninstead = "9"')

    def test_the_place_counts_more_than_the_pole_number(self):
        # The pages swap the numbers of two stops, which the bus leaves in the same minute
        self.markers(("10", "1", "80", "Rynek 01"), ("11", "2", "81", "Rynek 02"), ("12", "3", "82", "Pętla"))
        self.line_with_poles("001_20260901", (1, 1, "Rynek 01", "10:00", 81), (2, 2, "Rynek 02", "10:00", 80),
                             (3, 3, "Pętla", "10:09", 82))
        self.save("kurs-001_20260901-1-1.html", trip_page([(1, "Rynek 01", "10:00", 80), (2, "Rynek 02", "10:00", 81),
                                                           (3, "Pętla", "10:09", 82)]))
        feed = self.build(("001_20260901", "1", ""))
        self.assertEqual([r["stop_id"] for r in feed["stop_times"]], ["10", "11", "12"])

    def test_trip_pages_must_match_the_stop_pages(self):
        self.markers(("10", "1", "80", "Rynek"), ("11", "2", "81", "Długa"), ("12", "3", "82", "Pętla"))
        self.line_with_poles("001_20260901", (1, 1, "Rynek", "10:00", 80), (2, 2, "Długa", "10:05", 81),
                             (3, 3, "Pętla", "10:09", 82))
        self.save("kurs-001_20260901-1-1.html", trip_page([(1, "Rynek", "10:00", 80), (2, "Długa", "10:06", 81),
                                                           (3, "Pętla", "10:09", 82)]))
        with self.assertRaisesRegex(t.ScrapeError, "problems with lines: 1$"):
            self.build(("001_20260901", "1", ""))

    def test_every_problem_is_reported_and_no_feed_is_written(self):
        self.line("001_20260901", label="Wigilia")
        self.line("002_20260901", label="Sylwester")
        self.line("003_20260901")
        with self.assertRaisesRegex(t.ScrapeError, "problems with lines: 1, 2$"):
            self.build(("001_20260901", "1", ""), ("002_20260901", "2", ""), ("003_20260901", "3", ""))
        self.assertFalse((self.work / "gtfs").exists())


class DownloadTests(unittest.TestCase):
    def test_a_close_last_day_is_read_again(self):
        """The operator may extend a timetable without giving it a new version."""
        today = date.today()
        ends = {"001_20260901": today + timedelta(days=3), "002_20260901": today + timedelta(days=90), "003_20260901": None}
        asked = []

        class FakeSite:
            def get(self, name, versioned=True, url=None):
                asked.append((name, versioned))
                end = ends[name.removeprefix("start-").removesuffix("-1.html")]
                if not versioned:
                    end = date(2027, 6, 30)
                return validity("01.09.2026", end and f"{end:%d.%m.%Y}")

        periods = t.validity_periods(FakeSite(), [t.Timetable(version, "1", None) for version in ends])
        self.assertEqual([name for name, versioned in asked if not versioned], ["start-001_20260901-1.html"])
        self.assertEqual(periods["001_20260901"][1], date(2027, 6, 30))


if __name__ == "__main__":
    unittest.main()
