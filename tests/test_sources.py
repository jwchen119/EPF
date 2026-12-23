"""
Photo sources (epf/sources.py) and the routes around them, against a fake Immich.

The fake keeps a small library in memory and answers the endpoints the server
uses, evaluating Search API v2 filters itself (all/any/none, or-branches,
dates, places, camera make, visibility, asset ids) and, when told to be an
Immich older than 3.2, refusing them as a real one would. It also shows a few
memories for today, a birthday one naming its person. Run in the image like
test_render.py:

    docker run --rm -v "$PWD/tests:/app/tests" <image> python -m unittest discover -s tests -v
"""
import calendar
import http.server
import io
import json
import os
import random
import sys
import tempfile
import threading
import time
import unittest
import uuid
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

# Before the server's modules are imported: they read both at import
_TMP = tempfile.mkdtemp(prefix='epf-sources-test-')
os.environ['IMMICH_PHOTO_DEST'] = _TMP
os.environ['IMMICH_API_KEY'] = 'test-key'

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from PIL import Image  # noqa: E402

# test_render, when it runs first, has imported epf.config already and with it
# fixed the photo directory to /photos. tracking and eventlog take their paths
# (and create tracking.txt) when app imports them, so set it here, before that
from epf import config  # noqa: E402

config.photodir = _TMP

import app  # noqa: E402
from epf import eventlog, immich, sources, state, tracking  # noqa: E402

assert os.path.dirname(tracking.tracking_file) == os.path.dirname(eventlog.log_file) == _TMP


def _id(number):
    return str(uuid.UUID(int=0x5EED0000_0000_4000_8000_000000000000 + number))


TODAY = date.today()
P1, P2, P3 = _id(1), _id(2), _id(3)
FAMILY, HIDDEN = _id(11), _id(12)
COPIES = _id(21)
LOCAL = datetime.now().astimezone().tzinfo


def _this_day(year):
    """ Today's day of the month in that year, as sources.on_this_day_branches counts it """
    return min(TODAY.day, calendar.monthrange(year, TODAY.month)[1])


def _library():
    """ 60 images and 2 videos with people, albums, places and dates spread over the years """
    rng = random.Random(7)
    assets = []
    for n in range(62):
        year = 2010 + n % 14
        if n < 12:
            # Taken on this day in an earlier year (the 28th for a 29 February)
            past = TODAY.year - 1 - n % 6
            taken = datetime(past, TODAY.month, _this_day(past), 10, n, tzinfo=LOCAL)
        else:
            taken = datetime(year, 1 + n % 12, 1 + n % 27, 9, tzinfo=LOCAL)
        people = [p for p, odds in ((P1, 0.5), (P2, 0.4), (P3, 0.2)) if rng.random() < odds]
        albums = [FAMILY] if n % 3 else []
        if n % 10 == 0:
            albums.append(HIDDEN)
        assets.append({
            'id': _id(1000 + n), 'type': 'VIDEO' if n >= 60 else 'IMAGE', 'takenAt': taken,
            'personIds': people, 'albumIds': albums, 'tagIds': [],
            'make': None if n % 7 == 0 else 'Camera', 'country': 'Japan' if n % 4 == 0 else 'Taiwan',
            'city': 'Kyoto' if n % 8 == 0 else 'Taipei', 'visibility': 'archive' if n % 15 == 14 else 'timeline',
            'duplicateId': None,
        })
    # 27 is a copy of 15, as Immich finds them: taken at the same moment, one
    # duplicate group
    assets[27]['takenAt'] = assets[15]['takenAt']
    assets[15]['duplicateId'] = assets[27]['duplicateId'] = COPIES
    return assets


LIBRARY = _library()
BY_ID = {asset['id']: asset for asset in LIBRARY}


def _parse_time(text):
    return datetime.fromisoformat(text.replace('Z', '+00:00'))


def _matches(asset, search_filter):
    for key, cond in search_filter.items():
        if key == 'or':
            if not any(_matches(asset, branch) for branch in cond):
                return False
        elif key in ('albumIds', 'personIds', 'tagIds'):
            have = set(asset[key])
            if 'any' in cond and not have & set(cond['any']):
                return False
            if 'all' in cond and not set(cond['all']) <= have:
                return False
            if 'none' in cond and have & set(cond['none']):
                return False
        elif key == 'takenAt':
            if 'gte' in cond and asset['takenAt'] < _parse_time(cond['gte']):
                return False
            if 'lt' in cond and asset['takenAt'] >= _parse_time(cond['lt']):
                return False
        elif key in ('id', 'type', 'visibility', 'make', 'country', 'city'):
            value = asset[key]
            if 'eq' in cond and value != cond['eq']:
                return False
            if 'ne' in cond and value == cond['ne']:
                return False
            if 'in' in cond and value not in cond['in']:
                return False
        else:
            raise ValueError(f'unsupported filter key {key}')
    return True


def _dto(asset):
    return {'id': asset['id'], 'type': asset['type'], 'originalPath': f"/photos/{asset['id']}.jpg",
            'exifInfo': {'dateTimeOriginal': asset['takenAt'].isoformat()}, 'duplicateId': asset['duplicateId']}


# Today's memories: (year, type, library numbers). 60 is a video, 14 archived,
# 0, 10 and 20 in the hidden album; 6 is in two memories
MEMORY_ASSETS = ((TODAY.year - 1, 'on_this_day', (0, 6)), (TODAY.year - 2, 'on_this_day', (1, 7, 60)),
                 (TODAY.year - 3, 'birthday', (10, 14, 20, 6)))


def _memories():
    """ Today's memories as Immich sends them: a birthday one names its person """
    memories = []
    for year, kind, numbers in MEMORY_ASSETS:
        data = {'year': year}
        if kind == 'birthday':
            data.update(personId=P1, personName='Alice Example')
        memories.append({'id': str(uuid.uuid4()), 'type': kind, 'data': data, 'isSaved': False,
                         'assets': [dict(_dto(LIBRARY[n]), people=[]) for n in numbers]})
    return memories


def _jpeg(seed):
    out = io.BytesIO()
    Image.new('RGB', (120, 90), ((seed * 37) % 256, (seed * 91) % 256, (seed * 53) % 256)).save(out, 'JPEG')
    return out.getvalue()


class FakeImmich(http.server.BaseHTTPRequestHandler):
    version = (3, 3, 5)
    permissions = ['all']
    requests = Counter()
    # The day the memories are for; any other day has none
    memories_day = TODAY
    # Albums made in Immich after the library was set up, and whether it answers for albums at all
    new_albums = []
    albums_fail = False

    def _send(self, payload, status=200, kind='application/json'):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorised(self):
        if self.headers.get('x-api-key') != 'test-key':
            self._send({'message': 'unauthorized'}, 401)
            return False
        return True

    def log_message(self, *args):
        pass

    def do_GET(self):
        url = urlparse(self.path)
        parts = url.path.strip('/').split('/')
        FakeImmich.requests['GET ' + url.path] += 1
        if url.path == '/api/server/version':
            major, minor, patch = FakeImmich.version
            return self._send({'major': major, 'minor': minor, 'patch': patch, 'prerelease': None})
        if url.path == '/api/server/features':
            return self._send({'facialRecognition': True, 'smartSearch': True, 'search': True})
        if not self._authorised():
            return None
        if url.path == '/api/api-keys/me':
            return self._send({'permissions': FakeImmich.permissions})
        if url.path == '/api/albums' and FakeImmich.albums_fail:
            return self._send({'message': 'busy'}, 503)
        if url.path == '/api/albums':
            counts = Counter(album for asset in LIBRARY for album in asset['albumIds'])
            return self._send([{'id': FAMILY, 'albumName': 'Family', 'assetCount': counts[FAMILY]},
                               {'id': HIDDEN, 'albumName': 'Not for the frame', 'assetCount': counts[HIDDEN]}]
                              + FakeImmich.new_albums)
        if url.path == '/api/people':
            return self._send({'people': [{'id': P1, 'name': 'Alice Example', 'isHidden': False},
                                          {'id': P2, 'name': 'Bob Example', 'isHidden': False},
                                          {'id': P3, 'name': '', 'isHidden': False}],
                               'hasNextPage': False, 'total': 3, 'hidden': 0})
        if url.path == '/api/memories':
            if not {'all', 'memory.read'} & set(FakeImmich.permissions):
                return self._send({'message': 'Missing required permission: memory.read'}, 403)
            day = parse_qs(url.query).get('for', [''])[0]
            return self._send(_memories() if day == FakeImmich.memories_day.isoformat() else [])
        if url.path == '/api/search/suggestions':
            kind = parse_qs(url.query).get('type', [''])[0]
            key = {'country': 'country', 'city': 'city'}.get(kind)
            return self._send(sorted({asset[key] for asset in LIBRARY}) if key else [])
        if len(parts) == 4 and parts[1] == 'people' and parts[3] == 'thumbnail':
            return self._send(_jpeg(1), kind='image/jpeg')
        if len(parts) == 4 and parts[1] == 'assets' and parts[3] in ('original', 'thumbnail') \
                and parts[2] in BY_ID:
            return self._send(_jpeg(int(parts[2][-4:], 16)), kind='image/jpeg')
        return self._send({'message': 'not found'}, 404)

    def do_POST(self):
        url = urlparse(self.path)
        FakeImmich.requests['POST ' + url.path] += 1
        if not self._authorised():
            return None
        body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'{}')
        search_filter = body.get('filter')
        if search_filter is not None and FakeImmich.version < (3, 2):
            # Immich before 3.2 has no filter object and rejects the property
            return self._send({'message': ['property filter should not exist']}, 400)
        if search_filter is None:
            # The flat fields of the old search: what album mode sends
            search_filter = {'type': {'eq': body.get('type', 'IMAGE')}}
            if body.get('albumIds'):
                search_filter['albumIds'] = {'any': body['albumIds']}
        try:
            found = [asset for asset in LIBRARY if _matches(asset, search_filter)]
        except ValueError as error:
            return self._send({'message': str(error)}, 400)

        if url.path == '/api/search/statistics':
            return self._send({'total': len(found)})
        if url.path == '/api/search/random':
            random.shuffle(found)
            return self._send([_dto(asset) for asset in found[:body.get('size', 250)]])
        if url.path == '/api/search/metadata':
            order = body.get('orderBy')
            if order and order.get('field') == 'localDateTime':
                found.sort(key=lambda asset: asset['takenAt'], reverse=order.get('direction') == 'desc')
            size = body.get('size', 250)
            if 'filter' in body:
                start = int(body.get('cursor') or 0)
                page = found[start:start + size]
                following = str(start + size) if start + size < len(found) else None
                return self._send({'assets': {'items': [_dto(a) for a in page], 'count': len(page),
                                              'nextCursor': following, 'nextPage': None}})
            number = int(body.get('page', 1))
            page = found[(number - 1) * size:number * size]
            following = str(number + 1) if number * size < len(found) else None
            return self._send({'assets': {'items': [_dto(a) for a in page], 'count': len(page),
                                          'nextPage': following}})
        return self._send({'message': 'not found'}, 404)


def _source(kind, sid, **fields):
    return dict({'id': sid, 'type': kind, 'name': '', 'weight': 2, 'enabled': True}, **fields)


class Validation(unittest.TestCase):

    def test_types_and_fields(self):
        cleaned = sources.clean_source(_source('people', 'a', people=[P1, P2], match='all',
                                               exclude_people=[P2, P3], weight=9))
        self.assertEqual(cleaned['match'], 'all')
        self.assertEqual(cleaned['exclude_people'], [P3])   # an included person is not also excluded
        self.assertEqual(cleaned['weight'], 3)               # clamped
        for bad in (_source('people', 'a', people=[]), _source('album', 'a', albums=['nope']),
                    _source('nonsense', 'a'), _source('album', 'bad id!', albums=[FAMILY]),
                    _source('date_range', 'a', start='2020-05-01', end='2020-04-01'),
                    _source('place', 'a', countries=[], cities=[])):
            with self.assertRaises(sources.Invalid, msg=bad):
                sources.clean_source(bad)
        with self.assertRaises(sources.Invalid):
            sources.clean_sources([_source('album', 'a', albums=[FAMILY])] * 2)   # duplicate ids
        self.assertEqual(sorted(sources.clean_source(_source('memories', 'm', albums=[FAMILY]))),
                         ['enabled', 'id', 'name', 'type', 'weight'])              # nothing to set

    def test_further_conditions(self):
        raw = _source('people', 'a', people=[P1, P2], match='all', also=[
            {'type': 'date_range', 'start': '2020-01-01', 'end': '2020-12-31', 'stray': 1},
            {'type': 'place', 'cities': ['Kyoto']}])
        cleaned = sources.clean_source(raw)
        self.assertEqual(cleaned['also'], [{'type': 'date_range', 'start': '2020-01-01', 'end': '2020-12-31'},
                                           {'type': 'place', 'countries': [], 'cities': ['Kyoto']}])
        self.assertNotEqual(sources.history_key(cleaned), sources.history_key(dict(cleaned, also=cleaned['also'][:1])))
        # A source without any is stored as before, so its history key and
        # with it what it has shown stay as they were
        plain = sources.clean_source(dict(raw, also=[]))
        self.assertEqual(sorted(plain), ['enabled', 'exclude_people', 'id', 'match', 'name', 'people', 'type', 'weight'])
        self.assertEqual(sources.history_key(plain), sources.history_key(sources.clean_source(
            _source('people', 'a', people=[P1, P2], match='all'))))
        for also in ([{'type': 'people', 'people': [P3]}],                  # a type twice
                     [{'type': 'nonsense'}], ['date_range'],
                     [{'type': 'place', 'countries': [], 'cities': []}],    # selects nothing
                     [{'type': 'date_range', 'start': '2020-02-01', 'end': '2020-01-01'}],
                     {'type': 'memories'}):                                  # not a list
            with self.assertRaises(sources.Invalid, msg=also):
                sources.clean_source(dict(raw, also=also))
        # Memories are of this day already
        for kind, other in (('memories', 'on_this_day'), ('on_this_day', 'memories')):
            with self.assertRaises(sources.Invalid):
                sources.clean_source(_source(kind, 'm', also=[{'type': other}]))

    def test_shared_settings_keep_what_is_left_out(self):
        shared = sources.clean_shared({'mix': 'pool'}, {'exclude_people': [P3], 'exclude_screenshots': True})
        self.assertEqual(shared['mix'], 'pool')
        self.assertEqual(shared['exclude_people'], [P3])
        self.assertTrue(shared['exclude_screenshots'])
        self.assertFalse(sources.clean_shared({'include_archived': 'false'})['include_archived'])


class Filters(unittest.TestCase):

    def test_exclusions_join_each_source(self):
        settings = {'exclude_people': [P3], 'exclude_albums': [HIDDEN], 'exclude_screenshots': True}
        album = sources.source_filter(_source('album', 'a', albums=[FAMILY]), settings)
        self.assertEqual(album['albumIds'], {'any': [FAMILY], 'none': [HIDDEN]})
        self.assertEqual(album['personIds'], {'none': [P3]})
        self.assertEqual(album['make'], {'ne': None})
        self.assertEqual(album['visibility'], {'eq': 'timeline'})
        people = sources.source_filter(_source('people', 'b', people=[P1, P2], match='all',
                                               exclude_people=[P2]), settings)
        self.assertEqual(people['personIds'], {'all': [P1, P2], 'none': [P3, P2]})

    def test_places_and_dates(self):
        one = sources.source_filter(_source('place', 'a', countries=['Japan'], cities=[]), {})
        self.assertEqual(one['country'], {'in': ['Japan']})
        both = sources.source_filter(_source('place', 'a', countries=['Japan'], cities=['Taipei']), {})
        self.assertEqual(len(both['or']), 2)
        span = sources.source_filter(_source('date_range', 'a', start='2020-01-01', end='2020-12-31'), {})
        self.assertTrue(span['takenAt']['gte'].startswith('2020-01-01T00:00:00'))
        self.assertTrue(span['takenAt']['lt'].startswith('2021-01-01T00:00:00'))

    def test_this_day_in_earlier_years(self):
        leap = sources.on_this_day_branches('day', '5', today=date(2024, 2, 29))
        self.assertEqual(len(leap), 5)
        self.assertTrue(leap[0]['takenAt']['gte'].startswith('2019-02-28'))   # no 29th that year
        self.assertTrue(leap[1]['takenAt']['gte'].startswith('2020-02-29'))
        december = sources.on_this_day_branches('month', '5', today=date(2025, 12, 10))
        self.assertTrue(december[-1]['takenAt']['lt'].startswith('2025-01-01'))
        week = sources.on_this_day_branches('week', '5', today=date(2025, 3, 2))
        self.assertTrue(week[-1]['takenAt']['gte'].startswith('2024-02-28'))
        self.assertEqual(len(sources.on_this_day_branches('day', 'all', today=date(2025, 1, 1))),
                         sources.ALL_YEARS)

    def test_conditions_combine(self):
        # One way each: all fields of one filter
        together = sources.source_filter(_source('people', 'a', people=[P1, P2], match='all', also=[
            {'type': 'date_range', 'start': '2020-01-01', 'end': '2020-12-31'},
            {'type': 'album', 'albums': [FAMILY]}]), {'exclude_albums': [HIDDEN]})
        self.assertEqual(together['personIds'], {'all': [P1, P2]})
        self.assertEqual(together['albumIds'], {'any': [FAMILY], 'none': [HIDDEN]})
        self.assertTrue(together['takenAt']['gte'].startswith('2020-01-01T00:00:00'))
        self.assertNotIn('or', together)
        # A country or a city, and every earlier year: the branches multiply out
        crossed = sources.source_filter(_source('on_this_day', 'b', window='day', years='5', also=[
            {'type': 'place', 'countries': ['Japan'], 'cities': ['Taipei']}]), {})
        self.assertEqual(len(crossed['or']), 10)
        self.assertEqual(sum('country' in branch for branch in crossed['or']), 5)
        self.assertTrue(all('takenAt' in branch for branch in crossed['or']))
        # A date range keeps the years within it, and this year leaves none
        def this_day_within(start, end):
            return sources.source_filter(_source('on_this_day', 'c', window='day', years='all', also=[
                {'type': 'date_range', 'start': start, 'end': end}]), {})
        within = this_day_within(f'{TODAY.year - 3}-01-01', f'{TODAY.year - 2}-12-31')
        self.assertEqual(len(within['or']), 2)
        self.assertNotIn('takenAt', within)
        self.assertEqual(sorted(branch['takenAt']['gte'][:4] for branch in within['or']),
                         [str(TODAY.year - 3), str(TODAY.year - 2)])
        self.assertIsNone(this_day_within(f'{TODAY.year}-01-01', f'{TODAY.year}-12-31'))
        # This day counts double whichever condition asks for it
        self.assertTrue(sources.on_this_day(_source('people', 'd', people=[P1], also=[
            {'type': 'on_this_day', 'window': 'day', 'years': 'all'}])))
        self.assertFalse(sources.on_this_day(_source('people', 'd', people=[P1])))

    def test_history_key_follows_the_conditions(self):
        base = _source('album', 'a', albums=[FAMILY])
        key = sources.history_key(base)
        self.assertEqual(key, sources.history_key(dict(base, name='Mine', weight=3, enabled=False)))
        self.assertNotEqual(key, sources.history_key(dict(base, albums=[FAMILY, HIDDEN])))


class AgainstFakeImmich(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakeImmich)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.saved = []
        config.write_file = lambda new_config, path=None: cls.saved.append(new_config)
        cls.client = app.app.test_client()
        # Nothing on a thread: the tests choose and render on the spot
        app.start_preparing = lambda: None

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        FakeImmich.version = (3, 3, 5)
        FakeImmich.permissions = ['all']
        FakeImmich.memories_day = TODAY
        FakeImmich.new_albums = []
        FakeImmich.albums_fail = False
        sources._memories['url'] = None
        config.current['immich'].update(json.loads(json.dumps(config.DEFAULT_CONFIG['immich'])))
        config.current['immich'].update({'url': f'http://127.0.0.1:{self.server.server_port}',
                                         'album': 'Family', 'dither_mode': 'classic'})
        immich.capabilities(refresh=True)
        sources._counts.clear()
        state.clear_next_photo()
        state.last_photo.update({'asset_id': None, 'shown_at': None, 'taken_at': None,
                                 'original_path': None, 'source': None})
        state.preview_sources.clear()
        state.issued_thumbnails.clear()
        for name in (tracking.history_file, tracking.tracking_file):
            open(name, 'w').close()

    def use(self, *listed, **shared):
        config.current['immich']['sources'] = sources.clean_sources(list(listed))
        config.current['immich'].update(shared)

    def expected(self, search_filter):
        return {a['id'] for a in LIBRARY if _matches(a, search_filter)}

    def test_modes_follow_the_version(self):
        self.assertTrue(immich.sources_mode())
        FakeImmich.version = (3, 1, 4)
        immich.capabilities(refresh=True)
        self.assertFalse(immich.sources_mode())
        info = self.client.get('/immich/info?refresh=1').get_json()
        self.assertEqual((info['mode'], info['version']), ('album', '3.1.4'))

    def test_unreachable_immich_is_asked_once(self):
        # One /download asks for the capabilities several times; an Immich
        # that took no connection must not cost a timeout each time
        asked = []
        original = immich._public_json
        immich._public_json = lambda path: asked.append(path) or (False, None)
        try:
            config.current['immich']['url'] = 'http://127.0.0.1:9'
            self.assertFalse(immich.capabilities(refresh=True)['reachable'])
            self.assertFalse(immich.sources_mode())
            self.assertFalse(immich.capabilities()['reachable'])
            self.assertEqual(asked, ['/api/server/version'])
        finally:
            immich._public_json = original

    def test_no_repeat_until_a_source_is_exhausted(self):
        album = _source('album', 'a', albums=[FAMILY])
        self.use(album)
        pool = self.expected(sources.source_filter(album, config.immich()))
        key = sources.history_key(album)
        seen = []
        for _ in range(len(pool)):
            asset, _ = sources.choose()
            tracking.mark_source_shown(key, asset['id'])
            seen.append(asset['id'])
        self.assertEqual(set(seen), pool)
        self.assertEqual(len(seen), len(set(seen)))
        sources.choose()  # everything shown: starts over rather than failing
        self.assertEqual(tracking.source_shown(key), set())

    def test_shared_exclusions_hold_for_every_source(self):
        self.use(_source('album', 'a', albums=[FAMILY]), _source('people', 'b', people=[P1]),
                 exclude_people=[P3], exclude_albums=[HIDDEN], exclude_screenshots=True)
        for _ in range(60):
            asset, _ = sources.choose()
            picked = BY_ID[asset['id']]
            self.assertNotIn(P3, picked['personIds'])
            self.assertNotIn(HIDDEN, picked['albumIds'])
            self.assertIsNotNone(picked['make'])
            self.assertEqual((picked['type'], picked['visibility']), ('IMAGE', 'timeline'))

    def test_people_together_and_this_day(self):
        self.use(_source('people', 'a', people=[P1, P2], match='all'))
        for _ in range(20):
            self.assertTrue({P1, P2} <= set(BY_ID[sources.choose()[0]['id']]['personIds']))
        self.use(_source('on_this_day', 'b', window='day', years='all'))
        for _ in range(20):
            taken = BY_ID[sources.choose()[0]['id']]['takenAt']
            self.assertEqual((taken.month, taken.day), (TODAY.month, _this_day(taken.year)))
            self.assertLess(taken.year, TODAY.year)

    def test_weights_and_pooling(self):
        big = _source('album', 'big', albums=[FAMILY], weight=1)
        small = _source('place', 'small', countries=[], cities=['Kyoto'], weight=3)
        self.use(big, small)
        tally = Counter(sources.choose()[1]['id'] for _ in range(400))
        self.assertGreater(tally['small'], tally['big'] * 2)        # 3 : 1 by weight
        config.current['immich']['mix'] = 'pool'
        tally = Counter(sources.choose()[1]['id'] for _ in range(400))
        self.assertGreater(tally['big'], tally['small'] * 2)        # by photo count

    def test_newest_first(self):
        album = _source('album', 'a', albums=[FAMILY])
        self.use(album, image_order='newest')
        ordered = sorted((BY_ID[i] for i in self.expected(sources.source_filter(album, config.immich()))),
                         key=lambda a: a['takenAt'], reverse=True)
        key = sources.history_key(album)
        for expected in ordered[:3]:
            asset, _ = sources.choose()
            self.assertEqual(asset['id'], expected['id'])
            tracking.mark_source_shown(key, asset['id'])

    def test_album_stands_in_until_sources_are_saved(self):
        self.use()
        effective = sources.effective_sources(config.immich())
        self.assertEqual([(s['type'], s['albums']) for s in effective], [('album', [FAMILY])])
        asset, source = sources.choose()
        self.assertIn(FAMILY, BY_ID[asset['id']]['albumIds'])

    def test_download_records_the_source(self):
        self.use(_source('people', 'a', people=[P1]))
        nxt = self.client.get('/next').get_json()
        self.assertEqual(nxt['source']['type'], 'people')
        response = self.client.get('/download', headers={'batteryCap': '3900'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_data().rstrip().endswith(b'};'))
        self.assertEqual(response.headers['X-Photo-Url'], f"https://my.immich.app/photos/{nxt['asset_id']}")
        key = sources.history_key(config.immich()['sources'][0])
        # A photo with a copy is remembered by the group's id as well
        asset = BY_ID[nxt['asset_id']]
        self.assertEqual(tracking.source_shown(key), set(immich.photo_keys(asset)))
        with open(os.path.join(_TMP, 'events.jsonl'), encoding='utf-8') as handle:
            checkin = [json.loads(line) for line in handle if '"checkin"' in line][-1]
        self.assertEqual(checkin['source']['type'], 'people')
        self.assertNotIn('Example', json.dumps(checkin))      # no person's name anywhere

    def test_album_mode_on_an_older_immich(self):
        FakeImmich.version = (3, 1, 4)
        immich.capabilities(refresh=True)
        self.use(_source('people', 'a', people=[P1]))         # kept, but not used here
        nxt = self.client.get('/next').get_json()
        self.assertIsNone(nxt['source'])
        self.assertIn(FAMILY, BY_ID[nxt['asset_id']]['albumIds'])
        response = self.client.get('/download')
        self.assertIn(f'/albums/{FAMILY}/photos/', response.headers['X-Photo-Url'])

    def swaps(self, count):
        return [self.client.post('/next').get_json()['asset_id'] for _ in range(count)]

    def test_swap_moves_on(self):
        # The swap button passes over the photo it replaces, in either order and
        # either mode. Newest first used to hand back the same photo every time,
        # so the page only flipped between the sources' newest photos.
        memories, album = _source('memories', 'm', weight=3), _source('album', 'a', albums=[FAMILY])
        for version in ((3, 3, 5), (3, 1, 4)):
            FakeImmich.version = version
            immich.capabilities(refresh=True)
            for order in ('newest', 'random'):
                state.clear_next_photo()
                self.use(memories, album, image_order=order)
                first = self.client.get('/next').get_json()['asset_id']
                swapped = self.swaps(8)
                self.assertEqual(len({first, *swapped}), 9, (version, order))
                self.assertEqual([keys[0] for keys in state.next_photo['passed']], [first] + swapped[:-1])
        # Passed over, not shown: nothing is in any history
        self.assertEqual(tracking.shown_ids(), set())
        for source in (memories, album):
            self.assertEqual(tracking.source_shown(sources.history_key(source)), set())
        # Once the frame has taken a photo, nothing is passed over any more
        handed = state.next_photo['asset']['id']
        self.assertEqual(self.client.get('/download', headers={'batteryCap': '3900'}).status_code, 200)
        self.assertEqual(state.next_photo['passed'], [])
        self.assertEqual(tracking.shown_ids(), {handed})

    def test_swap_through_a_small_source(self):
        # More swaps than photos: each unshown photo once, newest first, then
        # round again without failing, never the one just swapped away, and
        # with the history left as it was
        kyoto = _source('place', 'k', countries=[], cities=['Kyoto'])
        self.use(kyoto, image_order='newest')
        ordered = [a['id'] for a in sorted((BY_ID[i] for i in self.expected(sources.source_filter(kyoto, config.immich()))),
                                           key=lambda a: a['takenAt'], reverse=True)]
        key = sources.history_key(kyoto)
        tracking.mark_source_shown(key, ordered[0])
        seen = self.swaps(2 * len(ordered))
        self.assertEqual(seen[:len(ordered) - 1], ordered[1:])
        self.assertTrue(all(a != b for a, b in zip(seen, seen[1:])))
        self.assertEqual(tracking.source_shown(key), {ordered[0]})
        # One source with all its photos swapped away gives way to another
        state.clear_next_photo()
        album = _source('album', 'a', albums=[FAMILY], weight=1)
        self.use(_source('place', 'k', countries=[], cities=['Kyoto'], weight=3), album)
        seen = self.swaps(len(ordered) + 4)
        self.assertEqual(len(set(seen)), len(seen))
        self.assertTrue(any(BY_ID[i]['city'] != 'Kyoto' for i in seen))

    def test_swap_does_not_wait_for_a_render(self):
        # A render takes seconds; a swap during one answers at once, and the
        # render under way is not kept for a photo no longer next
        self.use(_source('album', 'a', albums=[FAMILY]))
        first = self.client.get('/next').get_json()['asset_id']
        with app._render_lock:
            started = time.monotonic()
            swapped = self.client.post('/next').get_json()['asset_id']
            self.assertLess(time.monotonic() - started, 5)
            self.assertNotEqual(swapped, first)
            # A preparation asked for meanwhile finds the render under way and
            # leaves the work to it
            app._prepare_wanted.set()
            app.prepare_next_photo()
            self.assertIsNone(state.next_photo['rendered'])
            self.assertTrue(app._prepare_wanted.is_set())
        # ... which, once its render is done, goes round again for the new photo
        app.prepare_next_photo()
        self.assertEqual(state.next_photo['rendered']['asset_id'], swapped)
        self.assertFalse(app._prepare_wanted.is_set())

    def test_copies_count_as_one_photo(self):
        # Immich groups copies of a photo (duplicateId). Newest first, a copy,
        # taken at the same moment, came straight after the photo: a swap
        # seemed to do nothing, and the frame could show it twice in a row
        pair = {_id(1015), _id(1027)}
        year = _source('date_range', 'y', start='2011-01-01', end='2011-12-31')
        self.use(year, image_order='newest')
        seen = [self.client.get('/next').get_json()['asset_id']] + self.swaps(3)
        self.assertEqual(seen[:2], [_id(1057), _id(1043)])
        self.assertIn(seen[2], pair)
        self.assertNotIn(seen[3], pair)            # not the copy of the photo just swapped away
        # On the frame: once one copy has been shown, so has the other
        state.clear_next_photo()
        key = sources.history_key(year)
        tracking.mark_source_shown(key, _id(1057))
        tracking.mark_source_shown(key, _id(1043))
        self.assertIn(self.client.get('/next').get_json()['asset_id'], pair)
        self.assertEqual(self.client.get('/download', headers={'batteryCap': '3900'}).status_code, 200)
        self.assertIn(COPIES, tracking.recent())
        # Everything shown, the copy included: start over from the newest
        self.assertEqual(self.client.get('/next').get_json()['asset_id'], _id(1057))

    def test_settings_are_checked_and_saved(self):
        flat = app._flat_settings()
        bad = dict(flat, sources=[_source('album', 'a', albums=['not-an-id'])])
        self.assertEqual(self.client.post('/setting', json=bad).status_code, 400)
        self.assertEqual(self.client.post('/setting', json=dict(flat, rotation=45)).status_code, 400)
        good = dict(flat, sources=[_source('people', 'p', people=[P2], match='any')],
                    exclude_people=[P3], mix='pool')
        response = self.client.post('/setting', json=good)
        self.assertEqual(response.status_code, 200, response.get_data())
        self.assertEqual(config.immich()['sources'][0]['people'], [P2])
        self.assertEqual((config.immich()['mix'], config.immich()['exclude_people']), ('pool', [P3]))
        self.assertEqual(self.saved[-1]['immich']['sources'][0]['id'], 'p')

    @unittest.skipUnless(hasattr(time, 'tzset') and config.zone_names(), 'needs time.tzset() and zone data')
    def test_time_zone_setting(self):
        def restore(battery=dict(state.battery)):
            config.current['immich']['timezone'] = ''
            config.apply_timezone()
            state.battery.update(battery)
        self.addCleanup(restore)

        flat = app._flat_settings()
        for wrong in ('Mars/Olympus', 'localtime', 'UTC+8'):
            self.assertEqual(self.client.post('/setting', json=dict(flat, timezone=wrong)).status_code, 400, wrong)
        self.assertEqual(os.environ.get('TZ', ''), config.CONTAINER_TZ)

        # A zone some hours away from the one the tests run in
        here = datetime.now().astimezone().utcoffset()
        zone = next(name for name in ('Pacific/Kiritimati', 'Pacific/Pago_Pago')
                    if datetime.now(ZoneInfo(name)).utcoffset() != here)
        # The frame checked in five minutes ago, as recorded in the old zone
        state.battery['updated'] = time.time() - 600
        state.last_photo.update({'asset_id': LIBRARY[0]['id'],
                                 'shown_at': datetime.now().astimezone() - timedelta(minutes=5)})

        # The watcher may adopt the written file before the save is logged
        written = config.write_file

        def write_and_reload(new_config, path=None):
            written(new_config, path)
            config.apply(json.loads(json.dumps(new_config)))
        config.write_file = write_and_reload
        self.addCleanup(setattr, config, 'write_file', written)

        response = self.client.post('/setting', json=dict(flat, timezone=zone))
        self.assertEqual(response.status_code, 200, response.get_data())
        self.assertEqual(self.saved[-1]['immich']['timezone'], zone)
        with open(os.path.join(_TMP, 'events.jsonl'), encoding='utf-8') as handle:
            logged = [json.loads(line) for line in handle if '"settings_saved"' in line][-1]
        self.assertEqual(logged['changes']['timezone'], ['', zone])
        self.assertEqual(os.environ['TZ'], zone)
        # /sleep, the wake-ups and "this day" all count in local time, which is now the zone's
        before = datetime.now(ZoneInfo(zone)).strftime('%Y-%m-%d %H:%M')
        reported = self.client.get('/sleep').get_json()['current_time'][:16]
        after = datetime.now(ZoneInfo(zone)).strftime('%Y-%m-%d %H:%M')
        self.assertIn(reported, (before, after))
        self.assertEqual(date.today(), datetime.now(ZoneInfo(zone)).date())
        # The check-in is still five minutes ago, not five minutes plus the hours between the zones
        self.assertEqual(self.client.get('/status').get_json()['frame']['minutes_ago'], 5)
        page = self.client.get('/setting').get_data(as_text=True)
        self.assertIn(f'<option value="{zone}" selected>', page)
        self.assertIn(f'data-container-zone="{config.container_zone()}"', page)

        response = self.client.post('/setting', json=dict(flat, timezone=''))
        self.assertEqual(response.status_code, 200, response.get_data())
        self.assertEqual(os.environ.get('TZ', ''), config.CONTAINER_TZ)
        self.assertEqual(datetime.now().astimezone().utcoffset(), here)

    def test_memories_of_today(self):
        images = [_id(1000 + n) for n in (0, 6, 1, 7, 10, 14, 20)]
        self.assertEqual(immich.memory_assets(TODAY), images)              # each once, no video
        memories = _source('memories', 'm')
        self.use(memories)
        asked = FakeImmich.requests['GET /api/memories']
        shown = {sources.choose()[0]['id'] for _ in range(60)}
        self.assertEqual(shown, set(images) - {_id(1014)})                 # archived stays out
        self.assertEqual(FakeImmich.requests['GET /api/memories'], asked + 1)   # asked once, then reused
        preview = self.client.post('/sources/preview', json={'source': memories, 'shared': {'exclude_albums': []}})
        self.assertEqual(preview.get_json()['count'], 6)
        self.assertNotIn(b'Alice', preview.get_data())

        # The shared exclusions hold for memories too
        config.current['immich']['exclude_albums'] = [HIDDEN]
        for _ in range(20):
            self.assertNotIn(HIDDEN, BY_ID[sources.choose()[0]['id']]['albumIds'])
        nxt = self.client.get('/next').get_json()
        self.assertEqual(nxt['source']['type'], 'memories')
        self.assertEqual(self.client.get('/download', headers={'batteryCap': '3900'}).status_code, 200)
        with open(os.path.join(_TMP, 'events.jsonl'), encoding='utf-8') as handle:
            self.assertNotIn('Alice', handle.read())                       # the birthday's name stays out

        # A day without memories: the source has nothing and the others carry on
        FakeImmich.memories_day = TODAY + timedelta(days=1)
        sources._memories['url'] = None
        self.assertEqual(sources.count(memories, config.immich()), 0)
        self.assertEqual(self.client.post('/sources/preview', json={'source': memories, 'shared': {}}).get_json(),
                         {'count': 0, 'samples': []})
        with self.assertRaises(immich.ImmichError):
            sources.choose()
        self.use(memories, _source('album', 'a', albums=[FAMILY]))
        self.assertEqual({sources.choose()[1]['id'] for _ in range(10)}, {'a'})

        # A key that may not read memories: none, and the album still carries on
        FakeImmich.memories_day = TODAY
        FakeImmich.permissions = ['album.read', 'asset.read', 'asset.view', 'asset.download',
                                  'asset.statistics', 'person.read']
        sources._memories['url'] = None
        self.assertEqual(sources.memory_ids(), [])
        self.assertEqual({sources.choose()[1]['id'] for _ in range(10)}, {'a'})
        info = self.client.get('/immich/info?refresh=1').get_json()
        self.assertEqual(info['permissions']['missing'], ['memory.read'])

    def test_conditions_together(self):
        def shown(asset):
            return asset['type'] == 'IMAGE' and asset['visibility'] == 'timeline'

        # Someone, in one city, within some years: each photo meets all three
        source = _source('people', 'a', people=[P1], also=[
            {'type': 'place', 'cities': ['Taipei']},
            {'type': 'date_range', 'start': '2012-01-01', 'end': '2017-12-31'}])
        expected = {a['id'] for a in LIBRARY if shown(a) and P1 in a['personIds'] and a['city'] == 'Taipei'
                    and 2012 <= a['takenAt'].year <= 2017}
        self.assertGreater(len(expected), 2)
        self.assertLess(len(expected), len({a['id'] for a in LIBRARY if shown(a) and P1 in a['personIds']}))
        preview = self.client.post('/sources/preview', json={'source': source, 'shared': {}}).get_json()
        self.assertEqual(preview['count'], len(expected))
        self.assertLessEqual(set(preview['samples']), expected)
        self.use(source)
        self.assertEqual({sources.choose()[0]['id'] for _ in range(40)}, expected)

        # Today's memories with someone in them: memories and a person together
        memories = _source('memories', 'm', also=[{'type': 'people', 'people': [P2], 'match': 'any'}])
        expected = {i for i in immich.memory_assets(TODAY) if shown(BY_ID[i]) and P2 in BY_ID[i]['personIds']}
        self.assertTrue(expected)
        self.assertEqual(self.client.post('/sources/preview', json={'source': memories, 'shared': {}})
                         .get_json()['count'], len(expected))

        # Named without a person's name, and a face in a further condition may be shown
        self.use(memories)
        described = sources.describe(config.immich()['sources'][0])
        self.assertEqual(described['also'], [{'type': 'people', 'people': 1, 'match': 'any', 'excluded': 0}])
        with app._lists_lock:
            app._lists['people'] = None
        self.assertEqual(self.client.get(f'/immich/people/{P2}/thumbnail').status_code, 200)
        self.assertEqual(self.client.get(f'/immich/people/{P1}/thumbnail').status_code, 404)

    def test_thumbnails_only_for_what_the_server_picked(self):
        self.assertEqual(self.client.get(f'/sources/thumbnail/{LIBRARY[0]["id"]}').status_code, 404)
        preview = self.client.post('/sources/preview', json={
            'source': _source('album', 'a', albums=[FAMILY]), 'shared': {}}).get_json()
        self.assertGreater(preview['count'], 0)
        self.assertEqual(self.client.get(f"/sources/thumbnail/{preview['samples'][0]}").status_code, 200)
        self.assertEqual(self.client.get(f'/immich/people/{_id(999)}/thumbnail').status_code, 404)
        people = self.client.get('/immich/people').get_json()['people']
        self.assertEqual([p['named'] for p in people], [True, True, False])
        self.assertNotIn('name', people[0])
        self.assertEqual(self.client.get(f'/immich/people/{P3}/thumbnail').status_code, 200)

    def test_new_albums_show_at_once(self):
        # Someone makes an album in Immich and comes back to the page: it is
        # listed without waiting for the list kept for choosing photos to age
        def names():
            return [album['name'] for album in self.client.get('/immich/albums').get_json()['albums']]

        self.assertEqual(names(), ['Family', 'Not for the frame'])
        FakeImmich.new_albums = [{'id': _id(13), 'albumName': 'Made just now', 'assetCount': 4}]
        self.assertEqual(names(), ['Family', 'Made just now', 'Not for the frame'])
        # Choosing photos keeps using the list it has, so a wake-up asks no more than before
        asked = FakeImmich.requests['GET /api/albums']
        self.assertEqual(len(sources.albums()), 3)
        self.assertEqual(FakeImmich.requests['GET /api/albums'], asked)
        # Immich failing is reported, and does not lose that list
        FakeImmich.albums_fail = True
        self.assertEqual(self.client.get('/immich/albums').status_code, 502)
        self.assertEqual(len(sources.albums()), 3)

    def test_counts_for_unsaved_sources(self):
        listed = [_source('album', 'a', albums=[FAMILY]), _source('people', 'b', people=[P1])]
        payload = self.client.post('/sources/counts', json={'sources': listed,
                                                            'shared': {'exclude_albums': [HIDDEN]}}).get_json()
        settings = dict(config.immich(), exclude_albums=[HIDDEN])
        self.assertEqual(payload['counts']['a'], len(self.expected(sources.source_filter(listed[0], settings))))
        today = {'id': 'today', 'type': 'on_this_day', 'window': 'day', 'years': 'all'}
        self.assertEqual(payload['on_this_day_today'], len(self.expected(sources.source_filter(today, settings))))
        self.assertGreater(payload['on_this_day_today'], 0)

    def test_preview_of_unsaved_settings(self):
        self.use(_source('album', 'a', albums=[FAMILY]))
        self.assertEqual(self.client.post('/preview/render', json={'which': 'current'}).status_code, 404)
        self.client.get('/download')
        self.client.get('/next')
        for which, view, rotation, size, kind in (('current', 'panel', 270, (480, 800), 'image/png'),
                                                  ('next', 'photo', 0, (800, 480), 'image/jpeg')):
            response = self.client.post('/preview/render', json={
                'which': which, 'view': view, 'settings': {'rotation': rotation, 'dither_mode': 'classic'}})
            self.assertEqual(response.status_code, 200, response.get_data()[:200])
            self.assertEqual(response.mimetype, kind)
            self.assertEqual(Image.open(io.BytesIO(response.get_data())).size, size)
        self.assertEqual(self.client.post('/preview/render', json={'which': 'other'}).status_code, 400)
        self.assertEqual(self.client.post('/preview/render', json={
            'which': 'next', 'settings': {'rotation': 45}}).status_code, 400)

    def test_key_permissions_reported(self):
        FakeImmich.permissions = ['album.read', 'asset.read', 'asset.view', 'asset.download']
        info = self.client.get('/immich/info?refresh=1').get_json()
        self.assertEqual(info['permissions']['missing'], ['asset.statistics', 'person.read', 'memory.read'])
        self.assertEqual(info['mode'], 'sources')


if __name__ == '__main__':
    unittest.main()
