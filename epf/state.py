"""
Runtime state shared between requests.

All of it is deliberately in memory only: the next wake-up replaces it, so there
is nothing worth writing to disk. Every value lives in a dict that is updated in
place, so importing modules see changes without re-importing.
"""

# The device's last reported battery, from the batteryCap header on /download.
# Treated as stale after an hour, since the frame is asleep in between.
battery = {
    'voltage': 0,
    'updated': 0,       # time.time() of the reading
}

# What the frame is showing right now
last_photo = {
    'asset_id': None,
    'shown_at': None,    # when the server handed it over
    'taken_at': None,    # the photo's own EXIF date, for display
    'original_path': None,  # tells a RAW file by its suffix, for the preview
    'source': None,      # the photo source it came from, as sources.describe() names it
}

# What it will be handed on its next wake-up, chosen in advance so the settings
# page can show what is coming and offer to swap it for another.
next_photo = {
    'asset': None,
    'album': None,
    'album_id': None,
    'chosen_at': None,
    # The asset already fetched, processed and packed for the panel, prepared
    # on a thread after the previous hand-over so /download can answer at once:
    # {'asset_id', 'c_code' (bytes), 'settings' (the picture settings it was
    # rendered with), 'timing'}. None until prepared, and dropped whenever the
    # choice or the picture settings change.
    'rendered': None,
    # Photo sources (Immich 3.2 or later): the source it came from, as
    # sources.describe() names it, and the key of that source's history
    'source': None,
    'source_key': None,
    # What it was chosen under (sources.signature()): when that changes, it is
    # chosen again
    'signature': None,
    # Photos swapped away on the settings page since the frame last took one,
    # oldest first: passed over while there is another to choose. Not marked
    # as shown, so they come round again.
    'passed': [],
}
# How many swapped-away photos are remembered at most
PASSED_KEPT = 500

# Thumbnails the settings page may ask for, by asset id, mapped to when they
# were handed out. The page has no login, so the proxy serves only photos the
# server itself picked as samples, never whatever id a request names.
issued_thumbnails = {}

# Decoded originals of the photo on the frame and the next one, kept smaller,
# so the settings page's preview can redraw them with new settings quickly:
# {asset_id: PIL image}
preview_sources = {}

# Colour calibration: whether the next /download serves the calibration card
# instead of a photo (POST /calibration/card, once), and the last measurement
# from /calibration/measure, waiting for /calibration/apply
calibration = {
    'pending': False,
    'measured': None,
}

# When the last low-battery warning went out. In memory, so a restart lets one
# more through rather than needing another file on disk.
notify = {
    'last_sent': 0,
}

def clear_next_photo():
    """ Called once the asset has been handed over: it is no longer "next" """
    next_photo.update({'asset': None, 'album': None, 'album_id': None, 'chosen_at': None,
                       'rendered': None, 'source': None, 'source_key': None, 'signature': None,
                       'passed': []})

def pass_over():
    """ The swap button: the photo chosen as next is passed over from now on """
    asset = next_photo['asset']
    if asset and asset['id'] not in next_photo['passed']:
        next_photo['passed'] = (next_photo['passed'] + [asset['id']])[-PASSED_KEPT:]

def clear_rendered():
    """ The prepared image no longer matches the settings; keep the choice, drop the pixels """
    next_photo['rendered'] = None
