"""
角色情報雷達 — 自動抓取腳本

需要 AI API key（擇一）：
  - Anthropic Claude：ANTHROPIC_API_KEY=sk-ant-...  （console.anthropic.com，新帳號 $5 免費額度）
  - Google Gemini：  GEMINI_API_KEY=AIza...         （aistudio.google.com，完全免費）

在 scraper/.env 填入其中一個，例如：
  GEMINI_API_KEY=AIzaSy...

用法：
  python scrape.py              # 抓取全部品牌
  python scrape.py --brand pokemon
"""

import argparse
import html
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
import uuid
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests

from active_brands import ACTIVE_BRANDS, MAX_ARTICLES_PER_BRAND
from display_zh import apply_event_display, carry_event_display, event_display_errors
from translation_pending import write_pending
from verify_links import check_url, page_mentions  # 存檔前驗證來源連結：連得過去 + 內容與品牌相關
from official_sources import (fetch_official, fetch_pokemon_popups, fetch_pokemon_cafe_events,
                              fetch_pokemon_store_events,
                              fetch_pokemon_jp_goods,
                              fetch_pokemon_tw_goods,
                              fetch_miffy_events,
                              is_miffy_out_of_scope_collaboration,
                              _kiddy_is_out_of_scope_product)  # 官方來源：PR TIMES + 結構化排程頁

# Windows 終端機 UTF-8 輸出 + 關閉緩衝（即時看到進度）
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

DATA_DIR = Path(__file__).parent.parent / "data"
EVENTS_JSON = DATA_DIR / "events.json"
UPDATE_DIFF_JSON = DATA_DIR / "today_updates.json"
LAST_UPDATED_JSON = DATA_DIR / "last_updated.json"
RUN_METRICS_JSON = Path(__file__).parent / "run_metrics.json"
TAIPEI_TZ = timezone(timedelta(hours=8))


def taipei_today(now: datetime | None = None) -> str:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(TAIPEI_TZ).date().isoformat()


TODAY = taipei_today()
MAX_PER_BRAND = MAX_ARTICLES_PER_BRAND  # 空出的額度可供其他啟用品牌使用


def new_run_metrics(brands: list[str], official_only: bool, backend) -> dict:
    """Create a public-safe run summary without exposing API key values."""
    kind = backend[0] if backend else "none"
    key_count = len(backend[1]) if backend else 0
    return {
        "schemaVersion": 1,
        "runDate": TODAY,
        "generatedAt": "",
        "officialOnly": bool(official_only),
        "aiBackend": kind,
        "aiUnavailable": not official_only and backend is None,
        "keyCount": key_count,
        "exhaustedKeyCount": 0,
        "keyRotationCount": 0,
        "rateLimited": False,
        "structuredSourceFailures": [],
        "rssSourceFailures": [],
        "unattemptedArticles": [],
        "translationPendingCount": 0,
        "extractionFailureCount": 0,
        "newRecordCount": 0,
        "finalEventCount": 0,
        "todayNewCount": 0,
        "removedCount": 0,
        "brands": {
            brand: {
                "articlesFound": 0,
                "eligibleArticles": 0,
                "processedArticles": 0,
                "pendingArticles": 0,
                "retryableFailures": 0,
                "addedRecords": 0,
                "capReached": False,
                "skippedDueRateLimit": False,
            }
            for brand in brands
        },
    }


def save_run_metrics(metrics: dict) -> None:
    metrics["generatedAt"] = datetime.now(TAIPEI_TZ).isoformat(timespec="seconds")
    RUN_METRICS_JSON.write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

# ── RSS 搜尋條件 ───────────────────────────────────────────────────────────────

RSS_QUERIES = {
    "pokemon": [
        ("ポケモンセンター 新商品 OR ポップアップ OR 期間限定 OR 発売", False),
        ("寶可夢 台灣 OR 台北 快閃 OR 新品 OR 活動", True),
    ],
    "miffy": [
        ("ミッフィー グッズ OR ポップアップ OR カフェ OR 期間限定", False),
        ("miffy style OR ミッフィースタイル OR キデイランド ミッフィー 発売 OR フェア", False),
        ("Miffy 米飛 台灣 OR 台北 OR 台中 快閃 OR 展覧", True),
    ],
}

BRAND_KEYWORDS = {
    "pokemon":  ["ポケモン", "pokemon", "寶可夢", "pokémon"],
    "miffy":    ["ミッフィー", "miffy", "米飛"],
    "chiikawa": ["ちいかわ", "chiikawa", "吉伊卡哇"],
    "sanrio":   ["サンリオ", "sanrio", "三麗鷗", "ハローキティ", "マイメロ",
                 "シナモロール", "ポムポムプリン", "クロミ", "大耳狗", "玉桂狗"],
}

BRAND_LABELS = {
    "pokemon":  "Pokémon（寶可夢）",
    "miffy":    "Miffy（米飛兔）",
    "chiikawa": "Chiikawa（吉伊卡哇）",
    "sanrio":   "Sanrio（三麗鷗）",
}

# 地點關鍵字 → 正確城市（確定性對照，用來修正 AI 猜錯的城市）
# 城市不限於原本 8 個，任何有情報的地點都應正確標示
AREA_TO_CITY = {
    "Tokyo":    ["東京", "渋谷", "澀谷", "池袋", "銀座", "新宿", "原宿", "表参道", "表參道",
                  "スカイツリー", "晴空塔", "ソラマチ", "押上", "自由が丘", "自由之丘",
                  "お台場", "丸の内", "浅草", "上野", "中野", "吉祥寺", "多摩", "立川",
                  "有楽町", "有樂町",
                  "むさし村山", "武蔵村山", "町田", "羽田", "北千住", "蒲田", "グランデュオ蒲田",
                  "ピューロランド", "Puroland", "彩虹樂園", "サンリオピューロランド"],
    "Iwate":    ["岩手", "盛岡", "カワトク", "パルクアベニュー・カワトク"],
    "Osaka":    ["大阪", "梅田", "心斎橋", "心齋橋", "なんば", "難波", "中之島", "天王寺",
                 "ルクア", "LUCUA", "グランフロント", "万博", "あべの", "泉北"],
    "Kyoto":    ["京都", "KYOTO", "河原町", "嵐山", "四条"],
    "Fukuoka":  ["福岡", "博多", "天神", "キャナルシティ", "キャナル", "直方"],
    "Nagoya":   ["名古屋", "栄", "ラシック", "名駅", "大須"],
    "Nagasaki": ["長崎", "ハウステンボス", "豪斯登堡", "Huis Ten Bosch", "佐世保"],
    "Saitama":  ["埼玉", "羽生", "Hanyu", "大宮", "Omiya", "越谷", "Koshigaya",
                 "レイクタウン", "Laketown", "川越", "川口", "八木橋", "熊谷"],
    "Hokkaido": ["北海道", "札幌", "小樽", "函館", "新千歳", "千歳"],
    "Okinawa":  ["沖縄", "沖繩", "那覇", "NAHA", "ライカム", "南風原"],
    "Kanagawa": ["神奈川", "横浜", "横濱", "橫濱", "川崎", "みなとみらい", "ワールドポーターズ",
                  "武蔵溝ノ口", "溝ノ口", "マルイファミリー溝口"],
    "Hyogo":    ["兵庫", "神戸", "神戶", "Kobe", "KOBE", "西宮", "三宮", "伊丹", "姫路", "ピオレ"],
    "Hiroshima":["広島", "廣島", "Hiroshima"],
    "Kagoshima":["鹿児島", "鹿兒島", "Kagoshima", "KAGOSHIMA BAY"],
    "Mie":      ["三重", "四日市", "津南"],
    "Miyagi":   ["仙台", "宮城", "名取", "新利府", "利府"],
    "Chiba":    ["千葉", "舞浜", "幕張", "柏高島屋", "船橋", "TOKYO-BAY", "津田沼", "イオンモール木更津"],
    "Niigata":  ["新潟", "亀田", "新発田"],
    "Okayama":  ["岡山", "倉敷"],
    "Tottori":  ["鳥取", "日吉津", "米子"],
    "Nara":     ["奈良", "橿原"],
    "Fukushima":["福島", "いわき", "ハワイアンズ", "郡山"],
    "Nagano":   ["長野", "須坂", "ながの東急"],
    "Gunma":    ["群馬", "高崎", "太田"],
    "Toyama":   ["富山", "高岡", "ファボーレ"],
    "Fukui":    ["福井", "ショッピングシティベル", "ショッピングシティ・ベル"],
    "Gifu":     ["岐阜", "各務原"],
    "Miyazaki": ["宮崎"],
    "Yamanashi":["山梨", "甲府", "昭和", "岡島"],
    "Aomori":   ["青森", "Aomori", "弘前", "イオンモール下田"],
    "Akita":    ["秋田"],
    "Aichi":    ["愛知", "豊田", "名古屋", "常滑", "大高", "岡崎", "中部国際空港", "セントレア"],
    "Shizuoka": ["静岡", "靜岡", "富士宮", "浜松", "遠鉄", "セノバ", "磐田"],
    "Yamaguchi":["山口", "小野田", "おのだ"],
    "Saga":     ["佐賀", "佐贺", "佐賀大和"],
    "Wakayama": ["和歌山", "Wakayama"],
    "Kochi":    ["高知", "Kochi"],
    "Ehime":    ["愛媛", "今治", "松山", "新居浜"],
    "Tochigi":  ["栃木", "宇都宮", "FKD", "イオンモール佐野新都市"],
    "Ishikawa": ["石川", "金沢", "金澤", "香林坊", "新小松"],
    "Ibaraki":  ["茨城", "水戸", "内原", "京成百貨店"],
    "NewTaipei": ["新北", "板橋大遠百", "林口三井", "三井OUTLET林口"],
    "Taipei":   ["台北", "臺北", "信義", "西門", "微風", "南山", "華山", "中山",
                 "松山", "內湖", "101"],
    "Taichung": ["台中", "臺中", "草悟", "勤美"],
    "Changhua": ["彰化", "八卦山"],
    "Hsinchu":  ["新竹"],
    "Kaohsiung":["高雄", "漢神", "夢時代", "草衙"],
    "Tainan":   ["台南", "臺南"],
    "Taoyuan":  ["桃園", "中壢"],
}

def correct_city(*texts) -> str | None:
    """從地點/標題文字判斷正確城市；找不到回 None（不亂猜）。"""
    # Callers pass concrete location first and broad titles afterwards. Scan
    # each field separately so a brand name such as 東京ばな奈 cannot override
    # an explicit venue such as 秋田駅ビル.
    for text in texts:
        if not text:
            continue
        for city, kws in AREA_TO_CITY.items():
            for kw in kws:
                if kw in text:
                    return city
    return None

DEFAULT_BRANDS = list(ACTIVE_BRANDS)

# 標題含這些字 → 在打 AI 之前就先丟掉（明顯不是「專程去逛」的目標，省 API 額度）
NOISE_KEYWORDS = [
    # 超商 / 量販 / 百元店
    "セブン", "ローソン", "ファミマ", "ファミリーマート", "ドンキ", "ドン・キホーテ",
    "驚安", "唐吉訶德", "唐企鵝", "DAISO", "ダイソー", "ダイソ", "セリア", "キャンドゥ",
    "100円", "100均", "百円", "百元", "全家", "7-11", "統一超",
    # 藥妝 / 藥局（聯名小商品上架，順手買非專程去逛目標）
    "薬局", "ドラッグストア", "ドラッグ", "スギ薬局", "マツキヨ", "マツモトキヨシ",
    "ウエルシア", "ツルハ", "サンドラッグ", "ココカラ", "クスリのアオキ",
    "屈臣氏", "康是美",
    # 食品 / 飲料 / 零食
    "グミ", "ヨーグルト", "ボトル", "ドリンク", "醤油", "しょうゆ", "キャンディ",
    "チョコ", "お菓子", "リポビタン", "ポカリ", "ビール", "カステラ", "焼き", "本舗",
    "ベーカリー", "むちゃうま", "ソフビ",
    # 媒體 / 動畫 / 手遊
    "映画", "予告", "声優", "主題歌", "アプリ", "ぽけっと", "ゲーム",
    "劇場版", "預告", "聲優", "手遊", "動畫", "電影",
    "Pokémon GO", "Pokemon GO", "ポケモンGO", "寶可夢GO",
    # 卡牌／遊戲衍生商品（即使改成實體週邊，仍不在本專案範圍）
    "ポケポケ", "pokemon tcg pocket", "trading card game pocket",
    "ポケカ", "カードゲーム", "トレーディングカード", "集換式卡牌",
    # 金融產品／信用卡申辦
    "エポスカード",
    # 隨機販售 / 開箱 / 夾娃娃機景品（非「去逛買」目標）
    "ガチャ", "カプセル", "扭蛋", "轉蛋", "盲盒", "開箱", "レビュー", "ガチレビュー",
    "付録", "レポ", "夾娃娃機", "ナムコ", "景品", "プライズ", "クレーンゲーム",
    "アミューズメント", "UFOキャッチャー",
    # 廣泛通路抽賞（書店/便利商店/玩具店等上架，不是特定現場活動）
    "一番くじ", "一番賞",
    # 廣泛通路限定品，不是角色專門店或活動會場
    "郵便局",
    # 冷卻片 / 文具雜貨小物（順手買，非專程）
    "冷却シート", "スマ冷え", "チャーム", "シール",
    # 海外（非日台）
    "香港", "上海", "ソウル", "韓国",
]

def is_noise(title: str) -> bool:
    lower = (title or "").lower()
    return any(kw.lower() in lower for kw in NOISE_KEYWORDS)

# 體育 / 路跑 / 棒球：體驗活動非購物情報。這類關鍵字可安全地對「標題＋摘要＋內文」
# 全面比對（不像食品/飲料字會誤殺「咖啡廳有飲料攤」之類的正當活動）。
SPORTS_NOISE = [
    "路跑", "マラソン", "ランニング", "ラン大会", "始球式", "開球", "開跑", "起跑",
    "棒球", "野球", "プロ野球", "中職", "球團", "球場", "スタジアム", "ドーム主題",
]

def is_sports_noise(*texts) -> bool:
    blob = " ".join(t for t in texts if t)
    return any(kw in blob for kw in SPORTS_NOISE)

# 多活動「彙整／懶人包」型報導：一篇雜揉多個活動、無單一明確檔期與地點。這類文章的價值在
# 「列出有哪些活動」，而非單一可信來源——真正值得收的活動會由其官方頁或單一新聞各自帶入，
# 故彙整文一律略過（符合「準確>覆蓋」：只有彙整文提到、無其他來源佐證者，本就該捨）。
# 關鍵詞刻意收斂，避免誤殺正當的單一活動攻略文（如「特展攻略…票價整理」不含下列詞）。
ROUNDUP_KEYWORDS = ["懶人包", "總整理", "行事曆", "整理包", "まとめ", "総まとめ"]

def is_roundup_title(title: str) -> bool:
    return any(kw in (title or "") for kw in ROUNDUP_KEYWORDS)

GENERIC_MERCH_TITLE_KEYWORDS = (
    "新商品登場", "新商品", "新作グッズ", "新作アイテム", "新グッズ",
    "商品情報", "発売開始", "発売", "開賣", "登場", "グッズ",
)

APPAREL_PRODUCT_KEYWORDS = (
    "聯名鞋", "鞋款", "クロッグ", "フットウェア",
    "服裝", "服装", "服飾", "衣服", "衣料", "衣類", "衣著",
    "アパレル", "ウェア", "wear",
    "tシャツ", "t-shirt", "tee", "シャツ", "パーカー", "スウェット",
    "ワンピース", "ブラウス", "ジャケット", "コート", "カーディガン",
    "童裝", "童装", "子供服", "キッズ服", "キッズウェア", "ベビー服",
    "ルームウェア", "パジャマ", "ソックス", "靴下", "襪子",
    "アプレ レ クール", "après les cours", "apres les cours", "スクラブ",
)

OUT_OF_SCOPE_PRODUCT_KEYWORDS = (
    # 美妝／保養品與可穿戴飾品的一般新品不收。
    "コスメ", "化粧", "スキンケア", "美妝", "化妝", "保養品",
    "コスメパレット", "化粧パレット", "化妝盤", "mitea organic",
    "ジュエリー", "ネックレス", "ピアス", "イヤリング",
    "首飾", "耳環", "珠寶", "q-pot.",
)

ONLINE_ONLY_SIGNALS = (
    "公式web shop", "web shop", "webショップ", "オンラインショップ",
    "オンラインストア", "ポケモンセンターオンライン", "pokemon center online",
    "公式ecサイト", "仮想待合室", "virtual waiting room",
    "通販", "網路商店", "線上商店", "線上預購",
)

ONLINE_STORE_PHRASES = (
    "ポケモンセンターオンライン", "pokemon center online",
    "寶可夢中心線上商店", "宝可梦中心线上商店",
)

PHYSICAL_STORE_SIGNALS = (
    "pokemon center", "pokémon center", "ポケモンセンター", "寶可夢中心", "宝可梦中心",
    "pokemon center taipei", "台灣寶可夢中心", "台北寶可夢中心",
    "miffy style", "キデイランド", "kiddy land",
    "ちいかわらんど", "ちいかわもぐもぐ本舗", "もぐもぐ本舗",
    "pop up", "popup", "ポップアップ", "快閃", "期間限定店",
    "店頭", "店舗", "店舖", "店鋪", "門市", "實體店", "実店舗", "各店",
    "会場", "會場", "会期", "場館", "百貨", "商場", "モール", "mall",
    "カフェ", "cafe", "レストラン", "restaurant", "ベーカリー", "出張所",
)

FIRST_PARTY_PRODUCT_DOMAINS = (
    "pokemon.co.jp", "pokemon.com.tw", "tw.portal-pokemon.com",
    "chiikawa-info.jp", "chiikawa-market.com", "chiikawamogumogu.jp",
    "chiikawapark-tokyo.jp", "contents-abema.com",
    "dickbruna.jp", "miffykitchenbakery.jp", "kiddyland.co.jp",
)

DESTINATION_STORE_SIGNALS = (
    "pokemon center", "pokémon center", "ポケモンセンター",
    "寶可夢中心", "宝可梦中心", "miffy style", "キデイランド", "kiddy land",
    "flower miffy", "フラワーミッフィー", "ちいかわらんど",
    "ちいかわもぐもぐ本舗", "もぐもぐ本舗",
    "pop up", "popup", "ポップアップ", "快閃", "期間限定店",
)

GENERIC_RETAIL_LOCATION_HINTS = (
    "全国", "全國", "各店", "各店舗", "対象店", "對象門市", "一部店舗",
    "取扱店", "販売店", "玩具店", "量販店", "雑貨店", "バラエティショップ",
    "郵便局", "オンライン", "online", "通販",
)

MEDIA_LOCATION_HINTS = (
    "テレビ", "放送", "新聞", "ニュース", "通信", "メディア", "press", "times",
    "tv", "news", "magazine", "web", "編集部",
)

def is_generic_merch_title(*texts) -> bool:
    blob = " ".join(t for t in texts if t)
    return any(kw.lower() in blob.lower() for kw in GENERIC_MERCH_TITLE_KEYWORDS)

def is_apparel_new_product(ev: dict, source_title: str = "", page_text: str = "") -> bool:
    """Reject apparel launches even when AI mislabeled them as campaigns."""
    if ev.get("_sourceScopedProduct"):
        return False
    parts = [
        ev.get("title", ""),
        ev.get("summaryZh", ""),
        ev.get("locationName", ""),
        source_title,
        page_text[:12000],
    ]
    tags = ev.get("tags")
    if isinstance(tags, list):
        parts.extend(str(tag) for tag in tags)
    blob = " ".join(part for part in parts if part).lower()
    if not any(kw.lower() in blob for kw in APPAREL_PRODUCT_KEYWORDS):
        return False
    event_blob = " ".join([
        ev.get("title", ""), ev.get("summaryZh", ""), source_title,
    ]).lower()
    explicit_popup = any(signal in event_blob for signal in (
        "pop up", "popup", "ポップアップ", "快閃", "期間限定店",
    ))
    complete_event = bool(
        ev.get("locationName") and ev.get("startDate") and ev.get("endDate")
    )
    return not (ev.get("type") in {"popup", "campaign"} and explicit_popup and complete_event)

def is_out_of_scope_product(ev: dict, source_title: str = "", page_text: str = "") -> bool:
    """Reject cosmetic/accessory launches even when AI mislabeled the type."""
    parts = [
        ev.get("title", ""), ev.get("summaryZh", ""), ev.get("locationName", ""),
        source_title, page_text[:12000],
    ]
    tags = ev.get("tags")
    if isinstance(tags, list):
        parts.extend(str(tag) for tag in tags)
    blob = " ".join(part for part in parts if part).lower()
    if not any(kw.lower() in blob for kw in OUT_OF_SCOPE_PRODUCT_KEYWORDS):
        return False
    event_blob = " ".join([
        ev.get("title", ""), ev.get("summaryZh", ""), source_title,
    ]).lower()
    explicit_popup = any(signal in event_blob for signal in (
        "pop up", "popup", "ポップアップ", "快閃", "期間限定店",
    ))
    complete_event = bool(
        ev.get("locationName") and ev.get("startDate") and ev.get("endDate")
    )
    return not (ev.get("type") in {"popup", "campaign"} and explicit_popup and complete_event)

def is_general_retail_new_product(ev: dict, source_title: str = "", page_text: str = "") -> bool:
    """A general-release manufacturer notice needs a concrete target store."""
    if ev.get("type") != "new_product":
        return False
    subject = " ".join((ev.get("title", ""), ev.get("summaryZh", ""),
                        ev.get("sourceTitle", ""), source_title, page_text[:12000]))
    return any(term in subject for term in ("一般販売", "一般販售")) and not has_physical_store_signal(
        subject, ev.get("locationName", ""))


_VARIETY_RETAILER = re.compile(r"(?<![a-z0-9])3\s*coins\b|スリーコインズ", re.I)
_RETAIL_POPUP = re.compile(r"\bpop[\s-]*up\b|ポップアップ|快閃(?:店|活動)|期間限定(?:ショップ|ストア|店)", re.I)


def is_variety_store_launch(source_title: str, page_text: str) -> bool:
    """Keep genuine pop-ups even when a variety retailer also has regular stock."""
    title = unicodedata.normalize("NFKC", source_title)
    if not _VARIETY_RETAILER.search(title) or _RETAIL_POPUP.search(title):
        return False
    body = unicodedata.normalize("NFKC", _source_visible_text(page_text))[:8000]
    return not any(
        _VARIETY_RETAILER.search(sentence) and _RETAIL_POPUP.search(sentence)
        for sentence in re.split(r"[。！？!?]", body)
    )


def is_experience_only_event(ev: dict, source_title: str = "") -> bool:
    """Reject AI rows whose extracted subject is an out-of-scope experience."""
    subject = " ".join([
        ev.get("title", ""), ev.get("summaryZh", ""), source_title,
    ]).lower()
    return any(signal in subject for signal in (
        "パレード", "parade", "遊行", "燈光秀", "ライトアップ",
    ))

def is_online_only_merchandise(ev: dict, source_title: str = "", page_text: str = "") -> bool:
    """Reject merchandise pages whose source only supports online availability."""
    if ev.get("type") not in {"new_product", "reservation"}:
        return False
    source_blob = " ".join([
        ev.get("title", ""), ev.get("summaryZh", ""), source_title,
        page_text[:12000],
    ])
    online_only = any(signal.lower() in source_blob.lower() for signal in ONLINE_ONLY_SIGNALS)
    if not online_only:
        return False

    # "Pokemon Center" is part of the online shop's proper name. Remove those
    # phrases before looking for independent evidence of a physical store.
    physical_evidence = source_blob
    for phrase in ONLINE_STORE_PHRASES:
        physical_evidence = re.sub(re.escape(phrase), "", physical_evidence, flags=re.I)
    if has_physical_store_signal(physical_evidence):
        return False

    merchandise = ev.get("type") == "reservation" or is_generic_merch_title(
        ev.get("title", ""), source_title,
    )
    return online_only and merchandise

def has_physical_store_signal(*texts) -> bool:
    blob = " ".join(t for t in texts if t).lower()
    return any(kw.lower() in blob for kw in PHYSICAL_STORE_SIGNALS)

def is_first_party_product_source(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return any(host == domain or host.endswith("." + domain)
               for domain in FIRST_PARTY_PRODUCT_DOMAINS)

def has_destination_store_signal(*texts) -> bool:
    blob = " ".join(t for t in texts if t).lower()
    return any(signal.lower() in blob for signal in DESTINATION_STORE_SIGNALS)

def is_generic_retail_location(location: str) -> bool:
    lower = (location or "").lower()
    return any(signal.lower() in lower for signal in GENERIC_RETAIL_LOCATION_HINTS)

def looks_like_media_location(location: str, source: str = "", source_title: str = "") -> bool:
    loc = re.sub(r"\s+", "", location or "").lower()
    if not loc:
        return False
    src = re.sub(r"\s+", "", " ".join([source or "", source_title or ""])).lower()
    if len(loc) >= 4 and loc in src:
        return True
    return any(kw.lower() in loc for kw in MEDIA_LOCATION_HINTS)

def is_venue_less_generic_new_product(ev: dict, source_title: str = "",
                                      source: str = "", source_url: str = "",
                                      page_text: str = "") -> bool:
    """High-confidence pre-save reject for generic merchandise articles.

    Keep this intentionally narrow: secondary media is allowed when it clearly
    names a physical store/venue. This only rejects non-trusted new_product
    records that look like generic merchandise coverage and lack store signals.
    """
    if ev.get("type") != "new_product":
        return False
    if is_first_party_product_source(source_url):
        return False

    loc = (ev.get("locationName") or "").strip()
    destination = has_destination_store_signal(
        loc, ev.get("title", ""), ev.get("summaryZh", ""),
        source_title, page_text[:12000],
    )
    if destination:
        return False

    generic = is_generic_merch_title(ev.get("title", ""), source_title)
    company_location = any(signal.lower() in loc.lower() for signal in (
        "株式会社", "有限会社", "公司", "co., ltd", "corporation",
    ))
    bad_location = (
        (not loc)
        or is_generic_retail_location(loc)
        or company_location
        or looks_like_media_location(loc, source, source_title)
    )
    return generic and bad_location

# 官方／權威來源（新聞稿、品牌官方）——額度有限，這些先處理（資料一定正確、日期齊全）
OFFICIAL_SOURCE_HINTS = [
    "pr times", "prtimes", "プレスリリース", "press release",
    "ポケモン", "pokemon", "サンリオ", "sanrio", "ちいかわ", "benelic",
    "スカイツリー", "skytree", "ハウステンボス", "huis ten bosch",
]

def is_official_source(source: str) -> bool:
    s = (source or "").lower()
    return any(h in s for h in OFFICIAL_SOURCE_HINTS)

# 只信任這些網域的「活動日期」：官方新聞稿、品牌官網、場館/百貨/商場的單一活動頁。
# 一般新聞媒體的內文常夾雜公告日、巡迴各城市日期 → 容易抓錯，故不從其內文自動補日期
# （寧可顯示「日期未定」，也不要顯示錯的日期）。
TRUSTED_DATE_DOMAINS = [
    # 新聞稿 / 官方
    "prtimes.jp", "prtimes.com", "atpress.ne.jp", "dreamnews.jp",
    "pokemon.co.jp", "pokemon.com.tw", "tw.portal-pokemon.com", "pokemon-cafe.jp",
    "oneheart65.net",
    "sanrio.co.jp", "sanrio.com.tw",
    "chiikawa-info.jp", "chiikawa-market.com", "chiikawamogumogu.jp", "benelic.com", "kiddyland.co.jp",
    "chiikawapark-tokyo.jp", "contents-abema.com",
    "dickbruna.jp", "miffykitchenbakery.jp", "tourism.chcg.gov.tw",
    # 場館 / 百貨 / 商場 / Outlet（單一活動頁，日期通常只有該活動）
    "tokyo-skytree.jp", "sunshinecity.jp", "parco.jp", "lucua.jp", "aeonmall.com", "aeonmall.jp",
    "mitsui-shopping-park.com", "mitsui-shopping-park.com.tw", "aws.feds.com.tw",
    "takashimaya.co.jp", "mistore.jp",
    "hankyu-dept.co.jp", "hankyu-hanshin-dept.co.jp", "daimaru.co.jp",
    "matsuzakaya.co.jp", "sogo-seibu.jp", "lumine.ne.jp",
    "0101.co.jp", "tobu-dept.jp", "keionet.com", "odakyu-dept.co.jp",
    "hep-five.com", "grandfront-osaka.jp", "huistenbosch.co.jp",
    "leafkyoto.net", "store.tsite.jp",
]

def is_trusted_date_source(url: str) -> bool:
    u = (url or "").strip().lower()
    if not u or "google.com/search" in u:
        return False
    parsed = urlparse(u)
    host = parsed.netloc
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return False
    if host == "skm.com.tw" and parsed.path.rstrip("/") == "/skmmedia/lifestyleandfood/living/pokemonholidayhelpers":
        return True
    return any(host == d or host.endswith("." + d) for d in TRUSTED_DATE_DOMAINS)

def is_unstable_source_url(url: str) -> bool:
    u = (url or "").strip().lower()
    return not u or "google.com/search" in u or "news.google.com" in u


PRESS_RELEASE_DOMAINS = ("prtimes.jp", "prtimes.com", "atpress.ne.jp", "dreamnews.jp")


def source_type_for_url(url: str) -> str:
    """Classify evidence by the source URL rather than the headline."""
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
    except Exception:
        return "media"
    if host.startswith("www."):
        host = host[4:]
    if any(host == domain or host.endswith("." + domain)
           for domain in PRESS_RELEASE_DOMAINS):
        return "official_social"
    if host == "yz-store.com" and parsed.path.rstrip("/") in {
        "/pages/9090-chiikawa", "/en-tw/pages/9090-chiikawa",
    }:
        return "official_site"
    if (
        (host in {"pier2.org", "en.pier2.org", "pier2.khcc.gov.tw"}
         and parsed.path.startswith("/exhibition/info/"))
        or (host == "esky-mall.com.tw" and parsed.path == "/News/all" and parsed.query.startswith("code="))
        or (host == "grand-van-gogh.com" and parsed.path.rstrip("/") == "/The-Langlois-Bridge-at-Arles/merch")
    ):
        return "official_site"
    if is_first_party_product_source(url) or is_trusted_date_source(url):
        return "official_site"
    return "media"

GN_RSS    = "https://news.google.com/rss/search?q={q}&hl=ja&gl=JP&ceid=JP:ja"
GN_RSS_TW = "https://news.google.com/rss/search?q={q}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language": "ja,zh-TW;q=0.9,en;q=0.8",
}

# ── API Key 載入 ───────────────────────────────────────────────────────────────

def load_env():
    env = dict(os.environ)  # 系統環境變數作為底層
    env_path = Path(__file__).parent / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip()
                if v:  # .env 的非空值覆蓋系統變數
                    env[k] = v
    return env

def _collect_keys(env: dict, base: str) -> list[str]:
    """收集多把 key：支援逗號分隔，或 KEY / KEY_2 / KEY_3 …多行"""
    keys: list[str] = []
    raw = env.get(base, "")
    if raw:
        keys.extend(k.strip() for k in raw.split(",") if k.strip())
    i = 2
    while env.get(f"{base}_{i}", ""):
        keys.extend(k.strip() for k in env[f"{base}_{i}"].split(",") if k.strip())
        i += 1
    # 去重但保留順序
    seen, out = set(), []
    for k in keys:
        if k not in seen:
            seen.add(k)
            out.append(k)
    return out

def detect_ai_backend(env: dict):
    """回傳 ('anthropic', [keys]) 或 ('gemini', [keys]) 或 None"""
    ak = _collect_keys(env, "ANTHROPIC_API_KEY")
    if ak:
        return ("anthropic", ak)
    gk = _collect_keys(env, "GEMINI_API_KEY")
    if gk:
        return ("gemini", gk)
    return None

# ── AI 呼叫（支援 Claude 和 Gemini）────────────────────────────────────────────

EXTRACT_PROMPT = """你是角色周邊情報萃取助手，專門幫旅人篩選「值得專程去逛、買得到限定商品」的活動。
以下是一則新聞（可能日文或中文）。

【relevant: true 只限這四種「去現場買得到東西」的情報】
1. 快閃店 / POP UP STORE / 期間限定店（販售周邊商品）
2. 新商品發售（在實體門市/官方店舖開賣的周邊新品）
3. 活動限定商品（特展、聯名活動、週年慶現場的「限定販售」周邊）
4. 限定餐飲：主題咖啡廳 / 限定菜單 / 限定甜點食物
並且：必須是 {brand_label} 的可信情報、地點在日本或台灣。

【一律 relevant: false（即使有提到本品牌也不要）】
- 體育/賽事類：棒球主題日、球場應援、始球式、開球、路跑、馬拉松、RUN 活動、運動賽事聯名出場
- 純體驗/無商品：見面會、握手會、拍照打卡點、燈光秀、遊行(parade)本身、抽獎派對（除非主軸是限定商品販售）
- 一般服裝、童裝、襪子、美妝保養品、珠寶飾品的新品（除非情報主體是有明確會場與檔期的快閃店）
- 卡牌、遊戲、Pokémon GO、Pokémon TCG Pocket／ポケポケ相關情報與衍生商品
- 郵局、量販店等廣泛通路的一般聯名商品
- 多活動「總整理/懶人包」式報導（內容雜揉很多無關活動，無單一明確的購物地點與檔期）
- 超商/藥妝/百元店/量販店的聯名小商品（7-11、全家、唐吉訶德、DAISO、Seria、Canddo、驚安殿堂等）
- 食品飲料聯名上架（醬油、優格、軟糖、糖果、寶礦力、力保美達等量販通路商品）
- 麥當勞兒童餐、扭蛋、轉蛋、盲盒等隨機販售
- 電影/動畫/聲優/主題曲/預告/手遊更新等媒體消息
- 純線上販售、再販通知、商品開箱評測
- 香港/海外（非日本非台灣）的活動

標題：{title}
摘要：{description}
來源：{source} / 新聞發布日：{pub_date}

【日期規則 — 非常重要，會影響旅行行程計算】
- startDate / endDate 只能填「新聞內文明確寫出的活動舉辦日期」
- 例如標題寫「7月10日から」「7/4開展」「5/22〜6/30」才可填入
- 若無法從標題或摘要明確判斷活動日期 → 一律留空字串 ""
- ⚠️ 絕對不可以把「新聞發布日（{pub_date}）」當成活動日期填入
- 寧可留空，也不要猜測或填錯日期

不符合 → 只回傳：{{"relevant": false}}

符合 → 回傳 JSON（繁體中文，非日文）：
{{
  "relevant": true,
  "brand": "{brand}",
  "title": "內部活動識別名稱；可保留來源中的官方原名",
  "titleZh": "使用者畫面顯示的繁體中文標題；品牌官方英文可保留，但不得含日文，20字內",
  "type": "popup|new_product|campaign|store|cafe|lottery|reservation 擇一",
  "country": "JP 或 TW",
  "city": "活動實際所在的城市/縣，用英文（如 Tokyo/Osaka/Nagasaki/Saitama/Taipei…）；⚠️務必正確，絕不可把非該城市的場館硬塞成別的城市；無法確定就留空 ''",
  "locationName": "來源中的官方地點原名，不明填空",
  "locationNameZh": "地點的繁體中文名稱；官方拉丁名稱可保留，但不得含日文，不明填空",
  "startDate": "YYYY-MM-DD，不明填空",
  "endDate": "YYYY-MM-DD，未結束或不明填空",
  "summaryZh": "繁中摘要，60字內，說明地點、內容、注意事項",
  "needReservation": false,
  "hasLimitedGoods": false,
  "tags": ["最多4個繁中標籤"]
}}

只回傳 JSON。"""

class RateLimitError(Exception):
    """Gemini/Claude 配額或速率上限（429）"""

def call_claude_once(api_key: str, prompt: str) -> str:
    import anthropic
    client = anthropic.Anthropic(api_key=api_key)
    try:
        msg = client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=600,
            messages=[{"role": "user", "content": prompt}],
        )
    except anthropic.RateLimitError:
        raise RateLimitError("Claude 429")
    return msg.content[0].text.strip()

GEMINI_MODEL = "gemini-2.5-flash-lite"

def call_gemini_once(api_key: str, prompt: str) -> str:
    url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
           f"{GEMINI_MODEL}:generateContent?key={api_key}")
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0,
            "maxOutputTokens": 2048,
            "responseMimeType": "application/json",
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }
    last_err = None
    for attempt in range(3):
        try:
            resp = requests.post(url, json=body, timeout=30)
            if resp.status_code == 429:
                # 先當成短暫每分鐘上限，等一下重試一次；仍 429 視為此 key 配額用盡
                if attempt < 1:
                    time.sleep(20)
                    continue
                raise RateLimitError("429 配額/速率上限")
            if resp.status_code in (500, 502, 503, 504):
                last_err = f"{resp.status_code}"
                time.sleep(3 * (attempt + 1))
                continue
            resp.raise_for_status()
            data = resp.json()
            cand = data["candidates"][0]
            parts = cand.get("content", {}).get("parts", [])
            if not parts:
                raise ValueError(f"Gemini 無輸出：finishReason={cand.get('finishReason')}")
            return parts[0]["text"].strip()
        except requests.RequestException as e:
            last_err = str(e)
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Gemini 連續失敗：{last_err}")

class KeyRotator:
    """多把 key 自動輪替：一把撞配額（429）就換下一把，全部用完才丟 RateLimitError"""
    def __init__(self, kind: str, keys: list[str]):
        self.kind = kind
        self.keys = keys
        self.idx = 0
        self.exhausted: set[int] = set()
        self.rotation_count = 0
        self._once = call_claude_once if kind == "anthropic" else call_gemini_once

    @property
    def active_label(self) -> str:
        return f"key #{self.idx + 1}/{len(self.keys)}"

    def call(self, prompt: str) -> str:
        while len(self.exhausted) < len(self.keys):
            while self.idx in self.exhausted:
                self.idx = (self.idx + 1) % len(self.keys)
            try:
                return self._once(self.keys[self.idx], prompt)
            except RateLimitError:
                exhausted_idx = self.idx
                self.exhausted.add(exhausted_idx)
                if len(self.exhausted) >= len(self.keys):
                    break
                self.idx = (self.idx + 1) % len(self.keys)
                while self.idx in self.exhausted:
                    self.idx = (self.idx + 1) % len(self.keys)
                self.rotation_count += 1
                print(
                    f"        （key #{exhausted_idx + 1}/{len(self.keys)} "
                    "配額用盡，換下一把）"
                )
        raise RateLimitError("所有 key 配額都用盡")

# ── RSS 抓取 ──────────────────────────────────────────────────────────────────

class RSSFetchError(RuntimeError):
    """The news feed could not be read, as opposed to containing zero items."""


def fetch_rss(query: str, is_tw: bool) -> list[dict]:
    url = (GN_RSS_TW if is_tw else GN_RSS).format(q=requests.utils.quote(query))
    for attempt in range(2):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=15)
            resp.raise_for_status()
            break
        except requests.RequestException as exc:
            response = exc.response
            status = response.status_code if response is not None else None
            retry_after = response.headers.get("Retry-After", "") if response is not None else ""
            delay = 5
            if retry_after:
                delay = int(retry_after) if retry_after.isdecimal() and len(retry_after) <= 2 else 31
            transient = status in {408, 429, 500, 502, 503, 504} or isinstance(
                exc, (requests.Timeout, requests.ConnectionError)
            )
            if attempt or not transient or delay > 30:
                reason = f"HTTP {status}" if status else type(exc).__name__
                raise RSSFetchError(reason) from exc
            time.sleep(max(1, delay))
    try:
        root = ET.fromstring(resp.content)
    except ET.ParseError as exc:
        raise RSSFetchError("invalid RSS XML") from exc
    if root.tag != "rss" or root.find("channel") is None:
        raise RSSFetchError("response is not an RSS feed")

    items = []
    for item in root.findall(".//item"):
        title = item.findtext("title", "").strip()
        link  = item.findtext("link", "").strip()
        pub   = item.findtext("pubDate", "").strip()
        desc  = re.sub(r"<[^>]+>", "", item.findtext("description", "")).strip()
        src_el = item.find("source")
        source = src_el.text.strip() if src_el is not None and src_el.text else ""
        if title:
            items.append({"title": title, "link": link, "pubDate": pub,
                          "description": desc[:300], "source": source})
    return items

# 搜尋用的品牌關鍵字（日本活動用日文、台灣活動用中文，命中率較高）
BRAND_SEARCH_TERM = {
    "JP": {"pokemon": "ポケモン", "miffy": "ミッフィー", "chiikawa": "ちいかわ", "sanrio": "サンリオ"},
    "TW": {"pokemon": "寶可夢", "miffy": "Miffy", "chiikawa": "吉伊卡哇", "sanrio": "三麗鷗"},
}

def best_search_query(ev: dict) -> str:
    """組出最能命中原文的搜尋字串：地點 + 品牌；地點缺失才退回標題。"""
    loc = (ev.get("locationName") or "").strip()
    country = ev.get("country", "JP")
    brand = ev.get("brand", "")
    term = BRAND_SEARCH_TERM.get(country, BRAND_SEARCH_TERM["JP"]).get(brand, brand)
    if loc and len(loc) >= 3:
        return f"{loc} {term}".strip()
    return (ev.get("sourceTitle") or ev.get("title") or term).strip()

def search_url(query: str) -> str:
    # 退路：Google 搜尋連結（永遠可開，用「地點+品牌」命中率高）
    return "https://www.google.com/search?q=" + requests.utils.quote(query)

def _valid_md(mo: int, d: int) -> bool:
    return 1 <= mo <= 12 and 1 <= d <= 31

def _mk_iso(y: int, mo: int, d: int) -> str | None:
    return f"{y:04d}-{mo:02d}-{d:02d}" if _valid_md(mo, d) else None

# 起始日後常見的「開跑」提示語（用來提高單一日期的可信度，避免抓到隨機日期）
_WEEKDAY = r"[日月火水木金土一二三四五六]"
_DAY_SUFFIX = r"\s*日?\s*(?:[（(][^)）]{0,12}[)）])?\s*"
_START_CUE = (rf"{_DAY_SUFFIX}"
              r"(?:から|スタート|開始|より|開幕|開催|販売|発売|登場|オープン|"
              r"起|開跑|開展|開賣|起跑|～|〜|~|－|—|–|-|至|到)")
_DATE_RANGE_LABEL = re.compile(r"(?:活動期間|開催期間|會期|会期|期間)\s*[:：]?\s*.{0,160}", re.S)

def extract_dates(text: str, ref_year: int | None = None, is_html: bool = True,
                  scan_chars: int = 4000) -> tuple[str, str]:
    """從來源頁面（或摘要）擷取活動期間。回傳 (startISO, endISO)，抓不到回 ('','')。

    支援：
      - 帶西元年：2026年5月27日～6月14日 / 2026/5/27-6/14
      - 無年份（日文常見）：5月27日(水)～6月14日(日) / 5/27〜6/14（年份用 ref_year 推定）
      - 中文：4月17日至6月8日 / 6月12日～6月14日 / 即日起至6月8日
      - 單一起始日（後接「から/スタート/起/開賣…」才採用，降低誤抓）
    日期通常在頁面開頭，只掃前段，避免抓到頁尾版權/其他活動日期。"""
    if not text:
        return "", ""
    if is_html:
        text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text.replace("　", " "))[:scan_chars]
    ry = ref_year or datetime.now(TAIPEI_TZ).year

    ymd = r"(?:(20\d{2})\s*[年/.]\s*)?(\d{1,2})\s*[月/.]\s*(\d{1,2})"
    sep = rf"(?:{_DAY_SUFFIX}(?:から|より)\s*|{_DAY_SUFFIX}[～〜~\-−–—－至到]{{1,2}}\s*)"
    # 範圍：[年]M月D日 〜 [年]M月D日
    m = re.search(ymd + sep + ymd + rf"{_DAY_SUFFIX}(?:まで)?", text)
    if m:
        y1, mo1, d1, y2, mo2, d2 = m.groups()
        mo1, d1, mo2, d2 = int(mo1), int(d1), int(mo2), int(d2)
        Y1 = int(y1) if y1 else ry
        Y2 = int(y2) if y2 else Y1
        if not y2 and (mo2, d2) < (mo1, d1):
            Y2 = Y1 + 1  # 結束月份比開始小且未標年 → 跨年
        s, e = _mk_iso(Y1, mo1, d1), _mk_iso(Y2, mo2, d2)
        if s and e:
            return s, e
    # 中文「(即日起)至/到 M月D日」→ 只有結束日
    m = re.search(r"(?:即日起|即日|自即日|起)?\s*(?:至|到|截[至止])\s*" + ymd + r"\s*日?", text)
    if m:
        y, mo, d = m.groups()
        e = _mk_iso(int(y) if y else ry, int(mo), int(d))
        if e:
            return "", e
    # 單一起始日：[年]M月D日 + 開跑提示語
    m = re.search(ymd + _START_CUE, text)
    if m:
        y, mo, d = m.groups()
        s = _mk_iso(int(y) if y else ry, int(mo), int(d))
        if s:
            return s, ""
    return "", ""

def apply_labeled_extracted_dates(data: dict, text: str, ref_year: int | None, is_html: bool,
                                  scan_chars: int = 90000) -> bool:
    """For untrusted media, only fill dates from explicit labeled ranges.

    This is narrower than apply_extracted_dates(): the source text must say
    活動期間/開催期間/会期/期間 near the date range, and if the event already has a
    startDate, the extracted start must match it.
    """
    if data.get("startDate") and data.get("endDate"):
        return False
    if not text:
        return False
    if is_html:
        text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text.replace("　", " "))[:scan_chars]
    for m in _DATE_RANGE_LABEL.finditer(text):
        s, e = extract_dates(m.group(0), ref_year=ref_year, is_html=False,
                             scan_chars=len(m.group(0)))
        if not s or not e:
            continue
        if data.get("startDate") and data["startDate"] != s:
            continue
        if e < s:
            continue
        changed = False
        if not data.get("startDate"):
            data["startDate"] = s
            changed = True
        if not data.get("endDate"):
            data["endDate"] = e
            changed = True
        if changed:
            print(f"    📅 標籤區間補抓：{data.get('startDate') or '—'} ~ {data.get('endDate') or '—'}")
            return True
    return False

def _pub_year(pub: str) -> int | None:
    try:
        return parsedate_to_datetime(pub).year
    except Exception:
        return None

def apply_extracted_dates(data: dict, text: str, ref_year: int | None, is_html: bool,
                          scan_chars: int = 4000) -> bool:
    """從可信來源正文抓活動日期，並修正 AI 與來源衝突的日期。
    防呆：起始日不早於約 400 天前（避免抓到舊報導/版權年份）。回傳是否有補上。"""
    s, e = extract_dates(text, ref_year=ref_year, is_html=is_html, scan_chars=scan_chars)
    if not s and not e:
        return False
    if s:
        age = _days_ago_iso(s)
        if age is None or age > 400:
            return False  # 起始日太舊，整組不採用（多半抓錯）
    changed = False
    if s and data.get("startDate") != s:
        data["startDate"] = s
        changed = True
    if e and data.get("endDate") != e:
        data["endDate"] = e
        changed = True
    # 合理性檢查：結束日不可早於開始日（多半是抓錯第二個日期）→ 丟掉 endDate
    sd, ed = data.get("startDate"), data.get("endDate")
    if sd and ed and ed < sd:
        data["endDate"] = ""
    if changed:
        print(f"    📅 補抓日期：{data.get('startDate') or '—'} ~ {data.get('endDate') or '—'}")
    return changed


_STORE_OPEN_CUE_RE = re.compile(
    r"(?:グランド)?オープン|開業(?!前|に先駆け)|開店|営業開始",
    re.I,
)


def clear_unsubstantiated_store_dates(data: dict, page_text: str) -> bool:
    """Clear a store date unless the page ties that exact day to the named store.

    Multi-topic press releases often contain dates for preview art, greetings, or
    campaigns before the actual shop section. A date is safe only when a nearby
    context also contains both an opening cue and a distinctive quoted shop name.
    """
    start = data.get("startDate", "")
    if data.get("type") != "store" or not start or not page_text:
        return False
    try:
        year, month, day = (int(part) for part in start.split("-"))
    except (TypeError, ValueError):
        return False

    visible = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ", page_text, flags=re.I)
    visible = re.sub(r"<[^>]+>", " ", visible)
    visible = re.sub(r"\s+", " ", html.unescape(visible.replace("　", " ")))
    date_forms = (
        f"{year}年{month}月{day}日",
        f"{month}月{day}日",
        f"{year}/{month}/{day}",
        f"{month}/{day}",
    )
    quoted = re.findall(
        r"[「『]([^」』]{3,40})[」』]",
        " ".join(str(data.get(field, "")) for field in ("title", "summaryZh", "sourceTitle")),
    )
    identity_terms = [
        term for term in quoted
        if re.search(r"ストア|ショップ|store|shop|カフェ|cafe|パーク|OBANYAKI|大判焼き|大判燒", term, re.I)
    ]
    for date_form in date_forms:
        start_at = 0
        while True:
            pos = visible.find(date_form, start_at)
            if pos < 0:
                break
            cue_context = visible[max(0, pos - 48):pos + len(date_form) + 48]
            identity_context = visible[max(0, pos - 140):pos + len(date_form) + 140]
            if (_STORE_OPEN_CUE_RE.search(cue_context)
                    and any(term in identity_context for term in identity_terms)):
                return False
            start_at = pos + len(date_form)

    data["startDate"] = ""
    data["endDate"] = ""
    print(f"    📅 店鋪日期缺少主體鄰近證據，清除誤抓日期：{start}")
    return True

_KANA = re.compile(r"[぀-ヿ]")  # 平假名 + 片假名

def theme_tokens(*texts) -> list[str]:
    """抽出「」『』中、含日文假名的主題詞（產品線/活動名）。
    這類專有名詞會原樣出現在日文來源頁，可用來驗證活動是否真的對應來源。
    只取含假名者：純英文/純中文詞在日文頁常以不同寫法出現，比對易誤殺，故略過。"""
    toks = set()
    for t in texts:
        if not t:
            continue
        for m in re.findall(r"[「『]([^」』]{2,20})[」』]", t):
            m = m.strip()
            if _KANA.search(m):
                toks.add(m)
    return list(toks)

def google_news_result_url(response: str) -> str | None:
    """Read the nested garturlres JSON without truncating escaped URL queries."""
    for line in response.splitlines():
        if not line.startswith("["):
            continue
        try:
            entries = json.loads(line)
        except json.JSONDecodeError:
            continue
        for entry in entries:
            if not isinstance(entry, list) or len(entry) < 3 or entry[:2] != ["wrb.fr", "Fbv4je"]:
                continue
            if not isinstance(entry[2], str):
                continue
            try:
                result = json.loads(entry[2])
            except json.JSONDecodeError:
                continue
            if (isinstance(result, list) and len(result) >= 2 and result[0] == "garturlres"
                    and isinstance(result[1], str) and result[1].startswith(("https://", "http://"))):
                return result[1]
    return None


def decode_google_news_url(gurl: str) -> str | None:
    """把 Google News 加密網址解回真實文章 URL；失敗回 None。"""
    try:
        m = re.search(r"/articles/([^?]+)", gurl)
        if not m:
            return None
        art_id = m.group(1)
        r = requests.get(gurl, headers=HEADERS, timeout=15)
        sig = re.search(r'data-n-a-sg="([^"]+)"', r.text)
        ts = re.search(r'data-n-a-ts="([^"]+)"', r.text)
        if not (sig and ts):
            return None
        payload = [[["Fbv4je", json.dumps([
            "garturlreq",
            [["X", "X", ["X", "X"], None, None, 1, 1, "US:en", None, 1,
              None, None, None, None, None, 0, 1],
             "X", "X", 1, [1, 1, 1], 1, 1, None, 0, 0, None, 0],
            art_id, ts.group(1), sig.group(1)]), None, "generic"]]]
        body = "f.req=" + requests.utils.quote(json.dumps(payload))
        br = requests.post(
            "https://news.google.com/_/DotsSplashUi/data/batchexecute",
            headers={**HEADERS, "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
            data=body, timeout=15)
        decoded = google_news_result_url(br.text)
        if decoded:
            return decoded
        urls = [u for u in re.findall(r'https?://[^\\"]+', br.text)
                if "google.com" not in u and "gstatic" not in u]
        return urls[0] if urls else None
    except Exception:
        return None

# ── 資料讀寫 ───────────────────────────────────────────────────────────────────

def load_events() -> list[dict]:
    if EVENTS_JSON.exists():
        return json.loads(EVENTS_JSON.read_text(encoding="utf-8"))
    return []

DISPLAY_REPLACEMENTS = {
    "miffy": {
        "フラワーミッフィー": "Flower Miffy",
    },
}

EVENT_HIERARCHIES = {
    "mi-ea7f4f": {
        "mi-aa3188",
        "mi-8ddf2f",
        "mi-a93c3f",
        "mi-356f47",
    },
}


def apply_event_hierarchy(events: list[dict]) -> list[dict]:
    """Attach configured child events to a canonical umbrella event."""
    by_id = {ev.get("id"): ev for ev in events if ev.get("id")}
    for parent_id, child_ids in EVENT_HIERARCHIES.items():
        if parent_id not in by_id:
            continue
        for child_id in child_ids:
            child = by_id.get(child_id)
            if child:
                child["parentEventId"] = parent_id
    return events

def normalize_display_terms(ev: dict) -> dict:
    """Normalize brand/place display terms before writing public data."""
    replacements = DISPLAY_REPLACEMENTS.get(ev.get("brand", ""), {})
    if not replacements:
        return ev
    for field in ("title", "titleZh", "locationName", "locationNameZh", "summaryZh"):
        value = ev.get(field)
        if isinstance(value, str):
            for src, dst in replacements.items():
                value = value.replace(src, dst)
            ev[field] = value
    tags = ev.get("tags")
    if isinstance(tags, list):
        normalized_tags = []
        for tag in tags:
            if isinstance(tag, str):
                for src, dst in replacements.items():
                    tag = tag.replace(src, dst)
            normalized_tags.append(tag)
        ev["tags"] = normalized_tags
    return ev


DISPLAY_IDENTITY_FIELDS = (
    "title", "locationName", "startDate", "endDate", "type", "country", "city",
    "needReservation", "hasLimitedGoods",
)


def display_identity_snapshot(event: dict) -> dict:
    """Capture raw identity and the AI copy derived from it before correction."""
    display: dict = {}
    for field in ("titleZh", "locationNameZh", "summaryZh", "tags"):
        value = event.get(field)
        display[field] = value[:] if isinstance(value, list) else value
    return {
        "identity": {field: event.get(field, "") for field in DISPLAY_IDENTITY_FIELDS},
        "display": display,
    }


def invalidate_changed_display_identity(event: dict, previous: dict) -> dict:
    """Drop copy derived from identity fields changed by source-backed correction.

    A normalizer may explicitly replace a public field with verified copy. Such a
    changed value is retained; unchanged AI output is removed and must be
    regenerated. This prevents a corrected city/date/type from receiving a valid
    fingerprint while its title, summary, or tags still describe the old facts.
    """
    identity_before = previous.get("identity", {})
    changed = any(
        event.get(field, "") != identity_before.get(field, "")
        for field in DISPLAY_IDENTITY_FIELDS
    )
    if not changed:
        return event

    display_before = previous.get("display", {})
    event.pop("displaySourceHash", None)
    for field in ("titleZh", "locationNameZh", "summaryZh", "tags"):
        if event.get(field) == display_before.get(field):
            event.pop(field, None)
    return event


def save_events(events: list[dict]):
    apply_event_hierarchy(events)
    for ev in events:
        normalize_display_terms(ev)
        apply_event_display(ev)
    EVENTS_JSON.write_text(json.dumps(events, ensure_ascii=False, indent=2), encoding="utf-8")


def translated_events_only(
    events: list[dict],
    existing: list[dict],
    source_label: str,
    metrics: dict | None = None,
) -> tuple[list[dict], set[str], set[str]]:
    """Keep structured records only when their public zh-TW copy is complete.

    Structured official parsers bypass the AI extraction prompt. A new venue or
    product therefore stays unpublished until an exact source-fingerprint
    translation is added. Pending IDs/URLs let callers preserve the previous
    verified record while still removing records withdrawn by the official list.
    """
    previous_by_id = {event.get("id"): event for event in existing if event.get("id")}
    ready: list[dict] = []
    pending_ids: set[str] = set()
    pending_urls: set[str] = set()
    pending_count = 0
    for event in events:
        if _is_past(event) or structured_scope_rejected(event):
            continue
        normalize_display_terms(event)
        previous = previous_by_id.get(event.get("id"))
        if previous:
            carry_event_display(previous, event)
        apply_event_display(event)
        errors = event_display_errors(event)
        if errors:
            pending_count += 1
            if event.get("id"):
                pending_ids.add(event["id"])
            if event.get("sourceUrl"):
                pending_urls.add(event["sourceUrl"])
            print(
                f"    ⚠️  {source_label} 暫緩未翻譯事件 "
                f"{event.get('id', '<missing-id>')}：{'；'.join(errors)}"
            )
            continue
        ready.append(event)
    if metrics is not None:
        metrics["translationPendingCount"] = (
            int(metrics.get("translationPendingCount", 0)) + pending_count
        )
    return ready, pending_ids, pending_urls

def parse_last_updated_date(raw: str) -> str:
    data = json.loads((raw or "").lstrip("\ufeff"))
    updated_at = data.get("updatedAt", "")
    return updated_at[:10] if updated_at else ""

def load_last_updated_date() -> str:
    try:
        return parse_last_updated_date(LAST_UPDATED_JSON.read_text(encoding="utf-8-sig"))
    except Exception:
        return ""


def parse_published_baseline(events_raw: str, updated_raw: str) -> tuple[list[dict], str]:
    events = json.loads((events_raw or "").lstrip("\ufeff"))
    if not isinstance(events, list):
        raise ValueError("published events snapshot is not a list")
    return events, parse_last_updated_date(updated_raw)


def load_published_baseline(fallback_events: list[dict], *,
                            today: str | None = None,
                            updates: dict | None = None) -> tuple[list[dict], str]:
    """Load yesterday's public snapshot from Git HEAD, not a dirty worktree.

    Agent verification may leave legitimate local changes before the scheduled
    scrape starts. Those changes are new relative to the public site and must
    not silently become the baseline for today_updates.json.
    """
    repo = DATA_DIR.parent
    comparison_date = today or TODAY
    try:
        events_raw = subprocess.check_output(
            ["git", "show", "HEAD:data/events.json"], cwd=repo,
            text=True, encoding="utf-8",
        )
        updated_raw = subprocess.check_output(
            ["git", "show", "HEAD:data/last_updated.json"], cwd=repo,
            text=True, encoding="utf-8",
        )
        head_events, head_date = parse_published_baseline(events_raw, updated_raw)
        if head_date == comparison_date:
            if updates is None and UPDATE_DIFF_JSON.exists():
                updates = json.loads(UPDATE_DIFF_JSON.read_text(encoding="utf-8-sig"))
            updates = updates if isinstance(updates, dict) else {}
            preferred_date = (
                str(updates.get("baselineDate", ""))
                if updates.get("date") == comparison_date
                else ""
            )
            if preferred_date >= comparison_date:
                preferred_date = ""

            commits = subprocess.check_output(
                ["git", "log", "--format=%H", "--", "data/last_updated.json"],
                cwd=repo, text=True, encoding="utf-8",
            ).splitlines()
            for commit in commits:
                historic_updated = subprocess.check_output(
                    ["git", "show", f"{commit}:data/last_updated.json"],
                    cwd=repo, text=True, encoding="utf-8",
                )
                historic_date = parse_last_updated_date(historic_updated)
                if not historic_date or historic_date >= comparison_date:
                    continue
                if preferred_date and historic_date != preferred_date:
                    continue
                historic_events = subprocess.check_output(
                    ["git", "show", f"{commit}:data/events.json"],
                    cwd=repo, text=True, encoding="utf-8",
                )
                return parse_published_baseline(historic_events, historic_updated)

            target = preferred_date or f"the latest snapshot before {comparison_date}"
            raise RuntimeError(f"cannot find published baseline for {target}")
        return head_events, head_date
    except Exception as exc:
        print(f"    ⚠️  無法讀取 Git 公開 baseline，改用目前資料：{exc}")
        return json.loads(json.dumps(fallback_events, ensure_ascii=False)), load_last_updated_date()

def build_update_diff(previous: list[dict], current: list[dict], *,
                      date: str = TODAY, baseline_date: str = "") -> dict:
    """Build the public 'today updates' file from the previous visible data state."""
    identity_owners: dict[str, str] = {}
    for ev in current:
        identity = special_activity_key(ev)
        if not identity:
            continue
        owner = identity_owners.get(identity)
        if identity in identity_owners:
            raise ValueError(
                "current events contain duplicate stable identity: "
                f"{owner} and {ev.get('id', '')} ({identity})"
            )
        identity_owners[identity] = ev.get("id", "")

    new_events: list[dict] = []
    replacements: list[dict] = []
    claimed_previous: dict[int, str] = {}
    for ev in current:
        matches = [
            (index, old)
            for index, old in enumerate(previous)
            if is_same_event_for_update_diff(old, ev)
        ]
        matches.sort(key=lambda match: (
            match[1].get("id") != ev.get("id"),
            not bool(
                _real_source_url(match[1])
                and _real_source_url(match[1]) == _real_source_url(ev)
            ),
            match[0],
        ))
        available = [match for match in matches if match[0] not in claimed_previous]
        if matches and not available:
            previous_index, previous_event = matches[0]
            raise ValueError(
                "multiple current events match the same baseline event: "
                f"{claimed_previous[previous_index]} and {ev.get('id', '')} "
                f"both match {previous_event.get('id', '')}"
            )
        if available:
            previous_index, match = available[0]
            claimed_previous[previous_index] = ev.get("id", "")
            if match.get("id") != ev.get("id"):
                replacements.append({"from": match.get("id", ""), "to": ev.get("id", "")})
            continue
        new_events.append(ev)

    counts = {brand: 0 for brand in DEFAULT_BRANDS}
    present_brands = {event.get("brand") for snapshot in (previous, current) for event in snapshot}
    for brand in sorted(BRAND_LABELS.keys() & present_brands):
        counts.setdefault(brand, 0)
    for ev in new_events:
        brand = ev.get("brand", "")
        if brand in counts:
            counts[brand] += 1

    return {
        "date": date,
        "baselineDate": baseline_date,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "baselineEventCount": len(previous),
        "currentEventCount": len(current),
        "newEventCount": len(new_events),
        "countsByBrand": counts,
        "newEventIds": [ev.get("id", "") for ev in new_events if ev.get("id")],
        "replacements": replacements,
    }

def save_update_diff(previous: list[dict], current: list[dict], baseline_date: str = "") -> dict:
    diff = build_update_diff(previous, current, baseline_date=baseline_date)
    UPDATE_DIFF_JSON.write_text(json.dumps(diff, ensure_ascii=False, indent=2), encoding="utf-8")
    return diff

def replace_in_place(events: list[dict], fresh: list[dict], should_replace) -> list[dict]:
    """Update structured-source events without moving unchanged records."""
    by_id = {e.get("id"): e for e in fresh if e.get("id")}
    used: set[str] = set()
    out: list[dict] = []

    for ev in events:
        eid = ev.get("id")
        if eid in by_id:
            replacement = dict(by_id[eid])
            if ev.get("createdAt"):
                replacement["createdAt"] = ev["createdAt"]
            out.append(replacement)
            used.add(eid)
        elif should_replace(ev):
            continue
        else:
            out.append(ev)

    for ev in fresh:
        eid = ev.get("id")
        if not eid or eid not in used:
            out.append(ev)
            if eid:
                used.add(eid)
    return out


def replace_pokemon_popups(events: list[dict], fresh: list[dict],
                           pending_ids: set[str], pending_urls: set[str]) -> list[dict]:
    """Update confirmed AEON popups without removing independent venues."""
    approved_urls = {event["sourceUrl"] for event in fresh}
    return replace_in_place(events, fresh, lambda event: (
        event.get("brand") == "pokemon"
        and event.get("type") == "popup"
        and event.get("sourceUrl") in approved_urls
        and event.get("sourceUrl") not in pending_urls
        and event.get("id") not in pending_ids
    ))

# ── 已處理新聞記錄（避免重跑時重複送 AI，省配額）──────────────────────────────

PROCESSED_JSON = Path(__file__).parent / "processed.json"
PROCESSED_RETENTION_DAYS = 365
PROCESSED_MAX_ITEMS = 20000


def processed_title_key(title: str) -> str:
    """Normalize harmless typography changes without merging rewritten headlines."""
    normalized = unicodedata.normalize("NFKC", title or "").casefold()
    return re.sub(r"[^0-9a-z\u3040-\u30ff\u3400-\u9fff]+", "", normalized)


class ProcessedTitles:
    """Processed headlines with stable retention dates and normalized lookup."""

    def __init__(self, entries: dict[str, str] | None = None):
        self.entries = dict(entries or {})
        self._keys = {processed_title_key(title) for title in self.entries if title}

    def __contains__(self, title: object) -> bool:
        if not isinstance(title, str):
            return False
        return title in self.entries or processed_title_key(title) in self._keys

    def __len__(self) -> int:
        return len(self.entries)

    def add(self, title: str):
        if not title:
            return
        self.entries[title] = TODAY
        self._keys.add(processed_title_key(title))


def load_processed() -> ProcessedTitles:
    if not PROCESSED_JSON.exists():
        return ProcessedTitles()
    try:
        raw = json.loads(PROCESSED_JSON.read_text(encoding="utf-8"))
    except Exception:
        return ProcessedTitles()

    if isinstance(raw, list):
        # v1 migration: the old unordered set/list had no reliable recency.
        return ProcessedTitles({str(title): TODAY for title in raw if title})
    if isinstance(raw, dict) and isinstance(raw.get("titles"), dict):
        entries = {
            str(title): str(last_seen)
            for title, last_seen in raw["titles"].items()
            if title
        }
        return ProcessedTitles(entries)
    return ProcessedTitles()


def save_processed(seen: ProcessedTitles | set[str]):
    if isinstance(seen, ProcessedTitles):
        entries = dict(seen.entries)
    else:
        entries = {str(title): TODAY for title in seen if title}

    today = datetime.fromisoformat(TODAY).date()
    cutoff = today - timedelta(days=PROCESSED_RETENTION_DAYS)
    retained: list[tuple[str, str]] = []
    for title, last_seen in entries.items():
        try:
            seen_date = datetime.fromisoformat(last_seen).date()
        except (TypeError, ValueError):
            seen_date = today
            last_seen = TODAY
        if seen_date >= cutoff:
            retained.append((title, last_seen))

    retained.sort(key=lambda row: (row[1], row[0]))
    retained = retained[-PROCESSED_MAX_ITEMS:]
    payload = {
        "schemaVersion": 2,
        "updatedAt": TODAY,
        "titles": dict(retained),
    }
    PROCESSED_JSON.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )

# ── 壞資料黑名單（已確認移除的，新聞再抓到就自動擋，防反覆復活）──────────────────
REJECTED_JSON = Path(__file__).parent / "rejected.json"

def load_rejected() -> dict:
    if REJECTED_JSON.exists():
        try:
            d = json.loads(REJECTED_JSON.read_text(encoding="utf-8"))
            return {"url_contains": [s.lower() for s in d.get("url_contains", [])],
                    "title_contains": d.get("title_contains", [])}
        except Exception:
            pass
    return {"url_contains": [], "title_contains": []}

_REJECTED = {"url_contains": [], "title_contains": []}  # run() 啟動時載入

def is_rejected_url(url: str) -> bool:
    if is_miffy_out_of_scope_collaboration(url or ""):
        return True

    def normalized(value: str) -> str:
        value = (value or "").lower().split("#", 1)[0].split("?", 1)[0]
        value = value.replace("https://", "").replace("http://", "").replace("www.", "")
        return value.replace("/amp/article/", "/article/").replace("/amp/", "/")

    u = normalized(url)
    return any(normalized(fragment) in u for fragment in _REJECTED.get("url_contains", []))

def is_rejected_title(title: str) -> bool:
    t = title or ""
    return any(s in t for s in _REJECTED.get("title_contains", []))

# ── 年份驗證：擋「舊文復活」。掃頁面前段的「20XX年」，若最大年份 < 今年 → 整篇是舊活動 ──
# 抓「日期型年份」：20XX 後面接 年 / . / / / - 再接數字（如 2016年、2016.04.19、2026/6/1）
_YEAR_RE = re.compile(r"(20\d{2})\s*[年./\-]\s*\d")
CURRENT_YEAR = int(TODAY[:4])

def stale_by_year(text: str, scan_chars: int = 4000) -> bool:
    """頁面前段提到的最大「日期年份」< 今年 → 視為舊活動（如 2016 年的福岡咖啡廳被重新索引）。
    找不到任何年份則不判定（回 False，交給其他守則）。"""
    years = [int(y) for y in _YEAR_RE.findall((text or "")[:scan_chars])]
    return bool(years) and max(years) < CURRENT_YEAR


def has_expired_historic_headline(title: str) -> bool:
    """Skip resurfaced news only when the headline itself gives an old period."""
    years = [int(year) for year in _YEAR_RE.findall(title)]
    if not years or max(years) >= int(TODAY[:4]):
        return False
    start, end = extract_dates(title, ref_year=years[0], is_html=False)
    return bool(start and end and start < end < TODAY)

# ── 新聞時效過濾 ───────────────────────────────────────────────────────────────

MAX_NEWS_AGE_DAYS = 45  # 只處理近 N 天發布的新聞（過舊的多半是已結束活動）

def pubdate_age_days(pub: str) -> float | None:
    """回傳新聞距今幾天；無法解析回 None"""
    try:
        dt = parsedate_to_datetime(pub)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds() / 86400
    except Exception:
        return None


def article_queue_sort_key(item: dict) -> tuple:
    """Official sources first, then oldest unseen news so backlog cannot starve."""
    age = pubdate_age_days(item.get("pubDate", ""))
    return (
        0 if is_official_source(item.get("source", "")) else 1,
        1 if age is None else 0,
        -(age or 0),
        item.get("title", ""),
    )


def allocate_processing_limits(eligible_by_brand: dict[str, list[dict]]) -> dict[str, int]:
    """Share the existing total budget so unused brand slots drain other backlogs."""
    limits = {
        brand: min(len(items), MAX_PER_BRAND)
        for brand, items in eligible_by_brand.items()
    }
    total_budget = MAX_PER_BRAND * len(eligible_by_brand)
    spare = total_budget - sum(limits.values())
    while spare > 0:
        backlogged = [
            brand for brand, items in eligible_by_brand.items()
            if limits[brand] < len(items)
        ]
        if not backlogged:
            break
        backlogged.sort(
            key=lambda brand: len(eligible_by_brand[brand]) - limits[brand],
            reverse=True,
        )
        for brand in backlogged:
            if spare <= 0:
                break
            limits[brand] += 1
            spare -= 1
    return limits

# ── 去重（同一活動不同媒體報導）────────────────────────────────────────────────

def _norm(s: str) -> str:
    """正規化字串：轉小寫、去空白與符號，方便比對"""
    s = (s or "").lower()
    return re.sub(r"[\s\(\)（）®™☆★・·\-:：、。.,!！?？]", "", s)

GENERIC_DEDUP_LOCATIONS = {
    "ポケモンセンター",
    "ポケモンセンター各店",
    "台北寶可夢中心",
    "台灣寶可夢中心",
    "台湾宝可梦中心",
    "pokemoncenter",
    "pokemoncentertaipei",
}
GENERIC_DEDUP_LOCATION_HINTS = [
    "各店",
    "各店舗",
    "対象店",
    "一部店舗",
    "一部キデイランド店舗",
    "公式ショップ",
    "ホビーショップ",
]
GENERIC_DEDUP_LOCATION_KEYS = {_norm(x) for x in GENERIC_DEDUP_LOCATIONS}
CHAINWIDE_LOCATION_HINTS = [
    "全国",
    "全國",
    "各店",
    "各店舗",
    "オンライン",
    "online",
]

CHAIN_CAMPAIGN_ALIASES = {
    "flower-miffy": ["Flower Miffy", "フラワーミッフィー"],
}

CHAIN_CAMPAIGN_CONCEPTS = [
    ("birthday", ["birthday", "バースデー", "誕生日", "生日"]),
    ("anniversary", ["anniversary", "周年", "週年"]),
]

SPECIAL_ACTIVITY_ALIASES = [
    ("chiikawa-days-taipei", ["CHIIKAWA DAYS", "吉伊卡哇台北特展", "台北特展"]),
    ("chiikawa-pocket-taipei", ["袋著走", "pocket_taipei", "pocket pop up", "pocket-pop-up"]),
]
SPECIAL_PRODUCT_ALIASES = [
    ("pokemon-yurutto-taipei", ["Pokémon Yurutto", "Pokemon Yurutto", "ポケモンゆるっと", "卡娜赫拉"]),
]
GLOBAL_PRODUCT_ALIASES = {
    "pokemon": [
        ("pokemon-miare-badge-collection", ["缶バッジコレクション〜ミアレ編〜", "缶バッジコレクション ミアレ編"]),
    ],
    "chiikawa": [
        ("chiikawa-tokyo-banana-eco-bag", ["東京ばな奈", "東京香蕉", "バナナプリンケーキ", "環保袋組"]),
    ],
}
MIFFY_ACTIVITY_ALIASES = [
    ("miffy-handwriting-village-vanguard", ["てがきのぬくもりフェア", "手寫溫度", "手寫的溫暖"]),
]
MIFFY_PRODUCT_ALIASES = [
    ("miffy-tokyo-stationmaster", ["駅長さんミッフィー", "東京駅限定", "東京車站限定", "站長米飛兔"]),
]

def is_generic_dedup_location(loc: str) -> bool:
    """Locations too broad to prove two product launches are the same event."""
    text = loc or ""
    norm = _norm(text)
    return norm in GENERIC_DEDUP_LOCATION_KEYS or any(
        hint.lower() in text.lower() for hint in GENERIC_DEDUP_LOCATION_HINTS
    )

def is_chainwide_location(loc: str) -> bool:
    text = loc or ""
    lower = text.lower()
    return any(hint.lower() in lower for hint in CHAINWIDE_LOCATION_HINTS)

def _event_blob(ev: dict) -> str:
    parts = []
    for field in ("title", "locationName", "summaryZh", "sourceTitle", "sourceUrl"):
        value = ev.get(field)
        if isinstance(value, str):
            parts.append(value)
    tags = ev.get("tags")
    if isinstance(tags, list):
        parts.extend(str(tag) for tag in tags)
    return _norm(" ".join(parts))


STRONG_EVENT_IDENTITY_RULES = (
    {"brand": "chiikawa", "types": {"popup", "campaign", "new_product"},
     "concept": "chiikawa-tokyobanana-ueno", "country": True,
     "patterns": ((("東京ばな奈", "東京香蕉"), ("上野駅", "上野站", "上野車站")),),
     "scope": "date"},
    {"brand": "miffy", "types": {"popup", "campaign", "new_product"},
     "concept": "miffy-changhua-lantern-festival", "country": True,
     "patterns": ((("月影燈季", "米飛兔光影展", "miffy的雲朵旅行"), ("彰化", "八卦山")),),
     "scope": "date"},
    {"brand": "chiikawa", "types": {"popup", "campaign", "new_product"},
     "concept": "chiikawa-tokyobanana-gransta", "country": True,
     "patterns": ((("東京ばな奈", "東京香蕉"), ("グランスタ東京", "GRANSTA", "東京駅")),),
     "scope": "date"},
    {"brand": "pokemon", "types": {"new_product"}, "concept": "pokemon-taipei-kalos", "patterns": ((("卡洛斯", "kalos"), ("Timeless Adventure", "30週年")),), "scope": "date", "country": True},

    {
        "brand": "chiikawa", "types": {"popup", "campaign", "new_product"},
        "concept": "chiikawa-tokyobanana-okinawa", "country": True,
        "patterns": ((("東京ばな奈", "東京香蕉"), ("沖縄", "沖繩", "PARCO CITY")),),
        "scope": "date",
    },

    {"brand": "chiikawa", "types": {"store"}, "concept": "chiikawa-kyoto-nishiki-castella", "patterns": ((("京都錦店", "京都錦市場", "kyoto-nishiki-market"), ("ベビーカステラ", "Baby Castella", "baby-castella")),), "scope": "city", "country": True},
    {"brand": "pokemon", "types": {"new_product", "lottery", "reservation"}, "concept": "pokemon-my-party", "patterns": ((("My Pokémon Party", "My Pokemon Party", "キミだけの「てもち」", "自分だけの「てもち」", "pokemon-goods-261030-05", "261030_to02"),),), "scope": "date", "country": True},
    {'brand': 'chiikawa', 'types': {'campaign', 'cafe', 'popup'}, 'concept': 'chiikawa-christmas-market', 'patterns': ((('ちいかわクリスマスマーケット', '吉伊卡哇聖誕市集'),),), 'scope': 'date', 'country': True},
    {'brand': 'chiikawa', 'types': {'campaign', 'cafe', 'popup'}, 'concept': 'chiikawa-oita-popup', 'patterns': ((('イオンパークプレイス大分', 'pus_aoit', 'aeon-park-place-oita'),),), 'scope': 'date', 'country': True},
    {'brand': 'pokemon', 'types': {'new_product'}, 'concept': 'pokemon-christmas-junbi', 'patterns': ((('クリスマスじゅんびチュウ', 'pokemon-goods-261016-01'),),), 'scope': 'date', 'country': True},
    {'brand': 'pokemon', 'types': {'new_product'}, 'concept': 'pokemon-miare-elegant-day', 'patterns': ((('ミアレの優雅な一日', '261016_go01', 'article/202610/91192'),),), 'scope': 'date', 'country': True},
    {'brand': 'pokemon', 'types': {'new_product'}, 'concept': 'pokemon-taipei-unova-halloween', 'patterns': ((('6884725', 'pokemon-center-taipei-2026-10-24-new-products'),),), 'scope': 'date', 'country': True},
    {
        "brand": "miffy",
        "types": {"popup", "cafe", "campaign"},
        "concept": "miffy-kobe-waterfront-night",
        "patterns": (
            (("KOBE PORT TOWER", "神戸ポートタワー", "神戶港塔",
              "神戸ウォーターフロント", "神戶海側", "神戸・海側"),),
        ),
        "scope": "date",
    },
    {
        "brand": "miffy",
        "types": {"popup", "cafe", "campaign"},
        "concept": "miffy-vermeer-pearl-earring-exhibition",
        "patterns": (
            (("フェルメール", "Vermeer", "費爾梅爾"),
             ("真珠の耳飾りの少女", "戴珍珠耳環的少女", "珍珠耳環少女")),
            (("真珠の耳飾りの少女", "戴珍珠耳環的少女", "珍珠耳環少女"),),
            (("フェルメール", "Vermeer", "費爾梅爾"),),
        ),
        "scope": "date",
    },
    {
        "brand": "miffy",
        "types": {"popup", "cafe", "campaign"},
        "concept": "miffy-huis-ten-bosch-birthday-season",
        "patterns": (
            (("ハウステンボス", "Huis Ten Bosch", "豪斯登堡", "huistenbosch"),
             ("バースデーシーズン", "Birthday Season", "生日季")),
        ),
        "scope": "date",
    },
    {
        "brand": "miffy",
        "types": {"popup", "campaign", "new_product"},
        "concept": "miffy-style-yurakucho-popup",
        "patterns": (
            (("miffy style",), ("有楽町", "有樂町"), ("POP UP", "POPUP", "ポップアップ")),
            (("Miffy", "ミッフィー", "米飛兔"), ("有楽町", "有樂町"),
             ("POP UP", "POPUP", "ポップアップ", "快閃")),
        ),
        "match_fields": ("title", "locationName"),
        "scope": "year",
    },
    {
        "brand": "miffy",
        "types": {"popup", "campaign", "new_product"},
        "concept": "miffy-style-osaka-umeda-popup",
        "patterns": (
            (("miffy style",), ("大阪梅田", "梅田店"),
             ("POP UP", "POPUP", "ポップアップ")),
            (("Miffy", "ミッフィー", "米飛兔"), ("大阪梅田", "梅田店"),
             ("POP UP", "POPUP", "ポップアップ", "快閃")),
        ),
        # Multi-city roundup source titles mention Osaka and Sapporo together;
        # only the row's own title/location may determine its branch identity.
        "match_fields": ("title", "locationName"),
        "scope": "year",
    },
    {
        "brand": "miffy",
        "types": {"popup", "campaign", "new_product"},
        "concept": "miffy-style-sapporo-popup",
        "patterns": (
            (("miffy style",), ("札幌", "札幌アピア"),
             ("POP UP", "POPUP", "ポップアップ")),
            (("Miffy", "ミッフィー", "米飛兔"), ("札幌", "札幌アピア"),
             ("POP UP", "POPUP", "ポップアップ", "快閃")),
        ),
        "match_fields": ("title", "locationName"),
        "scope": "year",
    },
    {
        "brand": "miffy",
        "types": {"popup", "campaign", "cafe", "new_product"},
        "concept": "miffy-huis-ten-bosch-halloween",
        "patterns": (
            (("ハウステンボス", "Huis Ten Bosch", "豪斯登堡", "huistenbosch"),
             ("ハロウィ", "Halloween", "萬聖節")),
        ),
        "scope": "year",
    },
    {
        "brand": "miffy",
        "types": {"popup", "campaign", "new_product"},
        "concept": "flower-miffy-sunshine-alpa-10th",
        "patterns": (
            (("Flower Miffy", "フラワーミッフィー"),
             ("サンシャインシティアルパ", "Sunshine City Alpa"),
             ("10周年", "10週年", "10th")),
        ),
        "scope": "date",
    },
    {
        "brand": "miffy",
        "types": {"popup", "campaign", "cafe"},
        "concept": "miffy-zakka-festa-kobe-hankyu",
        "patterns": (
            (("zakkaフェスタ", "zakka festa"), ("神戸阪急", "神戶阪急")),
        ),
        "match_fields": ("title", "sourceTitle"),
        "scope": "month",
    },
    {
        "brand": "miffy",
        "types": {"popup", "campaign", "cafe"},
        "concept": "miffy-zakka-festa-nara",
        "patterns": (
            (("zakkaフェスタ", "zakka festa", "雑貨フェス", "雜貨祭"),
             ("奈良", "近鉄百貨店 奈良店")),
        ),
        "match_fields": ("title", "locationName", "sourceTitle"),
        "scope": "year",
    },
    {
        "brand": "miffy",
        "types": {"popup", "campaign", "cafe", "new_product"},
        "concept": "miffy-huis-ten-bosch-winter",
        "patterns": (
            (("ハウステンボス", "Huis Ten Bosch", "豪斯登堡", "huistenbosch"),
             ("ウィンターホリデー", "Winter Holiday", "冬季假期",
              "ミッフィー・クリスマス", "Miffy聖誕", "ディック・ブルーナ テーブル",
              "ミッフィーのサンタチーズケーキバー", "ミッフィーのストロベリーティーオーレ")),
        ),
        "scope": "year",
    },
    {
        "brand": "miffy",
        "types": {"popup", "campaign", "cafe"},
        "concept": "dick-bruna-table-kobe-hankyu-popup",
        "patterns": (
            (("Dick Bruna TABLE", "ディック・ブルーナ テーブル"),
             ("神戸阪急", "神戶阪急")),
        ),
        "match_fields": ("title", "locationName"),
        "scope": "month",
    },
    {
        "brand": "chiikawa",
        "types": {"popup", "cafe", "campaign"},
        "concept": "chiikawa-kura-sushi-campaign",
        "patterns": (
            (("くら寿司", "藏壽司", "Kura Sushi", "kurasushi"),),
        ),
        "scope": "quarter",
    },
    {
        "brand": "chiikawa",
        "types": {"popup", "cafe", "campaign", "store", "new_product"},
        "concept": "chiikawa-centrair-popup",
        "patterns": (
            (("中部国際空港", "セントレア", "Centrair", "pus_cbca", "centrair-2026"),),
        ),
        "scope": "date",
    },
    {
        "brand": "chiikawa",
        "types": {"popup", "campaign"},
        "concept": "chiikawa-baby-haneda-popup",
        "patterns": (
            (("Chiikawa Baby", "ちいかわベビー"), ("羽田空港", "羽田機場", "Haneda")),
        ),
        "scope": "end",
    },
    {
        "brand": "chiikawa",
        "types": {"popup", "campaign", "cafe", "new_product"},
        "concept": "chiikawa-park-halloween-2026",
        "patterns": (
            (("ちいかわパーク", "Chiikawa Park", "吉伊卡哇主題"),
             ("ハロウィ", "Halloween", "萬聖節", "秋季限定")),
        ),
        "scope": "year",
    },
    {
        "brand": "chiikawa",
        "types": {"popup", "campaign", "store"},
        "concept": "chiikawa-koriyama-popup",
        "patterns": (
            (("アティ郡山", "郡山"), ("POP UP", "ポップアップ", "快閃")),
        ),
        "scope": "end",
    },
    {
        "brand": "chiikawa",
        "types": {"popup", "campaign"},
        "concept": "chiikawa-aeon-okazaki-popup",
        "patterns": (
            (("イオンモール岡崎", "aeonmall-okazaki", "pus_aoka", "岡崎"),),
        ),
        "scope": "date",
    },
    {
        "brand": "pokemon",
        "types": {"new_product"},
        "concept": "pokemon-patapata-plush",
        "patterns": (
            (("ぱたぱたっ！ぬいぐるみ", "ぱたぱたっ!ぬいぐるみ", "拍動玩偶"),),
        ),
        "scope": "date",
    },
    {
        "brand": "pokemon",
        "types": {"new_product", "campaign"},
        "concept": "pokemon-magic-hour-illusion",
        "patterns": (
            (("Magic Hour Illusion",),),
        ),
        "scope": "year",
    },
    {
        "brand": "pokemon",
        "types": {"new_product"},
        "concept": "pokemon-timeless-adventure-erabu",
        "patterns": (
            (("ピックアップテーマ「えらぶ」", "テーマ「えらぶ」", "30周年テーマ「えらぶ」"),),
            (("Pokémon Timeless Adventure",), ("えらぶ",)),
        ),
        "scope": "date",
        "country": True,
    },
    {
        "brand": "pokemon",
        "types": {"new_product"},
        "concept": "pokemon-taipei-mini-held-items",
        "patterns": (
            (("迷你持有物",),
             ("Pokémon Center TAIPEI", "Pokemon Center TAIPEI",
              "台北寶可夢中心", "台灣寶可夢中心")),
        ),
        "scope": "date",
        "country": True,
    },
    {
        "brand": "chiikawa",
        "types": {"store"},
        "concept": "chiikawa-park-store-lucua",
        "patterns": (
            (("ちいかわパークストア", "ちいかわパーク公式ショップ",
              "ちいかわパーク」公式ショップ", "Chiikawa Park Store"),),
            (("LUCUA SOUTH", "ルクア サウス", "ルクア大阪新館"),
             ("全国初店", "全国初店舗", "全国初出店", "全國初店")),
        ),
        "scope": "city",
    },
)


STRONG_EVENT_IDENTITY_RULES += ({
    "brand": "miffy", "types": {"popup", "campaign", "new_product"},
    "concept": "flower-miffy-yokohama-marche",
    "patterns": ((("Flower Miffy Pop-Up Marche",),
                  ("横浜赤レンガ", "橫濱赤煉瓦", "橫濱紅磚")),),
    "scope": "date",
}, {
    "brand": "chiikawa", "types": {"popup", "campaign", "new_product"},
    "concept": "chiikawa-taichung-railway-popup", "country": True,
    "patterns": ((("臺中驛鐵道文化園區", "台中驛鐵道文化園區", "pus_ticg",
                   "chiikawa-pop-up-store-taichung-2026"),),),
    "scope": "date",
}, {
    "brand": "pokemon", "types": {"new_product"},
    "concept": "pokemon-snowman-plush", "country": True,
    "patterns": (
        (("ゆきだるまぬいぐるみ", "261120_to01"),),
        (("雪人玩偶", "雪人造型絨毛玩偶"), ("阿羅拉六尾",), ("可達鴨",), ("百變怪",)),
    ),
    "scope": "date",
}, {
    "brand": "pokemon", "types": {"new_product"},
    "concept": "pokemon-wind-wave-first-partner-plush", "country": True,
    "patterns": ((("ウインド・ウェーブ", "寶可夢 風與波", "寶可夢 風之浪潮"),
                  ("最初のパートナー", "御三家", "最初的夥伴"),
                  ("ぬいぐるみ", "玩偶")),),
    "scope": "date",
}, {
    "brand": "pokemon", "types": {"new_product"},
    "concept": "pokemon-fresh-farm", "country": True,
    "patterns": ((("PIKA PIKA Fresh Farm", "とある農場でお手伝いするポケモンたち", "pokemon-goods-261123-02"),),),
    "scope": "date",
}, {
    "brand": "chiikawa", "types": {"popup", "campaign"},
    "concept": "chiikawa-9090-taipei", "country": True,
    "patterns": ((("9090",), ("台北", "臺北", "南港")),),
    "match_fields": ("title", "locationName", "sourceTitle"),
    "scope": "date",
}, {
    "brand": "pokemon", "types": {"popup", "campaign"},
    "concept": "pokemon-taipei-metro-anniversary", "country": True,
    "patterns": ((("30週年", "30周年"), ("忠孝復興",), ("商品館", "快閃店", "快閃專館")),),
    "scope": "date",
}, {
    "brand": "pokemon", "types": {"new_product"},
    "concept": "pokemon-taipei-holiday-helpers", "country": True,
    "patterns": ((("Holiday Helpers", "pokemonholidayhelpers"), ("台北", "臺北", "Taipei")),),
    "scope": "date",
},)


def strong_event_identity_key(ev: dict) -> str | None:
    """Stable identity for named events/stores whose media wording varies widely."""
    for rule in STRONG_EVENT_IDENTITY_RULES:
        if ev.get("brand") != rule["brand"] or ev.get("type") not in rule["types"]:
            continue
        fields = rule.get("match_fields")
        blob = (
            _norm(" ".join(str(ev.get(field, "")) for field in fields))
            if fields else _event_blob(ev)
        )
        matched = any(
            all(any(_norm(alias) in blob for alias in alias_group) for alias_group in pattern)
            for pattern in rule["patterns"]
        )
        if not matched:
            continue
        parts = [rule["brand"], rule["concept"]]
        if rule.get("country"):
            parts.append(ev.get("country", ""))
        scope = rule["scope"]
        if scope == "date":
            if not ev.get("startDate"):
                return None
            parts.append(ev["startDate"])
        elif scope == "month":
            if not ev.get("startDate"):
                return None
            parts.append(ev["startDate"][:7])
        elif scope == "quarter":
            if not ev.get("startDate"):
                return None
            year, month = ev["startDate"].split("-")[:2]
            parts.append(f"{year}-Q{(int(month) - 1) // 3 + 1}")
        elif scope == "year":
            date_value = ev.get("startDate") or ev.get("endDate")
            if not date_value:
                return None
            parts.append(date_value[:4])
        elif scope == "end":
            if not ev.get("endDate"):
                return None
            parts.append(ev["endDate"])
        elif scope == "city":
            parts.append(ev.get("city", ""))
        return "|".join(parts)
    return None

def chain_campaign_key(ev: dict) -> str | None:
    """Stable key for chain-wide activity pages that may mention one store first."""
    if ev.get("type", "") not in ACTIVITY_TYPES:
        return None
    start = ev.get("startDate", "")
    if not start:
        return None
    blob = _event_blob(ev)
    chain = next(
        (
            name for name, aliases in CHAIN_CAMPAIGN_ALIASES.items()
            if any(_norm(alias) in blob for alias in aliases)
        ),
        "",
    )
    if not chain:
        return None
    concept = next(
        (
            name for name, aliases in CHAIN_CAMPAIGN_CONCEPTS
            if any(_norm(alias) in blob for alias in aliases)
        ),
        "",
    )
    if not concept:
        return None
    return "|".join([ev.get("brand", ""), chain, concept, start])


def chiikawa_popup_venue_key(ev: dict) -> str | None:
    """Identity for a venue-specific Chiikawa popup without conflating branches."""
    if ev.get("brand") != "chiikawa" or ev.get("type") not in ACTIVITY_TYPES:
        return None
    start = ev.get("startDate", "")
    location = ev.get("locationName", "")
    if not start or not location or is_generic_dedup_location(location):
        return None
    blob = _event_blob(ev)
    if not any(_norm(signal) in blob for signal in (
        "POP UP", "POPUP", "ポップアップ", "快閃",
    )):
        return None
    family = "standard"
    for name, aliases in (
        ("baby", ("Chiikawa Baby", "ちいかわベビー")),
        ("pocket", ("ちいかわぽけっと", "Chiikawa Pocket")),
        ("movie", ("映画ちいかわ", "電影吉伊卡哇")),
        ("magical", ("まじかるちいかわ",)),
    ):
        if any(_norm(alias) in blob for alias in aliases):
            family = name
            break
    venue = _norm(location)
    # The Taipei A9 popup is also reported with the reversed mall shorthand.
    # Full-match the known branch aliases so A11 and other SKM venues stay distinct.
    if ev.get("country") == "TW" and re.fullmatch(
        r"(?:信義新光三越|新光三越台北信義新天地)(?:a9(?:9f|9樓)?(?:宴會展演館)?)?",
        venue,
    ):
        venue = "taipei-xinyi-skm-a9"
    venue = re.sub(r"(?:本館|東館|西館|南館|北館)?\d+(?:階|f).*$", "", venue, flags=re.I)
    if len(venue) < 3:
        return None
    return "|".join(["chiikawa", f"venue-popup-{family}", venue, start])

def special_activity_key(ev: dict) -> str | None:
    """Known activities where media titles vary too much for fuzzy title dedup."""
    start = ev.get("startDate", "")
    blob = _event_blob(ev) + _norm(ev.get("sourceUrl", ""))
    brand = ev.get("brand")
    ev_type = ev.get("type", "")
    if (
        start
        and brand == "chiikawa"
        and ev_type in ACTIVITY_TYPES
        and any(_norm(alias) in blob for alias in (
            "羽田空港", "羽田機場", "haneda airport", "haneda-airport", "pus_hnds",
        ))
    ):
        return "|".join([brand, "chiikawa-haneda-airport-popup", start])
    strong_key = strong_event_identity_key(ev)
    if strong_key:
        return strong_key
    if not start:
        return None
    is_taipei = ev.get("city") == "Taipei" or any(
        token in blob for token in (_norm("台北"), _norm("臺北"), "taipei")
    )
    if brand == "chiikawa" and ev_type in ACTIVITY_TYPES:
        if is_taipei:
            for concept, aliases in SPECIAL_ACTIVITY_ALIASES:
                if any(_norm(alias) in blob for alias in aliases):
                    return "|".join([brand, concept, start])
        venue_key = chiikawa_popup_venue_key(ev)
        if venue_key:
            return venue_key
        return None
    if brand in GLOBAL_PRODUCT_ALIASES and ev_type in SELLING_TYPES:
        for concept, aliases in GLOBAL_PRODUCT_ALIASES[brand]:
            if any(_norm(alias) in blob for alias in aliases):
                return "|".join([brand, concept, start])
    if brand == "pokemon" and ev_type in SELLING_TYPES:
        if not is_taipei:
            return None
        for concept, aliases in SPECIAL_PRODUCT_ALIASES:
            if any(_norm(alias) in blob for alias in aliases):
                return "|".join([brand, concept, start])
    if brand == "miffy" and ev_type in SELLING_TYPES:
        is_tokyo_station = any(_norm(alias) in blob for alias in ["東京駅", "東京車站", "東京駅店"])
        if is_tokyo_station:
            for concept, aliases in MIFFY_PRODUCT_ALIASES:
                if any(_norm(alias) in blob for alias in aliases):
                    return "|".join([brand, concept, start])
    if brand == "miffy" and ev_type in ACTIVITY_TYPES:
        for concept, aliases in MIFFY_ACTIVITY_ALIASES:
            if any(_norm(alias) in blob for alias in aliases):
                return "|".join([brand, concept, start])
    return None

# 知名場館別名 → 統一代號（讓同場館不同寫法能去重）
VENUE_CANON = [
    (["ハウステンボス", "huistenbosch", "豪斯登堡", "huistenbo"], "huistenbosch"),
    (["ピューロランド", "puroland", "彩虹樂園", "三麗鷗樂園", "サンリオピューロランド"], "puroland"),
    (["スカイツリー", "晴空塔", "ソラマチ", "skytree", "そらまち"], "skytree"),
    # 台灣常見活動場館（同活動常被不同媒體用不同標題報導，靠場館統一去重）
    (["夢時代", "統一時代", "時代會館", "統一夢時代", "dream mall"], "kaohsiung-dreammall"),
    (["華山1914", "華山文創", "華山"], "huashan"),
    (["松山文創", "松菸", "松山文化創意"], "matsuyama-bunka"),
    (["駁二"], "pier2"),
    (["勤美誠品", "草悟道", "勤美"], "taichung-cmp"),
    (["新光三越台南", "南紡"], "tainan-skm"),
]

def canon_venue(loc: str, title: str = "") -> str | None:
    blob = _norm(loc) + _norm(title)
    for aliases, canon in VENUE_CANON:
        if any(a in blob for a in aliases):
            return canon
    return None


def location_compatibility(left_loc: str, right_loc: str,
                           left_title: str = "", right_title: str = "") -> bool | None:
    """Return True for the same venue, False for distinct venues, None if unknown.

    Chain branches such as AEON MALL share most of their text, so a fuzzy string
    score is not evidence that they are the same place. Exact/contained names and
    curated venue aliases are the only automatic positive matches.
    """
    if not left_loc or not right_loc:
        return None
    if bool(is_chainwide_location(left_loc)) != bool(is_chainwide_location(right_loc)):
        return False
    left_venue = canon_venue(left_loc, left_title)
    right_venue = canon_venue(right_loc, right_title)
    if left_venue or right_venue:
        return bool(left_venue and left_venue == right_venue)
    left_norm, right_norm = _norm(left_loc), _norm(right_loc)
    if not left_norm or not right_norm:
        return None
    if left_norm == right_norm:
        return True
    shorter, longer = sorted((left_norm, right_norm), key=len)
    if len(shorter) >= 4 and shorter in longer:
        return True
    return False

def _days_ago_iso(iso_date: str) -> float | None:
    """YYYY-MM-DD 距今幾天；無法解析回 None"""
    try:
        today = datetime.strptime(TODAY, "%Y-%m-%d").date()
        target = datetime.strptime(iso_date, "%Y-%m-%d").date()
        return float((today - target).days)
    except Exception:
        return None

def _date_gap_days(a: str, b: str) -> int | None:
    try:
        da = datetime.strptime(a, "%Y-%m-%d")
        db = datetime.strptime(b, "%Y-%m-%d")
        return abs((da - db).days)
    except Exception:
        return None


def _approximate_start_age_days(ev: dict) -> float | None:
    """Internal lifecycle date for official sources that only say early/mid/late month."""
    blob = " ".join(str(ev.get(field, "")) for field in (
        "title", "summaryZh", "sourceTitle",
    ))
    match = re.search(r"(20\d{2})年\s*(\d{1,2})月\s*(上旬|中旬|下旬)", blob)
    if not match:
        return None
    day = {"上旬": 1, "中旬": 11, "下旬": 21}[match.group(3)]
    try:
        target = datetime(int(match.group(1)), int(match.group(2)), day).date()
        today = datetime.strptime(TODAY, "%Y-%m-%d").date()
        return float((today - target).days)
    except ValueError:
        return None

# 無結束日時，依類型用「起始日距今天數」推估是否已過期（補洞：無 endDate 的活動
# 原本永遠清不掉，導致過期活動殘留）。活動型檔期通常數天~數週；商品發售熱度約兩月。
ACTIVITY_TYPES = {"popup", "cafe", "campaign"}      # 有明確檔期的活動
SELLING_TYPES  = {"new_product", "lottery", "reservation"}  # 商品發售/抽選/預約

_NOWNEWS_FAINTED_URL = "https://www.nownews.com/news/6882679"
_FLOWER_MIFFY_CHRISTMAS_URL = "https://prtimes.jp/main/html/rd/p/000002237.000022901.html"
_MIFFY_HTB_WINTER_URLS = {
    "https://prtimes.jp/main/html/rd/p/000000725.000023462.html",
    "https://dtimes.jp/post-1413219/",
}


def _source_visible_text(text: str) -> str:
    visible = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ", text or "", flags=re.I)
    visible = re.sub(r"<[^>]+>", " ", visible)
    return re.sub(r"\s+", " ", html.unescape(visible.replace("　", " "))).strip()


def _taiwan_store_sale_date(text: str, ref_year: int | None) -> str:
    if not text:
        return ""
    date_text = (
        r"(?<![\d/])(?:(?P<year>20\d{2})\s*(?:年|/)\s*)?"
        r"(?P<month>\d{1,2})\s*(?:月|/)\s*(?P<day>\d{1,2})\s*日?"
        r"\s*(?:（[^）]*）|\([^)]*\))?\s*(?:(?P<new_year>20\d{2})\s*年\s*元旦)?"
    )
    patterns = (
        date_text + r"[^。！？\n]{0,180}?(?:上架|發售|販售|登場|開賣|推出|再到貨)",
        r"(?:上架|發售|販售|開賣|推出)日?[^。！？\n]{0,80}?" + date_text,
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text, re.I):
            month, day = int(match["month"]), int(match["day"])
            new_year = match["new_year"] if (month, day) == (1, 1) else None
            year = match["year"] or new_year or ref_year
            if not year:
                continue
            try:
                return datetime(int(year), month, day).date().isoformat()
            except ValueError:
                continue
    return ""


def normalize_source_event(event: dict, *, source_url: str = "", page_text: str = "",
                           ref_year: int | None = None) -> dict:
    """Apply deterministic corrections backed by the original source.

    AI extraction may select a useful subtopic, but country, venue, dates, and
    scope are re-anchored to source text before save. URL-specific branches
    also migrate already-saved records during cleanup.
    """
    data = dict(event)
    url = source_url or data.get("sourceUrl", "")
    if url:
        data["sourceType"] = source_type_for_url(url)
    if (data.get("brand") == "chiikawa"
            and url.split("?", 1)[0].rstrip("/") == "https://cafe.parco.jp/event/chiikawarestaurant_drinkT_shizuoka"):
        data.update(sourceUrl="https://prtimes.jp/main/html/rd/p/000004138.000003639.html",
                    sourceType="official_social")
    visible = _source_visible_text(page_text)
    evidence = " ".join([
        data.get("title", ""), data.get("summaryZh", ""),
        data.get("sourceTitle", ""), visible,
    ])

    if data.get("brand") == "miffy" and url == "https://prtimes.jp/main/html/rd/p/000002293.000022901.html":
        # The Yokohama popup dates in the footer do not apply to the two
        # New Year decorations, which go on sale at the permanent stores.
        data.update(type="new_product", country="JP", city="",
                    locationName="全国のFlower Miffy実店舗",
                    startDate="2026-12-01", endDate="")

    # Verified 2026-11-16: media titles cannot create a second venue identity.
    if data.get("brand") == "chiikawa":
        aliases = {
            "https://ure.pia.co.jp/articles/-/3560227": ("https://chiikawa-info.jp/p26/chiikawaclinic/index.html#tokyo", "Tokyo", "東京駅一番街 東京キャラクターストリートいちばんプラザ", "2026-11-27", "2026-12-24"),
            "https://collabo-cafe.com/events/collabo/chiikawa-nov-popup-aeonmall-hanyu-2026/": ("https://chiikawa-info.jp/p26/pus_ahny/index.html", "Saitama", "イオンモール羽生 1F 東コート", "2026-11-28", "2026-12-13"),
            "https://collabo-cafe.com/events/collabo/chiikawa-muchauma-sushi-popup-new-chitose-2026/": ("https://chiikawa-info.jp/ck_sushi.html#new_chitose-2026-11-27", "Chitose", "新千歳空港 国内線旅客ターミナルビル2階 センタープラザ", "2026-11-27", "2026-12-20"),
        }
        if url in aliases:
            target, city, venue, start, end = aliases[url]
            data.update(sourceUrl=target, sourceType="official_site", country="JP", city=city,
                        locationName=venue, startDate=start, endDate=end, type="popup")
            if "muchauma-sushi" in url:
                data.update(summaryZh="吉伊卡哇壽司主題快閃店於新千歲機場販售主題周邊商品。", tags=["快閃店", "限定商品", "北海道"])

    # Verified media aliases must resolve to the existing official venue record.
    if data.get("brand") == "chiikawa" and url.rstrip("/") == "https://utsunomiya.goguynet.jp/2026/11/14/chiikawa_tobu-2":
        data.update(startDate="2026-11-13", endDate="2026-12-01", country="JP", city="Tochigi",
                    locationName="東武宇都宮百貨店 5階 イベントプラザ",
                    sourceUrl="https://chiikawa-info.jp/p26/pus_tbun/index.html", sourceType="official_site")
    if data.get("brand") == "chiikawa" and url == "https://news.infoseek.co.jp/article/20261113bgmania20262704040/":
        data.update(startDate="2026-11-27", endDate="2026-12-24", country="JP", city="Tokyo",
                    locationName="東京駅一番街 東京キャラクターストリートいちばんプラザ",
                    sourceUrl="https://chiikawa-info.jp/p26/chiikawaclinic/index.html#tokyo", sourceType="official_site")
    if data.get("brand") == "chiikawa" and url == "https://collabo-cafe.com/events/collabo/chiikawa-nov-popup-ekimaru-jr-kyoto-2026/":
        data.update(startDate="2026-11-26", endDate="2026-12-10", country="JP", city="Kyoto",
                    locationName="エキマル ア・ラ・モードJR京都駅西口店",
                    sourceUrl="https://chiikawa-info.jp/p26/pus_ekky/index.html", sourceType="official_site")

    # This article describes goods at an existing shop, not a bounded popup.
    if data.get("brand") == "chiikawa" and url.rstrip("/") == "https://yashion.jp/event/46928":
        data.update(type="new_product", startDate="2026-11-27", endDate="",
                    country="JP", city="Koshigaya",
                    title="吉伊卡哇診所第一彈商品 越谷レイクタウン店",
                    locationName="イオンレイクタウンmori 3F ちいかわらんど 越谷レイクタウン店")

    if data.get("brand") == "chiikawa" and url == "https://sounova.com/anime/chiikawa-clinic-pop-up-store-taiwan":
        data.update(startDate="2026-12-18", endDate="2027-01-10", country="TW", city="Taipei",
                    locationName="華山1914文化創意產業園區 中2館")

    if data.get("brand") == "chiikawa" and url == "https://prtimes.jp/main/html/rd/p/000000412.000001117.html":
        data.update(startDate="2026-11-27", endDate="2026-12-24", country="JP", city="Tokyo",
                    title="吉伊卡哇診所 POP UP STORE 東京駅",
                    locationName="東京駅一番街 東京キャラクターストリートいちばんプラザ",
                    sourceUrl="https://chiikawa-info.jp/p26/chiikawaclinic/index.html#tokyo", sourceType="official_site")

    # Main popup dates, excluding the unrelated stamp rally in this roundup.
    if data.get("brand") == "chiikawa" and url == "https://kobe-journal.com/archives/5635643478.html":
        data.update(startDate="2026-11-11", endDate="2026-11-25", city="Kobe",
                    locationName="イオンモール神戸北 専門店1階 さざんかコート")
    if data.get("brand") == "chiikawa" and url == "https://report.iko-yo.net/articles/35571":
        data.update(startDate="2026-11-24", endDate="", city="Osaka",
                    locationName="LUCUA SOUTH 11F ナガノマーケット UMEDA")

    # This tour has five different venue periods; a generic extracted row must
    # represent the Tokyo stop only, never apply its dates to the whole tour.
    if (data.get("brand") == "chiikawa"
            and url == "https://mezamashi.media/articles/-/359207"
            and data.get("locationName") in {"全國5箇所", "全国5箇所"}):
        data.update(city="Tokyo", locationName="池袋PARCO 本館6F 0% IKEBUKURO",
                    startDate="2026-10-24", endDate="2026-11-23",
                    title="吉伊卡哇 Pocket POP UP STORE 池袋PARCO",
                    summaryZh="吉伊卡哇Pocket第四彈便當與店家主題周邊於池袋PARCO期間限定販售。其他城市各有獨立檔期。")

    # Venue popup period differs from the department store anniversary period.
    if data.get("brand") == "pokemon" and url == "https://news.pchome.com.tw/society/news586/20261105/index-79388506644076290002.html":
        data.update(startDate="2026-11-13", endDate="2026-11-22",
                    locationName="新光三越高雄左營店")

    # Official Grapestone release confirms this specific Okinawa sales event.
    if data.get("brand") == "chiikawa" and url in {
        "https://dtimes.jp/post-1436887/",
        "https://prtimes.jp/main/html/rd/p/000002181.000025606.html",
    }:
        data.update(country="JP", city="Okinawa",
                    locationName="サンエー浦添西海岸 PARCO CITY 2階センタープラザ",
                    startDate="2026-10-30", endDate="2026-11-08")

    if data.get("brand") == "chiikawa" and url == "https://prtimes.jp/main/html/rd/p/000000004.000187317.html":
        data.update(type="store", country="TW", city="Taipei", startDate="2026-11-21", endDate="",
                    locationName="CHIIKAWA OBANYAKI in TAIPEI（台北市大同區赤峰街41巷9號）",
                    needReservation=True, hasLimitedGoods=True,
                    summaryZh="吉伊卡哇大判燒台北常設店11月21日開幕，販售三種口味大判燒、茶飲與原創抱枕、玩偶吊飾；入店需事前預約，辦法由0% TAIPEI官方社群公布。")
    if data.get("brand") == "chiikawa" and url == "https://prtimes.jp/main/html/rd/p/000000080.000168561.html":
        data.update(locationName="日本ちいかわらんど常設店等指定實體店",
                    summaryZh="11月6日起於日本吉伊卡哇樂園常設店等指定實體店販售 Kiramekko Teddy Bear Christmas，共有吉伊卡哇、小八貓、兔兔3款，每款2,420日圓；部分其他場地有不同開賣日，依各店公告。")
    miffy_popup_venues = {
        "https://dickbruna.jp/news/202610/49227/": ("札幌", "Hokkaido", "札幌アピア", "2026-11-06", "2026-11-24"),
        "https://dickbruna.jp/news/202610/49063/": ("大阪梅田", "Osaka", "キデイランド大阪梅田店", "2026-10-31", "2026-11-17"),
    }
    if data.get("brand") == "miffy" and url in miffy_popup_venues:
        place, city, venue, start, end = miffy_popup_venues[url]
        data.update(title=f"Miffy miffy style POP UP SHOP in {place}", city=city,
                    locationName=venue, startDate=start, endDate=end, type="popup")
    if data.get("brand") == "miffy" and url == "https://prtimes.jp/main/html/rd/p/000000334.000086964.html":
        osaka = data.get("city") == "Osaka"
        data.update(
            title="Miffy ほかほかダイニング " + ("大阪心齋橋" if osaka else "東京押上"),
            type="cafe", country="JP", city="Osaka" if osaka else "Tokyo",
            locationName="Collabo_Index SHINSAIBASHI（心斎橋筋1-6-1 2F）" if osaka else "BOX cafe&space 東京ソラマチ店（東京ソラマチ 1F）",
            startDate="2026-11-26" if osaka else "2026-10-31",
            endDate="2027-01-11" if osaka else "2027-01-24",
            summaryZh="Miffy 冬季限定主題餐飲，提供燉菜、焗烤派、甜點與飲品，並販售原創周邊；可事先付費預約座位。",
            hasLimitedGoods=True, tags=["米飛兔", "限定餐飲", "原創商品"])
    if data.get("brand") == "pokemon" and url in {
        "https://www.tcpttw.com/life/2026/10/13/319676/",
        "https://www.4gamers.com.tw/news/detail/82511/be-prepared-for-pokexciting-in-taipei-2026",
    }:
        data.update(startDate="2026-10-10", endDate="2026-10-11")
    # October 22 postponement supersedes the original October 24 release.
    taipei_postponed_article = data.get("brand") == "pokemon" and url in {
        "https://www.nownews.com/news/6884725",
        "https://pokemonhubs.com/news/pokemon-center-taipei-2026-10-24-new-products/",
    }
    if taipei_postponed_article:
        data.update(title="Pokémon Center TAIPEI 合眾周邊與萬聖節蛋糕架（延期）",
                    startDate="2026-10-31", endDate="",
                    summaryZh="台北寶可夢中心實體店的 Pokémon Timeless Adventure 合眾文件夾、鑰匙圈、壓克力磚、貼紙組及萬聖節蛋糕架，因颱風由10月24日延至10月31日販售。")
    if url == "https://www.nownews.com/news/6883605":
        data.update(summaryZh="粉紅色 PokéXciting! 皮卡丘吉祥物10月20日到貨；最新公告10月23、24日暫停販售，預計10月25日恢復。入店號碼牌與購買限制依官方現場公告。", needReservation=False)
    known_fainted_article = url.rstrip("/") == _NOWNEWS_FAINTED_URL
    taiwan_store_evidence = known_fainted_article or any(signal in evidence for signal in (
        "Pokémon Center TAIPEI", "Pokemon Center TAIPEI",
        "台灣寶可夢中心", "台北寶可夢中心",
    ))
    if data.get("brand") == "pokemon" and taiwan_store_evidence:
        data.update({
            "country": "TW",
            "city": "Taipei",
            "locationName": "Pokémon Center TAIPEI（新光三越台北信義新天地 A11 3F）",
        })
        year = ref_year
        if not year:
            year_match = re.match(r"(20\d{2})", data.get("createdAt", ""))
            year = int(year_match.group(1)) if year_match else None
        # Original title is scoped to this story; generated summaries and full
        # pages can contain unrelated dates (including related articles).
        source_title = data.get("sourceTitle", "")
        sale_date = "" if taipei_postponed_article else (
            _taiwan_store_sale_date(source_title, year)
            or _taiwan_store_sale_date(visible, year)
            or ("" if source_title or visible else _taiwan_store_sale_date(evidence, year))
        )
        if sale_date and visible and not _taiwan_store_sale_date(source_title, None):
            explicit_date = _taiwan_store_sale_date(visible, None)
            if explicit_date and explicit_date[5:] == sale_date[5:]:
                sale_date = explicit_date
        if known_fainted_article and not sale_date:
            sale_date = "2026-10-17"
        if sale_date:
            data["startDate"] = sale_date
            data["endDate"] = ""

        if "迷你持有物" in evidence:
            # Media articles may recap unrelated delayed products or use the
            # article date as the sale date. Anchor this named product family
            # to the store launch described by the source instead.
            start_match = re.fullmatch(r"\d{4}-(\d{2})-(\d{2})", data.get("startDate", ""))
            sale_phrase = (
                f"{int(start_match.group(1))}月{int(start_match.group(2))}日開賣"
                if start_match else "販售"
            )
            data.update({
                "title": "Pokémon Center TAIPEI 迷你持有物系列",
                "type": "new_product",
                "summaryZh": (
                    f"台北寶可夢中心實體店{sale_phrase}迷你持有物系列：莓莓果、木子果、"
                    "文柚果、安撫之鈴及護符金幣，共5款，各150元，可搭配毛絨玩具使用。"
                ),
                "needReservation": False,
                "hasLimitedGoods": True,
                "tags": ["新品", "寶可夢中心", "台灣", "迷你持有物"],
            })

        fainted_evidence = known_fainted_article or any(signal in evidence for signal in (
            "Fainted", "戰敗系列", "失去戰鬥能力",
        ))
        if fainted_evidence:
            data.update({
                "title": "Pokémon Center TAIPEI「Fainted」系列吉祥物",
                "type": "new_product",
                "summaryZh": (
                    "Pokémon Center TAIPEI 推出 Fainted 系列吉祥物，重現皮卡丘、耿鬼、"
                    "卡比獸等寶可夢失去戰鬥能力的造型；實體店自 2026 年 10 月 17 日販售。"
                ),
                "needReservation": False,
                "hasLimitedGoods": False,
                "tags": ["寶可夢", "Pokémon Center TAIPEI", "Fainted", "吉祥物", "門市新品"],
            })
            if page_text:
                data["_sourceScopedProduct"] = True

    if url in _MIFFY_HTB_WINTER_URLS:
        data.update({
            "title": "Miffy 豪斯登堡聖誕與冬季假期",
            "type": "campaign",
            "country": "JP",
            "city": "Nagasaki",
            "locationName": "ハウステンボス",
            "startDate": "2026-11-06",
            "endDate": "2027-02-25",
            "summaryZh": (
                "豪斯登堡自 2026 年 11 月 6 日至 2027 年 2 月 25 日推出 Miffy 聖誕與"
                "冬季假期內容；聖誕期間包含 Dick Bruna Table 聯名餐飲、限定商品與特別秀。"
            ),
            "needReservation": False,
            "hasLimitedGoods": True,
            "tags": ["米飛兔", "豪斯登堡", "聖誕", "冬季假期", "限定餐飲", "限定商品"],
        })

    if url == _FLOWER_MIFFY_CHRISTMAS_URL:
        data.update({
            "title": "Flower Miffy 2026 聖誕花禮",
            "type": "new_product",
            "country": "JP",
            "city": "",
            "locationName": "日本全國 Flower Miffy 實體店",
            "startDate": "",
            "endDate": "",
            "summaryZh": (
                "Flower Miffy 預計自 2026 年 11 月上旬起陸續推出聖誕花圈與聖誕樹擺飾；"
                "部分款式於日本全國實體店及 Flower Miffy Pop-Up Marche 販售。"
            ),
            "needReservation": False,
            "hasLimitedGoods": True,
            "tags": ["米飛兔", "Flower Miffy", "聖誕花禮", "季節新品", "實體店"],
        })
    return data

def _real_source_url(ev: dict) -> str:
    url = ev.get("sourceUrl", "")
    release = re.fullmatch(
        r"https://(?:www\.)?prtimes\.(?:jp|com)(/main/html/rd/p/\d+\.\d+\.html)(?:[?#].*)?",
        url,
        re.I,
    )
    if release:
        return "https://prtimes.jp" + release[1]
    return "" if "google.com/search" in url else url

def is_same_event_for_update_diff(old: dict, new: dict) -> bool:
    """Whether `new` is the same real-world item as an older public entry."""
    if old.get("id") and old.get("id") == new.get("id"):
        return True
    if old.get("brand") != new.get("brand"):
        return False

    old_url, new_url = _real_source_url(old), _real_source_url(new)
    if old_url and old_url == new_url:
        old_city, new_city = old.get("city", ""), new.get("city", "")
        if old_city and new_city and old_city != new_city:
            return False
        old_loc, new_loc = old.get("locationName", ""), new.get("locationName", "")
        location_match = location_compatibility(
            old_loc, new_loc, old.get("title", ""), new.get("title", ""))
        same_center_chain = (
            old_url.startswith("https://www.pokemon.co.jp/goods/")
            and all(ev.get("type") == "new_product" and ev.get("country") == "JP" and not ev.get("city")
                    for ev in (old, new))
            and {_norm(old_loc), _norm(new_loc)} == {_norm("ポケモンセンター"), _norm("日本全國 Pokémon Center")}
        )
        if location_match is False and not same_center_chain:
            return False
        old_start, new_start = old.get("startDate", ""), new.get("startDate", "")
        if old_start and new_start:
            gap = _date_gap_days(old_start, new_start)
            if gap is not None and gap > 14:
                return False
        return True

    old_special = special_activity_key(old)
    new_special = special_activity_key(new)
    if old_special and old_special == new_special:
        return True
    old_chain = chain_campaign_key(old)
    new_chain = chain_campaign_key(new)
    if old_chain and old_chain == new_chain:
        return True

    old_title = old.get("title", "")
    new_title = new.get("title", "")
    old_norm, new_norm = _norm(old_title), _norm(new_title)
    old_city, new_city = old.get("city", ""), new.get("city", "")
    if old_city and new_city and old_city != new_city:
        return False

    old_loc, new_loc = old.get("locationName", ""), new.get("locationName", "")
    location_match = location_compatibility(old_loc, new_loc, old_title, new_title)
    if location_match is False:
        return False
    if old_norm and old_norm == new_norm:
        return True

    old_type, new_type = old.get("type", ""), new.get("type", "")
    if old_type in SELLING_TYPES or new_type in SELLING_TYPES:
        return False
    if old_type not in ACTIVITY_TYPES or new_type not in ACTIVITY_TYPES:
        return False

    old_start, new_start = old.get("startDate", ""), new.get("startDate", "")
    if not old_start or not new_start:
        return False
    gap = _date_gap_days(old_start, new_start)
    if gap is None or gap > 3:
        return False

    old_end, new_end = old.get("endDate", ""), new.get("endDate", "")
    if old_end and new_end and old_end != new_end:
        return False

    old_canon = canon_venue(old_loc, old_title)
    new_canon = canon_venue(new_loc, new_title)
    title_sim = SequenceMatcher(None, old_norm, new_norm).ratio()
    if old_canon and old_canon == new_canon and title_sim >= 0.5:
        return True
    if (
        old_loc and new_loc
        and SequenceMatcher(None, _norm(old_loc), _norm(new_loc)).ratio() >= 0.6
        and title_sim >= 0.5
    ):
        return True
    return False

def _is_past(ev: dict) -> bool:
    """活動是否已結束。
    - 有結束日：已過今天 = 過期。
    - 無結束日（補洞，避免殘留）：
        · 活動型(popup/cafe/campaign)：起始日距今 >30 天 = 過期；完全無日期 = 無法確認現行 → 當過期。
        · 商品型(new_product/lottery/reservation)：起始日距今 >60 天 = 過期；完全無日期 → 當過期。
        · 其他(常設 store 等)：沿用起始日 >90 天的寬鬆規則，完全無日期則保留。
    未來日期(age<0)一律不算過期。"""
    end = ev.get("endDate")
    if end:
        return end < TODAY
    t = ev.get("type", "")
    sd = ev.get("startDate")
    age = _days_ago_iso(sd) if sd else None
    if t in ACTIVITY_TYPES:
        return True if age is None else age > 30
    if t in SELLING_TYPES:
        if age is None:
            age = _approximate_start_age_days(ev)
        return True if age is None else age > 60
    # store / 其他：常設性質，保守
    return age is not None and age > 90

def dedup_events(events: list[dict]) -> tuple[list[dict], int]:
    """合併同一活動的重複條目。回傳（清理後清單, 移除數量）"""
    kept: list[dict] = []
    title_keys: dict[str, int] = {}     # (brand, norm_title) -> kept index
    url_keys: dict[str, int] = {}       # 真實來源 URL -> kept index
    theme_keys: dict[str, int] = {}     # (brand, 日文主題詞) -> kept index
    chain_campaign_keys: dict[str, int] = {}  # (brand, chain, concept, startDate)
    special_activity_keys: dict[str, int] = {}  # known cross-source duplicate concepts
    removed = 0

    def completeness(e: dict) -> int:
        score = sum(bool(e.get(f)) for f in ("startDate", "endDate", "city", "locationName"))
        if e.get("sourceType") == "official_site":  # 手動精選優先保留
            score += 10
        return score

    def direct_url(e: dict) -> str | None:
        # 只有真實文章 URL 才拿來比對；搜尋連結是通用的，不算重複
        return _real_source_url(e) or None

    for ev in events:
        b = ev.get("brand", "")
        tkey = b + "|" + _norm(ev.get("title", ""))
        loc = ev.get("locationName", "")
        lkey = (b + "|" + _norm(loc)) if (
            loc and len(_norm(loc)) >= 3 and not is_generic_dedup_location(loc)
        ) else None
        ukey = direct_url(ev)
        city, sd = ev.get("city", ""), ev.get("startDate", "")
        dkey = (b + "|" + city + "|" + sd) if (
            city and sd and ev.get("type", "") in ACTIVITY_TYPES
        ) else None  # 活動型同品牌同城同開始日；商品同日可能不同系列，不套用
        ckey = chain_campaign_key(ev)
        skey = special_activity_key(ev)
        # 商品型同一品牌常在同日/同頁推出多個系列；不要只靠主題詞合併。
        thkeys = [] if ev.get("type", "") in SELLING_TYPES else [
            b + "|" + t for t in theme_tokens(ev.get("title"), ev.get("summaryZh"))
        ]

        hit = None
        special_match = False
        if ukey and ukey in url_keys:        # 相同真實來源 = 同一活動
            hit = url_keys[ukey]
        elif tkey in title_keys:
            hit = title_keys[tkey]
        elif ckey and ckey in chain_campaign_keys:
            hit = chain_campaign_keys[ckey]
        elif skey and skey in special_activity_keys:
            hit = special_activity_keys[skey]
        elif any(tk in theme_keys for tk in thkeys):  # 同品牌+相同日文主題詞 = 同一活動
            hit = theme_keys[next(tk for tk in thkeys if tk in theme_keys)]

        # 同品牌、同城市、同日起跑不代表同一活動。兩筆都有明確且不同的場館時，
        # 除非命中特殊跨來源活動鍵，否則不可合併。
        if hit is not None:
            kept_event = kept[hit]
            current_loc = ev.get("locationName", "")
            kept_loc = kept_event.get("locationName", "")
            location_match = location_compatibility(
                current_loc, kept_loc, ev.get("title", ""), kept_event.get("title", ""))
            special_match = bool(
                (ckey and ckey == chain_campaign_key(kept_event))
                or (skey and skey == special_activity_key(kept_event))
            )
            concrete_location_conflict = location_match is False
            if concrete_location_conflict and not special_match:
                hit = None

        # 城市鐵則：兩筆城市都有值且不同 = 不同活動，即使同來源頁也不合併。
        # （彙整/排程清單頁會列多個不同城市的場次共用同一 URL，如各地出張所）
        if (
            hit is not None
            and city
            and kept[hit].get("city")
            and city != kept[hit].get("city")
            and not special_match
        ):
            hit = None

        # 日期鐵則：兩筆都有開始日且差距 >14 天 = 不同檔期，不合併（同場館的春檔/秋檔
        # 巡迴標題常完全相同，僅靠日期區分）。同一真實來源 URL 視為同篇報導，為例外不套用。
        hit_by_url = ukey is not None and url_keys.get(ukey) == hit
        if (
            hit is not None
            and not hit_by_url
            and not special_match
            and sd
            and kept[hit].get("startDate")
        ):
            gap = _date_gap_days(sd, kept[hit]["startDate"])
            if gap is not None and gap > 14:
                hit = None

        if hit is not None:
            # 視為重複：保留資料較完整的那筆
            removed += 1
            if completeness(ev) > completeness(kept[hit]):
                # 用新的取代，但補上舊的非空欄位
                for f in ("startDate", "endDate", "city", "locationName"):
                    if f == "city" and is_chainwide_location(ev.get("locationName", "")):
                        continue
                    if not ev.get(f) and kept[hit].get(f):
                        ev[f] = kept[hit][f]
                kept[hit] = ev
            else:
                for f in ("startDate", "endDate", "city", "locationName"):
                    if not kept[hit].get(f) and ev.get(f):
                        kept[hit][f] = ev[f]
            continue

        idx = len(kept)
        kept.append(ev)
        title_keys[tkey] = idx
        if ukey:
            url_keys[ukey] = idx
        if ckey:
            chain_campaign_keys.setdefault(ckey, idx)
        if skey:
            special_activity_keys.setdefault(skey, idx)
        for tk in thkeys:
            theme_keys.setdefault(tk, idx)

    # 收尾：模糊比對（同品牌，且「同知名場館」或「同城市」時，標題夠相似就合併）
    def tsim(a: str, b: str) -> float:
        return SequenceMatcher(None, _norm(a), _norm(b)).ratio()

    result: list[dict] = []
    for ev in kept:
        merged = False
        for k in result:
            if k.get("brand") != ev.get("brand"):
                continue
            # 兩筆城市都有值且不同 = 不同活動，絕不合併。
            # （巡迴各地的快閃/出張所標題幾乎相同，如「Pokemon Center 出張所 in AEON MALL ○○」，
            #   只能靠城市區分；放任 sim≥0.72 會把羽生/今治/神戸北併成一筆＝過度合併）
            if k.get("city") and ev.get("city") and k.get("city") != ev.get("city"):
                continue
            sim = tsim(k.get("title", ""), ev.get("title", ""))
            ln_e, ln_k = ev.get("locationName", ""), k.get("locationName", "")
            location_match = location_compatibility(
                ln_e, ln_k, ev.get("title", ""), k.get("title", ""))
            same_venue = location_match is True
            # Distinct concrete branches are a hard boundary even when their
            # names and event titles are nearly identical.
            if location_match is False:
                continue
            if (
                (ev.get("type") in SELLING_TYPES or k.get("type") in SELLING_TYPES)
                and (is_generic_dedup_location(ln_e) or is_generic_dedup_location(ln_k))
            ):
                continue
            same_city = ev.get("city") and ev.get("city") == k.get("city")
            # 日期區間一致性：兩筆都有開始日時，差距 >14 天 = 不同檔期，絕不合併
            # （即使標題完全相同，如同一場館的春檔 vs 秋檔巡迴）。差距 ≤3 天 = 區間一致。
            sa, sb = ev.get("startDate"), k.get("startDate")
            date_conflict = date_aligned = False
            if sa and sb:
                gap = _date_gap_days(sa, sb)
                if gap is not None:
                    date_conflict, date_aligned = gap > 14, gap <= 3
            if date_conflict:
                continue
            fuzzy_allowed = (
                ev.get("type", "") in ACTIVITY_TYPES
                and k.get("type", "") in ACTIVITY_TYPES
            )
            ea, eb = ev.get("endDate"), k.get("endDate")
            range_aligned = date_aligned and (not ea or not eb or ea == eb)
            # 同品牌+同一已知場館，且其中一筆完全沒日期 → 幾乎一定是同活動的較不完整版本
            # （兩個不同檔期通常各自都有日期，故「一邊全無日期」可避免誤併不同檔期）
            one_dateless = not ev.get("startDate") or not k.get("startDate")
            if fuzzy_allowed and (
               (same_venue and sim >= 0.5) or (same_venue and one_dateless and sim >= 0.5)
               or (same_city and location_match is not False and date_aligned and sim >= 0.5)
               or (location_match is None and range_aligned
                   and _norm(ev.get("title", "")) == _norm(k.get("title", "")))):
                # 合併到較完整者，補空欄位
                base = k if completeness(k) >= completeness(ev) else ev
                other = ev if base is k else k
                for f in ("startDate", "endDate", "city", "locationName"):
                    if not base.get(f) and other.get(f):
                        base[f] = other[f]
                if base is ev:
                    result[result.index(k)] = ev
                removed += 1
                merged = True
                break
        if not merged:
            result.append(ev)

    return result, removed

def structured_scope_rejected(event: dict) -> bool:
    url = event.get("sourceUrl", "")
    source_title = event.get("sourceTitle", "")
    if "kiddyland.co.jp/event/miffy" in url:
        return _kiddy_is_out_of_scope_product(source_title)
    if "pokemon.co.jp/goods/" in url and event.get("type") in SELLING_TYPES:
        return is_noise(source_title) or "クッキー" in source_title
    return False


def clean_events(events: list[dict]) -> tuple[list[dict], int, int, int]:
    """Remove blocked sources, expired records, and duplicates."""
    expanded = list(events)
    dining_url = "https://prtimes.jp/main/html/rd/p/000000334.000086964.html"
    if any(e.get("sourceUrl") == dining_url for e in events) and not any(
        e.get("sourceUrl") == dining_url and e.get("city") == "Osaka" for e in events
    ):
        osaka = dict(next(e for e in events if e.get("sourceUrl") == dining_url))
        osaka.update(id="mi-hokahoka-osaka-2026", city="Osaka")
        expanded.append(osaka)
    normalized = [normalize_source_event(e) for e in expanded]
    accepted = [
        e for e in normalized
        if not is_rejected_url(e.get("sourceUrl", ""))
        and not is_rejected_title(e.get("sourceTitle", ""))
        and not structured_scope_rejected(e)
        and not is_general_retail_new_product(e)
        and not (
            e.get("sourceType") != "official_site"
            and is_roundup_title(e.get("sourceTitle", ""))
        )
    ]
    rejected_removed = len(normalized) - len(accepted)
    fresh = [e for e in accepted if not _is_past(e)]
    past_removed = len(accepted) - len(fresh)
    deduped, dup_removed = dedup_events(fresh)
    return deduped, past_removed, dup_removed, rejected_removed

def _completeness(e: dict) -> int:
    score = sum(bool(e.get(f)) for f in ("startDate", "endDate", "city", "locationName"))
    if "google.com/search" not in e.get("sourceUrl", ""):
        score += 2  # 有真實來源連結者優先保留
    return score

def _ai_dedup_locations_compatible(group: list[dict]) -> bool:
    """AI dedup is allowed only when concrete locations look compatible."""
    for i, left in enumerate(group):
        for right in group[i + 1:]:
            left_loc, right_loc = left.get("locationName", ""), right.get("locationName", "")
            if not left_loc or not right_loc:
                continue
            left_chain = chain_campaign_key(left)
            right_chain = chain_campaign_key(right)
            if left_chain and left_chain == right_chain:
                continue
            if _norm(left_loc) == _norm(right_loc):
                continue
            left_canon = canon_venue(left_loc, left.get("title", ""))
            right_canon = canon_venue(right_loc, right.get("title", ""))
            if left_canon and left_canon == right_canon:
                continue
            if SequenceMatcher(None, _norm(left_loc), _norm(right_loc)).ratio() >= 0.55:
                continue
            return False
    return True


def _ai_dedup_identity_supported(group: list[dict]) -> bool:
    """Require deterministic evidence before AI may delete an event."""
    for i, left in enumerate(group):
        for right in group[i + 1:]:
            if is_same_event_for_update_diff(left, right) or is_same_event_for_update_diff(right, left):
                continue
            return False
    return True

AI_DEDUP_PROMPT = """以下是已蒐集的角色周邊活動清單，每筆有編號。
請找出指向「同一個真實活動」的重複編號群組（不同媒體報導同一檔活動）。

判定為同一活動（必須同時成立）：
- 同一品牌
- 同一城市或同一場館
- 同一檔活動：同一個快閃店/特展/咖啡廳/週年慶典本身

⚠️ 下列情況屬於「不同活動」，絕對不要合併：
- 不同主題/不同聯名（例如「30週年慶典」 vs 「6月新品·初音未來聯名」是兩回事）
- 例行月度新品 vs 特別活動
- 不同檔期（開始日相差很多）、不同分店、不同城市
- 巡迴活動的不同城市場次

寧可漏合併，也不要把不同活動硬湊在一起。

清單：
{rows}

只回傳 JSON：{{"duplicates": [[編號, 編號, ...], ...]}}
每個子陣列是一組互為重複的編號；沒有任何重複就回 {{"duplicates": []}}。"""

def ai_dedup(events: list[dict], rotator: "KeyRotator") -> tuple[list[dict], int]:
    """用一次 AI 呼叫，把啟發式漏掉的「改寫標題但同一活動」群組合併。
    安全防呆：只合併同品牌、且城市相容（相同或一方留空）者。回傳（清理後, 合併數）。"""
    if len(events) < 2:
        return events, 0
    rows = "\n".join(
        f"[{i}] {e.get('brand','')} | {e.get('city') or '城市未定'} | "
        f"{(e.get('startDate') or 'NA')}~{(e.get('endDate') or 'NA')} | "
        f"{e.get('title','')} / {(e.get('sourceTitle') or '')[:40]}"
        for i, e in enumerate(events))
    try:
        raw = rotator.call(AI_DEDUP_PROMPT.format(rows=rows))
    except RateLimitError:
        print("    ⚠️  AI 去重略過（配額用盡）")
        return events, 0
    except Exception as exc:
        print(f"    ⚠️  AI 去重略過（呼叫失敗）：{exc}")
        return events, 0
    m = re.search(r"\{.*\}", raw, re.DOTALL)
    if not m:
        return events, 0
    try:
        groups = json.loads(m.group()).get("duplicates", [])
    except Exception:
        return events, 0

    removed_idx: set[int] = set()
    n = len(events)
    for group in groups:
        ids = [i for i in group if isinstance(i, int) and 0 <= i < n and i not in removed_idx]
        if len(ids) < 2:
            continue
        # 安全防呆：同品牌 + 城市相容（相同或一方空）才採信 AI 的判定
        brands = {events[i].get("brand") for i in ids}
        if len(brands) != 1:
            continue
        cities = {events[i].get("city") for i in ids if events[i].get("city")}
        if len(cities) > 1:
            continue
        if not _ai_dedup_locations_compatible([events[i] for i in ids]):
            print(f"    ⚠️  AI 提議合併但場館/店系不同，保留不合併：{[events[i].get('title') for i in ids]}")
            continue
        if not _ai_dedup_identity_supported([events[i] for i in ids]):
            print(f"    ⚠️  AI 提議合併但缺少可驗證的活動同一性，保留不合併：{[events[i].get('title') for i in ids]}")
            continue
        # 日期防呆：同一活動不可能開始日相差太遠（>21天視為不同檔期，整組不合併）
        starts = []
        for i in ids:
            sd = events[i].get("startDate")
            dt = _days_ago_iso(sd) if sd else None
            if dt is not None:
                starts.append(dt)
        if starts and (max(starts) - min(starts)) > 21:
            print(f"    ⚠️  AI 提議合併但開始日相差過大，保留不合併：{[events[i].get('title') for i in ids]}")
            continue
        keep = max(ids, key=lambda i: _completeness(events[i]))
        for i in ids:
            if i == keep:
                continue
            for f in ("startDate", "endDate", "city", "locationName"):
                if not events[keep].get(f) and events[i].get(f):
                    events[keep][f] = events[i][f]
            # 保留較好的真實來源連結
            if ("google.com/search" in events[keep].get("sourceUrl", "")
                    and "google.com/search" not in events[i].get("sourceUrl", "")):
                events[keep]["sourceUrl"] = events[i]["sourceUrl"]
            removed_idx.add(i)
    if not removed_idx:
        return events, 0
    return [e for i, e in enumerate(events) if i not in removed_idx], len(removed_idx)

# ── 萃取單筆 ───────────────────────────────────────────────────────────────────

def extract_event(rotator: "KeyRotator", brand: str, item: dict) -> dict | None:
    prompt = EXTRACT_PROMPT.format(
        brand=brand,
        brand_label=BRAND_LABELS[brand],
        title=item["title"],
        description=item["description"],
        source=item["source"],
        pub_date=item["pubDate"],
    )
    try:
        raw = rotator.call(prompt)
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        if not m:
            print("    ⚠️  AI 回應沒有可解析 JSON，保留隔天重試")
            return {"_skipNoProcess": True}
        try:
            data = json.loads(m.group())
        except json.JSONDecodeError as exc:
            print(f"    ⚠️  AI JSON 格式錯誤，保留隔天重試：{exc}")
            return {"_skipNoProcess": True}
        if not data.get("relevant"):
            return None
        data.pop("relevant", None)
        data["brand"] = brand  # 強制用程式的小寫品牌，別信 AI 大小寫
        normalize_display_terms(data)
        display_snapshot = display_identity_snapshot(data)
        # 用地點關鍵字修正城市（AI 常把非目標城市硬塞成目標城市）
        fixed = correct_city(data.get("locationName"), item["title"], data.get("title"))
        if fixed:
            data["city"] = fixed
            # Filling an omitted city from the same venue is benign. A conflicting
            # non-empty AI city remains in the snapshot and invalidates its copy.
            if not display_snapshot["identity"].get("city"):
                display_snapshot["identity"]["city"] = fixed
        data["id"]          = brand[:2] + "-" + uuid.uuid4().hex[:6]
        data["sourceTitle"] = item["title"]  # 原始日文標題（備用）
        data["sourceType"]  = "media"
        data["createdAt"]   = TODAY
        data.setdefault("tags", [])
        # 來源連結：優先解出真實文章 URL，並做兩道驗證才採用——
        #   1) 連得過去（非 403/404…）  2) 頁面內容真的提到該品牌（關聯性）
        # 任一不過，不入庫；讓隔天可重試，而不是存成 Google 搜尋 placeholder。
        gl = item["link"]
        # 官方來源（official_sources.py）的 link 已是真實 URL；只有 Google News 才需解碼
        real = decode_google_news_url(gl) if "news.google.com" in gl else (gl or None)
        source_html = ""
        if real and is_rejected_url(real):       # 黑名單來源：已確認的壞資料，整筆丟棄
            print(f"    ⛔ 來源在黑名單（壞資料），丟棄：{real}")
            return None
        if real:
            ok, code, html = check_url(real, return_text=True)
            if ok:
                source_html = html
            if ok and stale_by_year(html):       # 頁面年份過舊＝舊文復活，整筆丟棄
                print(f"    ⛔ 來源頁年份過舊（舊活動復活），丟棄：{real}")
                return None
            if not ok:
                print(f"    ⚠️  來源連不過（HTTP {code}），改用搜尋連結：{real}")
                real = None
            elif not page_mentions(html, BRAND_KEYWORDS.get(brand, [])):
                print(f"    ⚠️  來源頁未提到 {brand}（關聯性不足），改用搜尋連結：{real}")
                real = None
            else:
                if is_variety_store_launch(item["title"], html):
                    print("    ⛔ 生活雜貨通路一般上架，沒有快閃活動，不收")
                    return None
                # 來源是該品牌頁，再驗證「活動主題」真的出現在來源——
                # 否則是 AI 把無關報導（如休業公告）誤萃取成活動，整筆丟棄。
                toks = theme_tokens(data.get("title"), data.get("summaryZh"))
                if toks and not any(t in html for t in toks):
                    print(f"    ⚠️  來源未提到活動主題 {toks}，疑似誤萃取，整筆丟棄：{real}")
                    return None
                # 補抓日期：只從「可信網域」（官方/新聞稿/場館頁）的內文補，避免一般新聞
                # 內文夾雜公告日、巡迴各城市日期 → 抓錯。寧可日期未定，也不放錯的日期。
                # 官方/新聞稿頁面常很長（PR TIMES ~75K），活動期間在內文深處 → 放大掃描範圍；
                # 這類單一活動頁的第一個日期區間即為活動期間，誤判風險低。
                if is_trusted_date_source(real):
                    apply_extracted_dates(data, html, _pub_year(item["pubDate"]),
                                          is_html=True, scan_chars=90000)
                else:
                    apply_labeled_extracted_dates(data, html, _pub_year(item["pubDate"]),
                                                  is_html=True, scan_chars=90000)
                clear_unsubstantiated_store_dates(data, html)
        data = normalize_source_event(
            data,
            source_url=real or "",
            page_text=source_html,
            ref_year=_pub_year(item["pubDate"]),
        )
        normalize_display_terms(data)
        invalidate_changed_display_identity(data, display_snapshot)
        if is_online_only_merchandise(
            data,
            source_title=item.get("title", ""),
            page_text=source_html,
        ):
            print("    ⛔ 純網路商品預購且無實體店/會場，不收")
            return None
        if is_venue_less_generic_new_product(
            data,
            source_title=item.get("title", ""),
            source=item.get("source", ""),
            source_url=real or "",
            page_text=source_html,
        ):
            print("    ⛔ 泛商品新聞且無實體店/會場訊號，丟棄")
            return None
        if is_apparel_new_product(
            data,
            source_title=item.get("title", ""),
            page_text=source_html,
        ):
            print("    ⛔ 服裝/衣服類新品，不收")
            return None
        if is_out_of_scope_product(
            data,
            source_title=item.get("title", ""),
            page_text=source_html,
        ):
            print("    ⛔ 美妝/珠寶飾品類一般新品，不收")
            return None
        if is_experience_only_event(data, source_title=item.get("title", "")):
            print("    ⛔ 遊行/燈光秀等純體驗情報，不收")
            return None
        if is_unstable_source_url(real or ""):
            print("    ⛔ 找不到穩定來源 URL，不入庫（保留隔天重試）")
            return {"_skipNoProcess": True}
        data.pop("_sourceScopedProduct", None)
        data["sourceUrl"]   = real
        apply_event_display(data, approve_current=True)
        display_errors = event_display_errors(data)
        if display_errors:
            print("    ⚠️  繁中顯示欄位不完整，保留隔天重試：" + "；".join(display_errors))
            return {"_skipNoProcess": True, "_translationPending": data}
        return data
    except RateLimitError:
        raise  # 讓主程式接住、乾淨收工
    except Exception as e:
        print(f"    ⚠️  萃取失敗：{e}")
        return {"_skipNoProcess": True}

# ── 主程式 ────────────────────────────────────────────────────────────────────

def run(brands: list[str], official_only: bool = False):
    global _REJECTED
    unsupported = set(brands).difference(ACTIVE_BRANDS)
    if unsupported:
        raise ValueError(f"Inactive scraper brands: {', '.join(sorted(unsupported))}")
    _REJECTED = load_rejected()
    backend = None if official_only else detect_ai_backend(load_env())
    metrics = new_run_metrics(brands, official_only, backend)
    rotator = None
    if backend:
        kind, keys = backend
        rotator = KeyRotator(kind, keys)
        name = "Claude (Anthropic)" if kind == "anthropic" else "Gemini (Google)"
        print(f"🤖  AI 後端：{name}　·　{len(keys)} 把 key{'（自動輪替）' if len(keys) > 1 else ''}")
    else:
        reason = "指定 --official-only" if official_only else "找不到 API Key"
        print(f"ℹ️  {reason}；仍會更新結構化官方來源，媒體新聞留待有 Key 時處理。")

    events = [event for event in load_events() if event.get("brand") in ACTIVE_BRANDS]
    previous_events, baseline_date = load_published_baseline(events)
    previous_events = [event for event in previous_events if event.get("brand") in ACTIVE_BRANDS]

    # ── 結構化官方來源（零 Gemini）：直接解析官方排程頁產生成品情報，每次跑都用官方最新版
    #    覆蓋同來源 URL 的舊資料；過期的由後面的 clean_events 自動移除。 ──────────────
    if "pokemon" in brands:
        try:
            cafe_raw = fetch_pokemon_cafe_events(correct_city=correct_city)
            cafe, pending_ids, pending_urls = translated_events_only(
                cafe_raw, events, "Pokémon Cafe 官方來源", metrics
            )
            events = replace_in_place(
                events,
                cafe,
                lambda e: (
                    e.get("brand") == "pokemon"
                    and "pokemon-cafe.jp/ja/cafe/news/" in e.get("sourceUrl", "")
                    and e.get("id") not in pending_ids
                    and e.get("sourceUrl") not in pending_urls
                ),
            )
            print(f"🏛️  Pokémon Cafe 官方公告（結構化，免 AI）→ {len(cafe)} 筆現行")
            save_events(events)
        except Exception as e:
            metrics["structuredSourceFailures"].append("pokemon-cafe")
            print(f"    ⚠️  Pokémon Cafe 官方公告來源失敗（略過）：{e}")
        try:
            store_events_raw = fetch_pokemon_store_events(correct_city=correct_city)
            store_events, _, _ = translated_events_only(
                store_events_raw, events, "Pokémon Center 店頭活動", metrics
            )
            if store_events:
                urls = {e["sourceUrl"] for e in store_events}
                events = replace_in_place(
                    events,
                    store_events,
                    lambda e: e.get("sourceUrl") in urls,
                )
                print(f"🏛️  Pokémon Center 官方店頭活動（結構化，免 AI）→ {len(store_events)} 筆現行")
                save_events(events)
        except Exception as e:
            metrics["structuredSourceFailures"].append("pokemon-store-events")
            print(f"    ⚠️  Pokémon Center 官方店頭活動來源失敗（略過）：{e}")
        try:
            poke_raw = fetch_pokemon_popups(correct_city=correct_city)
            poke, pending_ids, pending_urls = translated_events_only(
                poke_raw, events, "Pokémon Center 期間限定店", metrics
            )
            events = replace_pokemon_popups(events, poke, pending_ids, pending_urls)
            print(f"🏛️  寶可夢期間限定店排程（結構化，免 AI）→ {len(poke)} 筆現行")
            save_events(events)
        except Exception as e:
            metrics["structuredSourceFailures"].append("pokemon-popups")
            print(f"    ⚠️  寶可夢結構化來源失敗（略過）：{e}")
        try:
            poke_jp_raw = fetch_pokemon_jp_goods()
            poke_jp, _, _ = translated_events_only(
                poke_jp_raw, events, "日本 Pokémon Center 官方商品", metrics
            )
            if poke_jp:
                urls = {e["sourceUrl"] for e in poke_jp}
                events = replace_in_place(
                    events,
                    poke_jp,
                    lambda e: e.get("sourceUrl") in urls,
                )
                print(f"🏛️  日本 Pokémon Center 官方商品（結構化，免 AI）→ {len(poke_jp)} 筆現行")
                save_events(events)
        except Exception as e:
            metrics["structuredSourceFailures"].append("pokemon-jp-goods")
            print(f"    ⚠️  日本 Pokémon 官方商品來源失敗（略過）：{e}")
        try:
            poke_tw_raw = fetch_pokemon_tw_goods(correct_city=correct_city)
            poke_tw, pending_ids, pending_urls = translated_events_only(
                poke_tw_raw, events, "台灣 Pokémon Center 官方商品", metrics
            )
            events = replace_in_place(
                events,
                poke_tw,
                lambda e: (
                    e.get("brand") == "pokemon"
                    and "tw.portal-pokemon.com/goods/" in e.get("sourceUrl", "")
                    and e.get("id") not in pending_ids
                    and e.get("sourceUrl") not in pending_urls
                ),
            )
            print(f"🏛️  台灣寶可夢官方商品（結構化，免 AI）→ {len(poke_tw)} 筆現行")
            save_events(events)
        except Exception as e:
            metrics["structuredSourceFailures"].append("pokemon-tw-goods")
            print(f"    ⚠️  台灣寶可夢官方商品來源失敗（略過）：{e}")
    if "miffy" in brands:
        try:
            mf_raw = fetch_miffy_events(extract_dates, correct_city)
            mf, _, _ = translated_events_only(
                mf_raw, events, "Miffy 官方活動", metrics
            )
            if mf:
                surls = {e["sourceUrl"] for e in mf}
                events = replace_in_place(
                    events,
                    mf,
                    lambda e: e.get("sourceUrl") in surls,
                )
                print(f"🏛️  Miffy 官方活動（dickbruna，結構化，免 AI）→ {len(mf)} 筆現行")
                save_events(events)
        except Exception as e:
            metrics["structuredSourceFailures"].append("miffy")
            print(f"    ⚠️  Miffy 結構化來源失敗（略過）：{e}")

    if not rotator:
        events, past_removed, dup_removed, rejected_removed = clean_events(events)
        save_events(events)
        update_diff = save_update_diff(previous_events, events, baseline_date)
        metrics["finalEventCount"] = len(events)
        metrics["todayNewCount"] = update_diff["newEventCount"]
        metrics["removedCount"] = past_removed + dup_removed + rejected_removed
        save_run_metrics(metrics)
        write_pending(TODAY, [])
        print("\n✨  官方來源更新完成（媒體 AI 萃取已略過）")
        print(f"    今日新增檢視：相對前次版本新增 {update_diff['newEventCount']} 筆")
        if past_removed or dup_removed or rejected_removed:
            print(f"    清理：移除過期 {past_removed} 筆、去重 {dup_removed} 筆、封鎖來源 {rejected_removed} 筆")
        print(f"    總計 {len(events)} 筆，寫入：{EVENTS_JSON}")
        return

    seen_ttls = {e.get("title", "") for e in events} | {e.get("sourceTitle", "") for e in events}
    seen_urls = {e.get("sourceUrl", "") for e in events}
    processed_cache = load_processed()  # 跑過的（採用或略過）原始標題，避免重複送 AI
    new_count = 0
    rate_limited = False
    visited_brands: set[str] = set()
    eligible_by_brand: dict[str, list[dict]] = {}
    attempted_articles: set[tuple[str, str]] = set()
    media_translation_pending: list[dict] = []

    for brand in brands:
        print(f"\n🔍  {BRAND_LABELS[brand]}")
        all_items: list[dict] = []

        # 官方優先：先抓 PR TIMES 等權威來源（網域可信、日期可靠），排在最前面處理
        official = fetch_official(brand)
        if official:
            print(f"    🏛️  官方來源 PR TIMES → {len(official)} 筆")
        all_items.extend(official)

        for query, is_tw in RSS_QUERIES[brand]:
            try:
                items = fetch_rss(query, is_tw)
            except RSSFetchError as exc:
                locale = "TW" if is_tw else "JP"
                metrics["rssSourceFailures"].append({"brand": brand, "locale": locale, "query": query, "reason": str(exc)})
                print(f"    ⚠️  {locale} RSS 未取得「{query}」：{exc}")
                continue
            print(f"    「{query[:38]}」→ {len(items)} 筆")
            all_items.extend(items)

        # 去重
        seen_run: set[str] = set()
        unique = []
        for it in all_items:
            if it["title"] not in seen_run:
                seen_run.add(it["title"])
                unique.append(it)

        brand_metrics = metrics["brands"][brand]
        brand_metrics["articlesFound"] = len(unique)
        kws = BRAND_KEYWORDS[brand]
        eligible = []
        for item in unique:
            tl = item["title"].lower()
            if not any(k.lower() in tl for k in kws):
                continue
            if item["title"] in seen_ttls:
                continue
            if item["title"] in processed_cache:  # 之前已送 AI 判斷過，不重複花配額
                continue
            if item.get("link") in seen_urls or is_rejected_url(item.get("link", "")):
                processed_cache.add(item["title"])
                continue
            if is_noise(item["title"]):  # 事前過濾雜訊，不浪費 API 額度
                continue
            if is_sports_noise(item["title"], item.get("description", "")):  # 體育/路跑非購物
                continue
            if is_roundup_title(item["title"]):  # 多活動彙整/懶人包：略過（活動由單一來源/官方帶入）
                continue
            if is_rejected_title(item["title"]):  # 標題在黑名單（已確認壞資料）
                continue
            if has_expired_historic_headline(item["title"]):
                continue
            age = pubdate_age_days(item["pubDate"])  # 過舊新聞跳過（多半已結束）
            if age is not None and age > MAX_NEWS_AGE_DAYS:
                continue
            eligible.append(item)

        eligible.sort(key=article_queue_sort_key)
        eligible_by_brand[brand] = eligible
        brand_metrics["eligibleArticles"] = len(eligible)

    processing_limits = allocate_processing_limits(eligible_by_brand)

    for brand in brands:
        if rate_limited:
            break
        visited_brands.add(brand)
        eligible = eligible_by_brand[brand]
        processing_limit = processing_limits[brand]
        brand_metrics = metrics["brands"][brand]
        print(f"\n🧠  {BRAND_LABELS[brand]}：{len(eligible)} 筆待判斷")
        if processing_limit > MAX_PER_BRAND:
            borrowed = processing_limit - MAX_PER_BRAND
            print(f"    ♻️  自動借用 {borrowed} 筆未用額度，本次可處理 {processing_limit} 筆")

        new_for_brand = 0
        processed = 0
        completed = 0
        for item in eligible:
            if processed >= processing_limit:
                print(f"    （已用完本次分配額度 {processing_limit} 筆，其餘保留到下次）")
                brand_metrics["capReached"] = True
                break

            # Queues are collected before extraction. Recheck shared state in case
            # another brand just handled the same article or source URL.
            if item["title"] in processed_cache or item.get("link") in seen_urls:
                completed += 1
                continue

            processed += 1
            attempted_articles.add((brand, item["title"]))
            print(f"    → {item['title'][:55]}", end=" … ")
            try:
                ev = extract_event(rotator, brand, item)
            except RateLimitError:
                print("⛔ 配額用盡")
                print("\n⚠️  所有 key 的當日免費配額都用完，停止本次抓取（已抓到的會保留）。")
                print("    明天會自動恢復，或再加一把新的 key。")
                rate_limited = True
                break
            time.sleep(4.5)  # 節流：免費版約 15 RPM，間隔 4.5s ≈ 13 RPM

            if ev is None:
                processed_cache.add(item["title"])
                completed += 1
                print("略過")
                continue
            if ev.get("_skipNoProcess"):
                if pending_event := ev.get("_translationPending"):
                    media_translation_pending.append(pending_event)
                brand_metrics["retryableFailures"] += 1
                metrics["extractionFailureCount"] += 1
                print("略過")
                continue
            if ev["sourceUrl"] in seen_urls:
                processed_cache.add(item["title"])
                completed += 1
                print("重複")
                continue

            events.append(ev)
            seen_ttls.add(item["title"])
            seen_urls.add(ev["sourceUrl"])
            if "google.com/search" not in ev.get("sourceUrl", ""):
                processed_cache.add(item["title"])
            new_count += 1
            new_for_brand += 1
            completed += 1
            save_events(events)  # 即時存檔：中途中斷也不會丟失
            print(f"✅ {ev['title']}")

        brand_metrics["processedArticles"] = processed
        brand_metrics["pendingArticles"] = max(0, len(eligible) - completed)
        brand_metrics["addedRecords"] = new_for_brand
        save_processed(processed_cache)
        if new_for_brand == 0 and not rate_limited:
            print("    本次無新情報")

    if rate_limited:
        for brand in brands:
            if brand not in visited_brands:
                metrics["brands"][brand]["skippedDueRateLimit"] = True
                metrics["brands"][brand]["pendingArticles"] = len(eligible_by_brand[brand])

    metrics["unattemptedArticles"] = [
        {"brand": brand, "title": item["title"], "url": item.get("link", ""),
         "publishedAt": item.get("pubDate", "")}
        for brand, eligible in eligible_by_brand.items()
        for item in eligible
        if (brand, item["title"]) not in attempted_articles
        and item["title"] not in processed_cache
        and item.get("link") not in seen_urls
    ]
    for article in metrics["unattemptedArticles"]:
        print("    unattempted_rss " + json.dumps(article, ensure_ascii=False))
    save_processed(processed_cache)
    # 收尾：移除過期 + 啟發式去重
    events, past_removed, dup_removed, rejected_removed = clean_events(events)
    # 再用一次 AI 群組去重，補抓改寫標題的同一活動（配額用盡則自動略過）
    ai_removed = 0
    if not rate_limited:
        events, ai_removed = ai_dedup(events, rotator)
    save_events(events)
    update_diff = save_update_diff(previous_events, events, baseline_date)
    metrics["keyRotationCount"] = rotator.rotation_count
    metrics["exhaustedKeyCount"] = len(rotator.exhausted)
    metrics["rateLimited"] = rate_limited or len(rotator.exhausted) == len(rotator.keys)
    metrics["newRecordCount"] = new_count
    metrics["finalEventCount"] = len(events)
    metrics["todayNewCount"] = update_diff["newEventCount"]
    metrics["removedCount"] = past_removed + dup_removed + ai_removed + rejected_removed
    save_run_metrics(metrics)
    write_pending(TODAY, media_translation_pending)

    status = "中途因配額停止" if rate_limited else "完成"
    print(f"\n✨  {status}！本次新增 {new_count} 筆")
    print(f"    今日新增檢視：相對前次版本新增 {update_diff['newEventCount']} 筆")
    if past_removed or dup_removed or ai_removed or rejected_removed:
        print(f"    清理：移除過期 {past_removed} 筆、封鎖來源 {rejected_removed} 筆、"
              f"去重 {dup_removed + ai_removed} 筆（其中 AI 去重 {ai_removed} 筆）")
    print(f"    總計 {len(events)} 筆，寫入：{EVENTS_JSON}")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--brand", choices=ACTIVE_BRANDS)
    parser.add_argument("--official-only", action="store_true",
                        help="Update structured official sources without using AI keys.")
    args = parser.parse_args()
    brands = [args.brand] if args.brand else DEFAULT_BRANDS
    print(f"角色情報雷達 scraper · {TODAY}")
    print(f"品牌：{', '.join(brands)}")
    run(brands, official_only=args.official_only)

if __name__ == "__main__":
    main()
