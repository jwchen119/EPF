"""
Talking to Immich, and deciding which photo comes next in album mode.

Every call reads the live configuration, so a URL or album changed on the
settings page takes effect on the next request without a restart.

Two ways of choosing photos, picked by what the server can do (capabilities()):
an Immich older than 3.2 only gets the album name (select_asset, tracking.txt);
3.2 and later get photo sources built on its search filters (epf/sources.py).
"""
import os
import random
import threading
import time
from datetime import datetime

import requests

from . import config, state, tracking

# Read once at import, like the original: changing the key means a restart.
apikey = os.getenv('IMMICH_API_KEY')
# What the Dockerfile sets, so that container UIs list the variable
PLACEHOLDER_KEY = 'your-api-key'

headers = {
    'Accept': 'application/json',
    'x-api-key': apikey,
}

def key_missing():
    """
    True when no real key was given. Immich then answers 401, which on its own
    reads like a wrong key rather than a variable that never reached the server.
    """
    return not apikey or apikey == PLACEHOLDER_KEY

def key_missing_hint():
    """ What to tell the person running the container when key_missing() """
    hint = "IMMICH_API_KEY is not set: Immich will refuse every request."
    # The README once spelled it with hyphens (issue #6), and a container set up
    # from that still carries both: the hyphenated one, ignored, and the
    # Dockerfile's placeholder
    if os.getenv('IMMICH-API-KEY'):
        hint += " The container has IMMICH-API-KEY, with hyphens, which is not read; rename it."
    return hint

class ImmichError(Exception):
    """ Carries the message and HTTP status the caller should report """

    def __init__(self, message, status=500):
        super().__init__(message)
        self.message = message
        self.status = status

# Immich on the LAN answers in well under a second; these only matter when it
# is down. Without them a request to an Immich that accepts the connection but
# never answers would hang the handler, and the frame would give up at its own
# 50-second limit without ever learning why. They have to stay inside that
# limit so the device gets a status code it can act on.
CONNECT_TIMEOUT = 5
READ_TIMEOUT = 20
# The original can be a RAW file of tens of megabytes. The read timeout only
# covers each chunk, so a trickling connection could outlast the frame: the
# whole download also gets a deadline.
DOWNLOAD_TIMEOUT = (CONNECT_TIMEOUT, 15)
DOWNLOAD_DEADLINE = 25

def _call(method, url, **kwargs):
    """
    requests.request() with the API key and timeouts, reporting a transport
    failure as an ImmichError the routes can return: 504 when Immich did not
    answer in time, 502 when it could not be reached at all.
    """
    kwargs.setdefault('timeout', (CONNECT_TIMEOUT, READ_TIMEOUT))
    try:
        return requests.request(method, url, headers=headers, **kwargs)
    except requests.Timeout as error:
        raise ImmichError(f"Immich did not answer in time: {error}", 504)
    except requests.RequestException as error:
        raise ImmichError(f"Could not reach Immich: {error}", 502)

def base_url():
    return config.immich()['url']

def album_name():
    return config.immich()['album']

def photo_link(asset_id):
    """ The asset in the configured server's web UI, so the link works on the LAN """
    return f"{base_url().rstrip('/')}/photos/{asset_id}"

def resolve_album_id():
    """ Look up the configured album, raising ImmichError if it cannot be used """
    response = _call('GET', f"{base_url()}/api/albums")
    if response.status_code != 200:
        if response.status_code == 401 and key_missing():
            raise ImmichError(key_missing_hint(), 502)
        raise ImmichError(f"Failed to fetch albums (Immich returned {response.status_code})", 502)

    wanted = album_name()
    albumid = next((item['id'] for item in response.json()
                    if item['albumName'] == wanted), None)
    if not albumid:
        raise ImmichError("Album not found", 404)
    return albumid

def list_album_assets(albumid):
    """
    Every asset in the album.

    Immich v3 breaking change: GET /api/albums/{id} no longer returns the
    'assets' property, so this goes through the paginated search endpoint.

    Videos are left out: an album may hold them, and handing one to the image
    pipeline only fails later, where PIL can say no more than "cannot identify
    image file".
    """
    assets = []
    page = 1
    while True:
        search_body = {
            "albumIds": [albumid],
            "type": "IMAGE",
            "size": 1000,
            "page": page,
            "withExif": True,
        }
        response = _call('POST', f"{base_url()}/api/search/metadata", json=search_body)
        if response.status_code != 200:
            raise ImmichError(f"Failed to fetch album details (Immich returned {response.status_code})", 502)

        result = response.json().get('assets', {})
        # Filtered again here in case an older server ignores the type above
        assets.extend(item for item in result.get('items', [])
                      if item.get('type', 'IMAGE') == 'IMAGE')

        next_page = result.get('nextPage')
        if not next_page:
            break
        page = int(next_page)

    if not assets:
        raise ImmichError("No images found in album", 404)
    return assets

def fetch_original(asset_id):
    """ The asset's original bytes, for the image pipeline """
    deadline = time.monotonic() + DOWNLOAD_DEADLINE
    response = _call('GET', f"{base_url()}/api/assets/{asset_id}/original",
                     timeout=DOWNLOAD_TIMEOUT, stream=True)
    with response:
        if response.status_code != 200:
            raise ImmichError(f"Failed to download image (Immich returned {response.status_code})", 502)
        chunks = []
        try:
            # Small chunks: iter_content only returns once a chunk is full, so the
            # deadline is checked at most one chunk late on a slow connection
            for chunk in response.iter_content(chunk_size=8 * 1024):
                chunks.append(chunk)
                if time.monotonic() > deadline:
                    raise ImmichError("Downloading the original took too long", 504)
        except requests.RequestException as error:
            raise ImmichError(f"Download from Immich failed: {error}", 502)
    return b''.join(chunks)

def fetch_thumbnail(asset_id, size='preview'):
    """
    (bytes, content type) for a browser-friendly rendering of the asset, in
    one of Immich's sizes: 'preview' (large) or 'thumbnail' (small).

    A thumbnail rather than the original because originals may be HEIC or RAW,
    which browsers cannot display, and it has to come through the server at all
    because the API key never reaches the browser.
    """
    try:
        response = requests.get(f"{base_url()}/api/assets/{asset_id}/thumbnail",
                                headers=headers, params={'size': size}, timeout=15)
    except requests.RequestException as error:
        raise ImmichError(f"Could not reach Immich: {error}", 502)

    if response.status_code != 200:
        raise ImmichError(f"Immich returned {response.status_code}", 502)

    return response.content, response.headers.get('Content-Type', 'image/jpeg')

def check_health():
    """
    One request that settles reachability, credentials and, in album mode,
    whether the configured album exists. Returns the shape /status reports,
    using codes rather than sentences so the page can phrase them in whichever
    language it is showing, plus the Immich version and the mode it puts the
    frame in.
    """
    if not base_url():
        return {'state': 'error', 'code': 'not_configured'}
    if key_missing():
        return {'state': 'error', 'code': 'no_key'}

    try:
        response = requests.get(f"{base_url()}/api/albums", headers=headers, timeout=6)
    except requests.RequestException:
        return {'state': 'error', 'code': 'unreachable'}

    if response.status_code in (401, 403):
        return {'state': 'error', 'code': 'unauthorized'}
    if response.status_code != 200:
        return {'state': 'error', 'code': 'server_error', 'http': response.status_code}

    caps = capabilities()
    facts = {'mode': 'sources' if caps['sources'] else 'album',
             'version': '.'.join(str(part) for part in caps['version']) if caps['version'] else None}
    wanted = album_name()
    names = [album.get('albumName') for album in response.json()]
    if caps['sources'] and config.immich().get('sources'):
        return dict(facts, state='ok', code='connected')
    if not wanted:
        # Photo sources with none saved yet, or album mode with no album
        return dict(facts, state='warn', code='no_sources' if caps['sources'] else 'not_configured')
    if wanted in names:
        return dict(facts, state='ok', code='connected', album=wanted)
    return dict(facts, state='warn', code='album_missing', album=wanted)

def _taken_at(asset):
    return asset.get('exifInfo', {}).get('dateTimeOriginal', '1970-01-01T00:00:00')

def taken_at_text(asset):
    """
    When the photo was taken, for display. Empty when Immich has no EXIF date.

    Already fetched: list_album_assets asks withExif, and 'newest' ordering sorts
    on this very field.
    """
    raw = (asset or {}).get('exifInfo', {}).get('dateTimeOriginal')
    if not raw:
        return ''
    # 2019-08-14T10:23:45.000+08:00 -> 2019-08-14 10:23
    text = str(raw)
    return text[:16].replace('T', ' ') if len(text) >= 16 else text

def photo_keys(asset):
    """
    What a photo is remembered by when choosing: its id and, when Immich has
    found copies of it, its duplicate group. Shown, recent and swapped-away
    photos are kept by both, so that a copy counts as the photo itself; ordered
    newest first, a copy, taken at the same moment, used to come straight after.
    """
    return [asset['id']] + ([asset['duplicateId']] if asset.get('duplicateId') else [])

def known(asset, keys):
    """ Whether a photo, or a copy of it, is among keys (from photo_keys) """
    return asset['id'] in keys or bool(asset.get('duplicateId')) and asset['duplicateId'] in keys

def select_asset(assets, passed=()):
    """
    Choose which asset to show next, honouring image_order and the history in
    tracking.txt. The history is reset when the album runs out, or when a newer
    photo turns up while ordering by date. Photos in passed (swapped away, the
    photo_keys of each, oldest first) are chosen only when nothing else is left.
    """
    order = config.immich()['image_order']
    shown = tracking.shown_ids()

    if order == 'newest':
        latest = max(assets, key=_taken_at)
        if not shown or not known(latest, shown):
            tracking.reset(reason='newer_photo')
            remaining = sorted(assets, key=_taken_at, reverse=True)
        else:
            remaining = sorted([a for a in assets if not known(a, shown)],
                               key=_taken_at, reverse=True)
        if not remaining:
            # Everything has been shown and nothing is newer: begin again rather
            # than indexing an empty list, which used to 500 the device
            tracking.reset(reason='album_exhausted')
            remaining = sorted(assets, key=_taken_at, reverse=True)
        return _not_passed(remaining, passed)[0]

    remaining = [a for a in assets if not known(a, shown)]
    if not remaining:
        tracking.reset(reason='album_exhausted')
        remaining = assets
    return random.choice(_not_passed(remaining, passed))

def _not_passed(assets, passed):
    """ The assets not swapped away; failing that, all but the last swapped away; failing that, all """
    every = {key for keys in passed for key in keys}
    last = set(passed[-1]) if passed else set()
    return ([a for a in assets if not known(a, every)]
            or [a for a in assets if not known(a, last)] or assets)

def refresh_next_photo(passed=()):
    """ Choose and remember the photo the frame will get next. Raises ImmichError. """
    albumid = resolve_album_id()
    asset = select_asset(list_album_assets(albumid), passed)
    state.next_photo.update({'asset': asset, 'album': album_name(),
                             'album_id': albumid, 'chosen_at': datetime.now(),
                             'rendered': None})
    return asset

# ------------------------------------------------------- what the server can do

# Search API v2 - a filter object with all/any/none lists and or-branches -
# arrived in Immich 3.2.0. Photo sources are built on it; an older server only
# gets the album name.
SOURCES_MIN_VERSION = (3, 2)
# How long a capability check stands: an upgraded Immich is picked up within
# this, without a restart
CAPABILITIES_TTL = 600
# How long an Immich that did not answer is left alone. One /download asks
# for the capabilities several times; without this each asked Immich again
# and waited out the timeout, 41 s in all, nearly the frame's 50 s.
UNREACHABLE_RETRY = 60
_capabilities = {'url': None, 'checked': 0.0, 'value': None, 'failed': None}
_capabilities_lock = threading.Lock()
_NOT_REACHED = {'reachable': False, 'version': None, 'sources': False,
                'faces': False, 'smart': False, 'permissions': None}

def _public_json(path):
    """
    GET one of the endpoints Immich answers without a key: (reached, payload),
    reached False when no connection was made at all, payload None unless it
    answered 200 with JSON.
    """
    try:
        response = requests.get(f"{base_url().rstrip('/')}{path}",
                                headers={'Accept': 'application/json'}, timeout=6)
    except requests.RequestException:
        return False, None
    if response.status_code != 200:
        return True, None
    try:
        return True, response.json()
    except ValueError:
        return True, None

def _parse_version(payload):
    """ [major, minor, patch] from /api/server/version, or None when it reads oddly """
    try:
        return [int(payload['major']), int(payload['minor']), int(payload['patch'])]
    except (TypeError, KeyError, ValueError):
        return None

def _probe_filter_search():
    """
    Whether the server takes a v2 search filter, by asking it to count with one.
    Only used when the version cannot be read (a build from source, a fork):
    True, False, or None when the answer says nothing either way.
    """
    try:
        response = _call('POST', f"{base_url()}/api/search/statistics",
                         json={'filter': {'type': {'eq': 'IMAGE'}}})
    except ImmichError:
        return None
    if response.status_code == 200:
        return True
    if response.status_code in (400, 404):
        return False
    return None

def _key_permissions():
    """
    The API key's permissions as Immich reports them ('all' or a list of
    names), or None when it cannot say: an older server, or no key.
    """
    if key_missing():
        return None
    try:
        response = _call('GET', f"{base_url()}/api/api-keys/me")
    except ImmichError:
        return None
    if response.status_code != 200:
        return None
    try:
        permissions = response.json().get('permissions')
    except (ValueError, AttributeError):
        return None
    return permissions if isinstance(permissions, list) else None

def capabilities(refresh=False):
    """
    Which Immich this is and what the frame can ask of it:

      reachable    whether the public endpoints answered at all
      version      [major, minor, patch], or None when unreadable
      sources      whether photo sources can be used (3.2 or later)
      faces        facial recognition is switched on, so people get recognised
      smart        smart search (machine learning) is switched on
      permissions  the API key's permissions, None when Immich cannot say

    /api/server/version and /api/server/features need no key. The answer is
    kept for CAPABILITIES_TTL; when Immich cannot be reached, the last answer
    for the same URL stands, so a restart of Immich does not flip the mode.
    """
    url = base_url()
    now = time.monotonic()
    with _capabilities_lock:
        same = _capabilities['url'] == url
        cached = _capabilities['value'] if same else None
        failed = _capabilities['failed'] if same else None
        if not refresh:
            if cached and now - _capabilities['checked'] < CAPABILITIES_TTL:
                return cached
            if failed is not None and now - failed < UNREACHABLE_RETRY:
                return dict(cached or _NOT_REACHED, reachable=False)

    reached, version_payload = _public_json('/api/server/version')
    # A server that took no connection is not asked a second time
    features = _public_json('/api/server/features')[1] if reached else None
    if version_payload is None and features is None:
        with _capabilities_lock:
            if not same:
                _capabilities.update({'url': url, 'checked': 0.0, 'value': None})
            _capabilities['failed'] = now
        return dict(cached or _NOT_REACHED, reachable=False)

    version = _parse_version(version_payload)
    if version is not None:
        sources = tuple(version[:2]) >= SOURCES_MIN_VERSION
    else:
        sources = bool(_probe_filter_search())
    features = features if isinstance(features, dict) else {}
    value = {
        'reachable': True,
        'version': version,
        'sources': sources,
        'faces': bool(features.get('facialRecognition')),
        'smart': bool(features.get('smartSearch')),
        'permissions': _key_permissions(),
    }
    with _capabilities_lock:
        _capabilities.update({'url': url, 'checked': now, 'value': value, 'failed': None})
    return value

def sources_mode():
    """ Whether photos come from photo sources (Immich 3.2 or later) rather than the album name """
    return capabilities()['sources']

# ----------------------------------------------------------- search API v2

def _post_json(path, body, what):
    response = _call('POST', f"{base_url()}{path}", json=body)
    if response.status_code != 200:
        if response.status_code == 401 and key_missing():
            raise ImmichError(key_missing_hint(), 502)
        raise ImmichError(f"{what} failed (Immich returned {response.status_code})", 502)
    try:
        return response.json()
    except ValueError:
        raise ImmichError(f"{what} failed: Immich sent something that is not JSON", 502)

def _images_only(items):
    # Filtered again here: the filter already asks for images, but a video
    # reaching the image pipeline only fails much later and less clearly
    return [item for item in items or [] if item.get('type', 'IMAGE') == 'IMAGE']

def count_assets(search_filter):
    """ How many assets match a v2 search filter """
    payload = _post_json('/api/search/statistics', {'filter': search_filter}, 'Counting photos')
    try:
        return int(payload.get('total', 0))
    except (TypeError, ValueError, AttributeError):
        return 0

def random_assets(search_filter, size):
    """ Up to size random images matching a v2 search filter, with EXIF """
    payload = _post_json('/api/search/random',
                         {'filter': search_filter, 'size': size, 'withExif': True}, 'Picking photos')
    return _images_only(payload if isinstance(payload, list) else [])

def search_assets(search_filter, size=1000, cursor=None, newest_first=False):
    """ One page of images matching a v2 search filter: (items, cursor of the next page or None) """
    body = {'filter': search_filter, 'size': size, 'withExif': True}
    if cursor:
        body['cursor'] = cursor
    if newest_first:
        body['orderBy'] = {'field': 'localDateTime', 'direction': 'desc'}
    payload = _post_json('/api/search/metadata', body, 'Searching photos')
    result = (payload or {}).get('assets') or {}
    return _images_only(result.get('items')), result.get('nextCursor')

def list_albums():
    """ Every album the key's user can see, owned or shared: [{'id', 'name', 'count'}] """
    response = _call('GET', f"{base_url()}/api/albums")
    if response.status_code != 200:
        raise ImmichError(f"Failed to fetch albums (Immich returned {response.status_code})", 502)
    return [{'id': album['id'], 'name': album.get('albumName') or '',
             'count': album.get('assetCount') or 0}
            for album in response.json() if album.get('id')]

def list_people():
    """
    Every person Immich recognised and nobody hid: [{'id', 'named'}], in
    Immich's own order. Names stay on the server: the settings page shows
    faces only.
    """
    people = []
    for page in range(1, 21):
        response = _call('GET', f"{base_url()}/api/people",
                         params={'size': 500, 'page': page, 'withHidden': 'false'})
        if response.status_code != 200:
            raise ImmichError(f"Failed to fetch people (Immich returned {response.status_code})", 502)
        payload = response.json()
        for person in payload.get('people') or []:
            if person.get('id') and not person.get('isHidden'):
                people.append({'id': person['id'], 'named': bool((person.get('name') or '').strip())})
        if not payload.get('hasNextPage'):
            break
    return people

def memory_assets(day):
    """
    The images in the memories Immich shows on a day (a date): their ids, in
    the memories' order, each once. A memory carries more than its photos - a
    birthday memory names its person - and none of that leaves this function.
    Raises ImmichError, with status 403 when the key may not read memories.
    """
    response = _call('GET', f"{base_url()}/api/memories", params={'for': day.isoformat()})
    if response.status_code != 200:
        raise ImmichError(f"Failed to fetch memories (Immich returned {response.status_code})",
                          403 if response.status_code == 403 else 502)
    try:
        memories = response.json()
    except ValueError:
        raise ImmichError("Failed to fetch memories: Immich sent something that is not JSON", 502)
    ids = []
    for memory in memories if isinstance(memories, list) else []:
        for asset in _images_only((memory or {}).get('assets')):
            if asset.get('id') and asset['id'] not in ids:
                ids.append(asset['id'])
    return ids

def fetch_person_thumbnail(person_id):
    """ (bytes, content type) of a person's face, for the settings page """
    try:
        response = requests.get(f"{base_url()}/api/people/{person_id}/thumbnail",
                                headers=headers, timeout=15)
    except requests.RequestException as error:
        raise ImmichError(f"Could not reach Immich: {error}", 502)
    if response.status_code != 200:
        raise ImmichError(f"Immich returned {response.status_code}", 502)
    return response.content, response.headers.get('Content-Type', 'image/jpeg')

def place_names(kind):
    """ The countries or cities that occur in the library, sorted """
    response = _call('GET', f"{base_url()}/api/search/suggestions", params={'type': kind})
    if response.status_code != 200:
        raise ImmichError(f"Failed to fetch places (Immich returned {response.status_code})", 502)
    names = {str(name).strip() for name in response.json() if name and str(name).strip()}
    return sorted(names)
