# SPDX-FileCopyrightText: 2026 Mark Hellewell <aussieweather.sandlot200@passinbox.com>
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Fetch one location's weather from the BoM API and print it as JSON.

ScriptRunner.qml runs this, for WeatherSource, through Plasma's executable
engine as

    python3 -I poll.py VERSION PLACE QUERY

PLACE is a BoM place ID, the cached result of an earlier lookup; when it is
empty, QUERY ("Suburb STATE") is resolved first. Every outcome is one JSON
object on stdout carrying "ok"; the exit status is always 0.

The API is the one BoM's own website uses (api.bom.gov.au/apikey/v1). It is
undocumented; BoM closed the older api.weather.bom.gov.au/v1 to every
client other than its website on 2026-12-09. A place has a forecast grid
cell, a precis forecast area and nearby observation stations: forecasts
come from the cell, observations from the nearest station with a reading.
The output keeps the field names the widget read from the older API.
"""

import base64
import binascii
import collections
import decimal
import grp
import hashlib
import html
import json
import os
import pathlib
import pwd
import re
import resource
import signal
import stat
import struct
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser

API = "https://api.bom.gov.au/apikey/v1"
# The largest response seen, an hourly forecast, is 60 KB; a warning's map
# is fetched on its own, and capped as an image.
MAX_RESPONSE = 4 * 1024 * 1024
MAX_WARNINGS = 20

# A backstop for anything else a hostile reply could make grow: the script
# runs out of memory, not the machine. It needs under 30 MB resident, and
# about 250 MB of address space, most of it the locale archive.
MEMORY_LIMIT = 512 * 1024 * 1024


def limit_memory():
    """Cap this process's address space at MEMORY_LIMIT."""
    _, hard = resource.getrlimit(resource.RLIMIT_AS)
    limit = MEMORY_LIMIT if hard == resource.RLIM_INFINITY else min(hard, MEMORY_LIMIT)
    resource.setrlimit(resource.RLIMIT_AS, (limit, hard))


# The states and territories as BoM names them; OT is the other
# territories (Norfolk, Christmas and the Cocos Islands).
STATES = {"ACT", "NSW", "NT", "OT", "QLD", "SA", "TAS", "VIC", "WA"}
# A BoM place ID: "o2605736537" (Seaford, VIC), "a41316" (Seaford Heights,
# SA), "bwa_pt192" (Dampier, WA). It names a directory and goes in a path,
# so nothing else is taken for one.
PLACE_ID = re.compile(r"[a-z][a-z0-9_]{1,31}")
# A place as the older API named it. Their image directories are left from
# before the switch, and pruned like any former place's.
LEGACY_GEOHASH = re.compile(r"[0-9b-hjkmnp-z]{6}")


# A whole poll's limit. Each read has a 15 s timeout, but a server dripping
# a byte at a time never trips it, and while a poll runs the widget cannot
# start another. A DNS lookup cannot be interrupted, so one can overrun it
# by the resolver's own timeout.
POLL_DEADLINE = 120


class PollTimedOut(BaseException):
    """The poll passed POLL_DEADLINE. A BaseException, so the handlers that
    let one extra fail without the others do not swallow it."""


def _deadline_passed(signum, frame):
    raise PollTimedOut()


class Failure(Exception):
    """A failed poll, of a kind the widget words for the user.

    no_location and not_found mean the configured location needs changing;
    http that BoM answered with an error status; network that BoM could
    not be reached; bad_response that its answer was not what this script
    expects. A permanent failure is not retried: asking again would get
    the same answer.
    """

    def __init__(self, kind, detail="", permanent=False):
        super().__init__(detail)
        self.kind = kind
        self.detail = detail
        self.permanent = permanent


def failure_from(error):
    """ERROR as a Failure."""
    if isinstance(error, Failure):
        return error
    if isinstance(error, PollTimedOut):
        return Failure("network", "BoM took too long to answer")
    if isinstance(error, urllib.error.HTTPError):
        error.close()  # it holds the response
        # A client error will not change on retry; rate limiting will.
        permanent = 400 <= error.code < 500 and error.code != 429
        return Failure("http", f"HTTP {error.code} {error.reason}", permanent)
    if isinstance(error, OSError):
        return Failure("network", str(getattr(error, "reason", error)))
    return Failure("bad_response", f"{type(error).__name__}: {error}")


class HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to another https URL.

    The API is https; a redirect to http (or any other scheme) would drop
    TLS for the rest of the exchange.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith("https://"):
            raise urllib.error.HTTPError(newurl, code, "redirect off https refused", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Api:
    """The BoM API, asked by path: JSON answers, and warning maps."""

    def __init__(self, version):
        self.user_agent = "net.tropism.plasma.aussieweather/" + version
        self.opener = urllib.request.build_opener(HttpsOnlyRedirects)

    def _read(self, path, accept):
        headers = {"User-Agent": self.user_agent, "Accept": accept}
        request = urllib.request.Request(API + path, headers=headers)
        with self.opener.open(request, timeout=15) as response:
            body = response.read(MAX_RESPONSE + 1)
        if len(body) > MAX_RESPONSE:
            raise Failure("bad_response", f"a response over {MAX_RESPONSE} bytes")
        return body

    def json(self, path):
        """The JSON at PATH, parsed."""
        return json.loads(self._read(path, "application/json"))

    def image(self, path):
        """The bytes at PATH, which should be a PNG: the caller checks."""
        return self._read(path, "image/png")


def make_api(version):
    """The API, identifying the widget's VERSION."""
    return Api(version)


def path_with(path, **params):
    """PATH with PARAMS as its query string."""
    return path + "?" + urllib.parse.urlencode(params) if params else path


def split_state(query):
    """QUERY as (place, state), the state None unless the last word is one.

    The state may be written in any case: "seaford vic" is Seaford, VIC.
    """
    words = query.split()
    if len(words) > 1 and words[-1].upper() in STATES:
        return " ".join(words[:-1]), words[-1].upper()
    return " ".join(words), None


# BoM spells abbreviations out: "Mt Buller" is listed as Mount Buller, and
# "Pt Cook" as Point Cook ("Pt" is Port elsewhere).
SPELLED_OUT = {"mt": {"mount"}, "st": {"saint"}, "pt": {"port", "point"}}


def same_word(a, b):
    """Whether two lower-case words are the same, abbreviations aside."""
    return a == b or b in SPELLED_OUT.get(a, ()) or a in SPELLED_OUT.get(b, ())


def same_place(a, b):
    """Whether two place names are the same, abbreviations aside."""
    a, b = a.lower().split(), b.lower().split()
    return len(a) == len(b) and all(map(same_word, a, b))


# The older API answered a shorter search with 403 Forbidden; one or two
# letters match too much to be worth asking about.
MIN_SEARCH = 3


def search(api, place):
    """BoM's places matching PLACE, as dicts; none if it is too short to
    search. Other kinds of result, and malformed ones, are left out."""
    if len(place) < MIN_SEARCH:
        return []
    found = api.json(path_with("/locations/places/autocomplete", name=place, limit=20))
    candidates = found.get("candidates") if isinstance(found, dict) else None
    return [
        c for c in candidates or [] if isinstance(c, dict) and c.get("type", "place") == "place"
    ]


def resolve(api, query):
    """Look QUERY up and return (place ID, display name).

    When QUERY names a state, only places in that state match: "Seaford
    NSW" is not found rather than quietly becoming Seaford, VIC. A last
    word that is not a state and leaves nothing found ("Sydney CBD") is
    dropped, but only a place named what is left will do (abbreviations
    aside): a misspelt "Glen Waverly" is not found, rather than Glen Alice,
    NSW.
    """
    place, state = split_state(query)
    if not place:
        raise Failure("no_location", permanent=True)
    locations = search(api, place)
    if state:
        locations = [l for l in locations if text_field([l], "state").upper() == state]
    elif not locations and len(place.split()) > 1:
        shorter = place.rsplit(None, 1)[0]
        locations = [
            l for l in search(api, shorter) if same_place(text_field([l], "name"), shorter)
        ]
    if not locations:
        raise Failure("not_found", query.strip(), permanent=True)
    location = locations[0]
    place_id = text_field([location], "id")
    if not PLACE_ID.fullmatch(place_id):
        raise Failure("bad_response", "a place without an ID")
    return place_id, text_field([location], "name") + ", " + text_field([location], "state")


def parse_time(value):
    """An API timestamp as an aware datetime, or None if it isn't one: one
    without a time zone could be any of several moments."""
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo is not None else None


def is_current(warning, now):
    """False once BoM has cancelled the warning or it has expired.

    The API keeps listing a cancelled warning (issue type "Cancel") until
    its original expiry, so the type has to be checked as well as the time.
    """
    if text_field([warning], "issue_type").lower() == "cancel":
        return False
    expiry = parse_time(warning.get("expires_datetime_utc"))
    return expiry is None or expiry > now


# Warning bodies are shown as Qt RichText, which fetches <img> sources, hands
# every image to whichever decoder sniffs it, and lays nested tables out in
# time that doubles with each level. So the HTML BoM sends is rebuilt from
# this allowlist rather than passed through: links survive only as https,
# nesting and text are capped, and images leave the markup (see ImageStore).
ALLOWED_TAGS = {
    "a",
    "b",
    "br",
    "div",
    "em",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "i",
    "li",
    "ol",
    "p",
    "pre",
    "span",
    "strong",
    "sub",
    "sup",
    "u",
    "ul",
}
VOID_TAGS = {"br", "hr"}
DROPPED_WITH_CONTENT = {"script", "style"}
MAX_DEPTH = 8
MAX_TEXT = 20000
# RichText's layout time grows with the markup, not only the text, so the
# elements and the whole markup are capped too, and runs of line breaks
# collapse to two. At most MAX_STACK open elements are tracked; deeper ones
# are dropped outright.
MAX_ELEMENTS = 1000
MAX_OUTPUT = 40000
MAX_BREAKS = 2
MAX_STACK = 256
MAX_HREF = 2048

PNG_URI_PREFIX = "data:image/png;base64,"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_IMAGES = 8
# And per poll, across all its warnings.
MAX_POLL_IMAGES = 24
MAX_POLL_IMAGE_BYTES = 16 * 1024 * 1024
# Qt can scale an image up to fill its box: a tiny 1×1024 PNG became a
# raster of gigabytes. Images must be modest, and not extreme in shape.
MAX_IMAGE_SIDE = 2048
MAX_IMAGE_ASPECT = 8

Sanitised = collections.namedtuple("Sanitised", ["html", "images"])


def clip_escaped(escaped, room):
    """Escaped text cut to at most ROOM characters, without splitting an
    entity, named or numeric."""
    if len(escaped) <= room:
        return escaped
    return re.sub(r"&#?\w*$", "", escaped[:room])


def png_dimensions(data):
    """(width, height) from a PNG's header chunk, or None if it has none."""
    if len(data) < 24 or data[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", data[16:24])


def png_bytes(src):
    """The bytes of a data: URI holding a PNG of sane dimensions, else
    None."""
    if not src.lower().startswith(PNG_URI_PREFIX):
        return None
    payload = "".join(src[len(PNG_URI_PREFIX) :].split())
    try:
        data = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        return None
    return checked_png(data)


def checked_png(data):
    """DATA if it is a PNG of sane dimensions, else None."""
    if not data.startswith(PNG_SIGNATURE) or len(data) > MAX_IMAGE_BYTES:
        return None
    size = png_dimensions(data)
    if size is None:
        return None
    width, height = size
    if not (0 < width <= MAX_IMAGE_SIDE and 0 < height <= MAX_IMAGE_SIDE):
        return None
    if max(width, height) > MAX_IMAGE_ASPECT * min(width, height):
        return None
    return data


class _Sanitiser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.images = []
        # Every allowed element still open, as (tag, emitted): one past
        # MAX_DEPTH is tracked but not emitted, so its end tag closes it and
        # not an outer element. depth (emitted ones) and open_count keep each
        # step's bookkeeping constant-time.
        self.stack = []
        self.open_count = collections.Counter()
        self.depth = 0
        self.dropping = 0
        self.text_left = MAX_TEXT
        self.output_left = MAX_OUTPUT
        self.elements_left = MAX_ELEMENTS
        self.breaks = 0
        # Set once a budget is spent: nothing more is emitted, and result()
        # closes what is open.
        self.full = False

    def emit(self, markup):
        self.out.append(markup)
        self.output_left -= len(markup)
        if self.output_left <= 0:
            self.full = True

    def handle_starttag(self, tag, attrs):
        if tag in DROPPED_WITH_CONTENT:
            self.dropping += 1
            return
        if self.dropping or self.full:
            return
        if tag == "img":
            data = png_bytes(dict(attrs).get("src") or "")
            if data is not None and len(self.images) < MAX_IMAGES:
                self.images.append(data)
            return
        if tag not in ALLOWED_TAGS:
            return
        if tag == "br":
            if self.breaks >= MAX_BREAKS:
                return
            self.breaks += 1
        else:
            self.breaks = 0
        if tag == "a":
            href = dict(attrs).get("href") or ""
            if not href.lower().startswith("https://") or len(href) > MAX_HREF:
                return
            start = f'<a href="{html.escape(href, quote=True)}">'
        else:
            start = "<" + tag + ">"
        # A tag that does not fit what is left of the output is left out.
        fits = len(start) <= self.output_left
        if tag in VOID_TAGS:
            if self.elements_left > 0 and fits:
                self.elements_left -= 1
                self.emit(start)
            return
        if len(self.stack) >= MAX_STACK:
            return
        emitted = self.depth < MAX_DEPTH and self.elements_left > 0 and fits
        if emitted:
            self.elements_left -= 1
            self.depth += 1
            self.emit(start)
        self.stack.append((tag, emitted))
        self.open_count[tag] += 1

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in DROPPED_WITH_CONTENT:
            self.dropping = max(0, self.dropping - 1)
            return
        if self.full or not self.open_count[tag]:
            return
        while self.stack:
            closing, emitted = self.stack.pop()
            self.open_count[closing] -= 1
            if emitted:
                self.depth -= 1
                self.emit("</" + closing + ">")
            if closing == tag:
                break

    def handle_data(self, data):
        if self.dropping or self.full:
            return
        if data.strip():
            self.breaks = 0
        if len(data) > self.text_left:
            data = data[: self.text_left] + "…"
            self.full = True
        self.text_left -= len(data)
        if self.text_left <= 0:
            self.full = True
        # Escaping lengthens text ("&" is five characters): the budget is
        # for what is emitted.
        escaped = html.escape(data, quote=False)
        if len(escaped) > self.output_left:
            escaped = clip_escaped(escaped, self.output_left) + "…"
            self.full = True
        self.emit(escaped)

    def result(self):
        self.close()
        closing = "".join("</" + t + ">" for t, emitted in reversed(self.stack) if emitted)
        return Sanitised("".join(self.out) + closing, self.images)


def sanitise(markup):
    """MARKUP rebuilt from the allowlist, safe to show as RichText, and the
    PNG images taken out of it."""
    sanitiser = _Sanitiser()
    sanitiser.feed(markup)
    return sanitiser.result()


CACHE_NAME = "net.tropism.plasma.aussieweather"
IMAGE_NAME = re.compile(r"[0-9a-f]{64}\.png")
TEMP_NAME = re.compile(r"tmp\w+\.tmp")


def user_cache():
    """The user's cache directory: $XDG_CACHE_HOME, else ~/.cache."""
    cache = os.environ.get("XDG_CACHE_HOME") or ""
    return pathlib.Path(cache) if os.path.isabs(cache) else pathlib.Path.home() / ".cache"


def group_is_private(gid):
    """Whether group GID is the user's alone: the user-private group
    Debian, Ubuntu and Fedora give each user, with no other members. Their
    sessions' umask (002) leaves directories group-writable.

    Members are those the group lists and the accounts whose primary group
    it is. Accounts from a directory service that does not enumerate them
    (sssd's default) cannot be listed, so are not seen.
    """
    try:
        group = grp.getgrgid(gid)
        user = pwd.getpwuid(os.getuid())
    except KeyError:
        return False
    others = set(group.gr_mem) | {a.pw_name for a in pwd.getpwall() if a.pw_gid == gid}
    return gid == user.pw_gid and group.gr_name == user.pw_name and others <= {user.pw_name}


def private_cache(path, create):
    """Check the user's cache directory, symlinks followed, is the user's
    and nobody else can write to it. Made (0700) if it is missing and
    CREATE. False if missing and not made; PermissionError if not
    private."""
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        info = path.stat()
    except FileNotFoundError:
        return False
    others = info.st_mode & 0o002 or (info.st_mode & 0o020 and not group_is_private(info.st_gid))
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or others:
        raise PermissionError(f"{path} is not a private directory")
    return True


def private_directory(path, create):
    """Check PATH, one of the widget's own directories, is a real directory
    of the user's (not a symlink), and make it 0700: made so if missing and
    CREATE, tightened if a umask of 002 or an older build left it open.
    False if missing and not made; PermissionError if not the user's."""
    if create:
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise PermissionError(f"{path} is not a private directory")
    if info.st_mode & 0o077:
        path.chmod(0o700)
    return True


class ImageStore:
    """Warning images, as PNG files the widget shows with a QML Image.

    A data: image left in RichText is handed to every image plugin's
    sniffer before the PNG decoder (LibRaw claims some PNG-signature data
    by its size alone); a QML Image of a .png file goes to the PNG decoder.
    Files are named by their content's hash.

    The user's cache must be the user's and nobody else's to write, and the
    widget's directories under it real directories of the user's, kept
    0700: anyone who could place one could point it elsewhere or plant
    files. If not, nothing is stored, and problem says why.
    """

    # An unreferenced file younger than this may belong to a poll still
    # running (the location changed mid-poll), so prune leaves it.
    PRUNE_AFTER = 600

    def __init__(self, cache, *names):
        self.cache = cache
        self.directory = cache.joinpath(*names)
        self._own = [cache.joinpath(*names[:n]) for n in range(1, len(names) + 1)]
        self.kept = set()
        self.saved_bytes = 0
        self.problem = ""

    def _make_private(self):
        """Make the directories that are missing, and check all are
        private; OSError if one is not."""
        private_cache(self.cache, create=True)
        for path in self._own:
            private_directory(path, create=True)

    def secure_existing(self):
        """Tighten the widget's existing directories to 0700, as
        _make_private() does but making none; whether they all exist and
        are private now."""
        try:
            return private_cache(self.cache, create=False) and all(
                private_directory(path, create=False) for path in self._own
            )
        except OSError:
            return False

    def save(self, data):
        """Store DATA; its file's path, or None once this poll has saved
        MAX_POLL_IMAGES images or MAX_POLL_IMAGE_BYTES, or if the directory
        is not private (problem says why)."""
        if len(self.kept) >= MAX_POLL_IMAGES or self.saved_bytes + len(data) > MAX_POLL_IMAGE_BYTES:
            return None
        name = hashlib.sha256(data).hexdigest() + ".png"
        path = self.directory / name
        try:
            self._make_private()
            if self._holds(path, data):
                os.utime(path)  # still shown: not one for prune
            else:
                with tempfile.NamedTemporaryFile(
                    dir=self.directory, suffix=".tmp", delete=False
                ) as f:
                    f.write(data)
                os.replace(f.name, path)
        except OSError as e:
            self.problem = str(e)
            return None
        self.saved_bytes += len(data)
        self.kept.add(name)
        return str(path)

    @staticmethod
    def _holds(path, data):
        """Whether PATH is a regular file of the user's, with no other link,
        holding DATA. A file planted while an older build left the directory
        open, or one linked from elsewhere, could be changed later by
        whoever planted it, so is replaced instead. Its type is checked
        before it is read: reading a FIFO would block."""
        try:
            info = path.lstat()
        except FileNotFoundError:
            return False
        return (
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and info.st_nlink == 1
            and path.read_bytes() == data
        )

    def prune(self, older_than=PRUNE_AFTER):
        """Delete the images and leftover temporary files no current
        warning shows, once OLDER_THAN seconds old. Anything else in the
        directory is not ours and is left; a file another poll removes
        meanwhile is skipped. A directory that is missing or not private is
        skipped quietly: housekeeping, not worth an error. Whether it was
        pruned."""
        if not self.secure_existing():
            return False
        cutoff = time.time() - older_than
        for path in self.directory.iterdir():
            if path.name in self.kept:
                continue
            if not (IMAGE_NAME.fullmatch(path.name) or TEMP_NAME.fullmatch(path.name)):
                continue
            try:
                info = path.lstat()
                if not stat.S_ISDIR(info.st_mode) and info.st_mtime < cutoff:
                    path.unlink()
            except FileNotFoundError:
                pass
        return True


# Another widget may still show a place this one has left, and refreshes
# its images' age each poll, so they go only when a day old.
FORMER_PLACE_AFTER = 24 * 3600


def prune_former_places(cache, place_id):
    """Tidy the image directories of places other than PLACE_ID's, removing
    each once empty. Nothing is touched unless the directories above them
    are private."""
    if not ImageStore(cache, CACHE_NAME, "warnings").secure_existing():
        return
    try:
        places = [
            p
            for p in (cache / CACHE_NAME / "warnings").iterdir()
            if p.name != place_id
            and (PLACE_ID.fullmatch(p.name) or LEGACY_GEOHASH.fullmatch(p.name))
        ]
    except OSError:
        return
    for place in places:
        if ImageStore(cache, CACHE_NAME, "warnings", place.name).prune(FORMER_PLACE_AFTER):
            try:
                place.rmdir()
            except OSError:
                pass


HTTPS_URL = re.compile(r'https://[^\s<>"]+')
TRAILING_PUNCTUATION = re.compile(r"[.,;:!?)\]}'\"]+$")
LOOKS_LIKE_HTML = re.compile(r"<[a-z!/]", re.IGNORECASE)


def linkify(text):
    """Plain TEXT as RichText: escaped, with bare https URLs made links.

    Trailing sentence punctuation stays outside the link, so a sentence
    ending in a URL works. It keeps to the budgets of sanitised HTML: at
    most MAX_TEXT of text, MAX_ELEMENTS links and MAX_OUTPUT of markup.
    """
    cut = len(text) > MAX_TEXT
    text = text[:MAX_TEXT]
    pieces = []  # (markup, whether it is a link)
    last = 0
    for links, match in enumerate(HTTPS_URL.finditer(text)):
        if links >= MAX_ELEMENTS:
            break
        url = match.group(0)
        trail = TRAILING_PUNCTUATION.search(url)
        if trail:
            url = url[: trail.start()]
        pieces.append((html.escape(text[last : match.start()], quote=False), False))
        if len(url) <= MAX_HREF:
            pieces.append(
                (f'<a href="{html.escape(url)}">{html.escape(url, quote=False)}</a>', True)
            )
        else:
            pieces.append((html.escape(url, quote=False), False))
        last = match.start() + len(url)
    pieces.append((html.escape(text[last:], quote=False), False))
    out = []
    room = MAX_OUTPUT
    for markup, is_link in pieces:
        if len(markup) > room:
            if not is_link:
                out.append(clip_escaped(markup, room))
            cut = True
            break
        out.append(markup)
        room -= len(markup)
    if cut:
        out.append("…")
    return "".join(out)


def text_field(records, *names):
    """The first non-empty string held by one of NAMES, in order, in any of
    RECORDS, in order; else "". A field of another type is treated as
    missing."""
    for name in names:
        for record in records:
            value = record.get(name)
            if isinstance(value, str) and value:
                return value
    return ""


def dig(record, *keys):
    """The dict at KEYS within RECORD, one key per level; {} where a level
    is missing or not a dict."""
    for key in keys:
        record = record.get(key) if isinstance(record, dict) else None
    return record if isinstance(record, dict) else {}


def number(value):
    """VALUE if it is a number, else None: BoM sends null for a reading
    not taken, and that must not show as 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def rounded(value):
    """VALUE, a number, rounded to a whole one; else None."""
    value = number(value)
    return None if value is None else round(value)


def kmh(mps):
    """A speed in m/s as whole km/h, as the older API gave it; else None.
    BoM's m/s figures are whole km/h converted (3.056 is 11 km/h)."""
    mps = number(mps)
    return None if mps is None else round(mps * 3.6)


COMPASS = [
    "N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
    "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW",
]  # fmt: skip


def compass(degrees):
    """A bearing in degrees as one of the 16 compass points; else ""."""
    degrees = number(degrees)
    return "" if degrees is None else COMPASS[round(degrees % 360 / 22.5) % 16]


# BoM's icon codes and the descriptors the older API named them by, which
# the widget maps to icons. 5 and 7 have not been seen; a day without a
# descriptor gets its icon from its text.
ICON_CODES = {
    1: "sunny",
    2: "clear",
    3: "partly_cloudy",
    4: "cloudy",
    6: "hazy",
    8: "light_rain",
    9: "windy",
    10: "fog",
    11: "shower",
    12: "rain",
    13: "dusty",
    14: "frost",
    15: "snow",
    16: "storm",
    17: "light_shower",
    18: "heavy_shower",
    19: "tropical_cyclone",
}


def icon_descriptor(code):
    """The descriptor for BoM's icon CODE; else None."""
    code = rounded(code)
    return None if code is None else ICON_CODES.get(code)


def uv_category(index):
    """The UV category of a whole UV INDEX, spelt as the older API spelt
    it; else ""."""
    if index is None:
        return ""
    for top, category in ((2, "low"), (5, "moderate"), (7, "high"), (10, "veryhigh")):
        if index <= top:
            return category
    return "extreme"


# ── The place ───────────────────────────────────────────────────────────

# Stations with a thermometer, nearest first: a place's nearest station
# may measure only wind (Frankston Beach does).
STATION_FILTER = "nearby_type:bom_stn,capability:SENSOR_TEMPERATURE_DB"
STATION_RADIUS = 100000
MAX_STATIONS = 4
STATION_ID = re.compile(r"\d{1,8}")
AREA_CODE = re.compile(r"[A-Z]{2,3}_[A-Z]{2}\d{3}")
TIMEZONE = re.compile(r"[A-Za-z_]+(/[A-Za-z_-]+){1,2}")


class Place:
    """What a poll needs to know of a place, from BoM's details of it."""

    def __init__(self, details):
        place = dig(details, "place")
        grid = dig(place, "gridcells", "forecast")
        hierarchy = dig(place, "location_hierarchy")
        coordinate = dig(place, "coordinate")
        x, y = grid.get("x"), grid.get("y")
        if not all(isinstance(n, int) and not isinstance(n, bool) for n in (x, y)):
            raise Failure("bad_response", "a place without a forecast grid cell")
        # Off the grid, -1: Lord Howe Island has no grid forecast at all.
        self.grid = (x, y) if x >= 0 and y >= 0 else None
        self.timezone = text_field([place], "timezone")
        self.longitude = number(coordinate.get("longitude"))
        self.latitude = number(coordinate.get("latitude"))
        if not TIMEZONE.fullmatch(self.timezone):
            raise Failure("bad_response", "a place without a time zone")
        if self.longitude is None or self.latitude is None:
            raise Failure("bad_response", "a place without coordinates")
        precis = text_field([dig(hierarchy, "precis_fcst")], "aac")
        self.precis_area = precis if AREA_CODE.fullmatch(precis) else ""
        self.stations = stations_of(hierarchy)

    def grid_path(self, kind):
        """The path of the forecast of KIND (daily, 1hourly, 3hourly) for
        the place's grid cell; it must have one."""
        x, y = self.grid
        return path_with(f"/forecasts/{kind}/{x}/{y}", timezone=self.timezone)

    def warning_area(self):
        """The place's coordinates as the warnings list takes them: cut
        towards zero to two decimal places, as BoM's website sends them."""
        cut = [
            decimal.Decimal(str(n)).quantize(decimal.Decimal("0.01"), rounding=decimal.ROUND_DOWN)
            for n in (self.longitude, self.latitude)
        ]
        return f"{cut[0]},{cut[1]}"


def stations_of(hierarchy):
    """The place's stations, nearest first, at most MAX_STATIONS."""
    nearby = hierarchy.get("nearby")
    candidates = [hierarchy.get("nearest")] + (nearby if isinstance(nearby, list) else [])
    stations, seen = [], set()
    for station in candidates:
        if not isinstance(station, dict):
            continue
        sid = str(station.get("id", ""))
        if STATION_ID.fullmatch(sid) and sid not in seen:
            seen.add(sid)
            stations.append(station)
    return stations[:MAX_STATIONS]


def place_details(api, place_id):
    """The Place PLACE_ID names."""
    path = path_with(
        "/locations/places/details/place/" + place_id,
        filter=STATION_FILTER,
        radius=STATION_RADIUS,
        nearby_limit=MAX_STATIONS,
    )
    return Place(api.json(path))


# ── Observations ────────────────────────────────────────────────────────

# Older readings are a station that has stopped reporting.
MAX_OBSERVATION_AGE = timedelta(minutes=90)


def observations_for(api, place, now):
    """The latest observations from the nearest of the place's stations
    with a temperature at most MAX_OBSERVATION_AGE old. If none has one,
    the nearest station's that are that recent, without a temperature
    (Frankston Beach measures wind alone): wind is still worth showing.
    {} if no station has reported that recently. A station BoM has no
    observations for (404) is passed over."""
    without_temperature = {}
    for station in place.stations:
        path = path_with(
            f"/observations/latest/{station['id']}/atm/surf_air", include_qc_results="false"
        )
        try:
            found = api.json(path)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            e.close()
            continue
        obs = dig(found, "obs")
        observed = parse_time(obs.get("datetime_utc"))
        if observed is None or now - observed > MAX_OBSERVATION_AGE:
            continue
        if number(dig(obs, "temp").get("dry_bulb_1min_cel")) is None:
            without_temperature = without_temperature or observation_view(found, station)
            continue
        return observation_view(found, station)
    return without_temperature


def observation_view(found, station):
    """A station's latest observations, FOUND, as the widget shows them."""
    obs = dig(found, "obs")
    temp = dig(obs, "temp")
    wind = dig(obs, "wind")
    identity = dig(found, "stn", "identity")
    return {
        "temp": number(temp.get("dry_bulb_1min_cel")),
        "temp_feels_like": number(temp.get("apparent_1min_cel")),
        "humidity": number(temp.get("rel_hum_percent")),
        "rain_since_9am": number(dig(obs, "precip").get("since_0900lct_total_mm")),
        "wind": {
            "speed_kilometre": kmh(wind.get("speed_10m_mps")),
            "direction": text_field([wind], "dirn_10m_ord") or compass(wind.get("dirn_10m_deg_t")),
        },
        "gust": {"speed_kilometre": kmh(wind.get("gust_speed_10m_mps"))},
        "station": {
            "name": text_field([identity, station], "bom_stn_name", "name"),
            "distance": number(station.get("distance")),
        },
    }


# ── Forecasts ───────────────────────────────────────────────────────────


def by_date(found, kind):
    """FOUND's daily entries by their date_utc, each the dict at KIND
    within it (or the whole entry for an empty KIND)."""
    days = dig(found, "fcst").get("daily")
    return {
        day["date_utc"]: dig(day, *kind) if kind else day
        for day in (days if isinstance(days, list) else [])
        if isinstance(day, dict) and isinstance(day.get("date_utc"), str)
    }


# Sunrise and sunset, and a forecast's words, are extras: without them the
# days still show, with no sun times or words (and night by the hourly
# slot), so a failure to get them is deliberately ignored. Nothing is kept
# of a failure: the next poll asks again.


def sun_times(api, place):
    """Sunrise and sunset by date_utc, for the days around now; {} if they
    cannot be had (see above)."""
    try:
        found = api.json(f"/forecasts/astro/{place.longitude}/{place.latitude}")
    except Exception as e:  # noqa: BLE001 (see above)
        failure_from(e)  # closes an HTTP error's response
        return {}
    return by_date(found, ("astro",))


def forecast_texts(api, place):
    """The precis area's forecast words by date_utc; {} if the place has
    no precis area, or they cannot be had (see above)."""
    if not place.precis_area:
        return {}
    path = path_with("/forecasts/texts", aac=place.precis_area, timezone=place.timezone)
    try:
        found = api.json(path)
    except Exception as e:  # noqa: BLE001 (see above)
        failure_from(e)  # closes an HTTP error's response
        return {}
    return by_date(found, ("atm", "surf_air", "weather"))


def daily_for(api, place, sun):
    """The daily forecast, from BoM's first day on, as the widget shows it;
    empty off the grid."""
    if place.grid is None:
        return []
    days = by_date(api.json(place.grid_path("daily")), ())
    texts = forecast_texts(api, place)
    return [day_view(day, texts.get(date, {}), sun.get(date, {})) for date, day in days.items()]


def day_view(day, words, sun):
    """One DAY of the daily forecast, with its WORDS and SUN times."""
    air = dig(day, "atm", "surf_air")
    uv = rounded(dig(air, "radiation").get("uv_clear_sky_max_code"))
    return {
        "date": day["date_utc"],
        "short_text": text_field([words], "precis_text"),
        "extended_text": text_field(
            [words], "locality_text", "metropolitan_text", "public_district_text", "region_text"
        ),
        "icon_descriptor": icon_descriptor(dig(air, "weather").get("icon_code")),
        "temp_max": number(air.get("temp_max_cel")),
        "temp_min": number(air.get("temp_min_cel")),
        "rain": {"chance": rounded(dig(air, "precip").get("any_probability_percent"))},
        "uv": {"max_index": uv, "category": uv_category(uv)},
        "astronomical": {
            "sunrise_time": text_field([sun], "sunrise_utc") or None,
            "sunset_time": text_field([sun], "sunset_utc") or None,
        },
    }


def daylight(sun):
    """The (sunrise, sunset) pairs in SUN, as datetimes."""
    pairs = []
    for times in sun.values():
        rise, set_ = parse_time(times.get("sunrise_utc")), parse_time(times.get("sunset_utc"))
        if rise and set_:
            pairs.append((rise, set_))
    return pairs


def entries(found, kind):
    """FOUND's entries of KIND (1hourly, 3hourly), from every day. Unlike
    the daily forecast's, these responses list their days."""
    days = found.get("fcst") if isinstance(found, dict) else None
    out = []
    for day in days if isinstance(days, list) else []:
        items = day.get(kind) if isinstance(day, dict) else None
        out += [i for i in (items if isinstance(items, list) else []) if isinstance(i, dict)]
    return out


def hourly_for(api, place, sun, now):
    """The hourly forecast from the current hour on; empty off the grid,
    or where BoM offers none (404).

    The hourly forecast has no weather or chance of rain: those come from
    the three-hourly period each hour falls in.
    """
    if place.grid is None:
        return []
    try:
        hours = entries(api.json(place.grid_path("1hourly")), "1hourly")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            e.close()
            return []
        raise
    periods = []
    for period in entries(api.json(place.grid_path("3hourly")), "3hourly"):
        start = parse_time(period.get("start_time_utc"))
        end = parse_time(period.get("end_time_utc"))
        if start and end:
            periods.append((start, end, dig(period, "atm", "surf_air")))
    this_hour = now.replace(minute=0, second=0, microsecond=0)
    days = daylight(sun)
    out = []
    for hour in hours:
        start = parse_time(hour.get("time_utc"))
        if start is None or start < this_hour:
            continue
        period = next((air for first, end, air in periods if first <= start < end), {})
        out.append(hour_view(hour, period, days))
    return out


def hour_view(hour, period, days):
    """One HOUR of the hourly forecast, with the weather of its three-hourly
    PERIOD; night unless it starts between a sunrise and sunset in DAYS."""
    air = dig(hour, "atm", "surf_air")
    wind = dig(air, "wind")
    start = parse_time(hour["time_utc"])
    return {
        "time": hour["time_utc"],
        "temp": number(air.get("temp_cel")),
        "temp_feels_like": number(air.get("temp_apparent_cel")),
        "relative_humidity": number(air.get("hum_relative_percent")),
        "dew_point": number(air.get("temp_dew_pt_cel")),
        "wind": {
            "speed_kilometre": kmh(wind.get("speed_10m_avg_mps")),
            "direction": compass(wind.get("dirn_10m_deg_t")),
            "gust_speed_kilometre": kmh(wind.get("gust_speed_10m_max_mps")),
        },
        "uv": rounded(dig(air, "radiation").get("uv_clear_sky_code")),
        "rain": {"chance": rounded(dig(period, "precip").get("precip_any_probability_percent"))},
        "icon_descriptor": icon_descriptor(dig(period, "weather").get("icon_code")),
        "is_night": bool(days) and not any(rise <= start < set_ for rise, set_ in days),
    }


# ── Warnings ────────────────────────────────────────────────────────────

# A warning's body, in order: the warning's own parts, each section's,
# then its closing ones. Each may be HTML or plain text.
WARNING_HEAD = ("sub_title", "issued_at")
SECTION_PARTS = ("headline", "summary", "situation", "for_text", "prediction")
WARNING_TAIL = ("advice", "instruction", "validity_text", "next_issue", "postamble1")
# A section's map, "/products/IDN21041".
PRODUCT_PATH = re.compile(r"/products/[A-Z0-9]{1,20}")


class _PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_endtag(self, tag):
        self.parts.append(" ")


def plain_text(markup):
    """MARKUP's text, without tags, entities decoded and spaces collapsed:
    BoM's warning titles can carry paragraph tags, and the widget shows a
    title as plain text."""
    parser = _PlainText()
    parser.feed(markup)
    parser.close()
    return " ".join("".join(parser.parts).split())


def as_markup(text):
    """TEXT, HTML or plain, as HTML: plain text is escaped, its https URLs
    made links."""
    return text if LOOKS_LIKE_HTML.search(text) else "<p>" + linkify(text) + "</p>"


def sections_of(detail):
    """The sections of a warning's DETAIL."""
    info = detail.get("info")
    return [s for s in info if isinstance(s, dict)] if isinstance(info, list) else []


def warning_body(detail):
    """A warning's body as HTML, to be sanitised, from its DETAIL."""
    parts = [text_field([detail], name) for name in WARNING_HEAD]
    for section in sections_of(detail):
        parts += [text_field([section], name) for name in SECTION_PARTS]
    parts += [text_field([detail], name) for name in WARNING_TAIL]
    return "".join(as_markup(part) for part in parts if part.strip())


def warning_maps(api, detail):
    """The PNG maps of a warning's DETAIL, each once, at most MAX_IMAGES.
    A map that fails to load, or is not a PNG of sane dimensions, is left
    out: the warning reads without it."""
    links = []
    for section in sections_of(detail):
        link = text_field([section], "link_image")
        if PRODUCT_PATH.fullmatch(link) and link not in links:
            links.append(link)
    maps = []
    for link in links[:MAX_IMAGES]:
        try:
            data = checked_png(api.image(link))
        except Exception as e:  # noqa: BLE001 (see above)
            failure_from(e)  # closes an HTTP error's response
            continue
        if data:
            maps.append(data)
    return maps


def warning_view(summary, detail, maps, images):
    """The fields of a warning the widget shows, from its SUMMARY in the
    list and its DETAIL: its body as safe RichText, and the paths of its
    images (any in the body, then its MAPS), saved in the ImageStore
    IMAGES."""
    records = [detail, summary]
    body_html, pngs = sanitise(warning_body(detail))
    return {
        "id": text_field(records, "id"),
        "title": plain_text(text_field(records, "title", "short_title")),
        "phase": text_field(records, "issue_type").lower(),
        "issue_time": text_field(records, "issue_datetime_utc"),
        "expiry_time": text_field(records, "expires_datetime_utc"),
        "html": body_html,
        "images": [path for path in map(images.save, [*pngs, *maps]) if path],
    }


def warnings_for(api, place, now, images):
    """The place's current warnings, each read from its detail and then
    its summary."""
    listed = api.json(
        path_with("/warnings/list", area_type="coordinate", area_code=place.warning_area())
    )
    warnings = []
    for warning in listed.get("warnings") or []:
        if not isinstance(warning, dict) or not is_current(warning, now):
            continue
        if len(warnings) >= MAX_WARNINGS:
            break
        wid = text_field([warning], "id").strip()
        detail, maps = {}, []
        if wid:
            # Without its detail a warning still shows, by its summary's
            # title, so a detail that fails to load or makes no sense is
            # skipped rather than failing every warning.
            try:
                found = api.json("/warnings/warning/" + urllib.parse.quote(wid, safe=""))
                detail = dig(found, "warning")
                maps = warning_maps(api, detail)
            except Exception as e:  # noqa: BLE001 (see above)
                failure_from(e)  # closes an HTTP error's response
        warnings.append(warning_view(warning, detail, maps, images))
    return warnings


# ── Answers kept between polls ──────────────────────────────────────────

# A poll asks for nine things or more. A place's details and its sun times
# change seldom, and BoM says when it will next issue each forecast, so
# those answers are kept on disk between polls. Observations and warnings
# are always asked for: they are what a poll is for.
DETAILS_KEEP = timedelta(hours=24)
SUN_KEEP = timedelta(hours=24)
# A forecast is kept until BoM's next issue of it, but no longer than this.
FORECAST_KEEP = timedelta(hours=6)
# A kept answer not used for this long is pruned; none is kept longer.
RESPONSE_PRUNE_AFTER = 2 * DETAILS_KEEP
RESPONSE_NAME = re.compile(r"[0-9a-f]{64}\.json")


def kept_until(path, body, now):
    """Until when the answer BODY to PATH may be used instead of asking
    again, from NOW; None if it is not kept."""
    if path.startswith("/locations/places/"):
        return now + DETAILS_KEEP
    if path.startswith("/forecasts/astro/"):
        return now + SUN_KEEP
    if path.startswith("/forecasts/"):
        next_issue = parse_time(dig(body, "meta").get("issue_time_next_utc"))
        if next_issue is None or next_issue <= now:
            return None  # due, or BoM is late: ask each poll until it is out
        return min(next_issue, now + FORECAST_KEEP)
    return None


class ResponseCache:
    """API answers kept on disk, each until its expiry, in a private
    directory of the widget's (see ImageStore). A kept answer that is
    missing, unreadable, not the user's or expired is asked for again.
    Failing to keep one is not an error: keeping only saves requests."""

    def __init__(self, cache):
        self.cache = cache
        self._own = [cache / CACHE_NAME, cache / CACHE_NAME / "responses"]
        self.directory = self._own[-1]

    def _private(self, create):
        return private_cache(self.cache, create) and all(
            private_directory(path, create) for path in self._own
        )

    def _file(self, path):
        return self.directory / (hashlib.sha256(path.encode()).hexdigest() + ".json")

    def get(self, path, now):
        """The kept answer to PATH, if it is still good at NOW; else None."""
        try:
            if not self._private(create=False):
                return None
            file = self._file(path)
            info = file.lstat()
            # Its type is checked before it is read: reading a FIFO would
            # block.
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                return None
            if info.st_size > 2 * MAX_RESPONSE:
                return None
            entry = json.loads(file.read_bytes())
        except (OSError, ValueError):
            return None
        if not isinstance(entry, dict) or entry.get("path") != path:
            return None
        expires = parse_time(entry.get("expires"))
        if expires is None or expires <= now:
            return None
        return entry.get("body")

    def put(self, path, body, expires):
        """Keep BODY as the answer to PATH until EXPIRES."""
        entry = {"path": path, "expires": expires.isoformat(), "body": body}
        try:
            self._private(create=True)
            with tempfile.NamedTemporaryFile(
                "w", dir=self.directory, suffix=".tmp", delete=False
            ) as f:
                json.dump(entry, f)
            os.replace(f.name, self._file(path))
        except OSError:
            pass

    def prune(self, older_than=RESPONSE_PRUNE_AFTER):
        """Delete kept answers, and leftover temporary files, not written
        for OLDER_THAN. Anything else in the directory is not ours."""
        try:
            if not self._private(create=False):
                return
            cutoff = time.time() - older_than.total_seconds()
            for file in self.directory.iterdir():
                if not (RESPONSE_NAME.fullmatch(file.name) or TEMP_NAME.fullmatch(file.name)):
                    continue
                try:
                    info = file.lstat()
                    if not stat.S_ISDIR(info.st_mode) and info.st_mtime < cutoff:
                        file.unlink()
                except FileNotFoundError:
                    pass
        except OSError:
            pass


class CachedApi:
    """The API, answering from a ResponseCache what it can at NOW."""

    def __init__(self, api, responses, now):
        self.api = api
        self.responses = responses
        self.now = now

    def json(self, path):
        body = self.responses.get(path, self.now)
        if body is not None:
            return body
        body = self.api.json(path)
        expires = kept_until(path, body, self.now)
        if expires is not None:
            self.responses.put(path, body, expires)
        return body

    def image(self, path):
        return self.api.image(path)


def collect(api, place_id, query, now, cache):
    """Everything the widget shows, as one JSON-ready dict."""
    if not query.strip():
        raise Failure("no_location", permanent=True)
    out = {"ok": True}
    if not PLACE_ID.fullmatch(place_id):
        place_id = ""
    place = None
    if place_id:
        try:
            place = place_details(api, place_id)
        except urllib.error.HTTPError as e:
            # BoM no longer knows the cached place: look it up again.
            if e.code != 404:
                raise
            e.close()
            place_id = ""
    if not place_id:
        place_id, out["locationName"] = resolve(api, query)
        place = place_details(api, place_id)
    out["placeId"] = place_id
    out[OLD_QML_KEY] = place_id
    sun = sun_times(api, place)
    out["observations"] = observations_for(api, place, now)
    # One more day than the widget shows: just after local midnight BoM
    # can still list the day that ended, which the widget skips.
    out["forecast"] = daily_for(api, place, sun)[:8]
    # The hourly forecast and warnings are extras: if one fails, the rest is
    # still worth showing. None means unknown, so the widget keeps what it
    # had; an empty list would mean there are none.
    try:
        # More than the widget shows: it drops slots that have passed
        # before the next poll.
        out["hourly"] = hourly_for(api, place, sun, now)[:12]
    except Exception as e:  # noqa: BLE001 (see above)
        out["hourly"] = None
        out["hourlyError"] = failure_from(e).detail
    # Each place's images apart, so two widgets for two places do not prune
    # each other's.
    images = ImageStore(cache, CACHE_NAME, "warnings", place_id)
    try:
        out["warnings"] = warnings_for(api, place, now, images)
    except Exception as e:  # noqa: BLE001 (see above)
        out["warnings"] = None
        out["warningsError"] = failure_from(e).detail
    else:
        # Tidying old images is housekeeping: failing at it must not fail
        # the poll.
        try:
            images.prune()
            prune_former_places(cache, place_id)
        except OSError:
            pass
    if images.problem:
        out["imagesError"] = images.problem
    return out


# Plasma keeps a widget's QML loaded until plasmashell restarts, but runs
# poll.py from disk each poll, so a widget upgraded from 1.8.0 or earlier
# in a running session pairs 1.8.0's QML with this script. That QML takes
# only a result whose request.geohash is the place it asked for, and
# caches the result's "geohash" as the place: both are given, as the place
# ID, so it works until the next login. The QML since 1.9.0 reads placeId.
OLD_QML_KEY = "geohash"


def main(argv):
    version, place_id, query = argv[1:4]
    previous = signal.signal(signal.SIGALRM, _deadline_passed)
    signal.alarm(POLL_DEADLINE)
    now = datetime.now(UTC)
    responses = ResponseCache(user_cache())
    try:
        api = CachedApi(make_api(version), responses, now)
        result = collect(api, place_id, query, now, user_cache())
    except (Exception, PollTimedOut) as e:  # noqa: BLE001 (every outcome is one JSON object)
        failure = failure_from(e)
        result = {
            "ok": False,
            "error": failure.kind,
            "detail": failure.detail,
            "permanent": failure.permanent,
        }
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
    responses.prune()
    # Every result names the request it answers: polls can overlap, and
    # the widget drops answers to a request it would no longer make.
    result["request"] = {"query": query, "placeId": place_id, OLD_QML_KEY: place_id}
    print(json.dumps(result))


if __name__ == "__main__":
    limit_memory()
    main(sys.argv)
