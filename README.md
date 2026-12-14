# Aussie Weather

<img src="docs/icon.png" alt="" width="96" align="right">

A KDE Plasma 6 panel widget for Australian weather, sourced from the Bureau
of Meteorology's public API: current conditions, hourly and 7-day forecasts,
UV index, severe weather warnings with their maps, and an animated rain
radar loop, for as many places as you like to switch between.

**[KDE Store](https://store.kde.org/p/2362509)** ·
[Releases](https://github.com/hamsolodev/plasma-aussieweather/releases) ·
[Website](https://hamsolodev.github.io/plasma-aussieweather/) ·
[Changelog](CHANGELOG.md) ·
[Report a problem](https://github.com/hamsolodev/plasma-aussieweather/issues)

> **Unofficial client.** This widget is not affiliated with or endorsed by
> the Australian Bureau of Meteorology. Weather data © Australian Bureau of
> Meteorology. The widget identifies itself to BoM's API with a versioned
> User-Agent and polls every 10 minutes at most often; a failed poll is
> retried after 5 seconds, doubling, at most six times.

## Screenshots

| Weather | Radar | Warnings |
| --- | --- | --- |
| ![Weather tab](docs/screenshots/light-weather.png) | ![Radar tab](docs/screenshots/light-radar.png) | ![Warnings tab](docs/screenshots/light-warnings.png) |
| ![Weather tab, dark](docs/screenshots/dark-weather.png) | ![Radar tab, dark](docs/screenshots/dark-radar.png) | ![Warnings tab, dark](docs/screenshots/dark-warnings.png) |

In the panel, with a badge counting the warnings in force:
<img src="docs/screenshots/light-panel.png" alt="Panel, light: a rain icon with a warning badge, and 17°C" width="72">
<img src="docs/screenshots/dark-panel.png" alt="Panel, dark: the same on a dark panel" width="72">

Live BoM data for Seaford VIC and the Melbourne radar, taken with
`scripts/docs-screenshots.sh`.

## Features

- **Panel:** condition icon (day/night switches at actual sunset/sunrise,
  to the minute) and the current temperature, with a badge counting the
  warnings in force; the temperature dims once the data is out of date,
  and the tooltip then says when it last updated and what went wrong
- **Weather tab:** current conditions with feels-like, wind/gusts, humidity
  and rain since 9 am; next 8 hours
  (hover an hour for feels-like, wind, humidity, UV and rain detail); 7-day
  forecast (hover a day for the meteorologist's extended text); today's
  extended forecast; UV index with category colouring; sunrise/sunset times
  (hover them for tomorrow's) and moon phase (a moon replaces the UV
  reading at night)
- **Radar tab:** animated rain radar composited from BoM's transparency
  layers, with a frame counter and quick station/range switching — the
  place's own station stays the sticky default. Nothing radar-related is
  fetched unless the tab is on screen
- **Places:** save several places (home, school, work…) and switch between
  them by clicking the place's name at the bottom of the popup; each keeps
  its own radar station and range
- **Warnings tab:** appears only while warnings are in force for the place
  (cancelled and expired ones are left out); the full warning text with its
  links, and its maps, in a scrollable list, plus a banner on the Weather
  tab
- **Radar stations:** all 69 active BoM radar sites, enumerated with their
  available ranges (512/256/128/64 km), selectable by name — no product IDs
  to look up

## Install

**From the KDE Store:** right-click your panel → *Add Widgets* → *Get New
Widgets* → search "Aussie Weather", or see its
[store page](https://store.kde.org/p/2362509).

**From a release package:** download the `.plasmoid` from the
[latest release](https://github.com/hamsolodev/plasma-aussieweather/releases/latest),
check it against the release's `SHA256SUMS`, then:

```sh
kpackagetool6 --type Plasma/Applet --install net.tropism.plasma.aussieweather-<version>.plasmoid
# or, if already installed:
kpackagetool6 --type Plasma/Applet --upgrade net.tropism.plasma.aussieweather-<version>.plasmoid
```

**From source:**

```sh
git clone https://github.com/hamsolodev/plasma-aussieweather.git
cd plasma-aussieweather
kpackagetool6 --type Plasma/Applet --install "$(scripts/package.sh)"
```

`scripts/package.sh` needs `zip`, and `msgfmt` (gettext) once translations
exist; it prints the path of the `.plasmoid` it builds.

After installing or upgrading, log out and back in to load the new
version into a panel that is already running.

### Runtime requirement

`python3`, version 3.11 or newer, must be on `PATH`. The widget fetches BoM
API data and the radar frame list with two small Python scripts in
`contents/code/` (standard library only; no third-party Python packages
needed).

Warning maps are saved as PNG files under
`~/.cache/net.tropism.plasma.aussieweather/warnings/` (or under
`$XDG_CACHE_HOME`), one directory per location, while their warnings are
current. BoM's slower-changing answers (forecasts, place details, sunrise
and sunset) are kept beside them, in `responses/`, until they are due
again, so that each poll asks BoM for little more than the latest
observations and warnings. They are removed once no current warning uses them, and a
location no longer shown loses its maps after a day. The cache directory
must not be writable by other users (a group of your own is fine); the
widget keeps its own directories private (mode 0700). If they cannot be
made so, the maps are not shown and the widget says why.

### What it connects to

- `api.bom.gov.au` (HTTPS): the place's observations and warnings every
  poll; its forecasts when BoM has issued new ones (about every six
  hours), and its details and sunrise and sunset once a day. This is the
  service BoM's own website uses. The widget used `api.weather.bom.gov.au`
  until BoM closed it to other clients on 9 December 2026.
- `ftp.bom.gov.au` (FTP, a file listing only) and `www.bom.gov.au`
  (HTTPS): the radar's frames and map layers, only while the Radar tab is
  on screen.

Nothing else: no analytics, and no account. The buttons that open BoM's
web pages open them in your browser.

## Configuration

- **Places** — one or more, each a location in `Suburb STATE` form
  (`Seaford VIC`, `Sydney NSW`) with its own radar station, picked by name,
  and range, which offers only what that station publishes. Pick the
  station nearest the place; smaller ranges show more detail. The marked
  place is shown; the popup switches between them too. The widget looks
  the place shown up via the BoM location search, and remembers it across
  restarts; switching to another place looks that one up.
- **Update interval** — 10–60 minutes (10-minute minimum is also enforced in
  code; BoM observations only update every ~10 minutes, so faster polling
  gains nothing).

## Troubleshooting

- **"Cannot reach BoM"** — api.bom.gov.au is unreachable from this
  machine; the widget keeps showing the last data it had, dimmed in the
  panel once it is out of date, and retries.
- **"BoM returned an error"** — BoM answered but refused the request. BoM
  occasionally blocks unusual User-Agents; the widget sends
  `net.tropism.plasma.aussieweather/<version>`.
- **"The weather script failed"** — check that `python3` runs from a
  terminal; the message carries its error.
- **"No recent radar images"** — the station has published nothing in the
  last hour, usually because it is offline for maintenance. Switch to a
  neighbouring station from the Radar tab's quick picker.
- **"Location not found"** — BoM's search found no place by that name.
  Check the spelling, or try a nearby suburb or town; BoM spells some
  names out (`Mt` and `Mount` both work).
- **Location resolves to the wrong place** — include the state suffix
  (`Springfield QLD` vs `Springfield SA`, in any case); only places in that
  state then match, and if none does the widget says the location was not
  found.

## Development

```sh
./scripts/test.sh            # Python tests of contents/code, QML tests of the helpers and model
./scripts/check-qml.py       # compile every QML file against the installed Plasma
./scripts/render.py OUTDIR   # screenshot each tab offscreen; fails on any QML warning
./scripts/check-settings.py  # drive the settings page offscreen, as a user would
./scripts/docs-screenshots.sh  # retake this README's screenshots from live BoM data
./scripts/package.sh         # build net.tropism.plasma.aussieweather-<version>.plasmoid
./scripts/make-icons.py      # remake the icon's copies after editing branding/
./translate/merge.sh         # regenerate translate/template.pot after string changes
./scripts/ruff.sh check .    # lint the Python
./scripts/ruff.sh format .   # format it
```

The tests need `python3` and Qt 6's `qmltestrunner` (Fedora:
`qt6-qtdeclarative-devel`; Debian/Ubuntu: `qt6-declarative-dev-tools` and
`qml6-module-qttest`). CI also runs the Python tests alone
(`./scripts/test.sh python`) on every Python from 3.11 to the newest release.
`check-qml.py` and `render.py` also need KDE
Plasma 6's QML modules, and `render.py` PySide6 built against the same Qt
(Fedora: `python3-pyside6`); CI runs both in a Fedora container. CI fails
if `template.pot` is out of date, or if the icon's copies were not made
from today's `branding/` sources (`make-icons.py` needs ImageMagick with
librsvg, and Pillow; its `--check` only Python). `check-settings.py` needs
what `render.py` does, with KCMUtils (Fedora: `kf6-kcmutils`).

The Python is linted and formatted by ruff, the release pinned in
`requirements-dev.txt`; `ruff.sh` installs it, hash-checked, into a venv
inside `.git` on first use. CI fails if the lint fails or a file is not
formatted. Once in each clone, turn on the pre-commit hook, which formats
the Python before each commit, and have `git blame` pass over commits that
only reformat, as GitHub's does:

```sh
git config core.hooksPath scripts/hooks
git config blame.ignoreRevsFile .git-blame-ignore-revs
```

When the hook has to format a file it stops the commit, so the change can
be looked at and staged.

This repo is also consumed as a git submodule by a private multi-widget
repo; the widget package itself is `metadata.json` + `contents/` at the repo
root.

## License

[GPL-2.0-or-later](LICENSES/GPL-2.0-or-later.txt). This project is
[REUSE](https://reuse.software/) compliant.
