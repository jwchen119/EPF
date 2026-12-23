/*
 * Part of the e-paper photo frame settings page.
 * Behaviour: sections, saving, language, theme, header status, the overview,
 * the live preview, notifications, calibration and the log.
 * Loaded after i18n.js, which defines TRANSLATIONS, and before sources.js,
 * which owns the photo sources and the shared settings around them.
 */

/*
 * The server's defaults and the live settings, both as one flat object (the
 * names are unique across the config sections), handed over by the page.
 */
const DEFAULT_SETTINGS = window.EPF_DEFAULTS || {};
const SAVED_SETTINGS = window.EPF_SETTINGS || {};
const SETTING_KEYS = Object.keys(SAVED_SETTINGS);
// Kept by sources.js rather than read from form fields
const SOURCE_KEYS = ['sources', 'exclude_people', 'exclude_albums'];

const FALLBACK_LANG = 'en';
const LANG_STORAGE_KEY = 'epf_lang';
const THEME_STORAGE_KEY = 'epf_theme';
const THEME_MODES = ['auto', 'light', 'dark'];
const SECTIONS = ['overview', 'sources', 'picture', 'power', 'connection', 'log'];
let currentLang = FALLBACK_LANG;
let themeMode = 'auto';

// localStorage throws in some privacy modes, so every access is guarded
function readStoredLang() {
    try {
        return localStorage.getItem(LANG_STORAGE_KEY);
    } catch (e) {
        return null;
    }
}

function storeLang(lang) {
    try {
        localStorage.setItem(LANG_STORAGE_KEY, lang);
    } catch (e) {
        /* preference simply will not persist */
    }
}

// Stored choice wins; otherwise fall back to the browser's preferred languages.
// A bare 'zh' tag is treated as Simplified, matching CLDR.
function detectLanguage() {
    const stored = readStoredLang();
    if (stored && TRANSLATIONS[stored]) {
        return stored;
    }

    const preferred = navigator.languages || [navigator.language || ''];
    for (const raw of preferred) {
        const tag = raw.toLowerCase();
        if (tag.startsWith('ja')) {
            return 'ja';
        }
        if (tag.startsWith('zh')) {
            return /hant|tw|hk|mo/.test(tag) ? 'zh-Hant' : 'zh-Hans';
        }
        if (tag.startsWith('en')) {
            return 'en';
        }
    }
    return FALLBACK_LANG;
}

function t(key) {
    const dict = TRANSLATIONS[currentLang] || {};
    if (key in dict) {
        return dict[key];
    }
    return TRANSLATIONS[FALLBACK_LANG][key] || key;
}

// t() with {name} placeholders filled in
function tf(key, values) {
    return Object.keys(values || {}).reduce(
        (text, name) => text.split('{' + name + '}').join(values[name]), t(key));
}

function applyTranslations() {
    document.documentElement.lang = currentLang;
    document.title = t('page.title');

    document.querySelectorAll('[data-i18n]').forEach(el => {
        el.textContent = t(el.dataset.i18n);
    });
    document.querySelectorAll('[data-i18n-value]').forEach(el => {
        el.value = t(el.dataset.i18nValue);
    });
    document.querySelectorAll('[data-i18n-aria-label]').forEach(el => {
        el.setAttribute('aria-label', t(el.dataset.i18nAriaLabel));
    });
    document.querySelectorAll('[data-i18n-title]').forEach(el => {
        el.setAttribute('title', t(el.dataset.i18nTitle));
    });

    // Generated text, redone by hand instead of left in the old language
    renderStatus();
    renderLog();
    renderChannels();
    renderCalibration();
    renderHints();
    renderDay();
    renderImmichInfo();
    renderPhotoFacts();
    updateSaveBar();
    if (typeof renderSources === 'function') {
        renderSources();
    }
    measureHeader();
}

function setLanguage(lang) {
    currentLang = TRANSLATIONS[lang] ? lang : FALLBACK_LANG;
    storeLang(currentLang);
    document.getElementById('langSelect').value = currentLang;
    applyTranslations();
}

/*
 * Theme: 'auto' follows the OS, 'light' and 'dark' override it. The mode
 * is resolved to an explicit data-theme here rather than in a media query,
 * so the dark palette exists in exactly one place in the stylesheet.
 */
function systemPrefersDark() {
    return !!(window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
}

function applyTheme() {
    const dark = themeMode === 'dark' || (themeMode === 'auto' && systemPrefersDark());
    document.documentElement.setAttribute('data-theme', dark ? 'dark' : 'light');

    const button = document.getElementById('themeToggle');
    button.dataset.mode = themeMode;
    // Keep the i18n keys current so a later language switch relabels it
    button.dataset.i18nAriaLabel = 'theme.' + themeMode;
    button.dataset.i18nTitle = 'theme.' + themeMode;
    button.setAttribute('aria-label', t('theme.' + themeMode));
    button.setAttribute('title', t('theme.' + themeMode));
}

function setTheme(mode) {
    themeMode = THEME_MODES.indexOf(mode) !== -1 ? mode : 'auto';
    try {
        if (themeMode === 'auto') {
            localStorage.removeItem(THEME_STORAGE_KEY);
        } else {
            localStorage.setItem(THEME_STORAGE_KEY, themeMode);
        }
    } catch (e) {
        /* preference simply will not persist */
    }
    applyTheme();
}

function cycleTheme() {
    setTheme(THEME_MODES[(THEME_MODES.indexOf(themeMode) + 1) % THEME_MODES.length]);
}

function readStoredTheme() {
    try {
        return localStorage.getItem(THEME_STORAGE_KEY);
    } catch (e) {
        return null;
    }
}

function showNotification(message) {
    const notification = document.getElementById('notification');
    notification.textContent = message;
    notification.style.display = 'block';

    setTimeout(() => {
        notification.classList.add('show');
    }, 10);

    clearTimeout(showNotification.timer);
    showNotification.timer = setTimeout(() => {
        notification.classList.remove('show');
        setTimeout(() => {
            notification.style.display = 'none';
        }, 300);
    }, 3000);
}

/*
 * Sections. One is shown at a time, picked by the address's #fragment, so the
 * back button and a bookmark both work.
 */
function currentSection() {
    const wanted = location.hash.slice(1);
    return SECTIONS.indexOf(wanted) !== -1 ? wanted : 'overview';
}

function showSection() {
    const shown = currentSection();
    document.querySelectorAll('[data-sec]').forEach(section => {
        section.hidden = section.dataset.sec !== shown;
    });
    document.querySelectorAll('[data-nav]').forEach(link => {
        if (link.dataset.nav === shown) {
            link.setAttribute('aria-current', 'page');
        } else {
            link.removeAttribute('aria-current');
        }
    });
    const tab = document.querySelector('.tab[aria-current="page"]');
    if (tab && tab.scrollIntoView) {
        tab.scrollIntoView({ block: 'nearest', inline: 'center' });
    }
    if (shown === 'picture') {
        schedulePreview(0);
    }
}

// The header is sticky and its height changes with the width (the tab strip
// wraps); the side menu and the preview stick just below it
function measureHeader() {
    const header = document.getElementById('appHeader');
    document.documentElement.style.setProperty('--header-height', header.offsetHeight + 'px');
}

/*
 * The settings as the page holds them now, in the flat shape the server takes.
 * Form fields carry most; the photo sources and the lists of people and albums
 * never to show come from sources.js.
 */
function readSettings() {
    const form = document.getElementById('settingsForm');
    const values = {};
    SETTING_KEYS.forEach(key => {
        if (SOURCE_KEYS.indexOf(key) !== -1) {
            return;
        }
        const field = form.elements[key];
        if (!field) {
            values[key] = SAVED_SETTINGS[key];
            return;
        }
        if (field.type === 'checkbox') {
            values[key] = field.checked;
            return;
        }
        const raw = field.value;
        values[key] = typeof SAVED_SETTINGS[key] === 'number' ? Number(raw) : raw;
    });
    if (typeof sourcesSettings === 'function') {
        Object.assign(values, sourcesSettings());
    } else {
        SOURCE_KEYS.forEach(key => { values[key] = SAVED_SETTINGS[key]; });
    }
    return values;
}

// The other way round: put a set of values into the page
function applySettings(values) {
    const form = document.getElementById('settingsForm');
    SETTING_KEYS.forEach(key => {
        if (SOURCE_KEYS.indexOf(key) !== -1 || !(key in values)) {
            return;
        }
        const field = form.elements[key];
        if (!field) {
            return;
        }
        if (field.type === 'checkbox') {
            field.checked = !!values[key];
        } else {
            field.value = String(values[key]);
        }
        if (field.type === 'range') {
            updateSliderValue(field);
        }
    });
    if (typeof setSourcesSettings === 'function') {
        setSourcesSettings(values);
    }
    updateModeControls();
    renderHints();
    renderDay();
    settingsChanged();
    schedulePreview();
}

/*
 * What is saved, to tell what has changed since. Taken once the page has its
 * values, and again on every save.
 */
let savedSnapshot = null;

function changedKeys() {
    if (!savedSnapshot) {
        return [];
    }
    const now = readSettings();
    return SETTING_KEYS.filter(key => JSON.stringify(now[key]) !== JSON.stringify(savedSnapshot[key]));
}

// Called whenever something that is saved may have changed
function settingsChanged() {
    updateSaveBar();
    renderBadges();
}

function updateSaveBar() {
    const changed = changedKeys().length;
    document.getElementById('saveBar').hidden = changed === 0;
    document.body.classList.toggle('has-savebar', changed > 0);
    document.getElementById('saveText').textContent = tf('save.pending', { n: changed });
}

// The stand-in album becomes the saved sources once the page knows it (see sources.js)
function rebaseSaved(values) {
    if (savedSnapshot) {
        Object.assign(savedSnapshot, JSON.parse(JSON.stringify(values)));
    }
    settingsChanged();
}

function saveSettings() {
    const values = readSettings();
    const button = document.getElementById('saveButton');
    button.disabled = true;
    fetch('setting', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(values),
        cache: 'no-store',
    })
        .then(response => response.json().then(payload => ({ ok: response.ok, payload })))
        .then(({ ok, payload }) => {
            if (!ok) {
                throw new Error(payload.error || '');
            }
            savedSnapshot = JSON.parse(JSON.stringify(values));
            settingsChanged();
            showNotification(t('notify.saved'));
            // A new album, source or look changes what comes next
            loadNext();
            fetchStatus();
            loadLog();
            schedulePreview();
        })
        .catch(error => showNotification(t('notify.saveFailed') + (error.message ? ': ' + error.message : '')))
        .then(() => { button.disabled = false; });
}

function discardChanges() {
    applySettings(savedSnapshot);
    showNotification(t('notify.discarded'));
}

/*
 * A confirmation inside the page: the browser's own confirm() blocks every
 * script on the page while it is open.
 */
let confirmAction = null;

function askConfirm(titleKey, bodyKey, okKey, action) {
    document.getElementById('confirmTitle').textContent = t(titleKey);
    document.getElementById('confirmBody').textContent = t(bodyKey);
    document.getElementById('confirmOk').textContent = t(okKey);
    confirmAction = action;
    document.getElementById('confirmModal').style.display = 'flex';
}

function closeConfirm() {
    document.getElementById('confirmModal').style.display = 'none';
    confirmAction = null;
}

function confirmAccepted() {
    const action = confirmAction;
    closeConfirm();
    if (action) {
        action();
    }
}

function showResetConfirmation() {
    askConfirm('modal.title', 'modal.body', 'btn.reset', () => {
        // Everything back to the server's defaults, still unsaved: the save
        // bar offers to save or to discard it
        const values = Object.assign({}, readSettings(), DEFAULT_SETTINGS,
            { sources: [], exclude_people: [], exclude_albums: [] });
        applySettings(values);
        showNotification(t('notify.reset'));
    });
}

function askClearLog() {
    askConfirm('modal.clearTitle', 'modal.clearBody', 'log.clear', clearLog);
}

// data-format on the slider picks how its value reads: a percentage, a
// signed whole number, or one decimal
function formatSliderValue(slider, value) {
    if (slider.dataset.format === 'percent') {
        return Math.round(value * 100) + '%';
    }
    if (slider.dataset.format === 'signed') {
        return (value > 0 ? '+' : '') + value.toFixed(0);
    }
    return value.toFixed(1);
}

/*
 * Show only the controls the chosen dithering method uses: each lists them in
 * data-modes. Hidden inputs are still read, so their values are kept.
 */
function updateModeControls() {
    const mode = radioValue('dither_mode');
    document.querySelectorAll('[data-modes]').forEach(el => {
        el.hidden = el.dataset.modes.split(' ').indexOf(mode) === -1;
    });
}

function updateSliderValue(slider) {
    const value = parseFloat(slider.value);
    const output = slider.nextElementSibling;
    output.textContent = formatSliderValue(slider, value);

    // Paint the filled portion of the track up to the thumb
    const min = parseFloat(slider.min);
    const max = parseFloat(slider.max);
    const pct = max > min ? ((value - min) / (max - min)) * 100 : 0;
    slider.style.setProperty('--fill', pct + '%');
}

function radioValue(name) {
    const field = document.getElementById('settingsForm').elements[name];
    return field ? field.value : '';
}

// The explanations under choices, which follow what is chosen
function renderHints() {
    const mode = radioValue('display_mode');
    document.getElementById('displayModeHint').textContent = t(mode === 'fit' ? 'hint.fit' : 'hint.fill');
    document.getElementById('ditherHint').textContent =
        t(radioValue('dither_mode') === 'classic_cc' ? 'hint.ditherCc' : 'hint.ditherClassic');
    document.getElementById('orderHint').textContent =
        t(radioValue('image_order') === 'newest' ? 'hint.orderNewest' : 'hint.orderRandom');
}

/*
 * Header status. /status reports codes rather than sentences so the text
 * can be produced in whichever language is active; the last payload is
 * kept so a language switch can re-render it without refetching.
 */
const STATUS_LABELS = {
    connected: 'status.connected',
    album_missing: 'status.albumMissing',
    no_sources: 'status.noSources',
    unauthorized: 'status.unauthorized',
    no_key: 'status.noKey',
    unreachable: 'status.unreachable',
    not_configured: 'status.notConfigured',
    server_error: 'status.serverError',
};
let lastStatus = null;

function relativeTime(minutes) {
    if (minutes < 1) {
        return t('status.justNow');
    }
    if (minutes < 60) {
        return t('status.minutesAgo').replace('{n}', minutes);
    }
    if (minutes < 60 * 24) {
        return t('status.hoursAgo').replace('{n}', Math.floor(minutes / 60));
    }
    return t('status.daysAgo').replace('{n}', Math.floor(minutes / 1440));
}

function updateBatteryChip(percentage) {
    const chip = document.getElementById('batteryChip');
    const fill = document.getElementById('batteryFill');
    const label = document.getElementById('batteryPercent');

    // null means the device has never reported in, which is not 0%
    if (percentage === null || percentage === undefined) {
        chip.dataset.state = 'unknown';
        fill.setAttribute('width', '0');
        label.textContent = '—';
        chip.setAttribute('title', t('battery.unknown'));
        return;
    }

    const clamped = Math.max(0, Math.min(100, percentage));
    chip.dataset.state = clamped >= 50 ? 'good' : clamped >= 20 ? 'low' : 'critical';
    // 15.5 is the usable width inside the battery outline
    fill.setAttribute('width', (clamped / 100 * 15.5).toFixed(2));
    label.textContent = clamped.toFixed(1) + '%';
    chip.removeAttribute('title');
}

function renderStatus() {
    const immich = document.getElementById('immichStatus');
    const frame = document.getElementById('frameStatus');
    const immichDetail = document.getElementById('immichDetail');
    const frameDetail = document.getElementById('frameDetail');

    if (lastStatus === null || lastStatus === 'failed') {
        const pending = lastStatus === null;
        immich.dataset.state = frame.dataset.state = pending ? 'pending' : 'error';
        immichDetail.textContent = frameDetail.textContent =
            t(pending ? 'status.checking' : 'status.statusFailed');
        updateBatteryChip(null);
        renderFrameFacts();
        return;
    }

    const health = lastStatus.immich;
    immich.dataset.state = health.state;
    const parts = [t(STATUS_LABELS[health.code] || 'status.serverError')];
    if (health.version) {
        parts.push('v' + health.version);
    }
    if (health.mode) {
        parts.push(t(health.mode === 'sources' ? 'mode.sourcesShort' : 'mode.albumShort'));
    }
    immichDetail.textContent = parts.join(' · ');

    // The frame is asleep most of the time, so "ok" means it checked in
    // within a couple of its own wake-up intervals
    frame.dataset.state = lastStatus.frame.state === 'unknown' ? 'pending' : lastStatus.frame.state;
    frameDetail.textContent = lastStatus.frame.minutes_ago === null
        ? t('status.never')
        : relativeTime(lastStatus.frame.minutes_ago);

    updateBatteryChip(lastStatus.battery.percentage);
    renderFrameFacts();
    renderBadges();
}

// The overview's facts about the frame
function renderFrameFacts() {
    const status = lastStatus && lastStatus !== 'failed' ? lastStatus : null;
    const battery = status ? status.battery : null;
    document.getElementById('factBattery').textContent =
        battery && battery.percentage !== null ? battery.percentage.toFixed(0) + '%' : '—';
    document.getElementById('factBatteryNote').textContent =
        battery && battery.voltage ? (battery.voltage / 1000).toFixed(2) + ' V' : t('battery.unknown');

    const frame = status ? status.frame : null;
    document.getElementById('factSeen').textContent =
        frame && frame.minutes_ago !== null ? relativeTime(frame.minutes_ago) : '—';
    document.getElementById('factSeenNote').textContent = frame && frame.last_seen ? frame.last_seen : t('status.never');
    document.getElementById('factNext').textContent = frame && frame.next_wakeup
        ? (frame.next_wakeup_tomorrow ? t('fact.tomorrow') + ' ' : '') + frame.next_wakeup : '—';
    document.getElementById('factNextNote').textContent =
        tf('fact.every', { interval: t('interval.' + (savedSnapshot || SAVED_SETTINGS).wakeup_interval) });

    const saved = savedSnapshot || SAVED_SETTINGS;
    const pad = n => String(n).padStart(2, '0');
    document.getElementById('factSleep').textContent =
        pad(saved.sleep_start_hour) + ':' + pad(saved.sleep_start_minute) + '–'
        + pad(saved.sleep_end_hour) + ':' + pad(saved.sleep_end_minute);
}

function fetchStatus() {
    fetch('status', { cache: 'no-store' })
        .then(response => response.ok ? response.json() : Promise.reject(new Error(response.status)))
        .then(payload => { lastStatus = payload; })
        .catch(() => { lastStatus = 'failed'; })
        .then(renderStatus);
}

/*
 * Immich: its version, the mode it puts the page in, and the API key's
 * permissions. sources.js gets the same answer to set up the photo sources.
 */
let immichInfo = null;

const PERMISSION_USES = {
    'album.read': 'perm.albumRead',
    'asset.read': 'perm.assetRead',
    'asset.view': 'perm.assetView',
    'asset.download': 'perm.assetDownload',
    'asset.statistics': 'perm.assetStatistics',
    'person.read': 'perm.personRead',
    'memory.read': 'perm.memoryRead',
};

function loadImmichInfo(refresh) {
    fetch('immich/info' + (refresh ? '?refresh=1' : ''), { cache: 'no-store' })
        .then(response => response.ok ? response.json() : Promise.reject(new Error(response.status)))
        .then(payload => {
            immichInfo = payload;
            renderImmichInfo();
            if (typeof onImmichInfo === 'function') {
                onImmichInfo(payload);
            }
        })
        .catch(() => {
            immichInfo = 'failed';
            renderImmichInfo();
        });
}

function keyState() {
    if (!immichInfo || immichInfo === 'failed' || !immichInfo.permissions.known) {
        return 'unknown';
    }
    if (immichInfo.permissions.all) {
        return 'all';
    }
    return immichInfo.permissions.missing.length ? 'missing' : 'ok';
}

function renderImmichInfo() {
    const facts = document.getElementById('immichFacts');
    facts.textContent = '';
    const info = immichInfo && immichInfo !== 'failed' ? immichInfo : null;
    const rows = info ? [
        ['info.reachable', t(info.reachable ? 'info.yes' : 'info.no')],
        ['info.version', info.version ? 'v' + info.version : t('info.unknown')],
        ['info.mode', t(info.mode === 'sources' ? 'mode.sources' : 'mode.album')],
        ['info.faces', t(info.faces ? 'info.on' : 'info.facesOff')],
        ['info.smart', t(info.smart ? 'info.on' : 'info.off')],
    ] : [['info.reachable', t(immichInfo === 'failed' ? 'status.statusFailed' : 'status.checking')]];
    rows.forEach(([key, value]) => {
        const term = document.createElement('dt');
        term.textContent = t(key);
        const detail = document.createElement('dd');
        detail.textContent = value;
        facts.append(term, detail);
    });

    const state = keyState();
    const banner = document.getElementById('keyState');
    banner.dataset.tone = { ok: 'ok', all: 'warn', missing: 'bad', unknown: '' }[state];
    banner.innerHTML = state === 'ok'
        ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 12.5 9.5 18 20 6.5"/></svg>'
        : '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M12 3 2.5 20h19z"/><path d="M12 10v4.5M12 17.2v.3"/></svg>';
    const text = document.createElement('span');
    text.textContent = state === 'missing'
        ? tf('key.missing', { names: info.permissions.missing.join(', ') })
        : t('key.' + state);
    banner.appendChild(text);

    const list = document.getElementById('permList');
    list.textContent = '';
    if (info) {
        info.permissions.needed.forEach(name => {
            const granted = state === 'all' || state === 'ok'
                || (state === 'missing' && info.permissions.missing.indexOf(name) === -1);
            const row = document.createElement('li');
            const mark = document.createElement('span');
            mark.className = 'mark';
            mark.dataset.ok = state === 'unknown' ? '' : String(granted);
            mark.textContent = state === 'unknown' ? '·' : granted ? '✓' : '✗';
            const code = document.createElement('code');
            code.textContent = name;
            const why = document.createElement('span');
            why.className = 'why';
            why.textContent = t(PERMISSION_USES[name] || name);
            row.append(mark, code, why);
            list.appendChild(row);
        });
    }
    renderBadges();
}

// The small marks beside the section names
function renderBadges() {
    const set = (id, text, state) => {
        const badge = document.getElementById('badge-' + id);
        if (!badge) {
            return;
        }
        badge.textContent = text || '';
        if (state) {
            badge.dataset.state = state;
        } else {
            delete badge.dataset.state;
        }
    };
    const info = immichInfo && immichInfo !== 'failed' ? immichInfo : null;
    if (info && info.mode === 'album') {
        set('sources', t('mode.albumShort'));
    } else if (typeof activeSourceCount === 'function') {
        const active = activeSourceCount();
        set('sources', active === null ? '' : tf('badge.sources', { n: active }));
    }
    const status = lastStatus && lastStatus !== 'failed' ? lastStatus : null;
    set('power', status && status.battery.percentage !== null ? status.battery.percentage.toFixed(0) + '%' : '');
    const state = keyState();
    const connection = document.getElementById('badge-connection');
    if (connection) {
        connection.textContent = '';
        if (state !== 'unknown') {
            const dot = document.createElement('span');
            dot.className = 'dot';
            dot.style.backgroundColor = { ok: 'var(--moss)', all: 'var(--sun)', missing: 'var(--clay)' }[state];
            connection.appendChild(dot);
        }
    }
    const errors = Array.isArray(logEntries) ? logEntries.filter(entry => entry.event === 'error'
        && Date.now() - Date.parse(entry.ts) < 24 * 3600 * 1000).length : 0;
    set('log', errors ? tf('badge.errors', { n: errors }) : '', errors ? 'error' : null);
}

/*
 * The overview's photos: the one on the frame and the next one. "Photo" shows
 * Immich's thumbnails; "On the frame" asks the server for the dithered picture.
 */
let nextInfo = null;
let nextRound = 0;
const overviewUrls = { current: null, next: null };
// A dithered picture being rendered, and whether it was asked for again meanwhile
const overviewBusy = { current: false, next: false };
const overviewAgain = { current: false, next: false };

function currentPhotoFacts() {
    const facts = document.getElementById('currentFacts');
    let source = null;
    try {
        source = JSON.parse(facts.dataset.source || 'null');
    } catch (e) {
        source = null;
    }
    return { taken: facts.dataset.taken, sent: facts.dataset.sent, source: source };
}

function renderPhotoFacts() {
    const current = currentPhotoFacts();
    fillFrom(document.getElementById('currentFrom'), current.source);
    document.getElementById('currentFacts').textContent = [current.taken,
        current.sent ? t('photo.sentAt') + ' ' + current.sent : ''].filter(Boolean).join(' · ');
    fillFrom(document.getElementById('nextFrom'), nextInfo ? nextInfo.source : null);
    document.getElementById('nextTaken').textContent = nextInfo ? nextInfo.taken_at || '' : '';
}

// "From <source>", with the source's colour, or nothing in album mode
function fillFrom(element, source) {
    element.textContent = '';
    if (!source || typeof sourceLabel !== 'function') {
        return;
    }
    const swatch = document.createElement('i');
    const index = typeof sourceColour === 'function' ? sourceColour(source.id) : 0;
    swatch.className = 'c' + (index + 1);
    swatch.style.backgroundColor = 'var(--sc)';
    const label = document.createElement('span');
    label.textContent = tf('photo.from', { source: sourceLabel(source) });
    label.title = label.textContent;
    element.append(swatch, label);
}

function overviewView() {
    return radioValue('ov_view') || 'photo';
}

function showOverviewPhoto(which) {
    const image = document.getElementById(which === 'current' ? 'photoPreview' : 'nextPreview');
    const empty = document.getElementById(which === 'current' ? 'currentEmpty' : 'nextEmpty');
    const exists = which === 'current' ? !!currentPhotoFacts().sent || !document.getElementById('photoPreview').hidden
        : !!(nextInfo && nextInfo.asset_id);
    if (!exists) {
        image.hidden = true;
        empty.hidden = false;
        return;
    }
    empty.hidden = true;
    image.hidden = false;
    if (overviewView() === 'photo') {
        image.src = (which === 'current' ? 'preview/original' : 'preview/next') + '?t=' + Date.now();
        return;
    }
    // One render at a time: each takes seconds, and only the last one asked
    // for matters. Asked again meanwhile, it renders once more when done.
    if (overviewBusy[which]) {
        overviewAgain[which] = true;
        return;
    }
    overviewBusy[which] = true;
    fetch('preview/render', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ which: which, view: 'panel', settings: {} }),
        cache: 'no-store',
    })
        .then(response => response.ok ? response.blob() : Promise.reject(new Error(response.status)))
        .then(blob => {
            if (overviewUrls[which]) {
                URL.revokeObjectURL(overviewUrls[which]);
            }
            overviewUrls[which] = URL.createObjectURL(blob);
            image.src = overviewUrls[which];
        })
        .catch(() => showNotification(t('preview.failed')))
        .finally(() => {
            overviewBusy[which] = false;
            if (overviewAgain[which]) {
                overviewAgain[which] = false;
                showOverviewPhoto(which);
            }
        });
}

function renderNext(info) {
    nextInfo = info && info.asset_id ? info : null;
    const link = document.getElementById('nextLink');
    if (nextInfo) {
        link.href = nextInfo.link;
    } else {
        link.removeAttribute('href');
    }
    renderPhotoFacts();
    showOverviewPhoto('next');
}

function loadNext(method) {
    // Only the answer to the latest request is shown
    const round = ++nextRound;
    return fetch('next', { method: method || 'GET', cache: 'no-store' })
        .then(response => response.ok ? response.json() : Promise.reject(new Error(response.status)))
        .then(info => {
            if (round !== nextRound) {
                return;
            }
            renderNext(info);
            if (currentSection() === 'picture') {
                schedulePreview(0);
            }
        })
        .catch(() => {
            if (round === nextRound) {
                renderNext(null);
            }
        });
}

// One swap at a time: clicks while one is on its way would only queue up
function swapNextPhoto() {
    const button = document.getElementById('nextSwap');
    if (button.disabled) {
        return;
    }
    button.disabled = true;
    loadNext('POST').finally(() => { button.disabled = false; });
}

/*
 * The live preview on the Picture section: the frame's photo now and its next
 * one, worked out by the server with the settings as they stand on the page,
 * saved or not. Redrawn a moment after a change rather than on every step of
 * a slider: a new colour correction takes seconds to prepare.
 */
const PREVIEW_KEYS = ['rotation', 'display_mode', 'dither_mode', 'enhanced', 'contrast', 'strength',
    'cc_strength', 'cc_chroma', 'cc_warmth', 'cc_tint'];
const previewUrls = [null, null];
let previewTimer = null;
let previewRound = 0;

function previewSettings(values) {
    const picked = {};
    PREVIEW_KEYS.forEach(key => { picked[key] = values[key]; });
    return picked;
}

function schedulePreview(delay) {
    if (currentSection() !== 'picture' || !savedSnapshot) {
        return;
    }
    clearTimeout(previewTimer);
    previewTimer = setTimeout(renderPreview, delay === undefined ? 450 : delay);
}

function renderPreview() {
    const round = ++previewRound;
    const view = radioValue('pv_view') || 'panel';
    const compare = document.getElementById('pvCompare').checked;
    const which = radioValue('pv_which') || 'current';
    document.getElementById('pvWhichGroup').hidden = !compare;

    const now = previewSettings(readSettings());
    const saved = previewSettings(savedSnapshot);
    const changed = JSON.stringify(now) !== JSON.stringify(saved);
    const name = photo => t(photo === 'current' ? 'card.nowShowing' : 'card.nextUp');
    const cells = compare
        ? [[name(which) + ' · ' + t('preview.saved'), which, saved],
            [name(which) + ' · ' + t('preview.adjusted'), which, now]]
        : [[name('current') + (changed ? ' · ' + t('preview.adjusted') : ''), 'current', now],
            [name('next') + (changed ? ' · ' + t('preview.adjusted') : ''), 'next', now]];

    cells.forEach(([label, photo, settings], index) => {
        document.getElementById('pvLabel' + index).textContent = label;
        const frame = document.getElementById('pvFrame' + index);
        frame.classList.toggle('dots', view === 'panel');
        frame.classList.toggle('tall', Number(settings.rotation) % 180 !== 0);
        const stateText = document.getElementById('pvState' + index);
        stateText.textContent = t('preview.working');
        stateText.hidden = false;
        const image = document.getElementById('pvImage' + index);

        fetch('preview/render', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ which: photo, view: view, settings: settings }),
            cache: 'no-store',
        })
            .then(response => {
                if (response.ok) {
                    return response.blob();
                }
                throw new Error(response.status === 404 ? 'none' : 'failed');
            })
            .then(blob => {
                if (round !== previewRound) {
                    return;
                }
                if (previewUrls[index]) {
                    URL.revokeObjectURL(previewUrls[index]);
                }
                previewUrls[index] = URL.createObjectURL(blob);
                image.src = previewUrls[index];
                stateText.hidden = true;
            })
            .catch(error => {
                if (round !== previewRound) {
                    return;
                }
                image.removeAttribute('src');
                stateText.textContent = error.message === 'none'
                    ? t(photo === 'current' ? 'photo.noneYet' : 'photo.noneNext')
                    : t('preview.failed');
            });
    });
}

/*
 * A day of the frame, as the strip on Power & Alerts draws it: the sleep
 * window, and the hours it wakes in. Wake-ups fall on whole intervals from
 * midnight, as /sleep counts them, plus one when the sleep window ends.
 */
function renderDay() {
    const values = readSettings();
    const start = values.sleep_start_hour * 60 + values.sleep_start_minute;
    const end = values.sleep_end_hour * 60 + values.sleep_end_minute;
    const asleep = minute => start === end ? false
        : start < end ? minute >= start && minute < end : minute >= start || minute < end;
    const interval = Math.max(1, values.wakeup_interval);
    const wakes = new Set();
    let count = 0;
    for (let minute = 0; minute < 1440; minute += interval) {
        if (!asleep(minute)) {
            wakes.add(Math.floor(minute / 60));
            count += 1;
        }
    }
    if (start !== end && (end % interval !== 0 || asleep(end))) {
        wakes.add(Math.floor(end / 60) % 24);
        count += 1;
    }

    const strip = document.getElementById('dayStrip');
    strip.textContent = '';
    for (let hour = 0; hour < 24; hour++) {
        const cell = document.createElement('i');
        cell.className = (asleep(hour * 60 + 30) ? 'sleep' : '') + (wakes.has(hour) ? ' wake' : '');
        cell.title = String(hour).padStart(2, '0') + ':00';
        strip.appendChild(cell);
    }
    strip.setAttribute('aria-label', t('day.label'));
    document.getElementById('daySummary').textContent = tf('day.summary', { n: count });
    // The hours above are the chosen zone's
    renderTimezone();
}

/*
 * The time zone the sleep window and wake-ups are counted in. The empty
 * choice follows the container's TZ, named in its label; the hint gives the
 * time there now, and a button offers the zone this browser is in.
 */
function renderTimezone() {
    const select = document.getElementById('timezone');
    const containerZone = select.dataset.containerZone || 'UTC';
    document.getElementById('timezoneContainer').textContent = tf('tz.container', { zone: containerZone });

    const zone = select.value || containerZone;
    let now = '';
    try {
        now = new Intl.DateTimeFormat(currentLang, {
            timeZone: zone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
        }).format(new Date());
    } catch (error) {
        // A TZ the browser does not know, such as a POSIX rule
    }
    document.getElementById('timezoneHint').textContent =
        now ? tf('hint.timezoneNow', { time: now }) : t('hint.timezone');

    let device = '';
    try {
        device = Intl.DateTimeFormat().resolvedOptions().timeZone || '';
    } catch (error) {
        // No zone to offer
    }
    const button = document.getElementById('timezoneDevice');
    const offered = device && device !== zone
        && Array.prototype.some.call(select.options, option => option.value === device);
    button.hidden = !offered;
    if (offered) {
        button.dataset.zone = device;
        button.textContent = tf('tz.useDevice', { zone: device.replace(/_/g, ' ') });
    }
}

function useDeviceTimezone() {
    const select = document.getElementById('timezone');
    select.value = document.getElementById('timezoneDevice').dataset.zone;
    // As if chosen by hand: the save bar and the hints follow
    select.dispatchEvent(new Event('change', { bubbles: true }));
}

/*
 * Linking a notification service.
 *
 * The credentials are never sent to the page - it is only told which channels are
 * linked - and a channel only counts as linked once a test message has arrived,
 * so "linked" means "known to work".
 */
const CHANNEL_LABELS = { telegram: 'Telegram', line: 'LINE' };
let channelFields = {};
let channelState = {};
let bindingChannel = null;

function renderChannels() {
    Object.keys(CHANNEL_LABELS).forEach(channel => {
        const tile = document.getElementById('tile-' + channel);
        if (!tile) {
            return;
        }
        const info = channelState[channel] || {};
        tile.dataset.bound = info.bound ? 'true' : 'false';
        const state = tile.querySelector('.channel-state');
        state.dataset.i18n = info.bound ? 'bind.bound' : 'bind.unbound';
        state.textContent = t(state.dataset.i18n);

        // Warnings cannot go to a service that is not linked
        const use = document.getElementById('use_' + channel);
        if (use) {
            use.disabled = !info.bound;
        }
    });

    // Warnings have nowhere to go until something is linked
    const none = document.getElementById('notifyNoChannel');
    if (none) {
        none.hidden = !document.getElementById('enabled').checked
            || Object.values(channelState).some(info => info.bound);
    }
}

function loadChannels() {
    fetch('notify/channels', { cache: 'no-store' })
        .then(response => response.json())
        .then(payload => {
            channelFields = payload.fields || {};
            channelState = payload.channels || {};
            renderChannels();
        })
        .catch(() => { /* the tiles simply stay as they are */ });
}

function openBinding(channel) {
    bindingChannel = channel;
    const bound = (channelState[channel] || {}).bound;

    document.getElementById('bindTitle').textContent = CHANNEL_LABELS[channel] || channel;
    document.getElementById('bindHelp').textContent = t('bind.help.' + channel);
    document.getElementById('bindError').hidden = true;
    document.getElementById('bindForget').hidden = !bound;
    document.getElementById('bindSave').textContent =
        t(bound ? 'btn.bindAgain' : 'btn.bindSave');

    // Always blank: the stored values are never sent to the browser
    const holder = document.getElementById('bindFields');
    holder.textContent = '';
    (channelFields[channel] || []).forEach(field => {
        const group = document.createElement('div');
        group.className = 'form-group';

        const label = document.createElement('label');
        label.setAttribute('for', 'bind-' + field);
        label.textContent = t('bind.field.' + field);

        const input = document.createElement('input');
        input.type = 'text';
        input.id = 'bind-' + field;
        input.autocomplete = 'off';
        input.spellcheck = false;

        group.append(label, input);
        holder.appendChild(group);
    });

    document.getElementById('bindModal').style.display = 'flex';
}

function closeBinding() {
    document.getElementById('bindModal').style.display = 'none';
    bindingChannel = null;
}

function submitBinding() {
    const channel = bindingChannel;
    const body = new FormData();
    body.append('channel', channel);
    (channelFields[channel] || []).forEach(field => {
        body.append(field, document.getElementById('bind-' + field).value.trim());
    });

    const error = document.getElementById('bindError');
    const save = document.getElementById('bindSave');
    error.hidden = true;
    save.disabled = true;
    save.textContent = t('bind.testing');

    fetch('notify/bind', { method: 'POST', body: body, cache: 'no-store' })
        .then(response => response.json().then(payload => ({ ok: response.ok, payload })))
        .then(({ ok, payload }) => {
            save.disabled = false;
            if (!ok) {
                save.textContent = t('btn.bindSave');
                error.textContent = t('bind.failed.' + payload.error) !== 'bind.failed.' + payload.error
                    ? t('bind.failed.' + payload.error)
                    : (payload.detail || payload.error);
                error.hidden = false;
                loadLog();
                return;
            }
            channelState = payload.channels || channelState;
            renderChannels();
            closeBinding();
            showNotification(t('bind.succeeded'));
            loadLog();
        })
        .catch(() => {
            save.disabled = false;
            save.textContent = t('btn.bindSave');
            error.textContent = t('bind.failed.unreachable');
            error.hidden = false;
        });
}

function unbindChannel() {
    const body = new FormData();
    body.append('channel', bindingChannel);
    fetch('notify/unbind', { method: 'POST', body: body, cache: 'no-store' })
        .then(response => response.json())
        .then(payload => {
            channelState = payload.channels || channelState;
            renderChannels();
            closeBinding();
            loadLog();
        })
        .catch(() => closeBinding());
}

function testNotification() {
    fetch('notify/test', { method: 'POST', cache: 'no-store' })
        .then(response => response.json().then(payload => ({ ok: response.ok, payload })))
        .then(({ ok, payload }) => {
            showNotification(ok ? t('notify.testSent')
                : t('notify.testFailed') + ' ' + JSON.stringify(payload.detail || payload.error));
            loadLog();
        })
        .catch(() => showNotification(t('notify.testFailed')));
}

/*
 * System log. Rows are built with createElement rather than innerHTML,
 * because album names, IP addresses and error text all come from outside.
 * The overview shows the newest few of the same entries.
 */
const LOG_EVENTS = {
    checkin: 'event.checkin',
    settings_saved: 'event.settingsSaved',
    photo_swapped: 'event.photoSwapped',
    log_cleared: 'event.logCleared',
    notify_bound: 'event.notifyBound',
    notify_unbound: 'event.notifyUnbound',
    notified: 'event.notified',
    config_reloaded: 'event.configReloaded',
    tracking_reset: 'event.trackingReset',
    error: 'event.error',
    startup: 'event.startup',
    calibrated: 'event.calibrated',
    calibration_reset: 'event.calibrationReset',
};
const RECENT_SHOWN = 4;
let logEntries = null;

function logDetail(entry) {
    const parts = [];
    const from = entry.source && typeof sourceLabel === 'function' ? sourceLabel(entry.source) : null;
    if (entry.event === 'checkin') {
        if (typeof entry.battery_pct === 'number') {
            parts.push(entry.battery_pct.toFixed(1) + '%');
        }
        if (entry.battery_mv) {
            parts.push(entry.battery_mv + ' mV');
        }
        if (from) {
            parts.push(tf('photo.from', { source: from }));
        } else if (entry.album) {
            parts.push(entry.album);
        }
        if (entry.ip) {
            parts.push(entry.ip);
        }
        if (entry.mac) {
            parts.push(entry.mac);
        }
        if (entry.rssi) {
            parts.push(entry.rssi + ' dBm');
        }
        if (typeof entry.uptime_ms === 'number') {
            // How long the frame had been awake when it asked
            parts.push('awake ' + (entry.uptime_ms / 1000).toFixed(1) + ' s before request'
                + (entry.wake ? ' (' + entry.wake + ' wake)' : ''));
        }
        if (entry.timing) {
            // How long the frame waited for the server, by phase
            const timing = entry.timing;
            const total = ['select_ms', 'fetch_ms', 'decode_ms', 'process_ms', 'pack_ms']
                .reduce((sum, key) => sum + (timing[key] || 0), 0);
            parts.push('server ' + (total / 1000).toFixed(1) + ' s'
                + (timing.prerendered
                    ? ' (prepared in advance)'
                    : ' (fetch ' + ((timing.fetch_ms || 0) / 1000).toFixed(1)
                        + ', decode ' + ((timing.decode_ms || 0) / 1000).toFixed(1)
                        + ', process ' + ((timing.process_ms || 0) / 1000).toFixed(1) + ')'));
        }
        if (entry.dither) {
            // Which algorithm made the image now on the panel; older entries
            // may name a method since removed, shown as recorded
            const method = t('dither.' + entry.dither);
            parts.push(t('label.ditherMode').replace(/[:：]\s*$/, '') + ': '
                + (method === 'dither.' + entry.dither ? entry.dither : method));
        }
        if (entry.preview_fallback) {
            // The photo was shown, but from Immich's preview; the reason says why
            parts.push(t('log.previewFallback') + ': ' + entry.preview_fallback);
        }
    } else if (entry.event === 'settings_saved') {
        if (entry.changes) {
            parts.push(Object.keys(entry.changes)
                .map(key => key + ': ' + entry.changes[key][0] + ' → ' + entry.changes[key][1])
                .join(', '));
        }
        if (entry.ip) {
            parts.push(entry.ip);
        }
    } else if (entry.event === 'photo_swapped' && from) {
        parts.push(tf('photo.from', { source: from }));
    } else if (entry.event === 'calibrated') {
        parts.push(t('calib.photos').replace('{n}', entry.photos_used));
        parts.push(t('calib.dotGain') + ' ' + entry.dot_gain);
        if (entry.ip) {
            parts.push(entry.ip);
        }
    } else if (entry.event === 'startup' && entry.version) {
        // Which release started, to tell an update apart from a restart
        parts.push('v' + entry.version);
    } else if (entry.event === 'tracking_reset' && entry.reason) {
        const reason = t('reset.' + entry.reason);
        parts.push(reason === 'reset.' + entry.reason ? entry.reason : reason);
        if (from) {
            parts.push(from);
        }
    } else if (entry.event === 'error' && entry.message) {
        parts.push(entry.message);
        if (entry.asset_id) {
            // Enough of the id to find the photo in Immich
            parts.push(entry.asset_id.slice(0, 8));
        }
    }
    return parts.join(' · ');
}

function fillLog(body, entries) {
    body.textContent = '';
    if (entries === null || entries === 'failed' || !entries.length) {
        const note = document.createElement('p');
        note.className = 'log-note';
        note.textContent = t(entries === 'failed' ? 'log.failed'
            : entries === null ? 'status.checking' : 'log.empty');
        body.appendChild(note);
        return;
    }

    entries.forEach(entry => {
        const row = document.createElement('div');
        row.className = 'log-row';
        row.dataset.event = entry.event;

        const time = document.createElement('span');
        time.className = 'log-time';
        // 2026-08-14T11:30:02 -> 08-14 11:30
        time.textContent = (entry.ts || '').slice(5, 16).replace('T', ' ');

        const tag = document.createElement('span');
        tag.className = 'log-tag';
        tag.textContent = LOG_EVENTS[entry.event] ? t(LOG_EVENTS[entry.event]) : entry.event;

        const detail = document.createElement('span');
        detail.className = 'log-detail';
        detail.textContent = logDetail(entry);

        row.append(time, tag, detail);
        body.appendChild(row);
    });
}

function renderLog() {
    fillLog(document.getElementById('logBody'), logEntries);
    fillLog(document.getElementById('logRecent'),
        Array.isArray(logEntries) ? logEntries.slice(0, RECENT_SHOWN) : logEntries);
    renderBadges();
}

function loadLog() {
    fetch('log?limit=60', { cache: 'no-store' })
        .then(response => response.ok ? response.json() : Promise.reject(new Error(response.status)))
        // Treat an unexpected shape as a failure rather than letting
        // renderLog() trip over an undefined list
        .then(payload => {
            logEntries = Array.isArray(payload.entries) ? payload.entries : 'failed';
        })
        .catch(() => { logEntries = 'failed'; })
        .then(renderLog);
}

function clearLog() {
    fetch('log/clear', { method: 'POST', cache: 'no-store' })
        .then(() => loadLog())
        .catch(() => loadLog());
}

document.addEventListener('DOMContentLoaded', () => {
    setLanguage(detectLanguage());
    setTheme(readStoredTheme() || 'auto');

    // While on 'auto', follow the OS if it flips (e.g. a night schedule)
    const darkQuery = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)');
    if (darkQuery && darkQuery.addEventListener) {
        darkQuery.addEventListener('change', () => {
            if (themeMode === 'auto') {
                applyTheme();
            }
        });
    }

    document.querySelectorAll('input[type="range"]').forEach(updateSliderValue);
    updateModeControls();
    if (typeof initSources === 'function') {
        initSources();
    }
    savedSnapshot = readSettings();
    renderHints();
    renderDay();
    renderPhotoFacts();
    showOverviewPhoto('current');
    showSection();
    measureHeader();

    fetchStatus();
    loadImmichInfo();
    loadLog();
    loadNext();
    loadChannels();
    loadCalibration();

    window.addEventListener('hashchange', () => {
        showSection();
        window.scrollTo(0, 0);
    });
    window.addEventListener('resize', measureHeader);

    document.getElementById('timezoneDevice').addEventListener('click', useDeviceTimezone);
    // The time there now, kept current while the page stays open
    setInterval(renderTimezone, 30 * 1000);

    // Anything typed, ticked or chosen may change what is saved
    const form = document.getElementById('settingsForm');
    form.addEventListener('input', event => {
        settingsChanged();
        if (event.target.name && event.target.name.startsWith('sleep_') || event.target.name === 'wakeup_interval') {
            renderDay();
        }
    });
    form.addEventListener('change', event => {
        const name = event.target.name || event.target.id;
        if (name === 'dither_mode') {
            updateModeControls();
        }
        if (name === 'enabled') {
            renderChannels();
        }
        if (name === 'ov_view') {
            showOverviewPhoto('current');
            showOverviewPhoto('next');
            return;
        }
        renderHints();
        renderDay();
        settingsChanged();
        if (PREVIEW_KEYS.indexOf(name) !== -1 || ['pv_view', 'pv_which', 'pvCompare'].indexOf(name) !== -1) {
            // A slider reports change when it is let go, so this redraws once per drag
            schedulePreview(150);
        }
    });

    const calibImage = document.getElementById('calibImage');
    calibImage.addEventListener('pointerdown', onCalibrationPointerDown);
    calibImage.addEventListener('pointermove', onCalibrationPointerMove);
    calibImage.addEventListener('pointerup', onCalibrationPointerUp);
    calibImage.addEventListener('pointercancel', onCalibrationPointerUp);
    calibImage.addEventListener('load', drawCorners);
    calibImage.addEventListener('error', () => {
        // Most likely HEIC, which only Safari can show
        if (calibSession) {
            const message = document.getElementById('calibError');
            message.textContent = t('calib.cannotShow');
            message.hidden = false;
        }
    });
    window.addEventListener('resize', drawCorners);

    // Both previews are proxied from Immich, so a failure there is the
    // likely cause; say so rather than leaving a broken image.
    document.querySelectorAll('.photo-preview').forEach(image => {
        image.addEventListener('error', () => {
            if (!image.getAttribute('src')) {
                return;
            }
            image.removeAttribute('src');
            showNotification(t('photo.originalFailed'));
        });
    });

    // Changes not saved yet are lost when the page closes; the browser asks first
    window.addEventListener('beforeunload', event => {
        if (changedKeys().length) {
            event.preventDefault();
            event.returnValue = '';
        }
    });
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape' && document.getElementById('confirmModal').style.display === 'flex') {
            closeConfirm();
        }
    });
});

/*
 * Panel colour calibration. The frame shows the calibration card, the user
 * photographs the panel and marks the card's four corners on each photo here,
 * and the server measures them; nothing changes until Apply. The photos are
 * sent only to be measured and are not kept on the server.
 */
const CALIB_MAX_PHOTOS = 6;
const COLOUR_NAMES = ['black', 'white', 'yellow', 'red', 'blue', 'green'];
const SVG_NS = 'http://www.w3.org/2000/svg';
let calibration = null;
let calibSession = null;

function rgbCss(colour) {
    return 'rgb(' + colour.join(',') + ')';
}

function makeSwatch(colour, title) {
    const swatch = document.createElement('span');
    swatch.className = 'swatch';
    swatch.style.backgroundColor = rgbCss(colour);
    swatch.title = title + ' ' + colour.join(', ');
    return swatch;
}

function renderCalibration() {
    const state = document.getElementById('calibState');
    const swatches = document.getElementById('calibSwatches');
    swatches.textContent = '';
    if (!calibration) {
        state.textContent = t('status.checking');
        return;
    }
    state.textContent = calibration.default
        ? t('calib.stateDefault')
        : t('calib.stateMeasured')
            .replace('{date}', (calibration.measured_at || '').slice(0, 16).replace('T', ' '))
            .replace('{n}', calibration.photos_used);
    // The panel's colours as it shows them, against its own white
    calibration.palette.forEach((colour, i) => {
        swatches.appendChild(makeSwatch(colour, t('colour.' + COLOUR_NAMES[i])));
    });
    document.getElementById('calibReset').hidden = calibration.default;
}

function loadCalibration() {
    fetch('calibration', { cache: 'no-store' })
        .then(response => response.ok ? response.json() : Promise.reject(new Error(response.status)))
        .then(payload => { calibration = payload; })
        .catch(() => { calibration = null; })
        .then(renderCalibration);
}

function showCalibrationCard() {
    fetch('calibration/card', { method: 'POST', cache: 'no-store' })
        .then(response => showNotification(t(response.ok ? 'calib.cardQueued' : 'calib.failed')))
        .catch(() => showNotification(t('calib.failed')));
}

function chooseCalibrationPhotos() {
    const input = document.getElementById('calibFiles');
    input.value = '';
    input.click();
}

function startCalibration(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) {
        return;
    }
    if (files.length > CALIB_MAX_PHOTOS) {
        showNotification(t('calib.tooMany'));
        return;
    }
    calibSession = { files: files, corners: files.map(() => []), index: 0, url: null, drag: -1 };
    document.getElementById('calibModal').style.display = 'flex';
    showCalibrationPhoto(0);
}

function showCalibrationPhoto(index) {
    const session = calibSession;
    session.index = index;
    if (session.url) {
        URL.revokeObjectURL(session.url);
    }
    session.url = URL.createObjectURL(session.files[index]);
    document.getElementById('calibMark').hidden = false;
    document.getElementById('calibResult').hidden = true;
    document.getElementById('calibTitle').textContent = t('calib.markTitle')
        .replace('{n}', index + 1).replace('{total}', session.files.length);
    document.getElementById('calibError').hidden = true;
    document.getElementById('calibImage').src = session.url;
    updateCalibrationButtons();
    drawCorners();
}

function updateCalibrationButtons() {
    const session = calibSession;
    const next = document.getElementById('calibNext');
    next.disabled = session.corners[session.index].length < 4;
    next.textContent = t(session.index === session.files.length - 1 ? 'btn.measure' : 'btn.next');
}

// Where the pointer is, as fractions of the photo's width and height
function pointOnPhoto(event) {
    const rect = document.getElementById('calibImage').getBoundingClientRect();
    return [Math.min(Math.max((event.clientX - rect.left) / rect.width, 0), 1),
        Math.min(Math.max((event.clientY - rect.top) / rect.height, 0), 1)];
}

// The marker nearest the point, in screen pixels; -1 if none is within reach
function nearestCorner(points, point, reach) {
    const rect = document.getElementById('calibImage').getBoundingClientRect();
    let best = -1;
    let bestDistance = reach;
    points.forEach((p, i) => {
        const distance = Math.hypot((p[0] - point[0]) * rect.width, (p[1] - point[1]) * rect.height);
        if (distance < bestDistance) {
            best = i;
            bestDistance = distance;
        }
    });
    return best;
}

function onCalibrationPointerDown(event) {
    const session = calibSession;
    if (!session) {
        return;
    }
    event.preventDefault();
    const points = session.corners[session.index];
    const point = pointOnPhoto(event);
    let index = nearestCorner(points, point, 28);
    if (index === -1 && points.length < 4) {
        points.push(point);
        index = points.length - 1;
    } else if (index === -1) {
        // All four placed: a tap elsewhere moves the nearest one there
        index = nearestCorner(points, point, Infinity);
        points[index] = point;
    }
    session.drag = index;
    event.currentTarget.setPointerCapture(event.pointerId);
    drawCorners();
    updateCalibrationButtons();
}

function onCalibrationPointerMove(event) {
    const session = calibSession;
    if (!session || session.drag < 0) {
        return;
    }
    session.corners[session.index][session.drag] = pointOnPhoto(event);
    drawCorners();
}

function onCalibrationPointerUp() {
    if (calibSession) {
        calibSession.drag = -1;
    }
}

function drawCorners() {
    const image = document.getElementById('calibImage');
    const overlay = document.getElementById('calibOverlay');
    overlay.textContent = '';
    if (!calibSession || !image.clientWidth) {
        return;
    }
    const w = image.clientWidth;
    const h = image.clientHeight;
    overlay.style.left = image.offsetLeft + 'px';
    overlay.style.top = image.offsetTop + 'px';
    overlay.setAttribute('width', w);
    overlay.setAttribute('height', h);
    overlay.setAttribute('viewBox', '0 0 ' + w + ' ' + h);

    const points = calibSession.corners[calibSession.index].map(p => [p[0] * w, p[1] * h]);
    if (points.length >= 3) {
        // Sorted around their centre, so the outline never crosses itself
        // whatever order the corners were tapped in
        const cx = points.reduce((sum, p) => sum + p[0], 0) / points.length;
        const cy = points.reduce((sum, p) => sum + p[1], 0) / points.length;
        const around = points.slice().sort((a, b) =>
            Math.atan2(a[1] - cy, a[0] - cx) - Math.atan2(b[1] - cy, b[0] - cx));
        const outline = document.createElementNS(SVG_NS, 'polygon');
        outline.setAttribute('points', around.map(p => p.join(',')).join(' '));
        overlay.appendChild(outline);
    }
    points.forEach(p => {
        const marker = document.createElementNS(SVG_NS, 'circle');
        marker.setAttribute('cx', p[0]);
        marker.setAttribute('cy', p[1]);
        marker.setAttribute('r', 10);
        overlay.appendChild(marker);
    });
}

function clearCorners() {
    calibSession.corners[calibSession.index] = [];
    drawCorners();
    updateCalibrationButtons();
}

function nextCalibrationPhoto() {
    const session = calibSession;
    if (session.index < session.files.length - 1) {
        showCalibrationPhoto(session.index + 1);
        return;
    }
    measureCalibration();
}

function measureCalibration() {
    const session = calibSession;
    const body = new FormData();
    session.files.forEach(file => body.append('photo', file, file.name));
    body.append('corners', JSON.stringify(session.corners));

    const next = document.getElementById('calibNext');
    next.disabled = true;
    next.textContent = t('calib.measuring');
    document.getElementById('calibError').hidden = true;

    fetch('calibration/measure', { method: 'POST', body: body, cache: 'no-store' })
        .then(response => {
            if (response.status === 413) {
                throw new Error('calib.tooLarge');
            }
            return response.ok ? response.json() : Promise.reject(new Error('calib.failed'));
        })
        .then(renderCalibrationResult)
        .catch(error => {
            const message = document.getElementById('calibError');
            message.textContent = t(error.message === 'calib.tooLarge' ? 'calib.tooLarge' : 'calib.failed');
            message.hidden = false;
            updateCalibrationButtons();
        });
}

function renderCalibrationResult(result) {
    document.getElementById('calibMark').hidden = true;
    document.getElementById('calibResult').hidden = false;
    document.getElementById('calibTitle').textContent = t('calib.resultTitle');

    // Each colour as the panel shows it now beside the measurement
    const compare = document.getElementById('calibCompare');
    compare.textContent = '';
    if (result.usable) {
        result.palette.forEach((colour, i) => {
            const cell = document.createElement('div');
            cell.className = 'calib-colour';
            const name = document.createElement('span');
            name.textContent = t('colour.' + COLOUR_NAMES[i]);
            const pair = document.createElement('span');
            pair.className = 'calib-pair';
            if (calibration) {
                pair.appendChild(makeSwatch(calibration.palette[i], t('calib.now')));
            }
            pair.appendChild(makeSwatch(colour, t('calib.measured')));
            cell.append(name, pair);
            compare.appendChild(cell);
        });
    }
    document.getElementById('calibFacts').textContent = result.usable
        ? t('calib.legend') + ' · ' + t('calib.dotGain') + ' '
            + (calibration ? calibration.dot_gain : '?') + ' → ' + result.dot_gain
        : t('calib.nothingUsable');

    const list = document.getElementById('calibPhotos');
    list.textContent = '';
    result.photos.forEach(photo => {
        const row = document.createElement('li');
        const verdict = document.createElement('span');
        verdict.className = photo.used ? 'calib-used' : 'calib-problem';
        verdict.textContent = t(photo.used ? 'calib.used' : 'calib.notUsed');
        const problems = photo.problems.map(code => t('calib.problem.' + code)).join(', ');
        row.append(photo.name + ': ', verdict, problems ? ' — ' + problems : '');
        list.appendChild(row);
    });
    (result.warnings || []).forEach(code => {
        const row = document.createElement('li');
        row.className = 'calib-problem';
        row.textContent = t('calib.warning.' + code);
        list.appendChild(row);
    });
    document.getElementById('calibApply').hidden = !result.usable;
}

function remarkCalibration() {
    showCalibrationPhoto(0);
}

function closeCalibration() {
    document.getElementById('calibModal').style.display = 'none';
    if (calibSession && calibSession.url) {
        URL.revokeObjectURL(calibSession.url);
    }
    calibSession = null;
    document.getElementById('calibImage').removeAttribute('src');
}

function applyCalibration() {
    fetch('calibration/apply', { method: 'POST', cache: 'no-store' })
        .then(response => response.ok ? response.json() : Promise.reject(new Error(response.status)))
        .then(payload => {
            calibration = payload;
            renderCalibration();
            closeCalibration();
            showNotification(t('calib.applied'));
            loadLog();
            schedulePreview(0);
        })
        .catch(() => showNotification(t('calib.failed')));
}

function resetCalibration() {
    fetch('calibration/reset', { method: 'POST', cache: 'no-store' })
        .then(response => response.ok ? response.json() : Promise.reject(new Error(response.status)))
        .then(payload => {
            calibration = payload;
            renderCalibration();
            showNotification(t('calib.resetDone'));
            loadLog();
            schedulePreview(0);
        })
        .catch(() => showNotification(t('calib.failed')));
}
