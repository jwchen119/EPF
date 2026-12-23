/*
 * Part of the e-paper photo frame settings page.
 * Photo sources (Immich 3.2 or later): the list, how sources are combined,
 * what every source leaves out, and the editor for one source. On an older
 * Immich the page offers the album name instead, and the sources set up here
 * are kept for when it is upgraded.
 *
 * Names of people never reach the page: the server sends ids, counts and
 * faces. Album and place names come from Immich, so they are escaped.
 * Loaded after settings.js, whose t(), tf(), readSettings() and
 * settingsChanged() it uses.
 */

const SOURCE_TYPES = ['album', 'people', 'on_this_day', 'place', 'date_range', 'memories'];
const MAX_SOURCES = 12;
const IMMICH_ID = /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;
const SOURCE_ICONS = {
    album: '<path d="M4 8h12v11H4z"/><path d="M8 5h12v11"/>',
    people: '<circle cx="9" cy="8.5" r="3"/><path d="M3.5 19c.4-3.3 2.6-5 5.5-5s5.1 1.7 5.5 5"/><circle cx="16.8" cy="9.5" r="2.3"/><path d="M16.2 14.1c2.5.2 4.2 1.8 4.5 4.9"/>',
    on_this_day: '<rect x="3.5" y="5" width="17" height="15" rx="2"/><path d="M3.5 10h17M8 3v4M16 3v4"/><path d="M12 13v3l2 1.2"/>',
    place: '<path d="M12 21s-6.5-5.6-6.5-10.5a6.5 6.5 0 0 1 13 0C18.5 15.4 12 21 12 21z"/><circle cx="12" cy="10.5" r="2.3"/>',
    date_range: '<path d="M4 12h16"/><path d="M7 9l-3 3 3 3M17 9l3 3-3 3"/><path d="M4 5v3M20 5v3M4 16v3M20 16v3"/>',
    memories: '<rect x="3.5" y="7" width="13" height="13" rx="2"/><path d="M7.5 4h10.5a2.5 2.5 0 0 1 2.5 2.5V17"/><path d="M10 17s-3.2-1.9-3.2-4a1.7 1.7 0 0 1 3.2-.8 1.7 1.7 0 0 1 3.2.8c0 2.1-3.2 4-3.2 4z"/>',
};

function cloneValue(value) {
    return JSON.parse(JSON.stringify(value));
}

function escapeHtml(text) {
    return String(text).replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
}

function sourceIcon(type) {
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
        + (SOURCE_ICONS[type] || '') + '</svg>';
}

function formatCount(n) {
    return Number(n).toLocaleString(document.documentElement.lang || undefined);
}

// A source's conditions, its own type first, then the further ones: a photo must meet them all
function sourceConditions(source) {
    return [source].concat(source.also || []);
}

function hasCondition(source, type) {
    return sourceConditions(source).some(condition => condition.type === type);
}

// What the page edits; saved with the rest of the settings
let sourceList = cloneValue(SAVED_SETTINGS.sources || []);
let excludedPeople = (SAVED_SETTINGS.exclude_people || []).slice();
let excludedAlbums = (SAVED_SETTINGS.exclude_albums || []).slice();

// What Immich offers, asked for when first needed; the albums again later, see updateAlbums()
let sourcesInfo = null;
const lists = { albums: null, people: null, places: null };
const listRequests = {};
// When the albums were last asked for again, and how soon that is not worth repeating
let albumsAskedAt = 0;
const ALBUMS_ASK_MS = 2000;
let unnamedTotal = 0;

// Photo counts of the sources as they stand on the page
let sourceCounts = {};
let todayCount = null;
let countsTimer = null;
let countsRound = 0;

let editor = null;

function sourcesMode() {
    return !!(sourcesInfo && sourcesInfo.mode === 'sources');
}

function sourcesSettings() {
    return {
        sources: cloneValue(sourceList),
        exclude_people: excludedPeople.slice(),
        exclude_albums: excludedAlbums.slice(),
    };
}

function setSourcesSettings(values) {
    sourceList = cloneValue(values.sources || []);
    excludedPeople = (values.exclude_people || []).slice();
    excludedAlbums = (values.exclude_albums || []).slice();
    renderSources();
    refreshCounts();
}

function formField(name) {
    return document.getElementById('settingsForm').elements[name];
}

// The settings every source shares, as the page holds them: counts follow them before saving
function sharedPayload() {
    return {
        mix: formField('mix') ? formField('mix').value : 'weighted',
        boost_on_this_day: !!(formField('boost_on_this_day') && formField('boost_on_this_day').checked),
        exclude_screenshots: !!(formField('exclude_screenshots') && formField('exclude_screenshots').checked),
        include_archived: !!(formField('include_archived') && formField('include_archived').checked),
        exclude_people: excludedPeople,
        exclude_albums: excludedAlbums,
    };
}

function initSources() {
    const form = document.getElementById('settingsForm');
    form.addEventListener('change', event => {
        const name = event.target.name;
        if (name === 'exclude_screenshots' || name === 'include_archived') {
            refreshCounts();
        }
        if (name === 'mix' || name === 'boost_on_this_day') {
            renderSources();
        }
    });

    const list = document.getElementById('sourceList');
    list.addEventListener('click', onListClick);
    list.addEventListener('change', onListChange);
    document.getElementById('excludedAlbums').addEventListener('click', event => {
        const chip = event.target.closest('[data-album]');
        if (!chip) {
            return;
        }
        const id = chip.dataset.album;
        excludedAlbums = excludedAlbums.indexOf(id) === -1
            ? excludedAlbums.concat(id) : excludedAlbums.filter(other => other !== id);
        renderSources();
        settingsChanged();
        refreshCounts();
    });
    document.getElementById('excludedFaces').addEventListener('click', event => {
        if (event.target.closest('[data-act="exclude-people"]')) {
            editExcludedPeople();
        }
    });

    const body = document.getElementById('sourceBody');
    body.addEventListener('click', onEditorClick);
    body.addEventListener('change', onEditorChange);
    body.addEventListener('input', onEditorInput);
    document.getElementById('sourceFoot').addEventListener('click', onEditorClick);
    document.getElementById('sourceModal').addEventListener('click', event => {
        if (event.target.id === 'sourceModal') {
            closeSourceEditor();
        }
    });
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape' && !document.getElementById('sourceModal').hidden) {
            closeSourceEditor();
        }
    });
    // Back from Immich, in another tab or another window: there may be a new album
    window.addEventListener('focus', updateAlbums);
    document.addEventListener('visibilitychange', updateAlbums);
    renderSources();
}

/*
 * What the server says about Immich decides the mode: the photo sources on
 * 3.2 or later, the album name before. Until sources are saved, the server
 * picks from the album as the one source; the page shows it as such, saved.
 */
function onImmichInfo(info) {
    sourcesInfo = info;
    const on = sourcesMode();
    document.getElementById('albumCard').hidden = on;
    document.getElementById('sourcesCard').hidden = !on;
    document.querySelectorAll('.sources-only').forEach(el => { el.hidden = !on; });
    const title = document.getElementById('mixTitle');
    title.dataset.i18n = on ? 'card.mix' : 'card.order';
    title.textContent = t(title.dataset.i18n);
    const orderLabel = document.getElementById('orderLabel');
    orderLabel.dataset.i18n = on ? 'label.order' : 'label.imageOrder';
    orderLabel.textContent = t(orderLabel.dataset.i18n);

    if (on && !(SAVED_SETTINGS.sources || []).length && !sourceList.length
            && Array.isArray(info.sources) && info.sources.length) {
        sourceList = info.sources.map(source => {
            const copy = cloneValue(source);
            delete copy.migrated;
            return copy;
        });
        rebaseSaved({ sources: cloneValue(sourceList) });
    }
    if (on) {
        loadList('albums').then(() => renderSources());
        refreshCounts(0);
    }
    renderSources();
}

function loadList(name) {
    if (lists[name]) {
        return Promise.resolve(lists[name]);
    }
    if (!listRequests[name]) {
        const url = { albums: 'immich/albums', people: 'immich/people', places: 'immich/places' }[name];
        listRequests[name] = fetch(url, { cache: 'no-store' })
            .then(response => response.ok ? response.json() : Promise.reject(new Error(response.status)))
            .then(payload => {
                if (name === 'albums') {
                    lists.albums = payload.albums || [];
                } else if (name === 'people') {
                    lists.people = payload.people || [];
                    unnamedTotal = payload.unnamed_total || 0;
                } else {
                    lists.places = { countries: payload.countries || [], cities: payload.cities || [] };
                }
                return lists[name];
            })
            .catch(error => {
                delete listRequests[name];
                throw error;
            });
    }
    return listRequests[name];
}

/*
 * Ask for the albums again: they are made in Immich while this page stays
 * open. The list on show stays until the new one is in, and for good if Immich
 * does not answer. In an open editor only the album buttons and the count are
 * redrawn, and only if something changed, so nothing typed or picked is lost.
 */
function updateAlbums() {
    if (!sourcesMode() || document.hidden || Date.now() - albumsAskedAt < ALBUMS_ASK_MS) {
        return;
    }
    albumsAskedAt = Date.now();
    if (!lists.albums) {
        // Never loaded, so perhaps Immich was away: try as at the start
        loadList('albums').then(() => {
            renderSources();
            if (editor && editor.kind === 'source') {
                renderEditor();
            }
        }).catch(() => {});
        return;
    }
    fetch('immich/albums', { cache: 'no-store' })
        .then(response => response.ok ? response.json() : Promise.reject(new Error(response.status)))
        .then(payload => {
            const listed = payload.albums || [];
            if (JSON.stringify(listed) === JSON.stringify(lists.albums)) {
                return;
            }
            lists.albums = listed;
            renderSources();
            renderEditorAlbums();
        })
        .catch(() => {});
}

function refreshCounts(delay) {
    if (!sourcesMode()) {
        return;
    }
    clearTimeout(countsTimer);
    countsTimer = setTimeout(() => {
        const round = ++countsRound;
        fetch('sources/counts', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ sources: sourceList, shared: sharedPayload() }),
            cache: 'no-store',
        })
            .then(response => response.ok ? response.json() : Promise.reject(new Error(response.status)))
            .then(payload => {
                if (round !== countsRound) {
                    return;
                }
                sourceCounts = payload.counts || {};
                todayCount = payload.on_this_day_today;
                renderSources();
            })
            .catch(() => { /* the counts stay as they were */ });
    }, delay === undefined ? 300 : delay);
}

/* ------------------------------------------------------------- naming */

function albumName(id) {
    const album = (lists.albums || []).find(item => item.id === id);
    return album ? album.name : '…';
}

/*
 * A source's name: its own, if given, or one made from what it selects. Works
 * on a source as saved and on the server's description of one (which carries
 * album names and a count of people rather than ids).
 */
function sourceLabel(source) {
    if (!source) {
        return '';
    }
    if (source.name) {
        return source.name;
    }
    return sourceConditions(source).map(conditionLabel).join(t('src.and'));
}

function conditionLabel(source) {
    const sep = t('list.sep');
    switch (source.type) {
        case 'album': {
            const names = (source.albums || []).map(item => IMMICH_ID.test(item) ? albumName(item) : item);
            return tf('src.album', { names: names.join(sep) || '…' });
        }
        case 'people': {
            const count = typeof source.people === 'number' ? source.people : (source.people || []).length;
            return tf(source.match === 'all' ? 'src.peopleAll' : 'src.peopleAny', { n: count });
        }
        case 'on_this_day':
            return t('src.onThisDay');
        case 'place':
            return tf('src.place', {
                places: (source.places || (source.countries || []).concat(source.cities || [])).join(sep),
            });
        case 'date_range':
            return tf('src.range', { start: source.start, end: source.end });
        case 'memories':
            return t('src.memories');
        default:
            return source.type;
    }
}

function sourceDetail(source) {
    switch (source.type) {
        case 'album':
            return tf('src.albumSub', { n: (source.albums || []).length });
        case 'people': {
            const excluded = (source.exclude_people || []).length;
            return t(source.match === 'all' ? 'src.peopleAllSub' : 'src.peopleAnySub')
                + (excluded ? ' · ' + tf('src.excludedSub', { n: excluded }) : '');
        }
        case 'on_this_day':
            return t('win.' + source.window) + ' · ' + t('years.' + source.years);
        case 'place':
            return tf('src.placeSub', { n: (source.countries || []).length + (source.cities || []).length });
        case 'date_range':
            return t('src.rangeSub');
        case 'memories':
            return t('src.memoriesSub');
        default:
            return '';
    }
}

// Which colour a source is drawn in, by its place in the list
function sourceColour(id) {
    const index = sourceList.findIndex(source => source.id === id);
    return index === -1 ? 0 : index % 6;
}

// How many sources can supply photos now; null until known
function activeSourceCount() {
    if (!sourcesMode()) {
        return null;
    }
    return sourceList.filter(source => source.enabled
        && (sourceCounts[source.id] === undefined || sourceCounts[source.id] > 0)).length;
}

// Each live source's share of what the frame shows
function sourceShares() {
    const pool = sharedPayload().mix === 'pool';
    const boost = sharedPayload().boost_on_this_day;
    const live = sourceList.filter(source => source.enabled && sourceCounts[source.id] > 0);
    const weights = live.map(source => pool ? sourceCounts[source.id]
        : source.weight * (boost && hasCondition(source, 'on_this_day') ? 2 : 1));
    const total = weights.reduce((sum, weight) => sum + weight, 0);
    return live.map((source, index) => ({ source: source, share: total ? weights[index] / total : 0 }));
}

/* ------------------------------------------------------------- the list */

function renderModeBanner() {
    const banner = document.getElementById('modeBanner');
    if (!sourcesInfo) {
        banner.hidden = true;
        return;
    }
    banner.hidden = false;
    banner.dataset.tone = sourcesMode() ? '' : 'warn';
    banner.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.5"/></svg>';
    const text = document.createElement('span');
    text.textContent = tf(sourcesMode() ? 'mode.bannerSources' : 'mode.bannerAlbum',
        { version: sourcesInfo.version || '?' });
    banner.appendChild(text);

    const kept = document.getElementById('keptSources');
    kept.hidden = sourcesMode() || !sourceList.length;
    kept.textContent = tf('hint.keptSources', { n: sourceList.length });
}

function renderSources() {
    renderModeBanner();
    const list = document.getElementById('sourceList');
    if (!list) {
        return;
    }
    const mix = sharedPayload();
    const pool = mix.mix === 'pool';
    const shares = sourceShares();
    const shareOf = {};
    shares.forEach(item => { shareOf[item.source.id] = item.share; });

    list.textContent = '';
    if (!sourceList.length) {
        const empty = document.createElement('div');
        empty.className = 'empty';
        empty.textContent = t('src.empty');
        list.appendChild(empty);
    }
    sourceList.forEach((source, index) => {
        const count = sourceCounts[source.id];
        const share = shareOf[source.id];
        const tags = [];
        if (mix.boost_on_this_day && !pool && hasCondition(source, 'on_this_day') && source.enabled && count > 0) {
            tags.push(['', t('src.boosted')]);
        }
        if (hasCondition(source, 'people') && sourcesInfo && !sourcesInfo.faces) {
            tags.push(['', t('src.facesOff')]);
        }
        if (sourceConditions(source).some(condition => condition.type === 'album'
                && (condition.albums || []).some(id => excludedAlbums.indexOf(id) !== -1))) {
            tags.push(['bad', t('src.albumExcluded')]);
        }
        if (hasCondition(source, 'memories') && permissionMissing('memory.read')) {
            tags.push(['bad', t('src.needMemoryRead')]);
        }
        let shareText = '';
        if (!source.enabled) {
            shareText = t('src.disabled');
        } else if (count === 0) {
            shareText = t(source.type === 'memories' && !(source.also || []).length ? 'src.noMemoriesToday' : 'src.noPhotos');
        } else if (share !== undefined) {
            shareText = tf('src.share', { pct: Math.round(share * 100) });
        }
        const weights = [1, 2, 3].map(weight => '<label class="seg"><input type="radio" name="w-' + source.id
            + '" value="' + weight + '"' + (source.weight === weight ? ' checked' : '') + '><span>'
            + escapeHtml(t('weight.' + weight)) + '</span></label>').join('');

        const row = document.createElement('div');
        row.className = 'src' + (source.enabled ? '' : ' off');
        row.dataset.id = source.id;
        row.innerHTML =
            '<div class="src-icon c' + (index % 6 + 1) + '" style="background-color:var(--sc)">' + sourceIcon(source.type) + '</div>'
            + '<div class="src-main"><div class="src-title"><span>' + escapeHtml(sourceLabel(source)) + '</span>'
            + tags.map(([tone, text]) => '<span class="tag"' + (tone ? ' data-tone="' + tone + '"' : '') + '>'
                + escapeHtml(text) + '</span>').join('')
            + '</div><div class="src-sub">' + escapeHtml(sourceDetail(source)) + '</div></div>'
            + '<div class="src-meta">'
            + '<div class="src-count"><b>' + (count === undefined || count === null ? '…'
                : escapeHtml(tf('src.photos', { n: formatCount(count) }))) + '</b><span>' + escapeHtml(shareText) + '</span></div>'
            + (pool ? '' : '<div class="segmented" role="radiogroup" aria-label="' + escapeHtml(t('label.weight')) + '">' + weights + '</div>')
            + '<div class="src-acts">'
            + '<label class="switch" title="' + escapeHtml(t('src.enable')) + '"><input type="checkbox" data-act="toggle"'
                + (source.enabled ? ' checked' : '') + ' aria-label="' + escapeHtml(t('src.enable')) + '"><span></span></label>'
            + '<button type="button" class="icon-act" data-act="edit" aria-label="' + escapeHtml(t('btn.edit')) + '">'
                + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 20h4L19 9l-4-4L4 16z"/><path d="m13.5 6.5 4 4"/></svg></button>'
            + '<button type="button" class="icon-act" data-act="delete" aria-label="' + escapeHtml(t('btn.delete')) + '">'
                + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13"/></svg></button>'
            + '</div></div>';
        list.appendChild(row);
    });

    const totalPhotos = shares.reduce((sum, item) => sum + (sourceCounts[item.source.id] || 0), 0);
    document.getElementById('sourceTotals').textContent = shares.length
        ? tf('src.totals', { n: shares.length, photos: formatCount(totalPhotos) }) : '';

    const bar = document.getElementById('shareBar');
    const legend = document.getElementById('shareLegend');
    bar.textContent = '';
    legend.textContent = '';
    bar.setAttribute('aria-label', t('label.shares'));
    shares.forEach(item => {
        const colour = 'c' + (sourceColour(item.source.id) + 1);
        const part = document.createElement('i');
        part.className = colour;
        part.style.backgroundColor = 'var(--sc)';
        part.style.width = (item.share * 100).toFixed(2) + '%';
        bar.appendChild(part);
        const entry = document.createElement('span');
        const swatch = document.createElement('i');
        swatch.className = colour;
        swatch.style.backgroundColor = 'var(--sc)';
        const name = document.createTextNode(sourceLabel(item.source) + ' ');
        const pct = document.createElement('b');
        pct.textContent = Math.round(item.share * 100) + '%';
        entry.append(swatch, name, pct);
        legend.appendChild(entry);
    });

    const hint = document.getElementById('mixHint');
    hint.classList.remove('warn');
    if (pool) {
        const counts = shares.map(item => sourceCounts[item.source.id]);
        const smallest = Math.min.apply(null, counts);
        if (counts.length > 1 && Math.max.apply(null, counts) / smallest > 20) {
            hint.textContent = tf('mix.poolWarn', { pct: Math.max(0.1, Math.round(smallest / totalPhotos * 1000) / 10) });
            hint.classList.add('warn');
        } else {
            hint.textContent = t('mix.poolHint');
        }
    } else {
        hint.textContent = t('mix.weightedHint');
    }
    document.getElementById('boostHint').textContent = pool ? t('hint.boostPool')
        : todayCount === null || todayCount === undefined ? ''
            : todayCount > 0 ? tf('hint.boostToday', { n: formatCount(todayCount) }) : t('hint.boostNone');
    const boost = formField('boost_on_this_day');
    if (boost) {
        boost.disabled = pool;
    }

    renderExclusions();
    if (typeof renderBadges === 'function') {
        renderBadges();
    }
}

function renderExclusions() {
    const faces = document.getElementById('excludedFaces');
    faces.innerHTML = excludedPeople.map(id => '<span class="mini-face"><img src="immich/people/'
        + encodeURIComponent(id) + '/thumbnail" alt="" loading="lazy"></span>').join('')
        + '<button type="button" class="reset-btn small" data-act="exclude-people"'
        + (peopleUnavailable() ? ' disabled' : '') + '>'
        + escapeHtml(t(excludedPeople.length ? 'btn.change' : 'btn.choosePeople')) + '</button>';

    const chips = document.getElementById('excludedAlbums');
    if (!lists.albums) {
        chips.innerHTML = '<span class="hint">' + escapeHtml(t('status.checking')) + '</span>';
    } else {
        chips.innerHTML = lists.albums.map(album => '<button type="button" class="chip" data-album="'
            + escapeHtml(album.id) + '" aria-pressed="' + (excludedAlbums.indexOf(album.id) !== -1) + '">'
            + escapeHtml(album.name) + '</button>').join('') || '<span class="hint">' + escapeHtml(t('src.noAlbums')) + '</span>';
    }

    // A source of an album that is also never to show has nothing left from it
    const both = sourceList.flatMap(sourceConditions).filter(condition => condition.type === 'album')
        .flatMap(condition => condition.albums || []).filter(id => excludedAlbums.indexOf(id) !== -1);
    const conflict = document.getElementById('excludedConflict');
    conflict.hidden = !both.length;
    conflict.textContent = both.length ? tf('hint.excludedConflict', { names: both.map(albumName).join(t('list.sep')) }) : '';
}

function permissionMissing(name) {
    const missing = sourcesInfo && sourcesInfo.permissions && sourcesInfo.permissions.missing;
    return !!(missing && missing.indexOf(name) !== -1);
}

function peopleUnavailable() {
    return permissionMissing('person.read');
}

function onListClick(event) {
    const button = event.target.closest('button[data-act]');
    const row = event.target.closest('.src');
    if (!button || !row) {
        return;
    }
    const id = row.dataset.id;
    if (button.dataset.act === 'edit') {
        editSource(id);
    } else if (button.dataset.act === 'delete') {
        if (button.classList.contains('confirm')) {
            sourceList = sourceList.filter(source => source.id !== id);
            renderSources();
            settingsChanged();
            refreshCounts();
            return;
        }
        // Asked twice, in place: the second press within three seconds removes it
        button.classList.add('confirm');
        button.textContent = t('btn.confirmDelete');
        setTimeout(() => {
            if (button.isConnected) {
                renderSources();
            }
        }, 3000);
    }
}

function onListChange(event) {
    const row = event.target.closest('.src');
    if (!row) {
        return;
    }
    const source = sourceList.find(item => item.id === row.dataset.id);
    if (!source) {
        return;
    }
    if (event.target.dataset.act === 'toggle') {
        source.enabled = event.target.checked;
    } else if (event.target.name === 'w-' + source.id) {
        source.weight = Number(event.target.value);
    }
    renderSources();
    settingsChanged();
}

/* ------------------------------------------------------------- the editor */

function showSourceModal() {
    updateAlbums();
    document.getElementById('sourceModal').hidden = false;
    document.body.style.overflow = 'hidden';
}

function closeSourceEditor() {
    document.getElementById('sourceModal').hidden = true;
    document.body.style.overflow = '';
    clearTimeout(editorTimer);
    editor = null;
}

function openSourcePicker() {
    if (sourceList.length >= MAX_SOURCES) {
        showNotification(tf('src.tooMany', { n: MAX_SOURCES }));
        return;
    }
    editor = { kind: 'pick' };
    document.getElementById('sourceTitle').textContent = t('src.addTitle');
    document.getElementById('sourceBack').hidden = true;
    const body = document.getElementById('sourceBody');
    body.innerHTML = '<div class="type-grid">' + SOURCE_TYPES.map((type, index) => {
        const blocked = typeBlocked(type);
        return '<button type="button" class="type-card" data-type="' + type + '"' + (blocked ? ' disabled' : '') + '>'
            + '<span class="src-icon c' + (index + 1) + '" style="background-color:var(--sc)">' + sourceIcon(type) + '</span>'
            + '<span><b>' + escapeHtml(t('type.' + type)) + '</b><small>'
            + escapeHtml(blocked || t('type.' + type + '.desc')) + '</small></span></button>';
    }).join('') + '</div>'
        + '<p class="hint">' + escapeHtml(t('src.moreLater')) + '</p>';
    document.getElementById('sourceFoot').innerHTML = '<span class="hint">' + escapeHtml(t('src.pickHint'))
        + '</span><div class="acts"><button type="button" class="reset-btn" data-act="close">'
        + escapeHtml(t('btn.cancel')) + '</button></div>';
    showSourceModal();
}

function newSourceId() {
    let id;
    do {
        id = 's' + Math.random().toString(36).slice(2, 8);
    } while (sourceList.some(source => source.id === id));
    return id;
}

function sourceDefaults(type) {
    const year = new Date().getFullYear() - 1;
    return {
        album: { albums: [] },
        people: { people: [], match: 'any', exclude_people: [] },
        on_this_day: { window: 'day', years: 'all' },
        place: { countries: [], cities: [] },
        date_range: { start: year + '-01-01', end: year + '-12-31' },
        memories: {},
    }[type];
}

function startSource(type) {
    editor = {
        kind: 'source', editingId: null, clickOut: false, showUnnamed: false, result: null,
        draft: Object.assign({ id: newSourceId(), type: type, name: '', weight: 2, enabled: true }, sourceDefaults(type)),
    };
    renderEditor();
}

function editSource(id) {
    const source = sourceList.find(item => item.id === id);
    if (!source) {
        return;
    }
    editor = { kind: 'source', editingId: id, clickOut: false, showUnnamed: false, result: null, draft: cloneValue(source) };
    showSourceModal();
    renderEditor();
}

function editExcludedPeople() {
    editor = { kind: 'exclude', showUnnamed: false, draft: { people: excludedPeople.slice() } };
    showSourceModal();
    renderEditor();
}

// Whether every condition of the draft selects anything at all, as the server will check too
function draftReady(draft) {
    return sourceConditions(draft).every(conditionReady);
}

function conditionReady(condition) {
    switch (condition.type) {
        case 'album':
            return condition.albums.length > 0;
        case 'people':
            return condition.people.length > 0;
        case 'place':
            return condition.countries.length + condition.cities.length > 0;
        case 'date_range':
            return !!condition.start && !!condition.end && condition.start <= condition.end;
        default:
            return true;
    }
}

/*
 * The types a draft can still add as a further condition: each type once,
 * and memories never with this day in earlier years, which they are already
 */
function addableTypes(draft) {
    const used = sourceConditions(draft).map(condition => condition.type);
    return SOURCE_TYPES.filter(type => used.indexOf(type) === -1
        && !(type === 'memories' && used.indexOf('on_this_day') !== -1)
        && !(type === 'on_this_day' && used.indexOf('memories') !== -1));
}

// The condition a control in the editor belongs to: 0 is the source's own type, then the further ones
function conditionAt(element) {
    const holder = element.closest('[data-cond]');
    const index = holder ? Number(holder.dataset.cond) : 0;
    return index === 0 ? editor.draft : (editor.draft.also || [])[index - 1];
}

function typeBlocked(type) {
    return type === 'people' && peopleUnavailable() ? t('src.needPersonRead')
        : type === 'memories' && permissionMissing('memory.read') ? t('src.needMemoryRead') : '';
}

function radioRow(name, current, options) {
    return '<div class="segmented" role="radiogroup">' + options.map(([value, key]) =>
        '<label class="seg"><input type="radio" name="' + name + '" value="' + value + '"'
        + (String(current) === String(value) ? ' checked' : '') + '><span>' + escapeHtml(t(key)) + '</span></label>').join('')
        + '</div>';
}

function facesHtml(condition, excluding) {
    if (!lists.people) {
        return '<p class="hint">' + escapeHtml(t(peopleUnavailable() ? 'src.needPersonRead' : 'status.checking')) + '</p>';
    }
    const shown = lists.people.filter(person => person.named || editor.showUnnamed);
    const included = condition.people;
    const left = excluding ? [] : condition.exclude_people || [];
    return '<div class="faces" role="group">' + shown.map(person => {
        const state = included.indexOf(person.id) !== -1 ? (excluding ? 'out' : 'in')
            : left.indexOf(person.id) !== -1 ? 'out' : '';
        const label = person.count === null || person.count === undefined ? '' : tf('src.photos', { n: formatCount(person.count) });
        return '<button type="button" class="face" data-person="' + escapeHtml(person.id) + '" data-state="' + state + '"'
            + ' aria-pressed="' + (state !== '') + '" aria-label="' + escapeHtml(label || t('src.unnamedPerson')) + '">'
            + '<span class="ring"><img src="immich/people/' + encodeURIComponent(person.id) + '/thumbnail" alt="" loading="lazy"></span>'
            + '<span class="badge">' + (state === 'in' ? '✓' : '–') + '</span>'
            + '<span class="n">' + escapeHtml(label) + '</span></button>';
    }).join('') + '</div>'
        + (unnamedTotal ? '<label class="check"><input type="checkbox" data-act="unnamed"' + (editor.showUnnamed ? ' checked' : '')
            + '><span>' + escapeHtml(tf('src.showUnnamed', { n: unnamedTotal })) + '<small>'
            + escapeHtml(t('src.unnamedHint')) + '</small></span></label>' : '');
}

function chipsHtml(items, selected, attribute) {
    return '<div class="chips">' + items.map(item => '<button type="button" class="chip" ' + attribute + '="'
        + escapeHtml(item.value) + '" aria-pressed="' + (selected.indexOf(item.value) !== -1) + '">'
        + escapeHtml(item.label) + (item.count !== undefined ? ' <span class="n">' + escapeHtml(formatCount(item.count)) + '</span>' : '')
        + '</button>').join('') + '</div>';
}

function albumChipsHtml(condition) {
    return chipsHtml(lists.albums.map(album => ({ value: album.id, label: album.name, count: album.count })),
        condition.albums, 'data-album');
}

// The album buttons and the photo count of the open editor, after the list of albums changed
function renderEditorAlbums() {
    if (!editor || editor.kind !== 'source') {
        return;
    }
    document.querySelectorAll('#sourceBody [data-cond]').forEach(holder => {
        const condition = sourceConditions(editor.draft)[Number(holder.dataset.cond)];
        const chips = holder.querySelector('.chips');
        if (!condition || condition.type !== 'album' || !chips) {
            return;
        }
        const focused = chips.contains(document.activeElement) ? document.activeElement.dataset.album : null;
        chips.outerHTML = albumChipsHtml(condition);
        const again = Array.from(holder.querySelectorAll('[data-album]')).find(chip => chip.dataset.album === focused);
        if (again) {
            again.focus({ preventScroll: true });
        }
    });
    // Photos may have been added to an album already picked
    scheduleEditorPreview(0);
}

function renderEditor() {
    const draft = editor.draft;
    const excluding = editor.kind === 'exclude';
    document.getElementById('sourceTitle').textContent = excluding ? t('label.neverPeople')
        : (editor.editingId ? t('src.editTitle') : t('src.addTitle')) + ' · ' + t('type.' + draft.type);
    document.getElementById('sourceBack').hidden = excluding || !!editor.editingId;

    let html = '';
    if (excluding) {
        html = '<p class="hint">' + escapeHtml(t('src.neverPeopleHint')) + '</p>' + facesHtml(draft, true);
        if (!lists.people) {
            loadList('people').then(() => { if (editor) renderEditor(); }).catch(() => {});
        }
    } else {
        html = '<div class="cond-main" data-cond="0">' + conditionHtml(draft, 0) + '</div>'
            + furtherConditionsHtml(draft);
    }

    if (!excluding) {
        html += '<div class="result" id="edResult"></div>'
            + '<div class="row2"><div class="form-group"><span class="field-label">' + escapeHtml(t('label.weight')) + '</span>'
            + radioRow('ed-weight', draft.weight, [[1, 'weight.1'], [2, 'weight.2'], [3, 'weight.3']]) + '</div>'
            + '<div class="form-group"><label for="edName">' + escapeHtml(t('src.nickname')) + '</label>'
            + '<input type="text" id="edName" maxlength="40" value="' + escapeHtml(draft.name || '') + '" placeholder="'
            + escapeHtml(draftReady(draft) ? sourceLabel(Object.assign({}, draft, { name: '' })) : t('type.' + draft.type))
            + '"></div></div>';
    }
    document.getElementById('sourceBody').innerHTML = html;
    document.getElementById('sourceFoot').innerHTML = excluding
        ? '<span class="hint">' + escapeHtml(tf('src.chosen', { n: draft.people.length })) + '</span><div class="acts">'
            + '<button type="button" class="reset-btn" data-act="close">' + escapeHtml(t('btn.cancel')) + '</button>'
            + '<button type="button" data-act="save-exclude">' + escapeHtml(t('btn.done')) + '</button></div>'
        : '<span class="hint" id="edFootHint"></span><div class="acts">'
            + '<button type="button" class="reset-btn" data-act="close">' + escapeHtml(t('btn.cancel')) + '</button>'
            + '<button type="button" data-act="save-source" id="edSave">'
            + escapeHtml(t(editor.editingId ? 'btn.apply' : 'btn.addSource')) + '</button></div>';
    if (!excluding) {
        renderResult();
        scheduleEditorPreview(0);
    }
}

// What a list the controls need is loaded first; the editor is drawn again once it is in
function whenListed(name) {
    if (lists[name]) {
        return true;
    }
    loadList(name).then(() => { if (editor) renderEditor(); }).catch(() => {});
    return false;
}

/*
 * The controls of one condition. Its index (0 for the source's own type) keeps
 * the names of its radio buttons apart from another condition's.
 */
function conditionHtml(condition, index) {
    const checking = '<p class="hint">' + escapeHtml(t('status.checking')) + '</p>';
    switch (condition.type) {
        case 'album':
            if (!whenListed('albums')) {
                return checking;
            }
            return '<div class="form-group"><span class="field-label">' + escapeHtml(t('src.chooseAlbums')) + '</span>'
                + albumChipsHtml(condition)
                + '<p class="hint">' + escapeHtml(t('src.albumIdHint')) + '</p></div>';
        case 'people':
            whenListed('people');
            return '<div class="row2"><div class="form-group"><span class="field-label">' + escapeHtml(t('src.match')) + '</span>'
                + radioRow('ed-match-' + index, condition.match, [['any', 'src.matchAny'], ['all', 'src.matchAll']]) + '</div>'
                + '<div class="form-group"><span class="field-label">' + escapeHtml(t('src.clickDoes')) + '</span>'
                + radioRow('ed-click', editor.clickOut ? 'out' : 'in', [['in', 'src.clickIn'], ['out', 'src.clickOut']]) + '</div></div>'
                + facesHtml(condition, false);
        case 'on_this_day': {
            const today = new Date();
            return '<div class="row2"><div class="form-group"><span class="field-label">' + escapeHtml(t('src.window')) + '</span>'
                + radioRow('ed-window-' + index, condition.window, [['day', 'win.day'], ['week', 'win.week'], ['month', 'win.month']]) + '</div>'
                + '<div class="form-group"><span class="field-label">' + escapeHtml(t('src.years')) + '</span>'
                + radioRow('ed-years-' + index, condition.years, [['all', 'years.all'], ['10', 'years.10'], ['5', 'years.5']]) + '</div></div>'
                + '<p class="hint">' + escapeHtml(tf('src.onThisDayHint', {
                    date: String(today.getMonth() + 1).padStart(2, '0') + '-' + String(today.getDate()).padStart(2, '0'),
                })) + '</p>';
        }
        case 'place':
            if (!whenListed('places')) {
                return checking;
            }
            return '<div class="form-group"><span class="field-label">' + escapeHtml(t('src.countries')) + '</span>'
                + chipsHtml(lists.places.countries.map(name => ({ value: name, label: name })), condition.countries, 'data-country') + '</div>'
                + '<div class="form-group"><span class="field-label">' + escapeHtml(t('src.cities')) + '</span>'
                + chipsHtml(lists.places.cities.map(name => ({ value: name, label: name })), condition.cities, 'data-city')
                + '<p class="hint">' + escapeHtml(t('src.placeHint')) + '</p></div>';
        case 'date_range': {
            const year = new Date().getFullYear();
            return '<div class="form-group"><span class="field-label">' + escapeHtml(t('src.taken')) + '</span>'
                + '<div class="date-row"><input type="date" data-field="start" value="' + escapeHtml(condition.start) + '" aria-label="'
                + escapeHtml(t('src.from')) + '"><span class="hint">' + escapeHtml(t('time.to')) + '</span>'
                + '<input type="date" data-field="end" value="' + escapeHtml(condition.end) + '" aria-label="' + escapeHtml(t('src.until')) + '"></div></div>'
                + chipsHtml([year, year - 1, year - 2].map(value => ({ value: String(value), label: String(value) })), [], 'data-year');
        }
        case 'memories':
            return '<p class="hint">' + escapeHtml(t('src.memoriesHint')) + '</p>';
        default:
            return '';
    }
}

// The conditions a photo must meet as well, and buttons to add another
function furtherConditionsHtml(draft) {
    const extras = draft.also || [];
    const addable = addableTypes(draft);
    if (!extras.length && !addable.length) {
        return '';
    }
    return '<div class="also"><div class="also-head"><span class="field-label">' + escapeHtml(t('src.also')) + '</span>'
        + '<span class="hint">' + escapeHtml(t('src.alsoHint')) + '</span></div>'
        + extras.map((condition, index) => '<section class="cond" data-cond="' + (index + 1) + '">'
            + '<div class="cond-head"><span class="src-icon c' + (SOURCE_TYPES.indexOf(condition.type) + 1)
            + '" style="background-color:var(--sc)">' + sourceIcon(condition.type) + '</span>'
            + '<b>' + escapeHtml(t('type.' + condition.type)) + '</b>'
            + '<button type="button" class="icon-act" data-act="remove-cond" aria-label="' + escapeHtml(t('src.removeCondition'))
            + '" title="' + escapeHtml(t('src.removeCondition')) + '">'
            + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M6 6l12 12M18 6 6 18"/></svg>'
            + '</button></div>' + conditionHtml(condition, index + 1) + '</section>').join('')
        + (addable.length ? '<div class="chips cond-add">' + addable.map(type => {
            const blocked = typeBlocked(type);
            return '<button type="button" class="chip" data-add="' + type + '"' + (blocked ? ' disabled title="'
                + escapeHtml(blocked) + '"' : '') + '>+ ' + escapeHtml(t('type.' + type)) + '</button>';
        }).join('') + '</div>' : '')
        + '</div>';
}

/*
 * The live result while editing: how many photos the draft has, with six of
 * them, from the server with the shared settings as they stand on the page.
 */
let editorTimer = null;
let editorRound = 0;

function renderResult() {
    const box = document.getElementById('edResult');
    const save = document.getElementById('edSave');
    if (!box || !editor || editor.kind !== 'source') {
        return;
    }
    const ready = draftReady(editor.draft);
    const result = editor.result;
    if (!ready) {
        box.innerHTML = '<p class="hint">' + escapeHtml(t('src.chooseSomething')) + '</p>';
        if (save) {
            save.disabled = true;
        }
        return;
    }
    let html = '<div class="result-top"><span class="result-count">';
    if (!result) {
        html += '…';
    } else if (result === 'failed') {
        html += escapeHtml(t('src.countFailed'));
    } else {
        html += escapeHtml(tf('src.photos', { n: formatCount(result.count) })) + '<small>' + escapeHtml(t('src.matching')) + '</small>';
    }
    html += '</span>' + (result && result !== 'failed' ? '<button type="button" class="reset-btn small" data-act="resample">'
        + escapeHtml(t('src.resample')) + '</button>' : '') + '</div>';
    if (ready && result && result !== 'failed') {
        html += result.samples.length
            ? '<div class="thumbs">' + result.samples.map(id => '<img src="sources/thumbnail/' + encodeURIComponent(id)
                + '" alt="" loading="lazy">').join('') + '</div>'
            : '<p class="hint">' + escapeHtml(t('src.nothingMatches')) + '</p>';
    }
    box.innerHTML = html;
    const canSave = ready && result && result !== 'failed' && result.count > 0;
    if (save) {
        save.disabled = !canSave;
    }
    const footHint = document.getElementById('edFootHint');
    if (footHint) {
        footHint.textContent = ready && result && result !== 'failed' && !result.count ? t('src.needPhotos') : '';
    }
}

function scheduleEditorPreview(delay) {
    clearTimeout(editorTimer);
    if (!editor || editor.kind !== 'source' || !draftReady(editor.draft)) {
        renderResult();
        return;
    }
    editorTimer = setTimeout(() => {
        const round = ++editorRound;
        editor.result = null;
        renderResult();
        fetch('sources/preview', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ source: editor.draft, shared: sharedPayload() }),
            cache: 'no-store',
        })
            .then(response => response.ok ? response.json() : Promise.reject(new Error(response.status)))
            .then(payload => {
                if (editor && round === editorRound) {
                    editor.result = payload;
                    renderResult();
                }
            })
            .catch(() => {
                if (editor && round === editorRound) {
                    editor.result = 'failed';
                    renderResult();
                }
            });
    }, delay === undefined ? 350 : delay);
}

function toggled(list, value) {
    return list.indexOf(value) === -1 ? list.concat(value) : list.filter(item => item !== value);
}

function onEditorClick(event) {
    const target = event.target.closest('button');
    if (!target || !editor) {
        return;
    }
    const act = target.dataset.act;
    if (act === 'close') {
        closeSourceEditor();
        return;
    }
    if (target.dataset.type) {
        startSource(target.dataset.type);
        return;
    }
    const draft = editor.draft;
    if (act === 'save-exclude') {
        excludedPeople = draft.people.slice();
        closeSourceEditor();
        renderSources();
        settingsChanged();
        refreshCounts();
        return;
    }
    if (act === 'save-source') {
        if (!draftReady(draft)) {
            return;
        }
        const saved = cloneValue(draft);
        if (saved.also && !saved.also.length) {
            delete saved.also;
        }
        if (editor.editingId) {
            sourceList = sourceList.map(source => source.id === editor.editingId ? saved : source);
        } else {
            sourceList = sourceList.concat(saved);
        }
        closeSourceEditor();
        renderSources();
        settingsChanged();
        refreshCounts(0);
        showNotification(t('src.addedNotSaved'));
        return;
    }
    if (act === 'resample') {
        scheduleEditorPreview(0);
        return;
    }
    if (target.dataset.add) {
        draft.also = (draft.also || []).concat(Object.assign({ type: target.dataset.add }, sourceDefaults(target.dataset.add)));
        renderEditor();
        return;
    }
    if (act === 'remove-cond') {
        const holder = target.closest('[data-cond]');
        draft.also = (draft.also || []).filter((condition, index) => index + 1 !== Number(holder.dataset.cond));
        renderEditor();
        return;
    }
    if (editor.kind === 'exclude') {
        if (!target.dataset.person) {
            return;
        }
        draft.people = toggled(draft.people, target.dataset.person);
        renderEditor();
        return;
    }
    const condition = conditionAt(target);
    if (target.dataset.person) {
        const id = target.dataset.person;
        if (editor.clickOut) {
            condition.exclude_people = toggled(condition.exclude_people || [], id);
            condition.people = condition.people.filter(person => person !== id);
        } else {
            condition.people = toggled(condition.people, id);
            condition.exclude_people = (condition.exclude_people || []).filter(person => person !== id);
        }
    } else if (target.dataset.album) {
        condition.albums = toggled(condition.albums, target.dataset.album);
    } else if (target.dataset.country) {
        condition.countries = toggled(condition.countries, target.dataset.country);
    } else if (target.dataset.city) {
        condition.cities = toggled(condition.cities, target.dataset.city);
    } else if (target.dataset.year) {
        condition.start = target.dataset.year + '-01-01';
        condition.end = target.dataset.year + '-12-31';
    } else {
        return;
    }
    renderEditor();
}

function onEditorChange(event) {
    if (!editor) {
        return;
    }
    const target = event.target;
    const draft = editor.draft;
    if (target.dataset.act === 'unnamed') {
        editor.showUnnamed = target.checked;
        renderEditor();
        return;
    }
    // A condition's radio buttons are named after it: ed-match-0, ed-years-2
    const condition = conditionAt(target);
    switch ((target.name || '').replace(/-\d+$/, '')) {
        case 'ed-match':
            condition.match = target.value;
            break;
        case 'ed-click':
            editor.clickOut = target.value === 'out';
            return;
        case 'ed-window':
            condition.window = target.value;
            break;
        case 'ed-years':
            condition.years = target.value;
            break;
        case 'ed-weight':
            draft.weight = Number(target.value);
            return;
        default:
            if (target.dataset.field === 'start' || target.dataset.field === 'end') {
                condition[target.dataset.field] = target.value;
                renderResult();
                scheduleEditorPreview();
            }
            return;
    }
    scheduleEditorPreview();
}

function onEditorInput(event) {
    if (editor && event.target.id === 'edName') {
        editor.draft.name = event.target.value;
    }
}
