#!/usr/bin/env python3
"""
Build a GTFS feed from a timetable site that runs on Trasownik.

The stops and times of a trip come from its own page. The stop timetable pages
add the days on which it runs, its footnotes and the pole at each stop. Both are
joined on the trip number, and every departure of a stop page must also be on
the page of its trip.

What differs between sites is in a settings file, see README.md.

Anything the parser does not recognise (day types, footnotes, missing pages) is
an error: no feed is written, so a bad scrape cannot replace a good one.
"""

import argparse
import csv
import html
import json
import math
import re
import sys
import time
import tomllib
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from urllib.request import Request, urlopen

__version__ = "0.3.0"

USER_AGENT = "gtfs-scraper"
CRAWL_DELAY = 10  # Seconds, as requested by robots.txt
MIN_DAYS_LEFT = 14  # Fail when the school years below are about to run out
RECHECK_DAYS = 14  # Read the end date of a timetable again when it is this close

# One entry per school year. Winter holidays last two weeks and start on a date that depends on
# the voivodeship (TERYT code).
SCHOOL_YEARS = [
    {
        "start": date(2026, 9, 1),
        "end": date(2027, 8, 31),
        "breaks": [
            (date(2026, 12, 23), date(2026, 12, 31)),  # Christmas
            (date(2027, 3, 25), date(2027, 3, 30)),  # Easter
        ],
        "winter": {
            date(2027, 1, 18): ["02", "10", "16", "18", "20", "24"],
            date(2027, 2, 1): ["06", "14", "22", "26"],
            date(2027, 2, 15): ["04", "08", "12", "28", "30", "32"],
        },
        "summer": (date(2027, 6, 26), date(2027, 8, 31)),
    },
]

# Kinds of days that a settings file can give to a day type of its site, optionally limited to a
# season: "KIND" or "KIND.SEASON". Every date is of one of the first five kinds.
KINDS = {
    "SCHOOL": {"SCHOOL"},
    "NONSCHOOL": {"NONSCHOOL"},
    "SATURDAY": {"SATURDAY"},
    "TRADING": {"TRADING"},  # Sundays on which shops may open
    "NONTRADING": {"NONTRADING"},  # Other Sundays and public holidays
    "WEEKDAY": {"SCHOOL", "NONSCHOOL"},
    "SUNDAY": {"TRADING", "NONTRADING"},
    "WEEKEND": {"SATURDAY", "TRADING", "NONTRADING"},
    "SATURDAY+TRADING": {"SATURDAY", "TRADING"},
}
SEASONS = {
    "TERM": lambda day: not is_summer_break(day),
    "VACATION": lambda day: is_summer_break(day),
    "OCTAPR": lambda day: day.month >= 10 or day.month <= 4,
    "MAYSEP": lambda day: day.month in (5, 9),
    "JUNAUG": lambda day: day.month in (6, 7, 8),
}

MONTHS = ["stycznia", "lutego", "marca", "kwietnia", "maja", "czerwca", "lipca",
          "sierpnia", "września", "października", "listopada", "grudnia"]
WEEKDAYS = ["poniedziałki", "wtorki", "środy", "czwartki", "piątki", "soboty", "niedziele"]

# Movable holidays named in footnotes, as days after Easter Sunday
EASTER_DAYS = {
    "Święta Wielkanocne": (0, 1),
    "Niedzielę i Poniedziałek Wielkanocny": (0, 1),
}

# Footnotes about the route of a trip, which the stop times already reflect. Settings files add
# the wording of their own site.
ROUTE_NOTE = r"kurs (?:do|przez|z pominięciem|od|z)\b"


class SettingsError(Exception):
    """The settings file cannot be used."""


class ScrapeError(Exception):
    """The site returned something this script cannot safely interpret."""


class FetchError(Exception):
    """Pages cannot be downloaded right now. Those already cached are kept."""


@dataclass(frozen=True)
class Closure:
    """Stops that are closed until further notice, although the timetables still have them."""

    stop_ids: list
    instead: str | None = None  # None leaves the calls out
    instead_at_start: str | None = None  # Where a trip starts, if that is another stop
    except_lines: list = field(default_factory=list)


@dataclass(frozen=True)
class Settings:
    """What differs between sites, read from a TOML file."""

    url: str
    voivodeship: str
    publisher_url: str
    agency_id: str
    agency_name: str
    day_types: dict
    info_note: re.Pattern
    poles: dict = field(default_factory=dict)
    positions: dict = field(default_factory=dict)
    closed_stops: list = field(default_factory=list)

    @classmethod
    def load(cls, path):
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            info_notes = data.pop("info_notes", [])
            closed_stops = [Closure(**closure) for closure in data.pop("closed_stops", [])]
            settings = cls(**data, info_note=re.compile("|".join([ROUTE_NOTE, *info_notes])), closed_stops=closed_stops)
        except (OSError, tomllib.TOMLDecodeError, TypeError, re.error) as e:
            raise SettingsError(f"{path}: {e}") from e
        if not any(settings.voivodeship in codes for codes in SCHOOL_YEARS[-1]["winter"].values()):
            raise SettingsError(f"{path}: unknown voivodeship {settings.voivodeship!r}, expected a code like '24'")
        for label, service in settings.day_types.items():
            kind, _, season = service.partition(".")
            if kind not in KINDS or season and season not in SEASONS:
                raise SettingsError(f"{path}: unknown kind of day {service!r} for {label!r}")
        for kind, positions in (("pole", settings.poles), ("stop", settings.positions)):
            for key, position in positions.items():
                if not (isinstance(position, list) and len(position) == 2
                        and all(isinstance(value, float) for value in position)):
                    raise SettingsError(f"{path}: {kind} {key!r} needs [latitude, longitude], not {position!r}")
        closed = set()
        for closure in closed_stops:
            for values in (closure.stop_ids, closure.except_lines):
                if not (isinstance(values, list) and all(isinstance(value, str) for value in values)):
                    raise SettingsError(f"{path}: closed_stops needs a list of strings, not {values!r}")
            if closed & set(closure.stop_ids):
                raise SettingsError(f"{path}: stops closed twice: {sorted(closed & set(closure.stop_ids))}")
            closed |= set(closure.stop_ids)
        for closure in closed_stops:
            for stop_id in (closure.instead, closure.instead_at_start):
                if stop_id is not None and (not isinstance(stop_id, str) or stop_id in closed):
                    raise SettingsError(f"{path}: {stop_id!r} cannot replace a closed stop")
        return settings


def text_of(fragment):
    """Strip tags and normalise whitespace."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


class Site:
    """Fetches pages politely and caches them on disk."""

    def __init__(self, base_url, cache_dir, offline=False, max_minutes=None):
        self.base_url = base_url.rstrip("/")
        self.cache_dir = cache_dir
        self.offline = offline
        self.deadline = time.monotonic() + max_minutes * 60 if max_minutes else math.inf
        self.last_request = None
        self.fetched = set()
        cache_dir.mkdir(parents=True, exist_ok=True)

    def get(self, name, versioned=True, url=None):
        """Return a page, cached as name. Versioned pages belong to a dated
        timetable, so they are only downloaded once."""
        path = self.cache_dir / name
        if path.exists() and (versioned or self.offline or name in self.fetched):
            return path.read_text(encoding="utf-8")
        if self.offline:
            raise ScrapeError(f"{name} is not in the cache")

        if time.monotonic() > self.deadline:
            raise FetchError(f"time limit reached after {len(self.fetched)} pages, run again to continue")
        for attempt in range(3):
            if self.last_request is not None:
                wait = CRAWL_DELAY - (time.monotonic() - self.last_request)
                time.sleep(max(0, wait))
            self.last_request = time.monotonic()
            try:
                request = Request(f"{self.base_url}/{name if url is None else url}", headers={"User-Agent": USER_AGENT})
                with urlopen(request, timeout=30) as response:
                    page = response.read().decode("utf-8")
                break
            except OSError as e:
                print(f"  Attempt {attempt + 1}/3 failed for {name}: {e}")
        else:
            raise FetchError(f"could not download {name}")

        self.fetched.add(name)
        partial = path.with_name(path.name + ".part")
        partial.write_text(page, encoding="utf-8")
        partial.replace(path)
        return page


# --- Calendar ---------------------------------------------------------------

def easter(year):
    """Easter Sunday (anonymous Gregorian algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    g = (b - (b + 8) // 25 + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def is_public_holiday(day):
    fixed = {(1, 1), (1, 6), (5, 1), (5, 3), (8, 15), (11, 1), (11, 11), (12, 24), (12, 25), (12, 26)}
    movable = {easter(day.year) + timedelta(days=n) for n in (0, 1, 49, 60)}
    return (day.month, day.day) in fixed or day in movable


def is_summer_break(day):
    return any(year["summer"][0] <= day <= year["summer"][1] for year in SCHOOL_YEARS)


def is_school_break(day, voivodeship):
    winter = [(start, start + timedelta(days=13)) for year in SCHOOL_YEARS
              for start, codes in year["winter"].items() if voivodeship in codes]
    breaks = winter + [period for year in SCHOOL_YEARS for period in year["breaks"]]
    return is_summer_break(day) or any(start <= day <= end for start, end in breaks)


def kind_of(day, voivodeship):
    if is_public_holiday(day):
        return "NONTRADING"
    if day.weekday() == 6:
        return "TRADING" if is_trading_sunday(day) else "NONTRADING"
    if day.weekday() == 5:
        return "SATURDAY"
    return "NONSCHOOL" if is_school_break(day, voivodeship) else "SCHOOL"


def is_trading_sunday(day):
    """Sundays on which shops may open, by the act of 10 January 2018 as amended."""
    last_in_month = (day + timedelta(days=7)).month != day.month
    return day.weekday() == 6 and (
        day.month in (1, 4, 6, 8) and last_in_month
        or day == easter(day.year) - timedelta(days=7)
        or 0 < (date(day.year, 12, 24) - day).days <= 21)


def runs_on(service, day, voivodeship):
    kind, _, season = service.partition(".")
    return kind_of(day, voivodeship) in KINDS[kind] and (not season or SEASONS[season](day))


def date_keys(day):
    """Keys that footnotes use for a day, such as '1224', '20261224', 'easter0' or 'weekday4'."""
    keys = {f"{day:%m%d}", f"{day:%Y%m%d}", f"easter{(day - easter(day.year)).days}", f"weekday{day.weekday()}"}
    if is_public_holiday(day):
        keys.add("holiday")
    if is_public_holiday(day) or day.weekday() == 6 and not is_trading_sunday(day):
        keys.add("nontrading")
    return keys


def matches(keys, day):
    """Whether any of the keys stands for this day. Besides the keys above there are
    those of trips limited to a part of the year, such as 'outside0501to0930'."""
    if keys & date_keys(day):
        return True
    for start, end in (key.removeprefix("outside").split("to") for key in keys if key.startswith("outside")):
        now = f"{day:%m%d}"
        inside = start <= now <= end if start <= end else now >= start or now <= end
        if not inside:
            return True
    return False


def parse_note(note, stop, info_note):
    """Read a footnote on the page of a stop. Return (keys of the days without this trip, changes of the trip on other days).

    A change is (keys of its days, 'end' or 'skip', stop name)."""
    if info_note.match(note):
        return set(), []

    match = re.fullmatch(r"kursuje w okresie od (\d\d)\.(\d\d)\.? do (\d\d)\.(\d\d)\.?", note)
    if match:
        return {"outside{1}{0}to{3}{2}".format(*match.groups())}, []

    match = re.fullmatch(r"(nie kursuje|kursuje tylko) we? (.+)", note)
    if match:
        names = re.split(r", | i | oraz ", match.group(2))
        if set(names) <= set(WEEKDAYS):
            listed = {f"weekday{WEEKDAYS.index(name)}" for name in names}
            every = {f"weekday{n}" for n in range(7)}
            return (listed if match.group(1) == "nie kursuje" else every - listed), []

    match = re.fullmatch(r"(w dni(?:u|ach) .+) kurs skrócony do: (.+)", note)
    if match:
        return set(), [(frozenset(parse_excluded_dates(f"nie kursuje {match.group(1)}")), "end", match.group(2))]

    match = re.fullmatch(r"(?:Uwaga! )?W niedziele niehandlowe i w święta kursuje z pominięciem przystanku (.+?)\.?", note)
    if match:
        return set(), [(frozenset({"nontrading"}), "skip", match.group(1))]
    if re.fullmatch(r"(?:Uwaga! )?W niedziele niehandlowe i w święta ten przystanek nie jest obsługiwany\.?", note):
        return set(), [(frozenset({"nontrading"}), "skip", stop)]

    return parse_excluded_dates(note), []


def parse_excluded_dates(note):
    """Parse 'nie kursuje w dniu 24 grudnia (Wigilia)' into {'1224'}, and
    'nie kursuje 24 grudnia 2026 roku' into {'20261224'}."""
    match = re.fullmatch(r"nie kursuje (?:w dni(?:u|ach):? )?(.+?)\.?", note)
    if not match:
        raise ScrapeError(f"unknown footnote: {note!r}")
    rest = re.sub(r"\([^)]*\)", " ", match.group(1))
    dates = set()

    def take(m):
        month = MONTHS.index(m.group(2)) + 1
        year = m.group(3) or ""
        dates.update(f"{year}{month:02d}{int(d):02d}" for d in re.findall(r"\d+", m.group(1)))
        return " "

    rest = re.sub(rf"(\d{{1,2}}(?:\s*(?:,|i|oraz)\s*\d{{1,2}})*)\s+({'|'.join(MONTHS)})(?: (\d{{4}}) roku)?", take, rest)
    for name, days in EASTER_DAYS.items():
        if name in rest:
            rest = rest.replace(name, " ")
            dates.update(f"easter{n}" for n in days)
    if not dates or re.sub(r"\b(?:i|oraz|w dniu|w)\b|[,\s]", "", rest):
        raise ScrapeError(f"unknown dates in footnote: {note!r}")
    return dates


def parse_remarks(remarks):
    """Parse line-wide remarks such as 'W dniu 25 grudnia (...) - linia nie kursuje.'"""
    trading = re.fullmatch(r"Niedziele handlowe w (\d{4}) roku ?: (.+?)\.?", remarks)
    if trading:
        check_trading_sundays(int(trading.group(1)), trading.group(2))
        return set()
    days = re.fullmatch(r"W (.+) linia nie kursuje\.?", remarks)
    if days and set(names := re.split(r", | i | oraz ", days.group(1))) <= {*WEEKDAYS, "święta"}:
        return {"holiday" if name == "święta" else f"weekday{WEEKDAYS.index(name)}" for name in names}
    dates = set()
    for remark in filter(None, (r.strip() for r in re.split(r"(?<=nie kursuje)\.", remarks))):
        match = re.fullmatch(r"W (dniu|dniach) (.+?) - linia nie kursuje", remark)
        if not match:
            raise ScrapeError(f"unknown remark: {remark!r}")
        dates |= parse_excluded_dates(f"nie kursuje w {match.group(1)} {match.group(2)}")
    return dates


def check_trading_sundays(year, listed):
    """The site lists the trading Sundays of a year. Make sure that we use the same ones."""
    days = (date(year, 1, 1) + timedelta(days=n) for n in range(366))
    expected = {f"{day:%m%d}" for day in days if day.year == year and is_trading_sunday(day)}
    if parse_excluded_dates(f"nie kursuje w dniach {listed}") != expected:
        raise ScrapeError(f"trading Sundays of {year} differ from the law as we know it: {listed!r}")


# --- Pages ------------------------------------------------------------------

def parse_legend(section):
    """Return {code: explanation}. Bullets are told apart only by their colour."""
    legend = {}
    for code, note in re.findall(r'<div class="desc"><div class="codes">(.*?)</div>(.*?)</div>', section, re.S):
        legend[code_key(code)] = text_of(note).lstrip("−- ")
    return legend


def code_key(markup):
    return text_of(re.sub(r"<font color=[\"']?([#\w]+)[\"']?>\s*(.*?)\s*</font>", r"\2\1", markup)).replace(" ", "")


def split_codes(markup, legend):
    """Split 'P<font color=red>●</font>' into the codes listed in the legend.

    Notes without a code apply to every departure."""
    rest = code_key(markup)
    codes = [code for code in legend if not code]
    while rest:
        code = max((c for c in legend if c and rest.startswith(c)), key=len, default=None)
        if code is None:
            raise ScrapeError(f"footnote {rest!r} is not in the legend {sorted(legend)}")
        codes.append(code)
        rest = rest[len(code):]
    return codes


@dataclass(frozen=True)
class Timetable:
    """One dated timetable of a line, as listed on the front page."""

    version: str  # Used in the addresses of its pages, e.g. '004_20261027' or '002_20261218_2'
    name: str  # Line number shown to passengers. Different lines may share it
    valid_from: date | None  # Only listed if it is not valid yet

    @property
    def line(self):
        return self.version.split("_")[0].lstrip("0")


def parse_date(text):
    day, month, year = map(int, text.split("."))
    return date(year, month, day)


def parse_index(page):
    """Return the timetables on the front page, sorted by version."""
    timetables = {}
    for row in page.split("<tr")[1:]:
        link = re.search(r'<a href="start-([0-9A-Za-z]+_\d{8}(?:_\d+)?)-\d+\.html" '
                         r'class="main-route-number[^"]*">(.*?)</a>', row, re.S)
        if link:
            valid_from = re.search(r"ważny od: (\S+)", text_of(row))
            timetables[link.group(1)] = Timetable(link.group(1), text_of(link.group(2)),
                                                  parse_date(valid_from.group(1)) if valid_from else None)
    listed = set(re.findall(r'start-([^"\'/]+)-\d+\.html', page))
    if listed != set(timetables):
        raise ScrapeError(f"cannot read these timetables on the front page: {sorted(listed ^ set(timetables))}")
    return [timetables[version] for version in sorted(timetables)]


def parse_validity(page, version):
    """Return the first and last day of a line page. Either can be None."""
    footer = re.search(r'<div class="validity">(.*?)</div>', page, re.S)
    if not footer:
        return None, None
    match = re.fullmatch(r"Rozkład jazdy ważny od: (\d\d\.\d\d\.\d{4})(?: do:? (\d\d\.\d\d\.\d{4}))?",
                         text_of(footer.group(1)))
    if not match:
        raise ScrapeError(f"{version}: unknown validity {text_of(footer.group(1))!r}")
    return parse_date(match.group(1)), parse_date(match.group(2)) if match.group(2) else None


def parse_overview(page, version):
    """Return {direction: {stop number: (name, has a stop page)}} of a line page.

    Stops where no trip departs, only arrives, are listed without a link but
    still take up a number."""
    directions = {}
    for table in re.findall(r'<table class="route".*?</table>', page, re.S):
        if "Przystanki:" not in table:  # Route description
            continue
        stops, direction, number = {}, None, 0
        for cell in re.findall(r"<tr>(.*?)</tr>", re.split(r"Przystanki:</th>.*?</tr>", table, maxsplit=1)[1], re.S):
            if 'class="route-city"' in cell:
                continue
            if 'class="sprite' not in cell:
                raise ScrapeError(f"{version}: unexpected row {text_of(cell)!r}")
            number += 1
            link = re.search(rf"rozklad-{version}-(\d+)-(\d+)\.html", cell)
            if link:
                if int(link.group(1)) < number or direction not in (None, int(link.group(2))):
                    raise ScrapeError(f"{version}: unexpected stop order at {link.group(0)}")
                number, direction = int(link.group(1)), int(link.group(2))
            stops[number] = (stop_name(cell), bool(link))
        if direction is None or direction in directions:
            raise ScrapeError(f"{version}: unexpected list of stops")
        directions[direction] = stops
    linked = sum(has_page for stops in directions.values() for _, has_page in stops.values())
    if not linked or linked != len(set(re.findall(rf"rozklad-{version}-\d+-\d+\.html", page))):
        raise ScrapeError(f"{version}: read {linked} stop timetable links, but the page has a different number")
    return directions


def stop_name(cell):
    """Name of a stop in the list of a line, without its pole, fare zone and distance."""
    link = re.search(r'<a href="rozklad-[^"]+">(.*?)</a>', cell, re.S)
    if link:
        return text_of(link.group(1))
    markers = r'<div class="(?:sprite|strefa)[^>]*>.*?</div>|<td class="km">.*?</td>'
    return text_of(re.sub(markers, " ", cell, flags=re.S))


def parse_stop_page(page, name, settings):
    start, end = page.find('<div class="current-stop">'), page.find('<div id="back">')
    if start < 0 or end < 0:
        raise ScrapeError(f"{name}: no timetable found")
    body = page[start:end]

    stop = re.search(r'Przystanek:</div>(?:&nbsp;|\s)*(?:<div class="sprite-nr-slupka">(.*?)</div>)?'
                     r'<a href="przystanek-(\d+)\.html">(.*?)</a>(.*?)</div>', body, re.S)
    if not stop:
        raise ScrapeError(f"{name}: no stop found")
    pole_before, place, stop_label, rest = stop.groups()
    pole = pole_before or "".join(re.findall(r"<i>(.*?)</i>", rest)[:1])

    legend = parse_legend(body)
    remarks = re.search(r'<div id="timetable_remarks">(.*?)</div>', body, re.S)

    departures = []
    for label, trip, clock, codes in list_departures(body, name):
        if label not in settings.day_types:
            raise ScrapeError(f"{name}: unknown day type {label!r}")
        excluded, changes = set(), set()
        for code in split_codes(codes, legend):
            note_excluded, note_changes = parse_note(legend[code], text_of(stop_label), settings.info_note)
            excluded |= note_excluded
            changes.update(note_changes)
        departures.append((trip, settings.day_types[label], clock, excluded, changes))

    return {
        "place": place,
        "name": text_of(stop_label),
        "pole": text_of(pole),
        "departures": departures,
        "excluded": parse_remarks(text_of(remarks.group(1))) if remarks else set(),
    }


def list_departures(body, name):
    """Return [(day type, trip, clock, codes)] of a stop page, which has one of two layouts."""
    departure = re.compile(r"kurs\('[^']+', \d+, \d+, (\d+)\); return false;\">\s*([\d:]+)"
                           r'(?:<span class="codes">(.*?)</span>)?\s*</a>', re.S)
    departures = []
    tables = re.findall(r'<table class="table-.*?</table>', body, re.S)
    if tables:
        # A column per day type, made of a cell with the hour and one with the minutes
        for table in tables:
            labels, *rows = re.findall(r"<tr>(.*?)</tr>", table, re.S)
            labels = [text_of(label) for label in re.findall(r'<div class="day_type"[^>]*>(.*?)</div>', labels, re.S)]
            for row in rows:
                cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
                if len(cells) != 2 * len(labels):
                    raise ScrapeError(f"{name}: {len(cells)} cells for {len(labels)} day types")
                for label, hour, minutes in zip(labels, cells[::2], cells[1::2]):
                    departures += [(label, int(trip), f"{int(text_of(hour)):02d}:{minute}", codes)
                                   for trip, minute, codes in departure.findall(minutes)]
    else:
        # A block per day type with full times
        for block in body.split('<div class="day_type"')[1:]:
            label = text_of(block[block.index(">") + 1:block.index("</div>")])
            departures += [(label, int(trip), clock, codes) for trip, clock, codes in departure.findall(block)]
    listed = body.count('<div class="one">') + len(re.findall(r'<div class="m">(?!&minus;)', body))
    if not len(departures) == listed == body.count("kurs('"):
        raise ScrapeError(f"{name}: read {len(departures)} of {listed} departures")
    for _, trip, clock, _ in departures:
        if not re.fullmatch(r"\d\d:\d\d", clock):
            raise ScrapeError(f"{name}: trip {trip} has an unknown time {clock!r}")
    return departures


def parse_trip_page(page, name):
    """Return [(place, pole number, name, clock)] for every stop of a trip, including the last one.

    Only some sites show pole numbers here, elsewhere they are empty."""
    rows = [(place, text_of(pole), text_of(stop), clock) for pole, place, stop, clock in
            re.findall(r'(?:<div class="sprite-nr-slupka">((?:(?!</div>).)*)</div>)?<a href="przystanek-(\d+)\.html">'
                       r'(.*?)</a>.*?(\d\d:\d\d)</font>', page, re.S)]
    if len(rows) != page.count("przystanek-") or len(rows) < 2:
        raise ScrapeError(f"{name}: read {len(rows)} of {page.count('przystanek-')} stops")
    return rows


def load_poles(page, extra, positions):
    """Return {(place, pole number): [markers]} and {place: [markers]} from the stop map.

    A place None holds the markers of a pole number anywhere, and those of extra, the poles from
    the settings. Stops in positions are moved there."""
    match = re.search(r"var markers_json = (\{.*?\});", page, re.S)
    if not match:
        raise ScrapeError("no stops found on the map page")
    by_pole, by_place = defaultdict(list), defaultdict(list)
    markers = json.loads(match.group(1)).values()
    for stop_id in sorted(positions.keys() - {marker["id_s"] for marker in markers}):
        print(f"  Stop {stop_id} is not on the map: check [positions]")
    for marker in markers:
        if marker["id_s"] in positions:
            lat, lng = map(str, positions[marker["id_s"]])
            moved = distance(marker, {"lat": lat, "lng": lng})
            print(f"  Moving {marker['name']} by {moved:.0f} m"
                  + (", the map may be right now: check [positions]" if moved < 200 else ""))
            marker |= {"lat": lat, "lng": lng}
        by_pole[marker["id_p"], marker["nr"]].append(marker)
        by_pole[None, marker["nr"]].append(marker)
        by_place[marker["id_p"]].append(marker)
    for pole, (lat, lng) in extra.items():
        by_pole[None, pole].append({"id_s": f"pole-{pole}", "nr": pole, "lat": str(lat), "lng": str(lng), "name": None})
    return by_pole, by_place


def stop_row(marker, name):
    return {"stop_id": marker["id_s"], "stop_code": marker["nr"], "stop_name": name,
            "stop_lat": marker["lat"], "stop_lon": marker["lng"]}


def first_word(name):
    return re.match(r"\W*(\w*)", name).group(1).casefold()


def distance(a, b):
    """Approximate distance in metres."""
    lat = math.radians(float(a["lat"]))
    dy = (float(a["lat"]) - float(b["lat"])) * 111320
    dx = (float(a["lng"]) - float(b["lng"])) * 111320 * math.cos(lat)
    return math.hypot(dx, dy)


def locate(stop, by_pole, by_place):
    """Find the marker of a stop page, using the lowest ID if several match."""
    candidates = by_pole.get((stop["place"], stop["pole"])) or by_place.get(stop["place"])
    if not candidates and stop["pole"]:
        # The place got a new ID that the map does not have. Pole numbers can repeat, so check the name.
        same_number = by_pole.get((None, stop["pole"]), [])
        candidates = [m for m in same_number if m["name"] and first_word(m["name"]) == first_word(stop["name"])]
        if candidates:
            print(f"  {stop['name']} ({stop['place']}) is not on the map, using pole {stop['pole']} {candidates[0]['name']}")
        candidates = candidates or [m for m in same_number if not m["name"]]
    if not candidates:
        raise ScrapeError(f"no coordinates for {stop['name']} ({stop['place']}, pole {stop['pole'] or 'unknown'})")
    candidates = sorted(candidates, key=lambda m: numbers_first(m["id_s"]))
    spread = max(distance(candidates[0], c) for c in candidates)
    if len(candidates) > 1:
        print(f"  Ambiguous pole {stop['name']} {stop['pole'] or '(no number)'}: "
              f"{len(candidates)} candidates up to {spread:.0f} m apart")
    return candidates[0]


# --- Trips ------------------------------------------------------------------

def scrape_line(site, version, settings, by_pole, by_place):
    """Return the stops and trips of one timetable."""
    overview = parse_overview(site.get(f"start-{version}-1.html"), version)

    stops, trips, line_excluded = {}, {}, set()
    poles = {}  # (direction, place) and place: stop_id, the first one this line uses there. (place, pole): stop_id
    for direction, numbers in sorted(overview.items()):
        for number, (_, has_page) in sorted(numbers.items()):
            if not has_page:
                continue
            name = f"rozklad-{version}-{number}-{direction}.html"
            stop = parse_stop_page(site.get(name), name, settings)
            marker = locate(stop, by_pole, by_place)
            stop_id = marker["id_s"]
            stops[stop_id] = stop_row(marker, stop["name"])
            poles.setdefault((direction, stop["place"]), stop_id)
            poles.setdefault(stop["place"], stop_id)
            line_excluded |= stop["excluded"]
            for trip, service, clock, excluded, changes in stop["departures"]:
                entry = trips.setdefault((direction, trip), {"service": service, "excluded": [], "changes": set(),
                                                             "first": number, "departures": defaultdict(list)})
                if entry["service"] != service:
                    raise ScrapeError(f"{name}: trip {trip} is both {entry['service']} and {service}")
                entry["excluded"].append(excluded)
                entry["changes"] |= changes
                entry["departures"][clock].append((stop["place"], stop["pole"], stop_id))

    names = {row["stop_name"]: stop_id for stop_id, row in stops.items()}
    for (direction, trip), entry in sorted(trips.items()):
        entry["excluded"] = whole_trip_excluded(entry, f"{version} direction {direction} trip {trip}") | line_excluded
        page = f"kurs-{version}-{direction}-{trip}.html"
        url = f"kurs.php?kat={version}&kier={direction}&nr={entry['first']}&kurs={trip}&a=1"
        listed = {name for name, _ in overview[direction].values()}
        times = []
        for place, pole, name, clock in parse_trip_page(site.get(page, url=url), page):
            stop_id = take_departure(entry["departures"][clock], place, pole)
            if stop_id is not None:
                pass
            elif name not in listed:
                raise ScrapeError(f"{page}: stop {name} is not on the line")
            elif pole:  # The bus only arrives here
                stop_id = poles.get((place, pole))
                if stop_id is None:
                    marker = locate({"place": place, "pole": pole, "name": name}, by_pole, by_place)
                    stop_id = poles[place, pole] = marker["id_s"]
                    stops.setdefault(stop_id, stop_row(marker, name))
            else:  # The same, but nothing tells the pole
                stop_id = (poles.get((direction, place)) or poles.get(place)
                           or names.get(name.removesuffix(" (p.)")))  # Arrival before a longer stay
                if stop_id is None:
                    marker = locate({"place": place, "pole": "", "name": name}, by_pole, by_place)
                    stop_id = poles[place] = marker["id_s"]
                    stops[stop_id] = stop_row(marker, name)
            times.append((stop_id, clock))
        if any(entry["departures"].values()):
            raise ScrapeError(f"{page}: trip page does not match the stop pages")
        entry["times"] = to_seconds(times, f"{version} direction {direction} trip {trip}")
        for _, _, stop in entry["changes"]:
            if stop not in {row["stop_name"] for row in stops.values()}:
                raise ScrapeError(f"{version}: footnote names an unknown stop {stop!r}")
    return stops, trips


def take_departure(departures, place, pole):
    """Remove the departure from a stop and return its stop_id, or None if there is none.

    The two kinds of pages can give a place different IDs, but its pole number is the same."""
    match = next((d for d in departures if d[0] == place), None)
    if match is None and pole:
        match = next((d for d in departures if d[1] == pole), None)
    if match is None:
        return None
    departures.remove(match)
    return match[2]


def whole_trip_excluded(entry, label):
    """Combine the excluded days found at the stops of a trip.

    A trip that ends early on some days is marked as not running at later stops."""
    everywhere = set.intersection(*entry["excluded"])
    partly = set.union(*entry["excluded"]) - everywhere
    ends_early = {key for keys, action, _ in entry["changes"] if action == "end" for key in keys}
    if partly - ends_early:
        raise ScrapeError(f"{label}: stops disagree about {sorted(partly - ends_early)}")
    return everywhere


def variants(trip, stops):
    """Yield (excluded, only, times) for a trip and for the days on which it changes.

    The trip runs on the days of its service that match no key in excluded and,
    unless only is None, some key in only."""
    changed = []
    for keys, action, stop in sorted(trip["changes"], key=lambda c: (sorted(c[0]), *c[1:])):
        at = [i for i, (_, stop_id, _) in enumerate(trip["times"]) if stops[stop_id]["stop_name"] == stop]
        if action == "end":
            if not at or at[0] == 0:
                raise ScrapeError(f"a trip cannot be shortened to {stop}")
            changed.append((keys, trip["times"][:at[0] + 1]))
        elif at:
            changed.append((keys, [t for i, t in enumerate(trip["times"]) if i not in at]))
    if any(a[0] & b[0] for i, a in enumerate(changed) for b in changed[:i]):
        raise ScrapeError("a trip has two changes on the same day")
    yield trip["excluded"].union(*(keys for keys, _ in changed)), None, trip["times"]
    for keys, times in changed:
        yield trip["excluded"], keys, times


def avoid_closed_stops(times, closures):
    """Move calls at closed stops to the stop that buses use instead. Leave them out if there is
    none, or if the trip calls there right before or after anyway.

    closures: {stop_id: Closure} for the line of the trip."""
    result = []
    for i, (number, stop_id, seconds) in enumerate(times):
        if closure := closures.get(stop_id):
            stop_id = not result and closure.instead_at_start or closure.instead
            neighbours = {call[1] for call in result[-1:] + times[i + 1:i + 2]}
            if stop_id is None or neighbours & {closure.instead, closure.instead_at_start}:
                continue
        result.append((number, stop_id, seconds))
    return result


def to_seconds(times, label):
    """Convert [(stop_id, clock)] to [(sequence, stop_id, seconds)], continuing past midnight."""
    result, previous = [], None
    for number, (stop_id, clock) in enumerate(times, 1):
        hours, minutes = map(int, clock.split(":"))
        seconds = hours * 3600 + minutes * 60
        if previous is not None and seconds < previous:
            seconds += 24 * 3600
            if seconds - previous > 6 * 3600:
                raise ScrapeError(f"{label}: times go backwards at stop {number} ({clock})")
        result.append((number, stop_id, seconds))
        previous = seconds
    if len(result) < 2:
        raise ScrapeError(f"{label}: only {len(result)} stop")
    return result


def clock(seconds):
    return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:00"


def service_dates(service, first_day, last_day, excluded, only, voivodeship):
    days = (first_day + timedelta(days=n) for n in range((last_day - first_day).days + 1))
    return [day for day in days if runs_on(service, day, voivodeship) and not matches(excluded, day)
            and (only is None or matches(only, day))]


def validity_periods(site, timetables):
    """Return {version: (first day, last day)}, limited to the school years we know.

    A timetable ends when the next one of its line starts, or earlier if it says so."""
    starts, ends = {}, {}
    for timetable in timetables:
        version, name = timetable.version, f"start-{timetable.version}-1.html"
        start, end = parse_validity(site.get(name), version)
        if end and end < date.today() + timedelta(days=RECHECK_DAYS):  # It may have been extended
            start, end = parse_validity(site.get(name, versioned=False), version)
        # The front page comes first: a timetable that returns after a diversion keeps its old version
        starts[version] = timetable.valid_from or start or date.fromisoformat(version.split("_")[1])
        ends[version] = min(end or date.max, SCHOOL_YEARS[-1]["end"])

    periods = {}
    for timetable in timetables:
        version = timetable.version
        others = [starts[t.version] for t in timetables if t.line == timetable.line and t != timetable]
        if starts[version] in others:
            raise ScrapeError(f"line {timetable.line} has two timetables that start on {starts[version]}")
        following = min((day for day in others if day > starts[version]), default=date.max)
        periods[version] = (max(starts[version], SCHOOL_YEARS[0]["start"]),
                            min(ends[version], following - timedelta(days=1)))
    return periods


# --- Output -----------------------------------------------------------------

def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print(f"  {path.name}: {len(rows)} rows")


def numbers_first(name):
    """Numbers first, by value."""
    return (0, int(name), "") if name.isdecimal() else (1, 0, name)


def build_feed(site, settings, wanted, gtfs_dir):
    timetables = parse_index(site.get("index.html", versioned=False, url=""))
    if wanted:
        timetables = [t for t in timetables if t.line in wanted]
        missing = wanted - {t.line for t in timetables}
        if missing:
            raise ScrapeError(f"lines not found: {sorted(missing)}")
    if not timetables:
        raise ScrapeError("no lines found")
    codes = {t.version.split("_")[0]: t.line for t in timetables}
    if len(codes) != len(set(codes.values())):
        raise ScrapeError("two lines have codes that differ only in leading zeros")
    periods = validity_periods(site, timetables)
    by_pole, by_place = load_poles(site.get("mapa.html", versioned=False), settings.poles, settings.positions)
    markers = {marker["id_s"]: marker for place in by_place.values() for marker in place}
    for closure in settings.closed_stops:
        for stop_id in {closure.instead, closure.instead_at_start} - {None}:
            if stop_id not in markers:
                raise ScrapeError(f"stop {stop_id} is not on the map, but closed_stops needs it")
        for stop_id in closure.stop_ids:
            if stop_id not in markers:
                print(f"  Stop {stop_id} is not on the map: check closed_stops")

    stops, routes, trip_rows, time_rows, services = {}, {}, [], [], {}
    problems = []
    for timetable in timetables:
        version, line = timetable.version, timetable.line
        first_day, last_day = periods[version]
        try:
            line_stops, trips = scrape_line(site, version, settings, by_pole, by_place)
            if not trips:
                raise ScrapeError(f"{version}: no trips")
        except ScrapeError as e:  # Check the other lines too, to report every problem at once
            print(f"Line {line} ({version}): {e}")
            problems.append(line)
            continue
        print(f"Line {line} ({version}): {len(trips)} trips, {len(line_stops)} stops")
        if last_day < first_day:
            print(f"  Not used, it ended on {last_day}")
            continue
        stops.update(line_stops)
        routes[line] = {"route_id": line, "agency_id": settings.agency_id, "route_short_name": timetable.name,
                        "route_long_name": f"Linia {timetable.name}", "route_type": "3"}
        closures = {stop_id: closure for closure in settings.closed_stops if line not in closure.except_lines
                    for stop_id in closure.stop_ids}
        for (direction, number), trip in sorted(trips.items()):
            for excluded, only, times in variants(trip, stops):
                times = avoid_closed_stops(times, closures)
                if len(times) < 2:
                    raise ScrapeError(f"{version} direction {direction} trip {number}: too many stops are closed")
                for _, stop_id, _ in times:
                    if stop_id not in stops:
                        stops[stop_id] = stop_row(markers[stop_id], markers[stop_id]["name"])
                keys = [f"x{key}" for key in sorted(excluded)] + [f"only{key}" for key in sorted(only or ())]
                until = [f"to{last_day:%Y%m%d}"] if last_day < SCHOOL_YEARS[-1]["end"] else []
                service_id = "-".join([trip["service"], f"{first_day:%Y%m%d}", *until, *keys])
                if service_id not in services:
                    services[service_id] = service_dates(
                        trip["service"], first_day, last_day, excluded, only, settings.voivodeship)
                trip_id = "-".join([version, str(direction), str(number), *sorted(only or ())])
                if not services[service_id]:
                    if only is None:
                        print(f"  Trip {trip_id} never runs ({service_id})")
                    continue
                trip_rows.append({"route_id": line, "service_id": service_id, "trip_id": trip_id,
                                  "trip_headsign": stops[times[-1][1]]["stop_name"],
                                  "direction_id": str(direction - 1) if direction <= 2 else ""})
                time_rows += [{"trip_id": trip_id, "arrival_time": clock(s), "departure_time": clock(s),
                               "stop_id": stop_id, "stop_sequence": str(n)} for n, stop_id, s in times]

    if problems:
        raise ScrapeError(f"no feed written, problems with lines: {', '.join(problems)}")

    used = {row["stop_id"] for row in time_rows}
    for stop_id in {stop_id for closure in settings.closed_stops for stop_id in closure.stop_ids} - used:
        stops.pop(stop_id, None)
    date_rows = [{"service_id": service_id, "date": f"{day:%Y%m%d}", "exception_type": "1"}
                 for service_id, days in sorted(services.items()) for day in days]

    print(f"Writing GTFS files to {gtfs_dir}")
    gtfs_dir.mkdir(parents=True, exist_ok=True)
    write_csv(gtfs_dir / "agency.txt", [{
        "agency_id": settings.agency_id, "agency_name": settings.agency_name, "agency_url": settings.url,
        "agency_timezone": "Europe/Warsaw", "agency_lang": "pl"}])
    write_csv(gtfs_dir / "stops.txt", [stops[k] for k in sorted(stops, key=numbers_first)])
    write_csv(gtfs_dir / "routes.txt", [routes[k] for k in sorted(routes, key=numbers_first)])
    write_csv(gtfs_dir / "trips.txt", trip_rows)
    write_csv(gtfs_dir / "stop_times.txt", time_rows)
    write_csv(gtfs_dir / "calendar_dates.txt", date_rows)
    write_csv(gtfs_dir / "feed_info.txt", [{
        "feed_publisher_name": "GTFS Proxies (unofficial)",
        "feed_publisher_url": settings.publisher_url,
        "feed_lang": "pl",
        "feed_start_date": min(r["date"] for r in date_rows),
        "feed_end_date": max(r["date"] for r in date_rows),
        "feed_version": max(t.version.split("_")[1] for t in timetables)}])


def main():
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("settings", type=Path, help="TOML file about the site")
    parser.add_argument("work_dir", type=Path, help="directory for cache/ and gtfs/")
    parser.add_argument("--lines", help="comma-separated line codes without leading zeros (default: all)")
    parser.add_argument("--offline", action="store_true", help="use cached pages only")
    parser.add_argument("--max-minutes", type=float, help="stop downloading after this time")
    args = parser.parse_args()

    days_left = (SCHOOL_YEARS[-1]["end"] - date.today()).days
    if days_left < MIN_DAYS_LEFT:
        sys.exit(f"ERROR: the school years end in {days_left} days, add the next one")

    try:
        settings = Settings.load(args.settings)
        site = Site(settings.url, args.work_dir / "cache", offline=args.offline, max_minutes=args.max_minutes)
        build_feed(site, settings, set(args.lines.split(",")) if args.lines else set(), args.work_dir / "gtfs")
    except (SettingsError, ScrapeError, FetchError) as e:
        sys.exit(f"ERROR: {e}")
    print(f"Done, {len(site.fetched)} pages downloaded")


if __name__ == "__main__":
    main()
