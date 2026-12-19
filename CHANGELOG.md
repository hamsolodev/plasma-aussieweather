# Changelog

## 1.9.2 — 2026-12-19

Fixes
- The panel no longer dims the temperature it has just fetched, or says
  "Last updated …" when hovered: this happened after starting up, after
  updates, and after waking from sleep

## 1.9.1 — 2026-12-14

Fixes
- Upgrading from 1.8.0 without logging out no longer leaves the widget
  on "Waiting for data…" until the next login: Plasma keeps running the
  old version's display code, which now accepts the new answers

## 1.9.0 — 2026-12-14

Fixes
- Weather works again: BoM shut off the service the widget used
  (api.weather.bom.gov.au) to everything but its own website on
  9 December, so every update failed with "HTTP 403 Forbidden" (#18).
  The widget now uses api.bom.gov.au, the service BoM's website uses
- Each update asks BoM for less: forecasts are fetched again only when
  BoM issues new ones (about every six hours), and a place's details
  and sunrise and sunset once a day, so most updates ask only for the
  latest observations and warnings
- Observations come from the nearest station that reports a
  temperature; if none nearby does, the nearest station's wind is still
  shown
- A sunrise or sunset BoM leaves out is no longer shown as a time of
  day (10:00am in Sydney)

New
- Hovering today's sunrise and sunset shows tomorrow's

Changes
- Each place is looked up once more after updating: the widget now
  remembers BoM's place ID rather than the old service's geohash
- Hourly forecasts show the chance of rain for the three hours each
  hour falls in, which is what BoM now gives
- Lord Howe Island gets observations and warnings, but no forecast:
  BoM's new service has none for it

## 1.8.0 — 2026-10-24

New
- Several places, each with its own radar station: switch between them
  by clicking the place's name at the bottom of the popup (#2)
- An icon of its own, Australia under the sun, in Plasma's widget
  explorer and on the website

Fixes
- Cancelled and expired warnings no longer show as active in the badge,
  banner and Warnings tab
- Out-of-date weather is marked as such: a failed update is shown in the
  popup and tooltip, the panel temperature dims once two polls have been
  missed, and the update time carries its date when it is not today
- Errors say what went wrong (location not found, BoM refused, no
  network, or the weather script failed, e.g. without python3) instead
  of always "Cannot reach BoM"
- Forecast day names are the location's: they were a day early whenever
  the computer's time zone is behind the location's
- "Very High" UV is recognised and coloured (BoM spells it "veryhigh")
- Locations: the state can be written in any case; a state with no
  matching place is reported rather than resolving to another state;
  the other territories (OT) work
- Lord Howe, Norfolk, Christmas and Cocos Islands get weather icons
  instead of a question mark
- The hourly strip moves with the clock: "Now" follows the hour, past
  hours drop off, and half-hour time zones (SA, NT) label slots
  correctly
- The conditions line describes the current hour ("Clear" at night),
  not the day's forecast; today's forecast is picked by date
- The radar no longer shows another station's rain after a quick
  station change, reports when a station has no recent images, and
  retries while its tab is open
- Readings a station did not take are hidden instead of shown as 0;
  pressure, dew point and cloud cover, which BoM never sends, are gone
- Warnings show when they were issued and when they expire
- Times follow the locale's 12- or 24-hour clock, and the remaining
  English strings are translatable

Security
- Radar overlays are fetched over https, and nothing radar-related is
  fetched unless the radar is on screen
- Warning text is rebuilt from a tag allowlist, with its markup, nesting
  and length capped; warning maps are checked (real PNGs of sensible
  size and shape), kept as files in a private cache directory, and shown
  from there, never inside rich text
- One update can download and store only so much: responses, warnings
  and images are all capped
- Everything else from BoM or the config is shown as plain text
- The radar listing (plain FTP) is validated and bounded, replies
  included, and its server's messages are not shown
- The fetch scripts run isolated from the user's Python environment,
  and API redirects are followed only to https
- Releases run every CI check first, build with a read-only token,
  publish SHA256SUMS, and no longer use a third-party release action

## 1.7.5 — 2026-07-29

- Fix weather icons showing as a purple question mark in windy conditions. The
  BoM icon map was built from guessed descriptor names, so several values the
  API actually sends had no entry and fell through to the "unknown weather"
  placeholder — `windy` (spelt `wind` in the map), plus `clear`, `storm`,
  `dusty` and `tropical_cyclone`. `cyclone` also pointed at an icon that does
  not exist in the Breeze icon set, giving the same placeholder
- Fix the popup keeping its height after switching from a taller tab to a
  shorter one, leaving dead space below the content. Each tab pins its footer
  to the bottom with a stretching spacer, which left the popup's maximum height
  unbounded; Plasma then had no constraint pulling the popup back down. The
  maximum is now capped to the visible tab's content height while in a panel
  popup, and left unbounded on the desktop so the widget stays resizable
- Fix errors logged before the first forecast arrives, from `visible` bindings
  that read the first forecast entry without checking the list was populated

## 1.7.4 — 2026-06-27

- Fix never-collapsing whitespace on the Weather and Radar tabs when several
  warnings are active: the Warnings tab's ScrollView reported its full content
  height as implicitHeight, inflating the popup past the screen, which Plasma
  then clamped and persisted — leaving the other tabs stuck tall. The Warnings
  tab now contributes a capped height (24 grid units) and scrolls a long list
  internally, so the popup stays sized to the visible tab

## 1.7.3 — 2026-06-25

- Popup now collapses to the visible tab's content height instead of always
  sizing to the tallest tab (replaced StackLayout with ColumnLayout + visible
  bindings)
- BoM button now links to the national forecasts page (`/location/australia`)
  instead of the broken `/vic/` URL

## 1.7.2 — 2026-06-17

- Fix popup expanding to full screen height on first open: the Warnings
  tab's ScrollView was reporting its full unscrolled content height as
  implicitHeight, which StackLayout used to size the popup; suppressed with
  `implicitHeight: 0` so the popup sizes from Weather/Radar content instead,
  and the Warnings tab scrolls within that height as intended

## 1.7.1 — 2026-06-17

- Fix popup expanding to full screen height on first open; caused by
  `Layout.fillHeight` on the StackLayout creating an unconstrained height
  cycle before content implicit heights were computed

## 1.7.0 — 2026-06-17

- Warning text rendered as HTML instead of escaped plain text, preserving
  BoM formatting (paragraphs, bold headings)
- Links in warning text open in the default browser

## 1.6.4 — 2026-06-16

- Fix radar refetching on every tab switch: the "last refreshed" timestamp
  was only updated when the fetched frames differed from what was already
  loaded, so an unchanged-but-successful poll never advanced it — leaving
  the update-interval gate looking at a stale timestamp and refetching on
  every re-entry to the Radar tab

## 1.6.3 — 2026-06-16

- Radar tab refresh now respects the configured "Update interval" instead
  of refetching every time the tab is reopened; re-entering within the
  interval reuses the already-loaded frames

## 1.6.2 — 2026-06-16

- Radar tab: replaced the redundant station/range title label with a
  "time since last refresh" indicator, since the dropdowns right next to it
  already show the station and range

## 1.6.1 — 2026-06-16

- Fix extended forecast text leaving dead space when content shrinks to fewer lines

## 1.6 — 2026-06-16

- Warning badge on the panel icon shows the count of active warnings for your location
- Exponential backoff on transient poll failures after waking from sleep (5 s → 10 s → 20 s → 40 s → 80 s → 160 s); stale data stays visible during retries

## 1.5 — 2026-06-13 (first public release)

- Public metadata (website, bug tracker, author contact)
- i18n infrastructure: `template.pot`, translation build scripts, fixes to
  strings that were untranslatable (concatenation-built wind gusts, bare
  literals)
- REUSE-compliant licensing (GPL-2.0-or-later, SPDX headers throughout)
- README, changelog, and release documentation

## 1.4 — 2026-06-13

- Radar station list enumerated from BoM's published products: all 68 active
  sites with their available ranges, selectable by name in settings (replaces
  the free-text product-ID field; the old hint text had the range suffixes
  wrong — `IDR022` is Melbourne 256 km, not 64 km)
- Radar tab: loop title and quick station/range picker; quick picks revert to
  the configured station on leaving the tab
- Radar composite rendered in a centred square — never stretched at
  non-square sizes
- Frame counter on the radar loop (identifies the loop start)
- API poll interval floored at 10 minutes
- Renamed from "BoM Weather" to "Aussie Weather" (no affiliation with the
  Bureau of Meteorology)

## 1.3 — 2026-06-12

- Hourly forecast icons show a detail tooltip: feels-like, wind/gusts,
  humidity, dew point, UV, forecast rain amount
- 7-day forecast icons show the day's extended forecast text as a tooltip
- A moon replaces the UV reading at night (UV is always 0 after dark)
- Panel/current icon flips day/night at actual sunset and sunrise
  (minute precision from BoM astronomical times), not at the hour mark

## 1.2 — 2026-06-12

- Dedicated Warnings tab (appears only while warnings are current) with full
  warning text; warning banner on the Weather tab opens it
- Radar: opaque base layer fixes unreadable overlay text on dark themes;
  frames fetched only while the Radar tab is open; animation vertically
  centred
- Location geohash persisted across plasmashell restarts; immediate refresh
  on location change; refresh on wake from sleep
- Versioned User-Agent on all BoM API requests

## 1.1 — 2026-06-11

- Hourly forecast row (next 8 hours)
- Extended forecast text and UV index row
- Sunrise/sunset times and moon phase
- Night-aware icons driven by a minute-resolution clock
- Stable popup height across tab switches

## 1.0 — 2026-06-11

- Initial release: current conditions, 7-day forecast, animated rain radar
  composited from BoM transparency layers, location search, configurable
  poll interval
