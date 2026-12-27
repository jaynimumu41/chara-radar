"""Traditional-Chinese display contract for public event data.

Internal ``title`` / ``locationName`` and source metadata stay untouched so
deduplication and official-source audits can use the original wording. Public
translations are bound to a fingerprint of that wording; changed source data
can never silently reuse stale copy.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EVENTS_JSON = ROOT / "data" / "events.json"
DISPLAY_FIELDS = ("titleZh", "locationNameZh", "summaryZh", "tags")

# Exclude the middle dot (・), which is also an established zh-TW address
# separator. The ranges below contain kana letters, not Japanese punctuation.
KANA_RE = re.compile(r"[\u3041-\u3096\u30a1-\u30fa\uff66-\uff9d]")
JAPANESE_DISPLAY_RE = re.compile(
    r"[駅浜広沢児関県区号階専売発実応楽焼気国内桜鉄豊静戸歳円処辺栄営条"
    r"会対予来価覧総様旧込舗体転観団数独軽続当点画図学徳帰黒歩毎済読]"
)
JAPANESE_TERM_RE = re.compile(
    r"出張所|整理券|店頭|売り場|売場|発売|開催|取扱い|おみやげ|本舗"
)
SIMPLIFIED_DISPLAY_RE = re.compile(
    r"[宝梦闪车楼层现贩卖这为与门东会国区号发开关体乐来产价优边纪动举办间绒"
    r"钥饮厅预约购赠实场点结网链馆广后个种线华万两页历时对从仅于并该况]"
)

_POCKET_TOUR_FIFTH_SUMMARY_ZH = (
    "現場販售白雪公主造型布偶、馬戲團主題壓克力立牌與野餐系列貼紙。"
    "部分日期須事前透過 LINE 申請入場號碼牌。"
)
_POCKET_TOUR_TAGS_ZH = ["吉伊卡哇", "吉伊卡哇袋著走", "快閃店", "限定周邊"]

# Verified source translations may be added here only under the exact
# source fingerprint printed by the scraper. Never key an override by ID alone.
STRUCTURED_DISPLAY_OVERRIDES: dict[str, dict] = {
    "200cf735e2de7e32a011": {
        "titleZh": "寶可夢抱抱絨毛玩偶｜六尾、火球鼠、燃燒蟲",
        "locationNameZh": "日本寶可夢中心門市",
        "summaryZh": (
            "六尾、火球鼠與燃燒蟲三款抱抱絨毛玩偶，每款含稅 5,500 日圓。"
            "日本門市 1 月 9 日開賣，橫濱衛星店是否販售尚未確定。"
        ),
        "tags": ["寶可夢", "門市新品", "絨毛玩偶"],
    },
    "54ab7ca929c14c71258e": {
        "titleZh": "迪克・布魯納毛巾藝術展｜愛媛今治",
        "locationNameZh": "今治毛巾美術館 5 樓付費展廳",
        "summaryZh": (
            "以毛巾織法重現米飛兔作者的繪本和插畫，展出大型米飛兔毛巾玩偶。"
            "現場販售展覽限定周邊，館內也預計同期舉辦米飛兔雜貨祭。"
        ),
        "tags": ["米飛兔", "今治", "展覽限定商品"],
    },
    "c75d2ead99361b3b42c0": {
        "titleZh": "miffy style 新年門市活動｜生肖羊米飛兔玩偶與購物贈禮",
        "locationNameZh": "日本 miffy style 各門市",
        "summaryZh": (
            "1 月 1 日起推出熟睡姿勢的生肖羊米飛兔小玩偶，售價 2,970 日圓。"
            "元旦或隔日休館的門市順延至開門日。實體門市另有購物贈禮，每筆限領一份，送完為止。"
        ),
        "tags": ["米飛兔", "miffy style", "生肖羊", "門市贈禮"],
    },
    "59deb3ffdd2af303bf61": {
        "titleZh": "皮卡丘甜點｜寶可夢 30 週年限定甜點與飲品",
        "locationNameZh": "Pikachu Sweets by Pokémon Cafe（東京池袋 Sunshine City Alpa 2 樓）",
        "summaryZh": (
            "推出皮卡丘草莓蛋糕三明治與伊布濃巧克力冰沙，兩款各 1,200 日圓（含稅）。"
            "蛋糕三明治搭配伊布冰沙或 Get Latte，可獲一張隨機紀念貼紙，送完為止。"
            "蛋糕三明治僅限店內享用，入店免預約。"
        ),
        "tags": ["寶可夢", "限定餐飲", "30 週年", "限量贈品"],
    },
    "147888f02e89b75611eb": {
        "titleZh": "寶可夢中心快閃店｜水戶內原 AEON Mall",
        "locationNameZh": "水戶內原 AEON Mall 2 樓 AEON Hall",
        "summaryZh": "快閃店販售寶可夢中心原創絨毛玩偶、文具與吊飾。人潮較多時可能發放當日入場號碼牌。",
        "tags": ["寶可夢中心", "快閃店", "茨城"],
    },
    "3ccdd29284bc129dfbca": {
        "titleZh": "寶可夢中心快閃店｜宮崎 AEON Mall",
        "locationNameZh": "宮崎 AEON Mall 2 樓 AEON Hall",
        "summaryZh": "快閃店販售寶可夢中心原創絨毛玩偶、文具與生活雜貨，入場依現場公告。",
        "tags": ["寶可夢中心", "快閃店", "宮崎"],
    },
    "65461792fcb1be012f86": {
        "titleZh": "寶可夢中心快閃店｜大和郡山 AEON Mall",
        "locationNameZh": "大和郡山 AEON Mall 2 樓 AEON Hall",
        "summaryZh": "快閃店販售寶可夢中心原創絨毛玩偶、文具與生活雜貨，入場依現場公告。",
        "tags": ["寶可夢中心", "快閃店", "奈良"],
    },
    "3866904c4bb2dd77d15e": {
        "titleZh": "寶可夢中心快閃店｜高崎 AEON Mall",
        "locationNameZh": "高崎 AEON Mall 專門店街 2 樓 AEON Hall",
        "summaryZh": (
            "快閃店販售寶可夢中心原創周邊。單筆含稅消費滿 5,000 日圓贈 30 週年貼紙收集冊，"
            "每人每日限一份，送完為止。人潮較多時可能發放當日入場號碼牌。"
        ),
        "tags": ["寶可夢中心", "快閃店", "30 週年", "群馬"],
    },
    "b5d040b1bf7559c5e62c": {
        "titleZh": "台北寶可夢中心 Pokémon Timeless Adventure 伽勒爾系列",
        "locationNameZh": "台北寶可夢中心（新光三越台北信義新天地 A11 館 3 樓）",
        "summaryZh": (
            "台北寶可夢中心自 12 月 12 日販售伽勒爾系列新品，包含文件夾、鑰匙圈、"
            "壓克力磚、貼紙與可拼接的道館徽章。"
        ),
        "tags": ["寶可夢", "伽勒爾", "30 週年", "門市新品"],
    },
    "c74bfdfc0523f33238fa": {
        "titleZh": "吉伊卡哇袋著走第五彈快閃店｜東京池袋",
        "locationNameZh": "西武池袋本店 1 樓特設會場（靠明治通）",
        "summaryZh": _POCKET_TOUR_FIFTH_SUMMARY_ZH,
        "tags": _POCKET_TOUR_TAGS_ZH,
    },
    "91ccce7a3171c71a7c1f": {
        "titleZh": "吉伊卡哇袋著走第五彈快閃店｜仙台",
        "locationNameZh": "仙台 PARCO 1 館 5 樓 PARCO FACTORY SENDAI",
        "summaryZh": _POCKET_TOUR_FIFTH_SUMMARY_ZH,
        "tags": _POCKET_TOUR_TAGS_ZH,
    },
    "d01733e8f2fc6f2ced57": {
        "titleZh": "吉伊卡哇袋著走第五彈快閃店｜大阪天王寺",
        "locationNameZh": "天王寺 MIO 本館 6 樓 MIO Lab",
        "summaryZh": _POCKET_TOUR_FIFTH_SUMMARY_ZH,
        "tags": _POCKET_TOUR_TAGS_ZH,
    },
    "3245b517e34a170e679f": {
        "titleZh": "吉伊卡哇袋著走第五彈快閃店｜名古屋",
        "locationNameZh": "名古屋 PARCO 西館 8 樓活動會場",
        "summaryZh": _POCKET_TOUR_FIFTH_SUMMARY_ZH,
        "tags": _POCKET_TOUR_TAGS_ZH,
    },
    "8eb524edb897e5765e60": {
        "titleZh": "吉伊卡哇袋著走第五彈快閃店｜福岡博多",
        "locationNameZh": "博多丸井百貨 7 樓活動會場",
        "summaryZh": _POCKET_TOUR_FIFTH_SUMMARY_ZH,
        "tags": _POCKET_TOUR_TAGS_ZH,
    },
    "82127cd163b8cafdfc16": {
        "titleZh": "東京池袋吉伊卡哇樂園｜滿額贈絨毛徽章",
        "locationNameZh": "東京池袋 Sunshine City Annex 1 樓園內商店",
        "summaryZh": (
            "在園內商店單筆消費含稅滿 10,000 日圓，隨機贈一枚手持小旗的角色絨毛徽章。"
            "分兩期各推出四款，每期送完為止。入園需事先購票。"
        ),
        "tags": ["吉伊卡哇", "東京池袋", "滿額贈", "絨毛徽章"],
    },
    "600eec0fbd3e5c89296f": {
        "titleZh": "寶可夢樹果農場系列｜皮卡丘玩偶與周邊",
        "locationNameZh": "日本寶可夢中心門市",
        "summaryZh": (
            "推出農場裝皮卡丘絨毛玩偶、可翻面變成樹果的貪心栗鼠和電飛鼠玩偶，"
            "以及可拆換外衣的結草兒吊飾。橫濱衛星店是否販售未定。"
        ),
        "tags": ["寶可夢", "樹果農場", "絨毛玩偶", "門市新品"],
    },
    "9d47d9cc7ba8c8b95653": {
        "titleZh": "寶可夢藥師窯陶瓷擺飾｜皮卡丘與毛辮羊、火紅不倒翁",
        "locationNameZh": "日本寶可夢中心門市",
        "summaryZh": (
            "藥師窯陶瓷擺飾有皮卡丘與毛辮羊、火紅不倒翁與伽勒爾火紅不倒翁兩款，"
            "均附金屏風，每款 3,080 日圓。橫濱衛星店是否販售未定。"
        ),
        "tags": ["寶可夢", "門市新品", "陶瓷擺飾", "新年"],
    },
    "9e1b15d286c061d07af1": {
        "titleZh": "吉伊卡哇壽司主題快閃店｜丸廣百貨川越店",
        "locationNameZh": "丸廣百貨川越店 5 樓活動會場",
        "summaryZh": "吉伊卡哇、小八和兔兔化身壽司造型。快閃店販售壽司主題布偶、吊飾等活動周邊。",
        "tags": ["吉伊卡哇", "壽司", "快閃店", "限定商品"],
    },
    "3eeb5d3d13f8e1063741": {
        "titleZh": "吉伊卡哇快閃店與壽司主題周邊｜京都高島屋",
        "locationNameZh": "京都高島屋 S.C. 百貨店 7 樓活動會場",
        "summaryZh": (
            "吉伊卡哇快閃店與壽司主題快閃店在同一會場舉辦，販售角色周邊及壽司造型布偶、吊飾。"
            "2027 年 1 月 1 日及 2 日休館。"
        ),
        "tags": ["吉伊卡哇", "壽司", "快閃店", "限定商品"],
    },
    "2c12888c1d7fb6998d59": {
        "titleZh": "米飛兔雜貨祭 10 週年｜大阪阿倍野 HARUKAS",
        "locationNameZh": "阿倍野 HARUKAS 近鐵本店 Wing 館 4 樓第 2 活動會場",
    },
    "463c061eeeb4e5621d0a": {
        "titleZh": "miffy style 原創 DREAM TOMICA 米飛兔紅色模型車",
        "locationNameZh": "miffy style 日本各門市",
        "summaryZh": (
            "miffy style 自 2026 年 11 月 7 日推出原創 DREAM TOMICA 米飛兔紅色模型車。"
            "每筆交易限購 1 輛，現貨依各門市為準。"
        ),
        "tags": ["米飛兔", "miffy style", "模型車", "日本門市新品"],
    },
    "acc139a4d88c73bdf737": {
        "titleZh": "miffy style 米飛兔聖誕限定周邊",
        "locationNameZh": "miffy style 日本各門市",
        "summaryZh": (
            "miffy style 自 2026 年 11 月 7 日推出聖誕米飛兔布偶、臉型吊飾等周邊，"
            "其中不鏽鋼隨行杯只在實體門市販售。現貨依各門市為準。"
        ),
        "tags": ["米飛兔", "miffy style", "聖誕節", "日本門市新品"],
    },
    # 2026-11-22 official Chiikawa p26 page. Fingerprint binds the translation
    # to the exact venue, schedule, type, country/city, source title, and flags.
    "fe1d55a0803d74d0f41e": {
        "titleZh": "吉伊卡哇快閃店 水戶 EXCEL 本館",
        "locationNameZh": "水戶 EXCEL 本館",
        "summaryZh": "吉伊卡哇快閃店於水戶 EXCEL 本館期間限定登場，販售限定周邊商品。",
        "tags": ["吉伊卡哇", "快閃店", "日本", "限定周邊"],
    },
    "1c3eec51ffe04c23edbd": {
        "titleZh": "吉伊卡哇快閃店 水戶 EXCEL 本館",
        "locationNameZh": "水戶 EXCEL 本館 3 樓特設會場",
        "summaryZh": "吉伊卡哇快閃店於水戶 EXCEL 本館期間限定登場，販售限定周邊商品。",
        "tags": ["吉伊卡哇", "快閃店", "日本", "限定周邊"],
    },
    # 2026-11-22 Kiddy Land official miffy style product pages.
    "d6b173ac7cd927949c67": {
        "titleZh": "miffy style 生肖羊系列限定商品",
        "locationNameZh": "miffy style 日本各門市",
        "summaryZh": (
            "miffy style 日本各門市自2026年12月5日起推出生肖羊系列限定商品；"
            "首日每款每筆交易最多購買2個，部分品項與店內贈品僅於實體店提供。"
        ),
        "tags": ["米飛兔", "miffy style", "生肖羊系列", "日本門市新品"],
    },
    "13bfb0aaa2439b24dc40": {
        "titleZh": "miffy style 京都四條河原町店限定巫女造型米飛兔小布偶",
        "locationNameZh": "miffy style 京都四條河原町店",
        "summaryZh": (
            "miffy style 京都四條河原町店自2026年12月5日起販售店舖限定的"
            "巫女造型米飛兔小布偶；每筆交易最多購買2個，解除限購日期未定。"
        ),
        "tags": ["米飛兔", "miffy style", "京都限定", "小布偶", "日本"],
    },
    # Dick Bruna's 2026 winter MIIA announcement lists three venue periods.
    "365074b579fabea1f4ed": {
        "titleZh": "米飛兔 × MIIA 快閃店｜名古屋",
        "locationNameZh": "JR 名古屋高島屋 8 樓",
        "summaryZh": (
            "米飛兔與 MIIA 在 JR 名古屋高島屋推出冬季聯名快閃店，販售快閃限定吊飾。"
            "12 月 9 日至 15 日單筆消費含稅滿 3,960 日圓贈立體磁鐵，送完為止。"
        ),
        "tags": ["米飛兔", "MIIA", "快閃店", "日本"],
    },
    "04c8f100c53260911131": {
        "titleZh": "米飛兔 × MIIA 快閃店｜橫濱",
        "locationNameZh": "橫濱 JOINUS 3 樓",
        "summaryZh": (
            "米飛兔與 MIIA 在橫濱 JOINUS 推出冬季聯名快閃店，販售快閃限定吊飾。"
            "單筆消費含稅滿 3,960 日圓贈立體磁鐵，送完為止。"
        ),
        "tags": ["米飛兔", "MIIA", "快閃店", "日本"],
    },
    "c5be8310929c281da8f9": {
        "titleZh": "米飛兔 × MIIA 快閃店｜原宿",
        "locationNameZh": "Laforet 原宿 4 樓",
        "summaryZh": (
            "米飛兔與 MIIA 在 Laforet 原宿推出冬季聯名快閃店，販售快閃限定吊飾。"
            "單筆消費含稅滿 3,960 日圓贈立體磁鐵，送完為止。"
            "12 月 4 日 18:00–21:00 僅限受邀顧客入場。"
        ),
        "tags": ["米飛兔", "MIIA", "快閃店", "日本"],
    },
}

# The official POP UP listing and its image-only detail pages report the same
# schedules. The listing includes the floor/address in the raw venue, while
# the detail-page fallback uses the shorter venue name from its heading.
_CHIIKAWA_DECEMBER_VENUES = (
    (("d32e0be317a18d49a7b1", "f238f080fedb74ee8d1a"),
     "大宮 SOGO", "大宮 SOGO 7 樓活動會場"),
    (("e89fd464315a9e75c150", "771e01c4df91e568a52e"),
     "近鐵百貨奈良店", "近鐵百貨奈良店 3 樓活動會場"),
    (("6c99379cd6a76ec0ca7c", "5323734ee9c16c3dd80c"),
     "新利府 AEON MALL", "新利府 AEON MALL 2 樓 Live Square"),
    (("5fc22c84a1919c880ea7", "fd561d6edd62925b95aa"),
     "高崎高島屋", "高崎高島屋 6 樓活動會場"),
    (("f02193b40955f667ef5c", "fa71ea73c0e8e66b0c2b"),
     "木更津 AEON MALL", "木更津 AEON MALL 1 樓南側中庭"),
    (("d79779c0fdd91396ef51", "96546d26bc78a1b06c87"),
     "佐野新都市 AEON MALL", "佐野新都市 AEON MALL 1 樓 GRAN SAC’S 店前"),
    (("5c48c1990a7ff7728581", "4b0a7ad124fe8ab34b23"),
     "下田 AEON MALL", "下田 AEON MALL 1 樓中央北入口前通道"),
    (("c41cde08cdcba5be57d9", "6709b69a1607969948c9"),
     "溝口 Marui Family", "溝口 Marui Family 4 樓溝之口露台"),
)
STRUCTURED_DISPLAY_OVERRIDES.update({
    fingerprint: {
        "titleZh": f"吉伊卡哇快閃店｜{shop}",
        "locationNameZh": venue,
        "summaryZh": f"吉伊卡哇快閃店於{shop}期間限定登場，販售限定周邊。",
        "tags": ["吉伊卡哇", "快閃店", "日本", "限定周邊"],
    }
    for fingerprints, shop, venue in _CHIIKAWA_DECEMBER_VENUES
    for fingerprint in fingerprints
})
STRUCTURED_DISPLAY_OVERRIDES.update({
    fingerprint: {
        "titleZh": "吉伊卡哇快閃店｜臺中驛鐵道文化園區",
        "locationNameZh": "臺中驛鐵道文化園區 A2（臺中市中區臺灣大道一段 1 號）",
        "summaryZh": (
            "吉伊卡哇期間限定快閃店在臺中驛鐵道文化園區 A2 販售角色周邊。"
            "人潮較多時可能採排隊或分時入場號碼牌，依官方現場公告。"
        ),
        "tags": ["吉伊卡哇", "快閃店", "台灣", "限定周邊"],
    }
    for fingerprint in ("0107e44c43f36b047201", "32a8b3e355518b00fa59")
})


def contains_japanese_display(text: str) -> bool:
    value = text or ""
    return bool(
        KANA_RE.search(value)
        or JAPANESE_DISPLAY_RE.search(value)
        or JAPANESE_TERM_RE.search(value)
    )


def contains_simplified_display(text: str) -> bool:
    return bool(SIMPLIFIED_DISPLAY_RE.search(text or ""))


def display_source_fingerprint(event: dict) -> str:
    payload = {
        field: event.get(field, "")
        for field in (
            "brand", "id", "type", "country", "city", "title",
            "locationName", "sourceTitle", "startDate", "endDate",
            "needReservation", "hasLimitedGoods",
        )
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:20]


def normalize_zh_display_text(text: str) -> str:
    """Normalize common floor notation for zh-TW readers."""
    value = text or ""
    value = re.sub(r"\bB(\d+)F\b", lambda match: f"地下{match.group(1)}樓", value)
    value = re.sub(r"\b(\d+)F\b", lambda match: f"{match.group(1)}樓", value)
    return value


def _display_values_complete(event: dict) -> bool:
    for field in ("titleZh", "locationNameZh", "summaryZh"):
        value = event.get(field)
        if (
            not isinstance(value, str)
            or not value.strip()
            or contains_japanese_display(value)
            or contains_simplified_display(value)
        ):
            return False
    tags = event.get("tags")
    return bool(
        isinstance(tags, list)
        and all(
            isinstance(tag, str)
            and tag.strip()
            and not contains_japanese_display(tag)
            and not contains_simplified_display(tag)
            for tag in tags
        )
    )


def apply_event_display(
    event: dict,
    *,
    allow_source_copy: bool = False,
    approve_current: bool = False,
) -> dict:
    """Normalize zh-TW copy and stamp it only through an explicit trust path.

    Normal saves must never bless existing copy after the source fingerprint
    changes.  A stamp is created only for an exact structured override, newly
    approved AI/manual copy, or copy whose existing stamp already matches.
    """
    fingerprint = display_source_fingerprint(event)
    override_applied = fingerprint in STRUCTURED_DISPLAY_OVERRIDES
    override = STRUCTURED_DISPLAY_OVERRIDES.get(fingerprint, {})
    for field, value in override.items():
        event[field] = value[:] if isinstance(value, list) else value

    if allow_source_copy:
        if not event.get("titleZh") and not contains_japanese_display(event.get("title", "")):
            event["titleZh"] = event.get("title", "")
        if not event.get("locationNameZh") and not contains_japanese_display(event.get("locationName", "")):
            event["locationNameZh"] = event.get("locationName", "")

    for field in ("titleZh", "locationNameZh", "summaryZh"):
        if isinstance(event.get(field), str):
            event[field] = normalize_zh_display_text(event[field])
    if isinstance(event.get("tags"), list):
        event["tags"] = [
            normalize_zh_display_text(tag) if isinstance(tag, str) else tag
            for tag in event["tags"]
        ]

    existing_stamp_matches = event.get("displaySourceHash") == fingerprint
    if _display_values_complete(event) and (
        override_applied or approve_current or existing_stamp_matches
    ):
        event["displaySourceHash"] = fingerprint
    else:
        event.pop("displaySourceHash", None)
    return event


def carry_event_display(previous: dict, current: dict) -> bool:
    """Carry verified copy only when the complete raw identity is unchanged."""
    fingerprint = display_source_fingerprint(current)
    if previous.get("displaySourceHash") != fingerprint:
        return False
    if event_display_errors(previous):
        return False
    for field in DISPLAY_FIELDS:
        value = previous.get(field)
        current[field] = value[:] if isinstance(value, list) else value
    current["displaySourceHash"] = fingerprint
    return True


def event_display_errors(event: dict) -> list[str]:
    event_id = event.get("id", "<missing-id>")
    errors: list[str] = []
    for field in ("titleZh", "locationNameZh", "summaryZh"):
        value = event.get(field)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{event_id}: blank public display field {field}")
        elif contains_japanese_display(value):
            errors.append(f"{event_id}: public display field {field} contains Japanese: {value}")
        elif contains_simplified_display(value):
            errors.append(f"{event_id}: public display field {field} contains simplified Chinese: {value}")
    tags = event.get("tags")
    if not isinstance(tags, list):
        errors.append(f"{event_id}: public display field tags must be an array")
    else:
        for tag in tags:
            if not isinstance(tag, str) or not tag.strip():
                errors.append(f"{event_id}: public display tags contains a blank/non-string value")
            elif contains_japanese_display(tag):
                errors.append(f"{event_id}: public display tag contains Japanese: {tag}")
            elif contains_simplified_display(tag):
                errors.append(f"{event_id}: public display tag contains simplified Chinese: {tag}")

    expected_hash = display_source_fingerprint(event)
    actual_hash = event.get("displaySourceHash", "")
    if actual_hash != expected_hash:
        errors.append(
            f"{event_id}: stale public translation fingerprint: "
            f"expected {expected_hash}, got {actual_hash or '<missing>'}"
        )
    return errors


def migrate_events(path: Path = EVENTS_JSON) -> int:
    """Stamp existing reviewed translations; does not invent missing copy."""
    events = json.loads(path.read_text(encoding="utf-8-sig"))
    for event in events:
        apply_event_display(event, allow_source_copy=True, approve_current=True)
    path.write_text(
        json.dumps(events, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return len(events)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write-events", action="store_true")
    args = parser.parse_args()
    if not args.write_events:
        parser.error("pass --write-events to stamp reviewed data/events.json")
    print(f"events_migrated={migrate_events()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
