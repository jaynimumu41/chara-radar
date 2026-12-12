const BRAND_LABELS = { pokemon: 'Pokémon', miffy: 'Miffy' };
const BRAND_ORDER = Object.keys(BRAND_LABELS);
const COUNTRY_LABELS = { JP: '日本', TW: '台灣' };
const TYPE_LABELS = {
  popup: '快閃店', new_product: '商品資訊', campaign: '活動', store: '常設店',
  cafe: '主題餐飲', lottery: '抽籤', reservation: '預約'
};
const CITY_LABELS = {
  Tokyo: '東京', Osaka: '大阪', Kyoto: '京都', Fukuoka: '福岡', Nagoya: '名古屋',
  Nagasaki: '長崎', Saitama: '埼玉', Hokkaido: '北海道', Okinawa: '沖繩',
  Kanagawa: '神奈川', Hyogo: '兵庫', Hiroshima: '廣島', Mie: '三重',
  Miyagi: '宮城', Chiba: '千葉', Aomori: '青森', Akita: '秋田', Aichi: '愛知',
  Hyougo: '兵庫', Shizuoka: '靜岡', Ibaraki: '茨城', Tochigi: '栃木',
  Gunma: '群馬', Nara: '奈良', Shiga: '滋賀', Okayama: '岡山',
  Kumamoto: '熊本', Ishikawa: '石川', Niigata: '新潟', Nagano: '長野',
  Gifu: '岐阜', Kochi: '高知', Ehime: '愛媛', Yamaguchi: '山口',
  Wakayama: '和歌山', Fukushima: '福島', Kagoshima: '鹿兒島',
  Iwate: '岩手', Toyama: '富山', Fukui: '福井', Miyazaki: '宮崎',
  Chitose: '千歲', Kagawa: '香川', Kitakyushu: '北九州', Koshigaya: '越谷',
  Sapporo: '札幌', Sendai: '仙台',
  Yamanashi: '山梨', Taipei: '台北', NewTaipei: '新北', Taichung: '台中', Kaohsiung: '高雄',
  Tainan: '台南', Taoyuan: '桃園', Hsinchu: '新竹', Changhua: '彰化', Keelung: '基隆'
};

const DAY = 86400000;
const SAVED_KEY = 'kawaii-radar.saved-events.v1';
const DAY_FORMAT = Object.fromEntries([
  ['TW', 'Asia/Taipei'], ['JP', 'Asia/Tokyo']
].map(([country, timeZone]) => [country, new Intl.DateTimeFormat('en-CA', {
  timeZone, year: 'numeric', month: '2-digit', day: '2-digit'
})]));
const UPDATE_FORMAT = new Intl.DateTimeFormat('zh-TW', {
  timeZone: 'Asia/Taipei', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
});
const VIEWS = {
  events: ['角色活動情報', '寶可夢與米飛兔的快閃、門市新品和限定餐飲'],
  stores: ['常設店', '依品牌與地區查找寶可夢和米飛兔的官方據點'],
  saved: ['我的收藏', '回看想去的活動與門市販售情報']
};

const state = {
  view: 'events', brand: 'all', country: 'all', area: 'all',
  todayOnly: false, window: '', type: 'all', sort: 'recommended'
};
const feeds = { events: null, stores: null, updates: null };
let loading = false;
let calendar = {};
const saved = loadSaved();
const element = id => document.getElementById(id);
const HTML_ESCAPES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;' };

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, character => HTML_ESCAPES[character]);
}

function icon(name, className = 'ui-icon') {
  return `<svg class="${className}" aria-hidden="true"><use href="#icon-${name}"></use></svg>`;
}

function safeSourceUrl(value) {
  try {
    const url = new URL(value);
    return ['http:', 'https:'].includes(url.protocol) ? url.href : '';
  } catch {
    return '';
  }
}

function localDateKey(date, country) {
  const parts = Object.fromEntries(DAY_FORMAT[country].formatToParts(date).map(part => [part.type, part.value]));
  return `${parts.year}-${parts.month}-${parts.day}`;
}

function dayNumber(value) {
  return Date.parse(`${value}T00:00:00Z`) / DAY;
}

function venueDate(event) {
  return calendar[event.country] || calendar.TW;
}

function isActive(event) {
  return !event.endDate || event.endDate >= venueDate(event);
}

function eventStatus(event) {
  const date = venueDate(event);
  if (!isActive(event)) return { key: 'ended', label: '已結束' };
  if (event.startDate && event.startDate > date) {
    return { key: 'upcoming', label: event.type === 'new_product' ? '即將開賣' : '即將開始' };
  }
  if (event.startDate && event.endDate) {
    const days = dayNumber(event.endDate) - dayNumber(date);
    if (days <= 7) {
      const label = days === 0 ? '今天結束' : days === 1 ? '明天結束' : `剩 ${days} 天`;
      return { key: 'ending', label };
    }
    return { key: 'ongoing', label: '進行中' };
  }
  if (event.type === 'new_product' && event.startDate === date) return { key: 'today', label: '今天開賣' };
  return { key: '', label: '' };
}

function eventSortKey(event) {
  const start = event.startDate ? dayNumber(event.startDate) : null;
  const end = event.endDate ? dayNumber(event.endDate) : null;
  const status = eventStatus(event).key;
  if (status === 'ended') return [4, -(end ?? 0)];
  if (state.sort === 'recent') {
    return status === 'upcoming' ? [1, start] : [0, -(start ?? 0)];
  }
  if (state.sort === 'ending') return [0, end ?? Infinity, start ?? Infinity];
  if (status === 'ending') return [0, end];
  if (status === 'upcoming') return [1, start];
  return [2, -(start ?? 0)];
}

function compareEvents(a, b) {
  const aKey = eventSortKey(a);
  const bKey = eventSortKey(b);
  for (let index = 0; index < aKey.length; index += 1) {
    if (aKey[index] < bKey[index]) return -1;
    if (aKey[index] > bKey[index]) return 1;
  }
  return displayTitle(a).localeCompare(displayTitle(b), 'zh-TW');
}

function formatDate(value, showYear) {
  const [year, month, day] = value.split('-');
  const short = `${Number(month)}/${Number(day)}`;
  return showYear ? `${year}/${short}` : short;
}

function dateRange(event) {
  const { startDate: start, endDate: end } = event;
  if (!start && !end) return '日期待確認';
  const currentYear = venueDate(event).slice(0, 4);
  const showYear = [start, end].some(value => value && value.slice(0, 4) !== currentYear);
  if (start && end) {
    return start === end ? formatDate(start, showYear) : `${formatDate(start, showYear)} – ${formatDate(end, showYear)}`;
  }
  if (!start) return `至 ${formatDate(end, showYear)}`;
  return `${formatDate(start, showYear)}${event.type === 'new_product' ? ' 起販售' : ' 起'}`;
}

function displayTitle(event) {
  return event?.titleZh || '等待繁中整理';
}

function eventLocation(event) {
  const location = event?.locationNameZh || '';
  const city = CITY_LABELS[event?.city] || '';
  const normalized = text => text.replaceAll('臺', '台');
  if (city && !normalized(location).includes(normalized(city))) {
    return [city, location].filter(Boolean).join(' · ');
  }
  return location || '地點待確認';
}

function getTodayUpdateIds() {
  if (feeds.updates?.date !== calendar.TW || !Array.isArray(feeds.updates?.newEventIds)) return null;
  return new Set(feeds.updates.newEventIds);
}

function loadSaved() {
  try {
    const items = JSON.parse(localStorage.getItem(SAVED_KEY));
    return new Set(Array.isArray(items) ? items.filter(item => typeof item === 'string') : []);
  } catch {
    return new Set();
  }
}

function selectByRegion(item, ignoreBrand) {
  return (ignoreBrand || state.brand === 'all' || item.brand === state.brand)
    && (state.country === 'all' || item.country === state.country);
}

function filteredEvents({ ignoreBrand = false, ignoreToday = false } = {}) {
  const updateIds = getTodayUpdateIds();
  return (feeds.events || []).filter(event => {
    if (!selectByRegion(event, ignoreBrand)) return false;
    if (state.view === 'saved') return saved.has(event.id);
    if (!isActive(event)) return false;
    if (!ignoreToday && state.todayOnly && !updateIds?.has(event.id)) return false;
    if (state.type === 'limited' && !event.hasLimitedGoods) return false;
    if (state.type === 'booking' && !event.needReservation) return false;
    if (state.type in TYPE_LABELS && state.type !== event.type) return false;
    if (!state.window) return true;
    const status = eventStatus(event).key;
    return status === state.window || (state.window === 'ongoing' && status === 'ending');
  });
}

function storeRegion(store) {
  return (store.area || '').split(/[・·]/, 1)[0].trim();
}

function filteredStores({ ignoreBrand = false, ignoreArea = false } = {}) {
  return BRAND_ORDER.flatMap(brand => (feeds.stores?.[brand]?.groups || []).flatMap(group =>
    (group.stores || []).map(store => ({ ...store, brand, groupLabel: group.label }))
  )).filter(store => selectByRegion(store, ignoreBrand)
    && (ignoreArea || state.area === 'all' || storeRegion(store) === state.area));
}

function buttonState(button, selected) {
  button.classList.toggle('active', selected);
  button.setAttribute('aria-pressed', String(selected));
}

function syncSavedCount() {
  const count = (feeds.events || []).filter(event => saved.has(event.id)).length;
  const label = element('saved-count');
  label.hidden = count === 0;
  label.textContent = count;
}

function renderControls() {
  const stores = state.view === 'stores';
  const eventControls = state.view === 'events';
  document.querySelectorAll('[data-view]').forEach(button => buttonState(button, button.dataset.view === state.view));
  document.querySelectorAll('.brand-pill').forEach(button => buttonState(button, button.dataset.brand === state.brand));
  document.querySelectorAll('.country-pill').forEach(button => buttonState(button, button.dataset.country === state.country));
  document.querySelectorAll('[data-window]').forEach(button => buttonState(button, button.dataset.window === state.window));

  const [title, description] = VIEWS[state.view];
  element('page-title').textContent = title;
  element('page-description').textContent = description;
  element('event-quick-filters').hidden = !eventControls;
  element('event-selects').hidden = !eventControls;
  element('store-area-filter').hidden = !stores;
  element('workspace-toolbar').classList.toggle('single-row', state.view === 'saved');
  element('event-type').value = state.type;
  element('event-sort').value = state.sort;
  element('reset-filters').hidden = !hasActiveFilters();

  const pool = stores ? filteredStores({ ignoreBrand: true }) : filteredEvents({ ignoreBrand: true });
  const counts = Object.fromEntries(BRAND_ORDER.map(brand => [brand, 0]));
  pool.forEach(item => { counts[item.brand] += 1; });
  element('brand-count-all').textContent = loading ? '' : pool.length;
  BRAND_ORDER.forEach(brand => { element(`brand-count-${brand}`).textContent = loading ? '' : counts[brand]; });

  if (eventControls) {
    const updateIds = getTodayUpdateIds();
    const todayButton = element('filter-today');
    todayButton.disabled = !updateIds;
    todayButton.querySelector('span').textContent = updateIds || loading ? '今日新增' : '今日更新待同步';
    buttonState(todayButton, state.todayOnly);
    const count = element('today-filter-count');
    count.hidden = !updateIds;
    if (updateIds) count.textContent = filteredEvents({ ignoreToday: true }).filter(event => updateIds.has(event.id)).length;
  }
  if (stores) {
    const regions = [...new Set(filteredStores({ ignoreArea: true }).map(storeRegion).filter(Boolean))];
    regions.sort((a, b) => a.localeCompare(b, 'zh-TW'));
    const area = element('store-area');
    area.replaceChildren(new Option('全部所在地', 'all'), ...regions.map(region => new Option(region, region)));
    area.value = state.area;
  }
  syncSavedCount();
}

function hasActiveFilters() {
  return state.brand !== 'all' || state.country !== 'all'
    || (state.view === 'stores' && state.area !== 'all')
    || (state.view === 'events' && (state.todayOnly || state.window || state.type !== 'all' || state.sort !== 'recommended'));
}

function renderBadges(event, grouped = false) {
  const type = grouped ? '系列活動' : TYPE_LABELS[event.type] || '活動';
  const badges = [
    `<span class="badge badge-brand-${event.brand}">${BRAND_LABELS[event.brand]}</span>`,
    `<span class="badge badge-type">${type}</span>`
  ];
  if (COUNTRY_LABELS[event.country]) badges.push(`<span class="badge badge-country">${COUNTRY_LABELS[event.country]}</span>`);
  return badges.join('');
}

function bookmarkButton(event) {
  const isSaved = saved.has(event.id);
  return `<button type="button" class="bookmark-button" data-save-id="${escapeHtml(event.id)}"
    aria-pressed="${isSaved}" aria-label="收藏：${escapeHtml(displayTitle(event))}"
    title="${isSaved ? '移除收藏' : '加入收藏'}">${icon('bookmark')}</button>`;
}

function renderStatus(event) {
  const status = eventStatus(event);
  return status.label ? `<span class="card-status" data-state="${status.key}">${status.label}</span>` : '';
}

function renderFacts(event) {
  return `<div class="card-facts">
    <div class="card-fact">${icon('calendar')}<span>${escapeHtml(dateRange(event))}</span></div>
    <div class="card-fact">${icon('map-pin')}<span>${escapeHtml(eventLocation(event))}</span></div>
  </div>`;
}

function renderTags(event) {
  const generic = new Set([
    '寶可夢', 'pokemon', 'pokémon', '米飛兔', 'miffy', '日本', '台灣', '臺灣',
    '新品', '新商品', '門市新品', '日本門市新品', '快閃', '快閃店', 'popup', '活動',
    COUNTRY_LABELS[event.country], CITY_LABELS[event.city], TYPE_LABELS[event.type],
    event.needReservation ? '需預約' : ''
  ]);
  const tags = Array.isArray(event.tags) ? event.tags.filter(tag => typeof tag === 'string' && tag.trim()) : [];
  const specific = [...new Set(tags)].filter(tag => !generic.has(tag.toLowerCase())).slice(0, 2);
  if (event.needReservation) specific.unshift('需預約');
  return `<div class="tags">${specific.map(tag => `<span class="tag">${escapeHtml(tag)}</span>`).join('')}</div>`;
}

function sourceLink(event) {
  const url = safeSourceUrl(event.sourceUrl);
  if (!url) return '';
  const label = ['official_site', 'official_social'].includes(event.sourceType) ? '官方公告' : '查看來源';
  return `<a class="btn-source" href="${escapeHtml(url)}" target="_blank" rel="noopener">${label}${icon('external-link')}</a>`;
}

function renderSummary(event, className) {
  return event.summaryZh ? `<p class="${className}">${escapeHtml(event.summaryZh)}</p>` : '';
}

function renderGroupChild(event) {
  return `<div class="group-child" data-id="${escapeHtml(event.id)}">
    <div class="group-child-head"><h4 class="group-child-title">${escapeHtml(displayTitle(event))}</h4>${bookmarkButton(event)}</div>
    ${renderFacts(event)}
    ${renderSummary(event, 'group-child-summary')}
    <div class="card-footer">${renderTags(event)}${sourceLink(event)}</div>
  </div>`;
}

function renderEventGroup(parent, children, openGroups) {
  return `<details class="event-group" data-group-id="${escapeHtml(parent.id)}"${openGroups.has(parent.id) ? ' open' : ''}>
    <summary class="event-group-summary"><span>${children.length} 筆相關情報</span>${icon('chevron-down')}</summary>
    <div class="group-children">${children.map(renderGroupChild).join('')}</div>
  </details>`;
}

function renderCard(event, children, openGroups) {
  return `<article class="card" data-brand="${event.brand}" data-id="${escapeHtml(event.id)}">
    <div class="card-header">
      <div class="badges">${renderBadges(event, children.length > 0)}</div>
      ${bookmarkButton(event)}
    </div>
    <h3 class="card-title">${escapeHtml(displayTitle(event))}</h3>
    ${renderStatus(event)}
    ${renderFacts(event)}
    ${renderSummary(event, 'card-desc')}
    ${children.length ? renderEventGroup(event, children, openGroups) : ''}
    <div class="card-footer">${renderTags(event)}${sourceLink(event)}</div>
  </article>`;
}

function buildEventUnits(sorted) {
  const visible = new Map(sorted.map(event => [event.id, event]));
  const childrenByParent = new Map();
  sorted.forEach(event => {
    if (!visible.has(event.parentEventId) || event.parentEventId === event.id) return;
    if (!childrenByParent.has(event.parentEventId)) childrenByParent.set(event.parentEventId, []);
    childrenByParent.get(event.parentEventId).push(event);
  });
  return sorted.filter(event => !visible.has(event.parentEventId) || childrenByParent.has(event.id))
    .map(event => ({ event, children: childrenByParent.get(event.id) || [] }));
}

function renderEmpty({ label, message = '', symbol = 'search', action = '', actionLabel = '' }) {
  return `<div class="no-results">
    ${icon(symbol, 'ui-icon empty-icon')}
    <strong>${escapeHtml(label)}</strong>
    ${message ? `<span>${escapeHtml(message)}</span>` : ''}
    ${action ? `<button class="reset-button" type="button" data-action="${action}">${actionLabel}</button>` : ''}
  </div>`;
}

function renderEvents() {
  const grid = element('events-grid');
  if (loading || !feeds.events) {
    element('events-count').textContent = loading ? '情報載入中' : '情報暫時無法載入';
    grid.innerHTML = loading ? '<p class="grid-msg">正在讀取活動情報…</p>' : renderEmpty({
      label: '活動情報暫時無法載入', symbol: 'rotate-ccw', action: 'retry', actionLabel: '重新載入'
    });
    return;
  }

  const items = filteredEvents().sort(compareEvents);
  const savedView = state.view === 'saved';
  element('events-count').textContent = `${items.length} 筆${savedView ? '收藏' : state.todayOnly ? '今日新增' : '情報'}`;
  if (!items.length) {
    const filtered = hasActiveFilters();
    grid.innerHTML = renderEmpty({
      label: filtered ? '找不到符合條件的情報' : savedView ? '還沒有收藏的情報' : '目前沒有可瀏覽的情報',
      message: !filtered && savedView ? '點按活動卡片上的書籤，就能在這裡快速找到它。' : '',
      symbol: savedView && !filtered ? 'bookmark' : 'search',
      action: filtered ? 'reset' : savedView ? 'view-events' : '',
      actionLabel: filtered ? '清除篩選' : '瀏覽活動'
    });
    return;
  }

  const openGroups = new Set([...grid.querySelectorAll('.event-group[open]')].map(group => group.dataset.groupId));
  grid.innerHTML = buildEventUnits(items).map(({ event, children }) => renderCard(event, children, openGroups)).join('');
}

function renderStore(store) {
  const query = [COUNTRY_LABELS[store.country], store.area, store.officialName || store.name].filter(Boolean).join(' ');
  const mapUrl = `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(query)}`;
  const area = [COUNTRY_LABELS[store.country], store.area].filter(Boolean).join(' · ');
  const opening = store.opening ? `<span class="store-open">${escapeHtml(store.opening)} 開幕</span>` : '';
  return `<div class="store-item">
    <div class="store-item-copy"><span class="store-name">${escapeHtml(store.name)}${opening}</span>
    <span class="store-area">${escapeHtml(area)}</span></div>
    <a class="store-map" href="${escapeHtml(mapUrl)}" target="_blank" rel="noopener" aria-label="在地圖搜尋：${escapeHtml(store.name)}">
      ${icon('map-pin')}<span>地圖搜尋</span></a>
  </div>`;
}

function renderBrandStores(brand, items) {
  const groups = new Map();
  items.forEach(store => {
    if (!groups.has(store.groupLabel)) groups.set(store.groupLabel, []);
    groups.get(store.groupLabel).push(store);
  });
  return `<section class="store-section" data-brand="${brand}">
    <header class="store-brand-head"><h3 class="store-brand-title">${BRAND_LABELS[brand]}</h3><span class="store-total">${items.length} 間</span></header>
    <div class="store-groups">${[...groups].map(([label, stores]) => `
      <div class="store-group">
        <h4 class="store-group-label">${escapeHtml(label)}</h4>
        <div class="store-items">${stores.map(renderStore).join('')}</div>
      </div>`).join('')}</div>
  </section>`;
}

function renderStoreLinks(brand) {
  const data = feeds.stores[brand];
  const links = (data.links || []).flatMap(link => {
    const url = safeSourceUrl(link.url);
    return url ? [`<a class="btn-source" href="${escapeHtml(url)}" target="_blank" rel="noopener">${escapeHtml(link.label)}${icon('external-link')}</a>`] : [];
  });
  if (!links.length) return '';
  return `<section class="store-section" data-brand="${brand}">
    <header class="store-brand-head"><h3 class="store-brand-title">${BRAND_LABELS[brand]}</h3></header>
    ${data.note ? `<p class="store-note">${escapeHtml(data.note)}</p>` : ''}
    <div class="store-links">${links.join('')}</div>
  </section>`;
}

function renderStores() {
  const wrap = element('stores-wrap');
  if (loading || !feeds.stores) {
    element('events-count').textContent = loading ? '常設店載入中' : '常設店暫時無法載入';
    wrap.innerHTML = loading ? '<p class="grid-msg">正在讀取常設店…</p>' : renderEmpty({
      label: '常設店暫時無法載入', symbol: 'rotate-ccw', action: 'retry', actionLabel: '重新載入'
    });
    return;
  }
  const stores = filteredStores();
  const sections = BRAND_ORDER.map(brand => {
    const items = stores.filter(store => store.brand === brand);
    if (items.length) return renderBrandStores(brand, items);
    const inScope = (state.brand === 'all' || state.brand === brand) && state.country === 'all' && state.area === 'all';
    return inScope && feeds.stores[brand]?.linksOnly ? renderStoreLinks(brand) : '';
  }).join('');
  element('events-count').textContent = !stores.length && sections ? '官方店鋪連結' : `${stores.length} 間常設店`;
  wrap.innerHTML = sections || renderEmpty({
    label: '找不到符合條件的常設店', symbol: 'building', action: 'reset', actionLabel: '清除篩選'
  });
}

function renderHome() {
  const now = new Date();
  calendar = { TW: localDateKey(now, 'TW'), JP: localDateKey(now, 'JP') };
  if (!getTodayUpdateIds()) state.todayOnly = false;
  const stores = state.view === 'stores';
  element('events-grid').hidden = stores;
  element('stores-wrap').hidden = !stores;
  renderControls();
  if (stores) renderStores();
  else renderEvents();
}

function renderSystemHealth(health, updatedAt) {
  const label = element('last-updated');
  const status = label.closest('.sync-status');
  const alert = element('system-health-alert');
  const updated = new Date(updatedAt || NaN);
  const hasTimestamp = !Number.isNaN(updated.getTime());
  status.classList.toggle('is-unknown', !hasTimestamp);
  label.textContent = hasTimestamp ? `更新 ${UPDATE_FORMAT.format(updated)}` : '更新時間未提供';
  if (hasTimestamp) status.setAttribute('title', '台灣時間');
  else status.removeAttribute('title');

  const stale = hasTimestamp && Date.now() - updated.getTime() > 30 * 60 * 60 * 1000;
  const metrics = health?.metrics;
  const failed = health?.status === 'failed';
  const partial = Boolean(metrics?.rssSourceFailureCount || metrics?.structuredSourceFailureCount
    || metrics?.translationPendingCount || metrics?.mediaTranslationPendingCount || metrics?.agentCandidateCount
    || metrics?.pendingArticleCount || metrics?.rateLimited || metrics?.aiUnavailable);
  status.classList.toggle('is-stale', stale || failed);
  status.classList.toggle('is-limited', partial || health?.status === 'limited');
  if (hasTimestamp && partial) label.textContent = `部分更新 ${UPDATE_FORMAT.format(updated)}`;
  if (hasTimestamp && health?.status === 'limited' && !partial) {
    status.setAttribute('title', '台灣時間。這次同步有重試紀錄，公開情報已核對。');
  }
  alert.hidden = !stale && !failed && !partial;
  element('system-health-message').textContent = failed
    ? '最近一次同步未完成，目前顯示上一版已核對的情報。'
    : stale ? '距離上次成功同步已超過一天，目前顯示上一版情報。'
      : partial ? '部分來源會在下次同步補查，目前顯示已核對的情報。' : '';
}

async function loadData() {
  if (loading) return;
  loading = true;
  renderHome();
  const bust = Date.now();
  const paths = ['events', 'stores', 'today_updates', 'last_updated', 'health'];
  const results = await Promise.allSettled(paths.map(async path => {
    const response = await fetch(`data/${path}.json?v=${bust}`, { cache: 'no-store' });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response.json();
  }));
  const [events, stores, updates, lastUpdated, health] = results.map(result => result.status === 'fulfilled' ? result.value : null);
  feeds.events = Array.isArray(events) ? events.filter(event => event?.id && BRAND_ORDER.includes(event.brand)) : null;
  feeds.stores = stores && typeof stores === 'object' && !Array.isArray(stores) ? stores : null;
  feeds.updates = updates;
  const types = new Set((feeds.events || []).map(event => event.type));
  const typeSelect = element('event-type');
  const fallbacks = ['store', 'lottery', 'reservation'];
  fallbacks.forEach(type => {
    if (types.has(type) && !typeSelect.querySelector(`option[value="${type}"]`)) {
      typeSelect.add(new Option(TYPE_LABELS[type], type));
    }
  });
  if ((feeds.events || []).some(event => event.needReservation) && !typeSelect.querySelector('option[value="booking"]')) {
    typeSelect.add(new Option('需要預約', 'booking'));
  }
  loading = false;
  renderSystemHealth(health, lastUpdated?.updatedAt);
  renderHome();
}

function resetFilters() {
  state.brand = 'all';
  state.country = 'all';
  if (state.view === 'stores') state.area = 'all';
  if (state.view === 'events') Object.assign(state, { todayOnly: false, window: '', type: 'all', sort: 'recommended' });
  renderHome();
  document.querySelector('.brand-pill[data-brand="all"]').focus();
}

function changeView(view) {
  state.view = view;
  renderHome();
  window.scrollTo({ top: 0 });
}

function toggleSaved(button) {
  const event = feeds.events?.find(item => item.id === button.dataset.saveId);
  if (!event) return;
  const selected = !saved.has(event.id);
  if (selected) saved.add(event.id);
  else saved.delete(event.id);

  let message = `${selected ? '已收藏' : '已移除收藏'}：${displayTitle(event)}`;
  try {
    localStorage.setItem(SAVED_KEY, JSON.stringify([...saved]));
  } catch {
    message = '已在目前頁面更新收藏，瀏覽器尚未儲存。';
  }

  if (state.view === 'saved') {
    const buttons = [...element('events-grid').querySelectorAll('.bookmark-button')];
    const position = buttons.indexOf(button);
    renderHome();
    const remaining = [...element('events-grid').querySelectorAll('.bookmark-button')];
    const next = remaining[Math.min(position, remaining.length - 1)] || document.querySelector('[data-view="saved"]');
    next.focus();
  } else {
    button.setAttribute('aria-pressed', String(selected));
    button.title = selected ? '移除收藏' : '加入收藏';
    syncSavedCount();
  }
  element('feedback').textContent = message;
}

function init() {
  document.querySelector('.app-brand').addEventListener('click', event => {
    event.preventDefault();
    changeView('events');
  });
  document.querySelectorAll('[data-view]').forEach(button => {
    button.addEventListener('click', () => changeView(button.dataset.view));
  });
  document.querySelectorAll('.brand-pill').forEach(button => button.addEventListener('click', () => {
    state.brand = state.brand === button.dataset.brand ? 'all' : button.dataset.brand;
    state.area = 'all';
    renderHome();
  }));
  document.querySelectorAll('.country-pill').forEach(button => button.addEventListener('click', () => {
    state.country = button.dataset.country;
    state.area = 'all';
    renderHome();
  }));
  document.querySelectorAll('[data-window]').forEach(button => button.addEventListener('click', () => {
    state.window = state.window === button.dataset.window ? '' : button.dataset.window;
    renderHome();
  }));
  element('filter-today').addEventListener('click', () => {
    state.todayOnly = !state.todayOnly;
    renderHome();
  });
  for (const [id, key] of [['event-type', 'type'], ['event-sort', 'sort'], ['store-area', 'area']]) {
    element(id).addEventListener('change', event => {
      state[key] = event.target.value;
      renderHome();
    });
  }
  element('reset-filters').addEventListener('click', resetFilters);
  element('workspace').addEventListener('click', event => {
    const button = event.target.closest('button');
    if (button?.dataset.saveId) toggleSaved(button);
    if (button?.dataset.action === 'reset') resetFilters();
    if (button?.dataset.action === 'retry') loadData();
    if (button?.dataset.action === 'view-events') changeView('events');
  });
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'visible') return;
    const now = new Date();
    if (localDateKey(now, 'TW') !== calendar.TW || localDateKey(now, 'JP') !== calendar.JP) renderHome();
  });
  loadData();
}

document.addEventListener('DOMContentLoaded', init);
