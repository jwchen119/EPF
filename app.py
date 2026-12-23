#-*- coding:utf8 -*-
"""
The Flask app and its HTTP routes.

Everything else lives in the epf package: see epf/__init__.py for the map. The
contract with the firmware is /download and /sleep; the rest serves the settings
page. Run with `python app.py`, or `docker compose up -d`.
"""
import io
import json
import math
import os
import socket
import threading
import time
from datetime import datetime, timedelta

from concurrent.futures import ThreadPoolExecutor

import ntplib
import numpy as np
from flask import (Flask, jsonify, redirect, render_template, request, send_file,
                   url_for)
from PIL import Image, ImageOps
from epf import (__version__, battery, calibration, config, credentials, discovery, dither,
                 eventlog, imaging, immich, notify, sources, state, tracking)

app = Flask(__name__)
# Photos of the calibration card come straight from phones, a few MB each
app.config['MAX_CONTENT_LENGTH'] = 48 * 1024 * 1024
CALIBRATION_MAX_PHOTOS = 6

# ---------------------------------------------------------------- template glue

@app.context_processor
def inject_current_year():
    """ Expose the current year to every template, so the footer never goes stale """
    return {'current_year': datetime.now().year}

@app.context_processor
def inject_version():
    """ Expose the server's release, shown in the footer """
    return {'version': __version__}

@app.context_processor
def inject_static_url():
    """
    static_url('css/settings.css') with the file's modification time appended, so
    a browser cannot keep serving a stale stylesheet or script after an update.
    """
    def static_url(filename):
        try:
            version = int(os.path.getmtime(os.path.join(app.static_folder, filename)))
        except OSError:
            version = 0
        return url_for('static', filename=filename, v=version)

    return {'static_url': static_url}

@app.context_processor
def inject_current_photo():
    """ Expose the photo the frame is showing, or None before the first check-in """
    if not state.last_photo['asset_id']:
        return {'photo': None}

    shown_at = state.last_photo['shown_at']
    return {'photo': {
        'asset_id': state.last_photo['asset_id'],
        'taken_at': state.last_photo['taken_at'] or '',
        # The configured server rather than my.immich.app, so the link opens the
        # web UI on the LAN instead of needing an internet round trip
        'link': immich.photo_link(state.last_photo['asset_id']),
        # Kept with its offset, so a new time zone shows it in the new one
        'shown_at': shown_at.astimezone().strftime('%Y-%m-%d %H:%M') if shown_at else '',
        # The photo source it came from, named as sources.describe() does
        'source': state.last_photo.get('source'),
    }}

def _no_store(response):
    """ Status, previews and the log change constantly: never cache them """
    response.headers['Cache-Control'] = 'no-store'
    return response

def _flat_defaults():
    """
    Every default in one flat dict.

    The page's reset button looks fields up by form-field name, which is unique
    across the sections, so it does not need the nesting.
    """
    flat = {}
    for values in config.DEFAULT_CONFIG.values():
        flat.update(values)
    return flat

def _fresh_battery():
    """ The last reported voltage, or 0 once it is more than an hour old """
    if time.time() - state.battery['updated'] < 3600:
        return state.battery['voltage']
    return 0

# --------------------------------------------------------------- settings page

@app.route('/setting', methods=['GET', 'POST'])
def settings():
    voltage = _fresh_battery()
    percentage = battery.percentage(voltage) if voltage > 0 else 0

    if voltage > 0:
        print(f"Battery: {voltage:.0f}mV ({percentage:.1f}%)")
    else:
        print("No battery information available")

    def render(error=None):
        return render_template('settings.html',
                               config=config.current,
                               settings=_flat_settings(),
                               defaults=_flat_defaults(),
                               battery_voltage=voltage,
                               battery_percentage=percentage,
                               timezones=config.zone_groups(config.immich().get('timezone') or ''),
                               container_zone=config.container_zone(),
                               error=error)

    if request.method != 'POST':
        return render()

    # The page sends JSON: photo sources are lists of objects, which a form
    # cannot carry. A plain form post still works for everything else.
    if request.is_json:
        try:
            submitted = _settings_from_json(request.get_json(silent=True))
        except ValueError as error:
            return _no_store(jsonify({'error': str(error)})), 400
        problem = _check_settings(submitted)
        if problem:
            return _no_store(jsonify({'error': problem})), 400
        try:
            _store_settings(submitted)
        except Exception as error:
            return _no_store(jsonify({'error': f"Error saving configuration: {error}"})), 500
        return _no_store(jsonify({'saved': True}))

    submitted = {}
    for section in config.sections():
        live = config.current[section]
        submitted[section] = {}
        for key, previous in live.items():
            if key in SOURCE_FIELDS:
                # Not in a form: kept as they are
                submitted[section][key] = previous
                continue
            if key in CHECKBOX_FIELDS:
                # An unticked box is simply absent from the form, so its
                # absence has to mean False rather than "unchanged"
                submitted[section][key] = key in request.form
                continue
            if key in BOOLEAN_FIELDS:
                # A select rather than a checkbox, because an unchecked checkbox
                # is simply absent from the form and would look like "unchanged"
                submitted[section][key] = request.form.get(key, str(previous)) == 'true'
                continue
            raw = request.form.get(key, previous)
            try:
                submitted[section][key] = NUMBER_FIELDS[key](raw) if key in NUMBER_FIELDS else raw
            except (TypeError, ValueError):
                return render(error=f"'{key}' is not a valid number")
            # float() also reads 'nan' and 'inf', which no comparison catches
            if key in NUMBER_FIELDS and not math.isfinite(submitted[section][key]):
                return render(error=f"'{key}' is not a valid number")

    problem = _check_settings(submitted)
    if problem:
        return render(error=problem)
    try:
        _store_settings(submitted)
    except Exception as error:
        return render(error=f"Error saving configuration: {error}")
    return redirect(url_for('settings'))

# Field name -> how to read it. Anything else is text.
NUMBER_FIELDS = {'rotation': int, 'enhanced': float, 'contrast': float, 'strength': float,
                 'cc_strength': float, 'cc_chroma': float, 'cc_warmth': float, 'cc_tint': float,
                 'sleep_start_hour': int, 'sleep_start_minute': int,
                 'sleep_end_hour': int, 'sleep_end_minute': int, 'wakeup_interval': int,
                 'battery_threshold': int, 'min_interval_hours': int}
BOOLEAN_FIELDS = {'enabled'}
CHECKBOX_FIELDS = {'use_telegram', 'use_line'}
# Checked by epf/sources.py rather than read as text
SOURCE_FIELDS = ('sources',) + sources.SHARED_KEYS
# The sliders' ranges, which a hand-made request is held to as well
SLIDER_RANGES = {'enhanced': (0.0, 2.0), 'contrast': (0.0, 2.0), 'strength': (0.0, 1.0)}

def _flat_settings():
    """ Every live setting in one flat dict, as the page keeps them: the names are unique across sections """
    flat = {}
    for values in config.current.values():
        flat.update(values)
    return flat

def _settings_from_json(payload):
    """
    The settings to store, from the page's JSON: one flat object like
    _flat_settings(). A field it leaves out keeps its value. Raises ValueError
    naming the field at fault.
    """
    if not isinstance(payload, dict):
        raise ValueError("Expected a JSON object")
    submitted = {}
    for section in config.sections():
        values = {}
        for key, previous in config.current[section].items():
            if key in SOURCE_FIELDS:
                continue
            raw = payload.get(key, previous)
            if key in BOOLEAN_FIELDS or key in CHECKBOX_FIELDS:
                values[key] = raw if isinstance(raw, bool) else str(raw).lower() == 'true'
            elif key in NUMBER_FIELDS:
                try:
                    value = NUMBER_FIELDS[key](raw)
                except (TypeError, ValueError):
                    raise ValueError(f"'{key}' is not a valid number")
                if not math.isfinite(value):
                    raise ValueError(f"'{key}' is not a valid number")
                values[key] = value
            else:
                if raw is None:
                    raw = ''
                if not isinstance(raw, (str, int, float)) or isinstance(raw, bool):
                    raise ValueError(f"'{key}' must be text")
                values[key] = str(raw).strip()
        submitted[section] = values
    try:
        submitted['immich']['sources'] = sources.clean_sources(
            payload.get('sources', config.immich().get('sources')))
        submitted['immich'].update(sources.clean_shared(payload, config.immich()))
    except sources.Invalid as error:
        raise ValueError(str(error))
    return submitted

def _check_settings(submitted):
    """
    What the page cannot send but a hand-made request could: the error to
    report, or None. Values a slider bounds are clamped rather than refused.
    """
    values = submitted['immich']
    if values['rotation'] not in [0, 90, 180, 270]:
        return "Rotation must be 0, 90, 180, or 270 degrees"
    if values.get('dither_mode') not in DITHER_MODES:
        return "Unknown dithering method"
    if values.get('display_mode') not in ('fit', 'fill'):
        return "Unknown display mode"
    if values.get('image_order') not in ('random', 'newest'):
        return "Unknown photo order"
    for key, (low, high) in list(CC_RANGES.items()) + list(SLIDER_RANGES.items()):
        values[key] = min(max(values[key], low), high)
    for key, high in (('sleep_start_hour', 23), ('sleep_end_hour', 23),
                      ('sleep_start_minute', 59), ('sleep_end_minute', 59)):
        if not 0 <= values[key] <= high:
            return f"'{key}' is out of range"
    if not 1 <= values['wakeup_interval'] <= 1440:
        return "'wakeup_interval' is out of range"
    if values.get('timezone') and values['timezone'] not in config.zone_names():
        return f"Unknown time zone '{values['timezone']}'"
    notify_values = submitted['notify']
    if not 1 <= notify_values['battery_threshold'] <= 100:
        return "'battery_threshold' is out of range"
    if not 1 <= notify_values['min_interval_hours'] <= 168:
        return "'min_interval_hours' is out of range"
    return None

def _store_settings(submitted):
    """ Write, adopt and log checked settings. Raises when config.yaml cannot be written. """
    # Record only the fields that actually moved, so the log stays useful; a
    # list (the sources, the people or albums left out) is recorded by length.
    # Compared before the file is written: the watcher reloads it on a thread
    # and may have adopted the new values already, leaving nothing to record.
    changes = {}
    for section, values in submitted.items():
        for key, value in values.items():
            old = config.current[section].get(key)
            if old != value:
                if isinstance(value, list) or isinstance(old, list):
                    changes[key] = [len(old or []), len(value or [])]
                else:
                    changes[key] = [old, value]

    config.write_file(submitted)
    config.apply(submitted)
    eventlog.record('settings_saved', ip=eventlog.client_ip(), changes=changes or None)

    # A source removed or with new conditions starts a new history; drop the
    # ones nothing uses any more. Only from a saved list: until one is saved
    # the album stands in, and its history stays.
    saved_sources = submitted['immich'].get('sources') or []
    if saved_sources:
        tracking.keep_sources({sources.history_key(source) for source in saved_sources})

    # A new look or source makes the prepared image stale; prepare again
    state.clear_rendered()
    start_preparing()

@app.route('/')
def index():
    return redirect(url_for('settings'))

# ------------------------------------------------------------------- page data

@app.route('/status')
def status():
    """
    Live health for the header: can we reach Immich, and is the frame checking in.

    Returns machine-readable codes rather than sentences, so the page can render
    them in whichever language it is showing.
    """
    # The device is silent between wake-ups, so "connected" can only mean
    # "checked in recently enough", measured against its own wake-up interval.
    # Compared with their offsets, as the time zone may have changed since.
    last_seen = (datetime.fromtimestamp(state.battery['updated']).astimezone()
                 if state.battery['updated'] else None)
    shown_at = state.last_photo['shown_at']
    if shown_at and (last_seen is None or shown_at > last_seen):
        last_seen = shown_at

    if last_seen is None:
        frame = {'state': 'unknown', 'code': 'never', 'minutes_ago': None}
    else:
        minutes_ago = max(0, int((datetime.now().astimezone() - last_seen).total_seconds() // 60))
        interval = int(config.immich()['wakeup_interval'])
        frame = {
            'state': 'ok' if minutes_ago <= interval * 2 else 'warn',
            'code': 'seen',
            'minutes_ago': minutes_ago,
            'last_seen': last_seen.astimezone().strftime('%Y-%m-%d %H:%M'),
        }

    # When it will look again, as /sleep would answer it now
    upcoming = next_wakeup_time(datetime.now())
    frame['next_wakeup'] = upcoming.strftime('%H:%M')
    frame['next_wakeup_tomorrow'] = upcoming.date() > datetime.now().date()

    voltage = _fresh_battery()
    return _no_store(jsonify({
        'immich': immich.check_health(),
        'frame': frame,
        'battery': {
            'voltage': voltage,
            'percentage': battery.percentage(voltage) if voltage > 0 else None,
        },
    }))

@app.route('/log')
def read_log():
    """ Recent events, newest first """
    try:
        limit = min(max(int(request.args.get('limit', 50)), 1), 500)
    except ValueError:
        limit = 50
    return _no_store(jsonify({'entries': eventlog.recent(limit)}))

@app.route('/notify/bind', methods=['POST'])
def bind_notification():
    """
    Store credentials for a channel, but only once a test message has arrived.

    Nothing is written unless the send succeeds, so "bound" always means "known
    to work" rather than "something was typed in".
    """
    channel = request.form.get('channel')
    if channel not in credentials.FIELDS:
        return _no_store(jsonify({"error": "unknown_channel", "detail": channel})), 400

    values = {field: (request.form.get(field) or '').strip()
              for field in credentials.FIELDS[channel]}
    missing = [field for field, value in values.items() if not value]
    if missing:
        return _no_store(jsonify({"error": "not_configured",
                                  "detail": ', '.join(missing)})), 400

    try:
        notify.send("E-paper frame: notifications are set up", channel, values)
    except notify.NotifyError as error:
        eventlog.record('error', where='notify', message=error.code,
                        detail=error.detail, channel=channel)
        return _no_store(jsonify({"error": error.code, "detail": error.detail})), 502

    credentials.save_verified(channel, values)
    eventlog.record('notify_bound', channel=channel, ip=eventlog.client_ip())
    return _no_store(jsonify({'bound': True, 'channel': channel,
                              'channels': credentials.summary()}))

@app.route('/notify/unbind', methods=['POST'])
def unbind_notification():
    """ Forget a channel's credentials """
    channel = request.form.get('channel')
    if channel not in credentials.FIELDS:
        return _no_store(jsonify({"error": "unknown_channel", "detail": channel})), 400

    credentials.forget(channel)
    eventlog.record('notify_unbound', channel=channel, ip=eventlog.client_ip())
    return _no_store(jsonify({'channels': credentials.summary()}))

@app.route('/notify/channels')
def notification_channels():
    """ Whether each channel is bound. Never the credentials themselves. """
    return _no_store(jsonify({'channels': credentials.summary(),
                              'fields': {c: list(f) for c, f in credentials.FIELDS.items()}}))

@app.route('/notify/test', methods=['POST'])
def test_notification():
    """
    Send where a real warning would go, so the test proves the actual path.

    That means linked and ticked, not merely linked: testing a service the page
    has unticked would be reporting on something that will never be used.
    """
    channels = notify.send_channels()
    if not channels:
        return _no_store(jsonify({"error": "not_configured", "detail": "no channel bound"})), 400

    failures = {}
    for channel in channels:
        try:
            notify.send("E-paper frame: test notification", channel)
            eventlog.record('notified', channel=channel, reason='test')
        except notify.NotifyError as error:
            failures[channel] = error.detail or error.code
            eventlog.record('error', where='notify', message=error.code,
                            detail=error.detail, channel=channel)

    if failures:
        return _no_store(jsonify({"error": "rejected", "detail": failures})), 502
    return _no_store(jsonify({'sent': True, 'channels': channels}))

@app.route('/log/clear', methods=['POST'])
def clear_log():
    """ Empty the event log, then record that it happened """
    try:
        eventlog.clear()
    except Exception as error:
        return _no_store(jsonify({"error": str(error)})), 500

    eventlog.record('log_cleared', ip=eventlog.client_ip())
    return _no_store(jsonify({'cleared': True}))

def _serve_thumbnail(asset_id, size='preview'):
    try:
        content, content_type = immich.fetch_thumbnail(asset_id, size)
    except immich.ImmichError as error:
        return _no_store(jsonify({"error": error.message})), error.status
    return _no_store(send_file(io.BytesIO(content), mimetype=content_type))

@app.route('/preview/original')
def preview_original():
    """ The photo the frame is showing now """
    if not state.last_photo['asset_id']:
        return jsonify({"error": "No photo has been sent to the frame yet"}), 404
    return _serve_thumbnail(state.last_photo['asset_id'])

@app.route('/preview/next')
def preview_next():
    """ The photo the frame will be given on its next wake-up """
    if not state.next_photo['asset']:
        return jsonify({"error": "No photo has been chosen yet"}), 404
    return _serve_thumbnail(state.next_photo['asset']['id'])

@app.route('/next', methods=['GET', 'POST'])
def upcoming_photo():
    """
    What the frame will show next. GET chooses one only if none is remembered;
    POST always picks again, which is what the "swap" button uses: the photo
    it replaces is passed over until the frame has taken one.
    """
    try:
        # One choice at a time, but never waiting for a render: that takes
        # seconds, and a swap during it only makes its result stale
        with _choose_lock:
            needs_choice = (request.method == 'POST' or not state.next_photo['asset']
                            or state.next_photo['signature'] != sources.signature())
            if request.method == 'POST':
                sources.pass_over()
            if needs_choice:
                sources.choose_next()
        if needs_choice:
            start_preparing()
    except immich.ImmichError as error:
        eventlog.record('error', where='next', message=error.message, ip=eventlog.client_ip())
        return _no_store(jsonify({"error": error.message})), error.status

    asset = state.next_photo['asset']
    if not asset:
        return _no_store(jsonify({"error": "No photo could be chosen"})), 404

    if request.method == 'POST':
        eventlog.record('photo_swapped', ip=eventlog.client_ip(), asset_id=asset['id'],
                        album=state.next_photo['album'], source=state.next_photo['source'])

    return _no_store(jsonify({
        'asset_id': asset['id'],
        'link': immich.photo_link(asset['id']),
        'taken_at': immich.taken_at_text(asset),
        # Which photo source it comes from (Immich 3.2 or later), else None
        'source': state.next_photo['source'],
        # Whether the packed image is already waiting for the frame
        'prepared': bool(state.next_photo['rendered']),
    }))

# --------------------------------------------------- photo sources, for the page

# What the page needs to do its work in each mode: album mode reads albums and
# downloads photos; photo sources also count them, list people and read memories
ALBUM_PERMISSIONS = ['album.read', 'asset.read', 'asset.view', 'asset.download']
SOURCES_PERMISSIONS = ['asset.statistics', 'person.read', 'memory.read']
# How long the people list and the places are reused before Immich is asked again
LISTS_TTL = 600
# Sample thumbnails handed to the page stay viewable this long
ISSUED_TTL = 3600
ISSUED_KEPT = 400
# People shown without a name, at most: the named ones come first
UNNAMED_SHOWN = 120

_lists = {'people': None, 'places': None}
_lists_lock = threading.Lock()

def _json_body():
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}

def _version_text(caps):
    return '.'.join(str(part) for part in caps['version']) if caps['version'] else None

def _cached_list(name, build):
    """ One of the lists the page asks for, rebuilt from Immich at most every LISTS_TTL """
    url = immich.base_url()
    now = time.monotonic()
    with _lists_lock:
        hit = _lists[name]
        if hit and hit['url'] == url and now - hit['at'] < LISTS_TTL:
            return hit['value']
    value = build()
    with _lists_lock:
        _lists[name] = {'url': url, 'at': now, 'value': value}
    return value

def _people_with_counts():
    """
    The people for the page's picker: named ones first, by how many photos
    they are in, then the unnamed in Immich's order. Ids and counts only:
    names never leave the server.
    """
    people = immich.list_people()
    named = [person for person in people if person['named']]
    base = {'type': {'eq': 'IMAGE'}, 'visibility': {'eq': 'timeline'}}

    def count_one(person):
        try:
            return immich.count_assets(dict(base, personIds={'any': [person['id']]}))
        except immich.ImmichError:
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        counts = list(pool.map(count_one, named))
    named = [dict(person, count=total) for person, total in zip(named, counts)]
    named.sort(key=lambda person: -(person['count'] or 0))
    unnamed = [dict(person, count=None) for person in people if not person['named']]
    return {'people': named + unnamed[:UNNAMED_SHOWN], 'unnamed_total': len(unnamed)}

def _issue_thumbnails(asset_ids):
    """ Let the page fetch these assets' thumbnails for a while: they were picked here, not named by it """
    now = time.time()
    for asset_id in asset_ids:
        state.issued_thumbnails[asset_id] = now
    if len(state.issued_thumbnails) > ISSUED_KEPT:
        for stale in sorted(state.issued_thumbnails, key=state.issued_thumbnails.get)[:-ISSUED_KEPT]:
            del state.issued_thumbnails[stale]

def _request_settings(body):
    """ The live settings with the shared source settings the page has not saved yet """
    settings = dict(config.immich())
    settings.update(sources.clean_shared(body.get('shared'), config.immich()))
    return settings

@app.route('/immich/info')
def immich_info():
    """
    Which Immich this is, the mode it puts the page in, and whether the API key
    can do what that mode needs. ?refresh=1 asks Immich again at once.
    """
    caps = immich.capabilities(refresh=request.args.get('refresh') == '1')
    permissions = caps['permissions']
    needed = ALBUM_PERMISSIONS + (SOURCES_PERMISSIONS if caps['sources'] else [])
    missing = None
    if permissions is not None:
        missing = [] if 'all' in permissions else [name for name in needed if name not in permissions]
    payload = {
        'reachable': caps['reachable'],
        'version': _version_text(caps),
        'mode': 'sources' if caps['sources'] else 'album',
        'faces': caps['faces'],
        'smart': caps['smart'],
        'permissions': {'known': permissions is not None,
                        'all': bool(permissions and 'all' in permissions),
                        'needed': needed, 'missing': missing},
    }
    # Until any are saved, the album stands in as the one source; the page
    # shows it as such, so saving keeps it rather than dropping it
    if caps['sources']:
        payload['sources'] = sources.effective_sources(config.immich())
    return _no_store(jsonify(payload))

@app.route('/immich/albums')
def immich_albums():
    """
    The albums the key can see, by name. Always asked of Immich, never from
    the list kept for choosing photos: whoever opens this page has often just
    made the album they are looking for. One quick request, which /status
    makes on every page load anyway.
    """
    try:
        listed = sources.albums(refresh=True)
    except immich.ImmichError as error:
        return _no_store(jsonify({'error': error.message})), error.status
    return _no_store(jsonify({'albums': sorted(listed, key=lambda album: album['name'].lower())}))

@app.route('/immich/people')
def immich_people():
    """ The people Immich recognised, without names: [{'id', 'named', 'count'}] """
    try:
        payload = _cached_list('people', _people_with_counts)
    except immich.ImmichError as error:
        return _no_store(jsonify({'error': error.message})), error.status
    return _no_store(jsonify(payload))

@app.route('/immich/people/<person_id>/thumbnail')
def immich_person_thumbnail(person_id):
    """ A person's face, for people the server listed or the settings name: nobody else """
    with _lists_lock:
        listed = (_lists['people'] or {}).get('value') or {}
    known = {person['id'] for person in listed.get('people', [])}
    settings_now = config.immich()
    known.update(settings_now.get('exclude_people') or [])
    for source in settings_now.get('sources') or []:
        for condition in [source] + list(source.get('also') or []):
            known.update(condition.get('people') or [])
            known.update(condition.get('exclude_people') or [])
    if person_id not in known:
        return _no_store(jsonify({'error': 'unknown person'})), 404
    try:
        content, content_type = immich.fetch_person_thumbnail(person_id)
    except immich.ImmichError as error:
        return _no_store(jsonify({'error': error.message})), error.status
    response = send_file(io.BytesIO(content), mimetype=content_type)
    response.headers['Cache-Control'] = 'private, max-age=3600'
    return response

@app.route('/immich/places')
def immich_places():
    """ The countries and cities that occur in the library """
    def build():
        return {'countries': immich.place_names('country'), 'cities': immich.place_names('city')}
    try:
        payload = _cached_list('places', build)
    except immich.ImmichError as error:
        return _no_store(jsonify({'error': error.message})), error.status
    return _no_store(jsonify(payload))

@app.route('/sources/preview', methods=['POST'])
def preview_source():
    """
    How many photos a source being edited has, with six random ones as
    samples. Takes {'source', 'shared'}: neither needs saving first.
    """
    body = _json_body()
    try:
        source = sources.clean_source(body.get('source'))
        settings_now = _request_settings(body)
    except sources.Invalid as error:
        return _no_store(jsonify({'error': 'invalid', 'detail': str(error)})), 400
    try:
        search_filter = sources.source_filter(source, settings_now)
        # None: memories on a day without any, or conditions that rule each other out
        total = immich.count_assets(search_filter) if search_filter else 0
        samples = [asset['id'] for asset in immich.random_assets(search_filter, 6)] if total else []
    except immich.ImmichError as error:
        return _no_store(jsonify({'error': error.message})), error.status
    _issue_thumbnails(samples)
    return _no_store(jsonify({'count': total, 'samples': samples}))

@app.route('/sources/counts', methods=['POST'])
def count_sources():
    """
    The photo count of each source in {'sources', 'shared'}, saved or not, and
    of this day in earlier years, which the page shows by its weight setting.
    """
    body = _json_body()
    try:
        listed = sources.clean_sources(body.get('sources'))
        settings_now = _request_settings(body)
    except sources.Invalid as error:
        return _no_store(jsonify({'error': 'invalid', 'detail': str(error)})), 400
    today = {'id': 'today', 'type': 'on_this_day', 'window': 'day', 'years': 'all'}

    def count_one(source):
        try:
            return sources.count(source, settings_now)
        except immich.ImmichError:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        totals = list(pool.map(count_one, listed + [today]))
    return _no_store(jsonify({'counts': {source['id']: total for source, total in zip(listed, totals)},
                              'on_this_day_today': totals[-1]}))

@app.route('/sources/thumbnail/<asset_id>')
def source_thumbnail(asset_id):
    """ A sample photo's thumbnail, if the server handed it out as one lately """
    issued = state.issued_thumbnails.get(asset_id)
    if not issued or time.time() - issued > ISSUED_TTL:
        return _no_store(jsonify({'error': 'not a sample'})), 404
    # Six of them per look in the editor: Immich's small size, not the preview
    return _serve_thumbnail(asset_id, 'thumbnail')

# ----------------------------------------------------- the settings preview

# The settings the preview can be asked to try before they are saved
PREVIEW_KEYS = ('rotation', 'display_mode', 'dither_mode', 'enhanced', 'contrast', 'strength',
                'cc_strength', 'cc_chroma', 'cc_warmth', 'cc_tint')
# The originals are kept at most this large for the preview: enough for an
# 800 x 480 crop of anything but a panorama, and quick to redo
PREVIEW_SOURCE_SIZE = 1600
_preview_lock = threading.Lock()

def _preview_settings(overrides):
    """ The live settings with the preview's unsaved ones. Raises ValueError. """
    settings_now = dict(config.immich())
    for key in PREVIEW_KEYS:
        if key not in overrides:
            continue
        value = overrides[key]
        if key == 'rotation':
            value = int(value)
            if value not in (0, 90, 180, 270):
                raise ValueError('rotation')
        elif key == 'display_mode':
            if value not in ('fit', 'fill'):
                raise ValueError('display_mode')
        elif key == 'dither_mode':
            if value not in DITHER_MODES:
                raise ValueError('dither_mode')
        else:
            value = float(value)
            if not math.isfinite(value):
                raise ValueError(key)
            low, high = CC_RANGES.get(key) or SLIDER_RANGES[key]
            value = min(max(value, low), high)
        settings_now[key] = value
    return settings_now

def _preview_source(asset_id, original_path):
    """ The photo decoded, turned upright and made smaller, kept for the photo on the frame and the next one """
    image = state.preview_sources.get(asset_id)
    if image is not None:
        return image
    original = immich.fetch_original(asset_id)
    try:
        image = imaging.open_asset(io.BytesIO(original), original_path)
    except Exception:
        image = imaging.open_preview(io.BytesIO(immich.fetch_thumbnail(asset_id)[0]))
    image = ImageOps.exif_transpose(image).convert('RGB')
    image.thumbnail((PREVIEW_SOURCE_SIZE, PREVIEW_SOURCE_SIZE), Image.LANCZOS)
    keep = {state.last_photo['asset_id'], (state.next_photo['asset'] or {}).get('id')}
    for stale in [key for key in state.preview_sources if key not in keep]:
        del state.preview_sources[stale]
    state.preview_sources[asset_id] = image
    return image

@app.route('/preview/render', methods=['POST'])
def render_preview():
    """
    The photo on the frame or the next one, processed with settings that need
    not be saved yet, as the settings page's preview. {'which': 'current' or
    'next', 'view': 'photo' (cropped and enhanced, before dithering) or
    'panel' (dithered, in the panel's calibrated colours), 'settings': {...}}.
    Only those two photos: the page cannot ask for any other.
    """
    body = _json_body()
    which = body.get('which')
    view = 'photo' if body.get('view') == 'photo' else 'panel'
    if which == 'current':
        asset_id, original_path = state.last_photo['asset_id'], state.last_photo.get('original_path')
    elif which == 'next':
        asset = state.next_photo['asset'] or {}
        asset_id, original_path = asset.get('id'), asset.get('originalPath')
    else:
        return _no_store(jsonify({'error': "'which' must be current or next"})), 400
    if not asset_id:
        return _no_store(jsonify({'error': 'no such photo yet'})), 404
    try:
        settings_now = _preview_settings(body.get('settings') or {})
    except (TypeError, ValueError) as error:
        return _no_store(jsonify({'error': f"bad setting {error}"})), 400

    dither_mode = settings_now['dither_mode'] if settings_now.get('dither_mode') in DITHER_MODES else 'classic'
    try:
        # One at a time: each takes a second or more, and a new colour
        # correction builds its table first (several seconds)
        with _preview_lock:
            image = _preview_source(asset_id, original_path)
            args = processing_args(settings_now, dither_mode)
            if view == 'photo':
                shown = imaging.prepare_for_panel(image, args['rotation'], args['display_mode'],
                                                  args['enhanced'], args['contrast'])
            else:
                bmp = imaging.scale_img_in_memory(image, **args)
                pixels = np.asarray(Image.open(bmp).convert('RGB'), dtype=np.int32)
                pure = np.asarray(dither.PURE8, dtype=np.int32)
                indices = np.argmin(((pixels[:, :, None, :] - pure[None, None]) ** 2).sum(-1), -1)
                inks = np.asarray(calibration.current()['palette'], dtype=np.uint8)
                shown = Image.fromarray(inks[indices])
            shown = imaging.as_hung(shown, args['rotation'])
    except immich.ImmichError as error:
        return _no_store(jsonify({'error': error.message})), error.status

    buffer = io.BytesIO()
    if view == 'photo':
        shown.save(buffer, 'JPEG', quality=85)
        mimetype = 'image/jpeg'
    else:
        shown.save(buffer, 'PNG')
        mimetype = 'image/png'
    buffer.seek(0)
    return _no_store(send_file(buffer, mimetype=mimetype))

# ------------------------------------------------ preparing the next photo

RENDER_KEYS = ('rotation', 'display_mode', 'enhanced', 'contrast', 'strength',
               'cc_strength', 'cc_chroma', 'cc_warmth', 'cc_tint')
# classic_cc's fine-tuning, kept within what the settings page offers
CC_RANGES = {'cc_strength': (0.0, 1.0), 'cc_chroma': (0.5, 1.5),
             'cc_warmth': (-10.0, 10.0), 'cc_tint': (-10.0, 10.0)}
# See epf/dither.py: classic, and classic with the colour-correction table
DITHER_MODES = ('classic', 'classic_cc')

def cc_setting(settings, key):
    """
    One of classic_cc's settings, within CC_RANGES. config.yaml may be edited
    by hand, so a missing or unreadable value is the default.
    """
    low, high = CC_RANGES[key]
    try:
        value = float(settings[key])
    except (KeyError, TypeError, ValueError):
        value = config.DEFAULT_CONFIG['immich'][key]
    if not math.isfinite(value):
        value = config.DEFAULT_CONFIG['immich'][key]
    return min(max(value, low), high)

def next_dither():
    """ The dither the next render uses; an unknown one (a removed method) is classic """
    mode = config.immich().get('dither_mode', 'classic')
    return mode if mode in DITHER_MODES else 'classic'

def render_settings():
    """ The settings a rendered image depends on, to tell whether a prepared one is still right """
    settings_now = config.immich()
    used = {key: settings_now[key] for key in RENDER_KEYS}
    used['dither'] = next_dither()
    used['calibration'] = calibration.version()
    return used

def processing_args(settings, dither_mode):
    """
    scale_img_in_memory's keyword arguments for these settings and this dither:
    one place, so the frame's picture and the settings page's preview of it
    cannot drift apart.
    """
    settings_now = dict(settings)
    panel_palette = None
    dot_gain = None
    correction = None
    if dither_mode == 'classic_cc':
        # The correction table is built from the panel's calibration
        measured = calibration.current()
        panel_palette = measured['palette']
        dot_gain = measured['dot_gain']
        # The correction table looks after colour, so classic's saturation
        # boost fades out as the correction comes in: at 0% this is classic.
        # Contrast and strength apply as set.
        share = cc_setting(settings_now, 'cc_strength')
        settings_now['enhanced'] = 1.0 + (1.0 - share) * (settings_now['enhanced'] - 1.0)
        correction = {'strength': share, 'chroma': cc_setting(settings_now, 'cc_chroma'),
                      'warmth': cc_setting(settings_now, 'cc_warmth'),
                      'tint': cc_setting(settings_now, 'cc_tint')}
    return {'rotation': settings_now['rotation'], 'display_mode': settings_now['display_mode'],
            'enhanced': settings_now['enhanced'], 'contrast': settings_now['contrast'],
            'strength': settings_now['strength'], 'dither_mode': dither_mode,
            'panel_palette': panel_palette, 'dot_gain': dot_gain, 'correction': correction}

def render_asset(selected, dither_mode='classic'):
    """
    Fetch, process and pack one asset for the panel, with the given dither.

    Returns (BytesIO of C-array text, timing, fallback) where timing holds the
    milliseconds of each step and the size of the original, and fallback is
    why the original could not be used (None when it could).
    """
    timing = {}
    clock = time.perf_counter()

    def lap(name):
        nonlocal clock
        now = time.perf_counter()
        timing[name] = int((now - clock) * 1000)
        clock = now

    asset_id = selected['id']
    original = immich.fetch_original(asset_id)
    timing['original_bytes'] = len(original)
    lap('fetch_ms')
    # Immich's preview stands in when the original cannot be decoded (AVIF,
    # JPEG XL, a damaged file): it is always JPEG or WebP and still larger than
    # the panel, and a photo beats a wake-up with nothing to show.
    fallback = None
    try:
        image = imaging.open_asset(io.BytesIO(original), selected.get('originalPath'))
    except Exception as error:
        fallback = str(error)
        print(f"Original of {asset_id} unreadable, using the preview: {error}")
        try:
            image = imaging.open_preview(io.BytesIO(immich.fetch_thumbnail(asset_id)[0]))
        except Exception:
            # Report why the original failed, which is the actual problem
            raise error
    lap('decode_ms')

    processed = imaging.scale_img_in_memory(image, **processing_args(config.immich(), dither_mode))
    lap('process_ms')
    c_code = imaging.pack_bmp_for_panel(processed)
    lap('pack_ms')
    return c_code, timing, fallback

# Choosing the next photo (quick) is done under _choose_lock, rendering it
# (seconds) under _render_lock, so a swap never waits for a render. A render
# is kept only if the photo and the settings are still the ones it used.
_choose_lock = threading.Lock()
_render_lock = threading.Lock()
# Set by start_preparing(). A thread that finds a render under way leaves the
# work to the thread rendering, which looks at this again once it is done.
_prepare_wanted = threading.Event()

def _prepare_round():
    # A settings change while rendering makes the result stale, so go round
    # again rather than leave nothing prepared
    for _ in range(3):
        if not sources.configured():
            return
        with _choose_lock:
            if not state.next_photo['asset'] or state.next_photo['signature'] != sources.signature():
                sources.choose_next()
            asset = state.next_photo['asset']
            if not asset or state.next_photo['rendered']:
                return

        settings_used = render_settings()
        c_code, timing, fallback = render_asset(asset, settings_used['dither'])
        with _choose_lock:
            if state.next_photo['asset'] is not asset:
                return  # swapped meanwhile: the swap asked for another round
            if settings_used == render_settings():
                state.next_photo['rendered'] = {
                    'asset_id': asset['id'],
                    'c_code': c_code.getvalue(),
                    'settings': settings_used,
                    'timing': timing,
                    'preview_fallback': fallback,
                }
                total = sum(value for key, value in timing.items() if key.endswith('_ms'))
                print(f"Prepared next photo {asset['id']} in {total} ms")
                return

def prepare_next_photo():
    """
    Choose the next photo if none is remembered, then render it, so /download
    can answer from memory. Listing a large album takes around ten seconds and
    rendering one or two more, and the frame otherwise spends all of it awake
    with the radio on. Runs on a thread and never raises; one render at a time.
    """
    while _prepare_wanted.is_set():
        if not _render_lock.acquire(blocking=False):
            return
        try:
            _prepare_wanted.clear()
            _prepare_round()
        except Exception as error:
            # Only a convenience: the next /download renders on the spot instead
            print(f"Could not prepare the next photo: {error}")
        finally:
            _render_lock.release()

def start_preparing():
    _prepare_wanted.set()
    threading.Thread(target=prepare_next_photo, daemon=True).start()

# ------------------------------------------------- the contract with the frame

def _int_header(name):
    """ A numeric request header, or None when absent or malformed """
    try:
        return int(request.headers.get(name))
    except (TypeError, ValueError):
        return None

# ------------------------------------------------------- colour calibration

@app.route('/calibration')
def calibration_status():
    """ The panel calibration in use, saved or default """
    return _no_store(jsonify(calibration.current()))

@app.route('/calibration/card', methods=['POST'])
def show_calibration_card():
    """ Show the calibration card on the next wake-up, once, instead of a photo """
    state.calibration['pending'] = True
    return _no_store(jsonify({'calibration': 'next wake-up'}))

@app.route('/calibration/measure', methods=['POST'])
def measure_calibration():
    """
    Measure uploaded photos of the calibration card. Form fields: 'photo', one
    or more files, and 'corners', a JSON list holding for each photo the card's
    four corners as fractions of its width and height. Nothing is saved until
    /calibration/apply, and the photos are not kept.
    """
    files = request.files.getlist('photo')
    try:
        corners = json.loads(request.form.get('corners', ''))
    except ValueError:
        corners = None
    if (not files or len(files) > CALIBRATION_MAX_PHOTOS or not isinstance(corners, list)
            or len(corners) != len(files)):
        return jsonify({'error': 'bad_request'}), 400
    result = calibration.measure([(upload.filename or f'photo {number}', upload.read(), marked)
                                  for number, (upload, marked) in enumerate(zip(files, corners), 1)])
    state.calibration['measured'] = result if result['usable'] else None
    return _no_store(jsonify(result))

@app.route('/calibration/apply', methods=['POST'])
def apply_calibration():
    """ Keep the last measurement as the panel's calibration """
    result = state.calibration['measured']
    if not result:
        return jsonify({'error': 'nothing_measured'}), 409
    try:
        calibration.save(result)
    except OSError as error:
        eventlog.record('error', where='calibration', message=str(error), ip=eventlog.client_ip())
        return jsonify({'error': 'write_failed'}), 500
    state.calibration['measured'] = None
    eventlog.record('calibrated', ip=eventlog.client_ip(), photos_used=result['photos_used'],
                    dot_gain=result['dot_gain'])
    state.clear_rendered()
    start_preparing()
    return _no_store(jsonify(calibration.current()))

@app.route('/calibration/reset', methods=['POST'])
def reset_calibration():
    """ Go back to the default panel colours """
    calibration.reset()
    eventlog.record('calibration_reset', ip=eventlog.client_ip())
    state.clear_rendered()
    start_preparing()
    return _no_store(jsonify(calibration.current()))

@app.route('/download', methods=['GET'])
def process_and_download():
    """
    The panel image, as C-array source text: "XX,XX,..." terminated by "};".

    The device sends its battery voltage in the batteryCap request header, in
    millivolts, and reads the X-Photo-Url response header for the NFC tag.
    """
    reported_mv = 0
    try:
        reported_mv = float(request.headers.get('batteryCap', '0'))
        if reported_mv > 0:
            state.battery.update({'voltage': reported_mv, 'updated': time.time()})
    except (TypeError, ValueError):
        reported_mv = 0

    if state.calibration['pending']:
        # One wake-up shows the calibration card instead of a photo, to be
        # photographed for /calibration/measure; the prepared next photo is
        # left for the wake-up after
        state.calibration['pending'] = False
        card = imaging.convert_to_c_code_in_memory(imaging.Image.fromarray(imaging.calibration_card()))
        eventlog.record('checkin', ip=eventlog.client_ip(), album='(calibration card)',
                        battery_mv=int(reported_mv) if reported_mv else None,
                        battery_pct=battery.percentage(reported_mv) if reported_mv else None,
                        uptime_ms=_int_header('X-Uptime-Ms'), wake=request.headers.get('X-Wake'),
                        dither='calibration')
        if reported_mv:
            notify.check_battery(battery.percentage(reported_mv), reported_mv)
        return send_file(card, mimetype='text/plain', as_attachment=True,
                         download_name='calibration.c')

    if not sources.configured():
        message = "Immich URL, album or photo sources not configured"
        eventlog.record('error', where='download', message=message, ip=eventlog.client_ip())
        return jsonify({"error": message}), 500

    # Named in the error events below, so a photo that cannot be decoded can be
    # found in Immich instead of only being reported as a BytesIO object.
    asset_id = None

    try:
        # Timed per phase and reported in the check-in event: the frame stays
        # awake, radio on, for the whole of this, so it is worth watching.
        clock = time.perf_counter()
        timing = {}

        def lap(name):
            nonlocal clock
            now = time.perf_counter()
            timing[name] = int((now - clock) * 1000)
            clock = now

        # Use the photo already chosen for this wake-up when there is one, so the
        # frame gets exactly what the settings page was showing as "next".
        dither_used = next_dither()
        with _choose_lock:
            if not state.next_photo['asset'] or state.next_photo['signature'] != sources.signature():
                sources.choose_next()
            choice = dict(state.next_photo)
            # Handed over, so it is no longer "next"
            state.clear_next_photo()
        selected = choice['asset']
        albumid = choice['album_id']
        rendered = choice['rendered']

        asset_id = selected['id']
        sources.mark_shown(selected, choice['source_key'])
        lap('select_ms')

        # Prepared on a thread after the previous hand-over; good to send
        # unless the picture settings have changed since it was rendered.
        if rendered and rendered['asset_id'] == asset_id \
                and rendered['settings'] == render_settings():
            c_code = io.BytesIO(rendered['c_code'])
            fallback = rendered.get('preview_fallback')
            timing['prerendered'] = True
        else:
            c_code, render_timing, fallback = render_asset(selected, dither_used)
            timing.update(render_timing)
            timing['prerendered'] = False

        state.last_photo.update({'asset_id': asset_id, 'shown_at': datetime.now().astimezone(),
                                 'taken_at': immich.taken_at_text(selected),
                                 'original_path': selected.get('originalPath'),
                                 'source': choice['source']})

        response = send_file(c_code, mimetype='text/plain', as_attachment=True,
                             download_name=f"image_{asset_id}.c")
        # Deep link the firmware writes to the ST25DV NFC tag (Arduino/nfc_writer.cpp).
        # A photo from the sources belongs to no one album.
        response.headers['X-Photo-Url'] = (
            f"https://my.immich.app/albums/{albumid}/photos/{asset_id}" if albumid
            else f"https://my.immich.app/photos/{asset_id}")

        # MAC and signal strength are only here if the firmware sends them: HTTP
        # carries no MAC and the container cannot read the LAN's ARP table.
        eventlog.record('checkin', ip=eventlog.client_ip(), asset_id=asset_id,
                        album=choice['album'], source=choice['source'],
                        battery_mv=int(reported_mv) if reported_mv else None,
                        battery_pct=battery.percentage(reported_mv) if reported_mv else None,
                        mac=request.headers.get('X-Device-Mac'),
                        rssi=request.headers.get('X-Device-Rssi'),
                        agent=request.headers.get('User-Agent'),
                        # Sent by firmware from October 2026 on: milliseconds
                        # awake before this request, and what woke the frame
                        uptime_ms=_int_header('X-Uptime-Ms'),
                        wake=request.headers.get('X-Wake'),
                        timing=timing,
                        # Why the photo came from Immich's preview, if it did
                        preview_fallback=fallback,
                        dither=dither_used)

        if reported_mv:
            # Sent on a thread: the frame gives up after 50 seconds and must not
            # wait on Telegram or LINE
            notify.check_battery(battery.percentage(reported_mv), reported_mv)

        # Choose and render the following photo now, while the frame sleeps
        start_preparing()

        return response

    except immich.ImmichError as error:
        eventlog.record('error', where='download', message=error.message,
                        asset_id=asset_id, ip=eventlog.client_ip())
        return jsonify({"error": error.message}), error.status
    except Exception as error:
        eventlog.record('error', where='download', message=str(error),
                        asset_id=asset_id, ip=eventlog.client_ip())
        return jsonify({"error": str(error)}), 500

@app.route('/sleep', methods=['GET'])
def get_sleep_duration():
    """
    How long the frame should sleep, in milliseconds. Derived from local time, so
    the time zone (the settings page's, or TZ) has to be right or the quiet
    hours land at the wrong time of day.
    """
    now = datetime.now()
    next_wakeup = next_wakeup_time(now)
    sleep_ms = int((next_wakeup - now).total_seconds() * 1000)

    # Deliberately not logged: /sleep runs on every wake-up and its answer is
    # implied by the check-in, so it only crowded out the entries that matter.
    return jsonify({
        "current_time": now.strftime("%Y-%m-%d %H:%M:%S"),
        "next_wakeup": next_wakeup.strftime("%Y-%m-%d %H:%M:%S"),
        "sleep_duration": sleep_ms,
    })

def next_wakeup_time(now):
    """
    When the frame wakes next if it asks now: the next whole wake-up interval
    from midnight, or the end of the sleep window when that falls inside it,
    and never under ten minutes away. Also shown on the settings page.
    """
    settings_now = config.immich()
    interval = int(settings_now['wakeup_interval'])

    def next_interval(base_time, intervals=1):
        total_minutes = base_time.hour * 60 + base_time.minute
        upcoming = interval * ((total_minutes // interval) + intervals)
        upcoming = upcoming % (24 * 60)  # wrap around midnight

        candidate = base_time.replace(hour=upcoming // 60, minute=upcoming % 60,
                                      second=0, microsecond=0)
        if candidate < base_time:
            candidate = candidate + timedelta(days=1)
        return candidate

    next_wakeup = next_interval(now)

    sleep_start = now.replace(hour=settings_now['sleep_start_hour'],
                              minute=settings_now['sleep_start_minute'],
                              second=0, microsecond=0)
    sleep_end = now.replace(hour=settings_now['sleep_end_hour'],
                            minute=settings_now['sleep_end_minute'],
                            second=0, microsecond=0)

    # The window crosses midnight when the end is before the start
    if sleep_end < sleep_start:
        if now >= sleep_start:
            sleep_end = sleep_end + timedelta(days=1)
        elif now < sleep_end:
            sleep_start = sleep_start - timedelta(days=1)

    if sleep_start <= next_wakeup < sleep_end:
        next_wakeup = sleep_end

    sleep_ms = int((next_wakeup - now).total_seconds() * 1000)

    # Waking again in under ten minutes is not worth the radio; skip a slot
    if sleep_ms < 600000:
        next_wakeup = next_interval(now, intervals=2)
        if sleep_start <= next_wakeup < sleep_end:
            next_wakeup = sleep_end
    return next_wakeup

# -------------------------------------------------------------------- start-up

def sync_time_with_ntp():
    """
    The time according to NTP.

    Note this only *reports* the time: nothing sets the system clock from it, so
    a wrong clock in the container stays wrong. The time zone is what matters in practice.
    """
    try:
        client = ntplib.NTPClient()
        response = client.request('pool.ntp.org', timeout=5)
        return datetime.fromtimestamp(response.tx_time)
    except Exception as error:
        print(f"NTP sync failed: {error}")
        return datetime.now()

def run_daily_ntp_sync():
    """ Report the NTP time once a day, a little after 04:00 """
    while True:
        try:
            now = datetime.now()
            next_sync = now.replace(hour=4, minute=11, second=0, microsecond=0)
            if now >= next_sync:
                next_sync = next_sync + timedelta(days=1)

            time.sleep((next_sync - now).total_seconds())

            synced = sync_time_with_ntp()
            print(f"Daily NTP sync completed at {synced.strftime('%Y-%m-%d %H:%M:%S')}")
        except Exception as error:
            print(f"Error in daily NTP sync: {error}")
            time.sleep(3600)

def _port_free(port):
    """ Whether nothing listens on port yet; SO_REUSEADDR as the server itself uses, so a closing connection does not count """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(('0.0.0.0', port))
            return True
        except OSError:
            return False

# Where main() leaves the port it listens on, for docker-compose.yml's healthcheck
PORT_FILE = '/tmp/epf-port'

def listening_port():
    """
    EPF_PORT, or with "auto" (the image's default) 5000: the port Docker maps on
    a bridge network. With host networking something may already listen there
    (a Synology's DSM does), and then the first free port from 15001 is taken.
    The frame finds the server either way (epf/discovery.py); the log says
    where the settings page is.
    """
    setting = os.getenv('EPF_PORT', 'auto').strip().lower()
    if setting not in ('', 'auto'):
        return int(setting)
    for port in [5000] + list(range(15001, 15021)):
        if _port_free(port):
            if port != 5000:
                print(f"Port 5000 is in use, so the server listens on {port}: the settings page is "
                      f"http://<this host>:{port}/. Set EPF_PORT to choose the port.", flush=True)
            return port
    return 5000

def main():
    observer = config.start_watcher(config.apply)

    try:
        config.apply(config.read_file())
        print(f"EPF server {__version__}", flush=True)
        if immich.key_missing():
            print(immich.key_missing_hint(), flush=True)
        eventlog.record('startup', version=__version__)
        start_preparing()

        threading.Thread(target=run_daily_ntp_sync, daemon=True).start()

        port = listening_port()
        # For the compose healthcheck, which cannot tell which port "auto" took
        try:
            with open(PORT_FILE, 'w') as handle:
                handle.write(str(port))
        except OSError:
            pass
        discovery.start(port)
        app.run(host='0.0.0.0', port=port, use_reloader=False)
    except KeyboardInterrupt:
        observer.stop()
    observer.join()

if __name__ == '__main__':
    main()
