"""
Which photos have already been shown.

Album mode (an Immich older than 3.2): tracking.txt holds the album name on the
first line and one asset id per line after it, so changing albums resets the
history on its own.

Photo sources (epf/sources.py): history.json keeps one list of shown ids per
source, under a key that changes when the source's conditions do, and the ids
of the photos shown most recently by any source, so a photo two sources share
does not come round twice in a row.
"""
import json
import os
import threading

from . import config, eventlog

tracking_file = os.path.join(config.photodir, 'tracking.txt')
history_file = os.path.join(config.photodir, 'history.json')
# Photos shown lately by any source, avoided by the others: about two weeks
# at one photo an hour
RECENT_KEPT = 300
_history_lock = threading.Lock()

if not os.path.exists(tracking_file):
    open(tracking_file, 'w').close()

def _album():
    return config.immich()['album']

def shown_ids():
    """ The asset ids already shown from the current album """
    album = _album()
    try:
        if not os.path.exists(tracking_file):
            open(tracking_file, 'w').close()

        os.chmod(tracking_file, 0o666)

        with open(tracking_file, 'r+') as handle:
            lines = handle.readlines()

            # Empty, or a different album: start over
            if not lines or lines[0].strip() != album:
                handle.seek(0)
                handle.truncate()
                handle.write(f"{album}\n")
                return set()

            return set(line.strip() for line in lines[1:] if line.strip())
    except Exception as error:
        print(f"Error reading tracking file: {error}")
        return set()

def mark_shown(asset_id):
    """ Record that an asset has been sent to the frame """
    album = _album()
    try:
        if not os.path.exists(tracking_file):
            open(tracking_file, 'w').close()

        os.chmod(tracking_file, 0o666)

        with open(tracking_file, 'r+') as handle:
            lines = handle.readlines()

            if not lines or lines[0].strip() != album:
                handle.seek(0)
                handle.truncate()
                handle.write(f"{album}\n")
            else:
                handle.seek(0, 2)

            handle.write(f"{asset_id}\n")
    except PermissionError:
        print(f"Permission denied when writing to {tracking_file}")
    except IOError as error:
        print(f"IO Error when writing to tracking file: {error}")
    except Exception as error:
        print(f"Unexpected error writing to tracking file: {error}")

def reset(reason=None):
    """ Forget the history, so the album starts again """
    eventlog.record('tracking_reset', reason=reason)
    try:
        open(tracking_file, 'w').close()
    except Exception as error:
        print(f"Error resetting tracking file: {error}")

# ------------------------------------------------------------ photo sources

def _read_history():
    try:
        with open(history_file, encoding='utf-8') as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        data = {}
    if not isinstance(data.get('sources'), dict):
        data['sources'] = {}
    if not isinstance(data.get('recent'), list):
        data['recent'] = []
    return data

def _write_history(data):
    # Written whole and then moved into place, so a crash mid-write cannot
    # leave half a file that would read as no history at all
    try:
        temporary = history_file + '.tmp'
        with open(temporary, 'w', encoding='utf-8') as handle:
            json.dump(data, handle)
        os.replace(temporary, history_file)
    except OSError as error:
        print(f"Error writing {history_file}: {error}")

def source_shown(key):
    """ The ids a source has shown since its history last started """
    with _history_lock:
        return set(_read_history()['sources'].get(key, []))

def recent():
    """ The ids shown most recently by any source """
    with _history_lock:
        return set(_read_history()['recent'])

def mark_source_shown(key, asset_id, *copies):
    """
    Record that a source's photo has been sent to the frame, together with
    what its copies are known by (immich.photo_keys: the duplicate group)
    """
    ids = [asset_id, *copies]
    with _history_lock:
        data = _read_history()
        shown = data['sources'].setdefault(key, [])
        shown.extend(item for item in ids if item not in shown)
        data['recent'] = ([item for item in data['recent'] if item not in ids] + ids)[-RECENT_KEPT:]
        _write_history(data)

def reset_source(key, reason=None, source=None):
    """ Start a source's history over: it has shown everything, or something newer arrived """
    eventlog.record('tracking_reset', reason=reason, source=source)
    with _history_lock:
        data = _read_history()
        data['sources'].pop(key, None)
        _write_history(data)

def keep_sources(keys):
    """ Forget the histories of sources that are gone or whose conditions changed """
    with _history_lock:
        data = _read_history()
        kept = {key: ids for key, ids in data['sources'].items() if key in keys}
        if len(kept) != len(data['sources']):
            data['sources'] = kept
            _write_history(data)
