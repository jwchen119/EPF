# EPF - E-paper Photo Frame

[English](README.md) | [繁體中文](README.zh-TW.md)

A battery-powered photo frame built around a Waveshare 7.3" Spectra 6 (E6) colour e-paper panel and an ESP32-C6. Photos come from [Immich](https://immich.app): albums, people, this day in earlier years, places, a date range or Immich's own memories, alone or combined. A small Flask server (normally run in Docker on a NAS) picks the next photo, crops, enhances and dithers it to the panel's six colours, and hands the ESP32 a stream of bytes it can push straight into the display. The ESP32 does no image processing, so it is awake for well under a minute per photo and spends the rest of its time in deep sleep.

Two parts live in this repository and talk over HTTP:

| Part | Where | What it does |
| --- | --- | --- |
| Server | `app.py`, `epf/`, `templates/`, `static/` | Flask app in Docker. Talks to Immich, processes photos, serves the settings page, logs check-ins, sends low-battery notifications. |
| Firmware | `Arduino/` | ESP32-C6 sketch. WiFi captive portal, image download, panel driver, optional NFC tag writing, deep sleep. |
| Enclosure | `CAD/` | STEP files for the frame parts. |

## How it works

1. The ESP32 wakes up (timer, or a press on the button) and connects to WiFi.
2. It calls `GET /download` on the server, sending its battery voltage in a request header.
3. The server picks a photo from the configured photo sources (on an Immich older than 3.2, from the configured album), scales and rotates it to 800x480, applies saturation and contrast, dithers it to the six panel colours and packs two 4-bit pixels per byte.
4. The firmware streams the response directly into the panel over SPI, without holding the full image in RAM.
5. If an ST25DV NFC tag is fitted, the firmware writes the photo's Immich link (from the `X-Photo-Url` response header) to the tag, so tapping the frame with a phone opens the original photo.
6. It calls `GET /sleep` to learn when to wake up next, which respects the configured quiet hours, switches WiFi off and refreshes the display, waiting for the panel in light sleep, then goes back to deep sleep.

## Features

- **Immich as the photo source.** Nothing has to be copied or converted by hand, and HEIC and RAW originals are handled on the server. On Immich 3.2 or later the frame picks from *photo sources*: albums, people (any of them, or all together in one photo), this day in earlier years, places, a date range, or the memories Immich shows that day (picked by Immich, birthdays included on 3.3 or later). Several sources can take turns by weight or be pooled, and some things are left out of every source: chosen people, chosen albums, archived photos unless asked for, and optionally screenshots. Each source keeps its own record of what it has shown. On an older Immich the frame picks from one album by name, as before; the mode follows the Immich version by itself, and sources set up earlier come back after an upgrade.
- **Server-side processing.** Scaling, rotation, fit or fill, saturation, contrast and Floyd-Steinberg dithering all run on the server, the dithering compiled with Numba. Besides the classic dithering there is a colour-corrected variant that keeps skin from turning yellow on this panel.
- **Low power.** The ESP32 only wakes to fetch and show a photo, and the server chooses and renders the following photo right after handing one over, so a timer wake-up has the radio on for about 5 seconds: 1.9 to connect, 0.4 for the server and the NFC tag, 2.4 to stream the image. The panel then refreshes for about 30 seconds with WiFi off while the ESP32 waits in light sleep, woken by the panel when it is done; on the developer's frame, at 18 wake-ups a day, that about halved the daily battery drain as read from the battery voltage. The panel is put to sleep before hibernating; the original author measured around 16 uA in deep sleep.
- **Settings page.** Six sections: an overview of the frame, the photo sources, the picture (rotation, fit or fill, dithering and enhancement, with a live preview of the current and the next photo as the frame will show them, side by side with the saved settings if wanted), power and notifications, the Immich connection and the API key's permissions, and the system log. Changes are saved together from a bar that appears once something has changed. Names of people are never shown, only their faces. Available in English, Traditional Chinese, Simplified Chinese and Japanese.
- **Panel calibration.** The frame can show a colour card; photograph it with a phone, mark its corners on the settings page, and the panel's actual colours are measured and used by the colour-corrected dithering.
- **Status and history.** The page shows whether Immich is reachable and which version it runs, whether the album still exists, when the frame last checked in and its battery level, plus a system log of check-ins, settings changes and errors.
- **Low-battery notifications** over Telegram or LINE Messaging API, linked from the settings page. A service only counts as linked once a test message has actually been delivered.
- **Captive portal.** Hold the button at boot and the ESP32 opens a WiFi access point with a setup page for up to five saved networks and the server URL. Adapted from the [TRMNL firmware](https://github.com/usetrmnl/firmware/tree/main/lib/wificaptive).
- **HTTPS.** The firmware can talk to a server behind HTTPS (certificate validation is skipped).
- **NFC tag (optional).** With an ST25DV tag the frame advertises a link to the photo currently on display.
- **One button.** Short press while asleep: wake up and fetch a new photo. Hold for about 3 seconds while booting: enter the captive portal.

## Hardware

- [DFRobot FireBeetle 2 ESP32-C6](https://www.dfrobot.com/product-2771.html)
- [Waveshare 7.3" E Ink Spectra 6 (E6) e-paper module with HAT](https://www.waveshare.com/7.3inch-e-paper-hat-e.htm), 800x480
- Li-Po battery with a PH2.0 connector (the FireBeetle charges it over USB)
- A momentary push button for wake-up and setup
- Optional: ST25DV16 NFC tag breakout (I2C)
- A picture frame deep enough for the panel; STEP files for the internal parts are in `CAD/`

### Wiring

| Function | ESP32-C6 GPIO | Notes |
| --- | --- | --- |
| E-paper BUSY | 18 | input, internal pull-up |
| E-paper RST | 14 | |
| E-paper DC | 8 | |
| E-paper CS | 1 | |
| E-paper SCLK | 23 | SPI clock |
| E-paper DIN | 22 | SPI MOSI |
| E-paper VCC / GND | 3V3 / GND | |
| Button | 2 | to GND, internal pull-up; wake-up and setup |
| Battery sense | 0 (ADC) | through a 1:2 divider |
| NFC SDA | 19 | I2C, optional |
| NFC SCL | 20 | I2C, optional |
| NFC VCC | 4 | the GPIO powers the tag directly and is held low during sleep |

## Server

### Run with Docker Compose (recommended)

```bash
git clone https://github.com/jwchen119/EPF.git
cd EPF
cp .env.example .env        # then put your Immich API key in it
docker compose up -d
```

The settings page is then at `http://<host>:15001/`. The compose file bind-mounts `./config` and `./photos` so the settings, the shown-photo history, the event log and the notification credentials survive `docker compose pull` and a container rebuild. It also sets `TZ`, which matters: quiet hours and the wake-up schedule are evaluated in local time. A zone chosen on the settings page (Power & Alerts → Time Zone) takes its place without recreating the container.

The container runs on the host's network (`network_mode: host`) so that the server can announce itself on the LAN over mDNS, as `_epf._tcp`: the mechanism ESPHome devices use to be found by Home Assistant. Frame firmware that supports it finds the server without its address being typed in; with older firmware, or when the announcement cannot reach the frame (a guest network, client isolation, another subnet), enter the server URL in the captive portal as before. Host networking is Linux only. On Docker Desktop for Windows or macOS, replace `network_mode: host` and the `EPF_PORT` environment entry with `ports: ["15001:5000"]` and enter the URL by hand.

Everything else is configured from the settings page; there is no config file to edit by hand.

### Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `IMMICH_API_KEY` | required | Immich web UI, Account Settings, API Keys; see below for the permissions it needs. Read once at start-up. |
| `EPF_PORT` | `15001` with Compose, otherwise `auto` | Port the server listens on: the settings page, and the port in the frame's server URL. `auto` takes 5000, or the first free port from 15001 when 5000 is taken, as by the DSM web interface on a Synology with host networking; the log names the port. |
| `EPF_DISCOVERY` | `on` | `off` stops the server announcing itself on the LAN. |
| `EPF_ADVERTISE_ADDRESS` | the address of the default route | Address to announce instead, on a host with several networks. |
| `TZ` | `Asia/Taipei` with Compose, otherwise `Etc/UTC` | Local timezone, used until one is chosen on the settings page (Power & Alerts → Time Zone). Left at UTC with none chosen, the quiet hours shift by the UTC offset. |
| `IMMICH_PHOTO_DEST` | `/photos` | Where `tracking.txt`, `history.json` and `events.jsonl` are kept. No photos are written to disk. |

### The Immich API key

A key with read permissions only is enough, and safer than one with full access (`all`), which could delete photos or create public share links. When creating the key in Immich, tick:

| Permission | Used for |
| --- | --- |
| `album.read` | listing the albums |
| `asset.read` | searching for photos |
| `asset.view` | the thumbnails on the settings page |
| `asset.download` | downloading the original to process |
| `asset.statistics` | counting the photos of each source (Immich 3.2 or later) |
| `person.read` | people sources and their faces (Immich 3.2 or later) |
| `memory.read` | memories sources (Immich 3.2 or later) |

The first four are all an Immich older than 3.2 needs. The settings page lists what the key in use may do and names anything missing; people sources pause without `person.read` and memories sources without `memory.read`; the others carry on. Photos in Immich's locked folder are never shown: an API key cannot read them.

### Run without Compose

```bash
docker run --name epf \
    --network host \
    -e EPF_PORT=15001 \
    -e IMMICH_API_KEY='<your-immich-api-key>' \
    -e TZ=Asia/Taipei \
    -v "$(pwd)/config:/config" \
    -v "$(pwd)/photos:/photos" \
    -d jwchen119/epf
```

On Docker Desktop, use `-p 15001:5000` instead of `--network host -e EPF_PORT=15001`; the frame then needs the server URL entered by hand.

The prebuilt image is on [Docker Hub](https://hub.docker.com/r/jwchen119/epf). To build it yourself, run `docker build -t jwchen119/epf .` in the repository root, or uncomment `build: .` in `docker-compose.yml`.

### What is stored where

| Path in the container | Contents |
| --- | --- |
| `/config/config.yaml` | Settings saved from the web page. Created with defaults on first start and watched for external edits. |
| `/config/calibration.json` | The panel colours measured from photos of the calibration card, once applied. |
| `/config/credentials.json` | Telegram and LINE tokens, written only after a successful test message. |
| `/photos/tracking.txt` | Which photos of the album have already been shown (Immich older than 3.2). |
| `/photos/history.json` | Which photos each photo source has already shown, and the most recent ones overall. |
| `/photos/events.jsonl` | The system log shown on the settings page. |

### HTTP endpoints

The two the firmware uses:

| Endpoint | Used by | Purpose |
| --- | --- | --- |
| `GET /download` | frame | The next photo as a hex byte stream, prepared in advance so the frame is not kept awake while the album is listed and the image processed. Request header `batteryCap` carries the battery voltage in millivolts; response header `X-Photo-Url` carries the photo's Immich link for the NFC tag. |
| `GET /sleep` | frame | `{current_time, next_wakeup, sleep_duration}`; `sleep_duration` is in milliseconds and already accounts for the quiet hours. |

The rest serve the settings page: `/setting` (GET renders, POST saves), `/status`, `/log`, `/log/clear`, `/next` (GET shows, POST re-chooses), `/preview/original`, `/preview/next`, `/preview/render`, `/immich/info`, `/immich/albums`, `/immich/people`, `/immich/people/<id>/thumbnail`, `/immich/places`, `/sources/preview`, `/sources/counts`, `/sources/thumbnail/<id>`, `/calibration` (GET status, POST `/calibration/card`, `/measure`, `/apply`, `/reset`), and `/notify/bind`, `/notify/unbind`, `/notify/channels`, `/notify/test`. The settings page has no authentication, so keep the port on your LAN or behind a reverse proxy that adds some.

### Notes for developers

- The dithering is in `epf/dither.py`, compiled by Numba the first time it runs (about a second) and cached in `epf/__pycache__`. It replaced a prebuilt Cython module that only loaded on Linux with Python 3.9; the classic method's output is byte-identical to it.
- The server-side module layout, the image pipeline and the exact HTTP contract are documented in `CLAUDE.md`.
- `tests/test_render.py` checks that the image sent to the frame has not changed, and which file formats are decoded; `tests/test_sources.py` checks the photo sources against a fake Immich that evaluates search filters itself. Both run inside the image: `docker run --rm -v "$PWD/tests:/app/tests" jwchen119/epf python -m unittest discover -s tests -v`.
- Three palettes must agree: the pure-RGB palette in `epf/dither.py`, the measured panel colours in `epf/imaging.py`, and the `EPD_7IN3E_*` colour codes in `Arduino/epd7in3e.h`.

## Firmware

### Install from your browser (easiest)

The web installer at **https://jwchen119.github.io/EPF/** writes a released firmware to the frame from Chrome or Edge, with nothing to install. It offers two install types per version: *Update* writes only the application and keeps the Wi-Fi and server settings, and *Full install* writes everything and erases the settings, for a brand-new board. A frame on firmware 1.2.0 or later identifies itself to the installer over the USB port (Improv Serial), so the installer shows its current version and updates it directly; older firmware is asked about "Erase device" first, and the box must stay unticked to keep the settings. Firmware 1.3.0 and later also takes its Wi-Fi network over the same connection: the installer asks for it after a full install, and its "Connect to Wi-Fi" / "Change Wi-Fi" entry changes it later, so the setup portal is not needed. A network the frame cannot connect to is reported as failed and not saved. Wake the frame first, since its USB port only exists while it is awake: a short press keeps it awake for about 40 seconds, and while the installer is talking to it the frame stays awake until the installer has been idle for two minutes (five minutes at most); holding the button for 3 seconds at boot opens the setup screen and keeps it awake for 5 minutes.

The page is the `docs/` folder of this repository, served by GitHub Pages. To publish a new release, build the firmware and run `python docs/firmware/add_version.py <version> --notes-en ... --notes-zh ...`, which copies the images into `docs/firmware/v<version>/`, writes the manifests and updates the version list.

### Build with PlatformIO

Open the `Arduino` folder in VS Code with the PlatformIO or pioarduino extension, or from a shell:

```bash
cd Arduino
pio run                 # build
pio run -t upload       # flash over USB
pio device monitor      # serial output at 115200 baud
```

`platformio.ini` pulls in the ESP32-C6 board support (the pioarduino fork of the Espressif platform, since the upstream one does not support the C6 yet), the `min_spiffs` partition table and all libraries: ArduinoJson 7, AsyncTCP and ESPAsyncWebServer (ESP32Async forks), NTPClient, STM32duino ST25DV and QRCode.

`pio run -t upload` writes only the bootloader, partition table and application, so the Wi-Fi and server settings stored in NVS survive an update. The build also produces `firmware.factory.bin`, a single image for tools that flash from address 0 such as [web.esphome.io](https://web.esphome.io/); flashing it erases the whole flash including those settings, and the frame comes up in setup mode afterwards. The frame's USB port only exists while it is awake, so press the button (or hold it for the setup screen) right before uploading.

### Build with the Arduino IDE

1. Install the ESP32 board package (3.x) and select **DFRobot FireBeetle 2 ESP32-C6**.
2. Copy the `Arduino` folder somewhere and rename it to `epd7in3e`, so it matches `epd7in3e.ino`.
3. Install from the Library Manager: ArduinoJson (7.x), Async TCP and ESP Async WebServer (the ESP32Async versions), STM32duino ST25DV, QRCode (Richard Moore).
4. Choose a partition scheme with at least 1.9 MB of app space (for example "Minimal SPIFFS"), then upload.

The NFC library is required to compile even if no tag is fitted; at runtime the firmware simply skips NFC writes when it cannot find one.

The Library Manager lists several libraries under the async web server names; take the ones by ESP32Async. With the original me-no-dev library, abandoned since, or a copy of it, compiling stops at `no matching function for call to 'AsyncWebServerRequest::beginResponse(int, const char [10], const uint8_t [...], const int&)'`.

### First-time setup

1. Power the frame and hold the button for about 3 seconds while it boots. The serial monitor prints `long press`, the panel shows a setup screen with the network name, the address and two QR codes, and the ESP32 starts an access point named `ESP32_ePAPER`. A frame with no saved network shows the same screen on its own.
2. Connect to it (scan the first QR code, or pick the network by hand); the setup page opens automatically. If it does not, scan the second code or browse to `http://4.3.2.1`. The access point closes after 5 minutes.
3. Pick your WiFi network and enter its password. The server URL can be left empty: the frame then finds a server announcing itself on the network (see the Docker section above). Enter it by hand, for example `http://192.168.1.10:15001`, when the server runs on Docker Desktop or the frame cannot find it; an empty field later keeps the saved URL. Up to five networks are remembered and tried in turn.
4. Save. The frame connects, fetches the first photo and goes to sleep. If it cannot connect (a mistyped password, say), the page says so and stays open for another try, and the 5 minutes start again.

To change the settings later, hold the button during a reboot the same way. Saved networks are listed on the page and can be selected without retyping their password.

### Day-to-day behaviour

- Wakes on the schedule the server returns, or immediately on a short button press.
- Below 3.05 V the frame clears the screen and sleeps for 24 hours to protect the battery.
- A server error (HTTP 500) is retried up to five times, ten seconds apart within the same wake-up. If the photo arrives but no schedule does, the frame sleeps for an hour.
- When the saved server cannot be reached at all, for instance because it got a new address after a router restart, the frame looks for a server on the network (about three seconds) and switches to it once it has delivered a photo.
- When a wake-up ends without a new photo (no Wi-Fi, server unreachable, download rejected), the frame keeps the current photo and quietly tries again after 15, 30 and then 60 minutes. If the fourth attempt also fails it draws an error screen explaining what went wrong, with the server address, network, battery level and when it will try next, and from then on checks every 6 hours to spare the battery. A button press always retries at once, restarts the schedule from 15 minutes, and shows the error screen if that attempt fails too. The first successful photo clears the count.
- Right after first setup the server answers with an error until an album, or on Immich 3.2 or later a photo source, is configured on the settings page. Once it is, either wait for the next retry or press the button to fetch the first photo immediately.
- When the battery is empty the panel shows a charging reminder instead of going blank.
- If the panel does not respond within 60 seconds the firmware gives up on the refresh instead of hanging.
- With an NFC tag fitted, the tag reads "Updating..." while a new photo is being fetched and then carries the link to the photo on display. The tag is powered off during deep sleep.

### Editing the captive portal page

`WifiCaptivePage.h` is the portal's HTML, gzip-compressed into a C array. The source is `Arduino/AP_webpage_src/index.html`. After editing it, run:

```bash
python Arduino/AP_webpage_src/compress_html.py
```

`decompress_html.py` does the reverse if you need to recover the HTML from the header.

## Credits

- `WifiCaptive*` is adapted from the [TRMNL firmware](https://github.com/usetrmnl/firmware/tree/main/lib/wificaptive).
- `epd7in3e.*` and `epdif.*` are based on the Waveshare driver for the 7.3" E6 panel.

## License

MIT. See `LICENSE`.
