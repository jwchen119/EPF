"""
Photo sources: where the frame's photos come from on Immich 3.2 or later.

A source is one way of finding photos - albums, people, this day in earlier
years, places, a stretch of dates, the memories Immich shows today - kept in
config.yaml as a list under immich.sources. It may ask for further conditions
of other types ('also'), all of which a photo must meet too: some people, taken
in one year, in one city. For each photo the frame needs,
one enabled source is drawn, by its weight or, when the sources are pooled,
by its share of the photos; then a photo of that source it has not shown yet
(tracking.py keeps one history per source). Conditions every source shares - no
archived photos, people and albums never to show - are added to each source's
filter, so they hold whichever source a photo comes from.

Each source becomes one Immich search filter (Search API v2, Immich 3.2.0):
lists of ids match with all/any/none, and alternatives go in 'or' branches.
Memories cannot be searched, so a memories source is the photos of today's
memories, one branch per photo, and the shared conditions still apply.
An older Immich only understands the album name; immich.select_asset handles
that, and the settings page offers only the album there.
"""
import calendar
import hashlib
import json
import random
import re
import threading
import time
from datetime import date, datetime, timedelta

from . import config, immich, state, tracking

TYPES = ('album', 'people', 'on_this_day', 'place', 'date_range', 'memories')
MATCHES = ('any', 'all')
# The day itself, three days either side, or the whole month
WINDOWS = ('day', 'week', 'month')
YEAR_SPANS = ('all', '10', '5')
MIXES = ('weighted', 'pool')
# The settings every source shares, next to immich.sources in config.yaml
SHARED_KEYS = ('mix', 'boost_on_this_day', 'exclude_screenshots', 'include_archived',
               'exclude_people', 'exclude_albums')

MAX_SOURCES = 12
MAX_LIST = 50          # ids or place names in one list
MAX_NAME = 40          # a source's own name
MAX_PLACE = 100
# 'all' years reaches back this far, one or-branch per year
ALL_YEARS = 40
WEIGHTS = (1, 2, 3)
# On a day with photos taken on it in earlier years, that source counts double
ON_THIS_DAY_BOOST = 2
# Random photos asked for at once; enough that one not shown yet is usually among them
SAMPLE_SIZE = 60
# How long a source's photo count is reused: counting is cheap (~60 ms) but
# happens for every source on every choice
COUNT_TTL = 600
# A source is listed in full only when random samples stop finding unshown
# photos; this bounds that listing
LIST_LIMIT = 50000
# Today's memories are asked for again after this long; Immich makes them at
# night, so this only matters on the day it does
MEMORIES_TTL = 600
# At most this many of their photos, one or-branch each: Immich puts up to
# about 20 in a memory, one memory per earlier year, and answers 500 branches
# in about 60 ms
MAX_MEMORY_PHOTOS = 500

_IMMICH_ID = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')
_SOURCE_ID = re.compile(r'^[A-Za-z0-9_-]{1,24}$')
_DATE = re.compile(r'^\d{4}-\d{2}-\d{2}$')

# ------------------------------------------------------------------ validation

class Invalid(ValueError):
    """ A source or shared setting that cannot be stored; the message says which """

def _flag(value, default=False):
    """ A JSON boolean, or the strings a form would send """
    if isinstance(value, bool):
        return value
    if value in ('true', 'false'):
        return value == 'true'
    return default

def _ids(value, what):
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_LIST:
        raise Invalid(f"{what}: expected a list of at most {MAX_LIST} ids")
    ids = []
    for item in value:
        if not isinstance(item, str) or not _IMMICH_ID.match(item):
            raise Invalid(f"{what}: {item!r} is not an Immich id")
        if item not in ids:
            ids.append(item)
    return ids

def _names(value, what):
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_LIST:
        raise Invalid(f"{what}: expected a list of at most {MAX_LIST} names")
    names = []
    for item in value:
        if not isinstance(item, str) or not item.strip() or len(item) > MAX_PLACE:
            raise Invalid(f"{what}: {item!r} is not a place name")
        if item.strip() not in names:
            names.append(item.strip())
    return names

def _day(value, what):
    if not isinstance(value, str) or not _DATE.match(value):
        raise Invalid(f"{what}: expected a date as YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise Invalid(f"{what}: {value} is not a date")

def clean_source(raw):
    """ A source as stored: only known fields, each checked. Raises Invalid. """
    if not isinstance(raw, dict):
        raise Invalid("source: expected an object")
    kind = raw.get('type')
    if kind not in TYPES:
        raise Invalid(f"source: unknown type {kind!r}")
    source_id = raw.get('id')
    if not isinstance(source_id, str) or not _SOURCE_ID.match(source_id):
        raise Invalid("source: bad id")
    name = raw.get('name') or ''
    if not isinstance(name, str):
        raise Invalid("source: the name must be text")
    try:
        weight = int(raw.get('weight', 2))
    except (TypeError, ValueError):
        raise Invalid("source: the weight must be a number")
    source = {'id': source_id, 'type': kind, 'name': name.strip()[:MAX_NAME],
              'weight': min(max(weight, WEIGHTS[0]), WEIGHTS[-1]),
              'enabled': _flag(raw.get('enabled'), True)}

    source.update(_clean_condition(kind, raw))

    # Further conditions a photo must meet as well, each of another type
    also = raw.get('also')
    if also:
        if not isinstance(also, list) or len(also) >= len(TYPES):
            raise Invalid(f"source: expected a list of at most {len(TYPES) - 1} further conditions")
        kinds, extras = [kind], []
        for item in also:
            if not isinstance(item, dict) or item.get('type') not in TYPES:
                raise Invalid("source: unknown condition")
            if item['type'] in kinds:
                raise Invalid(f"source: {item['type']} is a condition already")
            kinds.append(item['type'])
            extras.append(dict({'type': item['type']}, **_clean_condition(item['type'], item)))
        if {'memories', 'on_this_day'} <= set(kinds):
            # Today's memories are of this day in earlier years already, and
            # the two together would multiply out into thousands of branches
            raise Invalid("source: memories are of this day already")
        # Only when there are any, so that a source without keeps its history key
        source['also'] = extras
    return source

def _clean_condition(kind, raw):
    """ The fields of one condition of a type, each checked. Raises Invalid. """
    if kind == 'album':
        albums = _ids(raw.get('albums'), 'albums')
        if not albums:
            raise Invalid("albums: choose at least one album")
        return {'albums': albums}
    if kind == 'people':
        people = _ids(raw.get('people'), 'people')
        if not people:
            raise Invalid("people: choose at least one person")
        return {'people': people,
                'match': raw.get('match') if raw.get('match') in MATCHES else 'any',
                'exclude_people': [person for person in _ids(raw.get('exclude_people'), 'exclude_people')
                                   if person not in people]}
    if kind == 'on_this_day':
        years = str(raw.get('years', 'all'))
        return {'window': raw.get('window') if raw.get('window') in WINDOWS else 'day',
                'years': years if years in YEAR_SPANS else 'all'}
    if kind == 'place':
        countries = _names(raw.get('countries'), 'countries')
        cities = _names(raw.get('cities'), 'cities')
        if not countries and not cities:
            raise Invalid("places: choose at least one place")
        return {'countries': countries, 'cities': cities}
    if kind == 'date_range':
        start = _day(raw.get('start'), 'start')
        end = _day(raw.get('end'), 'end')
        if end < start:
            raise Invalid("date range: the end is before the start")
        return {'start': start.isoformat(), 'end': end.isoformat()}
    return {}

def clean_sources(raw):
    """ The list of sources as stored. Raises Invalid. """
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_SOURCES:
        raise Invalid(f"sources: expected a list of at most {MAX_SOURCES}")
    sources, seen = [], set()
    for item in raw:
        source = clean_source(item)
        if source['id'] in seen:
            raise Invalid("sources: two sources share an id")
        seen.add(source['id'])
        sources.append(source)
    return sources

def clean_shared(raw, previous=None):
    """
    The settings every source shares, from a settings payload. A key the
    payload leaves out keeps its previous value. Raises Invalid.
    """
    previous = previous or {}
    raw = raw or {}

    def pick(key, default):
        return raw[key] if key in raw else previous.get(key, default)

    mix = pick('mix', 'weighted')
    return {
        'mix': mix if mix in MIXES else 'weighted',
        'boost_on_this_day': _flag(pick('boost_on_this_day', True), True),
        'exclude_screenshots': _flag(pick('exclude_screenshots', False)),
        'include_archived': _flag(pick('include_archived', False)),
        'exclude_people': _ids(pick('exclude_people', []), 'exclude_people'),
        'exclude_albums': _ids(pick('exclude_albums', []), 'exclude_albums'),
    }

# --------------------------------------------------------------------- filters

def _local_midnight(day):
    """ The start of a day in local time, as Immich's date filters want it: ISO with the offset """
    return datetime(day.year, day.month, day.day).astimezone().isoformat()

def on_this_day_branches(window, years, today=None):
    """
    One or-branch per earlier year, each the same stretch of that year:
    the day itself, three days either side of it, or the whole month. A 29
    February falls back to the 28th in years without one.
    """
    today = today or date.today()
    span = ALL_YEARS if years == 'all' else int(years)
    branches = []
    for year in range(max(1, today.year - span), today.year):
        day = date(year, today.month, min(today.day, calendar.monthrange(year, today.month)[1]))
        if window == 'month':
            start = date(year, today.month, 1)
            end = date(year + 1, 1, 1) if today.month == 12 else date(year, today.month + 1, 1)
        elif window == 'week':
            start, end = day - timedelta(days=3), day + timedelta(days=4)
        else:
            start, end = day, day + timedelta(days=1)
        branches.append({'takenAt': {'gte': _local_midnight(start), 'lt': _local_midnight(end)}})
    return branches

def _unique(items):
    out = []
    for item in items:
        if item not in out:
            out.append(item)
    return out

def shared_filter(settings):
    """ The part of every source's filter that the shared settings make """
    search_filter = {'type': {'eq': 'IMAGE'},
                     'visibility': ({'in': ['timeline', 'archive']} if settings.get('include_archived')
                                    else {'eq': 'timeline'})}
    if settings.get('exclude_screenshots'):
        # Screenshots and saved images carry no camera make. A guess, so the
        # settings page says that a few scans may go too.
        search_filter['make'] = {'ne': None}
    return search_filter

_memories = {'url': None, 'day': None, 'at': 0.0, 'ids': []}
_memories_lock = threading.Lock()

def memory_ids(today=None):
    """
    The photos of the memories Immich shows today, reused for MEMORIES_TTL.
    A key that may not read memories gets none, so the other sources carry on.
    """
    day = today or date.today()
    url = immich.base_url()
    now = time.monotonic()
    with _memories_lock:
        if (_memories['url'] == url and _memories['day'] == day
                and now - _memories['at'] < MEMORIES_TTL):
            return _memories['ids']
    try:
        ids = immich.memory_assets(day)[:MAX_MEMORY_PHOTOS]
    except immich.ImmichError as error:
        if error.status != 403:
            raise
        ids = []
    with _memories_lock:
        _memories.update({'url': url, 'day': day, 'at': now, 'ids': ids})
    return ids

def conditions(source):
    """ A source's conditions as (type, fields), its own type first: a photo must meet them all """
    return [(source['type'], source)] + [(extra['type'], extra) for extra in source.get('also') or []]

def _alternatives(kind, condition):
    """
    One condition as the filter parts any one of which will do; none when
    nothing can match (memories on a day without any)
    """
    if kind == 'album':
        return [{'albumIds': {'any': list(condition['albums'])}}]
    if kind == 'people':
        return [{'personIds': {condition.get('match', 'any'): list(condition['people'])}}]
    if kind == 'on_this_day':
        return on_this_day_branches(condition.get('window', 'day'), condition.get('years', 'all'))
    if kind == 'place':
        parts = []
        if condition.get('countries'):
            parts.append({'country': {'in': list(condition['countries'])}})
        if condition.get('cities'):
            parts.append({'city': {'in': list(condition['cities'])}})
        return parts
    if kind == 'date_range':
        start = date.fromisoformat(condition['start'])
        end = date.fromisoformat(condition['end']) + timedelta(days=1)
        return [{'takenAt': {'gte': _local_midnight(start), 'lt': _local_midnight(end)}}]
    if kind == 'memories':
        # A search takes one id per condition, so each photo is a branch
        return [{'id': {'eq': asset_id}} for asset_id in memory_ids()]
    return []

def _both(first, second):
    """
    Two filter parts that must both hold, as one; None when they cannot. Only
    the date taken can be asked twice (a date range and this day in earlier
    years), and then the stretch both allow is kept.
    """
    merged = dict(first)
    for key, value in second.items():
        if key not in merged:
            merged[key] = value
        elif key == 'takenAt':
            start = max(merged[key]['gte'], value['gte'], key=datetime.fromisoformat)
            end = min(merged[key]['lt'], value['lt'], key=datetime.fromisoformat)
            if datetime.fromisoformat(start) >= datetime.fromisoformat(end):
                return None
            merged[key] = {'gte': start, 'lt': end}
        else:
            raise ValueError(f"two conditions on {key}")
    return merged

def source_filter(source, settings):
    """
    The Immich search filter for one source, with the shared settings added;
    None when nothing can match: memories on a day Immich shows none, or
    conditions that rule each other out
    """
    search_filter = shared_filter(settings)
    exclude_people = list(settings.get('exclude_people') or [])
    exclude_albums = list(settings.get('exclude_albums') or [])
    # The fields of a filter must all hold. A condition met one way joins them;
    # one met in several (the years, a country or a city, each memory) is
    # or-branches, and two such multiply out, as a branch holds no branches.
    # Memories and this day never meet (clean_source), so that stays at most
    # MAX_MEMORY_PHOTOS x 2 branches.
    fixed, branches = {}, [{}]
    for kind, condition in conditions(source):
        alternatives = _alternatives(kind, condition)
        if not alternatives:
            return None
        if kind == 'people':
            exclude_people += condition.get('exclude_people') or []
        if len(alternatives) == 1:
            fixed = _both(fixed, alternatives[0])
            if fixed is None:
                return None
        else:
            branches = [both for branch in branches for alternative in alternatives
                        if (both := _both(branch, alternative)) is not None]
    if 'takenAt' in fixed and any('takenAt' in branch for branch in branches):
        # A date range and this day in earlier years: the days within the range
        taken = {'takenAt': fixed.pop('takenAt')}
        branches = [both for branch in branches if (both := _both(branch, taken)) is not None]
    if not branches:
        return None
    search_filter.update(fixed)
    if len(branches) == 1:
        search_filter.update(branches[0])
    else:
        search_filter['or'] = branches
    # An id in both any/all and none matches nothing, which is what the
    # person asked for: excluded wins
    if exclude_people:
        search_filter.setdefault('personIds', {})['none'] = _unique(exclude_people)
    if exclude_albums:
        search_filter.setdefault('albumIds', {})['none'] = _unique(exclude_albums)
    return search_filter

# ---------------------------------------------------------------------- counts

_counts = {}
_counts_lock = threading.Lock()

def count(source, settings):
    """ How many photos a source has now; reused for COUNT_TTL """
    search_filter = source_filter(source, settings)
    if search_filter is None:
        return 0
    key = json.dumps(search_filter, sort_keys=True)
    now = time.monotonic()
    with _counts_lock:
        hit = _counts.get(key)
        if hit and now - hit[0] < COUNT_TTL:
            return hit[1]
    total = immich.count_assets(search_filter)
    with _counts_lock:
        _counts[key] = (now, total)
        if len(_counts) > 300:
            for stale in sorted(_counts, key=lambda k: _counts[k][0])[:100]:
                del _counts[stale]
    return total

# ------------------------------------------------- album names, and migration

_albums = {'url': None, 'checked': 0.0, 'list': None}
_albums_lock = threading.Lock()
ALBUMS_TTL = 300

def albums(refresh=False):
    """ The albums the key can see, reused for ALBUMS_TTL """
    url = immich.base_url()
    now = time.monotonic()
    with _albums_lock:
        if (not refresh and _albums['list'] is not None and _albums['url'] == url
                and now - _albums['checked'] < ALBUMS_TTL):
            return _albums['list']
    listed = immich.list_albums()
    with _albums_lock:
        _albums.update({'url': url, 'checked': now, 'list': listed})
    return listed

def _album_id(name):
    try:
        return next((album['id'] for album in albums() if album['name'] == name), None)
    except immich.ImmichError:
        return None

def effective_sources(settings):
    """
    The sources photos are chosen from. Until any are saved, the album of
    album mode stands in as the one source, so an Immich upgraded past 3.2
    keeps showing the same photos until the settings page is used.
    """
    sources = settings.get('sources') or []
    if sources:
        return sources
    name = settings.get('album')
    album_id = _album_id(name) if name else None
    if not album_id:
        return []
    return [{'id': 'album', 'type': 'album', 'name': '', 'weight': 2, 'enabled': True,
             'albums': [album_id], 'migrated': True}]

def history_key(source):
    """
    The key of a source's history: its id and what it selects. Editing the
    conditions starts the history afresh; renaming or reweighting does not.
    """
    selects = {key: value for key, value in source.items()
               if key not in ('name', 'weight', 'enabled', 'migrated')}
    digest = hashlib.sha1(json.dumps(selects, sort_keys=True).encode()).hexdigest()[:10]
    return f"{source['id']}:{digest}"

def describe(source):
    """
    What the settings page and the log need to name a source: its type, its
    own name, and a few facts. Never a person's name.
    """
    info = {'id': source['id'], 'type': source['type'], 'name': source.get('name') or ''}
    info.update(_describe_condition(source['type'], source))
    if source.get('also'):
        info['also'] = [dict({'type': extra['type']}, **_describe_condition(extra['type'], extra))
                        for extra in source['also']]
    return info

def _describe_condition(kind, condition):
    info = {}
    if kind == 'album':
        try:
            names = {album['id']: album['name'] for album in albums()}
        except immich.ImmichError:
            names = {}
        info['albums'] = [names.get(album_id, '?') for album_id in condition.get('albums', [])]
    elif kind == 'people':
        info['people'] = len(condition.get('people', []))
        info['match'] = condition.get('match', 'any')
        info['excluded'] = len(condition.get('exclude_people', []))
    elif kind == 'on_this_day':
        info['window'] = condition.get('window', 'day')
        info['years'] = condition.get('years', 'all')
    elif kind == 'place':
        info['places'] = list(condition.get('countries', [])) + list(condition.get('cities', []))
    elif kind == 'date_range':
        info['start'], info['end'] = condition.get('start'), condition.get('end')
    return info

# -------------------------------------------------------------------- choosing

def on_this_day(source):
    """ Whether one of a source's conditions is this day in earlier years: it counts double today """
    return any(kind == 'on_this_day' for kind, _ in conditions(source))

def _weighted_order(items, weights):
    """ Every item once, drawn by weight: the order to try sources in """
    items, weights = list(items), list(weights)
    order = []
    while items:
        index = random.choices(range(len(items)), weights=weights)[0]
        order.append(items.pop(index))
        weights.pop(index)
    return order

def _list_all(search_filter):
    items, cursor = [], None
    while True:
        page, cursor = immich.search_assets(search_filter, size=1000, cursor=cursor)
        items.extend(page)
        if not cursor or len(items) >= LIST_LIMIT:
            return items

# Both pickers take the photos swapped away (passed, their photo_keys) and
# never return one of them or a copy; when nothing else is left they return
# None and start nothing over, because another source may still have a photo.
# choose() then asks again with fewer passed, and finally with none. Shown and
# recent photos are remembered with their copies too (immich.photo_keys).

def _pick_random(source, search_filter, key, passed=frozenset()):
    shown = tracking.source_shown(key)
    recent = tracking.recent()
    known = immich.known
    for _ in range(2):
        batch = immich.random_assets(search_filter, SAMPLE_SIZE)
        if not batch:
            return None
        # Not shown by this source, and preferably not lately by any other
        pick = next((asset for asset in batch if not known(asset, shown)
                     and not known(asset, recent) and not known(asset, passed)), None)
        if pick:
            return pick
    # Little of the source is left unshown: list it and choose from what remains
    everything = _list_all(search_filter)
    if not everything:
        return None
    remaining = [asset for asset in everything if not known(asset, shown) and not known(asset, passed)]
    if not remaining:
        if passed:
            return None
        tracking.reset_source(key, reason='source_exhausted', source=describe(source))
        remaining = everything
    return random.choice([asset for asset in remaining if not known(asset, recent)] or remaining)

def _pick_newest(source, search_filter, key, passed=frozenset()):
    shown = tracking.source_shown(key)
    known = immich.known
    cursor, newest = None, None
    for _ in range(LIST_LIMIT // 250):
        page, cursor = immich.search_assets(search_filter, size=250, cursor=cursor, newest_first=True)
        if newest is None and page:
            newest = page[0]
            if shown and not known(newest, shown) and not known(newest, passed):
                # A photo newer than everything shown: start over from it, as
                # album mode does
                tracking.reset_source(key, reason='newer_photo', source=describe(source))
                return newest
        for asset in page:
            if not known(asset, shown) and not known(asset, passed):
                return asset
        if not cursor:
            break
    if newest is None or passed:
        return None
    tracking.reset_source(key, reason='source_exhausted', source=describe(source))
    return newest

def choose(settings=None, passed=()):
    """
    The next photo and the source it came from, as (asset, source). Photos in
    passed (swapped away: the photo_keys of each, oldest first) and their
    copies are chosen only when no source has another, and the last of them
    only when nothing else is left. Raises immich.ImmichError when no enabled
    source has a photo to show.
    """
    settings = settings or config.immich()
    enabled = [source for source in effective_sources(settings) if source.get('enabled', True)]
    if not enabled:
        raise immich.ImmichError("No photo sources are set up", 404)

    live = [(source, total) for source, total in ((s, count(s, settings)) for s in enabled) if total > 0]
    if not live:
        raise immich.ImmichError("None of the photo sources has any photos", 404)
    if settings.get('mix') == 'pool':
        weights = [total for _, total in live]
    else:
        boost = _flag(settings.get('boost_on_this_day'), True)
        weights = [source['weight'] * (ON_THIS_DAY_BOOST if boost and on_this_day(source) else 1)
                   for source, _ in live]

    pick = _pick_newest if settings.get('image_order') == 'newest' else _pick_random
    order = _weighted_order([source for source, _ in live], weights)
    passed = list(passed)
    rounds = []
    for avoid in (frozenset(key for keys in passed for key in keys),
                  frozenset(passed[-1] if passed else ()), frozenset()):
        if avoid not in rounds:
            rounds.append(avoid)
    for avoid in rounds:
        for source in order:
            search_filter = source_filter(source, settings)
            if search_filter is None:
                continue
            asset = pick(source, search_filter, history_key(source), avoid)
            if asset:
                return asset, source
    raise immich.ImmichError("None of the photo sources has any photos", 404)

# ------------------------------------------------------ both modes, for app.py

def configured(settings=None):
    """ Whether there is anything to choose from: a URL, and an album or a source """
    settings = settings or config.immich()
    if not settings.get('url'):
        return False
    if immich.sources_mode():
        return bool(settings.get('sources') or settings.get('album'))
    return bool(settings.get('album'))

def signature(settings=None):
    """
    What the next photo was chosen under. When it changes - another album, a
    source edited, an Immich upgraded into the other mode - the photo already
    chosen no longer fits and is chosen again.
    """
    settings = settings or config.immich()
    if not immich.sources_mode():
        return 'album:' + str(settings.get('album') or '')
    chosen_under = {'sources': settings.get('sources') or [], 'album': settings.get('album'),
                    'order': settings.get('image_order')}
    chosen_under.update({key: settings.get(key) for key in SHARED_KEYS})
    return 'sources:' + hashlib.sha1(json.dumps(chosen_under, sort_keys=True).encode()).hexdigest()

def choose_next():
    """
    Choose the frame's next photo and remember it in state.next_photo:
    from the photo sources on Immich 3.2 or later, from the album otherwise,
    passing over the photos swapped away since the frame took one.
    Raises immich.ImmichError.
    """
    settings = config.immich()
    under = signature(settings)
    passed = [list(keys) for keys in state.next_photo['passed']]
    if immich.sources_mode():
        asset, source = choose(settings, passed)
        state.next_photo.update({'asset': asset, 'album': None, 'album_id': None,
                                 'source': describe(source), 'source_key': history_key(source),
                                 'signature': under, 'chosen_at': datetime.now(), 'rendered': None})
    else:
        asset = immich.refresh_next_photo(passed)
        state.next_photo.update({'source': None, 'source_key': None, 'signature': under})
    if immich.known(asset, {key for keys in passed for key in keys}):
        # Every photo had been swapped away: pass over them afresh from here
        state.next_photo['passed'] = []
    return asset

def pass_over():
    """ The swap button: the photo chosen as next, and its copies, are passed over from now on """
    asset = state.next_photo['asset']
    if not asset:
        return
    keys = immich.photo_keys(asset)
    if keys not in state.next_photo['passed']:
        state.next_photo['passed'] = (state.next_photo['passed'] + [keys])[-state.PASSED_KEPT:]

def mark_shown(asset, source_key):
    """ Record a photo handed to the frame, and its copies, in the history of whatever chose it """
    keys = immich.photo_keys(asset)
    if source_key:
        tracking.mark_source_shown(source_key, *keys)
    else:
        for key in keys:
            tracking.mark_shown(key)
