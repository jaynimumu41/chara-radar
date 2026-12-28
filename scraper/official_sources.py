"""官方／權威來源直抓（分階段建立）。

用意：額度有限，先抓「一定正確」的官方來源，再用 Google News 補官方沒寫的。
這些來源回傳的 item 格式與 scrape.fetch_rss 相同（title/link/pubDate/description/source），
link 已是真實 URL（非 Google News 加密網址），直接流進 scrape.extract_event 既有流程
（AI 萃取 + 連結驗證 + 可信網域日期補抓）。

目前已接：
  - PR TIMES 關鍵字搜尋（官方新聞稿，網域 prtimes.jp 屬可信，日期可靠）
之後可再加：品牌官網活動頁、場館活動頁…（一個來源驗證對了再加一個）。
"""
import re
import time
import json
import html as html_lib
from html.parser import HTMLParser
from datetime import datetime, timezone, timedelta
from email.utils import format_datetime
from urllib.parse import urljoin

import requests
from active_brands import ACTIVE_BRANDS
from verify_links import (  # 抓頁；被 bot 防護擋住時自動改用 reader 代理硬取
    _is_unusable_reader_page,
    _polite_wait,
    fetch_html,
)

# 每品牌在 PR TIMES 用的關鍵字（日文官方名稱命中率最高）+ 標題須含的關聯字
PRTIMES_KEYWORD = {
    "miffy":    "ミッフィー",
    "pokemon":  "ポケモンセンター",
}
TITLE_MUST_INCLUDE = {
    "miffy":    ["ミッフィー", "miffy"],
    "pokemon":  ["ポケモン", "pokemon"],
}

_REL_DATE = re.compile(r"（(20\d{2})年(\d{1,2})月(\d{1,2})日")


def _norm(s: str) -> str:
    return re.sub(r"[^0-9a-zA-Z一-龥ぁ-んァ-ンー]+", "", (s or "").lower())


def _release_pubdate(html: str) -> str:
    """從 PR TIMES og:description「（2026年5月20日 10時00分）」取發稿日，回 RFC2822；失敗回 ''。"""
    m = _REL_DATE.search(html)
    if not m:
        return ""
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        dt = datetime(y, mo, d, tzinfo=timezone(timedelta(hours=9)))  # JST
        return format_datetime(dt)
    except ValueError:
        return ""


def _og(html: str, prop: str) -> str:
    m = re.search(rf'<meta property="og:{prop}" content="([^"]*)"', html)
    return m.group(1).strip() if m else ""


def fetch_prtimes(brand: str, limit: int = 8) -> list[dict]:
    """抓 PR TIMES 該品牌關鍵字下的官方新聞稿，回傳 item 清單（題材篩選交給後續 AI）。"""
    kw = PRTIMES_KEYWORD.get(brand)
    if not kw:
        return []
    list_html = fetch_html("https://prtimes.jp/topics/keywords/" + requests.utils.quote(kw))
    if not list_html:
        print(f"    ⚠️  PR TIMES 列表抓取失敗（直連＋代理都不行）")
        return []

    ids = list(dict.fromkeys(re.findall(r"/main/html/rd/p/(\d+\.\d+)\.html", list_html)))
    must = TITLE_MUST_INCLUDE.get(brand, [])
    items: list[dict] = []
    for rid in ids:
        if len(items) >= limit:
            break
        url = f"https://prtimes.jp/main/html/rd/p/{rid}.html"
        h = fetch_html(url)
        if not h:
            continue
        title = _og(h, "title")
        if not title:
            continue
        # 事前關聯過濾：標題沒提到本品牌就跳過，省 AI 額度
        if must and not any(k.lower() in title.lower() for k in must):
            continue
        items.append({
            "title": title,
            "link": url,                       # 已是真實 URL（prtimes.jp 可信）
            "pubDate": _release_pubdate(h),
            "description": _og(h, "description")[:300],
            "source": "PR TIMES",
        })
        time.sleep(0.5)
    return items


# ─────────────────────────────────────────────────────────────────────────────
# 結構化官方排程頁 → 直接產生「成品情報」（零 AI／零 Gemini 額度）
# 這類官方頁已把「會場＋確切日期」列好，用 regex 解析 + 中文模板即可生成 events，
# 不需經過 Gemini 萃取。回傳的是「最終 event dict」（非待萃取 item），由 scrape 直接併入。
# ─────────────────────────────────────────────────────────────────────────────
import hashlib
from datetime import date

READER = "https://r.jina.ai/"
TAIPEI_TZ = timezone(timedelta(hours=8))


def _today_date():
    return datetime.now(TAIPEI_TZ).date()


def _today_iso():
    return _today_date().isoformat()


def _stable_id(prefix: str, key: str) -> str:
    return f"{prefix}-{hashlib.md5(key.encode('utf-8')).hexdigest()[:6]}"


class _VisibleTextParser(HTMLParser):
    """Extract visible text without pulling in Next.js scripts or CSS."""
    def __init__(self):
        super().__init__()
        self._skip = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "svg"):
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "svg") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip and data.strip():
            self.parts.append(data.strip())


class _TableCellTextParser(HTMLParser):
    """Collect table-cell text while preserving each venue/date row boundary."""
    def __init__(self):
        super().__init__()
        self._depth = 0
        self._parts: list[str] = []
        self.cells: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "td":
            if self._depth == 0:
                self._parts = []
            self._depth += 1
        elif tag.lower() == "br" and self._depth:
            self._parts.append(" ")

    def handle_endtag(self, tag):
        if tag.lower() != "td" or not self._depth:
            return
        self._depth -= 1
        if self._depth == 0:
            text = re.sub(r"\s+", " ", html_lib.unescape(" ".join(self._parts))).strip()
            if text:
                self.cells.append(text)

    def handle_data(self, data):
        if self._depth and data.strip():
            self._parts.append(data.strip())


def _visible_text(html_text: str) -> str:
    parser = _VisibleTextParser()
    parser.feed(html_text or "")
    return re.sub(r"\s+", " ", html_lib.unescape(" ".join(parser.parts))).strip()


def _table_cell_texts(html_text: str) -> list[str]:
    parser = _TableCellTextParser()
    parser.feed(html_text or "")
    return parser.cells


def _proxy_markdown(url: str, *, fresh: bool = False) -> str:
    """用 reader 代理取頁面 markdown（官方站常擋 bot）。失敗回 ''。"""
    targets: list[tuple[str, bool]] = []
    if fresh:
        separator = "&" if "?" in url else "?"
        targets.append((
            url + separator + "chara_radar="
            + datetime.now(timezone.utc).strftime("%Y%m%d%H"),
            True,
        ))
    # Preserve the reader's canonical cache.  For protected official sites it
    # can be valid even while a forced refresh only captures the challenge.
    targets.append((url, False))
    for attempt, (target, no_cache) in enumerate(dict.fromkeys(targets)):
        try:
            reader_url = READER + target
            _polite_wait(reader_url)
            headers = {"User-Agent": HEADERS_UA}
            if no_cache:
                headers["X-No-Cache"] = "true"
            r = requests.get(
                reader_url,
                headers=headers,
                timeout=70,
            )
            if r.status_code == 200 and r.text.strip() and not _is_unusable_reader_page(r.text):
                return r.text
        except Exception:
            pass
        if attempt < len(targets) - 1:
            time.sleep(2 * (attempt + 1))
    return ""


HEADERS_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

_CHIIKAWA_PUS = "https://chiikawa-info.jp/pus.html"
_CHIIKAWA_BABY = "https://chiikawa-info.jp/ckbaby.html"
_CHIIKAWA_POCKET = "https://chiikawa-info.jp/ck_pocket.html"
_CHIIKAWA_POCKET_TOUR_PR = "https://prtimes.jp/main/html/rd/p/000000049.000156996.html"
_CHIIKAWA_SUSHI = "https://chiikawa-info.jp/ck_sushi.html"
CHIIKAWA_KYOTO_POPUP_URL = "https://chiikawa-info.jp/p26/pus_ktsc/index.html"
CHIIKAWA_KYOTO_SUSHI_URL = f"{_CHIIKAWA_SUSHI}#kyoto_tk-2026-12-23"
_CHIIKAWA_KYOTO_POPUP_DATES = ("2026-12-23", "2027-01-06")
_CHIIKAWA_PARK_HALLOWEEN = "https://chiikawapark-tokyo.jp/news/9lofnm5f5wy/"
_CHIIKAWA_PARK_WINTER_GIFT = "https://chiikawapark-tokyo.jp/news/3d0vlu8v1egb/"
_CHIIKAWA_INFO_TOP = "https://chiikawa-info.jp/"
_CHIIKAWA_MOGUMOGU_CASTELLA = "https://www.chiikawamogumogu.jp/stores/castella/"
_CHIIKAWA_MOVIE_GOODS = "https://chiikawa-info.jp/p26/ck_movie/index.html"
_CHIIKAWA_MOVIE_POPUP = "https://chiikawa-info.jp/p26/mck_scpus/index.html"
# 解析：### [ちいかわPOP UP STORE <會場>](https://chiikawa-info.jp/p26/.../index.html)  2026年6月5日(金)～6月22日(月)  <會場詳址>
_PUS_ROW = re.compile(
    r"\[ちいかわPOP ?UP ?STORE\s*([^\]]+?)\]"
    r"\((https://chiikawa-info\.jp/p26/[^)]+)\)\s*"
    r"(20\d\d)年(\d{1,2})月(\d{1,2})日[^〜～]*?[〜～]\s*"
    r"(?:(20\d\d)年)?(\d{1,2})月(\d{1,2})日(?:\([^)]*\))?\s*"
    r"([^\n\[]{0,60})"     # 會場詳址（日期後那段，含縣市/樓層）
)
_PUS_DETAIL_URL_RE = re.compile(
    r"(?:(?:https://chiikawa-info\.jp/)?p26/pus_[^)\s\"'<>]+/index\.html)",
    re.I,
)
_PUS_DETAIL_TITLE_RE = re.compile(
    r"ちいかわPOP\s*UP\s*STORE\s+(.+?)\s*[（(]"
    r"(20\d{2})[年/](\d{1,2})[月/](\d{1,2})日?(?:\([^)]*\))?\s*[〜～~-]\s*"
    r"(?:(20\d{2})[年/])?(\d{1,2})[月/](\d{1,2})日?(?:\([^)]*\))?",
    re.I,
)
_CHIIKAWA_CAMPAIGN_ROW = re.compile(
    r"\[([^\]]*?POP\s*UP\s*(?:SHOP|STORE)[^\]]*?)\]"
    r"\((https://chiikawa-info\.jp/[^)]+)\)\s*"
    r"(20\d\d)年(\d{1,2})月(\d{1,2})日[^〜～]*?[〜～]\s*"
    r"(?:(20\d\d)年)?(\d{1,2})月(\d{1,2})日(?:\([^)]*\))?\s*"
    r"([^\n\[]{0,100})",
    re.I,
)
_CHIIKAWA_CAMPAIGN_CARD = re.compile(
    r"<article[^>]*>[\s\S]*?<h3[^>]*>[\s\S]*?"
    r"<a[^>]+href=[\"']([^\"']+)[\"'][^>]*>([\s\S]*?)</a>[\s\S]*?</h3>"
    r"[\s\S]*?<p[^>]+class=[\"'][^\"']*setumei[^\"']*[\"'][^>]*>([\s\S]*?)</p>",
    re.I,
)
_CHIIKAWA_SUSHI_ROW = re.compile(
    r"\[([^\]]*?ちいかわ寿司\s*POP\s*UP\s*STORE[^\]]*?)\]"
    r"\((https://chiikawa-info\.jp/p26/muchauma-chiikawasushi/([^/]+)/index\.html)\)\s*"
    r"(20\d\d)年(\d{1,2})月(\d{1,2})日[^〜～]*?[〜～]\s*"
    r"(?:(20\d\d)年)?(\d{1,2})月(\d{1,2})日(?:\([^)]*\))?\s*"
    r"([^\n\[]{0,140})",
    re.I,
)

_CHIIKAWA_OTARU_CASTELLA = re.compile(
    r"ちいかわベビーカステラ[\s\S]{0,600}?"
    r"(20\d\d)年(\d{1,2})月(\d{1,2})日(?:\([^)]*\))?[〜～]\s*"
    r"ちいかわもぐもぐ本舗\s*小樽店にオープン"
)
_MOVIE_POPUP_LINK_ROW = re.compile(
    r"\[([^\]]+?)\]\((https?://[^)]+)\)\s*"
    r"(20\d\d)年(\d{1,2})月(\d{1,2})日(?:\([^)]*\))?[〜～]\s*"
    r"(?:(20\d\d)年)?(\d{1,2})月(\d{1,2})日",
    re.S,
)
_MOVIE_POPUP_PLAIN_ROW = re.compile(
    r"(華山1914文創園區\s*藝術西街)\s*"
    r"(20\d\d)年(\d{1,2})月(\d{1,2})日(?:\([^)]*\))?[〜～]\s*"
    r"(?:(20\d\d)年)?(\d{1,2})月(\d{1,2})日",
    re.S,
)
_MOVIE_POPUP_CELL_ROW = re.compile(
    r"^(.+?)\s+"
    r"(20\d\d)年(\d{1,2})月(\d{1,2})日(?:\([^)]*\))?[〜～]\s*"
    r"(?:(20\d\d)年)?(\d{1,2})月(\d{1,2})日(?:\([^)]*\))?$",
    re.S,
)
_JP_DATE_RANGE = (
    r"(20\d\d)年(\d{1,2})月(\d{1,2})日(?:\([^)]*\))?[〜～]\s*"
    r"(?:(20\d\d)年)?(\d{1,2})月(\d{1,2})日(?:\([^)]*\))?"
)
_MOVIE_GOODS_TOHO = re.compile(
    rf"映画ちいかわ\s*POPUP\s*in\s*TOHOシネマズ[\s\S]{{0,120}}?＜\s*{_JP_DATE_RANGE}\s*＞",
    re.S,
)
_MOVIE_GOODS_FUJI = re.compile(
    rf"フジテレビ\s*グッズ取扱い店舗[\s\S]{{0,120}}?＜\s*{_JP_DATE_RANGE}\s*＞",
    re.S,
)


def _event_source_fragment(*parts: str) -> str:
    text = "|".join(p for p in parts if p)
    return hashlib.md5(text.encode("utf-8")).hexdigest()[:8]


def _date_range_to_iso(sy, sm, sd, ey, em, ed) -> tuple[str, str]:
    sy, sm, sd, em, ed = int(sy), int(sm), int(sd), int(em), int(ed)
    ey = int(ey) if ey else (sy + 1 if em < sm else sy)
    return f"{sy:04d}-{sm:02d}-{sd:02d}", f"{ey:04d}-{em:02d}-{ed:02d}"


def _document_title(page_text: str) -> str:
    for pattern in (
        r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:title["\']',
        r"<title[^>]*>([\s\S]*?)</title>",
        r"(?m)^Title:\s*(.+)$",
    ):
        match = re.search(pattern, page_text or "", re.I)
        if match:
            return re.sub(r"\s+", " ", html_lib.unescape(match.group(1))).strip()
    return ""


def _chiikawa_popup_detail_fields(page_text: str) -> tuple[str, str, str] | None:
    """Read venue and date range from image-only POP UP pages' document title."""
    match = _PUS_DETAIL_TITLE_RE.search(_document_title(page_text))
    if not match:
        return None
    venue, sy, sm, sd, ey, em, ed = match.groups()
    start, end = _date_range_to_iso(sy, sm, sd, ey, em, ed)
    return re.sub(r"\s+", " ", venue).strip(), start, end


def _chiikawa_popup_detail_urls(page_text: str) -> list[str]:
    return list(dict.fromkeys(
        urljoin(_CHIIKAWA_INFO_TOP, html_lib.unescape(raw))
        for raw in _PUS_DETAIL_URL_RE.findall(page_text or "")
    ))


_CHIIKAWA_POPUP_OVERRIDES = {
    "/p26/pus_smtk/": {
        "venue": "新光三越台北信義新天地",
        "location": "新光三越台北信義新天地 A9 9F 宴會展演館",
        "city": "Taipei",
        "country": "TW",
    },
}

_TAIWAN_CITIES = {"Taipei", "NewTaipei", "Taichung", "Tainan", "Kaohsiung", "Taoyuan", "Hsinchu", "Changhua"}


def _chiikawa_popup_event(
    venue: str,
    url: str,
    start: str,
    end: str,
    *,
    location: str = "",
    correct_city=None,
) -> dict:
    today = _today_iso()
    override = next(
        (values for marker, values in _CHIIKAWA_POPUP_OVERRIDES.items() if marker in url),
        None,
    )
    if override:
        venue = override["venue"]
        location = override["location"]
    location = location if len(location) >= len(venue) else venue
    city = override["city"] if override else (
        correct_city(location, venue) if correct_city else None
    )
    country = override["country"] if override else (
        "TW" if city in _TAIWAN_CITIES else "JP"
    )
    country_tag = "台灣" if country == "TW" else "日本"
    return {
        "brand": "chiikawa",
        "title": f"吉伊卡哇 POP UP STORE {venue}",
        "type": "popup", "country": country, "city": city or "",
        "locationName": location,
        "startDate": start, "endDate": end,
        "summaryZh": f"吉伊卡哇快閃店於{venue}期間限定登場，販售豐富的限定周邊商品。",
        "needReservation": False, "hasLimitedGoods": True,
        "tags": ["吉伊卡哇", "快閃店", country_tag, "限定周邊"],
        "id": _stable_id("ch", url),
        "sourceType": "official_site", "createdAt": today,
        "sourceTitle": f"ちいかわPOP UP STORE {venue}({start}～{end}) - ちいかわ公式",
        "sourceUrl": url,
    }


def _chiikawa_popup_events_from_text(
    md: str,
    correct_city=None,
    *,
    today: str | None = None,
) -> list[dict]:
    """Parse current Chiikawa POP UP STORE rows from official markdown."""
    today = today or _today_iso()
    out, seen = [], set()
    for m in _PUS_ROW.finditer(md):
        venue, url, sy, sm, sd, ey, em, ed, addr = m.groups()
        venue = re.sub(r"\s+", " ", venue).strip()
        addr = re.sub(r"\s+", " ", addr or "").strip()
        if "【終了】" in venue or url in seen:
            continue
        sy, sm, sd, em, ed = int(sy), int(sm), int(sd), int(em), int(ed)
        ey = int(ey) if ey else (sy + 1 if em < sm else sy)  # 結束月<開始月→跨年
        start = f"{sy:04d}-{sm:02d}-{sd:02d}"
        end = f"{ey:04d}-{em:02d}-{ed:02d}"
        if end < today:          # 已過期不收
            continue
        seen.add(url)
        out.append(_chiikawa_popup_event(
            venue, url, start, end, location=addr, correct_city=correct_city))
    return out


CLINIC_BASE = "https://chiikawa-info.jp/p26/chiikawaclinic/"
CLINIC_VENUES = {"tokyo": "Tokyo", "ginza": "Tokyo", "nagoya": "Nagoya",
                 "umeda": "Osaka", "hiroshima": "Hiroshima", "sapporo": "Sapporo",
                 "sendai": "Sendai", "kumamoto": "Kumamoto", "kazan": "Taipei"}


def _clinic_event(page: str, slug: str, *, today: str | None = None) -> dict | None:
    """Read the bounded venue metadata, never lottery dates or image filenames."""
    if slug not in CLINIC_VENUES:
        return None
    description = re.search(r'<meta name="description" content="([^"]+)"', page or "")
    if not description:
        return None
    match = re.fullmatch(r'(20\d{2})/(\d{1,2})/(\d{1,2})\([^)]*\)～(?:(20\d{2})/)?(\d{1,2})/(\d{1,2})\([^)]*\)(.+?)にて「ちいかわクリニック[^」]*」.*', description[1])
    if not match:
        return None
    y, m, d, ey, em, ed, venue = match.groups()
    try:
        start = datetime(int(y), int(m), int(d)).date().isoformat()
        end = datetime(int(ey or y), int(em), int(ed)).date().isoformat()
    except ValueError:
        return None
    today = today or _today_iso()
    if end < start or end < today:
        return None
    child_url = CLINIC_BASE + slug + ".html"
    source_url = CLINIC_BASE + "index.html#" + slug
    return dict(brand="chiikawa", title="吉伊卡哇診所 POP UP STORE " + venue,
                type="popup", country="TW" if slug == "kazan" else "JP",
                city=CLINIC_VENUES[slug], locationName=venue, startDate=start, endDate=end,
                summaryZh=f"吉伊卡哇診所主題周邊於{venue}期間限定販售。",
                needReservation=False, hasLimitedGoods=True, tags=["吉伊卡哇", "期間限定店"],
                id=_stable_id("ch", child_url), sourceType="official_site",
                createdAt=today,
                sourceUrl=source_url, sourceTitle=html_lib.unescape(re.search(r'<title>(.*?)</title>', page)[1]))


def fetch_chiikawa_clinic() -> list[dict]:
    index = fetch_html(CLINIC_BASE + "index.html") or ""
    out = []
    for slug in CLINIC_VENUES:
        if f'"{slug}.html"' not in index:
            continue
        event = _clinic_event(fetch_html(CLINIC_BASE + slug + ".html") or "", slug)
        if event:
            out.append(event)
    return out


def fetch_chiikawa_popups(correct_city=None) -> list[dict]:
    """解析吉伊卡哇官方 pus.html，回傳「現行（未過期）」POP UP STORE 的成品情報清單。
    零 Gemini。correct_city(可選)＝scrape.correct_city，用來判城市。"""
    md = _proxy_markdown(_CHIIKAWA_PUS, fresh=True) or fetch_html(_CHIIKAWA_PUS)
    if not md:
        print("    ⚠️  吉伊卡哇 pus.html 抓取失敗（直連＋代理都不行）")
        return []
    events = _chiikawa_popup_events_from_text(md, correct_city=correct_city)
    seen = {event["sourceUrl"] for event in events}
    # New image-only p26 pages can appear on the homepage before pus.html is
    # updated. Discover both surfaces so the official detail page is enough to
    # publish a complete, dated venue record.
    homepage = (
        _proxy_markdown(_CHIIKAWA_INFO_TOP, fresh=True)
        or fetch_html(_CHIIKAWA_INFO_TOP)
        or ""
    )
    detail_urls = list(dict.fromkeys(
        _chiikawa_popup_detail_urls(md) + _chiikawa_popup_detail_urls(homepage)
    ))
    for url in detail_urls:
        if url in seen:
            continue
        fields = _chiikawa_popup_detail_fields(fetch_html(url))
        if not fields:
            continue
        venue, start, end = fields
        if end < _today_iso():
            continue
        events.append(_chiikawa_popup_event(
            venue, url, start, end, correct_city=correct_city))
        seen.add(url)
    return events


def _chiikawa_campaign_events_from_text(md: str, campaign: str,
                                         correct_city=None,
                                         today: str | None = None) -> list[dict]:
    """Parse venue-specific Baby/Pocket popup rows from official index pages."""
    today = today or _today_iso()
    out: list[dict] = []
    seen: set[str] = set()
    rows = [match.groups() for match in _CHIIKAWA_CAMPAIGN_ROW.finditer(md or "")]
    for href, raw_title, raw_detail in _CHIIKAWA_CAMPAIGN_CARD.findall(md or ""):
        detail = _plain_text(raw_detail)
        date_match = re.search(
            r"(20\d\d)年(\d{1,2})月(\d{1,2})日[^〜～]*?[〜～]\s*"
            r"(?:(20\d\d)年)?(\d{1,2})月(\d{1,2})日(?:\([^)]*\))?",
            detail,
        )
        if not date_match:
            continue
        location = detail[date_match.end():].strip()
        rows.append((_plain_text(raw_title), urljoin(_CHIIKAWA_INFO_TOP, href),
                     *date_match.groups(), location))
    for raw_title, url, sy, sm, sd, ey, em, ed, location in rows:
        title = re.sub(r"\s+", " ", raw_title).strip()
        if "終了" in title or url in seen:
            continue
        start, end = _date_range_to_iso(sy, sm, sd, ey, em, ed)
        if end < today:
            continue
        location = re.sub(r"\s+", " ", location or "").strip()
        venue = re.sub(
            r"^(?:Chiikawa Baby|ちいかわぽけっと)\s*(?:mini\s*)?"
            r"POP\s*UP\s*(?:SHOP|STORE)\s*(?:in\s*)?",
            "", title, flags=re.I,
        ).strip() or location
        city = correct_city(location, venue, title) if correct_city else ""
        is_baby = campaign == "baby"
        display = (
            f"Chiikawa Baby POP UP SHOP {venue}"
            if is_baby else f"吉伊卡哇 Pocket mini POP UP STORE {venue}"
        )
        out.append({
            "brand": "chiikawa",
            "title": display,
            "type": "popup",
            "country": "TW" if city in {"Taipei", "Taichung", "Tainan", "Kaohsiung", "Taoyuan"} else "JP",
            "city": city or "",
            "locationName": location or venue,
            "startDate": start,
            "endDate": end,
            "summaryZh": f"{title}於{location or venue}期間限定登場，販售活動紀念與限定周邊商品。",
            "needReservation": False,
            "hasLimitedGoods": True,
            "tags": ["吉伊卡哇", "Chiikawa Baby" if is_baby else "Chiikawa Pocket", "快閃店"],
            "id": _stable_id("ch", url),
            "sourceType": "official_site",
            "createdAt": _today_iso(),
            "sourceTitle": f"{title} ({start}～{end}) - ちいかわ公式",
            "sourceUrl": url,
        })
        seen.add(url)
    return out


def fetch_chiikawa_campaign_popups(correct_city=None) -> list[dict]:
    """Fetch current Chiikawa Baby and Chiikawa Pocket physical popups."""
    out: list[dict] = []
    for url, campaign in ((_CHIIKAWA_BABY, "baby"), (_CHIIKAWA_POCKET, "pocket")):
        md = _proxy_markdown(url, fresh=True) or _proxy_markdown(url) or fetch_html(url)
        if not md:
            print(f"    ⚠️  吉伊卡哇活動排程抓取失敗：{url}")
            continue
        out.extend(_chiikawa_campaign_events_from_text(
            md, campaign, correct_city=correct_city))
    # The Pocket tour on the index carries an open-ended nationwide date.
    # Its image-only brand pages are often inaccessible to the scraper. The
    # organizer's release has a bounded, text schedule for every physical venue.
    out.extend(_chiikawa_pocket_tour_events_from_text(
        _page_text(_CHIIKAWA_POCKET_TOUR_PR, max_bytes=1000000)))
    return out


_POCKET_TOUR_CITIES = {
    "東京": "Tokyo", "仙台": "Sendai", "大阪": "Osaka",
    "名古屋": "Nagoya", "福岡": "Fukuoka",
}
_POCKET_TOUR_ROW = re.compile(
    r"[＜<]([^<＜>＞]+)[＞>]\s*"
    r"(20\d{2})年(\d{1,2})月(\d{1,2})日[（(][^）)]+[）)]\s*[〜～]\s*"
    r"(?:(20\d{2})年)?(\d{1,2})月(\d{1,2})日[（(][^）)]+[）)]\s*"
    r"\d{1,2}:\d{2}\s*[〜～]\s*\d{1,2}:\d{2}\s+"
    r"([^<＜>＞]+)"
)


def _chiikawa_pocket_tour_events_from_text(text: str, *, today: str | None = None) -> list[dict]:
    today = today or _today_iso()
    body = _plain_text(text)
    header = re.search(r"全国(\d+)箇所で『ちいかわぽけっと\s*POP UP STORE』を開催", body)
    section = body.partition("開催期間・場所")[2].partition("※販売商品")[0]
    rows = _POCKET_TOUR_ROW.findall(section)
    if not header or len(rows) != int(header[1]):
        return []
    events = []
    for label, sy, sm, sd, ey, em, ed, venue in rows:
        city = _POCKET_TOUR_CITIES.get(label)
        if not city:
            return []
        start, end = _date_range_to_iso(sy, sm, sd, ey, em, ed)
        try:
            if date.fromisoformat(start) > date.fromisoformat(end):
                return []
        except ValueError:
            return []
        if end < today:
            continue
        venue = venue.strip()
        source_url = f"{_CHIIKAWA_POCKET_TOUR_PR}#venue-{city.lower()}"
        events.append({
            "brand": "chiikawa", "title": f"吉伊卡哇袋著走第5彈快閃店 {venue}",
            "type": "popup", "country": "JP", "city": city,
            "locationName": venue, "startDate": start, "endDate": end,
            "summaryZh": "吉伊卡哇袋著走第五彈快閃店販售白雪公主、馬戲團與野餐主題周邊。",
            "needReservation": True, "hasLimitedGoods": True,
            "tags": ["吉伊卡哇", "吉伊卡哇袋著走", "快閃店"],
            "id": _stable_id("ch", source_url), "sourceType": "official_social",
            "createdAt": today,
            "sourceTitle": f"ちいかわぽけっと POP UP STORE 第5弾 {label}（{start}～{end}） - アプリボット",
            "sourceUrl": source_url,
        })
    return events


def _chiikawa_sushi_events_from_text(md: str, correct_city=None,
                                      today: str | None = None) -> list[dict]:
    """Parse active venue rows from the official Chiikawa Sushi index."""
    today = today or _today_iso()
    out: list[dict] = []
    # Keep the already-published random ID while migrating this record from a
    # secondary article to the structured official index. New venues use a
    # deterministic ID derived from their official child URL.
    legacy_ids = {("new_chitose", "2026-11-27"): "ch-2fc781"}
    for match in _CHIIKAWA_SUSHI_ROW.finditer(md or ""):
        title, child_url, slug, sy, sm, sd, ey, em, ed, raw_location = match.groups()
        title = re.sub(r"\s+", " ", title).strip()
        if "終了" in title:
            continue
        start, end = _date_range_to_iso(sy, sm, sd, ey, em, ed)
        if end < today:
            continue
        venue = re.sub(
            r"^.*?ちいかわ寿司\s*POP\s*UP\s*STORE\s*", "", title, flags=re.I
        ).strip()
        location = re.sub(r"(?:にて)?開催[！!]?$", "", raw_location.strip()).strip()
        city = correct_city(location, venue, title) if correct_city else ""
        city = {"new_chitose": "Chitose"}.get(slug, city)
        out.append({
            "brand": "chiikawa",
            "title": f"吉伊卡哇壽司快閃店 {venue}",
            "type": "popup",
            "country": "TW" if city in _TAIWAN_CITIES else "JP",
            "city": city or "",
            "locationName": location or venue,
            "startDate": start,
            "endDate": end,
            "summaryZh": f"吉伊卡哇壽司主題快閃店於{location or venue}販售活動紀念與限定周邊商品。",
            "needReservation": False,
            "hasLimitedGoods": True,
            "tags": ["吉伊卡哇", "壽司", "快閃店", "限定商品"],
            "id": legacy_ids.get(
                (slug, start), _stable_id("ch", f"{child_url}|{start}")
            ),
            "sourceType": "official_site",
            "createdAt": _today_iso(),
            "sourceTitle": f"{title}（{start}～{end}） - ちいかわ公式",
            "sourceUrl": f"{_CHIIKAWA_SUSHI}#{slug}-{start}",
        })
    return out


def fetch_chiikawa_sushi_popups(correct_city=None) -> list[dict]:
    """Fetch current Chiikawa Sushi popups from the official aggregate page."""
    md = (
        _proxy_markdown(_CHIIKAWA_SUSHI, fresh=True)
        or _proxy_markdown(_CHIIKAWA_SUSHI)
        or fetch_html(_CHIIKAWA_SUSHI)
    )
    if not md:
        raise RuntimeError(f"吉伊卡哇壽司排程抓取失敗：{_CHIIKAWA_SUSHI}")
    if not _CHIIKAWA_SUSHI_ROW.search(md):
        raise RuntimeError(
            f"吉伊卡哇壽司排程未解析到任何場次列：{_CHIIKAWA_SUSHI}"
        )
    return _chiikawa_sushi_events_from_text(md, correct_city=correct_city)


def is_chiikawa_kyoto_combined_popup(event: dict) -> bool:
    return (
        event.get("sourceUrl") == CHIIKAWA_KYOTO_SUSHI_URL
        and (event.get("startDate"), event.get("endDate")) == _CHIIKAWA_KYOTO_POPUP_DATES
    )


def coalesce_chiikawa_official_popups(events: list[dict]) -> list[dict]:
    """Use the sushi listing for the two official pages that share one Kyoto hall."""
    if not any(is_chiikawa_kyoto_combined_popup(event) for event in events):
        return events
    return [
        event for event in events
        if not (
            event.get("sourceUrl") == CHIIKAWA_KYOTO_POPUP_URL
            and (event.get("startDate"), event.get("endDate")) == _CHIIKAWA_KYOTO_POPUP_DATES
        )
    ]


def _chiikawa_park_halloween_event_from_text(
    text: str,
    correct_city=None,
    *,
    today: str | None = None,
) -> dict | None:
    if "ちいかわパーク" not in text or "ハロウィ" not in text:
        return None
    match = re.search(_JP_DATE_RANGE, text)
    if not match:
        return None
    start, end = _date_range_to_iso(*match.groups())
    if end < (today or _today_iso()):
        return None
    location = "ちいかわパーク（東京・池袋）"
    city = correct_city(location, "池袋") if correct_city else "Tokyo"
    return {
        "brand": "chiikawa",
        "title": "吉伊卡哇 Park Halloween 秋季限定活動",
        "type": "campaign",
        "country": "JP",
        "city": city or "Tokyo",
        "locationName": location,
        "startDate": start,
        "endDate": end,
        "summaryZh": "東京池袋的吉伊卡哇 Park 推出 Halloween 限定裝飾、見面活動與園區限定商品，商品數量有限。",
        "needReservation": True,
        "hasLimitedGoods": True,
        "tags": ["吉伊卡哇", "Halloween", "池袋", "限定活動", "限定商品"],
        "id": _stable_id("ch", _CHIIKAWA_PARK_HALLOWEEN),
        "sourceType": "official_site",
        "createdAt": _today_iso(),
        "sourceTitle": "ちいかわパークがハロウィーンに染まる 秋の限定企画 - ちいかわパーク",
        "sourceUrl": _CHIIKAWA_PARK_HALLOWEEN,
    }


def _chiikawa_park_winter_gift_event_from_text(
    text: str, correct_city=None, *, today: str | None = None,
) -> dict | None:
    # The official page lists a shorter greeting promotion and a separate
    # apparel launch. Only the physical purchase gift sets this event's dates.
    purchase = re.search(
        r"「ちいかわパーク」にて、?\s*1会計につき、?\s*税込10,000円以上"
        r".{0,140}?全身ぬいぐるみバッジ",
        text, re.S,
    )
    if not purchase:
        return None
    gift_details = text[purchase.end():]
    first = re.search(rf"前半[】〗\]\s]*{_JP_DATE_RANGE}", gift_details)
    second = re.search(rf"後半[】〗\]\s]*{_JP_DATE_RANGE}", gift_details)
    if not first or not second:
        return None
    start, first_end = _date_range_to_iso(*first.groups())
    second_start, end = _date_range_to_iso(*second.groups())
    if not (start <= first_end < second_start <= end) or end < (today or _today_iso()):
        return None
    location = "ちいかわパーク（東京・池袋 サンシャインシティ アネックス 1F）"
    city = correct_city(location, "池袋") if correct_city else "Tokyo"
    return {
        "id": _stable_id("ch", _CHIIKAWA_PARK_WINTER_GIFT),
        "brand": "chiikawa",
        "title": "ちいかわパーク フラッグなみんなの全身ぬいぐるみバッジ 購入特典",
        "type": "campaign",
        "country": "JP",
        "city": city or "Tokyo",
        "locationName": location,
        "startDate": start,
        "endDate": end,
        "needReservation": True,
        "hasLimitedGoods": True,
        "sourceType": "official_site",
        "createdAt": _today_iso(),
        "sourceTitle": "12月26日(土)より開催 グリーティングエリアに新キャラクターが登場！ - ちいかわパーク",
        "sourceUrl": _CHIIKAWA_PARK_WINTER_GIFT,
    }


def fetch_chiikawa_park_events(correct_city=None) -> list[dict]:
    sources = (
        (_CHIIKAWA_PARK_HALLOWEEN, _chiikawa_park_halloween_event_from_text),
        (_CHIIKAWA_PARK_WINTER_GIFT, _chiikawa_park_winter_gift_event_from_text),
    )
    events = []
    for url, parse in sources:
        page = fetch_html(url) or _proxy_markdown(url)
        if not page:
            print(f"    ⚠️  ちいかわパーク官方活動頁抓取失敗：{url}")
            continue
        event = parse(_visible_text(page), correct_city=correct_city)
        if event:
            events.append(event)
    return events


def _chiikawa_otaru_castella_event(info_text: str, shop_text: str, correct_city=None) -> dict | None:
    combined = "\n".join(t for t in (info_text, shop_text) if t)
    m = _CHIIKAWA_OTARU_CASTELLA.search(combined)
    if not m:
        return None
    if "小樽" not in combined or "ちいかわベビーカステラ" not in combined:
        return None
    if not any(k in combined for k in ("オリジナルグッズ", "グッズのご紹介", "GOODS")):
        return None

    sy, sm, sd = (int(x) for x in m.groups())
    start = f"{sy:04d}-{sm:02d}-{sd:02d}"
    address = "北海道小樽市堺町6-1" if ("堺町6-1" in combined) else "北海道・小樽"
    city = correct_city(address, "小樽", "北海道") if correct_city else ""
    need_reservation = ("事前予約" in combined) or ("入店予約" in combined)

    return {
        "brand": "chiikawa",
        "title": "吉伊卡哇 小樽店 ちいかわベビーカステラ",
        "type": "store", "country": "JP", "city": city or "",
        "locationName": f"ちいかわベビーカステラ（{address}）",
        "startDate": start, "endDate": "",
        "summaryZh": "ちいかわもぐもぐ本舗的小樽店「ちいかわベビーカステラ」將開幕，販售店內現烤 Baby Castella、限定餐飲與原創周邊商品。",
        "needReservation": need_reservation, "hasLimitedGoods": True,
        "tags": ["吉伊卡哇", "小樽", "常設店", "限定餐飲", "限定周邊"],
        "id": _stable_id("ch", _CHIIKAWA_MOGUMOGU_CASTELLA + start),
        "sourceType": "official_site", "createdAt": _today_iso(),
        "sourceTitle": "7月に北海道・小樽にオープン！テイクアウトショップ「ちいかわベビーカステラ」フードメニュー、グッズのご紹介 - ちいかわもぐもぐ本舗",
        "sourceUrl": _CHIIKAWA_MOGUMOGU_CASTELLA,
    }


def _chiikawa_kyoto_castella_event(shop_text: str) -> dict | None:
    # Scope the opening date to Kyoto's access card, never Otaru or reservation dates.
    match = re.search(r"ちいかわベビーカステラ\s*京都錦店\s*[（(]\s*(20\d{2})年(\d{1,2})月(\d{1,2})日OPEN[）)]", shop_text)
    if not match or "京都府京都市中京区鍛冶屋町205番地" not in shop_text:
        return None
    if not any(word in shop_text for word in ("オリジナルグッズ", "GOODS")):
        return None
    year, month, day = map(int, match.groups())
    start = f"{year:04d}-{month:02d}-{day:02d}"
    return {
        "brand": "chiikawa", "title": "吉伊卡哇京都錦店 Baby Castella 開幕",
        "type": "store", "country": "JP", "city": "Kyoto",
        "locationName": "ちいかわベビーカステラ 京都錦店（京都府京都市中京区鍛冶屋町205番地）",
        "startDate": start, "endDate": "",
        "summaryZh": "京都錦市場新店販售現烤 Baby Castella 與店頭限定原創周邊；入店預約方式依官方公告。",
        "needReservation": "入店予約" in shop_text, "hasLimitedGoods": True,
        "tags": ["吉伊卡哇", "京都", "常設店", "限定周邊"],
        "id": _stable_id("ch", _CHIIKAWA_MOGUMOGU_CASTELLA + "kyoto-nishiki" + start),
        "sourceType": "official_site", "createdAt": _today_iso(),
        "sourceTitle": "ちいかわベビーカステラ 京都錦店 NEW OPEN！ - ちいかわもぐもぐ本舗",
        "sourceUrl": _CHIIKAWA_MOGUMOGU_CASTELLA,
    }


def fetch_chiikawa_mogumogu(correct_city=None) -> list[dict]:
    """解析ちいかわインフォ首頁與もぐもぐ本舗店鋪頁，抓常設店／限定餐飲／原創周邊情報。"""
    info_page = _page_text(_CHIIKAWA_INFO_TOP)
    shop_page = _page_text(_CHIIKAWA_MOGUMOGU_CASTELLA)
    if not info_page and not shop_page:
        print("    ⚠️  吉伊卡哇もぐもぐ本舗頁抓取失敗（直連＋代理都不行）")
        return []

    info_text = _visible_text(info_page) if "<" in info_page else info_page
    shop_text = _visible_text(shop_page) if "<" in shop_page else shop_page
    event = _chiikawa_otaru_castella_event(info_text, shop_text, correct_city=correct_city)
    if not event:
        print("    ⚠️  吉伊卡哇もぐもぐ本舗頁可達，但目前版型無法解析")
    kyoto = _chiikawa_kyoto_castella_event(shop_text)
    return [row for row in (event, kyoto) if row]


def _chiikawa_movie_popup_events_from_text(
    md: str,
    correct_city=None,
    *,
    today: str | None = None,
) -> list[dict]:
    today = today or _today_iso()
    out, seen = [], set()

    def add_event(venue: str, start: str, end: str, venue_url: str = ""):
        venue_clean = re.sub(r"\s+", " ", venue or "").strip()
        if not venue_clean:
            return
        key = f"{venue_clean}|{start}|{end}"
        if key in seen or end < today:
            return
        seen.add(key)
        city = correct_city(venue_clean) if correct_city else ""
        fragment = _event_source_fragment(venue_clean, start, end)
        is_tw = "華山" in venue_clean or "文創" in venue_clean
        out.append({
            "brand": "chiikawa",
            "title": f"電影吉伊卡哇 POP UP STORE {venue_clean.split()[0]}",
            "type": "popup", "country": "TW" if is_tw else "JP", "city": city or "",
            "locationName": venue_clean,
            "startDate": start, "endDate": end,
            "summaryZh": f"「映画ちいかわ 人魚の島のひみつ」POP UP STORE 於{venue_clean}期間限定登場，販售電影相關限定周邊商品。",
            "needReservation": False, "hasLimitedGoods": True,
            "tags": ["吉伊卡哇", "電影", "快閃店", "限定周邊"],
            "id": _stable_id("ch", f"{_CHIIKAWA_MOVIE_POPUP}|{key}"),
            "sourceType": "official_site", "createdAt": today,
            "sourceTitle": f"映画ちいかわ 人魚の島のひみつ POP UP STORE {venue_clean}({start}～{end}) - ちいかわ公式",
            "sourceUrl": f"{_CHIIKAWA_MOVIE_POPUP}#{fragment}",
        })

    for m in _MOVIE_POPUP_LINK_ROW.finditer(md or ""):
        venue, venue_url, sy, sm, sd, ey, em, ed = m.groups()
        sy, sm, sd, em, ed = int(sy), int(sm), int(sd), int(em), int(ed)
        ey = int(ey) if ey else (sy + 1 if em < sm else sy)
        add_event(venue, f"{sy:04d}-{sm:02d}-{sd:02d}", f"{ey:04d}-{em:02d}-{ed:02d}", venue_url)

    for m in _MOVIE_POPUP_PLAIN_ROW.finditer(md or ""):
        venue, sy, sm, sd, ey, em, ed = m.groups()
        sy, sm, sd, em, ed = int(sy), int(sm), int(sd), int(em), int(ed)
        ey = int(ey) if ey else (sy + 1 if em < sm else sy)
        add_event(venue, f"{sy:04d}-{sm:02d}-{sd:02d}", f"{ey:04d}-{em:02d}-{ed:02d}")

    for cell in _table_cell_texts(md or ""):
        m = _MOVIE_POPUP_CELL_ROW.match(cell)
        if not m:
            continue
        venue, sy, sm, sd, ey, em, ed = m.groups()
        sy, sm, sd, em, ed = int(sy), int(sm), int(sd), int(em), int(ed)
        ey = int(ey) if ey else (sy + 1 if em < sm else sy)
        add_event(venue, f"{sy:04d}-{sm:02d}-{sd:02d}", f"{ey:04d}-{em:02d}-{ed:02d}")

    return out


def _chiikawa_movie_goods_events_from_text(
    md: str,
    correct_city=None,
    *,
    today: str | None = None,
) -> list[dict]:
    """Parse high-confidence physical-store movie goods blocks from ck_movie.

    This intentionally skips broad web-shop/permanent-store handling rows and the
    mck_scpus venue schedule, which is parsed by fetch_chiikawa_movie_popups().
    """
    today = today or _today_iso()
    out: list[dict] = []

    def add_event(kind: str, title: str, typ: str, location: str, start: str, end: str):
        if end < today:
            return
        city = correct_city(location, title) if correct_city else ""
        fragment = _event_source_fragment(kind, start, end)
        out.append({
            "brand": "chiikawa",
            "title": title,
            "type": typ,
            "country": "JP", "city": city or "",
            "locationName": location,
            "startDate": start, "endDate": end,
            "summaryZh": f"「映画ちいかわ 人魚の島のひみつ」電影相關周邊於{location}期間限定販售。",
            "needReservation": False, "hasLimitedGoods": True,
            "tags": ["吉伊卡哇", "電影", "限定周邊", "實體店"],
            "id": _stable_id("ch", f"{_CHIIKAWA_MOVIE_GOODS}|{kind}|{start}|{end}"),
            "sourceType": "official_site", "createdAt": today,
            "sourceTitle": f"映画ちいかわグッズ・取扱い店舗情報 {title}({start}～{end}) - ちいかわ公式",
            "sourceUrl": f"{_CHIIKAWA_MOVIE_GOODS}#{fragment}",
        })

    searchable = _visible_text(md) if "<" in (md or "") else (md or "")
    m = _MOVIE_GOODS_TOHO.search(searchable)
    if m and "TOHOシネマズ" in searchable:
        start, end = _date_range_to_iso(*m.groups())
        add_event(
            "toho-cinemas",
            "電影吉伊卡哇 TOHOシネマズ 電影商品",
            "new_product",
            "TOHOシネマズ対象劇場",
            start,
            end,
        )

    m = _MOVIE_GOODS_FUJI.search(searchable)
    if m:
        start, end = _date_range_to_iso(*m.groups())
        add_event(
            "fujitv-goods",
            "電影吉伊卡哇 フジテレビグッズ取扱い店舗",
            "new_product",
            "お台場ファンライジング ちいかわお台場商店 22階店／1階フジテレビ モール店",
            start,
            end,
        )

    return out


def fetch_chiikawa_movie_goods(correct_city=None) -> list[dict]:
    """解析映画ちいかわ官方商品取扱店頁的高信心實體販售區塊。"""
    page = _page_text(_CHIIKAWA_MOVIE_GOODS)
    if not page:
        print("    ⚠️  映画ちいかわグッズ取扱店頁抓取失敗（直連＋代理都不行）")
        return []
    return _chiikawa_movie_goods_events_from_text(page, correct_city=correct_city)


def fetch_chiikawa_movie_popups(correct_city=None) -> list[dict]:
    """解析映画ちいかわ官方 POP UP STORE 多會場排程。"""
    page = _page_text(_CHIIKAWA_MOVIE_POPUP)
    if not page:
        print("    ⚠️  映画ちいかわ POP UP STORE 頁抓取失敗（直連＋代理都不行）")
        return []
    return _chiikawa_movie_popup_events_from_text(page, correct_city=correct_city)


_POKE_SCHED = "https://oneheart65.net/pokemoncenterbranch_schedule_2/"
_POKE_AEON_SCHED = "https://online-event.aeonmall.com/pokemon/"
_POKEMON_CAFE_NEWS = "https://www.pokemon-cafe.jp/ja/cafe/news/"
_POKEMON_CAFE_TOKYO_RENEWAL = "https://www.pokemon-cafe.jp/ja/cafe/news/260529_3377.html"
_POKEMON_CAFE_LATTE = "https://www.pokemon-cafe.jp/ja/cafe/news/260703_3439.html"
_PIKACHU_SWEETS_ANNIVERSARY = "https://www.pokemon-cafe.jp/ja/pikachu_sweets/news/261023_3474.html"
_POKEMON_CENTER_HEIGHT_SURVEY = (
    "https://shop.pokemon.co.jp/ja/shop/pokemoncenter-tokyobay/"
    "events/202609/000524.html"
)
# 解析：2026年6月5日（金）〜7月22日（水）**兵庫県・イオンモール神戸北**専門店街3階 イオンホール
_POKE_ROW = re.compile(
    r"(20\d\d)年(\d{1,2})月(\d{1,2})日（[^）]*）[〜～]\s*"
    r"(?:(20\d\d)年)?(\d{1,2})月(\d{1,2})日（[^）]*）\s*"
    r"\*\*([^・*]+?)・([^*]+?)\*\*\s*([^\n*\[]{0,40})"
)
_POKE_DATE_RANGE = re.compile(
    r"(20\d\d)年(\d{1,2})月(\d{1,2})日（[^）]*）[〜～]\s*"
    r"(?:(20\d\d)年)?(\d{1,2})月(\d{1,2})日（[^）]*）"
)
_POKE_HTML_ROW = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.I | re.S)
_POKE_HTML_CELL = re.compile(r"<t[dh]\b[^>]*>.*?</t[dh]>", re.I | re.S)
_POKE_HTML_VENUE = re.compile(
    r"<(?:strong|b)\b[^>]*>(.*?)</(?:strong|b)>", re.I | re.S)
_POKE_AEON_SCHEDULE = re.compile(
    r'<section\b[^>]*class="p-branch__inner-mall"[^>]*>(.*?)</section>', re.S,
)
_POKE_AEON_ROW = re.compile(
    r"<dt>期\s*間</dt>\s*<dd>(.*?)</dd>\s*</dl>\s*<dl>\s*"
    r'<dt>実施店舗</dt>\s*<dd>\s*<span class="pref">(.*?)</span>\s*'
    r'<span class="mall">(.*?)</span>(.*?)</dd>', re.S,
)
_POKE_AEON_DATES = re.compile(
    r"(20\d\d)年(\d{1,2})月(\d{1,2})日[（(][^）)]*[）)]\s*[〜～]\s*"
    r"(?:(20\d\d)年)?(\d{1,2})月(\d{1,2})日[（(][^）)]*[）)]",
)
# Known venue announcements for the exact published schedules.
_POKE_AEON_VENUE_PAGES = {
    ("イオンモール水戸内原", "2026-10-23", "2026-12-20"):
        "https://mitouchihara.aeonmall.jp/event/07cdde17-f575-42bc-bffa-7962beef2f6f",
    ("イオンモール宮崎", "2026-10-30", "2026-12-26"):
        "https://miyazaki.aeonmall.jp/event/a3a7b825-d5b6-4885-8c54-bdeec4a064d1",
    ("イオンモール大和郡山", "2026-11-13", "2027-01-11"):
        "https://yamatokoriyama.aeonmall.jp/event/9a2047a3-f89d-417a-8024-b5e3653fffda",
    ("イオンモール高崎", "2026-12-18", "2027-01-31"):
        "https://takasaki.aeonmall.jp/event/46e544ea-f04a-45fe-b357-9e718cffebbd",
}


def _pokemon_popup_schedule_rows(page: str) -> list[tuple[str, ...]]:
    """Extract schedule rows from either reader Markdown or the site's HTML table."""
    rows: list[tuple[str, ...]] = []
    for match in _POKE_ROW.finditer(page or ""):
        rows.append(match.groups())

    for row_html in _POKE_HTML_ROW.findall(page or ""):
        cells = _POKE_HTML_CELL.findall(row_html)
        if len(cells) < 2:
            continue
        date_match = _POKE_DATE_RANGE.search(_plain_text(cells[0]))
        if not date_match:
            continue

        venue_cell = cells[1]
        venue_match = _POKE_HTML_VENUE.search(venue_cell)
        if venue_match:
            venue_head = _plain_text(venue_match.group(1))
            addr = _plain_text(
                venue_cell[:venue_match.start()] + venue_cell[venue_match.end():])
        else:
            pieces = re.split(r"<br\s*/?>", venue_cell, maxsplit=1, flags=re.I)
            venue_head = _plain_text(pieces[0])
            addr = _plain_text(pieces[1]) if len(pieces) > 1 else ""
        if "・" not in venue_head:
            continue
        pref, venue = venue_head.split("・", 1)
        sy, sm, sd, ey, em, ed = date_match.groups()
        rows.append((sy, sm, sd, ey, em, ed, pref, venue, addr))

    return list(dict.fromkeys(rows))


def _pokemon_popup_events_from_text(
    page: str,
    correct_city=None,
    *,
    today: str | None = None,
    source_url: str = _POKE_SCHED,
) -> tuple[list[dict], int]:
    today = today or _today_iso()
    official_aeon = source_url == _POKE_AEON_SCHED
    rows = _pokemon_aeon_popup_rows(page) if official_aeon else _pokemon_popup_schedule_rows(page)
    out, seen = [], set()
    valid_rows = 0
    for sy, sm, sd, ey, em, ed, pref, venue, addr in rows:
        pref = pref.strip()
        venue = re.sub(r"\s+", " ", venue).strip()
        addr = re.sub(r"\s+", " ", addr or "").strip()
        sy, sm, sd, em, ed = int(sy), int(sm), int(sd), int(em), int(ed)
        ey = int(ey) if ey else (sy + 1 if em < sm else sy)
        start = f"{sy:04d}-{sm:02d}-{sd:02d}"
        end = f"{ey:04d}-{em:02d}-{ed:02d}"
        try:
            if date.fromisoformat(end) < date.fromisoformat(start):
                continue
        except ValueError:
            continue
        valid_rows += 1
        key = venue + start
        if end < today or key in seen:
            continue
        seen.add(key)
        loc = f"{venue} {addr}".strip()
        city = correct_city(pref, venue, addr) if correct_city else None
        event_id = _stable_id("po", key)
        event_url = source_url
        if official_aeon:
            event_url = _POKE_AEON_VENUE_PAGES.get(
                (venue, start, end), f"{source_url}#{event_id}")
        out.append({
            "brand": "pokemon",
            "title": f"Pokemon Center 出張所 in {venue}",
            "type": "popup", "country": "JP", "city": city or "",
            "locationName": loc,
            "startDate": start, "endDate": end,
            "summaryZh": f"寶可夢中心出張所於{pref}{venue}期間限定登場，販售多樣寶可夢周邊商品。",
            "needReservation": False, "hasLimitedGoods": True,
            "tags": ["寶可夢", "出張所", "快閃店", "日本"],
            "id": event_id,
            "sourceType": "official_site" if official_aeon else "official_social", "createdAt": today,
            "sourceTitle": f"ポケモンセンター出張所in{venue}（{start}～{end}）",
            "sourceUrl": event_url,
        })
    return out, valid_rows


def _pokemon_aeon_popup_rows(page: str) -> list[tuple[str, ...]]:
    """Read dates and venues only from AEON's official popup schedule section."""
    section = _POKE_AEON_SCHEDULE.search(page or "")
    if not section:
        return []
    rows = []
    for period_html, pref_html, mall_html, floor_html in _POKE_AEON_ROW.findall(section[1]):
        period = _POKE_AEON_DATES.fullmatch(_plain_text(period_html))
        if not period:
            continue
        sy, sm, sd, ey, em, ed = period.groups()
        venue = _plain_text(mall_html)
        # The AEON roundup repeats 2026 for the January closing date here.
        # The venue announcement and Pokémon's Holiday page both give 2027.
        if venue == "イオンモール大和郡山" and period.groups() == ("2026", "11", "13", "2026", "1", "11"):
            ey = "2027"
        rows.append((sy, sm, sd, ey, em, ed, _plain_text(pref_html), venue, _plain_text(floor_html)))
    return rows


def _pokemon_cafe_tokyo_renewal_event_from_text(text: str, source_url: str,
                                                correct_city=None) -> dict | None:
    """Parse the official Tokyo/Nihonbashi Pokemon Cafe renewal notice."""
    if not all(k in (text or "") for k in ("ポケモンカフェ TOKYO", "リニューアル", "6月17日")):
        return None
    pub_year = _today_date().year
    y_m = re.search(r"(20\d\d)\.\d{2}\.\d{2}", text or "")
    if y_m:
        pub_year = int(y_m.group(1))
    m = re.search(r"(\d{1,2})月(\d{1,2})日[^、。]{0,8}、ポケモンカフェのメニューやショーが新しくなる", text or "")
    if not m:
        return None
    mo, day = int(m.group(1)), int(m.group(2))
    start = f"{pub_year:04d}-{mo:02d}-{day:02d}"
    loc = "Pokémon Cafe TOKYO（日本橋髙島屋S.C.東館 5階）"
    city = correct_city("東京都中央区日本橋", loc) if correct_city else "Tokyo"
    return {
        "brand": "pokemon",
        "title": "Pokémon Cafe TOKYO 日本橋店內翻新與新菜單",
        "type": "store", "country": "JP", "city": city or "Tokyo",
        "locationName": loc,
        "startDate": start, "endDate": "",
        "summaryZh": "東京・日本橋的 Pokémon Cafe TOKYO 於2026年6月17日起店內翻新，Pokémon Cafe 菜單與皮卡丘表演同步更新，採事前預約制。",
        "needReservation": True, "hasLimitedGoods": False,
        "tags": ["寶可夢", "Pokémon Cafe", "日本橋", "新菜單", "需預約"],
        "id": _stable_id("po", source_url),
        "sourceType": "official_site", "createdAt": _today_iso(),
        "sourceTitle": "ポケモンカフェのメニューやショーが新しくなるよ！「ポケモンカフェ TOKYO」は、店内がリニューアル！",
        "sourceUrl": source_url,
    }


def _pokemon_cafe_latte_event_from_text(text: str, source_url: str,
                                        correct_city=None) -> dict | None:
    """Parse official Pokemon Cafe menu additions for the selectable latte."""
    if not all(k in (text or "") for k in ("選べるポケモンラテ", "メルタン", "メルメタル")):
        return None
    pub_year = _today_date().year
    y_m = re.search(r"(20\d\d)\.\d{2}\.\d{2}", text or "")
    if y_m:
        pub_year = int(y_m.group(1))
    m = re.search(r"発売日\s*(\d{1,2})月(\d{1,2})日", text or "")
    if not m:
        m = re.search(r"(\d{1,2})月(\d{1,2})日[^、。]{0,12}選べるポケモンラテ", text or "")
    if not m:
        return None
    mo, day = int(m.group(1)), int(m.group(2))
    start = f"{pub_year:04d}-{mo:02d}-{day:02d}"
    loc = "Pokémon Cafe TOKYO / OSAKA"
    return {
        "brand": "pokemon",
        "title": "Pokémon Cafe 選べるポケモンラテ Meltan/Melmetal 新拉花",
        "type": "cafe", "country": "JP", "city": "",
        "locationName": loc,
        "startDate": start, "endDate": "",
        "summaryZh": "Pokémon Cafe 的「選べるポケモンラテ」自2026年7月17日起新增 Meltan 與 Melmetal 兩款拉花，於 TOKYO、OSAKA 兩店販售，採事前預約制。",
        "needReservation": True, "hasLimitedGoods": False,
        "tags": ["寶可夢", "Pokémon Cafe", "限定餐飲", "拉花", "需預約"],
        "id": _stable_id("po", source_url),
        "sourceType": "official_site", "createdAt": _today_iso(),
        "sourceTitle": "「選べるポケモンラテ」に、メルタンとメルメタルが仲間入り！",
        "sourceUrl": source_url,
    }


def _pikachu_sweets_anniversary_event_from_text(
    text: str, source_url: str, correct_city=None, *, today: str | None = None,
) -> dict | None:
    """Parse the limited 30th anniversary menu from its official sales table."""
    title = "ポケモン30周年の記念メニュー！ショートケーキサンドとチョコレートフラッペが新登場！"
    venue = "ピカチュウスイーツ by ポケモンカフェ"
    if not all(marker in text for marker in (
        title, f"販売店舗 {venue}",
        "ピカチュウのショートケーキサンド 1,200円（税込）",
        "イーブイの濃厚ショコラフラッペ 1,200円（税込）",
        "予約なくご利用いただけます",
        "持ち帰りはご遠慮",
        "ゲットラテ1杯をセットで注文すると",
        "ステッカーを1枚プレゼント", "ステッカーは、なくなり次第終了",
    )):
        return None
    period = re.search(
        r"販売期間\s*(20\d{2})年(\d{1,2})月(\d{1,2})日(?:（[^）]*）)?\s*[〜～]\s*"
        r"(20\d{2})年(\d{1,2})月(\d{1,2})日",
        text,
    )
    if not period:
        return None
    try:
        start = datetime(*map(int, period.groups()[:3])).date().isoformat()
        end = datetime(*map(int, period.groups()[3:])).date().isoformat()
    except ValueError:
        return None
    if start > end or end < (today or _today_iso()):
        return None
    city = correct_city("東京都豊島区東池袋", venue) if correct_city else "Tokyo"
    return {
        "brand": "pokemon", "title": title, "type": "cafe", "country": "JP",
        "city": city or "Tokyo", "locationName": venue,
        "startDate": start, "endDate": end,
        "needReservation": False, "hasLimitedGoods": True,
        "id": _stable_id("po", source_url),
        "sourceType": "official_site", "createdAt": _today_iso(),
        "sourceTitle": title, "sourceUrl": source_url,
    }


def fetch_pokemon_cafe_events(correct_city=None) -> list[dict]:
    """Parse official Pokemon Cafe news for high-confidence physical cafe updates."""
    out: list[dict] = []
    failed_urls: list[str] = []
    for url, parser in (
        (_POKEMON_CAFE_TOKYO_RENEWAL, _pokemon_cafe_tokyo_renewal_event_from_text),
        (_POKEMON_CAFE_LATTE, _pokemon_cafe_latte_event_from_text),
        (_PIKACHU_SWEETS_ANNIVERSARY, _pikachu_sweets_anniversary_event_from_text),
    ):
        html_text = fetch_html(url)
        if not html_text:
            print(f"    ⚠️  Pokémon Cafe 官方公告抓取失敗：{url}")
            failed_urls.append(url)
            continue
        text = _visible_text(html_text)
        ev = parser(text, url, correct_city=correct_city)
        if ev:
            out.append(ev)
    if failed_urls:
        raise RuntimeError(
            "Pokémon Cafe official source incomplete: " + ", ".join(failed_urls)
        )
    return out


def _pokemon_center_height_survey_event_from_text(
    text: str,
    source_url: str,
    correct_city=None,
    *,
    today: str | None = None,
) -> dict | None:
    """Parse the TOKYO-BAY height-survey rally and its limited stickers."""
    if not all(token in (text or "") for token in (
        "ポケモンたかさ調査隊", "ららぽーとTOKYO-BAY", "オリジナルステッカー",
    )):
        return None
    period = re.search(
        r"(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日"
        r"(?:[（(][^）)]*[）)])?\s*[〜～~-]\s*"
        r"(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日",
        text,
    )
    if not period:
        return None
    fallback_year = re.search(r"/events/(20\d{2})\d{2}/", source_url or "")
    sy = int(period.group(1) or (fallback_year.group(1) if fallback_year else _today_date().year))
    sm, sd = int(period.group(2)), int(period.group(3))
    ey = int(period.group(4) or sy)
    em, ed = int(period.group(5)), int(period.group(6))
    if not period.group(4) and em < sm:
        ey += 1
    start = f"{sy:04d}-{sm:02d}-{sd:02d}"
    end = f"{ey:04d}-{em:02d}-{ed:02d}"
    location = "三井ショッピングパーク ららぽーとTOKYO-BAY"
    city = correct_city(location, text[:1000]) if correct_city else "Chiba"
    return {
        "brand": "pokemon",
        "title": "Pokémon Center TOKYO-BAY 寶可夢身高調查隊集章活動",
        "type": "campaign",
        "country": "JP",
        "city": city or "Chiba",
        "locationName": location,
        "startDate": start,
        "endDate": end,
        "summaryZh": (
            "於啦啦寶都 TOKYO-BAY 館內尋找寶可夢並完成問答；完成指定路線可獲兩款"
            "活動限定貼紙，每日名額有限。"
        ),
        "needReservation": False,
        "hasLimitedGoods": True,
        "tags": ["寶可夢", "實體活動", "集章", "限定贈品", "千葉"],
        "id": _stable_id("po", source_url),
        "sourceType": "official_site",
        "createdAt": today or _today_iso(),
        "sourceTitle": "ポケモンセンタートウキョーベイ「さがして、はかって！ポケモンたかさ調査隊！」が開催！",
        "sourceUrl": source_url,
    }


def fetch_pokemon_store_events(correct_city=None) -> list[dict]:
    """Fetch manually reviewed, high-confidence Pokemon Center store events."""
    out: list[dict] = []
    for url, parser in (
        (_POKEMON_CENTER_HEIGHT_SURVEY, _pokemon_center_height_survey_event_from_text),
    ):
        html_text = fetch_html(url)
        if not html_text:
            print(f"    ⚠️  Pokémon Center 官方活動抓取失敗：{url}")
            continue
        event = parser(_visible_text(html_text), url, correct_city=correct_city)
        if event:
            out.append(event)
    return out



def fetch_pokemon_popups(correct_city=None) -> list[dict]:
    """Read current Pokémon Center popups from AEON's official schedule."""
    page = _page_text(_POKE_AEON_SCHED, max_bytes=800000)
    if not page:
        raise RuntimeError("寶可夢期間限定店排程抓取失敗（直連＋代理都不行）")
    out, parsed_rows = _pokemon_popup_events_from_text(
        page, correct_city=correct_city, source_url=_POKE_AEON_SCHED)
    if not parsed_rows:
        raise RuntimeError("寶可夢期間限定店排程頁可達，但目前版型無法解析")
    return out


_POKE_JP_GOODS_API = "https://www.pokemon.co.jp/api/goods/index/"
_POKE_JP_GOODS_NOISE = (
    "ポケモンカード", "カードゲーム", "Pokémon GO", "ゲームソフト",
    "ポケポケ", "Pokémon TCG Pocket", "Pokemon TCG Pocket",
    "Pokémon Trading Card Game Pocket", "Trading Card Game Pocket",
    "アプリ", "アクセサリー", "ジュエリー", "アパレル", "ファッション",
    "ソックス", "靴下",
)


def _pokemon_jp_goods_sale_date(text: str, published: str = "") -> str:
    sale_date = r"(?:(20\d{2})\s*年\s*)?(\d{1,2})月(\d{1,2})日"
    match = re.search(r"発売日\s*(?:[|｜:：]\s*)?" + sale_date, text or "")
    if not match:
        match = re.search(
            sale_date + r"[^。]{0,80}?ポケモンセンターに登場", text or "")
    if not match:
        return ""
    explicit_year, month, day = match.groups()
    reference = re.match(r"(20\d{2})(?:[./-](\d{1,2}))?", published)
    year = int(reference[1]) if reference else _today_date().year
    if explicit_year:
        year = int(explicit_year)
    elif reference and reference[2] and int(reference[2]) >= 11 and int(month) <= 2:
        year += 1
    try:
        return date(year, int(month), int(day)).isoformat()
    except ValueError:
        return ""


def _pokemon_jp_goods_events_from_payload(payload: dict, fetch_page=None,
                                           today: str | None = None,
                                           fresh_days: int = 75) -> list[dict]:
    """Convert current official Pokémon Center goods API rows into events."""
    today = today or _today_iso()
    fetch_page = fetch_page or _page_text
    out: list[dict] = []
    for entry in payload.get("results", []):
        title = re.sub(r"\s+", " ", str(entry.get("title", ""))).strip()
        url = str(entry.get("full_uniq") or entry.get("uniq") or "")
        published = str(entry.get("start_date", ""))
        if not url.startswith("https://www.pokemon.co.jp/goods/"):
            continue
        if entry.get("model") != "goods" or entry.get("type") != "body" or not entry.get("pokecen"):
            continue
        if any(noise.lower() in title.lower() for noise in _POKE_JP_GOODS_NOISE):
            continue
        page = fetch_page(url)
        if not page:
            continue
        text = _plain_text(page)
        if "ポケモンセンター" not in text or not any(
            cue in text for cue in ("販売店舗", "発売日", "ポケモンセンターに登場")
        ):
            continue
        if "ポケモンセンター、ポケモンストア店頭では、発売日時点での取り扱い予定はございません" in text:
            continue
        start = str(entry.get("event_date_start") or "")
        if not re.fullmatch(r"20\d{2}-\d{2}-\d{2}", start):
            start = _pokemon_jp_goods_sale_date(text, published)
        if not start:
            continue
        try:
            if (date.fromisoformat(today) - date.fromisoformat(start)).days > fresh_days:
                continue
        except ValueError:
            continue
        out.append({
            "brand": "pokemon",
            "title": f"Pokémon Center {title.rstrip('！!')}",
            "type": "new_product",
            "country": "JP",
            "city": "",
            "locationName": "日本全國 Pokémon Center",
            "startDate": start,
            "endDate": "",
            "summaryZh": f"日本 Pokémon 官方公告「{title}」於{start}起在日本各地 Pokémon Center 實體店販售。",
            "needReservation": False,
            "hasLimitedGoods": True,
            "tags": ["寶可夢", "Pokémon Center", "新品", "日本", "官方"],
            "id": _stable_id("po", url),
            "sourceType": "official_site",
            "createdAt": _today_iso(),
            "sourceTitle": f"{title} - ポケットモンスターオフィシャルサイト",
            "sourceUrl": url,
        })
    return out


def fetch_pokemon_jp_goods(fresh_days: int = 75) -> list[dict]:
    """Fetch Pokémon Center original goods directly from the official JSON feed."""
    try:
        response = requests.get(_POKE_JP_GOODS_API, params={"pokecen": 1},
                                headers={"User-Agent": HEADERS_UA}, timeout=30)
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:
        print(f"    ⚠️  日本 Pokémon 官方商品 API 抓取失敗：{exc}")
        return []
    return _pokemon_jp_goods_events_from_payload(payload, fresh_days=fresh_days)


_POKE_TW_GOODS = "https://tw.portal-pokemon.com/goods/?p={page}"
_POKE_TW_BASE = "https://tw.portal-pokemon.com"
_POKE_TW_GOODS_LINK = re.compile(r'href="(/goods/post-[^"]+/)"[^>]*>(.*?)</a>', re.S)
_POKE_TW_NEXT_ITEM = re.compile(
    r'\\"item\\":\{.*?'
    r'\\"postId\\":(\d+).*?'
    r'\\"slug\\":\\"(post-\d+)\\".*?'
    r'\\"title\\":\\"(.*?)\\".*?'
    r'\\"startDateTime\\":\\"(20\d\d-\d\d-\d\d).*?'
    r'\\"category\\":\{.*?\\"categoryName\\":\\"([^"]+)\\"',
    re.S,
)
_POKE_TW_ALLOWED_CATEGORIES = (
    "玩具、玩偶、模型類",
    "文具類",
    "食品類",
    "寢具、家具、生活雜貨類",
    "衣服、飾品類",
)
_POKE_TW_GOODS_NOISE = (
    "LINE貼圖",
    "LINE主題",
    "Pokémon UNITE",
    "Game Music",
    "Jukebox",
    "遊戲音樂機",
    "音樂機",
    "寶可夢集換式卡牌",
    "Trading Card Game",
    "Pokémon TCG Pocket",
    "Pokemon TCG Pocket",
    "ポケポケ",
    "卡牌",
    "刷手衣",
    "刷手服",
    "醫療服",
)
_POKE_TW_STORE_TEXT = "Pokémon Center TAIPEI"
_POKE_TW_DATE = re.compile(r"(\d{2})\.(\d{2})\.(20\d{2})$")
_POKE_TW_ENTRY = re.compile(
    rf"(.+?)\s+({'|'.join(map(re.escape, _POKE_TW_ALLOWED_CATEGORIES + ('其他',)))})\s+"
    r"(\d{2})\.(\d{2})\.(20\d{2})$"
)
_POKE_TW_STORE_DATE = re.compile(
    r"(?:即將)?於\s*(\d{1,2})月(\d{1,2})日[^。！？]{0,90}?"
    r"(?:在)?\s*Pokémon Center TAIPEI[^。！？]{0,30}?(?:登場|販售)"
)
_POKE_TW_POPUP_RANGE = re.compile(
    r"＜活動期間＞\s*(20\d{2})年(\d{1,2})月(\d{1,2})日[^～~\-]{0,10}"
    r"[～~\-]\s*(20\d{2})年(\d{1,2})月(\d{1,2})日"
)
_POKE_TW_POPUP_STORE = re.compile(r"・\s*([^・◆#\n\r]+?店)")


def _dedupe_repeated_title(title: str) -> str:
    title = re.sub(r"\s+", " ", title or "").strip()
    if len(title) % 2 == 0:
        half = len(title) // 2
        if title[:half].strip() == title[half:].strip():
            return title[:half].strip()
    return title


def _next_string(value: str) -> str:
    try:
        return json.loads(f'"{value}"')
    except Exception:
        return value.replace("\\t", " ").replace("\\n", " ").replace('\\"', '"')


def _tw_goods_entries_from_next_html(h: str) -> list[dict]:
    out, seen = [], set()
    for post_id, slug, raw_title, published, category in _POKE_TW_NEXT_ITEM.findall(h):
        if not slug.startswith("post-") or slug in seen:
            continue
        seen.add(slug)
        out.append({
            "url": urljoin(_POKE_TW_BASE, f"/goods/{slug}/"),
            "title": _dedupe_repeated_title(_next_string(raw_title)),
            "category": _next_string(category),
            "published": published,
        })
    return out


def _raise_if_tw_portal_maintenance(html_text: str) -> None:
    """Reader fallback can return the site's HTTP 503 notice as usable HTML."""
    if "暫時關閉" not in html_text:
        return
    notice = re.search(
        r"寶可夢官方網站預計於\s*(20\d{2}年[^。]{1,100}?)\s*期間暫時關閉",
        _visible_text(html_text),
    )
    if notice:
        raise RuntimeError(f"台灣寶可夢官方網站公告暫時關閉：{notice.group(1)}")


def _tw_goods_entries(max_pages: int = 2) -> list[dict]:
    out, seen = [], set()
    for page in range(1, max_pages + 1):
        h = fetch_html(_POKE_TW_GOODS.format(page=page))
        if not h:
            raise RuntimeError(f"台灣寶可夢官方商品列表第 {page} 頁抓取失敗")
        _raise_if_tw_portal_maintenance(h)
        page_start = len(out)
        for entry in _tw_goods_entries_from_next_html(h):
            if entry["url"] in seen:
                continue
            seen.add(entry["url"])
            out.append(entry)
        for m in _POKE_TW_GOODS_LINK.finditer(h):
            url = urljoin(_POKE_TW_BASE, m.group(1))
            if url in seen:
                continue
            seen.add(url)
            text = _plain_text(m.group(2))
            mm = _POKE_TW_ENTRY.search(text)
            if not mm:
                continue
            raw_title, category, mo, day, year = mm.groups()
            out.append({
                "url": url,
                "title": _dedupe_repeated_title(raw_title),
                "category": category,
                "published": f"{year}-{mo}-{day}",
            })
        if page == 1 and len(out) == page_start:
            raise RuntimeError("台灣寶可夢官方商品列表可達，但目前版型無法解析")
    return out


def _tw_store_sale_date(text: str, published: str) -> str:
    pub_year = int(published[:4])
    pub_month = int(published[5:7])
    for m in _POKE_TW_STORE_DATE.finditer(text):
        month, day = int(m.group(1)), int(m.group(2))
        year = pub_year + 1 if pub_month >= 11 and month < pub_month else pub_year
        return f"{year:04d}-{month:02d}-{day:02d}"
    return ""


def _tw_partner_popup_event(
    entry: dict,
    text: str,
    correct_city=None,
    *,
    today: str | None = None,
) -> dict | None:
    title = entry.get("title", "")
    if "POP UP Promotion" not in (title + text) or "活動店鋪" not in text:
        return None
    if "K.UNO" not in text and "U-TREASURE" not in text:
        return None
    m = _POKE_TW_POPUP_RANGE.search(text)
    if not m:
        return None
    sy, sm, sd, ey, em, ed = map(int, m.groups())
    start = f"{sy:04d}-{sm:02d}-{sd:02d}"
    end = f"{ey:04d}-{em:02d}-{ed:02d}"
    if end < (today or _today_iso()):
        return None
    stores = [s.strip() for s in _POKE_TW_POPUP_STORE.findall(text) if s.strip()]
    location = "／".join(stores[:4]) or "K.UNO 台灣指定店鋪"
    joined_stores = " ".join(stores)
    city = ""
    if correct_city and stores and not ("台北" in joined_stores and "台南" in joined_stores):
        city = correct_city(joined_stores, location) or ""
    return {
        "brand": "pokemon",
        "title": "Pokémon K.UNO × U-TREASURE POP UP Promotion",
        "type": "popup",
        "country": "TW",
        "city": city or "",
        "locationName": location,
        "startDate": start,
        "endDate": end,
        "summaryZh": "台灣寶可夢官方公告 K.UNO／U-TREASURE 寶可夢珠寶展示活動，於台灣指定 K.UNO 店鋪期間限定展出並可試戴、購買。",
        "needReservation": False,
        "hasLimitedGoods": True,
        "tags": ["寶可夢", "台灣", "POP UP", "K.UNO", "U-TREASURE"],
        "id": _stable_id("po", entry["url"]),
        "sourceType": "official_site",
        "createdAt": _today_iso(),
        "sourceTitle": f"{title} - 台灣寶可夢官方網站",
        "sourceUrl": entry["url"],
    }


def fetch_pokemon_tw_goods(correct_city=None, max_pages: int = 5, fresh_days: int = 75) -> list[dict]:
    """Parse Taiwan Pokémon official goods pages for physical Pokémon Center TAIPEI launches.

    The portal includes LINE stickers/themes, games, TCG and licensed online-only goods,
    so this source only accepts pages whose detail text explicitly says the product
    appears/sells at Pokémon Center TAIPEI.
    """
    today = _today_iso()
    out: list[dict] = []
    for entry in _tw_goods_entries(max_pages=max_pages):
        title = entry["title"]
        category = entry["category"]
        if category not in _POKE_TW_ALLOWED_CATEGORIES:
            continue
        if any(noise.lower() in title.lower() for noise in _POKE_TW_GOODS_NOISE):
            continue
        h = fetch_html(entry["url"])
        if not h:
            raise RuntimeError(f"台灣寶可夢官方商品頁抓取失敗：{entry['url']}")
        _raise_if_tw_portal_maintenance(h)
        text = _visible_text(h)
        partner_popup = _tw_partner_popup_event(entry, text, correct_city=correct_city)
        if partner_popup:
            out.append(partner_popup)
            time.sleep(0.4)
            continue
        if any(noise.lower() in text.lower() for noise in _POKE_TW_GOODS_NOISE):
            continue
        if _POKE_TW_STORE_TEXT not in text:
            continue
        start = _tw_store_sale_date(text, entry["published"])
        if not start:
            raise RuntimeError(f"台灣寶可夢官方商品頁缺少可解析的門市開賣日：{entry['url']}")
        age = (date.fromisoformat(today) - date.fromisoformat(start)).days
        if age > fresh_days:
            continue
        city = correct_city("台北", _POKE_TW_STORE_TEXT) if correct_city else "Taipei"
        out.append({
            "brand": "pokemon",
            "title": f"台灣寶可夢中心 {title}",
            "type": "new_product",
            "country": "TW",
            "city": city or "Taipei",
            "locationName": _POKE_TW_STORE_TEXT,
            "startDate": start,
            "endDate": "",
            "summaryZh": f"台灣寶可夢官方公告「{title}」於{start}起在Pokémon Center TAIPEI登場／販售。",
            "needReservation": False,
            "hasLimitedGoods": True,
            "tags": ["寶可夢", "新品", "台灣", "官方"],
            "id": _stable_id("po", entry["url"]),
            "sourceType": "official_site",
            "createdAt": today,
            "sourceTitle": f"{title} - 台灣寶可夢官方網站",
            "sourceUrl": entry["url"],
        })
        time.sleep(0.4)
    return out


_MIFFY_LIST = "https://dickbruna.jp/event/"
_MIFFY_NEWS_LIST = "https://dickbruna.jp/news/"
_MIFFY_OSAKA_ZAKKA = "https://dickbruna.jp/news/202612/50369/"
_MIFFY_IMABARI_TOWEL_ART = "https://dickbruna.jp/news/202612/50569/"
_MIFFY_KITASENJU_NOTICE = "https://dickbruna.jp/news/202612/50643/"
_MIFFY_KITASENJU_PRESS_RELEASE = "https://prtimes.jp/main/html/rd/p/000002311.000022901.html"
_MIFFY_ZAKKA_OVERVIEW = "https://dickbruna.jp/news/202612/50363/"
_MIFFY_MIIA_WINTER_POPUP = "https://dickbruna.jp/news/202611/49952/"
# 列表項：### <活動標題> 2026.05.27](https://dickbruna.jp/news/202605/46167/)
_MIFFY_ROW = re.compile(
    r"###\s*([^\n\]]+?)\s+(20\d\d)\.(\d{1,2})\.(\d{1,2})\]"
    r"\((https://dickbruna\.jp/news/\d+/\d+/)\)")
_MIFFY_CARD = re.compile(
    r"<a\s+href=[\"'](https://dickbruna\.jp/news/\d+/\d+/)[\"'][\s\S]*?"
    r"<h3[^>]*>([\s\S]*?)</h3>[\s\S]*?"
    r"<date[^>]*>(20\d{2})\.(\d{1,2})\.(\d{1,2})</date>[\s\S]*?</a>",
    re.I,
)
# 只收四類「去現場買得到」的：快閃/店舖/催事/咖啡廳/周邊
_MIFFY_INCLUDE = ["dick bruna stand", "stand by miia", "zakka", "flower miffy",
                  "pop-up", "pop up", "popup", "マルシェ", "table", "カフェ",
                  "ショップ", "グッズ", "ストア", "miffy⁺", "miffy style",
                  "フェア", "birthday", "バースデー", "ハウステンボス", "おやつ", "kitchen", "ミッフィー展",
                  "美術館", "展開催"]
_MIFFY_EXCLUDE = ["line", "book", "付録", "宝島社", "メッセージ", "シャンブル", "エポスカード"]
_KIDDY_MIFFY_SEARCH = "https://www.kiddyland.co.jp/?s=miffy"
_KIDDY_MIFFY_LINK = re.compile(
    r"(?:\]\(|href=[\"'])(https://www\.kiddyland\.co\.jp/event/miffy[^)\"']+/)"
)
_KIDDY_SKIP = ["お詫び", "延期", "入店方法", "緊急案内"]
_KIDDY_OUT_OF_SCOPE_PRODUCT = [
    "ハンカチ", "トレーナー", "アパレル", "ファッション",
    "Tシャツ", "パーカー", "ソックス", "靴下", "ジュエリー", "チャーム",
    "商品のレジ販売に関して",
]
# Human-reviewed duplicate CMS pages. The target must be a verified live page
# for the exact same title, date, venue, and giveaway/product conditions; do
# not derive or guess a canonical URL from a slug alone.
_KIDDY_DUPLICATE_PAGE_ALIASES = {
    "https://www.kiddyland.co.jp/event/miffy_nove202612/":
        "https://www.kiddyland.co.jp/event/miffy_nove202611/",
}
# The 2026-12-22 fashion collaboration is sold by UNITED ARROWS stores and
# online. The Kiddy Land notice explicitly says the charm, pouch, and eco tote
# are not exclusive to miffy style. Match the reviewed articles individually
# so unrelated releases at miffy style or UNITED ARROWS stay eligible.
_MIFFY_BROAD_COLLABORATION_URLS = {
    "https://www.kiddyland.co.jp/event/miffy_ua20261222",
    "https://dickbruna.jp/news/202611/49892",
    "https://store.united-arrows.co.jp/ua_columns/news/ua/kl_miffy_1",
    "https://store.united-arrows.co.jp/ua_columns/news/ua/kl_miffy_2",
}
_KIDDY_SITE_SUFFIX = " | キデイランドへようこそ！"
_KIDDY_RANGE = re.compile(
    r"(?:(20\d{2})年)?(\d{1,2})月(\d{1,2})日[^。\n]{0,30}?"
    r"(?:から|[〜～~-])[^。\n]{0,30}?"
    r"(?:(20\d{2})年)?(\d{1,2})月(\d{1,2})日"
)


def _page_text(url: str, *, max_bytes: int = 200000) -> str:
    """先直抓 HTML；大型文章必要時補抓全文，失敗再走 reader markdown。"""
    h = fetch_html(url)
    if h and max_bytes > 200000 and len(h) >= 190000:
        try:
            with requests.get(
                url,
                headers={"User-Agent": HEADERS_UA},
                timeout=30,
                allow_redirects=True,
                stream=True,
            ) as response:
                response.raise_for_status()
                raw = bytearray()
                for chunk in response.iter_content(chunk_size=32768):
                    raw.extend(chunk)
                    if len(raw) >= max_bytes:
                        break
                full = bytes(raw[:max_bytes]).decode("utf-8", "replace")
                if len(full) > len(h):
                    h = full
        except Exception:
            pass
    return h or _proxy_markdown(url)


def _plain_text(text: str) -> str:
    text = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html_lib.unescape(text)).strip()


def _miffy_rows(text: str) -> list[tuple[str, str, str, str, str]]:
    rows: list[tuple[str, str, str, str, str]] = []
    seen: set[str] = set()
    for title, py, pm, pd, url in _MIFFY_ROW.findall(text or ""):
        if url not in seen:
            rows.append((title, py, pm, pd, url))
            seen.add(url)
    for url, title, py, pm, pd in _MIFFY_CARD.findall(text or ""):
        if url not in seen:
            rows.append((_plain_text(title), py, pm, pd, url))
            seen.add(url)
    return rows


def _main_article_text(page_text: str, title: str = "") -> str:
    """Limit parser signals to the article body, not latest/related sidebars."""
    visible = _plain_text(page_text)
    if title:
        needle = _plain_text(title)[:40]
        idx = visible.find(needle)
        if idx >= 0:
            visible = visible[idx:idx + 5000]
    for marker in (
        "関連記事", "最新の記事", "この記事をシェアする", "ネット通販",
        "ニュースカテゴリー", "OTHER NEWS", "RECOMMEND", "記事一覧へ戻る",
    ):
        idx = visible.find(marker)
        if idx >= 0:
            visible = visible[:idx]
    return visible


def _first_heading(md: str) -> str:
    m = re.search(r"<h1[^>]*>([\s\S]*?)</h1>", md, re.I)
    if m:
        return _plain_text(m.group(1))
    for line in md.splitlines():
        line = line.strip()
        if line.startswith("# "):
            return re.sub(r"\s+", " ", line[2:]).strip()
    return ""


def _kiddy_display_title(title: str) -> str:
    title = title.replace(_KIDDY_SITE_SUFFIX, "").strip()
    title = re.sub(r"^20\d{2}年\d{1,2}月\d{1,2}日\([^)]*\)", "", title).strip()
    title = re.sub(r"^(?:より開催|発売予定|[～〜]?スタート|!|！)+", "", title).strip()
    title = re.sub(r"^miffy style[^!！]*受注開始予定[!！]", "", title).strip()
    return title or "miffy style 店頭活動"


def _kiddy_canonical_url(url: str, title: str = "") -> str:
    """Return a verified canonical page for a reviewed Kiddy Land repost."""
    return _KIDDY_DUPLICATE_PAGE_ALIASES.get(url, url)


def _kiddy_period(title: str, detail: str, extract_dates) -> tuple[str, str]:
    ref_year_m = re.search(r"(20\d{2})年", title)
    ref_year = int(ref_year_m.group(1)) if ref_year_m else _today_date().year
    # The heading is the event's strongest date evidence. Article sidebars and
    # related links can contain unrelated ranges, so only consult the body when
    # the heading itself has no parseable date.
    title_s, title_e = extract_dates(title, ref_year=ref_year, is_html=False, scan_chars=1000)
    if not title_s:
        # Venue-specific POP UP pages can repeat a three-city schedule. The
        # first range may belong to another city, so bind dates to the venue in
        # the article title instead of taking the first range blindly.
        venue_markers = [
            marker for marker in (
                "有楽町", "大阪梅田", "札幌アピア", "札幌",
                "東京駅", "原宿", "心斎橋", "神戸", "三宮",
            )
            if marker in title
        ]
        for marker in venue_markers:
            marker_s, marker_e = _miffy_range_near_marker(
                detail, marker, ref_year, extract_dates, prefer_before=True)
            if marker_s:
                return marker_s, marker_e
    m = _KIDDY_RANGE.search(detail)
    if m:
        sy = int(m.group(1) or ref_year)
        sm, sd = int(m.group(2)), int(m.group(3))
        ey = int(m.group(4) or sy)
        em, ed = int(m.group(5)), int(m.group(6))
        if em < sm and not m.group(4):
            ey += 1
        range_s = f"{sy:04d}-{sm:02d}-{sd:02d}"
        range_e = f"{ey:04d}-{em:02d}-{ed:02d}"
        if title_s:
            if range_s == title_s:
                if range_e == range_s and re.search(r"(?:[〜～~]\s*)?スタート|よりスタート", title):
                    range_e = ""
                return range_s, range_e
            if title_e == title_s and re.search(r"(?:[〜～~]\s*)?スタート|よりスタート", title):
                title_e = ""
            return title_s, title_e
        if sy == ey and sm == em and sd == ed and re.search(r"(?:[〜～~]\s*)?スタート|よりスタート", title):
            return range_s, ""
        return range_s, range_e
    if title_s:
        if title_e == title_s and re.search(r"(?:[〜～~]\s*)?スタート|よりスタート", title):
            title_e = ""
        return title_s, title_e
    s, e = extract_dates(title + "\n" + detail, ref_year=ref_year, is_html=False, scan_chars=7000)
    if s and e == s and re.search(r"(?:[〜～~]\s*)?スタート|よりスタート", title):
        return s, ""
    return s, e


def _kiddy_location(title: str) -> tuple[str, str]:
    if "Birthday Fair" in title or "各店" in title:
        return "miffy style 各店＋キデイランド対象店", ""
    if "京都四条河原町" in title or "京都四條河原町" in title:
        return "miffy style 京都四条河原町店", "Kyoto"
    if "東京駅店" in title:
        return "miffy style 東京駅店", "Tokyo"
    if "原宿店" in title:
        return "miffy style 原宿店", "Tokyo"
    if "大阪梅田店" in title:
        return "miffy style 大阪梅田店", "Osaka"
    if "有楽町" in title:
        return "有楽町マルイ", "Tokyo"
    if "札幌" in title:
        return "札幌アピア", "Hokkaido"
    if "心斎橋" in title or "心齋橋" in title:
        return "miffy style 心齋橋PARCO店", "Osaka"
    if "神戸店" in title or "三宮店" in title:
        return "miffy style 神戸店・三宮店", "Hyogo"
    if re.search(r"miffy\s*style\s*限定", title, re.I):
        return "miffy style 各店", ""
    return "miffy style 各店＋一部キデイランド店舗", ""


def _kiddy_type(title: str) -> str:
    low = title.lower()
    if "受注" in title or "予約" in title:
        return "reservation"
    if "fair" in low or "フェア" in title or "ノベルティ" in title:
        return "campaign"
    if "pop up" in low or "popup" in low or "ポップアップ" in title:
        return "popup"
    return "new_product"


def is_kiddy_store_closure_notice(title: str) -> bool:
    return bool(re.search(r"閉店のお知らせ[。！!]?(?:\s*\|\s*キデイランド)?\s*$", title))


def _kiddy_is_out_of_scope_product(title: str) -> bool:
    if _kiddy_type(title) != "new_product":
        return False
    product = re.sub(r"miffy\s*style", "", title, flags=re.I)
    # Black Bear is Dick Bruna's separate book-cover character. A shop-branded
    # heading alone does not make its standalone goods a Miffy release.
    black_bear_only = bool(
        re.search(r"ブラック\s*・?\s*ベア|\bBlack\s*Bear\b", product, re.I)
        and not re.search(r"ミッフィー|\bmiffy\b", product, re.I)
    )
    return black_bear_only or any(
        keyword.lower() in title.lower() for keyword in _KIDDY_OUT_OF_SCOPE_PRODUCT
    )


def is_miffy_out_of_scope_collaboration(url: str) -> bool:
    canonical_url = url.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    return canonical_url in _MIFFY_BROAD_COLLABORATION_URLS


def is_miffy_zakka_overview(url: str) -> bool:
    canonical_url = url.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    return canonical_url == _MIFFY_ZAKKA_OVERVIEW.rstrip("/")


def _drop_same_day_kiddy_product_details(events: list[dict], *, today: str | None = None) -> list[dict]:
    """Keep a live broad campaign over same-day single-product pages.

    Campaigns age out after 30 days while store products stay current for 60.
    An expired campaign must not keep suppressing a still-current product page.
    """
    today_date = datetime.strptime(today or _today_iso(), "%Y-%m-%d").date()
    campaign_dates = {
        e.get("startDate", "") for e in events
        if e.get("type") == "campaign"
        and e.get("startDate")
        and "miffy style" in (e.get("title", "") + e.get("locationName", ""))
        and (today_date - datetime.strptime(e["startDate"], "%Y-%m-%d").date()).days <= 30
    }
    if not campaign_dates:
        return events
    out: list[dict] = []
    for e in events:
        is_same_day_product = (
            e.get("type") == "new_product"
            and e.get("startDate", "") in campaign_dates
            and "miffy style" in (e.get("title", "") + e.get("locationName", ""))
        )
        if not is_same_day_product:
            out.append(e)
    return out


_MIFFY_KNOWN_VENUES = [
    (
        ["有楽町マルイ", "有楽町"],
        "有楽町マルイ",
    ),
    (
        ["miffy × Cosme Kitchen", "Cosme Kitchen", "コスメキッチン"],
        "全国のCosme Kitchen・Biople対象店舗",
    ),
    (
        ["ヴィレッジヴァンガード", "Village Vanguard"],
        "全国のヴィレッジヴァンガード 197店舗",
    ),
    (
        ["KOBE PORT TOWER×Dick Bruna TABLE in KOBE Waterfront",
         "KOBE PORT TOWER", "Dick Bruna TABLE in KOBE Waterfront"],
        "KOBE PORT TOWER×Dick Bruna TABLE in KOBE Waterfront",
    ),
    (
        ["鹿児島市立美術館"],
        "鹿児島市立美術館",
    ),
    (
        ["ひろしま美術館", "広島会場"],
        "ひろしま美術館",
    ),
    (
        ["ハウステンボス", "Huis Ten Bosch"],
        "ハウステンボス",
    ),
]


def _miffy_period(title: str, detail_text: str, ref_year: int, extract_dates) -> tuple[str, str]:
    """Extract Miffy official event periods, respecting explicit extension notices."""
    s, e = extract_dates(detail_text, ref_year=ref_year, is_html=False, scan_chars=9000)
    ext = re.search(r"(20\d{2})年(\d{1,2})月(\d{1,2})日[^。]{0,30}?まで延長", detail_text)
    if ext:
        ey, em, ed = map(int, ext.groups())
        e = f"{ey:04d}-{em:02d}-{ed:02d}"
        start = re.search(r"(20\d{2})年(\d{1,2})月(\d{1,2})日[^。]{0,30}?から", detail_text)
        if start:
            sy, sm, sd = map(int, start.groups())
            s = f"{sy:04d}-{sm:02d}-{sd:02d}"
    return s, e


def _miffy_is_flower_birthday(title: str, name: str = "", detail: str = "") -> bool:
    blob = "\n".join(part for part in (title, name, detail[:1200]) if part)
    return (
        ("Flower Miffy" in blob or "フラワーミッフィー" in blob)
        and "バースデーキャンペーン" in blob
    )


def _miffy_venue_from_title(title: str, name: str = "", detail: str = "") -> str:
    if "flower miffy pop-up marche" in (title + " " + name).lower() and "横浜赤レンガ" in (title + detail):
        return "横浜赤レンガ倉庫 2号館1F"
    if "miffy style" in title.lower() and "ポップアップ" in title:
        for marker, venue in (("札幌", "札幌アピア"), ("大阪梅田", "キデイランド大阪梅田店")):
            if marker in title:
                return venue
    m = re.search(r"^(.+?)(?:にて|に|で)「", title)
    if m:
        return m.group(1).strip("・ 　")
    if _miffy_is_flower_birthday(title, name, detail):
        return "全国のフラワーミッフィー、フラワーミッフィーオンラインショップ"
    title_blob = "\n".join(part for part in (title, name) if part)
    for aliases, venue in _MIFFY_KNOWN_VENUES:
        if any(alias in title_blob for alias in aliases):
            return venue
    # The article body is a fallback only. Titles are more reliable because
    # campaign prizes and related articles may mention unrelated venues.
    for aliases, venue in _MIFFY_KNOWN_VENUES:
        if any(alias in detail for alias in aliases):
            return venue
    return ""


def _miffy_is_exhibition(title: str, name: str, detail: str = "") -> bool:
    blob = "\n".join(part for part in (title, name, detail[:1200]) if part)
    return bool(re.search(r"ミッフィー展|美術館|展開催|「[^」]+」展", blob))


def _miffy_type(title: str, name: str, detail: str = "") -> str:
    if "flower miffy pop-up marche" in (title + " " + name).lower():
        return "popup"
    blob = "\n".join(part for part in (title, name, detail[:1200]) if part)
    if "Cosme Kitchen" in blob or "コスメキッチン" in blob:
        return "new_product"
    if _miffy_is_exhibition(title, name, detail):
        return "campaign"
    if any(k in blob.lower() for k in ["カフェ", "kitchen", "おやつ", "table"]):
        return "cafe"
    if "フェア" in blob or "キャンペーン" in blob:
        return "campaign"
    return "popup"


def _miffy_display_name(title: str, name: str) -> str:
    if "miffy style" in title.lower() and "ポップアップ" in title:
        for marker in ("札幌", "大阪梅田"):
            if marker in title:
                return f"miffy style POP UP SHOP in {marker}"
    if "KOBE PORT TOWER" in title and "Night Time" in title:
        return "神戶港塔 Night Time 聯名活動"
    if _miffy_is_flower_birthday(title, name):
        return "Flower Miffy バースデーキャンペーン"
    if "ハウステンボス" in title and "バースデー" in title:
        return "ミッフィーバースデーシーズン"
    if (
        "miffy style" in title.lower()
        and "有楽町" in title
        and any(signal in title.lower() for signal in ("pop up", "popup", "ポップアップ"))
    ):
        return "miffy style POP UP SHOP in 有楽町"
    return name


def _miffy_range_near_marker(page_text: str, marker: str, ref_year: int,
                             extract_dates, *, prefer_before: bool = False) -> tuple[str, str]:
    heading = re.compile(
        rf"(?m)^#{{2,4}}\s*{re.escape(marker)}\s*$([\s\S]*?)(?=^#{{2,4}}\s|\Z)",
        re.I,
    )
    for match in reversed(list(heading.finditer(page_text or ""))):
        start, end = extract_dates(match.group(1), ref_year=ref_year,
                                   is_html=False, scan_chars=1200)
        if start:
            return start, end
    plain = _plain_text(page_text)
    marker_matches = list(re.finditer(re.escape(marker), plain, re.I))
    range_matches = list(_KIDDY_RANGE.finditer(plain))
    nearest: tuple[tuple[int, int], re.Match] | None = None
    for marker_match in marker_matches:
        for range_match in range_matches:
            if range_match.end() < marker_match.start():
                distance = marker_match.start() - range_match.end()
                range_is_before = True
            elif range_match.start() > marker_match.end():
                distance = range_match.start() - marker_match.end()
                range_is_before = False
            else:
                distance = 0
                range_is_before = True
            if distance > 500:
                continue
            score = (0 if (range_is_before or not prefer_before) else 1, distance)
            if nearest is None or score < nearest[0]:
                nearest = (score, range_match)
    if nearest:
        start, end = extract_dates(nearest[1].group(0), ref_year=ref_year,
                                   is_html=False, scan_chars=len(nearest[1].group(0)))
        if start:
            return start, end
    positions = list(re.finditer(re.escape(marker), page_text or "", re.I))
    for match in reversed(positions):
        window = (page_text or "")[match.end():match.end() + 180]
        start, end = extract_dates(window, ref_year=ref_year,
                                   is_html=False, scan_chars=len(window))
        if start:
            return start, end
    return "", ""


def _miffy_labeled_venue_period(main_text: str, venue: str, ref_year: int,
                                extract_dates) -> tuple[str, str]:
    # This official schedule lists a venue, an address, and a period per row.
    # A missing period must not borrow the next city's dates or giveaway dates.
    day = r"(?:20\d{2}年)?\d{1,2}月\d{1,2}日(?:\s*[(（][月火水木金土日祝・]+[)）])?"
    row = re.search(
        rf"場所\s*[:：]\s*{re.escape(venue)}\s+(?:住所\s*[:：][^:：]{{1,120}}?\s+)?"
        rf"期間\s*[:：]\s*(?P<period>{day}\s*(?:から|[〜～~－-])\s*{day})",
        main_text,
    )
    if not row:
        return "", ""
    period = row.group("period")
    return extract_dates(period, ref_year=ref_year, is_html=False, scan_chars=len(period))


def _miffy_multi_venue_events(
    title: str,
    url: str,
    page_text: str,
    ref_year: int,
    extract_dates,
    correct_city,
    *,
    today: str | None = None,
) -> list[dict] | None:
    specs: list[tuple[str, str]] | None = None
    labeled_schedule = url == _MIFFY_MIIA_WINTER_POPUP
    if labeled_schedule:
        specs = [
            ("DICK BRUNA STAND BY MIIA POP UP SHOP in 名古屋", "JR名古屋タカシマヤ8F"),
            ("DICK BRUNA STAND BY MIIA POP UP SHOP in 横浜", "ジョイナス横浜3F"),
            ("DICK BRUNA STAND BY MIIA POP UP SHOP in 原宿", "ラフォーレ原宿4F"),
        ]
    elif "miffy style POP UP SHOP" in title and all(
        venue in title for venue in ("有楽町", "梅田", "札幌")
    ):
        specs = [
            ("miffy style POP UP SHOP in 有楽町", "有楽町マルイ"),
            ("miffy style POP UP SHOP in 大阪梅田", "キデイランド大阪梅田店"),
            ("miffy style POP UP SHOP in 札幌", "札幌アピア"),
        ]
    elif "Dick Bruna TABLE POP-UP SHOP" in title and "神戸阪急" in title and "あべのハルカス" in title:
        specs = [
            ("Dick Bruna TABLE POP-UP SHOP in 神戸阪急", "神戸阪急"),
            ("Dick Bruna TABLE POP-UP SHOP in あべのハルカス近鉄本店", "あべのハルカス近鉄本店"),
        ]
    if specs is None:
        return None

    today = today or _today_iso()
    main_text = ""
    if labeled_schedule:
        # Reader Markdown retains all product-image URLs before the schedule.
        # Start at the schedule heading so the article title's scan limit does
        # not cut off any venue rows. Still strip end-of-article navigation.
        information = re.search(
            r"^#{2,4}[ \t]+information[ \t]*\r?$|<h2\b[^>]*>\s*information\s*</h2>",
            page_text,
            re.I | re.M,
        )
        main_text = (
            _main_article_text(page_text[information.end():])
            if information else _main_article_text(page_text, title)
        )
    parsed_specs: list[tuple[str, str, str, str]] = []
    for display_name, venue in specs:
        if labeled_schedule:
            start, end = _miffy_labeled_venue_period(main_text, venue, ref_year, extract_dates)
            if not end or end < start:
                return []
        else:
            start, end = _miffy_range_near_marker(page_text, venue, ref_year, extract_dates)
        # A roundup page may only say that locations open "from time to time"
        # and expose one generic date near the venue list. Partial extraction
        # would assign that date to the wrong branch, so fail closed unless the
        # page provides a venue-bound range for every listed stop.
        if not start:
            return []
        parsed_specs.append((display_name, venue, start, end))

    out: list[dict] = []
    for display_name, venue, start, end in parsed_specs:
        if end and end < today:
            continue
        city = correct_city(venue, display_name) if correct_city else ""
        out.append({
            "brand": "miffy",
            "title": f"Miffy {display_name}",
            "type": "popup",
            "country": "JP",
            "city": city or "",
            "locationName": venue,
            "startDate": start,
            "endDate": end or "",
            "summaryZh": f"Miffy 官方快閃店「{display_name}」於{venue}期間限定登場，販售限定與先行商品。",
            "needReservation": False,
            "hasLimitedGoods": True,
            "tags": ["米飛兔", "快閃店", "限定周邊", "日本"],
            "id": _stable_id("mi", f"{url}|{venue}"),
            "sourceType": "official_site",
            "createdAt": today,
            "sourceTitle": f"{title} - dickbruna.jp",
            "sourceUrl": url,
        })
    return out


def _miffy_osaka_zakka_event(title: str, detail_text: str, *, today: str) -> dict | None:
    venue = "あべのハルカス近鉄本店 ウイング館4階第2催会場"
    normalized = detail_text.translate(str.maketrans("（）", "()"))
    period = re.search(rf"期間\s*[:：]?\s*{_JP_DATE_RANGE}", normalized)
    if not period or not re.search(rf"会場\s*[:：]?\s*{re.escape(venue)}", normalized):
        return None
    start, end = _date_range_to_iso(*period.groups())
    try:
        if date.fromisoformat(start) > date.fromisoformat(end) or end < today:
            return None
    except ValueError:
        return None
    return {
        "brand": "miffy",
        "title": "Miffy ミッフィーzakkaフェスタ あべのハルカス近鉄本店",
        "type": "popup",
        "country": "JP",
        "city": "Osaka",
        "locationName": venue,
        "startDate": start,
        "endDate": end,
        "summaryZh": "米飛兔雜貨祭現場販售 10 週年紀念商品與活動限定周邊，共 1,000 項以上商品。1 月 3 日及 4 日的部分入場時段採事前預約，詳情見場館公告。",
        "needReservation": False,
        "hasLimitedGoods": True,
        "tags": ["米飛兔", "雜貨祭", "10 週年", "快閃店", "限定周邊"],
        "id": _stable_id("mi", _MIFFY_OSAKA_ZAKKA),
        "sourceType": "official_site",
        "createdAt": today,
        "sourceTitle": f"{title} - dickbruna.jp",
        "sourceUrl": _MIFFY_OSAKA_ZAKKA,
    }


def _miffy_special_single_event(title: str, url: str, detail_text: str,
                                ref_year: int, extract_dates,
                                correct_city) -> dict | None:
    if "ブルーナフェア" not in title:
        return None
    start, _ = _miffy_period(title, detail_text, ref_year, extract_dates)
    if not start:
        return None
    location = "日本全國 Bruna 商品販售店"
    return {
        "brand": "miffy",
        "title": "Miffy 全國 Bruna Fair 限定購物袋贈禮",
        "type": "campaign",
        "country": "JP",
        "city": "",
        "locationName": location,
        "startDate": start,
        "endDate": "",
        "summaryZh": "日本全國 Bruna 商品販售店自2026年10月10日起舉辦 Bruna Fair；購買含稅滿2,000日圓贈限定購物袋，數量有限、送完為止。",
        "needReservation": False,
        "hasLimitedGoods": True,
        "tags": ["米飛兔", "Bruna Fair", "店頭贈品", "數量限定", "日本"],
        "id": _stable_id("mi", url),
        "sourceType": "official_site",
        "createdAt": _today_iso(),
        "sourceTitle": f"{title} - dickbruna.jp",
        "sourceUrl": url,
    }


def _miffy_imabari_towel_art_event(title: str, detail_text: str, ref_year: int,
                                  extract_dates, *, today: str) -> dict | None:
    """Require the main paid gallery and the exhibition's own limited goods."""
    venue = "タオル美術館5階 有料ギャラリー"
    period = re.search(r"期間\s*(20\d{2}年.{0,55})", detail_text)
    if not (
        "タオルアート展" in title
        and re.search(r"タオル美術館\s*5階\s*有料ギャラリー", detail_text)
        and "ここでしか手に入らない限定グッズ" in detail_text
        and period
    ):
        return None
    start, end = extract_dates(period[1], ref_year=ref_year, is_html=False)
    if not start or not end or end < start or end < today:
        return None
    return {
        "brand": "miffy", "type": "campaign", "country": "JP", "city": "Ehime",
        "title": "Miffy ディック・ブルーナ タオルアート展　タオル美術館",
        "locationName": venue, "startDate": start, "endDate": end,
        "needReservation": False, "hasLimitedGoods": True,
        "id": _stable_id("mi", _MIFFY_IMABARI_TOWEL_ART),
        "sourceType": "official_site", "createdAt": today,
        "sourceTitle": f"{title} - dickbruna.jp", "sourceUrl": _MIFFY_IMABARI_TOWEL_ART,
    }


def fetch_kiddyland_miffy_events(extract_dates, correct_city, max_articles=8, fresh_days=45) -> list[dict]:
    """解析 Kiddy Land / miffy style 站內搜尋的近期 Miffy 店頭活動與新品。零 Gemini。"""
    md = _page_text(_KIDDY_MIFFY_SEARCH)
    if not md:
        print("    ⚠️  Kiddy Land miffy 搜尋抓取失敗（直連＋代理都不行）")
        return []
    today = _today_iso()
    out, seen = [], set()
    urls = list(dict.fromkeys(_KIDDY_MIFFY_LINK.findall(md)))
    for url in urls[:max_articles * 4]:
        if len(out) >= max_articles:
            break
        if url in seen or is_miffy_out_of_scope_collaboration(url):
            continue
        detail = _page_text(url)
        if not detail:
            continue
        title = _first_heading(detail)
        if not title or not any(k.lower() in title.lower() for k in ["miffy", "ミッフィー"]):
            continue
        canonical_url = _kiddy_canonical_url(url, title)
        if canonical_url in seen:
            continue
        detail_text = _main_article_text(detail, title)
        if any(k in title for k in _KIDDY_SKIP) or is_kiddy_store_closure_notice(title):
            continue
        if _kiddy_is_out_of_scope_product(title):
            continue
        ref_year_m = re.search(r"(20\d{2})年", title)
        ref_year = int(ref_year_m.group(1)) if ref_year_m else _today_date().year
        multi_venue = _miffy_multi_venue_events(
            title, canonical_url, detail_text, ref_year, extract_dates, correct_city, today=today)
        if multi_venue is not None:
            out.extend(multi_venue)
            seen.add(canonical_url)
            continue
        pub_m = re.search(r"On\s+(\d{1,2})月\s*(\d{1,2}),\s*(20\d{2})", detail_text)
        if pub_m:
            try:
                pub = date(int(pub_m.group(3)), int(pub_m.group(1)), int(pub_m.group(2)))
                if (_today_date() - pub).days > fresh_days:
                    continue
            except ValueError:
                pass
        s, e = _kiddy_period(title, detail_text, extract_dates)
        if not s:
            continue
        # 沒有結束日的 Kiddy Land 新品/店頭活動讓過期規則處理；有結束日且已過期則略過。
        if e and e < today:
            continue
        loc, fallback_city = _kiddy_location(title)
        city = correct_city(title, loc) or fallback_city
        typ = _kiddy_type(title)
        summary = "Miffy style / Kiddy Land 店頭活動，販售或受注 Miffy 相關新品與限定／先行商品。"
        if "Birthday Fair" in title:
            summary = "miffy’s Birthday 2026 生日活動於 miffy style 與 Kiddy Land 指定店舖登場，販售生日限定商品並提供店頭特典。"
        elif "ノベルティ" in title:
            summary = f"miffy style 各店自 {s} 起舉辦店頭購入特典活動，贈品送完為止，線上店不適用。"
        elif typ == "reservation":
            summary = "Miffy 聯名商品於 miffy style 店頭期間限定受注，需於指定期間到店辦理。"
        elif typ == "new_product":
            summary = "Miffy style 店頭限定新品發售；若同日已有較大的店頭活動，單品頁不另列為正式情報。"
        if "干支ひつじ" in title:
            summary = "miffy style 各店推出生肖羊系列限定新品，部分品項與店內贈品僅於實體店提供。"
        elif (
            ("京都四条河原町限定" in title or "京都四條河原町限定" in title)
            and "ミッフィーマスコット" in title
        ):
            summary = "miffy style 京都四條河原町店推出店舖限定的巫女造型米飛兔小布偶。"
        display_title = _kiddy_display_title(title)
        out.append({
            "brand": "miffy",
            "title": "Miffy " + display_title,
            "type": typ,
            "country": "JP", "city": city or "",
            "locationName": loc,
            "startDate": s, "endDate": e or "",
            "summaryZh": summary,
            "needReservation": typ == "reservation" or "抽選" in title or "予約" in title,
            "hasLimitedGoods": True,
            "tags": ["米飛兔", "miffy style", "日本"],
            "id": _stable_id("mi", canonical_url),
            "sourceType": "official_site", "createdAt": today,
            "sourceTitle": f"{title} - キデイランド",
            "sourceUrl": canonical_url,
        })
        seen.add(canonical_url)
    return _drop_same_day_kiddy_product_details(out, today=today)


def fetch_miffy_events(extract_dates, correct_city, max_articles=16, fresh_days=80) -> list[dict]:
    """解析 dickbruna.jp 活動與全部消息列表，逐篇抓開催期間。零 Gemini。"""
    out: list[dict] = []
    rows = _miffy_rows(_page_text(_MIFFY_LIST))
    rows.extend(_miffy_rows(_page_text(_MIFFY_NEWS_LIST)))
    if not rows:
        print("    ⚠️  Miffy dickbruna 活動與消息列表無可解析的項目")
        return fetch_kiddyland_miffy_events(extract_dates, correct_city)
    today = _today_iso()
    current_date = date.fromisoformat(today)
    seen = set()
    for title, py, pm, pd, url in rows:
        if len(out) >= max_articles:
            break
        title = re.sub(r"\s+", " ", title).strip()
        if url in seen or is_miffy_out_of_scope_collaboration(url) or is_miffy_zakka_overview(url):
            continue
        # The official publisher reposts the already verified Benelic event.
        if url == _MIFFY_KITASENJU_NOTICE:
            continue
        # 類別過濾：只收購物型活動
        if not any(k in title.lower() for k in _MIFFY_INCLUDE):
            continue
        if any(k.lower() in title.lower() for k in _MIFFY_EXCLUDE):
            continue
        # 發布太舊的略過（避免翻到去年活動）
        try:
            if (current_date - date(int(py), int(pm), int(pd))).days > fresh_days:
                continue
        except ValueError:
            pass
        if url == _MIFFY_OSAKA_ZAKKA:
            detail = _page_text(url)
            osaka_event = _miffy_osaka_zakka_event(
                title, _main_article_text(detail, title), today=today)
            if osaka_event:
                out.append(osaka_event)
            seen.add(url)
            continue
        if url == _MIFFY_IMABARI_TOWEL_ART:
            detail = _main_article_text(_page_text(url), title)
            towel_art = _miffy_imabari_towel_art_event(title, detail, int(py), extract_dates, today=today)
            if towel_art:
                out.append(towel_art)
            seen.add(url)
            continue
        detail = _proxy_markdown(url) or _page_text(url)
        if not detail:
            continue
        detail_text = _main_article_text(detail, title)
        multi_venue = _miffy_multi_venue_events(
            title, url, detail, int(py), extract_dates, correct_city)
        if multi_venue is not None:
            out.extend(multi_venue)
            seen.add(url)
            continue
        special_event = _miffy_special_single_event(
            title, url, detail_text, int(py), extract_dates, correct_city)
        if special_event:
            out.append(special_event)
            seen.add(url)
            continue
        s, e = _miffy_period(title, detail_text, int(py), extract_dates)
        if not s or (e and e < today):     # 抓不到期間、或已過期 → 跳過
            continue
        seen.add(url)
        name_m = re.search(r"「([^」]+)」", title)
        name = name_m.group(1) if name_m else title
        venue = _miffy_venue_from_title(title, name, detail_text) or name
        loc = venue or name
        city = correct_city(venue, title)
        display_name = _miffy_display_name(title, name)
        is_birthday_fair = "birthday" in title.lower() and "miffy style" in title.lower()
        is_flower_birthday = _miffy_is_flower_birthday(title, name, detail_text)
        is_exhibition = _miffy_is_exhibition(title, name, detail_text)
        if is_birthday_fair:
            display_name = "miffy’s Birthday 2026"
            loc = "miffy style 各店＋キデイランド対象店"
            city = ""
        elif is_flower_birthday:
            display_name = "Flower Miffy バースデーキャンペーン"
            loc = "全国のフラワーミッフィー、フラワーミッフィーオンラインショップ"
            city = ""
        elif is_exhibition and f"「{display_name}」展" in title and not display_name.endswith("展"):
            display_name = f"{display_name}展"
        short_title = "神戶港塔 Night Time" in display_name
        display_title = (
            f"Miffy {display_name}" if is_birthday_fair or is_flower_birthday or short_title or _norm(display_name) == _norm(venue)
            else f"Miffy {display_name}　{venue}"
        )
        out.append({
            "brand": "miffy",
            "title": display_title.strip(),
            "type": "campaign" if is_birthday_fair or is_flower_birthday else _miffy_type(title, name, detail_text),
            "country": "JP", "city": city or "",
            "locationName": loc,
            "startDate": s, "endDate": e or "",
            "summaryZh": (
                "miffy’s Birthday 2026 生日活動於 miffy style 與 Kiddy Land 指定店舖登場，販售生日限定商品並提供店頭特典。"
                if is_birthday_fair
                else (
                    "Flower Miffy 全門市與線上商店自2026年6月19日起舉辦 Miffy 生日活動，單筆消費滿 8,800 日圓贈送限定斜背袋，贈品送完為止。"
                    if is_flower_birthday
                    else (
                        f"Miffy（米飛兔）官方展覽「{display_name}」於{venue}舉辦，展期為{s}至{e or '未定'}。"
                        if is_exhibition
                        else (
                            "日本全國197間Village Vanguard舉辦Miffy手寫溫度主題活動，"
                            "購買指定金額可獲限定明信片、紙袋及抽獎序號。"
                            if "てがきのぬくもりフェア" in title
                            else (
                                "Miffy與Cosme Kitchen聯名商品第3彈於日本全國Cosme Kitchen、"
                                "Biople等實體店發售，共18款美妝與生活雜貨。"
                                if "Cosme Kitchen" in title or "コスメキッチン" in title
                                else f"Miffy（米飛兔）官方活動「{display_name}」於{venue}期間限定登場，販售限定周邊／餐點。"
                            )
                        )
                    )
                )
            ),
            "needReservation": False, "hasLimitedGoods": False if is_exhibition else True,
            "tags": (
                ["米飛兔", "Flower Miffy", "生日活動", "日本"]
                if is_flower_birthday else ["米飛兔", "展覽" if is_exhibition else "期間限定", "日本"]
            ),
            "id": _stable_id("mi", url),
            "sourceType": "official_site", "createdAt": today,
            "sourceTitle": f"{title} - dickbruna.jp",
            "sourceUrl": url,
        })
    have_birthday = any("Birthday 2026" in e.get("title", "") for e in out)
    kiddy_events = fetch_kiddyland_miffy_events(extract_dates, correct_city)
    if have_birthday:
        kiddy_events = [
            e for e in kiddy_events
            if "miffystyle_birthday2026" not in e.get("sourceUrl", "")
        ]
    out.extend(kiddy_events)
    return out


# 官方來源總入口：PR TIMES（待萃取 item）+ 之後新增來源在這裡串接
def fetch_official(brand: str) -> list[dict]:
    return fetch_prtimes(brand) if brand in ACTIVE_BRANDS else []


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    for b in ACTIVE_BRANDS:
        print(f"\n=== {b} ===")
        for it in fetch_official(b):
            print(f"  [{it['pubDate'][:16] or 'no-date'}] {it['title'][:60]}")
