# AGENTS.md

One script that turns a Trasownik timetable site into a GTFS feed. Read `README.md` first.

## Rules
- Never guess. Anything the parser does not recognise is an error, and no feed is written.
- Count what was read against what is on the page, so that nothing is skipped without an error.
- What differs between sites belongs in the settings file of the feed, not in the code. Add an
  option only when a site needs it.
- Keep `trasownik.py` one file without dependencies: feeds download it by version and checksum.
- Keep the output deterministic: the same pages give the same feed, byte for byte.
- Keep the 10 seconds between requests, and never run two crawls at the same time. Work with
  saved pages and `--offline` wherever possible.
- Do not put the name of a project or a person in the User-Agent.
- Never move a tag or replace a released file.

## Before committing
Run `python3 -m unittest discover tests`. The tests use small made-up pages with the markup of the
real sites. Add one for every new kind of markup or wording.

After any change to the script, also build Jedźmy Razem from its saved pages and compare the
result with the previous version (see "To make a release" in `README.md`). Explain every difference.
