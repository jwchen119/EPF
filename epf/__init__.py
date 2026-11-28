"""
Server-side pieces of the e-paper photo frame.

  config    the defaults, the live settings, the config.yaml watcher, the time zone
  state     in-memory runtime state shared between requests
  eventlog  the rolling record of check-ins and changes
  tracking  which photos have already been shown, overall and per source
  immich    talking to Immich (version, features, searches, albums, people, memories),
            and choosing the next photo from the one album on older Immich
  sources   the photo sources (Immich 3.2 or later) and choosing which photo comes next
  imaging   crop, enhance, dither and pack for the panel
  dither    the dithering algorithms, compiled with Numba
  calibration  the panel's measured colours, from photos of the calibration card
  battery   voltage to percentage
  discovery announcing the server on the local network (mDNS), for frames to find

app.py holds the Flask app and the HTTP routes.
"""

# The server's release, shown on the settings page and recorded at start-up:
# the one way to tell which image a container runs. Bump it with every image
# pushed, as FW_VERSION in Arduino/config.h is bumped with every firmware.
__version__ = '1.5.0'
