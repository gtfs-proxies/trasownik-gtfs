# trasownik-gtfs

Builds a GTFS feed from a timetable site that runs on Trasownik, software that many Polish bus operators use. The sites publish no GTFS.

It was written for [Jedźmy Razem](https://github.com/gtfs-proxies/24-Jedzmy-Razem). Each feed repository downloads one released version of `trasownik.py` and keeps the settings of its own site.

## Usage

Python 3.11 or newer is enough, there are no other dependencies.

```bash
python3 trasownik.py trasownik.toml /tmp/test               # all lines, into /tmp/test/gtfs
python3 trasownik.py --lines 1,4 trasownik.toml /tmp/test   # some lines
python3 trasownik.py --offline trasownik.toml /tmp/test     # saved pages only
```

`--lines` takes the line codes from the addresses on the front page, without leading zeros: `start-CH07_20240102-1.html` is line `CH07`, and `start-007_20260101-1.html` is line `7`.

The sites ask for 10 seconds between requests. Pages are saved in `/tmp/test/cache`, and a line is only downloaded again when it gets a new timetable. A first run takes many hours: Jedźmy Razem has 58 lines and 4,504 pages, and took 12.5 hours. Later runs mostly need two requests. With `--max-minutes 60` a run stops after an hour, and the next one continues.

## Settings

```toml
url = "http://jedzmyrazem.trasownik.net"
voivodeship = "24"  # TERYT code, decides when the winter holidays are
publisher_url = "https://github.com/gtfs-proxies/24-Jedzmy-Razem"
agency_id = "JR"
agency_name = "Jedźmy Razem"

# Optional: footnotes that do not change when a trip runs, as regular expressions that match
# their beginning. Notes such as "kurs przez: ..." are already known.
info_notes = ['możliwość dojazdu do ']

[day_types]
"Od poniedziałku do piątku (oprócz świąt)" = "WEEKDAY"
"Od poniedziałku do piątku - w dni nauki szkolnej" = "SCHOOL"
"Soboty - w maju i we wrześniu (oprócz świąt)" = "SATURDAY.MAYSEP"

# Optional: positions of poles that are missing from the site's stop map, by pole number
[poles]
"68" = [53.352986, 15.018783]

# Optional: positions of stops that the map shows in the wrong place, by stop_id
[positions]
"268" = [50.6226, 19.4709]

# Optional: stops that are closed although the timetables still have them, by stop_id
[[closed_stops]]
stop_ids = ["2", "255"]
instead = "4"           # Without this, the calls are left out
instead_at_start = "3"  # Where a trip starts, if that is another stop
except_lines = ["281"]  # Line codes that still stop there
```

Every heading above the departures of a stop needs a line in `day_types`. All settings that are not marked as optional are required. [examples/24-Jedzmy-Razem.toml](examples/24-Jedzmy-Razem.toml) is a complete file.

| Kind | Days |
| --- | --- |
| `SCHOOL`, `NONSCHOOL` | Monday to Friday with and without school, without public holidays |
| `WEEKDAY` | Both of these |
| `SATURDAY` | Saturdays, without public holidays |
| `SUNDAY` | Sundays and public holidays |
| `TRADING`, `NONTRADING` | Sundays on which shops may open, and all other Sundays and public holidays |
| `WEEKEND` | `SATURDAY` and `SUNDAY` |
| `SATURDAY+TRADING` | `SATURDAY` and `TRADING` |

A kind can be limited to a season: `.TERM` and `.VACATION` (without and only in the summer holidays), `.OCTAPR` (October to April), `.MAYSEP` (May and September) and `.JUNAUG` (June to August).

## How it works

The stops and times of a trip come from its own page. The stop pages add the days on which it runs, its footnotes and the pole at each stop. Every trip is read from both, and they must agree.

If the script finds anything it does not recognise, such as a new footnote or day type, it lists the lines with problems and writes no feed. The last published feed then stays in place.

- **Several timetables for one line:** a timetable ends when the next one of its line starts, or on its own last day if it has one. The first day comes from the front page if it is given there, because a timetable that returns after a diversion keeps its old date in the address.
- **Poles with a new ID:** some sites use two internal IDs for one stop, and the map has only one of them. The pole is then found by its number, if the first word of the name is also the same. A pole that is not on the map at all needs a position in the settings, and gets the `stop_id` `pole-<number>`.
- **Closed stops:** a call moves to the stop in `instead` at the same time. It is left out if the trip calls there right before or after anyway. The site's notices about closures are not read, so remove the setting by hand when a stop opens again.
- **Misplaced stops:** the script reports how far it moves each stop. If that is less than 200 m, the map may have been corrected, and the setting is no longer needed.
- **Extended timetables:** the last day is read again when it is less than 14 days away.
- **Lines with the same number:** an operator can have several lines `7` in different towns. `route_id` is therefore the line code (`B07`, `CH07`), and `route_short_name` is the number that passengers see.

## A new site

1. Write the settings. Take the day types from a few stop pages.
2. Try one or two small lines with `--lines`. For each line, the script reports the first day type or footnote that it does not know.
3. Before adding a footnote to `info_notes`, make sure that it does not change on which days or to which stops the trip runs. If it does, `parse_note` must learn it.
4. Sites on the same server share its limit, so never crawl two of them at the same time. Jedźmy Razem, Gryf, Argos, Wieluń and Żory are on one server.

So far, Jedźmy Razem and Stargard have been built in full. For Gryf, Argos, Wieluń, Żory and Płock, the script has read the front page and one or two pages of each other kind.

## Maintenance

**Every spring**, add the next school year to `SCHOOL_YEARS` and make a release. The dates are on the site of the education ministry, and those of the winter holidays depend on the voivodeship. Remove a year when its dates are no longer needed. The script stops working 14 days before the last year ends.

To make a release:

1. Build Jedźmy Razem from its saved pages, which are in the draft release `page-cache` of its repository. Compare the result with the feed that the previous version builds from the same pages.
2. Change `__version__` in `trasownik.py`, commit, and push a tag with the same number, such as `v0.1.0`. The release workflow runs the tests and publishes the script with its SHA-256 checksum.
3. Change the version and the checksum in `download.sh` of each feed repository.

## Limitations

- Changes made on a site without a new timetable date are not noticed, apart from the last day.
- Where a site does not say which of several poles a bus uses, the feed uses one of them.
- There are no fares and no route shapes. [gtfs-feed-builder](https://github.com/gtfs-proxies/gtfs-feed-builder) can add shapes from OpenStreetMap.
