# Contributing

Thanks for helping! A few rules keep this project safe to host publicly.

## Never attach car or logo files

Do **not** attach to issues or pull requests:

- `station_logos.img` or any other image from a head unit,
- `fm_station_logo.db` / `dab_station_logo.db`,
- station logo files (PNG) or screenshots where real station logos are readable,
- firmware files, `Version.inf` dumps, VINs, or anything that identifies your car.

These belong to Ford, to broadcasters or to you. The `.gitignore` already blocks the
usual file names — please don't force-add them. If a bug needs a reproduction, describe
the steps and paste the log output (`sync_log.txt`) instead; anonymise station IDs if
you prefer.

## Reporting a bug

Include:

- your operating system and Python version (or the release package you used),
- what you did, what you expected, what happened,
- the relevant part of `sync_log.txt` (run with `--debug` for more detail).

## Pull requests

- Keep changes focused; one topic per PR.
- New UI text goes into **both** `lang/en.yaml` and `lang/pl.yaml` (see `docs/I18N.md`).
- Data-source plugins: see `docs/SOURCES.md`. A plugin must not ship scraped data or logos.
- Device-side code (`qnx6fs.py`, `ford_db.py`, `usb_package.py`) affects what gets written
  to a car — describe how you tested it (round-trip build, kernel mount, a real car).
- For larger changes, open an issue first and describe the plan (what changes, why, how you will test it).

## Tests

`python -m unittest discover -s tests` runs everything that needs no outside data (CI runs it on
Linux, Windows and macOS). Two groups run only on your own computer and are skipped otherwise, because
they need data that must not be published (a car's files and a recording of a real source):

- `tests/test_fulldata.py` — every `auto_update.py` mode over a real car set and a recorded real
  RadioPolska run (offline, ~3 min): `audit.py` rules, "overwrite never changes a file other rows show",
  a second run changes nothing, broken source rows and pictures, Ctrl+C and a re-run.
- `tests/test_upgrade.py` — the code of an older release (git tag) fills a data directory, then this
  version takes it over.

Set them up once: put a car set (`station_logos.img` + both DBs) under `inputs/` and record a run:
`python -m tests.replay record inputs/_fulldata/http --load inputs/<your set>` (one polite update,
~10 min). Paths: `LU_FULLDATA`, `LU_FULLSET`, `LU_PUBLIC_REPO`. Write tests as **invariants** that must hold
for every row (see `audit.py`), not only for a few hand-picked examples: a small sample once hid a
bug that only shows when two stations share a PI code.

By contributing you agree that your contribution is licensed under the MIT license of this project.
