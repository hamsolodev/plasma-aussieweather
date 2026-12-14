# SPDX-FileCopyrightText: 2026 Mark Hellewell <aussieweather.sandlot200@passinbox.com>
#
# SPDX-License-Identifier: GPL-2.0-or-later

import base64
import contextlib
import grp
import hashlib
import http.client
import io
import json
import os
import pathlib
import pwd
import re
import struct
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import zlib
from datetime import UTC, datetime, timedelta
from unittest import mock

from codeloader import load

poll = load("poll")


class FakeApi:
    """Stands in for poll.Api: answers API paths from a dict.

    A value that is an exception instance is raised instead of returned.
    Every path asked for is recorded in .requested.
    """

    def __init__(self, responses):
        self.responses = responses
        self.requested = []

    def _answer(self, path):
        self.requested.append(path)
        if path not in self.responses:
            raise AssertionError("unexpected API request: " + path)
        value = self.responses[path]
        if isinstance(value, Exception):
            raise value
        return value

    def json(self, path):
        return self._answer(path)

    def image(self, path):
        return self._answer(path)


# Minimal stand-ins shaped like the BoM API's responses (api.bom.gov.au/apikey/v1).
SEAFORD_VIC = {"id": "o2605736537", "type": "place", "name": "Seaford", "state": "VIC"}
SEAFORD_SA = {"id": "o158297281", "type": "place", "name": "Seaford", "state": "SA"}
PLACE = SEAFORD_VIC["id"]
NOW = datetime(2026, 10, 24, 1, 0, tzinfo=UTC)
TZ = "Australia/Melbourne"
# Where warning images go in tests that do not look at them.
_IMAGE_DIR = tempfile.TemporaryDirectory()
IMAGE_DIR = pathlib.Path(_IMAGE_DIR.name)


def tearDownModule():
    _IMAGE_DIR.cleanup()


class Paths:
    """The API paths a poll of PLACE asks for."""

    @staticmethod
    def search(name):
        return poll.path_with("/locations/places/autocomplete", name=name, limit=20)

    @staticmethod
    def details(place_id=PLACE):
        return poll.path_with(
            "/locations/places/details/place/" + place_id,
            filter=poll.STATION_FILTER,
            radius=poll.STATION_RADIUS,
            nearby_limit=poll.MAX_STATIONS,
        )

    astro = "/forecasts/astro/145.138448/-38.104831"
    texts = poll.path_with("/forecasts/texts", aac="VIC_PT023", timezone=TZ)
    warnings = poll.path_with("/warnings/list", area_type="coordinate", area_code="145.13,-38.10")

    @staticmethod
    def grid(kind):
        return poll.path_with(f"/forecasts/{kind}/556/138", timezone=TZ)

    @staticmethod
    def observations(station):
        return poll.path_with(
            f"/observations/latest/{station}/atm/surf_air", include_qc_results="false"
        )

    @staticmethod
    def warning(wid):
        return "/warnings/warning/" + wid


def details(grid=(556, 138), stations=("86371",), precis="VIC_PT023"):
    def station(sid, distance):
        return {"id": sid, "name": "Station " + sid, "distance": distance}

    return {
        "place": {
            "coordinate": {"longitude": 145.138448, "latitude": -38.104831},
            "gridcells": {"forecast": {"x": grid[0], "y": grid[1]}},
            "timezone": TZ,
            "location_hierarchy": {
                "precis_fcst": {"aac": precis},
                "nearest": station(stations[0], 5213.2),
                "nearby": [station(s, 6000.0 + i) for i, s in enumerate(stations[1:])],
            },
        }
    }


def observation(temp=17.2, at="2026-10-24T00:50:00Z"):
    return {
        "stn": {"identity": {"bom_stn_name": "Frankston (Ballam Park)"}},
        "obs": {
            "datetime_utc": at,
            "temp": {"dry_bulb_1min_cel": temp, "apparent_1min_cel": 15.1, "rel_hum_percent": 80.0},
            "wind": {"speed_10m_mps": 3.056, "dirn_10m_ord": "SSE", "gust_speed_10m_mps": 6.173},
            "precip": {"since_0900lct_total_mm": 0.4},
        },
    }


def day(n):
    """The daily forecast's entry for 2026-10-(23 + n), local time."""
    return f"2026-10-{23 + n}T13:00:00Z"


# When BoM will next issue each forecast.
NEXT_ISSUE = {"issue_time_next_utc": "2026-10-24T07:00:00Z"}
DAILY = {
    "meta": NEXT_ISSUE,
    "fcst": {
        "daily": [
            {
                "date_utc": day(n),
                "atm": {
                    "surf_air": {
                        "temp_max_cel": 22.5,
                        "temp_min_cel": 12.2,
                        "precip": {"any_probability_percent": 7.4},
                        "weather": {"icon_code": 3},
                        "radiation": {"uv_clear_sky_max_code": 9.6},
                    }
                },
            }
            for n in range(9)
        ]
    },
}
TEXTS = {
    "meta": NEXT_ISSUE,
    "fcst": {
        "daily": [
            {
                "date_utc": day(1),
                "atm": {
                    "surf_air": {
                        "weather": {"precis_text": "Mostly sunny.", "locality_text": "Light winds."}
                    }
                },
            }
        ]
    },
}
ASTRO = {
    "fcst": {
        "daily": [
            {
                "date_utc": day(n),
                "astro": {
                    "sunrise_utc": f"2026-10-{23 + n}T19:30:00Z",
                    "sunset_utc": f"2026-10-{24 + n}T08:40:00Z",
                },
            }
            for n in range(3)
        ]
    }
}


def hourly(hours=24):
    """The 1hourly forecast from 2026-10-24T00:00Z, HOURS of it."""
    start = datetime(2026, 10, 24, 0, tzinfo=UTC)
    times = [(start + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ") for h in range(hours)]
    return {
        "meta": NEXT_ISSUE,
        "fcst": [
            {
                "date_utc": day(0),
                "1hourly": [
                    {
                        "time_utc": t,
                        "atm": {
                            "surf_air": {
                                "temp_cel": 15.0,
                                "temp_apparent_cel": 13.7,
                                "temp_dew_pt_cel": 12.4,
                                "hum_relative_percent": 84.5,
                                "wind": {
                                    "dirn_10m_deg_t": 147.7,
                                    "speed_10m_avg_mps": 3.056,
                                    "gust_speed_10m_max_mps": 6.173,
                                },
                                "radiation": {"uv_clear_sky_code": 4.4},
                            }
                        },
                    }
                    for t in times
                ],
            }
        ],
    }


def three_hourly():
    """The 3hourly forecast from 2026-10-24T00:00Z, a day of it: rain
    likely from 09:00."""
    start = datetime(2026, 10, 24, 0, tzinfo=UTC)

    def stamp(h):
        return (start + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")

    return {
        "meta": NEXT_ISSUE,
        "fcst": [
            {
                "3hourly": [
                    {
                        "start_time_utc": stamp(h),
                        "end_time_utc": stamp(h + 3),
                        "atm": {
                            "surf_air": {
                                "precip": {"precip_any_probability_percent": 80 if h >= 9 else 5},
                                "weather": {"icon_code": 12 if h >= 9 else 1},
                            }
                        },
                    }
                    for h in range(0, 24, 3)
                ]
            }
        ],
    }


def place_api(warnings=(), warning_details=None, **overrides):
    """A FakeApi serving one place's endpoints. OVERRIDES are by path."""
    responses = {
        Paths.details(): details(),
        Paths.astro: ASTRO,
        Paths.observations("86371"): observation(),
        Paths.grid("daily"): DAILY,
        Paths.texts: TEXTS,
        Paths.grid("1hourly"): hourly(),
        Paths.grid("3hourly"): three_hourly(),
        Paths.warnings: {"warnings": list(warnings)},
    }
    for wid, detail in (warning_details or {}).items():
        responses[Paths.warning(wid)] = {"warning": detail}
    responses.update(overrides)
    return FakeApi(responses)


def http_error(code):
    return urllib.error.HTTPError("https://api.example/x", code, f"status {code}", {}, io.BytesIO())


def run_main(api, place_id, query):
    """poll.main's JSON output, with API calls answered by API and nothing
    kept between runs."""
    out = io.StringIO()
    with (
        tempfile.TemporaryDirectory() as cache,
        mock.patch.object(poll, "make_api", lambda version: api),
        mock.patch.dict(os.environ, {"XDG_CACHE_HOME": cache}),
        contextlib.redirect_stdout(out),
    ):
        poll.main(["poll.py", "1.8.0", place_id, query])
    return json.loads(out.getvalue())


class ResponseSizeTest(unittest.TestCase):
    def test_oversized_response_is_refused(self):
        class Opener:
            def open(self, request, timeout):
                return io.BytesIO(b" " * (poll.MAX_RESPONSE + 1))

        with mock.patch.object(poll.urllib.request, "build_opener", lambda *handlers: Opener()):
            api = poll.make_api("1.8.0")
            with self.assertRaises(poll.Failure) as caught:
                api.json(Paths.observations("86371"))
        self.assertEqual(caught.exception.kind, "bad_response")

    def test_requests_name_the_widget_and_nothing_else(self):
        # BoM is asked as the widget: no browser's User-Agent, Origin or
        # Referer.
        seen = []

        class Opener:
            def open(self, request, timeout):
                seen.append(request)
                return io.BytesIO(b"{}")

        with mock.patch.object(poll.urllib.request, "build_opener", lambda *handlers: Opener()):
            poll.make_api("1.8.0").json("/x")
        [request] = seen
        self.assertEqual(request.full_url, "https://api.bom.gov.au/apikey/v1/x")
        self.assertEqual(
            dict(request.header_items()),
            {"User-agent": "net.tropism.plasma.aussieweather/1.8.0", "Accept": "application/json"},
        )


class RedirectTest(unittest.TestCase):
    def setUp(self):
        self.handler = poll.HttpsOnlyRedirects()
        self.request = urllib.request.Request("https://api.bom.gov.au/apikey/v1/x")

    def test_https_redirect_is_followed(self):
        followed = self.handler.redirect_request(
            self.request, None, 302, "Found", {}, "https://api.bom.gov.au/apikey/v1/y"
        )
        self.assertEqual(followed.full_url, "https://api.bom.gov.au/apikey/v1/y")

    def test_redirect_off_https_is_refused(self):
        for target in ("http://api.bom.gov.au/apikey/v1/y", "ftp://x/y", "file:///etc/passwd"):
            with self.assertRaises(urllib.error.HTTPError, msg=target) as caught:
                self.handler.redirect_request(self.request, None, 302, "Found", {}, target)
            caught.exception.close()


class SplitStateTest(unittest.TestCase):
    def test_state_suffix_in_any_case(self):
        self.assertEqual(poll.split_state("Seaford VIC"), ("Seaford", "VIC"))
        self.assertEqual(poll.split_state("seaford vic"), ("seaford", "VIC"))
        self.assertEqual(poll.split_state("  Port  Lincoln   Sa "), ("Port Lincoln", "SA"))

    def test_other_territories(self):
        # BoM files Norfolk, Christmas and the Cocos Islands under "OT".
        self.assertEqual(poll.split_state("Norfolk Island OT"), ("Norfolk Island", "OT"))

    def test_last_word_that_is_not_a_state(self):
        self.assertEqual(poll.split_state("Port Lincoln"), ("Port Lincoln", None))
        self.assertEqual(poll.split_state("Mount Isa"), ("Mount Isa", None))
        self.assertEqual(poll.split_state("WA"), ("WA", None))


def candidates(*found):
    return {"candidates": list(found)}


class ResolveTest(unittest.TestCase):
    def test_state_suffix_prefers_that_state(self):
        api = FakeApi({Paths.search("Seaford"): candidates(SEAFORD_VIC, SEAFORD_SA)})
        self.assertEqual(poll.resolve(api, "Seaford SA"), ("o158297281", "Seaford, SA"))

    def test_lowercase_state_is_still_a_state(self):
        api = FakeApi({Paths.search("Seaford"): candidates(SEAFORD_VIC, SEAFORD_SA)})
        self.assertEqual(poll.resolve(api, "Seaford sa"), ("o158297281", "Seaford, SA"))

    def test_no_match_in_the_named_state_is_not_found(self):
        api = FakeApi({Paths.search("Seaford"): candidates(SEAFORD_VIC, SEAFORD_SA)})
        with self.assertRaises(poll.Failure) as caught:
            poll.resolve(api, "Seaford NSW")
        self.assertEqual(caught.exception.kind, "not_found")

    def test_stations_are_not_places(self):
        # A search for Mildura lists its station first.
        station = {"id": "76031", "type": "bom_stn", "name": "Mildura", "state": "VIC"}
        mildura = {"id": "bvic_pt043", "type": "place", "name": "Mildura", "state": "VIC"}
        api = FakeApi({Paths.search("Mildura"): candidates(station, mildura)})
        self.assertEqual(poll.resolve(api, "Mildura VIC"), ("bvic_pt043", "Mildura, VIC"))

    def test_unknown_suffix_falls_back_to_the_place(self):
        # "Sydney CBD" finds nothing as written; without its last word it
        # does, as it did when any short capitalised suffix was taken for a
        # state.
        sydney = {"id": "o123", "type": "place", "name": "Sydney", "state": "NSW"}
        api = FakeApi(
            {
                Paths.search("Sydney CBD"): candidates(),
                Paths.search("Sydney"): candidates(sydney),
            }
        )
        self.assertEqual(poll.resolve(api, "Sydney CBD"), ("o123", "Sydney, NSW"))

    def test_dropped_suffix_must_leave_the_place_itself(self):
        # A misspelt place must not become whatever BoM lists first for its
        # first word: "Glen Waverly" is not Glen Alice, NSW.
        glen_alice = {"id": "o456", "type": "place", "name": "Glen Alice", "state": "NSW"}
        api = FakeApi(
            {
                Paths.search("Glen Waverly"): candidates(),
                Paths.search("Glen"): candidates(glen_alice),
            }
        )
        with self.assertRaises(poll.Failure) as caught:
            poll.resolve(api, "Glen Waverly")
        self.assertEqual(caught.exception.kind, "not_found")

    def test_dropped_suffix_allows_bom_spelling_out_mount(self):
        # BoM lists "Mt Buller" as Mount Buller.
        buller = {"id": "o789", "type": "place", "name": "Mount Buller", "state": "VIC"}
        api = FakeApi(
            {
                Paths.search("Mt Buller Village"): candidates(),
                Paths.search("Mt Buller"): candidates(buller),
            }
        )
        self.assertEqual(poll.resolve(api, "Mt Buller Village"), ("o789", "Mount Buller, VIC"))

    def test_pt_may_be_point_as_well_as_port(self):
        cook = {"id": "o321", "type": "place", "name": "Point Cook", "state": "VIC"}
        api = FakeApi(
            {
                Paths.search("Pt Cook Village"): candidates(),
                Paths.search("Pt Cook"): candidates(cook),
            }
        )
        self.assertEqual(poll.resolve(api, "Pt Cook Village"), ("o321", "Point Cook, VIC"))

    def test_abbreviations_do_not_match_other_words(self):
        self.assertFalse(poll.same_place("Mt Eliza", "Mount Martha"))
        self.assertFalse(poll.same_place("Pt Cook", "Pt"))

    def test_too_short_to_search_is_not_found(self):
        # A search of fewer than three characters is never made: it would
        # match too much (the older API refused it with 403).
        api = FakeApi({Paths.search("Pt Fairy"): candidates()})
        with self.assertRaises(poll.Failure) as caught:
            poll.resolve(api, "Pt Fairy")
        self.assertEqual((caught.exception.kind, caught.exception.permanent), ("not_found", True))
        self.assertEqual(api.requested, [Paths.search("Pt Fairy")])

    def test_api_place_id_is_checked(self):
        for bogus in ("../../x", "86371", "", None):
            with self.subTest(bogus):
                place = {"id": bogus, "type": "place", "name": "Seaford", "state": "VIC"}
                api = FakeApi({Paths.search("Seaford"): candidates(place)})
                with self.assertRaises(poll.Failure) as caught:
                    poll.resolve(api, "Seaford VIC")
                self.assertEqual(caught.exception.kind, "bad_response")

    def test_no_match_is_not_found(self):
        api = FakeApi({Paths.search("Nowhere"): candidates()})
        with self.assertRaises(poll.Failure) as caught:
            poll.resolve(api, "Nowhere")
        self.assertEqual(caught.exception.kind, "not_found")


class PlaceIdTest(unittest.TestCase):
    def test_ids_bom_gives(self):
        for place_id in ("o2605736537", "a41316", "bwa_pt192", "bvic_pt043"):
            self.assertTrue(poll.PLACE_ID.fullmatch(place_id), place_id)

    def test_what_is_not_an_id(self):
        for text in ("86371", "../x", "o1/x", "O123", "a", "r1ppnx/"):
            self.assertFalse(poll.PLACE_ID.fullmatch(text), text)


class ErrorKindTest(unittest.TestCase):
    def test_empty_location_is_permanent_and_asks_nothing(self):
        api = FakeApi({})
        result = run_main(api, "", "   ")
        self.assertEqual(
            (result["ok"], result["error"], result["permanent"]), (False, "no_location", True)
        )
        self.assertEqual(api.requested, [])

    def test_not_found_is_permanent(self):
        result = run_main(FakeApi({Paths.search("Nowhere"): candidates()}), "", "Nowhere")
        self.assertEqual(
            (result["error"], result["permanent"], result["detail"]), ("not_found", True, "Nowhere")
        )

    def test_client_error_is_permanent(self):
        result = run_main(place_api(**{Paths.grid("daily"): http_error(403)}), PLACE, "Seaford VIC")
        self.assertEqual((result["error"], result["permanent"]), ("http", True))
        self.assertIn("403", result["detail"])

    def test_server_error_and_rate_limit_are_retried(self):
        for code in (500, 503, 429):
            api = place_api(**{Paths.observations("86371"): http_error(code)})
            result = run_main(api, PLACE, "Seaford VIC")
            self.assertEqual((result["error"], result["permanent"]), ("http", False), code)

    def test_a_poll_has_a_deadline(self):
        # A server dripping a byte at a time keeps each read inside its
        # timeout; the whole poll must still end.
        class Slow:
            def json(self, path):
                time.sleep(10)

        started = time.monotonic()
        with mock.patch.object(poll, "POLL_DEADLINE", 1):
            result = run_main(Slow(), PLACE, "Seaford VIC")
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual((result["error"], result["permanent"]), ("network", False))

    def test_network_failure_is_retried(self):
        api = place_api(**{Paths.details(): urllib.error.URLError("Name or service not known")})
        result = run_main(api, PLACE, "Seaford VIC")
        self.assertEqual((result["error"], result["permanent"]), ("network", False))

    def test_empty_location_ignores_a_cached_place(self):
        result = run_main(FakeApi({}), PLACE, "")
        self.assertEqual((result["ok"], result["error"]), (False, "no_location"))

    def test_malformed_cached_place_is_looked_up_again(self):
        api = place_api(**{Paths.search("Seaford"): candidates(SEAFORD_VIC)})
        result = run_main(api, "o26/x", "Seaford VIC")
        self.assertTrue(result["ok"])
        self.assertEqual(result["placeId"], PLACE)

    def test_a_place_bom_no_longer_knows_is_looked_up_again(self):
        api = place_api(
            **{
                Paths.details("o999"): http_error(404),
                Paths.search("Seaford"): candidates(SEAFORD_VIC),
            }
        )
        result = run_main(api, "o999", "Seaford VIC")
        self.assertTrue(result["ok"])
        self.assertEqual((result["placeId"], result["locationName"]), (PLACE, "Seaford, VIC"))

    def test_a_place_found_and_then_not_known_is_not_found_again(self):
        # A fresh lookup whose details 404 is an error, not a loop.
        api = place_api(
            **{Paths.details(): http_error(404), Paths.search("Seaford"): candidates(SEAFORD_VIC)}
        )
        result = run_main(api, "", "Seaford VIC")
        self.assertEqual((result["error"], result["permanent"]), ("http", True))
        self.assertEqual(api.requested.count(Paths.details()), 1)

    def test_a_place_without_its_details_is_a_bad_response(self):
        for broken in ({}, {"place": {"gridcells": {}}}, details(grid=("x", 1))):
            with self.subTest(broken):
                result = run_main(place_api(**{Paths.details(): broken}), PLACE, "Seaford VIC")
                self.assertEqual(result["error"], "bad_response")


class CollectTest(unittest.TestCase):
    def test_cached_place_skips_the_lookup(self):
        api = place_api()
        out = poll.collect(api, PLACE, "Seaford VIC", NOW, IMAGE_DIR)
        self.assertTrue(out["ok"])
        self.assertNotIn("locationName", out)
        self.assertFalse(any("autocomplete" in p for p in api.requested))

    def test_result_names_the_request_it_answers(self):
        ok = run_main(place_api(), PLACE, "Seaford VIC")
        failed = run_main(FakeApi({Paths.search("Nowhere"): candidates()}), "", "Nowhere")
        self.assertEqual(
            ok["request"], {"query": "Seaford VIC", "placeId": PLACE, "geohash": PLACE}
        )
        self.assertEqual(failed["request"], {"query": "Nowhere", "placeId": "", "geohash": ""})

    def test_the_qml_of_1_8_0_takes_the_answers(self):
        # Plasma keeps 1.8.0's QML loaded after an upgrade, until the next
        # login, and runs this poll.py with it. That QML passes its cached
        # geohash (one BoM no longer knows) and takes only an answer for
        # it, as its Helpers.isPollFor checked; then it caches "geohash".
        def is_poll_for_1_8_0(request, query, geohash):
            return request["query"] == query and request["geohash"] == geohash

        api = place_api(
            **{
                Paths.details("r1ppnx"): http_error(404),
                Paths.search("Seaford"): candidates(SEAFORD_VIC),
            }
        )
        first = run_main(api, "r1ppnx", "Seaford VIC")
        self.assertTrue(is_poll_for_1_8_0(first["request"], "Seaford VIC", "r1ppnx"))
        self.assertEqual(first["geohash"], PLACE)
        second = run_main(place_api(), first["geohash"], "Seaford VIC")
        self.assertTrue(second["ok"])
        self.assertTrue(is_poll_for_1_8_0(second["request"], "Seaford VIC", PLACE))

    def test_lookup_reports_the_resolved_location(self):
        api = place_api(**{Paths.search("Seaford"): candidates(SEAFORD_VIC)})
        out = poll.collect(api, "", "Seaford VIC", NOW, IMAGE_DIR)
        self.assertEqual(out["placeId"], PLACE)
        self.assertEqual(out["locationName"], "Seaford, VIC")

    def test_failed_extras_are_unknown_not_empty(self):
        api = place_api(**{Paths.grid("3hourly"): http_error(503), Paths.warnings: http_error(503)})
        out = poll.collect(api, PLACE, "Seaford VIC", NOW, IMAGE_DIR)
        self.assertIsNone(out["hourly"])
        self.assertIsNone(out["warnings"])
        self.assertIn("503", out["warningsError"])
        self.assertIn("503", out["hourlyError"])

    def test_each_location_keeps_its_own_images(self):
        # Two widgets for two places share the cache directory: one place's
        # poll must not prune the other's maps.
        with tempfile.TemporaryDirectory() as tmp:
            cache = pathlib.Path(tmp)
            warning = {"id": "IDS21013"}
            detail = {"info": [{"link_image": "/products/IDS21047"}]}
            adelaide = place_api(
                warnings=[warning],
                warning_details={"IDS21013": detail},
                **{"/products/IDS21047": PNG, Paths.details("o158297281"): details()},
            )
            out = poll.collect(adelaide, "o158297281", "Seaford SA", NOW, cache)
            [saved] = out["warnings"][0]["images"]
            # Older than a poll's own prune would spare, but still in use.
            eleven_minutes_ago = time.time() - 660
            os.utime(saved, (eleven_minutes_ago, eleven_minutes_ago))
            poll.collect(place_api(), PLACE, "Seaford VIC", NOW, cache)
            self.assertTrue(pathlib.Path(saved).exists())
            self.assertEqual(
                pathlib.Path(saved).parent,
                cache / "net.tropism.plasma.aussieweather" / "warnings" / "o158297281",
            )

    def test_a_former_places_images_go_after_a_day(self):
        # Geohash directories, from before the switch to the newer API, too.
        with tempfile.TemporaryDirectory() as tmp:
            cache = pathlib.Path(tmp)
            warnings = cache / "net.tropism.plasma.aussieweather" / "warnings"
            old = warnings / "o158297281"
            geohash = warnings / "r1f93c"
            recent = warnings / "bwa_pt192"
            for place in (old, geohash, recent):
                place.mkdir(parents=True, mode=0o700)
                (place / (hashlib.sha256(place.name.encode()).hexdigest() + ".png")).write_bytes(
                    PNG
                )
            for place in (old, geohash):
                for f in place.iterdir():
                    os.utime(f, (0, 0))
            poll.collect(place_api(), PLACE, "Seaford VIC", NOW, cache)
            self.assertFalse(old.exists())
            self.assertFalse(geohash.exists())
            self.assertEqual(len(list(recent.iterdir())), 1)

    def test_former_places_are_left_when_their_parent_is_not_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = pathlib.Path(tmp) / "cache"
            elsewhere = pathlib.Path(tmp) / "elsewhere"
            (cache / "net.tropism.plasma.aussieweather").mkdir(parents=True, mode=0o700)
            (elsewhere / "o158297281").mkdir(parents=True)
            (cache / "net.tropism.plasma.aussieweather" / "warnings").symlink_to(elsewhere)
            poll.prune_former_places(cache, PLACE)
            self.assertTrue((elsewhere / "o158297281").exists())

    def test_hourly_not_offered_is_empty(self):
        api = place_api(**{Paths.grid("1hourly"): http_error(404)})
        out = poll.collect(api, PLACE, "Seaford VIC", NOW, IMAGE_DIR)
        self.assertEqual(out["hourly"], [])

    def test_off_the_grid_has_observations_but_no_forecast(self):
        # Lord Howe Island's grid cell is -1, -1: BoM has no grid forecast.
        api = place_api(**{Paths.details(): details(grid=(-1, -1), precis="")})
        out = poll.collect(api, PLACE, "Lord Howe Island NSW", NOW, IMAGE_DIR)
        self.assertEqual((out["forecast"], out["hourly"]), ([], []))
        self.assertEqual(out["observations"]["temp"], 17.2)
        self.assertFalse(
            any(p.startswith("/forecasts/") and "astro" not in p for p in api.requested)
        )

    def test_forecasts_are_trimmed(self):
        out = poll.collect(place_api(), PLACE, "Seaford VIC", NOW, IMAGE_DIR)
        self.assertEqual(len(out["forecast"]), 8)
        # More hours than are shown: the widget drops slots that have passed.
        self.assertEqual(len(out["hourly"]), 12)

    def test_warning_detail_is_merged(self):
        summary = {"id": "IDV36500", "title": "<p>Flood Warning</p>"}
        api = place_api(
            warnings=[summary], warning_details={"IDV36500": {"summary": "<p>Detail</p>"}}
        )
        out = poll.collect(api, PLACE, "Seaford VIC", NOW, IMAGE_DIR)
        self.assertEqual(out["warnings"][0]["html"], "")
        api = place_api(
            warnings=[summary],
            warning_details={"IDV36500": {"info": [{"summary": "<p>Detail</p>"}]}},
        )
        out = poll.collect(api, PLACE, "Seaford VIC", NOW, IMAGE_DIR)
        self.assertEqual(out["warnings"][0]["html"], "<p>Detail</p>")
        self.assertEqual(out["warnings"][0]["title"], "Flood Warning")


class ObservationsTest(unittest.TestCase):
    def collect(self, stations, **overrides):
        api = place_api(**{Paths.details(): details(stations=stations), **overrides})
        return poll.collect(api, PLACE, "Seaford VIC", NOW, IMAGE_DIR)["observations"], api

    def test_shaped_as_the_widget_reads_them(self):
        obs, _ = self.collect(("86371",))
        self.assertEqual(
            obs,
            {
                "temp": 17.2,
                "temp_feels_like": 15.1,
                "humidity": 80.0,
                "rain_since_9am": 0.4,
                "wind": {"speed_kilometre": 11, "direction": "SSE"},
                "gust": {"speed_kilometre": 22},
                "station": {"name": "Frankston (Ballam Park)", "distance": 5213.2},
            },
        )

    def test_a_station_without_a_reading_is_passed_over(self):
        # Frankston Beach measures wind but not temperature.
        for nearest in (
            observation(temp=None),
            observation(at="2026-10-23T22:00:00Z"),
            http_error(404),
        ):
            with self.subTest(nearest):
                obs, _ = self.collect(
                    ("86371", "86388"),
                    **{
                        Paths.observations("86371"): nearest,
                        Paths.observations("86388"): observation(temp=18.0),
                    },
                )
                self.assertEqual(obs["temp"], 18.0)

    def test_without_any_temperature_the_nearest_wind_shows(self):
        obs, _ = self.collect(
            ("86371", "86388"),
            **{
                Paths.observations("86371"): observation(temp=None),
                Paths.observations("86388"): observation(temp=None),
            },
        )
        self.assertIsNone(obs["temp"])
        self.assertEqual(obs["wind"], {"speed_kilometre": 11, "direction": "SSE"})
        self.assertEqual(obs["station"]["distance"], 5213.2)

    def test_none_reporting_recently_is_empty(self):
        stale = observation(temp=None, at="2026-10-23T22:00:00Z")
        obs, _ = self.collect(("86371",), **{Paths.observations("86371"): stale})
        self.assertEqual(obs, {})

    def test_stations_are_capped_and_checked(self):
        stations = ("86371", "86371", "../x", "1", "2", "3", "4")
        place = poll.Place(details(stations=stations))
        self.assertEqual([s["id"] for s in place.stations], ["86371", "1", "2", "3"])

    def test_a_failing_station_fails_the_poll(self):
        # Only "no observations here" (404) passes to the next station.
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.collect(("86371", "86388"), **{Paths.observations("86371"): http_error(500)})
        caught.exception.close()


class ForecastTest(unittest.TestCase):
    def test_days_are_shaped_as_the_widget_reads_them(self):
        out = poll.collect(place_api(), PLACE, "Seaford VIC", NOW, IMAGE_DIR)
        self.assertEqual(
            out["forecast"][1],
            {
                "date": day(1),
                "short_text": "Mostly sunny.",
                "extended_text": "Light winds.",
                "icon_descriptor": "partly_cloudy",
                "temp_max": 22.5,
                "temp_min": 12.2,
                "rain": {"chance": 7},
                "uv": {"max_index": 10, "category": "veryhigh"},
                "astronomical": {
                    "sunrise_time": "2026-10-24T19:30:00Z",
                    "sunset_time": "2026-10-25T08:40:00Z",
                },
            },
        )
        # A day without words or sun times has them missing, not wrong.
        self.assertEqual(out["forecast"][5]["short_text"], "")
        self.assertEqual(
            out["forecast"][5]["astronomical"], {"sunrise_time": None, "sunset_time": None}
        )

    def test_days_show_without_sun_times_or_words(self):
        for error in (http_error(500), urllib.error.URLError("down")):
            with self.subTest(error):
                api = place_api(**{Paths.astro: error, Paths.texts: error})
                out = poll.collect(api, PLACE, "Seaford VIC", NOW, IMAGE_DIR)
                self.assertEqual(len(out["forecast"]), 8)
                self.assertEqual(out["forecast"][1]["short_text"], "")
                self.assertIsNone(out["forecast"][1]["astronomical"]["sunrise_time"])
                self.assertFalse(any(h["is_night"] for h in out["hourly"]))

    def test_no_precis_area_asks_for_no_words(self):
        api = place_api(**{Paths.details(): details(precis="")})
        poll.collect(api, PLACE, "Seaford VIC", NOW, IMAGE_DIR)
        self.assertNotIn(Paths.texts, api.requested)

    def test_uv_categories(self):
        for index, category in (
            (None, ""),
            (0, "low"),
            (2, "low"),
            (3, "moderate"),
            (6, "high"),
            (8, "veryhigh"),
            (10, "veryhigh"),
            (11, "extreme"),
        ):
            self.assertEqual(poll.uv_category(index), category, index)

    def test_units(self):
        self.assertEqual(poll.kmh(3.056), 11)
        self.assertIsNone(poll.kmh(None))
        self.assertIsNone(poll.kmh(True))
        self.assertEqual(poll.compass(147.7), "SSE")
        self.assertEqual(poll.compass(359), "N")
        self.assertEqual(poll.compass(None), "")
        self.assertIsNone(poll.icon_descriptor(5))
        self.assertEqual(poll.icon_descriptor(12.0), "rain")


class HourlyTest(unittest.TestCase):
    def hours(self):
        return poll.collect(place_api(), PLACE, "Seaford VIC", NOW, IMAGE_DIR)["hourly"]

    def test_from_the_current_hour(self):
        self.assertEqual(self.hours()[0]["time"], "2026-10-24T01:00:00Z")

    def test_shaped_as_the_widget_reads_them(self):
        self.assertEqual(
            self.hours()[0],
            {
                "time": "2026-10-24T01:00:00Z",
                "temp": 15.0,
                "temp_feels_like": 13.7,
                "relative_humidity": 84.5,
                "dew_point": 12.4,
                "wind": {"speed_kilometre": 11, "direction": "SSE", "gust_speed_kilometre": 22},
                "uv": 4,
                "rain": {"chance": 5},
                "icon_descriptor": "sunny",
                "is_night": False,
            },
        )

    def test_weather_comes_from_the_three_hours_it_falls_in(self):
        hours = {h["time"]: h for h in self.hours()}
        self.assertEqual(hours["2026-10-24T08:00:00Z"]["icon_descriptor"], "sunny")
        self.assertEqual(hours["2026-10-24T09:00:00Z"]["icon_descriptor"], "rain")
        self.assertEqual(hours["2026-10-24T09:00:00Z"]["rain"], {"chance": 80})

    def test_night_is_between_sunset_and_sunrise(self):
        hours = {h["time"]: h["is_night"] for h in self.hours()}
        # The sun sets at 08:40 UTC.
        self.assertFalse(hours["2026-10-24T08:00:00Z"])
        self.assertTrue(hours["2026-10-24T09:00:00Z"])


class CurrentWarningsTest(unittest.TestCase):
    def test_cancelled_and_expired_warnings_are_dropped(self):
        live = {"id": "A", "issue_type": "Update", "expires_datetime_utc": "2026-10-25T13:30:00Z"}
        cancelled = {
            "id": "B",
            "issue_type": "Cancel",
            "expires_datetime_utc": "2026-10-24T04:16:30Z",
        }
        expired = {
            "id": "C",
            "issue_type": "Update",
            "expires_datetime_utc": "2026-10-24T00:59:59Z",
        }
        api = place_api(warnings=[live, cancelled, expired], warning_details={"A": {}})
        out = poll.collect(api, PLACE, "Seaford VIC", NOW, IMAGE_DIR)
        self.assertEqual([w["id"] for w in out["warnings"]], ["A"])
        self.assertNotIn(Paths.warning("B"), api.requested)
        self.assertNotIn(Paths.warning("C"), api.requested)

    def test_warnings_are_asked_for_at_the_place(self):
        # The coordinates are cut towards zero, as BoM's website sends them.
        self.assertEqual(poll.Place(details()).warning_area(), "145.13,-38.10")

    def test_a_bad_detail_does_not_fail_the_rest(self):
        # The warning still shows, by its summary, whatever went wrong.
        for error in (
            poll.Failure("bad_response", "too large"),
            http.client.IncompleteRead(b""),
            RecursionError(),
        ):
            with self.subTest(type(error).__name__):
                api = place_api(
                    warnings=[{"id": "A", "title": "Flood"}, {"id": "B", "title": "Wind"}],
                    warning_details={"A": {}, "B": {}},
                    **{Paths.warning("A"): error},
                )
                out = poll.collect(api, PLACE, "Seaford VIC", NOW, IMAGE_DIR)
                self.assertEqual([w["title"] for w in out["warnings"]], ["Flood", "Wind"])

    def test_a_malformed_warning_does_not_fail_the_rest(self):
        api = place_api(
            warnings=["junk", {"id": 7, "title": "Flood"}, {"id": "B", "title": "Wind"}],
            warning_details={"B": {"info": "not a list", "advice": ["not", "text"], "title": 3}},
        )
        out = poll.collect(api, PLACE, "Seaford VIC", NOW, IMAGE_DIR)
        # A detail's field of the wrong type does not hide the summary's.
        self.assertEqual([w["title"] for w in out["warnings"]], ["Flood", "Wind"])
        self.assertEqual([w["html"] for w in out["warnings"]], ["", ""])

    def test_a_time_without_a_zone_does_not_fail_the_rest(self):
        api = place_api(
            warnings=[
                {"id": "A", "title": "Flood", "expires_datetime_utc": "2026-10-25"},
                {"id": "B", "title": "Wind", "expires_datetime_utc": "2026-10-25T10:00:00"},
            ],
            warning_details={"A": {}, "B": {}},
        )
        out = poll.collect(api, PLACE, "Seaford VIC", NOW, IMAGE_DIR)
        self.assertEqual([w["title"] for w in out["warnings"]], ["Flood", "Wind"])

    def test_warnings_are_capped(self):
        many = [{"id": f"W{i}", "issue_type": "Alert"} for i in range(poll.MAX_WARNINGS + 10)]
        details_ = {f"W{i}": {} for i in range(poll.MAX_WARNINGS + 10)}
        api = place_api(warnings=many, warning_details=details_)
        out = poll.collect(api, PLACE, "Seaford VIC", NOW, IMAGE_DIR)
        self.assertEqual(len(out["warnings"]), poll.MAX_WARNINGS)
        self.assertEqual(
            sum(p.startswith("/warnings/warning/") for p in api.requested), poll.MAX_WARNINGS
        )

    def test_warning_without_a_readable_expiry_is_kept(self):
        missing = {"id": "A", "issue_type": "Alert"}
        garbled = {"id": "B", "issue_type": "Alert", "expires_datetime_utc": "soon"}
        api = place_api(warnings=[missing, garbled], warning_details={"A": {}, "B": {}})
        out = poll.collect(api, PLACE, "Seaford VIC", NOW, IMAGE_DIR)
        self.assertEqual([w["id"] for w in out["warnings"]], ["A", "B"])


class ResponseCacheTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.cache = pathlib.Path(self.directory.name)
        self.responses = poll.ResponseCache(self.cache)

    def tearDown(self):
        self.directory.cleanup()

    def test_kept_until_expiry(self):
        self.responses.put("/x", {"a": 1}, NOW + timedelta(hours=1))
        self.assertEqual(self.responses.get("/x", NOW), {"a": 1})
        self.assertIsNone(self.responses.get("/x", NOW + timedelta(hours=1)))
        self.assertIsNone(self.responses.get("/y", NOW))

    def test_what_is_kept_and_for_how_long(self):
        def until(path, body=None):
            return poll.kept_until(path, body, NOW)

        self.assertEqual(until(Paths.details()), NOW + poll.DETAILS_KEEP)
        self.assertEqual(until(Paths.astro), NOW + poll.SUN_KEEP)
        # A forecast until BoM's next issue, but never long.
        self.assertEqual(until(Paths.grid("daily"), DAILY), datetime(2026, 10, 24, 7, tzinfo=UTC))
        later = {"meta": {"issue_time_next_utc": "2026-10-25T00:00:00Z"}}
        self.assertEqual(until(Paths.grid("daily"), later), NOW + poll.FORECAST_KEEP)
        # Not when BoM is late with it, or does not say.
        overdue = {"meta": {"issue_time_next_utc": "2026-10-24T00:00:00Z"}}
        self.assertIsNone(until(Paths.grid("daily"), overdue))
        self.assertIsNone(until(Paths.grid("daily"), {}))
        # Never observations or warnings.
        self.assertIsNone(until(Paths.observations("86371")))
        self.assertIsNone(until(Paths.warnings))
        self.assertIsNone(until(Paths.warning("IDV21013")))

    def test_a_second_poll_asks_only_for_what_changes(self):
        first, second = place_api(), place_api()
        poll.collect(
            poll.CachedApi(first, self.responses, NOW), PLACE, "Seaford VIC", NOW, self.cache
        )
        poll.collect(
            poll.CachedApi(second, self.responses, NOW), PLACE, "Seaford VIC", NOW, self.cache
        )
        self.assertEqual(second.requested, [Paths.observations("86371"), Paths.warnings])
        self.assertIn(Paths.grid("daily"), first.requested)

    def test_a_file_that_is_not_ours_is_not_read(self):
        self.responses.put("/x", {"a": 1}, NOW + timedelta(hours=1))
        [kept] = self.responses.directory.iterdir()
        # Another path's answer under this path's name.
        entry = json.loads(kept.read_text())
        entry["path"] = "/y"
        kept.write_text(json.dumps(entry))
        self.assertIsNone(self.responses.get("/x", NOW))
        kept.unlink()
        os.mkfifo(kept)
        self.assertIsNone(self.responses.get("/x", NOW))

    def test_garbage_is_a_miss(self):
        self.responses.put("/x", {"a": 1}, NOW + timedelta(hours=1))
        [kept] = self.responses.directory.iterdir()
        for garbage in ("{", "[]", '{"path": "/x", "expires": "soon", "body": 1}'):
            kept.write_text(garbage)
            self.assertIsNone(self.responses.get("/x", NOW), garbage)

    def test_a_directory_others_can_write_is_not_used(self):
        self.responses.put("/x", {"a": 1}, NOW + timedelta(hours=1))
        self.cache.chmod(0o777)
        try:
            self.assertIsNone(self.responses.get("/x", NOW))
        finally:
            self.cache.chmod(0o700)

    def test_prune_leaves_what_is_recent_and_what_it_did_not_make(self):
        self.responses.put("/x", {"a": 1}, NOW + timedelta(hours=1))
        self.responses.put("/y", {"a": 2}, NOW + timedelta(hours=1))
        stranger = self.responses.directory / "notes.json"
        stranger.write_text("{}")
        old = self.responses._file("/x")
        os.utime(old, (0, 0))
        os.utime(stranger, (0, 0))
        self.responses.prune()
        self.assertFalse(old.exists())
        self.assertTrue(self.responses._file("/y").exists())
        self.assertTrue(stranger.exists())

    def test_failing_to_keep_is_not_an_error(self):
        self.cache.chmod(0o500)
        try:
            self.responses.put("/x", {"a": 1}, NOW + timedelta(hours=1))
        finally:
            self.cache.chmod(0o700)
        self.assertIsNone(self.responses.get("/x", NOW))


def png(width, height):
    """The start of a PNG: its signature and IHDR chunk, enough for the
    checks poll.py makes."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", len(ihdr))
        + b"IHDR"
        + ihdr
        + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr))
    )


PNG = png(580, 820)
EPS = b"%!PS-Adobe-3.0 EPSF-3.0\n"


def data_uri(mime, payload):
    return "data:" + mime + ";base64," + base64.b64encode(payload).decode()


class SanitiseHtmlTest(unittest.TestCase):
    def test_bom_markup_survives_without_attributes(self):
        html = (
            '<div class="product"><h2>Heatwave</h2><p style="x">Hot <b>days</b>.</p>'
            '<ul class="l"><li>one</li></ul><br/></div>'
        )
        self.assertEqual(
            poll.sanitise(html).html,
            "<div><h2>Heatwave</h2><p>Hot <b>days</b>.</p><ul><li>one</li></ul><br></div>",
        )

    def test_scripts_styles_and_unknown_tags_are_dropped(self):
        html = '<p>a<script>alert(1)</script><style>p{}</style><iframe src="x">b</iframe>c</p>'
        self.assertEqual(poll.sanitise(html).html, "<p>abc</p>")

    def test_event_handlers_are_dropped(self):
        self.assertEqual(poll.sanitise('<p onclick="x()">t</p>').html, "<p>t</p>")

    def test_only_https_links_survive(self):
        html = (
            '<a href="https://nt.gov.au/h?a=1&amp;b=2">ok</a>'
            '<a href="javascript:alert(1)">js</a><a href="file:///etc/passwd">f</a>'
            '<a href="http://bom.gov.au">plain</a>'
        )
        self.assertEqual(
            poll.sanitise(html).html, '<a href="https://nt.gov.au/h?a=1&amp;b=2">ok</a>jsfplain'
        )

    def test_images_leave_the_markup(self):
        # Qt RichText hands a data: image to every image plugin's sniffer
        # (LibRaw claims some PNG-signature data by size alone), so no
        # image stays in the markup; real PNGs are kept aside instead.
        html = (
            f'<p>a<img alt="map" src="{data_uri("image/png", PNG)}">b</p>'
            + '<img src="https://tracker.example/p.png">'
            + f'<img src="{data_uri("image/png", EPS)}">'
            + f'<img src="{data_uri("image/svg+xml", b"<svg/>")}">'
            + '<img src="data:image/png;base64,!!!">'
        )
        result = poll.sanitise(html)
        self.assertEqual(result.html, "<p>ab</p>")
        self.assertEqual(result.images, [PNG])

    def test_images_must_have_sane_dimensions(self):
        # Qt scales an image to fill its box: a 1×1024 PNG of 89 bytes
        # became a raster of gigabytes inside plasmashell.
        for width, height in ((1, 1024), (1024, 1), (4096, 4096), (0, 10), (2049, 300)):
            html = f'<img src="{data_uri("image/png", png(width, height))}">'
            self.assertEqual(poll.sanitise(html).images, [], (width, height))
        self.assertEqual(
            len(poll.sanitise(f'<img src="{data_uri("image/png", png(580, 820))}">').images), 1
        )

    def test_png_needs_its_header(self):
        bare_signature = b"\x89PNG\r\n\x1a\n" + b"\0" * 16
        self.assertEqual(
            poll.sanitise(f'<img src="{data_uri("image/png", bare_signature)}">').images, []
        )

    def test_images_are_capped(self):
        html = "".join(
            f'<img src="{data_uri("image/png", PNG + bytes([i]))}">'
            for i in range(poll.MAX_IMAGES + 3)
        )
        self.assertEqual(len(poll.sanitise(html).images), poll.MAX_IMAGES)

    def test_tables_are_dropped(self):
        # Qt's RichText table layout time doubles with each level of
        # nesting: 20 levels froze the shell for minutes.
        html = "<table><tr><td>" * 20 + "x" + "</td></tr></table>" * 20
        self.assertEqual(poll.sanitise(html).html, "x")

    def test_nesting_is_capped(self):
        html = "<div>" * 50 + "x" + "</div>" * 50
        out = poll.sanitise(html).html
        self.assertEqual(out.count("<div>"), poll.MAX_DEPTH)
        self.assertEqual(out.count("</div>"), poll.MAX_DEPTH)
        self.assertIn("x", out)

    def test_line_break_floods_collapse(self):
        # RichText's layout time grows faster than the number of lines:
        # 240,000 <br> held the GUI for a minute.
        out = poll.sanitise("<p>a" + "<br>" * 100000 + "b</p>").html
        self.assertEqual(out, "<p>a<br><br>b</p>")

    def test_elements_are_capped(self):
        out = poll.sanitise("x<br>" * 100000).html
        self.assertLessEqual(out.count("<br>"), poll.MAX_ELEMENTS)
        # The budget can be overrun by the closing tags of what is open.
        self.assertLessEqual(len(out), poll.MAX_OUTPUT + 100)

    def test_unclosed_tags_cost_linear_time(self):
        # Scanning the open-tag stack on every tag made a megabyte of <b>
        # take tens of minutes.
        started = time.monotonic()
        poll.sanitise("<b>" * 200000 + "</i>" * 200000)
        self.assertLess(time.monotonic() - started, 5)

    def test_plain_text_is_capped_too(self):
        # A warning body with no markup goes through linkify, which must
        # keep to the same budgets.
        out = poll.linkify("a" * (poll.MAX_TEXT * 10))
        self.assertLessEqual(len(out), poll.MAX_OUTPUT)
        links = poll.linkify(" ".join([f"https://x.example/{i}" for i in range(5000)]))
        self.assertLessEqual(links.count("<a "), poll.MAX_ELEMENTS)
        self.assertLessEqual(len(links), poll.MAX_OUTPUT + 100)

    def test_escaping_cannot_overrun_the_budget(self):
        # "&" escapes to five characters: the budget counts what is emitted.
        out = poll.sanitise("<p>" + "&amp;" * 30000 + "</p>").html
        self.assertLessEqual(len(out), poll.MAX_OUTPUT + 100)
        self.assertNotRegex(out, r"&[a-z]*…")

    def test_a_link_cannot_overrun_the_budget(self):
        # A quote escapes to six characters: a 2000-character href, to 12000.
        markup = (
            "<p>" + "&amp;" * 7000 + "</p><a href='https://x.example/" + '"' * 2000 + "'>map</a>"
        )
        self.assertLessEqual(len(poll.sanitise(markup).html), poll.MAX_OUTPUT + 100)

    def test_the_ellipsis_stays_out_of_links(self):
        text = "a" * (poll.MAX_TEXT - 10) + " https://x.example/abcdefghijklmnop"
        out = poll.linkify(text)
        self.assertTrue(out.endswith("…"))
        self.assertNotIn("…", "".join(re.findall(r'href="([^"]*)"', out)))

    def test_clipping_never_splits_an_entity(self):
        self.assertEqual(poll.clip_escaped("ab&#x27;cd", 5), "ab")
        self.assertEqual(poll.clip_escaped("ab&amp;cd", 4), "ab")
        self.assertEqual(poll.clip_escaped("ab&amp;cd", 7), "ab&amp;")

    def test_long_links_are_dropped(self):
        href = "https://x.example/" + "a" * 5000
        self.assertEqual(poll.sanitise(f'<a href="{href}">map</a>').html, "map")

    def test_text_is_capped(self):
        out = poll.sanitise("<p>" + "a" * (poll.MAX_TEXT + 500) + "</p><p>tail</p>").html
        self.assertLessEqual(out.count("a"), poll.MAX_TEXT)
        self.assertNotIn("tail", out)
        self.assertTrue(out.endswith("…</p>"))

    def test_text_stays_escaped(self):
        self.assertEqual(
            poll.sanitise("<p>a &lt;b&gt; &amp; c</p>").html, "<p>a &lt;b&gt; &amp; c</p>"
        )

    def test_attribute_quotes_cannot_break_out(self):
        html = "<a href='https://x.au/\"onmouseover=\"y'>t</a>"
        self.assertEqual(
            poll.sanitise(html).html, '<a href="https://x.au/&quot;onmouseover=&quot;y">t</a>'
        )

    def test_unclosed_and_stray_tags_are_balanced(self):
        self.assertEqual(
            poll.sanitise("<ul><li>x</b></ul></p><p>y").html, "<ul><li>x</li></ul><p>y</p>"
        )


class ImageStoreTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store = poll.ImageStore(pathlib.Path(self.directory.name), "warnings")

    def tearDown(self):
        self.directory.cleanup()

    def test_images_per_poll_are_capped(self):
        saved = [
            self.store.save(PNG + i.to_bytes(4, "big")) for i in range(poll.MAX_POLL_IMAGES + 5)
        ]
        self.assertEqual(sum(path is not None for path in saved), poll.MAX_POLL_IMAGES)

    def test_image_bytes_per_poll_are_capped(self):
        size = poll.MAX_IMAGE_BYTES
        saved = [
            self.store.save(PNG + i.to_bytes(8, "big") + b"\0" * (size - len(PNG) - 8))
            for i in range(12)
        ]
        kept = sum(path is not None for path in saved)
        self.assertEqual(kept, poll.MAX_POLL_IMAGE_BYTES // size)

    def test_a_symlinked_directory_is_refused(self):
        # Someone who could place the directory could point it anywhere;
        # one poll used to delete every old file in the target.
        victim = pathlib.Path(self.directory.name) / "victim"
        victim.mkdir()
        (victim / "precious").write_text("x")
        os.utime(victim / "precious", (0, 0))
        (pathlib.Path(self.directory.name) / "warnings").symlink_to(victim)
        self.assertIsNone(self.store.save(PNG))
        self.store.prune()
        self.assertTrue((victim / "precious").exists())
        self.assertIn("not a private directory", self.store.problem)

    def test_its_own_directories_are_made_private(self):
        # Made under a umask of 002 (Ubuntu's), or by an older build.
        directory = pathlib.Path(self.directory.name) / "warnings"
        directory.mkdir()
        directory.chmod(0o775)
        self.assertIsNotNone(self.store.save(PNG))
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)

    def test_a_cache_writable_only_by_the_users_own_group_is_accepted(self):
        # User-private groups: ~/.cache is 775 on Ubuntu, but the group is
        # the user's alone.
        cache = pathlib.Path(self.directory.name)
        cache.chmod(0o775)
        with mock.patch.object(poll, "group_is_private", lambda gid: True):
            self.assertIsNotNone(self.store.save(PNG))
        with mock.patch.object(poll, "group_is_private", lambda gid: False):
            fresh = poll.ImageStore(cache, "other")
            self.assertIsNone(fresh.save(PNG))

    def test_a_group_another_account_belongs_to_by_default_is_not_private(self):
        me = pwd.getpwuid(os.getuid())
        group = grp.struct_group((me.pw_name, "x", me.pw_gid, []))
        other = pwd.struct_passwd(("other", "x", me.pw_uid + 1, me.pw_gid, "", "/", "/bin/sh"))
        with (
            mock.patch.object(poll.grp, "getgrgid", lambda gid: group),
            mock.patch.object(poll.pwd, "getpwall", lambda: [me, other]),
        ):
            self.assertFalse(poll.group_is_private(me.pw_gid))
        with (
            mock.patch.object(poll.grp, "getgrgid", lambda gid: group),
            mock.patch.object(poll.pwd, "getpwall", lambda: [me]),
        ):
            self.assertTrue(poll.group_is_private(me.pw_gid))

    def test_a_file_of_another_user_is_not_reused(self):
        path = self.store.directory / (hashlib.sha256(PNG).hexdigest() + ".png")
        self.store.save(PNG)
        with mock.patch.object(poll.os, "getuid", lambda: os.geteuid() + 1):
            self.assertFalse(poll.ImageStore._holds(path, PNG))

    def test_a_hard_linked_file_is_replaced_not_reused(self):
        # Whoever holds the other link could rewrite what the widget shows.
        path = pathlib.Path(self.store.save(PNG))
        other = pathlib.Path(self.directory.name) / "elsewhere"
        os.link(path, other)
        self.store.save(PNG)
        self.assertNotEqual(path.stat().st_ino, other.stat().st_ino)
        self.assertEqual(path.stat().st_nlink, 1)

    def test_a_symlinked_cache_is_followed(self):
        real = pathlib.Path(self.directory.name) / "real"
        real.mkdir(mode=0o700)
        link = pathlib.Path(self.directory.name) / "link"
        link.symlink_to(real)
        self.assertIsNotNone(poll.ImageStore(link, "warnings").save(PNG))

    def test_prune_reports_nothing(self):
        # Pruning an unusable directory is skipped quietly: only a map that
        # could not be stored is worth telling the user about.
        (pathlib.Path(self.directory.name) / "warnings").symlink_to("/nonexistent")
        self.store.prune()
        self.assertEqual(self.store.problem, "")

    def test_a_directory_others_can_write_is_refused(self):
        # One the widget did not make: the cache itself.
        cache = pathlib.Path(self.directory.name)
        cache.chmod(0o777)
        self.assertIsNone(self.store.save(PNG))
        cache.chmod(0o700)

    def test_a_planted_file_is_replaced_not_reused(self):
        # A file with the expected name but other content (say, TIFF bytes
        # Qt would sniff) must not be shown as the warning's map.
        path = pathlib.Path(self.store.save(PNG))
        path.write_bytes(b"II*\0 not the map")
        os.utime(path, (0, 0))
        self.assertEqual(pathlib.Path(self.store.save(PNG)).read_bytes(), PNG)

    def test_a_fifo_with_the_name_is_replaced(self):
        # Reading a FIFO blocks: Qt's image loader hung on one.
        path = self.store.directory / (hashlib.sha256(PNG).hexdigest() + ".png")
        self.store.directory.mkdir(parents=True)
        os.mkfifo(path)
        self.assertEqual(pathlib.Path(self.store.save(PNG)).read_bytes(), PNG)

    def test_reuse_refreshes_the_files_age(self):
        path = pathlib.Path(self.store.save(PNG))
        os.utime(path, (0, 0))
        self.store.save(PNG)
        self.assertGreater(path.stat().st_mtime, 0)

    def test_prune_leaves_what_it_did_not_make(self):
        self.store.save(PNG)
        foreign = self.store.directory / "notes.txt"
        foreign.write_text("x")
        sub = self.store.directory / "sub"
        sub.mkdir()
        for path in (foreign, sub):
            os.utime(path, (0, 0))
        fresh = poll.ImageStore(pathlib.Path(self.directory.name), "warnings")
        fresh.prune()
        self.assertTrue(foreign.exists())
        self.assertTrue(sub.exists())

    def test_same_image_same_file(self):
        self.assertEqual(self.store.save(PNG), self.store.save(PNG))
        self.assertEqual(len(list(self.store.directory.iterdir())), 1)

    def test_prune_skips_a_file_already_gone(self):
        # Another poll may delete or replace a file mid-prune.
        old = self.store.directory / ("0" * 64 + ".png")
        self.store.directory.mkdir(parents=True)
        old.write_bytes(PNG)
        os.utime(old, (0, 0))
        lstat = pathlib.Path.lstat

        def vanishing_lstat(path):
            if path == old:
                raise FileNotFoundError(path)
            return lstat(path)

        with mock.patch.object(pathlib.Path, "lstat", vanishing_lstat):
            self.store.prune()
        self.assertTrue(old.exists(), "the patch should have hidden it from prune")

    def test_prune_keeps_what_this_poll_saved_and_recent_files(self):
        kept = pathlib.Path(self.store.save(PNG))
        old = self.store.directory / ("0" * 64 + ".png")
        recent = self.store.directory / ("1" * 64 + ".png")
        for path in (old, recent):
            path.write_bytes(PNG)
        os.utime(old, (0, 0))
        self.store.prune()
        self.assertTrue(kept.exists())
        self.assertTrue(recent.exists(), "another poll may have just saved it")
        self.assertFalse(old.exists())


class LinkifyTest(unittest.TestCase):
    def test_plain_text_is_escaped(self):
        self.assertEqual(
            poll.linkify("storms & gusts <severe>"), "storms &amp; gusts &lt;severe&gt;"
        )

    def test_https_url_becomes_a_link_without_trailing_punctuation(self):
        self.assertEqual(
            poll.linkify("More at https://bom.gov.au/x?a=1&b=2."),
            'More at <a href="https://bom.gov.au/x?a=1&amp;b=2">'
            "https://bom.gov.au/x?a=1&amp;b=2</a>.",
        )

    def test_http_url_stays_text(self):
        self.assertEqual(poll.linkify("see http://bom.gov.au/x"), "see http://bom.gov.au/x")


class WarningViewTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store = poll.ImageStore(pathlib.Path(self.directory.name), "warnings")

    def tearDown(self):
        self.directory.cleanup()

    def test_maps_are_saved_as_png_files(self):
        view = poll.warning_view({"id": "A"}, {}, [PNG], self.store)
        [path] = view["images"]
        self.assertTrue(path.endswith(".png"))
        self.assertEqual(pathlib.Path(path).read_bytes(), PNG)
        self.assertEqual(pathlib.Path(path).parent, self.store.directory)

    def test_shaped_as_the_widget_reads_it(self):
        summary = {
            "id": "IDV21013",
            "title": "<p>Severe Thunderstorm Warning</p> <p>for DAMAGING WINDS</p>",
            "issue_type": "Update",
            "issue_datetime_utc": "2026-10-24T00:00:00Z",
            "expires_datetime_utc": "2026-10-25T00:00:00Z",
        }
        detail = {
            "sub_title": "<p>Central District.</p>",
            "info": [
                {"headline": "Storms & hail.", "summary": "<p>Rising<script>x</script></p>"},
                {"situation": "See https://bom.gov.au."},
            ],
            "next_issue": "Next at 8 pm.",
        }
        view = poll.warning_view(summary, detail, [], self.store)
        self.assertEqual(
            view,
            {
                "id": "IDV21013",
                "title": "Severe Thunderstorm Warning for DAMAGING WINDS",
                "phase": "update",
                "issue_time": "2026-10-24T00:00:00Z",
                "expiry_time": "2026-10-25T00:00:00Z",
                "html": "<p>Central District.</p><p>Storms &amp; hail.</p><p>Rising</p>"
                '<p>See <a href="https://bom.gov.au">https://bom.gov.au</a>.</p>'
                "<p>Next at 8 pm.</p>",
                "images": [],
            },
        )

    def test_summary_without_detail_falls_back(self):
        view = poll.warning_view(
            {"id": "A", "short_title": "Sheep Graziers Warning"}, {}, [], self.store
        )
        self.assertEqual(view["title"], "Sheep Graziers Warning")
        self.assertEqual(view["html"], "")


class WarningMapsTest(unittest.TestCase):
    def test_each_map_once_and_only_sane_pngs(self):
        detail = {
            "info": [
                {"link_image": "/products/IDN21041"},
                {"link_image": "/products/IDN21041"},
                {"link_image": "/products/IDN21042"},
                {"link_image": "/products/IDN21043"},
                {"link_image": "https://elsewhere/x.png"},
                {"link_image": "/products/../x"},
            ]
        }
        api = FakeApi(
            {
                "/products/IDN21041": PNG,
                "/products/IDN21042": EPS,
                "/products/IDN21043": http_error(500),
            }
        )
        self.assertEqual(poll.warning_maps(api, detail), [PNG])
        self.assertEqual(
            api.requested, ["/products/IDN21041", "/products/IDN21042", "/products/IDN21043"]
        )

    def test_maps_are_capped(self):
        detail = {"info": [{"link_image": f"/products/IDN{i}"} for i in range(20)]}
        api = FakeApi({f"/products/IDN{i}": PNG for i in range(20)})
        self.assertEqual(len(poll.warning_maps(api, detail)), poll.MAX_IMAGES)


if __name__ == "__main__":
    unittest.main()
