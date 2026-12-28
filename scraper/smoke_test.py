"""角色情報雷達 — 離線煙霧測試（安全網）

不打網路、不花 AI 額度，純測 scrape.py 的決定性函式：
  - correct_city / canon_venue（城市與場館判定）
  - stale_by_year（舊文年份過濾）
  - extract_dates（日期區間擷取）
  - _is_past（過期判定）
  - dedup_events（去重三鐵則 + 目標案例：同城同館同檔期應併、不同城/不同會場不可併）

用法：
  cd scraper
  set PYTHONIOENCODING=utf-8   (Windows)
  python smoke_test.py

每次改去重/過濾規則前後都跑一次，確保不破壞已通過的行為。
回傳 exit code 0=全過，非 0=有失敗（方便 CI / 排程串接）。
"""
import json
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import scrape
import official_sources
import audit_chiikawa_stores
import audit_chiikawa_subpages
import audit_miffy_stores
import audit_official_coverage
import audit_pokemon_stores
import agent_verify_candidates
import agent_preflight
import audit_similar_events
import source_reputation
import verify_links
import data_lint
import display_zh
import write_health

_passed = 0
_failed = 0


def check(name: str, got, want):
    global _passed, _failed
    if got == want:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed += 1
        print(f"  FAIL  {name}\n          得到={got!r}\n          預期={want!r}")


def ev(**kw):
    """產生最小 event dict（補上 dedup 會用到的欄位預設值）。"""
    base = {"brand": "", "title": "", "type": "popup", "country": "JP",
            "city": "", "locationName": "", "startDate": "", "endDate": "",
            "summaryZh": "", "sourceUrl": "", "sourceType": "official_social"}
    base.update(kw)
    return base


check("台北午夜後不沿用UTC前一日",
      scrape.taipei_today(datetime(2026, 9, 13, 16, 1, tzinfo=timezone.utc)),
      "2026-09-14")


# ── correct_city ──────────────────────────────────────────────────────────────
print("\n[correct_city] 城市判定")
check("豪斯登堡→Nagasaki", scrape.correct_city("豪斯登堡"), "Nagasaki")
check("夢時代→Kaohsiung", scrape.correct_city("高雄夢時代"), "Kaohsiung")
check("羽生→Saitama", scrape.correct_city("イオンモール羽生"), "Saitama")
check("柏高島屋→Chiba", scrape.correct_city("柏高島屋 本館地下2階 催会場"), "Chiba")
check("ららぽーとTOKYO-BAY→Chiba",
      scrape.correct_city("三井ショッピングパーク ららぽーとTOKYO-BAY"), "Chiba")
check("ららぽーと磐田→Shizuoka", scrape.correct_city("ららぽーと磐田 1F 中央広場"), "Shizuoka")
check("カワトク→Iwate", scrape.correct_city("パルクアベニュー・カワトク"), "Iwate")
check("高崎髙島屋→Gunma", scrape.correct_city("高崎髙島屋 6階 催会場"), "Gunma")
check("むさし村山→Tokyo", scrape.correct_city("イオンモールむさし村山"), "Tokyo")
check("町田モディ→Tokyo", scrape.correct_city("町田モディ"), "Tokyo")
check("イオンモール水戸内原→Ibaraki",
      scrape.correct_city("イオンモール水戸内原"), "Ibaraki")
check("イオンモール津田沼→Chiba",
      scrape.correct_city("イオンモール津田沼"), "Chiba")
check("イオンモール太田→Gunma", scrape.correct_city("イオンモール太田"), "Gunma")
check("イオンモール高岡→Toyama", scrape.correct_city("イオンモール高岡"), "Toyama")
check("北千住マルイ→Tokyo", scrape.correct_city("北千住マルイ"), "Tokyo")
check("グランデュオ蒲田→Tokyo", scrape.correct_city("グランデュオ蒲田"), "Tokyo")
check("アティ郡山→Fukushima", scrape.correct_city("アティ郡山"), "Fukushima")
check("KAGOSHIMA BAY→Kagoshima", scrape.correct_city("イオンモール KAGOSHIMA BAY"), "Kagoshima")
check("イオンモール新発田→Niigata", scrape.correct_city("イオンモール新発田"), "Niigata")
check("イオンモール秋田→Akita", scrape.correct_city("イオンモール秋田"), "Akita")
check("0%NAHA→Okinawa", scrape.correct_city("0%NAHA"), "Okinawa")
check("南風原→Okinawa", scrape.correct_city("イオン南風原店"), "Okinawa")
check("ショッピングシティベル→Fukui", scrape.correct_city("ショッピングシティベル"), "Fukui")
check("KOBE PORT TOWER→Hyogo",
      scrape.correct_city("KOBE PORT TOWER×Dick Bruna TABLE in KOBE Waterfront"),
      "Hyogo")
check("鹿児島市立美術館→Kagoshima", scrape.correct_city("鹿児島市立美術館"), "Kagoshima")
check("無關鍵字→None", scrape.correct_city("某不知名地點"), None)
check("具體秋田場館優先於標題中的東京品牌名",
      scrape.correct_city("秋田駅ビル トピコ", "Chiikawa x 東京ばな奈 快閃店"),
      "Akita")

# ── canon_venue ───────────────────────────────────────────────────────────────
print("\n[canon_venue] 場館統一代號")
check("統一夢時代→kaohsiung-dreammall",
      scrape.canon_venue("統一夢時代", ""), "kaohsiung-dreammall")
check("ハウステンボス→huistenbosch",
      scrape.canon_venue("ハウステンボス", ""), "huistenbosch")
check("未知場館→None", scrape.canon_venue("某百貨", ""), None)

# ── stale_by_year ─────────────────────────────────────────────────────────────
print("\n[stale_by_year] 舊文年份過濾")
with mock.patch.object(scrape, "CURRENT_YEAR", 2026):
    check("2016年→stale", scrape.stale_by_year("活動於2016年4月19日舉行"), True)
    check("今年→不stale", scrape.stale_by_year("活動於2026年6月1日舉行"), False)
    check("無年份→不stale", scrape.stale_by_year("活動日期未定"), False)
with mock.patch.object(scrape, "TODAY", "2026-01-02"):
    check("RSS 舊展期可提前排除，跨年仍進行的活動及重開公告照常檢查", [
        scrape.has_expired_historic_headline(title) for title in (
            "「maruko meets miffy」フェア開催！2021年5月1日(土)～5月31日(月)",
            "ミッフィー展 2025年12月20日(土)～1月10日(土)",
            "2025年5月1日～5月31日のフェアが2026年2月1日に再開",
            "ミッフィー新商品 2025年限定デザイン",
        )
    ], [True, False, False, False])

saved_rejected = scrape._REJECTED
scrape._REJECTED = {
    "url_contains": ["topics.smt.docomo.ne.jp/amp/article/kisspress/region/kisspress-64774"],
    "title_contains": [],
}
check("黑名單URL正規化可攔截同文非AMP版本",
      scrape.is_rejected_url(
          "https://topics.smt.docomo.ne.jp/article/kisspress/region/kisspress-64774?x=1"),
      True)
scrape._REJECTED = saved_rejected

# ── is_roundup_title ──────────────────────────────────────────────────────────
print("\n[is_roundup_title] 彙整/懶人包過濾（不可誤殺單一活動攻略文）")
check("全台活動懶人包→彙整",
      scrape.is_roundup_title("「布丁狗30週年」全台活動時間＋地點懶人包！"), True)
check("活動總整理→彙整",
      scrape.is_roundup_title("布丁狗 30 週年慶祝活動總整理！曬黑三麗鷗主題日"), True)
check("日文まとめ報導→彙整",
      scrape.is_roundup_title("開催中ポップアップストアの注目アイテムまとめ"), True)
check("特展攻略票價整理→不誤殺",
      scrape.is_roundup_title("2026吉伊卡哇台北特展攻略！CHIIKAWA DAYS時間、地點、票價整理"), False)
check("快閃一次看→不誤殺",
      scrape.is_roundup_title("全台只有4間！30週年「布丁狗主題店」快閃登場，限定周邊一次看"), False)
check("單一快閃新品文→不誤殺",
      scrape.is_roundup_title("三麗鷗花茶舞會快閃店插旗台中！Hello Kitty 水果裝新品開賣"), False)

# ── is_noise（藥妝/超商等非專程目標）──────────────────────────────────────────
print("\n[is_noise] 藥妝/超商過濾")
check("スギ薬局聯名→雜訊",
      scrape.is_noise("【クロミ×plus eau】スギ薬局限定で新登場！"), True)
check("マツキヨ→雜訊", scrape.is_noise("サンリオ×マツキヨ コラボグッズ"), True)
check("一番賞廣泛通路→雜訊",
      scrape.is_noise("一番くじ Pokemon 30th ANNIVERSARY vol.1"), True)
check("正當快閃→不誤殺",
      scrape.is_noise("吉伊卡哇 POP UP STORE キャナルシティオーパ"), False)
check("Pokémon GO→雜訊",
      scrape.is_noise("Pokémon GO Fest 2026：全球 心中山登場"), True)
check("Pokémon TCG Pocket衍生週邊→雜訊",
      scrape.is_noise("Pokémon Trading Card Game Pocket主題週邊登場"), True)
check("郵局廣泛通路商品→雜訊",
      scrape.is_noise("郵便局限定ミッフィーグッズ発売"), True)

# ── is_venue_less_generic_new_product ────────────────────────────────────────
print("\n[is_venue_less_generic_new_product] 泛商品無實體地點過濾")
check("媒體名被當地點的 Chiikawa 泛商品→擋",
      scrape.is_venue_less_generic_new_product(
          ev(brand="chiikawa", type="new_product", title="Chiikawa 新商品登場",
             locationName="千葉テレビ放送株式会社",
             summaryZh="ちいかわ雜貨新商品發售。"),
          source_title="「ちいかわ」エコバッグにビーサン、ナップザック、トート…雑貨が目白押し♪ 新商品が登場",
          source="チバテレ＋プラス - 千葉テレビ放送株式会社",
          source_url="https://www.chiba-tv.com/plus/detail/2026061740471",
          page_text="ちいかわ エコバッグ ビーサン ナップザック トート 雑貨 新商品 発売"),
      True)
check("NOWnews 明確台灣寶可夢中心店頭新品→不擋",
      scrape.is_venue_less_generic_new_product(
          ev(brand="pokemon", type="new_product", title="台灣寶可夢中心6月新品與初音未來聯名",
             locationName="台灣寶可夢中心",
             summaryZh="台灣寶可夢中心推出新品並於實體店開賣。"),
          source_title="台灣寶可夢中心6月新品與初音未來聯名 6/6開賣",
          source="NOWnews 今日新聞",
          source_url="https://www.nownews.com/news/6842060",
          page_text="Pokémon Center TAIPEI 台灣寶可夢中心 店頭 開賣 商品"),
      False)
check("可信官方商品來源→不套非官方泛商品擋法",
      scrape.is_venue_less_generic_new_product(
          ev(brand="pokemon", type="new_product", title="寶可夢新商品登場",
             locationName="", summaryZh="ポケモンセンター新商品。"),
          source_title="ポケモンセンター 新商品登場",
          source="ポケットモンスターオフィシャルサイト",
          source_url="https://www.pokemon.co.jp/goods/2026/05/260522_to01.html",
          page_text=""),
      False)
check("PR TIMES可信日期不等於泛通路商品可收",
      scrape.is_venue_less_generic_new_product(
          ev(brand="miffy", type="new_product", title="Miffy 拼圖屋與茶具組新上市",
             locationName="日本全國玩具店", summaryZh="一般玩具通路發售新品。"),
          source_title="「ミッフィー パズルハウス」新発売",
          source="PR TIMES",
          source_url="https://prtimes.jp/main/html/rd/p/000000001.html",
          page_text="全国の玩具店、量販店で販売"),
      True)
check("PR TIMES的具體快閃會場仍可收",
      scrape.is_venue_less_generic_new_product(
          ev(brand="miffy", type="new_product", title="Miffy POP UP 限定新品",
             locationName="有楽町マルイ", summaryZh="期間限定店販售。"),
          source_title="有楽町マルイでミッフィーPOP UP開催",
          source="PR TIMES",
          source_url="https://prtimes.jp/main/html/rd/p/000000002.html",
          page_text="有楽町マルイ ポップアップ"),
      False)
check("服裝類新品→擋",
      scrape.is_apparel_new_product(
          ev(brand="miffy", type="new_product", title="Miffy 新商品發售",
             locationName="フェリシモ（Felissimo）",
             summaryZh="日本フェリシモ將發售共19款Miffy新周邊商品。"),
          source_title="ミッフィー限定アイテムを含む新商品19点を発売開始",
          page_text="ミッフィー Tシャツ ワンピース ファッション アパレル"),
      True)
check("童裝被AI誤分為campaign仍擋",
      scrape.is_apparel_new_product(
          ev(brand="chiikawa", type="campaign", title="Chiikawa x アプレ レ クール 聯名童裝",
             locationName="全國門市", startDate="2026-09-19", endDate="",
             summaryZh="吉伊卡哇童裝系列新上市。"),
          source_title="apres les cours「アニメちいかわ」新登場",
          page_text="子供服 キッズウェア"),
      True)
check("襪子類新品→擋",
      scrape.is_apparel_new_product(
          ev(brand="pokemon", type="new_product", title="寶可夢襪子新品登場",
             locationName="日本全國 Pokémon Center"),
          source_title="ポケモンデザインのソックスに新作登場"),
      True)
check("有明確會場檔期的服飾快閃保留",
      scrape.is_apparel_new_product(
          ev(brand="miffy", type="popup", title="Miffy 服飾 POP UP STORE",
             locationName="有楽町マルイ", startDate="2026-10-02", endDate="2026-10-19"),
          source_title="ミッフィー服飾ポップアップ"),
      False)
check("非服裝實體店新品→不擋",
      scrape.is_apparel_new_product(
          ev(brand="pokemon", type="new_product", title="寶可夢中心夯品再到貨",
             locationName="台灣寶可夢中心",
             summaryZh="店頭販售娃娃與周邊新品。"),
          source_title="台灣寶可夢中心 6/13 開賣",
          page_text="Pokémon Center TAIPEI 店頭 販售 娃娃 周邊"),
      False)
check("出版媒體名「ファッションプレス」不可誤判成服飾",
      scrape.is_apparel_new_product(
          ev(brand="miffy", type="reservation", title="米飛主題客房與限定商品",
             locationName="ホテルオークラ神戸",
             summaryZh="神戶主題客房。"),
          source_title="ホテルオークラ神戸限定ルーム - ファッションプレス"),
      False)
check("化妝盤一般新品→擋",
      scrape.is_out_of_scope_product(
          ev(brand="chiikawa", type="new_product", title="吉伊卡哇 鑰匙圈化妝盤",
             locationName="全國雜貨店"),
          source_title="ちいかわ キーリングコスメパレット新登場"),
      True)
check("美妝新品被AI誤分為campaign仍擋",
      scrape.is_out_of_scope_product(
          ev(brand="miffy", type="campaign", title="Miffy 保養品聯名企劃",
             locationName="全國門市", startDate="2026-10-01", endDate="",
             summaryZh="Miffy 護膚與彩妝新品發售。"),
          source_title="ミッフィー スキンケア・コスメ新商品キャンペーン"),
      True)
check("有明確會場檔期的美妝快閃保留",
      scrape.is_out_of_scope_product(
          ev(brand="miffy", type="popup", title="Miffy 美妝 POP UP STORE",
             locationName="有楽町マルイ", startDate="2026-10-02", endDate="2026-10-19"),
          source_title="ミッフィーコスメ ポップアップ"),
      False)
check("萬聖節遊行純體驗→擋",
      scrape.is_experience_only_event(
          ev(brand="miffy", type="campaign", title="Miffy萬聖節主題遊行",
             summaryZh="豪斯登堡期間限定遊行。"),
          source_title="ハウステンボスのハロウィン開幕"),
      True)
check("純網路福袋預購且無實體地點→擋",
      scrape.is_online_only_merchandise(
          ev(brand="chiikawa", type="reservation", title="吉伊卡哇羊年主題福袋預購",
             locationName="", summaryZh="官方網路商店開放福袋預購。"),
          source_title="ちいかわ ハッピーバッグ2027 予約開始",
          page_text="ちいかわ公式WEB SHOP ちいかわマーケットにて予約受付"),
      True)
check("實體店新品即使另有線上販售→不擋",
      scrape.is_online_only_merchandise(
          ev(brand="pokemon", type="new_product", title="寶可夢中心新品",
             locationName="Pokémon Center TAIPEI", summaryZh="台北實體店開賣。"),
          page_text="オンラインショップでも販売"),
      False)
check("來源僅證實Pokemon Center Online時不採信AI泛稱實體地點",
      scrape.is_online_only_merchandise(
          ev(brand="pokemon", type="new_product", title="寶可夢插畫公仔系列發售",
             locationName="寶可夢中心", summaryZh="新品將於8月27日發售。"),
          source_title="ポケカイラストフィギュアコレクション 8/27発売",
          page_text="公式ECサイト ポケモンセンターオンラインでは仮想待合室を設置"),
      True)

# ── is_trusted_date_source ────────────────────────────────────────────────────
print("\n[is_trusted_date_source] 可信日期網域（hostname 精準比對）")
check("PR TIMES→可信",
      scrape.is_trusted_date_source("https://www.prtimes.jp/main/html/rd/p/000000001.html"), True)
check("晴空塔子網域→可信",
      scrape.is_trusted_date_source("https://event.tokyo-skytree.jp/news/abc"), True)
check("Kiddy Land→可信",
      scrape.is_trusted_date_source("https://www.kiddyland.co.jp/event/miffystyle_birthday2026/"), True)
check("Dick Bruna 官方→可信",
      scrape.is_trusted_date_source("https://dickbruna.jp/news/202605/46308/"), True)
check("Miffy KOBE 官方標題場館抽取",
      official_sources._miffy_venue_from_title(
          "「KOBE PORT TOWER×Dick Bruna TABLE in KOBE Waterfront」～Night Time～開催",
          "KOBE PORT TOWER×Dick Bruna TABLE in KOBE Waterfront",
      ),
      "KOBE PORT TOWER×Dick Bruna TABLE in KOBE Waterfront")
check("Miffy KOBE 官方標題顯示名",
      official_sources._miffy_display_name(
          "「KOBE PORT TOWER×Dick Bruna TABLE in KOBE Waterfront」～Night Time～開催",
          "KOBE PORT TOWER×Dick Bruna TABLE in KOBE Waterfront",
      ),
      "神戶港塔 Night Time 聯名活動")
check("Miffy 官方展覽場館抽取",
      official_sources._miffy_venue_from_title(
          "「誕生70周年記念　ミッフィー展」広島会場にて開催",
          "誕生70周年記念　ミッフィー展",
          "会場 公益財団法人 ひろしま美術館",
      ),
      "ひろしま美術館")
check("Miffy 官方展覽類型判定",
      official_sources._miffy_is_exhibition(
          "鹿児島市立美術館にて「美術館に行こう！」展開催",
          "美術館に行こう！",
      ),
      True)
check("Miffy 豪斯登堡官方場館抽取",
      official_sources._miffy_venue_from_title(
          "＜期間延長決定＞ハウステンボス「ミッフィーバースデーマンス」",
          "ミッフィーバースデーマンス",
      ),
      "ハウステンボス")
check("Miffy有樂町單場官方新頁場館抽取",
      official_sources._miffy_venue_from_title(
          "「miffy style ミッフィースタイル」ポップアップショップが有楽町に期間限定オープン",
          "miffy style ミッフィースタイル",
      ),
      "有楽町マルイ")
check("Miffy有樂町單場官方新頁顯示名正規化",
      official_sources._miffy_display_name(
          "「miffy style ミッフィースタイル」ポップアップショップが有楽町に期間限定オープン",
          "miffy style ミッフィースタイル",
      ),
      "miffy style POP UP SHOP in 有楽町")
village_vanguard_title = "ヴィレッジヴァンガード「ミッフィーとつなぐ てがきのぬくもりフェア」開催"
village_vanguard_page = (
    f"<h1>{village_vanguard_title}</h1>"
    "<p>2026年7月31日（金）から8月31日（月）まで全国197店舗で開催。</p>"
    "<p>限定ノベルティを配布します。</p>"
    "<p>記事一覧へ戻る</p>"
    "<p>ハウステンボス「ミッフィーバースデーマンス」関連記事</p>"
)
village_vanguard_main = official_sources._main_article_text(
    village_vanguard_page, village_vanguard_title
)
check("Miffy官方正文切片排除相關文章場館",
      "ハウステンボス" in village_vanguard_main,
      False)
check("Miffy官方標題店系優先於抽獎與相關文章場館",
      official_sources._miffy_venue_from_title(
          village_vanguard_title,
          "ミッフィーとつなぐ てがきのぬくもりフェア",
          "抽獎景品為ハウステンボス住宿券",
      ),
      "全国のヴィレッジヴァンガード 197店舗")
check("Miffy官方フェア判定為campaign",
      official_sources._miffy_type(
          village_vanguard_title,
          "ミッフィーとつなぐ てがきのぬくもりフェア",
      ),
      "campaign")
cosme_kitchen_title = "「miffy × Cosme Kitchen 」コスメキッチンとミッフィーのコラボ第3弾登場"
check("Miffy Cosme Kitchen為實體店新品而非咖啡廳",
      official_sources._miffy_type(cosme_kitchen_title, "miffy × Cosme Kitchen"),
      "new_product")
check("Miffy Cosme Kitchen全國店鋪地點",
      official_sources._miffy_venue_from_title(cosme_kitchen_title, "miffy × Cosme Kitchen"),
      "全国のCosme Kitchen・Biople対象店舗")
check("Miffy 豪斯登堡期間延長解析",
      official_sources._miffy_period(
          "＜期間延長決定＞ハウステンボス「ミッフィーバースデーマンス」",
          "2026年8月30日（日）まで延長されることになりました。"
          "2026年5月29日（金）から6月28日（日）まで、長崎県のテーマパークリゾート「ハウステンボス」では開催されます。",
          2026,
          scrape.extract_dates,
      ),
      ("2026-05-29", "2026-08-30"))
check("Collabo Cafe轉載→不直接信任日期",
      scrape.is_trusted_date_source("https://collabo-cafe.com/events/collabo/chiikawa-obakenomori-odaiba2026/"), False)
check("台灣寶可夢官方→可信",
      scrape.is_trusted_date_source("https://tw.portal-pokemon.com/goods/post-5343/"), True)
check("Pokémon Cafe 官方→可信",
      scrape.is_trusted_date_source("https://www.pokemon-cafe.jp/ja/cafe/news/260529_3377.html"), True)
check("寶可夢出張所結構化排程→可信",
      scrape.is_trusted_date_source("https://oneheart65.net/pokemoncenterbranch_schedule_2/"), True)
check("吉伊卡哇もぐもぐ本舗→可信",
      scrape.is_trusted_date_source("https://www.chiikawamogumogu.jp/stores/castella/"), True)
check("網址參數提到 prtimes.jp→不誤信",
      scrape.is_trusted_date_source("https://example.com/read?src=prtimes.jp"), False)
check("Google 搜尋 placeholder→不穩定來源",
      scrape.is_unstable_source_url("https://www.google.com/search?q=Pokemon+Center+Kagawa"), True)
check("Google News placeholder→不穩定來源",
      scrape.is_unstable_source_url("https://news.google.com/rss/articles/ABC"), True)
check("NOWnews 真實 URL→穩定來源",
      scrape.is_unstable_source_url("https://www.nownews.com/news/6842060"), False)
check("last_updated 含 BOM 仍可讀日期",
      scrape.parse_last_updated_date('\ufeff{ "updatedAt": "2026-06-22T16:04:27+08:00" }'),
      "2026-06-22")
published_events, published_date = scrape.parse_published_baseline(
    '[{"id":"public-a"},{"id":"public-b"}]',
    '\ufeff{ "updatedAt": "2026-08-04T16:04:58+08:00" }',
)
check("今日更新baseline使用Git公開快照而非執行中工作區",
      ([event["id"] for event in published_events], published_date),
      (["public-a", "public-b"], "2026-08-04"))

def same_day_baseline_git_output(args, **_kwargs):
    outputs = {
        ("git", "show", "HEAD:data/events.json"): '[{"id":"same-day"}]',
        ("git", "show", "HEAD:data/last_updated.json"): '{"updatedAt":"2026-10-24T09:03:01+08:00"}',
        ("git", "log", "--format=%H", "--", "data/last_updated.json"): "same-day\nprior-day\n",
        ("git", "show", "same-day:data/last_updated.json"): '{"updatedAt":"2026-10-24T09:03:01+08:00"}',
        ("git", "show", "prior-day:data/last_updated.json"): '{"updatedAt":"2026-10-23T19:52:24+08:00"}',
        ("git", "show", "prior-day:data/events.json"): '[{"id":"prior-day"}]',
    }
    return outputs[tuple(args)]

with mock.patch.object(scrape.subprocess, "check_output", side_effect=same_day_baseline_git_output):
    prior_events, prior_date = scrape.load_published_baseline(
        [{"id": "working-tree"}],
        today="2026-10-24",
        updates={"date": "2026-10-23", "baselineDate": "2026-10-22"},
    )
check("同日人工更新不可成為今日新增baseline",
      ([event["id"] for event in prior_events], prior_date),
      (["prior-day"], "2026-10-23"))
check("lint阻擋同日today_updates baseline",
      data_lint.today_update_date_errors({
          "date": "2026-10-24", "baselineDate": "2026-10-24",
      }),
      ["today_updates.json baselineDate must be earlier than date: 2026-10-24 >= 2026-10-24"])
check("agent preflight可解析last_updated時區",
      agent_preflight.parse_iso("2026-10-25T11:17:39+08:00"),
      datetime.fromisoformat("2026-10-25T11:17:39+08:00"))
check("agent preflight可解析today_updates日期",
      str(agent_preflight.parse_date("2026-10-24")),
      "2026-10-24")
previous_scrape_log = (
    "========== START 2026-12-11 16:00:00 ==========\n"
    "SCRAPE EXIT CODE: 0\nDAILY EXIT CODE: 0\n========== END 2026-12-11 16:22:00 ==========\n"
)
rerun_log = previous_scrape_log + "\ufeff========== START 2026-12-11 17:00:00 ==========\nSCRAPE EXIT CODE: 0\n"
check("預檢第二次抓取進行中不沿用前一次的成功退出碼",
      agent_preflight.latest_run_exit_codes(rerun_log), ("0", None))
check("預檢讀取當日最後一次抓取及發布失敗退出碼",
      agent_preflight.latest_run_exit_codes(rerun_log + "DAILY EXIT CODE: 5\n"), ("0", "5"))
escaped_google_result = r'["garturlres","https://www.toy-people.com/?p\u003d117443\u0026ref\u003dnews",1]'
google_response = ")]}'\n\n123\n" + json.dumps([["wrb.fr", "Fbv4je", escaped_google_result, None]])
check("Google News 保留原始新聞網址查詢參數",
      scrape.google_news_result_url(google_response), "https://www.toy-people.com/?p=117443&ref=news")
scrape_log = mock.Mock()
scrape_log.read_text.side_effect = [FileNotFoundError, rerun_log, rerun_log + "DAILY EXIT CODE: 0\n"]
with mock.patch.object(agent_preflight.time, "sleep") as wait_sleep:
    check("預檢可等待遲啟動的抓取成功發布",
          (agent_preflight.wait_for_daily_log(scrape_log, 45), wait_sleep.call_count), (("0", "0"), 2))
rotator = scrape.KeyRotator("gemini", ["first", "second"])
rotator._once = mock.Mock(side_effect=[scrape.RateLimitError("quota"), "{}"])
check("API key配額用盡後輪替並留下健康計數",
      (rotator.call("prompt"), rotator.rotation_count, rotator.exhausted, rotator.idx),
      ("{}", 1, {0}, 1))
single_rotator = scrape.KeyRotator("gemini", ["only"])
single_rotator._once = mock.Mock(side_effect=scrape.RateLimitError("quota"))
try:
    single_rotator.call("prompt")
except scrape.RateLimitError:
    pass
check("最後一把key耗盡不虛增輪替次數",
      (single_rotator.rotation_count, single_rotator.exhausted),
      (0, {0}))
flower_event = ev(
    brand="miffy",
    title="フラワーミッフィー限定活動",
    locationName="フラワーミッフィー 浅草店",
    summaryZh="フラワーミッフィー店舖限定商品",
    tags=["フラワーミッフィー", "淺草店"],
)
scrape.normalize_display_terms(flower_event)
check("Miffy フラワーミッフィー公開顯示→Flower Miffy",
      (flower_event["title"], flower_event["locationName"], flower_event["summaryZh"], flower_event["tags"]),
      ("Flower Miffy限定活動", "Flower Miffy 浅草店", "Flower Miffy店舖限定商品", ["Flower Miffy", "淺草店"]))
check("連結驗證網路 URL 去掉 fragment",
      verify_links._network_url("https://chiikawa-info.jp/p26/mck_scpus/index.html#abc123"),
      "https://chiikawa-info.jp/p26/mck_scpus/index.html")
check("Chiikawa p26 連結驗證優先走 reader proxy",
      verify_links._prefer_reader_proxy("https://chiikawa-info.jp/p26/mck_scpus/index.html"),
      True)
check("Kiddy Land 官方整站 403 視為防爬端點可達",
      verify_links._is_protected_official_block(
          "https://www.kiddyland.co.jp/event/miffy_nove202608/", 403),
      True)
check("Kiddy Land 404 不可被防爬例外放行",
      verify_links._is_protected_official_block(
          "https://www.kiddyland.co.jp/event/missing/", 404),
      False)
check("非 Kiddy Land 的 403 不可被放行",
      verify_links._is_protected_official_block("https://example.com/event", 403),
      False)
sample_miffy_shops = """
<div class="c-card-shop-item">
  <span class="c-article-taxonomy">miffy style</span>
  <h3 class="c-card-shop-item__title">miffy style 東京駅店</h3>
  <div class="c-card-shop-item__address">東京都千代田区丸の内1-9-1</div>
</div>
<div class="c-card-shop-item">
  <span class="c-article-taxonomy">みっふぃーきっちん/みっふぃーおやつ堂</span>
  <h3 class="c-card-shop-item__title">みっふぃーおやつ堂　伊勢店</h3>
  <div class="c-card-shop-item__address">三重県伊勢市宇治今在家町11</div>
</div>
<div class="c-card-shop-item">
  <h3 class="c-card-shop-item__title">miffy style online</h3>
  <div class="c-card-shop-item__address"></div>
</div>
"""
sample_official_stores = audit_miffy_stores.extract_official_stores(sample_miffy_shops)
check("Miffy 官方店舖總表只解析有地址的實體據點",
      [(store.name, store.category) for store in sample_official_stores],
      [
          ("miffy style 東京駅店", "miffy style"),
          ("みっふぃーおやつ堂 伊勢店", "みっふぃーきっちん/みっふぃーおやつ堂"),
      ])
miffy_store_audit = audit_miffy_stores.audit_stores(
    sample_official_stores,
    ["miffy style 東京駅店", "みっふぃーおやつ堂 伊勢店"],
)
check("Miffy 常設店官方識別完整時稽核通過",
      (miffy_store_audit.ok, miffy_store_audit.official_count, miffy_store_audit.local_count),
      (True, 2, 2))
miffy_store_gap = audit_miffy_stores.audit_stores(
    sample_official_stores,
    ["miffy style 東京駅店", "miffy style 已閉店"],
)
check("Miffy 常設店稽核同時找出漏店與已下架店",
      (miffy_store_gap.missing, miffy_store_gap.stale),
      (("みっふぃーおやつ堂 伊勢店",), ("miffy style 已閉店",)))
sample_pokemon_shops = """
<div class="shop-list__element shop-list__element-jp">
  <div class="shop-list__name">ポケモンセンターオーサカ</div>
  <table><tr><td>〒530-8373 大阪市北区梅田3-1-1</td></tr></table>
</div>
<div class="shop-list__element shop-list__element-overseas">
  <div class="shop-list__name">ポケモンセンタータイペイ</div>
  <table><tr><td>新光三越台北信義新天地A11 3F</td></tr></table>
</div>
<div class="shop-list__element shop-list__element-overseas">
  <div class="shop-list__name">ポケモンセンターシンガポール</div>
  <table><tr><td>Jewel Changi Airport</td></tr></table>
</div>
"""
sample_pokemon_stores = audit_pokemon_stores.extract_official_stores(sample_pokemon_shops)
check("Pokémon 常設店稽核只收日本與台灣",
      [store.name for store in sample_pokemon_stores],
      ["ポケモンセンターオーサカ", "ポケモンセンタータイペイ"])
sample_chiikawa_sections = """
<h2>ちいかわらんど(常設店)</h2>
<h3><a>ちいかわらんど 原宿店</a></h3>
<h3><a>ちいかわらんど 越谷レイクタウン店</a></h3>
<h2>ちいかわらんど POP UP SHOP</h2>
<h3><a>ちいかわらんど POP UP SHOP大分</a></h3>
"""
check("Chiikawa 官方常設段落不混入 POP UP",
      [store.name for store in audit_chiikawa_stores.extract_info_permanent_stores(
          sample_chiikawa_sections)],
      ["ちいかわらんど 原宿店", "ちいかわらんど 越谷レイクタウン店"])
sample_mogumogu_sitemap = """
<urlset>
  <url><loc>https://www.chiikawamogumogu.jp/stores/</loc></url>
  <url><loc>https://www.chiikawamogumogu.jp/stores/fushimi/</loc></url>
  <url><loc>https://www.chiikawamogumogu.jp/stores/castella/</loc></url>
</urlset>
"""
check("もぐもぐ本舗 sitemap 只取分店頁",
      audit_chiikawa_stores.extract_mogumogu_store_urls(sample_mogumogu_sitemap),
      [
          "https://www.chiikawamogumogu.jp/stores/castella/",
          "https://www.chiikawamogumogu.jp/stores/fushimi/",
      ])
check("もぐもぐ本舗分店頁取正式店名",
      audit_chiikawa_stores.extract_mogumogu_store(
          "<title>ちいかわもぐもぐ本舗 京都伏見店 | ちいかわもぐもぐ本舗</title>"
      ).name,
      "ちいかわもぐもぐ本舗 京都伏見店")
sample_yaki = """
<a class="reserve-store-link reserve-store-btn">名古屋パルコ店</a>
<a class="reserve-store-link reserve-store-btn">オンラインショップ</a>
"""
check("ちいかわ焼き稽核排除線上商店",
      [store.name for store in audit_chiikawa_stores.extract_yaki_stores(sample_yaki)],
      ["ちいかわ焼き 名古屋パルコ店"])
sample_bakery = """
<section id="shop_tokyo"><p class="shop_name">ちいかわベーカリー</p></section>
<section id="shop_harajuku"><p class="shop_name">ちいかわベーカリー ポップアップショップ</p></section>
<section id="shop_mini"><p class="shop_name">ちいかわベーカリー mini</p></section>
<section id="shop_osaka"><p class="shop_name">ちいかわベーカリー OSAKA</p></section>
<section id="shop_nagoya"><p class="shop_name">ちいかわベーカリー NAGOYA POP UP SHOP</p></section>
"""
check("ちいかわ Bakery 稽核排除 POP UP",
      [store.name for store in audit_chiikawa_stores.extract_bakery_stores(sample_bakery)],
      ["ちいかわベーカリー", "ちいかわベーカリー mini", "ちいかわベーカリー OSAKA"])
sample_bakery_reader = """
<title>ちいかわベーカリー</title>
ちいかわベーカリー
住所〒150-0001 東京都渋谷区神宮前4-30-3
ちいかわベーカリー ポップアップショップ
住所〒150-0001 東京都渋谷区神宮前1-11-6
ちいかわベーカリー mini
住所〒100-6701 東京都千代田区丸の内1-9-1 大丸東京店 地階
ちいかわベーカリー OSAKA
住所〒530-0001 大阪府大阪市北区梅田3-2-2
ちいかわベーカリー NAGOYA POP UP SHOP
"""
check("ちいかわ Bakery reader fallback 仍排除 POP UP",
      [store.name for store in audit_chiikawa_stores.extract_bakery_stores(sample_bakery_reader)],
      ["ちいかわベーカリー", "ちいかわベーカリー mini", "ちいかわベーカリー OSAKA"])
check("ちいかわ Park 與獨立商店都列入常設據點",
      [store.name for store in audit_chiikawa_stores.extract_park_stores(
          "施設名 ちいかわパーク サンシャインシティ",
          "店名 ちいかわパークストア LUCUA SOUTH",
      )],
      ["ちいかわパーク", "ちいかわパークストア"])
check("台北官方頁 title 可辨識常設店",
      [store.name for store in audit_chiikawa_stores.extract_taipei_store(
          "<title>CHIIKAWA SHOP in TAIPEI</title>")],
      ["CHIIKAWA SHOP in TAIPEI"])
store_lint_fixture = {
    "pokemon": {
        "sourceUrl": "https://www.pokemon.co.jp/shop/",
        "sourceCheckedAt": "2026-10-23",
        "groups": [{"label": "test", "stores": [
            {"name": "Pokemon", "officialName": "公式 Pokemon", "area": "東京", "country": "JP"},
        ]}],
    },
    "miffy": {
        "sourceUrl": "https://dickbruna.jp/shop/",
        "sourceCheckedAt": "2026-10-23",
        "groups": [{
            "label": "test",
            "stores": [
                {"name": "店 A", "officialName": "公式店", "area": "東京", "country": "JP"},
                {"name": "店 B", "officialName": "公式店", "area": "大阪", "country": "JP"},
            ],
        }],
    },
}
check("stores lint 阻擋重複 Miffy 官方識別",
      data_lint.store_data_errors(store_lint_fixture),
      ["stores.json duplicate miffy officialName: 公式店, 公式店"])
sample_chiikawa_home = """
<a href="/p26/foo/index.html">Foo <span>Store</span></a>
<a href="https://chiikawa-info.jp/p26/bar/">Bar</a>
[Movie](https://chiikawa-info.jp/p26/mck_scpus/index.html#abc123)
<a href="https://example.com/p26/nope/index.html">Nope</a>
"""
chiikawa_links = audit_chiikawa_subpages.extract_p26_links(sample_chiikawa_home)
check("吉伊卡哇首頁 p26 子頁連結正規化",
      [(l.url, l.title) for l in chiikawa_links],
      [
          ("https://chiikawa-info.jp/p26/bar/index.html", "Bar"),
          ("https://chiikawa-info.jp/p26/foo/index.html", "Foo Store"),
          ("https://chiikawa-info.jp/p26/mck_scpus/index.html", "Movie"),
      ])
audit_rows = audit_chiikawa_subpages.audit_links(
    chiikawa_links,
    parsed_pages={"https://chiikawa-info.jp/p26/foo/index.html": ["ch-test"]},
    ignored_pages={"https://chiikawa-info.jp/p26/bar/index.html": "test ignore"},
    details_by_url={
        "https://chiikawa-info.jp/p26/mck_scpus/index.html":
            "映画ちいかわ POP UP STORE 会場 イオンモール "
            "2026年7月10日(金)～7月20日(月祝) 限定グッズ",
    },
    today="2026-07-01",
)
check("吉伊卡哇首頁 p26 子頁稽核分類",
      [(r.url.rsplit("/p26/", 1)[1], r.status, r.risk, r.event_ids) for r in audit_rows],
      [
          ("bar/index.html", "ignored", "-", ()),
          ("foo/index.html", "parsed", "-", ("ch-test",)),
          ("mck_scpus/index.html", "needs_review", "high", ()),
      ])
check("吉伊卡哇首頁 p26 子頁高風險訊號",
      audit_rows[2].signals.labels,
      ["date", "date_range", "collectible", "venue"])
check("吉伊卡哇官方總表終了頁→不列現行待審",
      audit_chiikawa_subpages.is_ended_listing_title(
          "【終了】ちいかわPOP UP STORE イオンモール秋田"),
      True)
image_only_popup_page = """
<html><head><title>ちいかわPOP UP STORE イオンモール新小松(2026/8/5(水)～8/23(日))</title></head>
<body><img src="schedule.jpg"></body></html>
"""
check("吉伊卡哇全圖片子頁從 title 解析場地與日期",
      official_sources._chiikawa_popup_detail_fields(image_only_popup_page),
      ("イオンモール新小松", "2026-08-05", "2026-08-23"))
check("吉伊卡哇 POP UP 總表可解析相對與絕對子頁網址",
      official_sources._chiikawa_popup_detail_urls(
          '<a href="p26/pus_askm/index.html">A</a> '
          '[B](https://chiikawa-info.jp/p26/pus_asph/index.html)'),
      [
          "https://chiikawa-info.jp/p26/pus_askm/index.html",
          "https://chiikawa-info.jp/p26/pus_asph/index.html",
      ])
image_only_popup = official_sources._chiikawa_popup_event(
    "イオンモール新小松",
    "https://chiikawa-info.jp/p26/pus_askm/index.html",
    "2026-08-05",
    "2026-08-23",
    correct_city=scrape.correct_city,
)
check("吉伊卡哇全圖片子頁正確判定石川縣",
      (image_only_popup["city"], image_only_popup["locationName"]),
      ("Ishikawa", "イオンモール新小松"))
image_only_taipei_popup = official_sources._chiikawa_popup_event(
    "新光三越",
    "https://chiikawa-info.jp/p26/pus_smtk/index.html",
    "2026-10-07",
    "2026-11-15",
    correct_city=scrape.correct_city,
)
check("吉伊卡哇全圖片台北子頁依URL補完場館與國別",
      (image_only_taipei_popup["country"], image_only_taipei_popup["city"],
       image_only_taipei_popup["locationName"]),
      ("TW", "Taipei", "新光三越台北信義新天地 A9 9F 宴會展演館"))
expired_popup_rows = audit_chiikawa_subpages.audit_links(
    [audit_chiikawa_subpages.ChiikawaLink(
        "https://chiikawa-info.jp/p26/pus_atko/index.html",
        "ちいかわPOP UP STORE")],
    details_by_url={
        "https://chiikawa-info.jp/p26/pus_atko/index.html":
            "<title>ちいかわPOP UP STORE イオンモール高岡(2026/7/10(金)～7/26(日))</title>"
    },
    today="2026-07-28",
)
check("吉伊卡哇已過期全圖片子頁自動忽略",
      (expired_popup_rows[0].status, expired_popup_rows[0].reason),
      ("ignored", "official event ended 2026-07-26"))

sample_official_links = """
<a href="/ja/cafe/news/260529_3377.html">ポケモンカフェ TOKYO は店内がリニューアル</a>
<a href="https://www.kiddyland.co.jp/event/miffy_20260606/">miffy style先行発売</a>
<a href="https://example.com/event/miffy/">Nope</a>
"""
official_links = audit_official_coverage.extract_links(
    sample_official_links, "https://www.pokemon-cafe.jp/ja/cafe/news/")
check("官方覆蓋稽核 URL 正規化",
      official_links,
      [
          ("https://www.pokemon-cafe.jp/ja/cafe/news/260529_3377.html",
           "ポケモンカフェ TOKYO は店内がリニューアル"),
          ("https://www.kiddyland.co.jp/event/miffy_20260606/", "miffy style先行発売"),
      ])
official_candidates = [
    audit_official_coverage.OfficialCandidate(
        "pokemon", "pokemon-cafe-news",
        "https://www.pokemon-cafe.jp/ja/cafe/news/260529_3377.html",
        "ポケモンカフェ TOKYO は店内がリニューアル"),
    audit_official_coverage.OfficialCandidate(
        "miffy", "miffy-kiddyland-search",
        "https://www.kiddyland.co.jp/event/miffy_20260606/",
        "2026年6月6日(土)より開催miffy’s Birthday Fair2026"),
    audit_official_coverage.OfficialCandidate(
        "pokemon", "pokemon-store-events",
        "https://shop.pokemon.co.jp/ja/shop/pokemoncenter-kagawa/events/202606/000001.html",
        "6月28日（日）、ヒトカゲとピカチュウに会えるグリーティング"),
    audit_official_coverage.OfficialCandidate(
        "pokemon", "pokemon-store-events",
        "https://shop.pokemon.co.jp/ja/shop/pokemoncenter-shibuya/events/202606/000368.html",
        "「ポケモンセンター なりきりサマー！」イベントカレンダー"),
    audit_official_coverage.OfficialCandidate(
        "pokemon", "pokemon-store-events",
        "https://shop.pokemon.co.jp/ja/shop/pokemoncenter-skytreetown/events/202606/000370.html",
        "「ポケモンセンタースカイツリータウンわくわく大冒険 2026 in 東京ソラマチ®」が開催！"),
    audit_official_coverage.OfficialCandidate(
        "pokemon", "pokemon-store-events",
        "https://shop.pokemon.co.jp/ja/shop/pokemoncenter-tokyodx/events/202608/000472.html",
        "9月のイベントカレンダー公開！"),
    audit_official_coverage.OfficialCandidate(
        "miffy", "miffy-dickbruna-news",
        "https://dickbruna.jp/news/202606/46926/",
        "ミッフィー LINE公式アカウントがオープン"),
    audit_official_coverage.OfficialCandidate(
        "miffy", "miffy-dickbruna-news",
        "https://dickbruna.jp/news/202606/46921/",
        "ユニクロよりディック・ブルーナPEACE FOR ALL Tシャツ発売"),
]
official_audit_rows = audit_official_coverage.audit_candidates(
    official_candidates,
    parsed_pages={"https://www.pokemon-cafe.jp/ja/cafe/news/260529_3377.html": ["po-test"]},
    details_by_url={
        "https://www.kiddyland.co.jp/event/miffy_20260606/":
            "2026年6月6日(土)より開催 miffy style 店舗限定グッズ 発売 フェア",
        "https://shop.pokemon.co.jp/ja/shop/pokemoncenter-kagawa/events/202606/000001.html":
            "6月28日（日）、ヒトカゲとピカチュウに会えるグリーティング",
    },
    today="2026-06-10",
)
check("官方覆蓋稽核 parsed / needs_review / ignored",
      [(r.status, r.risk, r.event_ids) for r in official_audit_rows],
      [
          ("parsed", "-", ("po-test",)),
          ("needs_review", "high", ()),
          ("ignored", "-", ()),
          ("ignored", "-", ()),
          ("ignored", "-", ()),
          ("ignored", "-", ()),
          ("ignored", "-", ()),
          ("ignored", "-", ()),
      ])
holiday_range_signals = audit_official_coverage.detect_signals(
    "2026年8月11日（火・祝）から8月24日（月）まで、そごう千葉店で限定グッズを販売")
check("官方稽核可解析含祝日標記的日文日期區間",
      (holiday_range_signals.start_date, holiday_range_signals.end_date),
      ("2026-08-11", "2026-08-24"))
check("官方稽核忽略Pokemon Design Lab暫停受理公告",
      bool(audit_official_coverage.detect_signals(
          "9月12日（土）・13日（日）ポケモンデザインラボ 一時受付停止のお知らせ"
      ).auto_ignore_reason), True)
check("官方稽核忽略單日營業公告",
      bool(audit_official_coverage.detect_signals(
          "9月8日（火）の営業について ポケモンセンタートウキョーベイ"
      ).auto_ignore_reason), True)
check("官方稽核忽略已收錄商品的分店販售方式公告",
      bool(audit_official_coverage.detect_signals(
          "「My Pokémon Party」の販売方法につきまして"
      ).auto_ignore_reason), True)

coverage_candidates = [
    audit_official_coverage.OfficialCandidate(
        "miffy", "miffy-dickbruna-event",
        "https://dickbruna.jp/news/202609/48428/",
        "「miffy style ミッフィースタイル」ポップアップショップが有楽町に期間限定オープン"),
    audit_official_coverage.OfficialCandidate(
        "miffy", "miffy-kiddyland-search",
        "https://www.kiddyland.co.jp/event/miffy_20260905/",
        "2026年9月5日(土)発売予定!miffy style限定 ハロウィンアイテム"),
    audit_official_coverage.OfficialCandidate(
        "miffy", "miffy-kiddyland-search",
        "https://www.kiddyland.co.jp/event/miffy_limited_nove202608/",
        "2026年8月15日(土)スタート!miffy style 神戸店/三宮店限定 ノベルティ"),
    audit_official_coverage.OfficialCandidate(
        "miffy", "miffy-kiddyland-search",
        "https://www.kiddyland.co.jp/event/miffy_20261010_feiler/",
        "2026年10月10日(土)発売予定!miffy style限定 フェイラーハンカチ"),
    audit_official_coverage.OfficialCandidate(
        "miffy", "miffy-dickbruna-news",
        "https://dickbruna.jp/news/202609/48509/",
        "ボリスといっしょに、山へ空へ海へ"),
    audit_official_coverage.OfficialCandidate(
        "pokemon", "pokemon-cafe-news",
        "https://www.pokemon-cafe.jp/ja/cafe/news/260918_3468.html",
        ""),
]
coverage_rows = audit_official_coverage.audit_candidates(
    coverage_candidates,
    details_by_url={
        "https://dickbruna.jp/news/202609/48428/":
            "有楽町マルイ 開催期間 2026年10月2日（金）～10月19日（月） 限定ショップ",
        "https://www.kiddyland.co.jp/event/miffy_20260905/":
            "2026年9月5日(土)発売予定 miffy style限定 ハロウィンアイテム",
        "https://www.kiddyland.co.jp/event/miffy_limited_nove202608/":
            "2026年8月15日(土)スタート miffy style 神戸店/三宮店限定 ノベルティ",
        "https://www.kiddyland.co.jp/event/miffy_20261010_feiler/":
            "2026年10月10日(土)発売予定 miffy style限定 フェイラーハンカチ",
        "https://dickbruna.jp/news/202609/48509/":
            "ボリスといっしょに、山へ空へ海へ 福音館書店より絵本3冊同時刊行",
        "https://www.pokemon-cafe.jp/ja/cafe/news/260918_3468.html":
            "2026年11月1日（日）以降の予約受け付けについて",
    },
    current_events=[
        ev(id="mi-yurakucho", brand="miffy", type="popup", city="Tokyo",
           title="Miffy miffy style POP UP SHOP in 有楽町",
           locationName="有楽町マルイ", startDate="2026-10-02", endDate="2026-10-19"),
        ev(id="mi-novelty", brand="miffy", type="campaign",
           title="Miffy miffy style 各店ノベルティデイ",
           locationName="miffy style 各店＋キデイランド対象店",
           startDate="2026-09-05", endDate=""),
    ],
    today="2026-09-25",
)
check("官方稽核自動處理替代頁、同日單品、過期與範圍外頁",
      [(row.status, row.event_ids) for row in coverage_rows],
      [
          ("ignored", ("mi-yurakucho",)),
          ("ignored", ("mi-novelty",)),
          ("ignored", ()),
          ("ignored", ()),
          ("ignored", ()),
          ("ignored", ()),
      ])
kiddy_repost_url = "https://www.kiddyland.co.jp/event/miffy_nove202612/"
kiddy_repost_rows = audit_official_coverage.audit_candidates(
    [audit_official_coverage.OfficialCandidate(
        "miffy", "miffy-kiddyland-search", kiddy_repost_url,
        "2026年11月7日(土)～スタート!miffy style 各店ノベルティデイ")],
    details_by_url={
        kiddy_repost_url:
            "2026年11月7日(土)～スタート!miffy style 各店ノベルティデイ "
            "一会計につき1点、なくなり次第終了",
    },
    current_events=[
        ev(id="mi-59382d", brand="miffy", type="campaign",
           title="Miffy miffy style 各店ノベルティデイ",
           locationName="miffy style 各店＋キデイランド対象店",
           startDate="2026-11-07", endDate="",
           sourceUrl="https://www.kiddyland.co.jp/event/miffy_nove202611/"),
    ],
    today="2026-11-22",
)
check("官方稽核將 Kiddy Land 重刊頁連回既有活動",
      (kiddy_repost_rows[0].status, kiddy_repost_rows[0].event_ids),
      ("ignored", ("mi-59382d",)))

cafe_hours_url = "https://www.pokemon-cafe.jp/ja/cafe/news/261124_3491.html"
cafe_menu_url = "https://www.pokemon-cafe.jp/ja/cafe/news/sample_menu.html"
cafe_year_end_rows = audit_official_coverage.audit_candidates(
    [audit_official_coverage.OfficialCandidate("pokemon", "pokemon-cafe-news", url)
     for url in (cafe_hours_url, cafe_menu_url)],
    details_by_url={
        cafe_hours_url: '<h1><img></h1><p class="date">2026.11.24</p>'
                        '<h3>年末年始営業時間のお知らせ</h3><p>東京店 12月31日～1月3日</p>',
        cafe_menu_url: '<h1><img></h1><p class="date">2026.11.25</p>'
                       '<h3>年末年始の期間限定メニュー</h3><p>東京店 12月31日～1月3日販売</p>'
                       '<h3>年末年始営業時間のお知らせ</h3>',
    },
    today="2026-12-04",
)
cafe_maintenance_url = "https://www.pokemon-cafe.jp/ja/cafe/news/261223_3515.html"
cafe_maintenance_row = audit_official_coverage.audit_candidates(
    [audit_official_coverage.OfficialCandidate("pokemon", "pokemon-cafe-news", cafe_maintenance_url)],
    details_by_url={
        cafe_maintenance_url: '<h1><img></h1><p class="date">2026.12.23</p>'
                              '<h3>システムメンテナンスによる予約サービス停止のお知らせ</h3>'
                              '<p>2026年12月25日（金）22:00～24:00（予定）</p>',
    },
    today="2026-12-23",
)[0]
check("寶可夢咖啡廳的預約系統維護不列為活動待審", (
    cafe_maintenance_row.status, cafe_maintenance_row.reason,
), ("ignored", "Pokemon Cafe reservation-system maintenance notice"))
check("寶可夢咖啡廳稽核從實際標題區分營業時間與新菜單",
      [(row.status, row.risk) for row in cafe_year_end_rows],
      [("ignored", "-"), ("needs_review", "high")])

broad_miffy_kiddy = "https://www.kiddyland.co.jp/event/miffy_ua20261222/"
broad_miffy_bruna = "https://dickbruna.jp/news/202611/49892/"
broad_miffy_ua = "https://store.united-arrows.co.jp/ua_columns/news/ua/kl_miffy_2"
sheep_miffy_kiddy = "https://www.kiddyland.co.jp/event/miffy_hitsuji20261205/"
broad_miffy_rows = audit_official_coverage.audit_candidates(
    [audit_official_coverage.OfficialCandidate("miffy", source, url, title)
     for source, url, title in (
         ("miffy-kiddyland-search", broad_miffy_kiddy,
          "2026年12月22日(火)発売予定!miffy × UNITED ARROWS コラボレーションアイテム"),
         ("miffy-dickbruna-news", broad_miffy_bruna,
          "KIDDY LAND × UNITED ARROWS ミッフィー コラボレーション"),
         ("miffy-kiddyland-search", sheep_miffy_kiddy,
          "2026年12月5日(土)発売予定!miffy style 限定 干支ひつじ アイテム"),
     )],
    today="2026-12-04",
)
check("Miffy 官方稽核排除同個通售聯名並保留其他實體店新品待核對",
      [row.status for row in broad_miffy_rows], ["ignored", "ignored", "needs_review"])
check("Miffy 通售聯名原文與合作方網址不會由新聞回流",
      [scrape.is_rejected_url(url) for url in (
          broad_miffy_kiddy + "?ref=news#detail", broad_miffy_bruna,
          broad_miffy_ua, sheep_miffy_kiddy,
      )], [True, True, True, False])
checkout_notice_title = (
    "2026年12月5日(土)発売の一部商品のレジ販売に関して(miffy style 心斎橋パルコ店)"
)
check("Kiddy 結帳方式公告不會被解析為門市新品",
      (official_sources._kiddy_is_out_of_scope_product(checkout_notice_title),
       official_sources._kiddy_is_out_of_scope_product("miffy style限定 新商品発売")),
      (True, False))
other_scope_rows = audit_official_coverage.audit_candidates(
    [audit_official_coverage.OfficialCandidate(
        "miffy", "miffy-kiddyland-search",
        "https://www.kiddyland.co.jp/event/miffy_shinsaibashi202612/", checkout_notice_title),
     audit_official_coverage.OfficialCandidate(
        "pokemon", "pokemon-tw-goods", "https://tw.portal-pokemon.com/goods/post-6996/",
        "寶可夢「可達鴨懶骨頭沙發」全新登場！")],
    ignored_pages=audit_official_coverage.IGNORED_OFFICIAL_PAGES,
    today="2026-12-04",
)
check("官方稽核不會把結帳方式或網售家具列為新情報",
      [(row.status, row.event_ids) for row in other_scope_rows],
      [("ignored", ()), ("ignored", ())])
kiddy_birthday_title = "2026年6月6日(土)より開催miffy’s Birthday Fair2026"
kiddy_birthday_page = (
    f"<h1>{kiddy_birthday_title}</h1>"
    "<p>期間 2026年6月6日（土）～6月30日（火）</p>"
    "<p>miffy style 店舗限定グッズとノベルティ。</p>"
    "<h2>最新の記事</h2><p>2026年6月27日（土）～7月7日（火）別記事</p>"
)
kiddy_main = official_sources._main_article_text(kiddy_birthday_page, kiddy_birthday_title)
check("Kiddy Land 本文切片排除最新記事日期污染",
      ("6月30日" in kiddy_main, "7月7日" in kiddy_main),
      (True, False))
check("Kiddy Land Birthday Fair 期間解析",
      official_sources._kiddy_period(kiddy_birthday_title, kiddy_main, scrape.extract_dates),
      ("2026-06-06", "2026-06-30"))

trusted_date_record = ev(
    brand="chiikawa",
    type="new_product",
    startDate="2026-11-22",
    endDate="",
)
check("可信來源日期可覆寫AI誤抓的公司沿革日期",
      scrape.apply_extracted_dates(
          trusted_date_record,
          "<h2>2026年8月1日(土)販売開始</h2><p>限定商品。</p>",
          2026,
          is_html=True,
      ),
      True)
check("可信來源日期覆寫結果",
      trusted_date_record["startDate"],
      "2026-08-01")
store_wrong_date = ev(
    brand="chiikawa", type="store", city="Osaka",
    title="全國初『ちいかわパークストア』",
    sourceTitle="全国初『ちいかわパークストア』 LUCUA SOUTH 第2期",
    startDate="2026-08-06", endDate="",
)
check("常設店不可誤用同頁預熱活動日期",
      scrape.clear_unsubstantiated_store_dates(
          store_wrong_date,
          "2026年11月開業 PICK UP SHOP ちいかわパークストア。"
          "開業前プロモーションのウォールアート開催期間：2026年8月6日～2027年夏頃。",
      ),
      True)
check("常設店誤抓日期清除結果", store_wrong_date["startDate"], "")
store_supported_date = ev(
    brand="chiikawa", type="store", city="Osaka",
    title="『ちいかわパークストア』",
    sourceTitle="『ちいかわパークストア』開業",
    startDate="2026-11-01", endDate="",
)
check("常設店日期有店名與開幕鄰近證據則保留",
      scrape.clear_unsubstantiated_store_dates(
          store_supported_date,
          "『ちいかわパークストア』は2026年11月1日にグランドオープンします。",
      ),
      False)
check("Kiddy Land ノベルティデイ ～スタート 不補同日結束",
      official_sources._kiddy_period(
          "2026年7月4日(土)～スタート!miffy style 各店ノベルティデイ",
          "※なくなり次第終了となりますのでご了承くださいませ。",
          scrape.extract_dates,
      ),
      ("2026-07-04", ""))
check("Kiddy Land 重複標題造成同日區間→仍視為送完為止",
      official_sources._kiddy_period(
          "2026年7月4日(土)～スタート!miffy style 各店ノベルティデイ",
          "2026年7月4日(土)～スタート!miffy style 各店ノベルティデイ "
          "※なくなり次第終了となりますのでご了承くださいませ。",
          scrape.extract_dates,
      ),
      ("2026-07-04", ""))
check("Kiddy Land標題日期優先，不受相關文章區間污染",
      official_sources._kiddy_period(
          "2026年8月15日(土)スタート!miffy style 神戸店/三宮店限定 ノベルティ",
          "関連記事 KOBE PORT TOWER 2026年7月30日～9月30日",
          scrape.extract_dates,
      ),
      ("2026-08-15", ""))
check("Kiddy Land神戶兩店location",
      official_sources._kiddy_location("miffy style 神戸店/三宮店限定 ノベルティ"),
      ("miffy style 神戸店・三宮店", "Hyogo"))
check("Kiddy Land標題移除スタート前綴",
      official_sources._kiddy_display_title(
          "2026年8月15日(土)スタート!miffy style 神戸店/三宮店限定 ノベルティ"),
      "miffy style 神戸店/三宮店限定 ノベルティ")
chainwide_kiddy, _ = scrape.dedup_events([
    ev(id="mi-chainwide", brand="miffy", type="campaign",
       title="Miffy miffy style 各店ノベルティデイ",
       startDate="2026-08-08", locationName="miffy style 各店＋キデイランド対象店"),
    ev(id="mi-kobe-shops", brand="miffy", type="campaign", city="Hyogo",
       title="Miffy miffy style 神戸店/三宮店限定 ノベルティ",
       startDate="2026-08-15", locationName="miffy style 神戸店・三宮店"),
])
check("Kiddy Land全店活動不可與指定分店活動模糊合併", len(chainwide_kiddy), 2)
check("Kiddy Land 東京駅店 location",
      official_sources._kiddy_location("2026年7月4日(土)発売予定!miffy style東京駅店限定 駅長さんミッフィー"),
      ("miffy style 東京駅店", "Tokyo"))
check("Kiddy Land 京都四條河原町限定商品 location",
      official_sources._kiddy_location(
          "2026年12月5日(土)発売予定!miffy style 京都四条河原町限定 ミッフィーマスコット"),
      ("miffy style 京都四条河原町店", "Kyoto"))
check("Kiddy Land miffy style 全店限定系列 location",
      official_sources._kiddy_location(
          "2026年12月5日(土)発売予定!miffy style 限定 干支ひつじ アイテム"),
      ("miffy style 各店", ""))
check("Kiddy Land miffy style 無空格限定系列 location",
      official_sources._kiddy_location(
          "2026年9月5日(土)発売予定!miffy style限定 ハロウィンアイテム"),
      ("miffy style 各店", ""))
check("Kiddy Land 重刊贈品頁回到已驗證的原活動 URL",
      official_sources._kiddy_canonical_url(
          "https://www.kiddyland.co.jp/event/miffy_nove202612/",
          "2026年11月7日(土)～スタート!miffy style 各店ノベルティデイ"),
      "https://www.kiddyland.co.jp/event/miffy_nove202611/")
check("Kiddy Land 未審核 slug 不可猜測不存在的 canonical URL",
      official_sources._kiddy_canonical_url(
          "https://www.kiddyland.co.jp/event/miffy_nove202701/",
          "2026年12月5日(土)～スタート!miffy style 各店ノベルティデイ"),
      "https://www.kiddyland.co.jp/event/miffy_nove202701/")
same_day_distinct_kiddy, _ = scrape.dedup_events([
    ev(id="mi-sheep", brand="miffy", type="new_product",
       title="Miffy miffy style 限定 干支ひつじ アイテム",
       startDate="2026-12-05", locationName="miffy style 各店"),
    ev(id="mi-kyoto", brand="miffy", type="new_product", city="Kyoto",
       title="Miffy miffy style 京都四条河原町限定 ミッフィーマスコット",
       startDate="2026-12-05", locationName="miffy style 京都四条河原町店"),
])
check("Kiddy Land 同日不同系列與販售範圍不可合併",
      len(same_day_distinct_kiddy), 2)
same_day_kiddy = official_sources._drop_same_day_kiddy_product_details([
    ev(brand="miffy", type="campaign", title="Miffy miffy style 各店ノベルティデイ",
       startDate="2026-07-04", locationName="miffy style 各店＋キデイランド対象店",
       sourceUrl="https://www.kiddyland.co.jp/event/miffy_nove202607/"),
    ev(brand="miffy", type="new_product", title="Miffy miffy style東京駅店限定 駅長さんミッフィー",
       startDate="2026-07-04", locationName="miffy style 東京駅店",
       sourceUrl="https://www.kiddyland.co.jp/event/miffy_tokyo20260704/"),
    ev(brand="miffy", type="new_product", title="Miffy miffy style大阪梅田店限定商品",
       startDate="2026-07-11", locationName="miffy style 大阪梅田店",
       sourceUrl="https://www.kiddyland.co.jp/event/miffy_osaka20260711/"),
], today="2026-07-04")
check("Kiddy Land同日活動已有campaign→單品頁不另列",
      [e["sourceUrl"] for e in same_day_kiddy],
      [
          "https://www.kiddyland.co.jp/event/miffy_nove202607/",
          "https://www.kiddyland.co.jp/event/miffy_osaka20260711/",
      ])
aged_kiddy_campaign = official_sources._drop_same_day_kiddy_product_details([
    ev(brand="miffy", type="campaign", title="Miffy miffy style 各店ノベルティデイ",
       startDate="2026-09-05", locationName="miffy style 各店＋キデイランド対象店"),
    ev(brand="miffy", type="new_product", title="Miffy miffy style限定 ハロウィンアイテム",
       startDate="2026-09-05", locationName="miffy style 各店"),
], today="2026-10-13")
check("Kiddy campaign過期後不再壓掉仍在60日內的店頭新品",
      [e["type"] for e in aged_kiddy_campaign],
      ["campaign", "new_product"])
check("Kiddy Land手帕單品頁→不收",
      official_sources._kiddy_is_out_of_scope_product(
          "2026年10月10日(土)発売予定!miffy style限定 フェイラーハンカチ"),
      True)
check("Kiddy Land混有運動衫的單品頁→不收",
      official_sources._kiddy_is_out_of_scope_product(
          "miffy style限定 ふわふわコートミッフィーぬいぐるみ&トレーナー"),
      True)
check("Kiddy Land一般吊飾單品頁→不收",
      official_sources._kiddy_is_out_of_scope_product(
          "miffy style限定 ブルーナボンボンぷっくりチャーム"),
      True)
check("Kiddy Land具明確會場的快閃仍可收",
      official_sources._kiddy_is_out_of_scope_product(
          "Miffy アパレル POP UP SHOP in 有楽町"),
      False)

sample_chiikawa_popups = (
    "[ちいかわPOP UP STORE 高崎髙島屋](https://chiikawa-info.jp/p26/pus_tkst/index.html) "
    "2099年7月29日(水)～8月17日(月) 高崎髙島屋 6階 催会場\n"
    "[ちいかわPOP UP STORE イオンモールむさし村山]"
    "(https://chiikawa-info.jp/p26/pus_amsm/index.html) "
    "2099年7月24日(金)～8月11日(火祝) イオンモールむさし村山 1F センターコート\n"
    "[ちいかわPOP UP STORE イオンモール太田](https://chiikawa-info.jp/p26/pus_aota/index.html) "
    "2099年7月17日(金)～8月2日(日) イオンモール太田 ウエストモール1F 無印良品前\n"
    "[ちいかわPOP UP STORE イオンモール高岡](https://chiikawa-info.jp/p26/pus_atko/index.html) "
    "2099年7月10日(金)～7月26日(日) イオンモール高岡 東館1F セントラルコート"
)
popup_events = official_sources._chiikawa_popup_events_from_text(
    sample_chiikawa_popups, correct_city=scrape.correct_city, today="2026-07-01")
check("吉伊卡哇官方POP UP總表新增場次解析",
      [(e["city"], e["startDate"], e["endDate"]) for e in popup_events],
      [("Gunma", "2099-07-29", "2099-08-17"),
       ("Tokyo", "2099-07-24", "2099-08-11"),
       ("Gunma", "2099-07-17", "2099-08-02"),
       ("Toyama", "2099-07-10", "2099-07-26")])

extended_popup = official_sources._chiikawa_popup_events_from_text(
    "[ちいかわPOP UP STORE 0%NAHA]"
    "(https://chiikawa-info.jp/p26/pus_naha/index.html) "
    "2026年8月13日(木)～2027年2月14日(日) プチミーII 2階 0%NAHA",
    correct_city=scrape.correct_city,
    today="2026-09-25",
)
check("吉伊卡哇官方跨年延長場次保留完整結束年份",
      [(e["city"], e["startDate"], e["endDate"]) for e in extended_popup],
      [("Okinawa", "2026-08-13", "2027-02-14")])

sample_otaru_info = (
    "### [ちいかわベビーカステラ](https://www.chiikawamogumogu.jp/stores/castella/) "
    "2026年7月18日(土)～ ちいかわもぐもぐ本舗 小樽店にオープン！"
)
sample_otaru_shop = (
    "ちいかわベビーカステラは店内で焼き上げたふわふわベビーカステラや"
    "ここだけのオリジナルグッズが楽しめるテイクアウトショップです。"
    "現在、ご入店には事前予約が必要となります。住所：北海道小樽市堺町6-1"
)
otaru = official_sources._chiikawa_otaru_castella_event(
    sample_otaru_info, sample_otaru_shop, correct_city=scrape.correct_city)
check("吉伊卡哇小樽ベビーカステラ店鋪情報解析",
      (otaru["type"], otaru["city"], otaru["startDate"], otaru["endDate"],
       otaru["needReservation"], otaru["hasLimitedGoods"], otaru["sourceUrl"]),
      ("store", "Hokkaido", "2026-07-18", "", True, True,
       "https://www.chiikawamogumogu.jp/stores/castella/"))
sample_otaru_info_html = (
    '<main><p>ちいかわベビーカステラ 2026年7月18日(土)～ '
    'ちいかわもぐもぐ本舗 小樽店にオープン！</p></main>'
)
sample_otaru_shop_html = (
    '<main><p>ちいかわベビーカステラ</p><p>オリジナルグッズ</p>'
    '<p>住所：北海道小樽市堺町6-1</p></main>'
)
otaru_html = official_sources._chiikawa_otaru_castella_event(
    official_sources._visible_text(sample_otaru_info_html),
    official_sources._visible_text(sample_otaru_shop_html),
    correct_city=scrape.correct_city,
)
check("吉伊卡哇小樽原站HTML可見文字解析",
      (otaru_html["city"], otaru_html["startDate"]),
      ("Hokkaido", "2026-07-18"))

sample_pokemon_popup_html = (
    '<table><tr><td>2099年6月5日（金）〜7月22日（水）</td>'
    '<td><b>兵庫県・イオンモール神戸北<br></b>専門店街3階 イオンホール</td></tr>'
    '<tr><td>2026年6月12日（金）〜8月31日（月）</td>'
    '<td><strong>愛媛県・イオンモール今治新都市<br></strong>2階 イオンホール</td>'
    '</tr></table>'
)
pokemon_popup_html_events, pokemon_popup_html_rows = (
    official_sources._pokemon_popup_events_from_text(
        sample_pokemon_popup_html,
        correct_city=scrape.correct_city,
        today="2099-06-01",
    )
)
check("寶可夢出張所原站HTML表格列可解析", pokemon_popup_html_rows, 2)
check("寶可夢出張所HTML只保留現行場次",
      [(e["city"], e["locationName"], e["startDate"], e["endDate"])
       for e in pokemon_popup_html_events],
      [("Hyogo", "イオンモール神戸北 専門店街3階 イオンホール",
        "2099-06-05", "2099-07-22")])
pokemon_aeon_popup_cards = [
    ("2026年10月23日(金)～2026年12月20日(日)", "茨城県", "イオンモール水戸内原", "2F イオンホール"),
    ("2026年10月30日(金)～2026年12月26日(土)", "宮崎県", "イオンモール宮崎", "2F イオンホール"),
    ("2026年11月13日(金)～2026年1月11日(月・祝)", "奈良県", "イオンモール大和郡山", "2F イオンホール"),
    ("2026年12月18日(金)～2027年1月31日(日)", "群馬県", "イオンモール高崎", "専門店街2Fイオンホール"),
    ("2026年11月13日(金)～2026年1月11日(月・祝)", "奈良県", "イオンモール未確認", "2F イオンホール"),
]
pokemon_aeon_popup_html = '<section class="p-branch__inner-mall">' + ''.join(
    f'<div class="item"><dl><dt>期 間</dt><dd>{period}</dd></dl><dl><dt>実施店舗</dt>'
    f'<dd><span class="pref">{pref}</span><span class="mall"><a href="https://www.aeonmall.com/">'
    f'{mall}</a></span>{floor}</dd></dl></div>'
    for period, pref, mall, floor in pokemon_aeon_popup_cards
) + '</section>'
with mock.patch.object(official_sources, "_page_text", return_value=pokemon_aeon_popup_html) as pokemon_aeon_fetch, \
        mock.patch.object(official_sources, "_today_iso", return_value="2026-12-16"):
    pokemon_aeon_scheduled = official_sources.fetch_pokemon_popups(correct_city=scrape.correct_city)
    check("每日寶可夢出張所讀取 AEON 官方排程", pokemon_aeon_fetch.call_args.args,
          (official_sources._POKE_AEON_SCHED,))
check("AEON 官方出張所四站保留真實日期與店家公告", [
    (row["id"], row["city"], row["startDate"], row["endDate"], row["sourceType"])
    for row in pokemon_aeon_scheduled
], [
    ("po-159739", "Ibaraki", "2026-10-23", "2026-12-20", "official_site"),
    ("po-5698bc", "Miyazaki", "2026-10-30", "2026-12-26", "official_site"),
    ("po-b5db9c", "Nara", "2026-11-13", "2027-01-11", "official_site"),
    ("po-63e742", "Gunma", "2026-12-18", "2027-01-31", "official_site"),
])
check("AEON 四站保留可驗證的繁中欄位和唯一來源", (
    [display_zh.event_display_errors(display_zh.apply_event_display(row)) for row in pokemon_aeon_scheduled],
    len({row["sourceUrl"] for row in pokemon_aeon_scheduled}),
), ([[], [], [], []], 4))
aeon_approved, aeon_pending = pokemon_aeon_scheduled[-1], pokemon_aeon_scheduled[-2]
independent_popup = dict(aeon_approved, id="po-independent", sourceUrl="https://example.com/venue/popup")
old_duplicate = dict(aeon_approved, id="po-old-duplicate")
check("AEON 排程更新保留其他會場與等待繁中翻譯的舊版",
      [row["id"] for row in scrape.replace_pokemon_popups(
          [independent_popup, aeon_pending, old_duplicate], [aeon_approved],
          {aeon_pending["id"]}, {aeon_pending["sourceUrl"]},
      )], ["po-independent", aeon_pending["id"], aeon_approved["id"]])
sample_movie_popup = (
    "[イオンモール新潟亀田インター 1F スカイコート](https://www.aeon.jp/sc/niigatakameda-inter/) "
    "2099年7月10日(金)～7月20日(月祝) "
    "華山1914文創園區 藝術西街 2026年7月10日(金)～8月30日(日) "
    "[イオンモールKYOTO Sakura館1階 センターコート](https://kyoto.aeonmall.com/) "
    "2026年8月21日(金)～9月6日(日)"
)
movie_events = official_sources._chiikawa_movie_popup_events_from_text(
    sample_movie_popup, correct_city=scrape.correct_city, today="2026-07-01")
check("電影吉伊卡哇 POP UP 多會場解析數量",
      len(movie_events), 3)
check("電影吉伊卡哇 POP UP 解析城市與國家",
      [(e["city"], e["country"], e["startDate"], e["endDate"]) for e in movie_events],
      [("Niigata", "JP", "2099-07-10", "2099-07-20"),
       ("Kyoto", "JP", "2026-08-21", "2026-09-06"),
       ("Taipei", "TW", "2026-07-10", "2026-08-30")])
check("電影吉伊卡哇 POP UP 每場 sourceUrl 不共用",
      len({e["sourceUrl"] for e in movie_events}), 3)
sample_movie_popup_html = (
    '<table><tr><td><a href="https://www.hawaiians.co.jp/">'
    'スパリゾート ハワイアンズ ビッグアロハ2階 特設会場</a><br>'
    '<span>2026年7月17日(金)～9月27日(日)</span></td>'
    '<td><a href="https://www.aeon.jp/">イオンモール広島府中 1F</a><br>'
    '<span>2026年8月21日(金)～9月6日(日)</span></td></tr></table>'
)
movie_html_events = official_sources._chiikawa_movie_popup_events_from_text(
    sample_movie_popup_html, correct_city=scrape.correct_city, today="2026-09-13")
check("電影吉伊卡哇官方HTML表格只保留現行場次",
      [(e["locationName"], e["startDate"], e["endDate"]) for e in movie_html_events],
      [("スパリゾート ハワイアンズ ビッグアロハ2階 特設会場",
        "2026-07-17", "2026-09-27")])
expired_movie_audit = audit_chiikawa_subpages.audit_links(
    [audit_chiikawa_subpages.ChiikawaLink(
        "https://chiikawa-info.jp/p26/mck_scpus/index.html",
        "映画ちいかわ 人魚の島のひみつ POP UP STORE")],
    details_by_url={
        "https://chiikawa-info.jp/p26/mck_scpus/index.html": sample_movie_popup_html,
    },
    today="2026-10-13",
)
check("電影吉伊卡哇多會場頁僅在全部明確過期後忽略",
      (expired_movie_audit[0].status, expired_movie_audit[0].reason),
      ("ignored", "all structured official venue schedules ended by 2026-09-27"))
sample_movie_goods = (
    "映画ちいかわ POPUP in TOHOシネマズ "
    "＜2026年7月10日(金)～8月31日(月)＞ "
    "TOHOシネマズ南大沢 TOHOシネマズ仙台 "
    "フジテレビ グッズ取扱い店舗 "
    "＜2026年7月25日(土)～8月23日(日)＞ "
    "お台場ファンライジング ちいかわお台場商店 22階店 "
    "お台場ファンライジング ちいかわお台場商店 1階フジテレビ モール店"
)
movie_goods = official_sources._chiikawa_movie_goods_events_from_text(
    sample_movie_goods, correct_city=scrape.correct_city, today="2026-07-01")
check("電影吉伊卡哇グッズ取扱店 高信心區塊解析數量",
      len(movie_goods), 2)
check("電影吉伊卡哇グッズ取扱店 解析類型城市日期",
      [(e["type"], e["city"], e["startDate"], e["endDate"]) for e in movie_goods],
      [("new_product", "", "2026-07-10", "2026-08-31"),
       ("new_product", "Tokyo", "2026-07-25", "2026-08-23")])
check("電影吉伊卡哇グッズ取扱店 sourceUrl 不共用",
      len({e["sourceUrl"] for e in movie_goods}), 2)
movie_goods_after_fuji = official_sources._chiikawa_movie_goods_events_from_text(
    sample_movie_goods, correct_city=scrape.correct_city, today="2026-08-24")
check("電影吉伊卡哇グッズ取扱店 過期場次依指定日期排除",
      [(e["startDate"], e["endDate"]) for e in movie_goods_after_fuji],
      [("2026-07-10", "2026-08-31")])

# ── agent_verify_candidates ─────────────────────────────────────────────────
print("\n[agent_verify_candidates] 每日驗證候選")
check("官方候選網域允許真正子網域",
      agent_verify_candidates.has_domain(
          "https://shop.pokemon.co.jp/event", ("pokemon.co.jp",)),
      True)
check("官方候選網域拒絕名稱偽裝",
      agent_verify_candidates.has_domain(
          "https://pokemon.co.jp.example.com/event", ("pokemon.co.jp",)),
      False)
check("結構化官方活動缺 endDate→仍進候選",
      "structured_activity_missing_endDate" in agent_verify_candidates.verification_reasons(
          ev(type="campaign", sourceType="official_site",
             sourceUrl="https://www.kiddyland.co.jp/event/miffystyle_birthday2026/",
             startDate="2026-06-06", endDate="")),
      True)
check("結構化官方活動日期完整→略過",
      agent_verify_candidates.verification_reasons(
          ev(type="campaign", sourceType="official_site",
             sourceUrl="https://www.kiddyland.co.jp/event/miffystyle_birthday2026/",
             startDate="2026-06-06", endDate="2026-06-30")),
      [])
check("oneheart65 出張所日期完整→略過",
      agent_verify_candidates.verification_reasons(
          ev(brand="pokemon", type="popup", sourceType="official_social",
             sourceUrl="https://oneheart65.net/pokemoncenterbranch_schedule_2/",
             startDate="2026-06-05", endDate="2026-07-22")),
      [])
check("吉伊卡哇もぐもぐ本舗常設店無 endDate→略過",
      agent_verify_candidates.verification_reasons(
          ev(brand="chiikawa", type="store", sourceType="official_site",
             sourceUrl="https://www.chiikawamogumogu.jp/stores/castella/",
             startDate="2026-07-18", endDate="")),
      [])
check("可信日期來源 campaign 日期完整→不因 campaign_type 進候選",
      agent_verify_candidates.verification_reasons(
          ev(brand="chiikawa", type="campaign", sourceType="official_social",
             sourceUrl="https://www.tokyo-skytree.jp/press/post/712/",
             locationName="東京スカイツリー",
             startDate="2026-07-10", endDate="2026-10-31")),
      [])
product_reasons = agent_verify_candidates.verification_reasons(
    ev(brand="pokemon", type="new_product", sourceType="official_social",
       sourceUrl="https://www.nownews.com/news/test",
       title="台灣寶可夢中心新商品",
       locationName="台灣寶可夢中心",
       startDate="2026-06-27", endDate=""))
check("新品開賣無 endDate→不標 missing_endDate",
      "missing_endDate" in product_reasons,
      False)
check("已確認過的非官方 event id→候選器可跳過",
      agent_verify_candidates.is_reviewed_candidate(
          ev(id="po-confirmed"),
          ["untrusted_date_domain:nownews.com", "generic_title"],
          {"po-confirmed"}),
      True)
check("已確認過的官方送完為止 event id→候選器可跳過",
      agent_verify_candidates.is_reviewed_candidate(
          ev(id="mi-confirmed"),
          ["missing_endDate", "structured_activity_missing_endDate", "campaign_type"],
          {"mi-confirmed"}),
      True)
check("已確認過且開幕日未定的常設店→候選器可跳過",
      agent_verify_candidates.is_reviewed_candidate(
          ev(id="reviewed-store", type="store"),
          ["missing_dates", "missing_endDate"],
          {"reviewed-store"}),
      True)

# ── source_reputation ────────────────────────────────────────────────────────
print("\n[source_reputation] source trust memory")
check("NOWnews domain identity",
      source_reputation.source_identity("https://www.nownews.com/news/6811629")["id"],
      "domain:nownews.com")
check("Instagram handle identity",
      source_reputation.source_identity("https://www.instagram.com/pokemon_taiwan/p/ABC123/")["id"],
      "instagram:pokemon_taiwan")
check("Instagram post URL can use title handle",
      source_reputation.source_identity("https://www.instagram.com/p/ABC123/", "@pokemon_taiwan announcement")["id"],
      "instagram:pokemon_taiwan")
check("Threads handle identity",
      source_reputation.source_identity("https://www.threads.net/@kawaii_news/post/ABC123")["id"],
      "threads:kawaii_news")
rep_data = source_reputation.new_reputation_data()
for idx in range(3):
    source_reputation.record_outcome(
        rep_data,
        url="https://example-verification.invalid/post",
        outcome="confirmed",
        brand="pokemon",
        event_type="new_product",
        country="TW",
        event_id=f"po-test-{idx}",
        evidence_count=2,
    )
rep_summary = source_reputation.summarize_source(rep_data, ev(
    brand="pokemon", type="new_product", country="TW",
    sourceUrl="https://example-verification.invalid/post"))
check("Repeated confirmations promote source", rep_summary["tier"], "trusted")
placeholder_summary = source_reputation.summarize_source(
    rep_data, ev(sourceUrl="https://www.google.com/search?q=Pokemon+Center"))
placeholder_policy = source_reputation.evidence_policy(
    placeholder_summary, trusted_date_source=False, structured_source=False)
check("Google placeholder must be replaced", placeholder_policy["label"], "find stable source")
candidates = agent_verify_candidates.build_candidates([
    ev(brand="pokemon", type="new_product", country="TW",
       sourceUrl="https://untracked-source.invalid/post",
       startDate="2026-06-13", endDate="",
       locationName="Pokemon Center TAIPEI")
])
check("Candidate includes evidence requirement", candidates[0]["minIndependentSources"], 2)

# ── extract_dates ─────────────────────────────────────────────────────────────
print("\n[extract_dates] 日期區間擷取")
check("日文範圍含年", scrape.extract_dates("2026年5月27日（水）〜6月14日（日）", is_html=False),
      ("2026-05-27", "2026-06-14"))
check("中文至/到（只結束日）",
      scrape.extract_dates("即日起至6月8日", ref_year=2026, is_html=False),
      ("", "2026-06-08"))
check("日文から/まで範圍",
      scrape.extract_dates("2026年7月11日（土）から 7月28日（火）まで、松坂屋静岡店にて開催", ref_year=2026, is_html=False),
      ("2026-07-11", "2026-07-28"))
check("中文星期括號活動期間",
      scrape.extract_dates("【百變怪抱枕獲得方式】活動期間：6/16（二）-7/27（一）", ref_year=2026, is_html=False),
      ("2026-06-16", "2026-07-27"))
label_event = ev(startDate="2026-06-16", endDate="")
label_changed = scrape.apply_labeled_extracted_dates(
    label_event,
    "【寶可夢卡牌特典卡包獲得方式】活動期間：6/16（二）-7/27（一）",
    ref_year=2026,
    is_html=False,
)
check("非可信來源明確活動期間可補 endDate", (label_changed, label_event["endDate"]),
      (True, "2026-07-27"))
mismatch_event = ev(startDate="2026-06-17", endDate="")
mismatch_changed = scrape.apply_labeled_extracted_dates(
    mismatch_event,
    "活動期間：6/16（二）-7/27（一）",
    ref_year=2026,
    is_html=False,
)
check("活動期間起日不符時不可硬補", (mismatch_changed, mismatch_event["endDate"]),
      (False, ""))
check("台灣寶可夢官方商品店頭發售日",
      official_sources._tw_store_sale_date("即將於3月14日(六)在Pokémon Center TAIPEI登場！", "2026-02-27"),
      "2026-03-14")
tw_popup = official_sources._tw_partner_popup_event(
    {
        "title": "≪K.UNO × U-TREASURE POP UP Promotion≫開展！",
        "url": "https://tw.portal-pokemon.com/goods/post-5267/",
    },
    "≪K.UNO × U-TREASURE POP UP Promotion≫ ＜活動期間＞2026年2月1日(日)～2026年12月31日(四) "
    "＜活動店鋪＞ ・K.UNO台北忠孝旗艦店 ・K.UNO新光三越南西店 ・K.UNO新光三越台南新天地西門店",
    correct_city=scrape.correct_city,
    today="2026-02-01",
)
check("台灣寶可夢官方 K.UNO POP UP 解析",
      (tw_popup["id"], tw_popup["type"], tw_popup["country"], tw_popup["startDate"],
       tw_popup["endDate"], tw_popup["hasLimitedGoods"], tw_popup["sourceUrl"]),
      ("po-e4c3bc", "popup", "TW", "2026-02-01", "2026-12-31", True,
       "https://tw.portal-pokemon.com/goods/post-5267/"))
sample_tw_next = (
    r'\"item\":{\"postId\":5937,\"slug\":\"post-5937\",\"region\":\"TAIWAN\",'
    r'\"model\":\"GOODS\",\"title\":\"克萊希寶可夢系列2026・全新上市\",'
    r'\"startDateTime\":\"2026-06-05T04:00:00.000Z\",'
    r'\"category\":{\"categoryName\":\"衣服、飾品類\"}}'
)
check("台灣寶可夢官方 Next.js 商品列表解析",
      official_sources._tw_goods_entries_from_next_html(sample_tw_next),
      [{
          "url": "https://tw.portal-pokemon.com/goods/post-5937/",
          "title": "克萊希寶可夢系列2026・全新上市",
          "category": "衣服、飾品類",
          "published": "2026-06-05",
      }])
pokemon_cafe = official_sources._pokemon_cafe_tokyo_renewal_event_from_text(
    "2026.05.29 ポケモンカフェのメニューやショーが新しくなるよ！"
    "「ポケモンカフェ TOKYO」は、店内がリニューアル！ "
    "6月17日（水）、ポケモンカフェのメニューやショーが新しくなるよ！",
    "https://www.pokemon-cafe.jp/ja/cafe/news/260529_3377.html",
    correct_city=scrape.correct_city,
)
check("Pokémon Cafe TOKYO 日本橋翻新公告解析",
      (pokemon_cafe["id"], pokemon_cafe["type"], pokemon_cafe["city"],
       pokemon_cafe["startDate"], pokemon_cafe["endDate"], pokemon_cafe["needReservation"]),
      ("po-d0b8f9", "store", "Tokyo", "2026-06-17", "", True))
pokemon_latte = official_sources._pokemon_cafe_latte_event_from_text(
    "2026.07.03 「選べるポケモンラテ」に、メルタンとメルメタルが仲間入り！"
    "7月17日（金）、ポケモンカフェの「選べるポケモンラテ」に、メルタンとメルメタルが仲間入り！"
    "商品詳細 選べるポケモンラテ 販売店舗 ポケモンカフェ TOKYO ポケモンカフェ OSAKA 発売日 7月17日（金）",
    "https://www.pokemon-cafe.jp/ja/cafe/news/260703_3439.html",
    correct_city=scrape.correct_city,
)
check("Pokémon Cafe 選べるポケモンラテ新拉花解析",
      (pokemon_latte["id"], pokemon_latte["type"], pokemon_latte["locationName"],
       pokemon_latte["startDate"], pokemon_latte["endDate"], pokemon_latte["needReservation"]),
      ("po-4090c2", "cafe", "Pokémon Cafe TOKYO / OSAKA", "2026-07-17", "", True))
pikachu_sweets_html = (
    "<h3>ポケモン30周年の記念メニュー！ショートケーキサンドとチョコレートフラッペが新登場！</h3>"
    "<p>2026.10.23</p><p>ピカチュウのショートケーキサンド　1,200円（税込）</p>"
    "<p>イーブイの濃厚ショコラフラッペ　1,200円（税込）</p>"
    "<p>ゲットラテ1杯をセットで注文すると、ステッカーを1枚プレゼント！</p>"
    "<p>ステッカーは、なくなり次第終了となります。</p>"
    "<table><tr><th>販売店舗</th><td>ピカチュウスイーツ by ポケモンカフェ</td></tr>"
    "<tr><th>販売期間</th><td>2026年11月5日（木）〜2026年12月31日（木）</td></tr></table>"
    "<p>予約なくご利用いただけます。持ち帰りはご遠慮いただいております。</p>"
)
pikachu_sweets_text = official_sources._visible_text(pikachu_sweets_html)
pikachu_sweets_url = official_sources._PIKACHU_SWEETS_ANNIVERSARY
pikachu_sweets_parser = official_sources._pikachu_sweets_anniversary_event_from_text
with mock.patch.object(official_sources, "fetch_html", return_value=pikachu_sweets_html):
    with mock.patch.object(official_sources, "_today_iso", return_value="2026-12-31"):
        sweets_events = official_sources.fetch_pokemon_cafe_events(correct_city=scrape.correct_city)
check("皮卡丘甜點解析販售期間及免預約與限定贈品，最後販售日仍生效",
      [(ev["id"], ev["city"], ev["startDate"], ev["endDate"],
        ev["needReservation"], ev["hasLimitedGoods"]) for ev in sweets_events],
      [("po-479033", "Tokyo", "2026-11-05", "2026-12-31", False, True)])
check("皮卡丘甜點官方繁中顯示通過來源指紋",
      [display_zh.event_display_errors(display_zh.apply_event_display(ev)) for ev in sweets_events],
      [[]])
check("皮卡丘甜點活動逾期不回傳",
      pikachu_sweets_parser(pikachu_sweets_text, pikachu_sweets_url, today="2027-01-01"), None)
check("皮卡丘甜點缺販售期間不採公告日",
      pikachu_sweets_parser(pikachu_sweets_text.replace("販売期間", "公開日"),
                            pikachu_sweets_url, today="2026-12-31"), None)
pokemon_height_survey = official_sources._pokemon_center_height_survey_event_from_text(
    "公開日：2026-09-14 ポケモンセンタートウキョーベイ "
    "9 月 18 日（金）～ 9 月 27 日（日）、ららぽーとTOKYO-BAY館内で"
    "『ポケモンたかさ調査隊』を開催。全問正解でオリジナルステッカーをプレゼント。",
    official_sources._POKEMON_CENTER_HEIGHT_SURVEY,
    correct_city=scrape.correct_city,
    today="2026-09-25",
)
check("Pokémon Center TOKYO-BAY身高調查隊官方活動解析",
      (pokemon_height_survey["type"], pokemon_height_survey["city"],
       pokemon_height_survey["startDate"], pokemon_height_survey["endDate"],
       pokemon_height_survey["hasLimitedGoods"]),
      ("campaign", "Chiba", "2026-09-18", "2026-09-27", True))

with mock.patch.object(official_sources, "fetch_html", return_value=""):
    try:
        official_sources.fetch_pokemon_cafe_events()
        cafe_fetch_failure_blocked = False
    except RuntimeError:
        cafe_fetch_failure_blocked = True
check("Pokémon Cafe部分抓取失敗不可當成官方撤下", cafe_fetch_failure_blocked, True)

with mock.patch.object(official_sources, "_page_text", return_value=""):
    try:
        official_sources.fetch_pokemon_popups()
        popup_fetch_failure_blocked = False
    except RuntimeError:
        popup_fetch_failure_blocked = True
check("寶可夢期間限定店抓取失敗不可回傳權威空清單", popup_fetch_failure_blocked, True)

with mock.patch.object(official_sources, "fetch_html", return_value=""):
    try:
        official_sources._tw_goods_entries(max_pages=1)
        tw_list_failure_blocked = False
    except RuntimeError:
        tw_list_failure_blocked = True
check("台灣寶可夢商品列表抓取失敗不可回傳部分清單", tw_list_failure_blocked, True)

tw_detail_entry = {
    "url": "https://tw.portal-pokemon.com/goods/post-test/",
    "title": "實體門市新品",
    "category": "玩具、玩偶、模型類",
    "published": "2026-11-20",
}
with (
    mock.patch.object(official_sources, "_tw_goods_entries", return_value=[tw_detail_entry]),
    mock.patch.object(official_sources, "fetch_html", return_value=""),
):
    try:
        official_sources.fetch_pokemon_tw_goods(max_pages=1)
        tw_detail_failure_blocked = False
    except RuntimeError:
        tw_detail_failure_blocked = True
check("台灣寶可夢商品單頁抓取失敗不可刪除既有資料", tw_detail_failure_blocked, True)

tw_maintenance_window = "2026年12月25日（五）上午10點～2027年1月5日（二）上午10點（UTC+9）"
tw_maintenance_html = (
    "<title>寶可夢官方網站</title><main>"
    f"<p>寶可夢官方網站預計於{tw_maintenance_window}期間暫時關閉。</p></main>"
)
tw_maintenance_expected = f"台灣寶可夢官方網站公告暫時關閉：{tw_maintenance_window}"
with mock.patch.object(official_sources, "fetch_html", return_value=tw_maintenance_html):
    try:
        official_sources._tw_goods_entries(max_pages=1)
    except RuntimeError as exc:
        tw_goods_list_error = str(exc)
    else:
        tw_goods_list_error = ""
check("台灣寶可夢商品列表遇官方維護要保留來源錯誤與公告時間",
      tw_goods_list_error, tw_maintenance_expected)
with (
    mock.patch.object(official_sources, "_tw_goods_entries", return_value=[tw_detail_entry]),
    mock.patch.object(official_sources, "fetch_html", return_value=tw_maintenance_html),
):
    try:
        official_sources.fetch_pokemon_tw_goods(max_pages=1)
    except RuntimeError as exc:
        tw_goods_detail_error = str(exc)
    else:
        tw_goods_detail_error = ""
check("台灣寶可夢商品詳情遇維護不可當作下架",
      tw_goods_detail_error, tw_maintenance_expected)

# ── _is_past ──────────────────────────────────────────────────────────────────
print("\n[_is_past] 過期判定（含無結束日補洞）")
from datetime import datetime as _dt, timezone as _tz, timedelta as _td
def _iso_ago(days):  # 產生 N 天前的 ISO 日期
    return (_dt.now(_tz.utc) - _td(days=days)).strftime("%Y-%m-%d")
check("結束日已過→past", scrape._is_past(ev(endDate="2000-01-01")), True)
check("結束日未到→不past", scrape._is_past(ev(endDate=_iso_ago(-30))), False)
check("活動型無結束日+起始40天前→past",
      scrape._is_past(ev(type="popup", startDate=_iso_ago(40))), True)
check("活動型無結束日+起始10天前→不past",
      scrape._is_past(ev(type="popup", startDate=_iso_ago(10))), False)
check("活動型完全無日期→past（無法確認現行）",
      scrape._is_past(ev(type="cafe")), True)
check("商品型完全無日期→past",
      scrape._is_past(ev(type="new_product")), True)
check("商品型起始40天前→不past（<60）",
      scrape._is_past(ev(type="new_product", startDate=_iso_ago(40))), False)
check("商品型起始70天前→past（>60）",
      scrape._is_past(ev(type="new_product", startDate=_iso_ago(70))), True)
check("未來活動→不past",
      scrape._is_past(ev(type="popup", startDate=_iso_ago(-15))), False)
check("常設store無日期→不past",
      scrape._is_past(ev(type="store")), False)

# ── dedup_events ──────────────────────────────────────────────────────────────
print("\n[dedup_events] 去重")

# 鐵則1：同來源 URL 但不同城市（巡迴排程頁）= 不同活動，不可併
url = "https://oneheart65.net/pokemoncenterbranch_schedule_2/"
out, _ = scrape.dedup_events([
    ev(brand="pokemon", title="Pokemon Center 出張所 in イオンモール羽生", city="Saitama",
       startDate="2026-06-19", endDate="2026-08-22",
       locationName="イオンモール羽生", sourceUrl=url),
    ev(brand="pokemon", title="Pokemon Center 出張所 in イオンモール今治新都市", city="Ehime",
       startDate="2026-06-12", endDate="2026-08-31",
       locationName="イオンモール今治新都市", sourceUrl=url),
])
check("不同城市同URL→不併（2筆）", len(out), 2)

# 鐵則2：同城同館、一邊 dateless = 同活動的較不完整版本，應併
out, _ = scrape.dedup_events([
    ev(brand="chiikawa", title="吉伊卡哇 POP UP STORE キャナルシティオーパ", city="Fukuoka",
       startDate="2026-05-16", endDate="2026-06-28",
       locationName="キャナルシティオーパ センターウォークB1F"),
    ev(brand="chiikawa", title="吉伊卡哇快閃 キャナルシティ", city="Fukuoka",
       locationName="キャナルシティオーパ"),
])
check("同城同館dateless→併（1筆）", len(out), 1)

# 目標案例（建議1）：同城＋同活動的多家媒體報導，靠 場館相似＋日期區間一致 應併成1
out, _ = scrape.dedup_events([
    ev(brand="sanrio", title="三麗鷗遊樂園快閃 高雄登場", city="Kaohsiung",
       startDate="2026-05-29", endDate="2026-06-30", locationName="高雄夢時代",
       sourceUrl="https://a.example/1"),
    ev(brand="sanrio", title="三麗鷗遊樂園主題店快閃高雄 近40款新品", city="Kaohsiung",
       startDate="2026-05-29", endDate="2026-06-30", locationName="統一夢時代",
       sourceUrl="https://b.example/2"),
    ev(brand="sanrio", title="三麗鷗遊樂園快閃 高雄夢時代限定店", city="Kaohsiung",
       startDate="2026-05-29", endDate="2026-06-30", locationName="夢時代",
       sourceUrl="https://c.example/3"),
])
check("同城同活動3媒體→併（1筆）", len(out), 1)

# 一筆官方資料 city 空白、locationName 含活動標題時，仍應和同場館同檔期的 PR TIMES 合併
out, _ = scrape.dedup_events([
    ev(brand="miffy", title="Miffy 神戶港塔聯名主題咖啡廳", type="cafe", city="Hyogo",
       startDate="2026-07-30", endDate="2026-09-30",
       locationName="KOBE PORT TOWER×Dick Bruna TABLE in KOBE Waterfront",
       sourceType="official_social", sourceUrl="https://prtimes.jp/example"),
    ev(brand="miffy",
       title="Miffy KOBE PORT TOWER×Dick Bruna TABLE in KOBE Waterfront　「KOBE PORT TOWER×Dick Bruna TABLE in KOBE Waterfront」～Night Time～開催",
       type="cafe", city="", startDate="2026-07-30", endDate="2026-09-30",
       locationName="「KOBE PORT TOWER×Dick Bruna TABLE in KOBE Waterfront」～Night Time～開催",
       sourceType="official_site", sourceUrl="https://dickbruna.jp/news/202606/46792/"),
])
check("同場館同完整區間 city 缺漏→併（1筆）", len(out), 1)

out, _ = scrape.dedup_events([
    ev(id="mi-official-kobe", brand="miffy",
       title="Miffy 神戶港塔 Night Time 聯名活動", type="cafe", city="Hyogo",
       startDate="2026-07-30", endDate="2026-09-30",
       locationName="KOBE PORT TOWER×Dick Bruna TABLE in KOBE Waterfront",
       sourceType="official_site", sourceUrl="https://dickbruna.jp/news/202606/46792/"),
    ev(id="mi-media-kobe", brand="miffy",
       title="神戶港塔變身米飛兔主題", type="popup", city="Hyogo",
       startDate="2026-07-30", endDate="2026-09-30", locationName="神戶港塔",
       sourceTitle="神戸ポートタワーがまるごとミッフィーに グッズやフードを体験",
       sourceUrl="https://topics.smt.docomo.ne.jp/article/kisspress/region/kisspress-64774"),
])
check("Miffy神戶Waterfront官方頁與媒體體驗文去重",
      (len(out), out[0]["id"], out[0]["sourceType"]),
      (1, "mi-official-kobe", "official_site"))
check("Miffy神戶不同年度檔期不可誤併",
      scrape.strong_event_identity_key(ev(
          brand="miffy", title="神戶港塔米飛兔活動", type="popup", city="Hyogo",
          startDate="2027-07-30", locationName="神戶港塔"))
      == scrape.strong_event_identity_key(out[0]),
      False)

out, _ = scrape.dedup_events([
    ev(brand="miffy", title="Miffy生日與Flower Miffy淺草店7週年慶活動", type="campaign", city="Tokyo",
       startDate="2026-06-19", locationName="Flower Miffy 浅草店",
       summaryZh="為慶祝Miffy生日與淺草店7週年，將於6月19日起舉辦限定活動。",
       sourceType="official_social", sourceUrl="https://prtimes.jp/main/html/rd/p/000002086.000022901.html"),
    ev(brand="miffy", title="Miffy Flower Miffy バースデーキャンペーン", type="campaign", city="",
       startDate="2026-06-19",
       locationName="全国のフラワーミッフィー、フラワーミッフィーオンラインショップ",
       summaryZh="為慶祝 Miffy 生日與 Flower Miffy 浅草店 7 週年，Flower Miffy 全門市與線上商店推出生日活動。",
       sourceType="official_site", sourceUrl="https://dickbruna.jp/news/202606/46872/"),
])
check("Flower Miffy生日活動官方替換→併且保留全店官方頁",
      (len(out), out[0]["sourceType"], out[0].get("city", "")),
      (1, "official_site", ""))
flower_miffy_title = "Flower Miffy フラワーミッフィー バースデーキャンペーン開催"
check("Miffy官方Flower生日活動→顯示名稱正規化",
      official_sources._miffy_display_name(flower_miffy_title, flower_miffy_title),
      "Flower Miffy バースデーキャンペーン")
check("Miffy官方Flower生日活動→地點正規化",
      official_sources._miffy_venue_from_title(flower_miffy_title, flower_miffy_title),
      "全国のフラワーミッフィー、フラワーミッフィーオンラインショップ")

out, _ = scrape.dedup_events([
    ev(id="mi-official-tokyo", brand="miffy",
       title="miffy style東京駅店限定 駅長さんミッフィーぬいぐるみ&マスコット&チャーム",
       type="new_product", city="Tokyo", startDate="2026-07-04",
       locationName="miffy style 東京駅店",
       sourceType="official_site", sourceUrl="https://www.kiddyland.co.jp/event/miffy_tokyo20260704/"),
    ev(id="mi-asahi-tokyo", brand="miffy",
       title="東京車站限定！站長米飛兔新玩偶發售",
       type="new_product", city="Tokyo", startDate="2026-07-04",
       locationName="東京車站",
       sourceTitle="今回も買えるといいな【東京駅限定】駅長さんミッフィーの新作ぬいぐるみが7/4より発売。当日は購入制限も - 朝日新聞",
       sourceType="official_social", sourceUrl="https://www.asahi.com/and/w/article/16698474"),
])
check("Miffy東京駅店限定玩偶媒體重複→保留官方",
      (len(out), out[0]["id"], out[0]["sourceType"]),
      (1, "mi-official-tokyo", "official_site"))

out, _ = scrape.dedup_events([
    ev(id="mi-official-handwriting", brand="miffy",
       title="Miffy ミッフィーとつなぐ てがきのぬくもりフェア",
       type="campaign", startDate="2026-07-31", endDate="2026-08-31",
       locationName="全国のヴィレッジヴァンガード 197店舗",
       sourceType="official_site", sourceUrl="https://dickbruna.jp/news/202607/47530/"),
    ev(id="mi-prtimes-handwriting", brand="miffy",
       title="米飛兔手寫溫度快閃店",
       type="popup", city="Tokyo", startDate="2026-07-31", endDate="2026-08-31",
       locationName="ヴィレッジヴァンガード",
       sourceTitle="ヴィレッジヴァンガードで『ミッフィーとつなぐ てがきのぬくもりフェア』開催",
       sourceType="official_social", sourceUrl="https://prtimes.jp/example"),
])
check("Miffy手寫溫度活動跨媒體與錯誤城市仍去重",
      (len(out), out[0]["id"], out[0]["sourceType"]),
      (1, "mi-official-handwriting", "official_site"))

out, _ = scrape.dedup_events([
    ev(brand="miffy", title="Miffy ミッフィーzakkaフェスタ そごう横浜店",
       type="popup", city="Kanagawa", startDate="2026-08-01", endDate="2026-08-17",
       locationName="そごう横浜店"),
    ev(brand="miffy", title="Miffy DICK BRUNA STAND BY MIIA 神奈川・そごう横浜店",
       type="popup", city="Kanagawa", startDate="2026-08-01", endDate="2026-08-17",
       locationName="神奈川・そごう横浜店"),
])
check("同館同日但不同主題的Miffy活動不可合併", len(out), 2)
check("今日更新比對不可把同館同日不同主題視為替換",
      scrape.is_same_event_for_update_diff(out[0], out[1]),
      False)

out, _ = scrape.dedup_events([
    ev(brand="chiikawa", title="Chiikawa x 東京ばな奈 聯名環保袋組",
       type="new_product", city="Tokyo", startDate="2026-08-01",
       locationName="東京ばな奈ワールド"),
    ev(brand="chiikawa", title="吉伊卡哇 x 東京香蕉 聯名周邊",
       type="new_product", city="Tokyo", startDate="2026-08-01",
       locationName="東京香蕉",
       sourceTitle="ちいかわ×東京ばな奈 エコバッグセット"),
])
check("Chiikawa東京香蕉環保袋跨媒體去重", len(out), 1)

out, _ = scrape.dedup_events([
    ev(id="ch-lucua-pr", brand="chiikawa", title="全國初『ちいかわパークストア』",
       type="store", city="Osaka", locationName="LUCUA SOUTH 11F",
       sourceTitle="全国初『ちいかわパークストア』 LUCUA SOUTH 第2期、21ブランドを先行公開",
       sourceUrl="https://prtimes.jp/main/html/rd/p/000000231.000014414.html"),
    ev(id="ch-lucua-crank", brand="chiikawa", title="大阪ちいかわパーク官方商店開幕",
       type="store", city="Osaka", locationName="ちいかわパーク",
       sourceTitle="全国初「ちいかわパーク」公式ショップが大阪に誕生へ",
       sourceUrl="https://www.crank-in.net/trend/trip/189151"),
    ev(id="ch-lucua-yahoo", brand="chiikawa", title="LUCUA SOUTH chiikawa全國初店",
       type="store", city="Osaka", locationName="LUCUA OSAKA 新館 LUCUA SOUTH",
       sourceTitle="LUCUA SOUTH キャラゾーン ちいかわ全国初店舗",
       sourceUrl="https://news.yahoo.co.jp/example"),
])
check("Chiikawa Park Store三媒體公告合併為官方PR一筆",
      (len(out), out[0]["id"], out[0]["sourceUrl"]),
      (1, "ch-lucua-pr", "https://prtimes.jp/main/html/rd/p/000000231.000014414.html"))
check("Chiikawa Park Store不同城市不可誤併",
      scrape.strong_event_identity_key(ev(
          brand="chiikawa", title="ちいかわパークストア", type="store",
          city="Tokyo", locationName="東京"))
      == scrape.strong_event_identity_key(out[0]),
      False)

out, _ = scrape.dedup_events([
    ev(brand="pokemon", title="寶可夢 缶バッジコレクション〜ミアレ編〜登場",
       type="new_product", city="Tokyo", startDate="2026-08-01",
       locationName="ポケモンセンター"),
    ev(brand="pokemon", title="寶可夢中心 缶バッジコレクション ミアレ編 發售",
       type="new_product", city="Tokyo", startDate="2026-08-01",
       locationName="ポケモンセンター"),
])
check("Pokémonミアレ編徽章跨媒體去重", len(out), 1)

out, _ = scrape.dedup_events([
    ev(id="ch-official-haneda", brand="chiikawa",
       title="吉伊卡哇 POP UP STORE 羽田空港第1ターミナル",
       type="popup", startDate="2026-07-20", endDate="2026-08-17",
       locationName="羽田空港第1ターミナル 2F 出発ロビー HANEDA POPUP STORE",
       sourceType="official_site", sourceUrl="https://chiikawa-info.jp/p26/pus_hnds/index.html"),
    ev(id="ch-collabo-haneda", brand="chiikawa",
       title="吉伊卡哇快閃店與主題咖啡廳",
       type="popup", city="Tokyo", startDate="2026-07-20", endDate="2026-08-17",
       locationName="",
       sourceTitle="ちいかわ ポップアップストア in 東京 7月20日より開催! - コラボカフェ",
       sourceType="official_social", sourceUrl="https://collabo-cafe.com/events/collabo/chiikawa-popup-store-haneda-airport2026/"),
])
check("Chiikawa羽田官方與Collabo Cafe轉載→保留官方",
      (len(out), out[0]["id"], out[0]["sourceType"], out[0]["locationName"]),
      (1, "ch-official-haneda", "official_site", "羽田空港第1ターミナル 2F 出発ロビー HANEDA POPUP STORE"))
check("today_updates防呆：Miffy東京駅店媒體重複不可列新增",
      bool(data_lint.today_update_duplicate_errors([
          ev(id="mi-official-tokyo", brand="miffy",
             title="miffy style東京駅店限定 駅長さんミッフィーぬいぐるみ&マスコット&チャーム",
             type="new_product", city="Tokyo", startDate="2026-07-04",
             locationName="miffy style 東京駅店"),
          ev(id="mi-asahi-tokyo", brand="miffy",
             title="東京車站限定！站長米飛兔新玩偶發售",
             type="new_product", city="Tokyo", startDate="2026-07-04",
             locationName="東京車站",
             sourceTitle="今回も買えるといいな【東京駅限定】駅長さんミッフィーの新作ぬいぐるみが7/4より発売。当日は購入制限も - 朝日新聞"),
      ], ["mi-asahi-tokyo"])),
      True)
check("today_updates防呆：Chiikawa羽田轉載不可列新增",
      bool(data_lint.today_update_duplicate_errors([
          ev(id="ch-official-haneda", brand="chiikawa",
             title="吉伊卡哇 POP UP STORE 羽田空港第1ターミナル",
             type="popup", startDate="2026-07-20", endDate="2026-08-17",
             locationName="羽田空港第1ターミナル 2F 出発ロビー HANEDA POPUP STORE",
             sourceUrl="https://chiikawa-info.jp/p26/pus_hnds/index.html"),
          ev(id="ch-collabo-haneda", brand="chiikawa",
             title="吉伊卡哇快閃店與主題咖啡廳",
             type="popup", city="Tokyo", startDate="2026-07-20", endDate="2026-08-17",
             sourceTitle="ちいかわ ポップアップストア in 東京 7月20日より開催! - コラボカフェ",
             sourceUrl="https://collabo-cafe.com/events/collabo/chiikawa-popup-store-haneda-airport2026/"),
      ], ["ch-collabo-haneda"])),
      True)
check("today_updates防呆：currentEventCount與events.json不一致要報錯",
      data_lint.today_update_count_errors(
          [ev(id="a"), ev(id="b")],
          {"currentEventCount": 3, "newEventCount": 0},
          []),
      ["today_updates.json currentEventCount mismatch: expected 2, got 3"])
check("today_updates防呆：newEventCount與newEventIds不一致要報錯",
      data_lint.today_update_count_errors(
          [ev(id="a"), ev(id="b")],
          {"currentEventCount": 2, "newEventCount": 2},
          ["b"]),
      ["today_updates.json newEventCount mismatch: expected 1, got 2"])

out, _ = scrape.dedup_events([
    ev(brand="chiikawa", title="吉伊卡哇袋著走 台北快閃店", type="popup",
       city="Taipei", startDate="2026-05-22", endDate="2026-06-30",
       locationName="CHIIKAWA SHOP in TAIPEI 2F",
       sourceType="official_site",
       sourceUrl="https://chiikawa-info.jp/p26/chiikawa_pocket_taipei/index.html"),
    ev(brand="chiikawa", title="吉伊卡哇袋著走 台北快閃店", type="popup",
       city="Taipei", startDate="2026-05-22", locationName="台北快閃店",
       sourceType="official_social",
       sourceUrl="https://n.yam.com/Article/20260513924105"),
    ev(brand="chiikawa", title="吉伊卡哇袋著走快閃店", type="popup",
       city="Taipei", startDate="2026-05-22", locationName="SouNova 少女星",
       sourceType="official_social",
       sourceUrl="https://sounova.com/news/chiikawa-pocket-pop-up-store-in-taipei"),
])
check("Chiikawa袋著走台北媒體重複→保留官方完整資料",
      (len(out), out[0]["sourceType"], out[0]["endDate"]),
      (1, "official_site", "2026-06-30"))

out, _ = scrape.dedup_events([
    ev(brand="chiikawa", title="吉伊卡哇 CHIIKAWA DAYS 台北特展", type="popup",
       city="Taipei", startDate="2026-07-04", endDate="2026-09-27",
       locationName="華山1914文化創意產業園區 東2館",
       sourceUrl="https://supertaste.tvbs.com.tw/accessories/359723"),
    ev(brand="chiikawa", title="吉伊卡哇台北特展 CHIIKAWA DAYS", type="campaign",
       city="Taipei", startDate="2026-07-04", endDate="2026-09-27",
       locationName="台北",
       sourceUrl="https://www.4gamers.com.tw/news/detail/79182/chiikawa-days-taipei-2026-huashan1914"),
])
check("Chiikawa Days台北特展媒體重複→合併", len(out), 1)

check("更新差異：同來源不同城市仍是不同情報",
      scrape.is_same_event_for_update_diff(
          ev(brand="pokemon", title="Pokemon Center 出張所 in A", type="popup", city="Hyogo",
             startDate="2026-06-05", endDate="2026-07-22",
             locationName="イオンモール神戸北", sourceUrl="https://oneheart65.net/pokemoncenterbranch_schedule_2/"),
          ev(brand="pokemon", title="Pokemon Center 出張所 in B", type="popup", city="Ehime",
             startDate="2026-06-12", endDate="2026-08-31",
             locationName="イオンモール今治新都市", sourceUrl="https://oneheart65.net/pokemoncenterbranch_schedule_2/"),
      ),
      False)
check("更新差異：同標題但不同城市仍是新場次",
      scrape.is_same_event_for_update_diff(
          ev(brand="chiikawa", title="吉伊卡哇 POP UP STORE", type="popup", city="Tokyo",
             startDate="2026-09-01", endDate="2026-09-15",
             locationName="イオンモールむさし村山", sourceUrl="https://example.com/tokyo"),
          ev(brand="chiikawa", title="吉伊卡哇 POP UP STORE", type="popup", city="Aichi",
             startDate="2026-09-01", endDate="2026-09-15",
             locationName="イオンモール岡崎", sourceUrl="https://example.com/aichi"),
      ),
      False)
check("更新差異：同來源同城市但不同分店仍是新場次",
      scrape.is_same_event_for_update_diff(
          ev(brand="chiikawa", title="吉伊卡哇 POP UP STORE", type="popup", city="Aichi",
             startDate="2026-09-01", endDate="2026-09-15",
             locationName="イオンモール岡崎", sourceUrl="https://example.com/schedule"),
          ev(brand="chiikawa", title="吉伊卡哇 POP UP STORE", type="popup", city="Aichi",
             startDate="2026-09-01", endDate="2026-09-15",
             locationName="イオンモール大高", sourceUrl="https://example.com/schedule"),
      ),
      False)
kobe_diff = scrape.build_update_diff(
    [ev(id="old-kobe", brand="miffy", title="Miffy 神戶港塔聯名主題咖啡廳", type="cafe", city="Hyogo",
        startDate="2026-07-30", endDate="2026-09-30",
        locationName="KOBE PORT TOWER×Dick Bruna TABLE in KOBE Waterfront")],
    [
        ev(id="new-kobe", brand="miffy", title="Miffy 神戶港塔 Night Time 聯名活動", type="cafe", city="Hyogo",
           startDate="2026-07-30", endDate="2026-09-30",
           locationName="KOBE PORT TOWER×Dick Bruna TABLE in KOBE Waterfront"),
        ev(id="new-real", brand="miffy", title="Miffy 新活動", type="campaign", city="Tokyo",
           startDate="2026-08-01", endDate="2026-08-10", locationName="Flower Miffy"),
    ],
    date="2026-06-17",
    baseline_date="2026-06-16",
)
check("更新差異：同活動來源替換不算今日新增",
      (kobe_diff["newEventIds"], kobe_diff["countsByBrand"]["miffy"], kobe_diff["replacements"]),
      (["new-real"], 1, [{"from": "old-kobe", "to": "new-kobe"}]))
flower_diff = scrape.build_update_diff(
    [ev(id="old-flower", brand="miffy", title="Miffy生日與Flower Miffy淺草店7週年慶活動",
        type="campaign", city="Tokyo", startDate="2026-06-19",
        locationName="Flower Miffy 浅草店",
        summaryZh="為慶祝Miffy生日與淺草店7週年，將於6月19日起舉辦限定活動。")],
    [ev(id="new-flower", brand="miffy", title="Miffy Flower Miffy バースデーキャンペーン",
        type="campaign", city="", startDate="2026-06-19",
        locationName="全国のフラワーミッフィー、フラワーミッフィーオンラインショップ",
        summaryZh="為慶祝 Miffy 生日與 Flower Miffy 浅草店 7 週年，Flower Miffy 全門市與線上商店推出生日活動。")],
    date="2026-06-18",
    baseline_date="2026-06-17",
)
check("更新差異：Flower Miffy官方頁替換不算今日新增",
      (flower_diff["newEventIds"], flower_diff["countsByBrand"]["miffy"], flower_diff["replacements"]),
      ([], 0, [{"from": "old-flower", "to": "new-flower"}]))
chiikawa_diff = scrape.build_update_diff(
    [ev(id="old-pocket", brand="chiikawa", title="吉伊卡哇袋著走 台北快閃店",
        type="popup", city="Taipei", startDate="2026-05-22", endDate="2026-06-30",
        locationName="CHIIKAWA SHOP in TAIPEI 2F")],
    [ev(id="new-pocket", brand="chiikawa", title="吉伊卡哇袋著走快閃店",
        type="popup", city="Taipei", startDate="2026-05-22",
        locationName="SouNova 少女星",
        sourceUrl="https://sounova.com/news/chiikawa-pocket-pop-up-store-in-taipei")],
    date="2026-06-25",
    baseline_date="2026-06-24",
)
check("更新差異：Chiikawa台北重複媒體不算今日新增",
      (chiikawa_diff["newEventIds"], chiikawa_diff["countsByBrand"]["chiikawa"], chiikawa_diff["replacements"]),
      ([], 0, [{"from": "old-pocket", "to": "new-pocket"}]))

# 反例（建議1 不可誤殺）：同城同場館但「不同檔期」(日期區間差很多) = 不同活動，不可併
out, _ = scrape.dedup_events([
    ev(brand="chiikawa", title="吉伊卡哇 POP UP STORE 某百貨", city="Osaka",
       startDate="2026-05-01", endDate="2026-05-20", locationName="某百貨 5階",
       sourceUrl="https://a.example/x"),
    ev(brand="chiikawa", title="吉伊卡哇 POP UP STORE 某百貨", city="Osaka",
       startDate="2026-08-01", endDate="2026-08-20", locationName="某百貨 5階",
       sourceUrl="https://b.example/y"),
])
check("同館不同檔期→不併（2筆）", len(out), 2)

out, _ = scrape.dedup_events([
    ev(brand="miffy", title="Miffy 美術館に行こう！展", type="campaign", city="Kagoshima",
       startDate="2026-07-17", endDate="2026-08-30", locationName="鹿児島市立美術館",
       sourceUrl="https://dickbruna.jp/news/202606/46804/"),
    ev(brand="miffy", title="Miffy ミッフィーzakkaフェスタ", type="popup", city="Kagoshima",
       startDate="2026-07-17", endDate="2026-07-29", locationName="鹿児島・山形屋",
       sourceUrl="https://dickbruna.jp/news/202607/47282/"),
])
check("同品牌同城同日起日但明確不同場館→不併（2筆）", len(out), 2)

# 連鎖/各店販售點不能只靠 locationName 去重：同一家寶可夢中心可能連續推出不同新品
out, _ = scrape.dedup_events([
    ev(brand="pokemon", title="Pokémon accessory 系列新品發售", type="new_product",
       startDate="2026-05-16", locationName="ポケモンセンター各店",
       sourceUrl="https://www.famitsu.com/article/202605/74739"),
    ev(brand="pokemon", title="寶可夢「もぐもぐウォッチング！」新商品", type="new_product",
       startDate="2026-05-30", locationName="ポケモンセンター各店",
       sourceUrl="https://www.pokemon.co.jp/goods/2026/05/260522_to01.html"),
])
check("泛用各店地點不同新品→不併（2筆）", len(out), 2)

# 同城同開始日對活動型可輔助去重，但不能套到新品：同一天可能有多個不同系列開賣
out, _ = scrape.dedup_events([
    ev(brand="pokemon", title="台北寶可夢中心 Pikachu's Sweet Delivery", type="new_product",
       city="Taipei", startDate="2026-05-16", locationName="台北寶可夢中心",
       sourceUrl="https://a.example/pikachu"),
    ev(brand="pokemon", title="台北寶可夢中心 婚禮皮卡丘新品", type="new_product",
       city="Taipei", startDate="2026-05-16", locationName="台北寶可夢中心",
       sourceUrl="https://b.example/wedding"),
])
check("同城同日不同新品→不併（2筆）", len(out), 2)

out, _ = scrape.dedup_events([
    ev(brand="pokemon", title="台灣寶可夢中心卡娜赫拉皮卡丘家族玩偶新品開賣", type="new_product",
       city="Taipei", startDate="2026-06-27", locationName="台灣寶可夢中心",
       summaryZh="台灣寶可夢中心將於6月27日開賣卡娜赫拉與皮卡丘家族系列新品玩偶。",
       sourceUrl="https://www.nownews.com/amp/news/6848992"),
    ev(brand="pokemon", title="寶可夢X卡娜赫拉 台北限定復刻", type="new_product",
       city="Taipei", startDate="2026-06-27", locationName="Pokémon Center TAIPEI",
       summaryZh="台北寶可夢中心將於6月27日在信義區門市復刻販售《Pokémon Yurutto》系列商品。",
       sourceUrl="https://www.marieclaire.com.tw/lifestyle/whats-hot/94241"),
])
check("寶可夢卡娜赫拉/Yurutto台北同日復刻→合併（1筆）", len(out), 1)

kanahei_diff = scrape.build_update_diff(
    [ev(id="old-kanahei", brand="pokemon", title="台灣寶可夢中心卡娜赫拉皮卡丘家族玩偶新品開賣",
        type="new_product", city="Taipei", startDate="2026-06-27", locationName="台灣寶可夢中心",
        summaryZh="台灣寶可夢中心將於6月27日開賣卡娜赫拉與皮卡丘家族系列新品玩偶。")],
    [ev(id="new-kanahei", brand="pokemon", title="寶可夢X卡娜赫拉 台北限定復刻",
        type="new_product", city="Taipei", startDate="2026-06-27", locationName="Pokémon Center TAIPEI",
        summaryZh="台北寶可夢中心將於6月27日在信義區門市復刻販售《Pokémon Yurutto》系列商品。")],
    date="2026-06-27",
    baseline_date="2026-06-26",
)
check("更新差異：寶可夢卡娜赫拉/Yurutto重複媒體不算今日新增",
      (kanahei_diff["newEventIds"], kanahei_diff["countsByBrand"]["pokemon"], kanahei_diff["replacements"]),
      ([], 0, [{"from": "old-kanahei", "to": "new-kanahei"}]))

# 同城同泛用店名、日期不同的新品也不可被第二階段模糊去重併掉。
out, _ = scrape.dedup_events([
    ev(brand="pokemon", title="台北寶可夢中心 母親節新品", type="new_product",
       city="Taipei", startDate="2026-05-09", locationName="台北寶可夢中心",
       sourceUrl="https://a.example/mothers-day"),
    ev(brand="pokemon", title="台北寶可夢中心 城都地區新品", type="new_product",
       city="Taipei", startDate="2026-05-23", locationName="台北寶可夢中心",
       sourceUrl="https://b.example/johto"),
])
check("同城泛用店名不同日期新品→不併（2筆）", len(out), 2)

flower_birthday = ev(
    brand="miffy", title="Miffy Flower Miffy バースデーキャンペーン",
    type="campaign", startDate="2026-06-19",
    locationName="全国のフラワーミッフィー、フラワーミッフィーオンラインショップ",
)
kiddy_birthday = ev(
    brand="miffy", title="Miffy miffy’s Birthday 2026",
    type="campaign", startDate="2026-06-06", endDate="2026-06-30",
    locationName="miffy style 各店＋キデイランド対象店",
)
flower_pr = ev(
    brand="miffy", title="Miffy生日與Flower Miffy淺草店7週年慶活動",
    type="campaign", city="Tokyo", startDate="2026-06-19",
    locationName="Flower Miffy 浅草店",
)
check("AI去重防呆：不同店系生日活動不可併",
      scrape._ai_dedup_locations_compatible([flower_birthday, kiddy_birthday]),
      False)
check("AI去重防呆：同Flower Miffy活動可併",
      scrape._ai_dedup_locations_compatible([flower_pr, flower_birthday]),
      True)
check("AI去重防呆：缺場館的同城同日不同活動不可刪",
      scrape._ai_dedup_identity_supported([
          ev(brand="chiikawa", title="吉伊卡哇讀書書展", type="campaign",
             city="Tokyo", startDate="2026-07-17"),
          ev(brand="chiikawa", title="まじかるちいかわ POP UP STORE", type="popup",
             city="Tokyo", startDate="2026-07-17"),
      ]),
      False)
check("AI去重防呆：已通過確定規則的同活動可併",
      scrape._ai_dedup_identity_supported([flower_pr, flower_birthday]),
      True)

# ── 2026-08-21 cross-source duplicate regression ─────────────────────────────
print("\n[duplicate release gate] 跨來源活動身分與發布阻擋")
out, _ = scrape.dedup_events([
    ev(id="ch-kura-media", brand="chiikawa", title="吉伊卡哇 x 壽司郎限定合作",
       type="cafe", city="Osaka", startDate="2026-08-21", endDate="2026-09-30",
       locationName="くら寿司", sourceUrl="https://example.com/kura-media"),
    ev(id="ch-kura-official", brand="chiikawa", title="ちいかわ × くら寿司 コラボキャンペーン",
       type="campaign", city="Tokyo", startDate="2026-08-21", endDate="2026-09-30",
       locationName="くら寿司 全国店舗", sourceType="official_site",
       sourceUrl="https://www.kurasushi.co.jp/author/008384.html"),
])
check("藏壽司被媒體誤寫城市/類型仍只留官方一筆",
      (len(out), out[0]["id"]), (1, "ch-kura-official"))

out, _ = scrape.dedup_events([
    ev(id="mi-vermeer-existing", brand="miffy",
       title="Miffy x《真珠の耳飾りの少女》展原創商品", type="campaign",
       city="Osaka", startDate="2026-08-21", endDate="2026-09-27",
       locationName="大阪中之島美術館 5階展示室", sourceType="official_site",
       sourceUrl="https://dickbruna.jp/news/202605/46308/"),
    ev(id="mi-vermeer-new", brand="miffy",
       title="ミッフィーとフェルメール《真珠の耳飾りの少女》展 コラボグッズ",
       type="campaign", startDate="2026-08-21", endDate="2026-09-27",
       locationName="特設ショップ", sourceType="official_site",
       sourceUrl="https://dickbruna.jp/news/202608/47832/"),
    ev(id="mi-vermeer-media", brand="miffy", title="費爾梅爾展米飛限定周邊",
       type="campaign", city="Tokyo", startDate="2026-08-21", endDate="2026-09-27",
       locationName="東京都美術館", sourceUrl="https://example.com/vermeer-media"),
])
check("費爾梅爾展不同官方頁與錯誤城市媒體文合併為既有資料",
      (len(out), out[0]["id"]), (1, "mi-vermeer-existing"))

out, _ = scrape.dedup_events([
    ev(id="ch-centrair-media", brand="chiikawa", title="吉伊卡哇愛知快閃店",
       type="popup", city="Aichi", startDate="2026-09-08", endDate="2026-10-05",
       sourceUrl="https://collabo-cafe.com/events/chiikawa-pop-up-store-centrair-2026/"),
    ev(id="ch-centrair-official", brand="chiikawa", title="ちいかわ POP UP STORE 中部国際空港",
       type="popup", startDate="2026-09-08", endDate="2026-10-05",
       locationName="中部国際空港 第1ターミナル", sourceType="official_site",
       sourceUrl="https://chiikawa-info.jp/p26/pus_cbca/index.html"),
])
check("中部機場快閃媒體文與官方頁合併",
      (len(out), out[0]["id"]), (1, "ch-centrair-official"))

check("豪斯登堡生日季跨來源身分一致",
      scrape.strong_event_identity_key(ev(
          brand="miffy", title="豪斯登堡 Miffy 生日季", type="campaign",
          startDate="2026-05-29", sourceTitle="ミッフィーバースデーシーズン ハウステンボス")),
      "miffy|miffy-huis-ten-bosch-birthday-season|2026-05-29")
check("ぱたぱた玩偶跨來源身分一致",
      scrape.strong_event_identity_key(ev(
          brand="pokemon", title="ぱたぱたっ！ぬいぐるみ 寶可夢中心發售",
          type="new_product", startDate="2026-08-08")),
      "pokemon|pokemon-patapata-plush|2026-08-08")

out, _ = scrape.dedup_events([
    ev(id="mi-kobe-parent", brand="miffy", title="Miffy 神戶港塔 Night Time 聯名活動",
       type="campaign", city="Hyogo", startDate="2026-07-30", endDate="2026-09-30",
       locationName="KOBE PORT TOWER × Dick Bruna TABLE in KOBE Waterfront"),
    ev(id="mi-kobe-cruise", brand="miffy", title="米飛夏日限定聯名遊輪",
       type="cafe", city="Hyogo", startDate="2026-07-30", endDate="2026-09-30",
       locationName="神戸リゾートクルーズ boh boh KOBE"),
])
check("神戶母活動與獨立遊輪體驗不誤併", len(out), 2)

stable_errors = data_lint.stable_identity_duplicate_errors([
    ev(id="ch-kura-a", brand="chiikawa", title="ちいかわ くら寿司", type="campaign",
       startDate="2026-08-21"),
    ev(id="ch-kura-b", brand="chiikawa", title="藏壽司吉伊卡哇合作", type="cafe",
       startDate="2026-08-21"),
])
check("lint 將穩定身分重複視為錯誤", len(stable_errors), 1)
replacement_errors = data_lint.replacement_mapping_errors({"replacements": [
    {"from": "old-one", "to": "new-a"},
    {"from": "old-one", "to": "new-b"},
]})
check("lint 阻擋一筆舊資料被重複替換",
      replacement_errors,
      ["today_updates.json replacement source reused: old-one (2)"])

try:
    scrape.build_update_diff(
        [ev(id="old-one", brand="miffy", title="Miffy 限定活動",
            sourceUrl="https://example.com/same-event")],
        [
            ev(id="new-a", brand="miffy", title="Miffy 限定活動 A",
               sourceUrl="https://example.com/same-event"),
            ev(id="new-b", brand="miffy", title="Miffy 限定活動 B",
               sourceUrl="https://example.com/same-event"),
        ],
    )
    one_to_many_blocked = False
except ValueError:
    one_to_many_blocked = True
check("更新差異計算直接阻擋一對多基準配對", one_to_many_blocked, True)

hierarchy_events = [
    ev(id="mi-ea7f4f", brand="miffy", title="Miffy 神戶 Waterfront 母活動",
       type="campaign", city="Hyogo", startDate="2026-07-30", endDate="2026-09-30"),
    ev(id="mi-aa3188", brand="miffy", title="Miffy 神戶主題客房",
       type="reservation", city="Hyogo", startDate="2026-07-30", endDate="2026-09-30"),
    ev(id="mi-356f47", brand="miffy", title="Miffy 神戶聯名遊輪",
       type="cafe", city="Hyogo", startDate="2026-07-30", endDate="2026-09-30"),
]
scrape.apply_event_hierarchy(hierarchy_events)
check("母子活動規則附加 parentEventId",
      [event.get("parentEventId", "") for event in hierarchy_events],
      ["", "mi-ea7f4f", "mi-ea7f4f"])
check("有效母子活動通過 lint",
      data_lint.event_hierarchy_errors(hierarchy_events), [])
check("缺少母活動時 lint 阻擋",
      len(data_lint.event_hierarchy_errors([
          ev(id="child", brand="miffy", parentEventId="missing-parent")
      ])), 1)
check("跨品牌母子活動 lint 阻擋",
      len(data_lint.event_hierarchy_errors([
          ev(id="parent", brand="pokemon"),
          ev(id="child", brand="miffy", parentEventId="parent"),
      ])), 1)

class _BrokenRotator:
    def call(self, _prompt):
        raise RuntimeError("temporary 503")


retry_event = scrape.extract_event(_BrokenRotator(), "miffy", {
    "title": "ミッフィー期間限定イベント",
    "description": "",
    "source": "test",
    "pubDate": "",
    "link": "https://example.com/event",
})
check("暫時性AI萃取失敗→不寫入processed、隔天可重試",
      retry_event, {"_skipNoProcess": True})

# 不破壞現況：實際線上 events.json 不應被誤併（筆數不變）
try:
    real = scrape.load_events()
    deduped, removed = scrape.dedup_events([dict(e) for e in real])
    check(f"線上 events.json 去重無誤併（{len(real)}筆）", len(deduped), len(real))
except Exception as e:
    print(f"  SKIP  線上 events.json 測試（讀取失敗：{e}）")

# ── replace_in_place ──────────────────────────────────────────────────────────
print("\n[replace_in_place] 結構化來源原地更新")
old = [
    ev(id="keep", brand="miffy", title="既有資料"),
    ev(id="po-1", brand="pokemon", title="Pokemon Center 出張所 in A", endDate="2026-06-30"),
    ev(id="stale", brand="pokemon", title="Pokemon Center 出張所 in OLD"),
    ev(id="other", brand="pokemon", title="Pokémon 常設新品"),
]
fresh = [
    ev(id="po-1", brand="pokemon", title="Pokemon Center 出張所 in A", endDate="2026-07-31"),
    ev(id="po-2", brand="pokemon", title="Pokemon Center 出張所 in B"),
]
out = scrape.replace_in_place(
    old,
    fresh,
    lambda e: e.get("brand") == "pokemon" and "出張所" in e.get("title", ""),
)
check("同id原地更新、舊資料移除、新資料append",
      [(e["id"], e.get("endDate", "")) for e in out],
      [("keep", ""), ("po-1", "2026-07-31"), ("other", ""), ("po-2", "")])
old_created = [ev(id="same", createdAt="2026-08-01", title="舊標題")]
fresh_created = [ev(id="same", createdAt="2026-09-13", title="新標題")]
check("同id結構化更新保留首次發現日",
      scrape.replace_in_place(old_created, fresh_created, lambda _e: False)[0]["createdAt"],
      "2026-08-01")

# ── 2026-09-13 structured-source and dedup regressions ───────────────────────
print("\n[2026-09-13 official source and branch dedup regressions]")
check("岡崎→Aichi", scrape.correct_city("イオンモール岡崎"), "Aichi")
check("新居浜→Ehime", scrape.correct_city("イオンモール新居浜"), "Ehime")
check("直方→Fukuoka", scrape.correct_city("イオンモール直方"), "Fukuoka")
check("米子→Tottori", scrape.correct_city("米子天満屋"), "Tottori")
check("宇都宮→Tochigi", scrape.correct_city("FKD宇都宮店"), "Tochigi")
check("佐賀大和→Saga", scrape.correct_city("イオンモール佐賀大和"), "Saga")
check("不同AEON分店是明確不同場館",
      scrape.location_compatibility("イオンモール岡崎 1F", "イオンモール和歌山 1F"), False)
check("同分店加樓層仍是同場館",
      scrape.location_compatibility("泉北髙島屋", "泉北髙島屋 4階 催事場"), True)

branch_events, _ = scrape.dedup_events([
    ev(id="okazaki", brand="chiikawa", title="吉伊卡哇 POP UP STORE イオンモール岡崎",
       startDate="2026-09-18", endDate="2026-10-05", locationName="イオンモール岡崎 1F"),
    ev(id="wakayama", brand="chiikawa", title="吉伊卡哇 POP UP STORE イオンモール和歌山",
       startDate="2026-09-18", endDate="2026-10-05", locationName="イオンモール和歌山 1F"),
    ev(id="niihama", brand="chiikawa", title="吉伊卡哇 POP UP STORE イオンモール新居浜",
       startDate="2026-09-26", endDate="2026-10-12", locationName="イオンモール新居浜"),
])
check("巡迴快閃的不同分店不可被模糊相似度合併", [e["id"] for e in branch_events],
      ["okazaki", "wakayama", "niihama"])

semboku_popup, _ = scrape.dedup_events([
    ev(id="semboku-official", brand="chiikawa", title="吉伊卡哇 POP UP STORE 泉北髙島屋",
       city="Osaka", startDate="2026-09-24", endDate="2026-10-06",
       locationName="泉北髙島屋", sourceType="official_site"),
    ev(id="semboku-media", brand="chiikawa", title="ちいかわ ポップアップストア in 大阪 泉北髙島屋",
       city="Osaka", startDate="2026-09-24", endDate="2026-10-06",
       locationName="泉北髙島屋 4階 催事場", sourceType="media"),
])
check("同場次官方頁與媒體轉載合併並保留官方",
      (len(semboku_popup), semboku_popup[0]["id"]), (1, "semboku-official"))

haneda_baby_cross_language, _ = scrape.dedup_events([
    ev(id="haneda-baby-official", brand="chiikawa", title="Chiikawa Baby POP UP SHOP 羽田空港第1ターミナル",
       city="Tokyo", startDate="2026-08-18", endDate="2026-09-28",
       locationName="羽田空港第1ターミナル 2F 出発ロビー HANEDA POPUP STORE",
       sourceType="official_site"),
    ev(id="haneda-baby-media", brand="chiikawa", title="羽田機場 Chiikawa 限定快閃店",
       city="Tokyo", startDate="2026-08-18", endDate="2026-09-28",
       locationName="羽田機場"),
])
check("羽田空港與羽田機場跨語言場館別名仍合併",
      (len(haneda_baby_cross_language), haneda_baby_cross_language[0]["id"]),
      (1, "haneda-baby-official"))

yurakucho, _ = scrape.dedup_events([
    ev(id="media-a", brand="miffy", title="miffy style POP UP SHOP in 有楽町",
       city="Tokyo", startDate="2026-10-02", endDate="2026-10-19", locationName="有楽町マルイ"),
    ev(id="media-b", brand="miffy", title="miffy style POP UP SHOP in 有楽町",
       city="Tokyo", startDate="2026-10-02", endDate="2026-10-19", locationName="キデイランド"),
    ev(id="official", brand="miffy", title="Miffy miffy style POP UP SHOP in 有楽町",
       city="Tokyo", startDate="2026-10-02", endDate="2026-10-19", locationName="有楽町マルイ",
       sourceType="official_site"),
])
check("有樂町同活動不同媒體場館寫法仍合併並保留官方", (len(yurakucho), yurakucho[0]["id"]),
      (1, "official"))

yurakucho_wrong_media_date, _ = scrape.dedup_events([
    ev(id="official", brand="miffy", title="Miffy miffy style POP UP SHOP in 有楽町",
       city="Tokyo", startDate="2026-10-02", endDate="2026-10-19",
       locationName="有楽町マルイ", sourceType="official_site"),
    ev(id="media-wrong-date", brand="miffy", title="米飛兔有樂町快閃店",
       city="Tokyo", startDate="2026-10-31", endDate="2026-11-17",
       locationName="有楽町マルイ", sourceType="media",
       sourceTitle="ミッフィーのポップアップを有楽町で開催"),
])
check("有樂町媒體誤抓大阪日期仍併回官方活動",
      (len(yurakucho_wrong_media_date), yurakucho_wrong_media_date[0]["id"]),
      (1, "official"))

huis_ten_bosch_halloween, _ = scrape.dedup_events([
    ev(id="official-halloween", brand="miffy", title="Miffy ミッフィー・ハロウィン ハウステンボス",
       type="popup", city="Nagasaki", startDate="2026-09-18", endDate="2026-11-03",
       locationName="ハウステンボス", sourceType="official_site"),
    ev(id="media-cafe", brand="miffy", title="米飛萬聖節主題咖啡廳",
       type="cafe", city="Nagasaki", startDate="2026-09-18", endDate="2026-11-03",
       locationName="豪斯登堡 Holiday Picnic Cafe",
       sourceTitle="ハウステンボス ミッフィー・ハロウィン限定メニュー"),
])
check("豪斯登堡Miffy萬聖節子項併回官方母活動",
      (len(huis_ten_bosch_halloween), huis_ten_bosch_halloween[0]["id"]),
      (1, "official-halloween"))

park_halloween_media, _ = scrape.dedup_events([
    ev(id="park-official", brand="chiikawa", title="吉伊卡哇 Park Halloween 秋季限定活動",
       type="campaign", city="Tokyo", startDate="2026-09-25", endDate="2026-10-31",
       locationName="ちいかわパーク（東京・池袋）", sourceType="official_site"),
    ev(id="park-media", brand="chiikawa", title="Chiikawa Park 初萬聖節限定週邊",
       type="new_product", city="Tokyo", startDate="2026-09-25", endDate="2026-10-31",
       locationName="Chiikawa Park 池袋"),
])
check("Chiikawa Park萬聖節週邊媒體文併回官方活動",
      (len(park_halloween_media), park_halloween_media[0]["id"]),
      (1, "park-official"))

phase_kura, _ = scrape.dedup_events([
    ev(id="kura-main", brand="chiikawa", title="ちいかわ × くら寿司 コラボキャンペーン",
       type="campaign", startDate="2026-08-21", endDate="2026-09-30", sourceType="official_site"),
    ev(id="kura-phase", brand="chiikawa", title="くら寿司×ちいかわ 第2弾 湯呑み",
       type="campaign", startDate="2026-09-04"),
])
check("連鎖活動分階段贈品併回母活動", (len(phase_kura), phase_kura[0]["id"]),
      (1, "kura-main"))

miffy_style_page = """
# miffy style POP UP SHOPが有楽町・梅田・札幌に期間限定オープン
## information
### miffy style POP UP SHOP
有楽町マルイ
2026年10月2日（金）～10月19日（月）
キデイランド大阪梅田店
2026年10月31日（土）～11月17日（火）
札幌アピア
2026年11月6日（金）～11月24日（火）
"""
miffy_style_rows = official_sources._miffy_multi_venue_events(
    "miffy style POP UP SHOPが有楽町・梅田・札幌に期間限定オープン",
    "https://dickbruna.jp/news/202609/48222/", miffy_style_page, 2026,
    scrape.extract_dates, scrape.correct_city,
    today="2026-09-01",
)
check("Miffy同篇三場次拆成三筆",
      [(e["locationName"], e["startDate"], e["endDate"], e["city"]) for e in miffy_style_rows],
      [("有楽町マルイ", "2026-10-02", "2026-10-19", "Tokyo"),
       ("キデイランド大阪梅田店", "2026-10-31", "2026-11-17", "Osaka"),
       ("札幌アピア", "2026-11-06", "2026-11-24", "Hokkaido")])

miia_winter_title = "「DICK BRUNA STAND BY MIIA」が 名古屋／原宿／横浜で開催"
miia_winter_url = "https://dickbruna.jp/news/202611/49952/"
miia_image_links = "\n".join(
    f"![商品](https://dickbruna.jp/images/december-miia-popup/item-{i}.jpg)"
    for i in range(100)
)
miia_winter_page = f"""
# {miia_winter_title}
{miia_image_links}
ノベルティ配布期間
名古屋 2026年12月9日（水）～12月15日（火）
## information
名古屋
場所：JR名古屋タカシマヤ8F
住所：〒450-6001 愛知県名古屋市中村区名駅1丁目1-4
期間：2026年12月2日（水） ～2026年12月15日（火）
横浜
場所：ジョイナス横浜3F
住所：〒220-0005 神奈川県横浜市西区南幸1-5-1
期間：2026年12月4日（金） ～ 2026年12月28日（月）
原宿
場所：ラフォーレ原宿4F
住所：〒150-0001 東京都渋谷区神宮前1-11-6
期間：2026年12月4日（金） ～2026年12月28日（月）
※12月4日 18:00～21:00はご招待客様のみ
"""
miia_winter_rows = official_sources._miffy_multi_venue_events(
    miia_winter_title, miia_winter_url, miia_winter_page, 2026,
    scrape.extract_dates, scrape.correct_city, today="2026-12-04",
)
check("米飛兔冬季快閃採各場館期間，不把贈品日期當開幕日",
      [(row["city"], row["startDate"], row["endDate"]) for row in miia_winter_rows],
      [("Nagoya", "2026-12-02", "2026-12-15"),
       ("Kanagawa", "2026-12-04", "2026-12-28"),
       ("Tokyo", "2026-12-04", "2026-12-28")])
with mock.patch.object(scrape, "TODAY", "2026-12-04"):
    miia_winter_ready, miia_winter_pending, _ = scrape.translated_events_only(
        miia_winter_rows, [], "米飛兔冬季快閃", {}
    )
check("米飛兔冬季快閃三站有可發布的繁中翻譯",
      ([row["id"] for row in miia_winter_ready], miia_winter_pending),
      (["mi-9f755b", "mi-35f7d5", "mi-7f2fc5"], set()))
miia_incomplete_schedule = miia_winter_page.replace(
    "期間：2026年12月4日（金） ～ 2026年12月28日（月）", "", 1)
check("米飛兔冬季快閃缺場館日期時不借用下一場或側欄日期",
      official_sources._miffy_multi_venue_events(
          miia_winter_title, miia_winter_url,
          miia_incomplete_schedule + "\n関連記事 場所：ジョイナス横浜3F 期間：2026年12月5日～12月6日",
          2026, scrape.extract_dates, scrape.correct_city, today="2026-12-04"),
      [])

campaign_page = """
[Chiikawa BabyPOP UP SHOP 羽田空港第1ターミナル](https://chiikawa-info.jp/p26/ck_baby/haneda/index.html)
2026年8月18日(火)～9月28日(月)
羽田空港第1ターミナル 2F 出発ロビー HANEDA POPUP STORE
"""
baby_rows = official_sources._chiikawa_campaign_events_from_text(
    campaign_page, "baby", correct_city=scrape.correct_city, today="2026-09-13")
check("Chiikawa Baby官方場次結構化",
      [(e["title"], e["city"], e["startDate"], e["endDate"]) for e in baby_rows],
      [("Chiikawa Baby POP UP SHOP 羽田空港第1ターミナル", "Tokyo", "2026-08-18", "2026-09-28")])
campaign_html = """
<article class="special"><header><h3><a href="p26/ck_baby/haneda/index.html">
Chiikawa Baby<br>POP UP SHOP 羽田空港第1ターミナル</a></h3></header>
<p class="setumei">2026年8月18日(火)～9月28日(月)<br>
羽田空港第1ターミナル 2F 出発ロビー HANEDA POPUP STORE</p></article>
"""
baby_html_rows = official_sources._chiikawa_campaign_events_from_text(
    campaign_html, "baby", correct_city=scrape.correct_city, today="2026-09-13")
check("Chiikawa Baby官方HTML版型也可解析",
      [(e["sourceUrl"], e["startDate"], e["endDate"]) for e in baby_html_rows],
      [("https://chiikawa-info.jp/p26/ck_baby/haneda/index.html", "2026-08-18", "2026-09-28")])

mixed_miffy_dates = """
# 神戸阪急、あべのハルカス近鉄本店で Dick Bruna TABLE POP-UP SHOP 開催
Dick Bruna TABLE POP-UP SHOP in 神戸阪急 2026年9月9日～9月23日
Dick Bruna TABLE POP-UP SHOP in あべのハルカス近鉄本店
期間 2026年9月2日～9月15日 場所 あべのハルカス近鉄本店
神戸空港でのグッズ販売 2026年8月28日～9月30日
"""
check("Miffy多場次日期採距離場館最近的區間",
      official_sources._miffy_range_near_marker(
          mixed_miffy_dates, "あべのハルカス近鉄本店", 2026, scrape.extract_dates),
      ("2026-09-02", "2026-09-15"))
mixed_miffy_rows = official_sources._miffy_multi_venue_events(
    "神戸阪急、あべのハルカス近鉄本店で Dick Bruna TABLE POP-UP SHOP 開催",
    "https://dickbruna.jp/news/202609/48149/", mixed_miffy_dates, 2026,
    scrape.extract_dates, scrape.correct_city,
    today="2026-09-01",
)
mixed_miffy_deduped, _ = scrape.dedup_events(mixed_miffy_rows)
check("Miffy同篇神戶與阿倍野場次不可被來源標題誤併",
      [(e["city"], e["startDate"], e["endDate"]) for e in mixed_miffy_deduped],
      [("Hyogo", "2026-09-09", "2026-09-23"),
       ("Osaka", "2026-09-02", "2026-09-15")])

park_sample = """
ちいかわパークがハロウィーンに染まる 秋の限定企画
開催期間 2026年9月25日(金)～10月31日(土)
"""
park_event = official_sources._chiikawa_park_halloween_event_from_text(
    park_sample, correct_city=scrape.correct_city, today="2026-09-01")
check("Chiikawa Park Halloween官方頁結構化",
      (park_event["city"], park_event["startDate"], park_event["endDate"], park_event["sourceType"]),
      ("Tokyo", "2026-09-25", "2026-10-31", "official_site"))

park_winter_promotion_sample = """
期間限定グリーティング 2026年12月26日(土)より開催
2027年1月13日(水)までの期間限定
新商品のご紹介 2026年12月18日(金)より順次発売
購入特典 フラッグな全身ぬいぐるみバッジ
2026年12月26日(土)より、「ちいかわパーク」にて、1会計につき、税込10,000円以上
お買い上げいただいたお客様を対象に、「フラッグなみんなの全身ぬいぐるみバッジ(全8種)」をランダムでプレゼント。
〖前半〗2026年12月26日(土)～2027年3月31日(水)
〖後半〗2027年4月1日(木)～2027年6月30日(水)
"""
park_winter_gift = official_sources._chiikawa_park_winter_gift_event_from_text(
    park_winter_promotion_sample, correct_city=scrape.correct_city, today="2026-12-12",
)
check("吉伊卡哇樂園滿額贈採兩期活動日期",
      (park_winter_gift["startDate"], park_winter_gift["endDate"],
       park_winter_gift["city"], park_winter_gift["needReservation"]),
      ("2026-12-26", "2027-06-30", "Tokyo", True))
check("吉伊卡哇樂園滿額贈有核准的繁中顯示",
      display_zh.event_display_errors(display_zh.apply_event_display(park_winter_gift)), [])
check("僅有見面活動與新品時不生成滿額贈",
      official_sources._chiikawa_park_winter_gift_event_from_text(
          park_winter_promotion_sample.split("購入特典")[0], today="2026-12-12"), None)
check("吉伊卡哇樂園滿額贈不恢復過期活動",
      official_sources._chiikawa_park_winter_gift_event_from_text(
          park_winter_promotion_sample, today="2027-07-01"), None)

pokemon_payload = {"results": [{
    "model": "goods", "type": "body", "pokecen": 1,
    "title": "ハロウィンをテーマにしたグッズ「Pokémon Magic Hour Illusion!」が、ポケモンセンターに登場！",
    "start_date": "2026.09.04",
    "full_uniq": "https://www.pokemon.co.jp/goods/2026/09/260904_to01.html",
}]}
pokemon_rows = official_sources._pokemon_jp_goods_events_from_payload(
    pokemon_payload,
    fetch_page=lambda _url: "発売日 | 9月12日（土） 販売店舗 | ポケモンセンター",
    today="2026-09-13",
)
check("日本Pokémon官方feed採實體店發售日",
      [(e["startDate"], e["locationName"], e["sourceType"]) for e in pokemon_rows],
      [("2026-09-12", "日本全國 Pokémon Center", "official_site")])

with (mock.patch.object(official_sources.requests, "get") as pokemon_goods_request,
      mock.patch.object(official_sources, "_page_text",
                        return_value="発売日 | 9月12日（土） 販売店舗 | ポケモンセンター"),
      mock.patch.object(official_sources, "_today_iso", return_value="2026-09-13")):
    pokemon_goods_request.return_value.json.return_value = pokemon_payload
    fetched_pokemon_goods = official_sources.fetch_pokemon_jp_goods()
check("日本Pokémon官方feed只查門市新品，避免泛通路新聞占滿一頁",
      pokemon_goods_request.call_args.kwargs.get("params"), {"pokecen": 1})
check("門市新品篩選後仍讀商品頁的實體販售日",
      [e["startDate"] for e in fetched_pokemon_goods], ["2026-09-12"])

plush_title = "「ふわふわ抱きぬいぐるみ」シリーズに、ロコン・ヒノアラシ・メラルバが仲間入り！"
plush_goods = official_sources._pokemon_jp_goods_events_from_payload(
    {"results": [{"model": "goods", "type": "body", "pokecen": 1, "title": plush_title,
                  "start_date": "2026.12.25", "full_uniq": "https://www.pokemon.co.jp/goods/2026/12/261225_to01.html"}]},
    fetch_page=lambda _: "発売日 2027年1月9日（土） 販売店舗 ポケモンセンター "
                         "ポケモンセンターオンラインでは、2027年1月7日より取り扱い。",
    today="2026-12-27",
)
plush_display = display_zh.apply_event_display(plush_goods[0] if plush_goods else {})
check("六尾等三款抱抱玩偶以跨年門市日發布，採已核對的繁中譯文", (
    plush_display.get("startDate"), plush_display.get("titleZh"), display_zh.event_display_errors(plush_display),
), ("2027-01-09", "寶可夢抱抱絨毛玩偶｜六尾、火球鼠、燃燒蟲", []))

with mock.patch.object(scrape, "_REJECTED", scrape.load_rejected()):
    check("購物點與品項未公布的 FRAGMENT 媒體預告排除，官方實體新品仍可收錄", (
        scrape.is_rejected_url("https://uptodate.tokyo/pokemon-center-x-fragment/"),
        scrape.is_rejected_url("https://www.pokemon.co.jp/goods/2026/12/261225_to01.html"),
    ), (True, False))

pokemon_online_only_url = "https://www.pokemon.co.jp/goods/2026/11/261106_to01.html"
pokemon_farm_url = "https://www.pokemon.co.jp/goods/2026/11/261120_to02.html"
pokemon_goods_pages = {
    pokemon_online_only_url: (
        "発売日 11月12日（木） 販売店舗 ポケモンセンターオンライン "
        "※ポケモンセンター、ポケモンストア店頭では、発売日時点での取り扱い予定はございません。"
    ),
    pokemon_farm_url: (
        "発売日 11月28日（土） 販売店舗 ポケモンセンター "
        "※ポケモンセンターヨコハマサテライトでの取り扱いは未定です。 "
        "ポケモンセンターオンラインでは、11月26日（木）より取り扱い。"
    ),
}
pokemon_shop_rows = official_sources._pokemon_jp_goods_events_from_payload(
    {"results": [
        {"model": "goods", "type": "body", "pokecen": 1,
         "title": "ゲームの名所を再現したグッズが、ポケモンセンターオンラインに登場！",
         "start_date": "2026.11.06", "full_uniq": pokemon_online_only_url},
        {"model": "goods", "type": "body", "pokecen": 1,
         "title": "農場をテーマにしたグッズがポケモンセンターに登場！",
         "start_date": "2026.11.20", "full_uniq": pokemon_farm_url},
    ]},
    fetch_page=pokemon_goods_pages.get, today="2026-12-12",
)
check("日本Pokémon官方feed排除明示店頭不販售，保留同時線上販售的門市商品",
      [(e["sourceUrl"], e["startDate"]) for e in pokemon_shop_rows],
      [(pokemon_farm_url, "2026-11-28")])

pokemon_scope_payload = {"results": [
    {
        "model": "goods", "type": "body", "pokecen": 1,
        "title": "『Pokémon Trading Card Game Pocket』をモチーフにしたグッズが登場！",
        "start_date": "2026.09.18",
        "full_uniq": "https://www.pokemon.co.jp/goods/2026/09/pocket.html",
    },
    {
        "model": "goods", "type": "body", "pokecen": 1,
        "title": "ポケモンデザインのソックスに新作登場！",
        "start_date": "2026.09.18",
        "full_uniq": "https://www.pokemon.co.jp/goods/2026/09/socks.html",
    },
    {
        "model": "goods", "type": "body", "pokecen": 1,
        "title": "ピックアップテーマ「つながる」グッズが登場！",
        "start_date": "2026.09.18",
        "full_uniq": "https://www.pokemon.co.jp/goods/2026/09/valid.html",
    },
]}
pokemon_scope_rows = official_sources._pokemon_jp_goods_events_from_payload(
    pokemon_scope_payload,
    fetch_page=lambda _url: "発売日 | 9月26日（土） 販売店舗 | ポケモンセンター",
    today="2026-09-25",
)
check("日本Pokémon官方feed也排除ポケポケ與襪子",
      [e["sourceUrl"] for e in pokemon_scope_rows],
      ["https://www.pokemon.co.jp/goods/2026/09/valid.html"])

open_ended = ev(
    brand="miffy", type="campaign", sourceType="official_site",
    sourceUrl="https://dickbruna.jp/news/202609/48228/",
    startDate="2026-10-10", endDate="",
    summaryZh="購買滿額贈限定購物袋，數量有限、送完為止。",
)
check("官方明示送完為止不再反覆進缺結束日候選",
      agent_verify_candidates.verification_reasons(open_ended), [])

# ── 2026-10-13 regressions: venue-bound dates and cross-source identity ───────
kiddy_three_city_schedule = """
# 「miffy style POP UP SHOP」がキデイランド大阪梅田店に期間限定オープン！
2026年10月2日（金）～10月19日（月）
有楽町マルイ
2026年10月31日（土）～11月17日（火）
キデイランド大阪梅田店
2026年11月6日（金）～11月24日（火）
札幌アピア
"""
check("Kiddy Land大阪頁不誤抓有樂町第一組日期",
      official_sources._kiddy_period(
          "「miffy style POP UP SHOP」がキデイランド大阪梅田店に期間限定オープン！",
          kiddy_three_city_schedule, scrape.extract_dates),
      ("2026-10-31", "2026-11-17"))
kiddy_osaka_range_before_marker = """
「miffy style POP UP SHOP」がキデイランド大阪梅田店に期間限定オープン！
2026年10月2日（金）から10月19日（月）まで、有楽町マルイで開催。
2026年10月31日（土）から11月17日（火）までの
miffy style POP UP SHOP in 大阪梅田の開催期間中に限定商品を販売。
"""
check("Kiddy Land場館名稱在區間後方時仍抓大阪檔期",
      official_sources._kiddy_period(
          "「miffy style POP UP SHOP」がキデイランド大阪梅田店に期間限定オープン！",
          kiddy_osaka_range_before_marker, scrape.extract_dates),
      ("2026-10-31", "2026-11-17"))

kiddy_incomplete_roundup = """
2026年10月2日(金)～随時開催!
今年は有楽町マルイ、キデイランド大阪梅田店、札幌アピアの3か所で開催します。
"""
check("Kiddy Land多城市總覽缺各站日期時整頁保守略過",
      official_sources._miffy_multi_venue_events(
          "2026年10月2日(金)～随時開催! miffy style POP UP SHOP 有楽町・大阪梅田店・札幌アピア",
          "https://www.kiddyland.co.jp/event/miffy_popup2026/",
          kiddy_incomplete_roundup, 2026, scrape.extract_dates, scrape.correct_city,
          today="2026-10-13"),
      [])

sapporo_with_roundup_source = ev(
    brand="miffy", title="Miffy miffy style POP UP SHOP in 札幌", type="popup",
    startDate="2026-11-06", locationName="札幌アピア",
    sourceTitle="miffy style POP UP SHOP 有楽町・大阪梅田店・札幌アピア")
check("多城市來源總標題不可把札幌場誤判成大阪場",
      scrape.strong_event_identity_key(sapporo_with_roundup_source),
      "miffy|miffy-style-sapporo-popup|2026")

osaka_rows, _ = scrape.dedup_events([
    ev(id="mi-osaka-official", brand="miffy",
       title="Miffy miffy style POP UP SHOP in 大阪梅田", type="popup", city="Osaka",
       startDate="2026-10-31", endDate="2026-11-17",
       locationName="キデイランド大阪梅田店", sourceType="official_site",
       sourceUrl="https://dickbruna.jp/news/202609/48222/"),
    ev(id="mi-osaka-kiddy", brand="miffy",
       title="Miffy miffy style POP UP SHOP 大阪梅田店", type="popup", city="Osaka",
       startDate="2026-10-02", endDate="2026-10-19",
       locationName="miffy style 大阪梅田店", sourceType="official_site",
       sourceUrl="https://www.kiddyland.co.jp/event/miffy_popup_umeda2026_info/"),
])
check("Miffy大阪POP UP跨頁且錯日期仍合併並保留官方正確檔期",
      [(e["id"], e["startDate"], e["endDate"]) for e in osaka_rows],
      [("mi-osaka-official", "2026-10-31", "2026-11-17")])

check("Miffy札幌POP UP不同標題仍有相同穩定身份",
      scrape.strong_event_identity_key(ev(
          brand="miffy", title="Miffy miffy style POP UP SHOP in 札幌", type="popup",
          startDate="2026-11-06", locationName="札幌アピア")),
      scrape.strong_event_identity_key(ev(
          brand="miffy", title="米飛兔札幌快閃店", type="campaign",
          startDate="2026-11-07", locationName="札幌アピア POP UP")))

nara_rows, _ = scrape.dedup_events([
    ev(id="mi-nara-official", brand="miffy",
       title="Miffy ミッフィーzakkaフェスタ 近鉄百貨店 奈良店", type="popup",
       city="Nara", startDate="2026-10-07", endDate="2026-10-13",
       locationName="近鉄百貨店 奈良店", sourceType="official_site",
       sourceUrl="https://dickbruna.jp/news/202609/48687/"),
    ev(id="mi-nara-media", brand="miffy", title="米飛「雜貨祭」奈良初登場",
       type="popup", city="Nara", startDate="2026-10-07", locationName="奈良",
       sourceTitle="ミッフィー雑貨フェスが奈良で初開催", sourceUrl="https://news.example/nara"),
])
check("Miffy奈良zakka festa媒體重複保留官方",
      [(e["id"], e["endDate"]) for e in nara_rows],
      [("mi-nara-official", "2026-10-13")])

htb_rows, _ = scrape.dedup_events([
    scrape.normalize_source_event(ev(
        id="mi-htb-pr", brand="miffy", title="豪斯登堡 x 米飛兔主題餐廳",
        type="cafe", city="Nagasaki", startDate="2026-11-06", endDate="2026-12-25",
        locationName="豪斯登堡", sourceUrl="https://prtimes.jp/main/html/rd/p/000000725.000023462.html")),
    scrape.normalize_source_event(ev(
        id="mi-htb-media", brand="miffy", title="Miffy聖誕/冬季假期",
        type="campaign", city="Nagasaki", startDate="2026-11-06", endDate="2026-12-25",
        locationName="豪斯登堡", sourceUrl="https://dtimes.jp/post-1413219/")),
])
check("豪斯登堡聖誕餐廳與冬季活動合併為完整母活動",
      [(e["id"], e["type"], e["startDate"], e["endDate"]) for e in htb_rows],
      [("mi-htb-pr", "campaign", "2026-11-06", "2027-02-25")])

fainted_page = """
台灣寶可夢中心（Pokémon Center TAIPEI）將於10月17日（六）上架
《Pokémon GO》10週年服飾，以及吉祥物 Fainted 系列。
"""
fainted = scrape.normalize_source_event(
    ev(id="po-fainted", brand="pokemon", title="寶可夢中心10月中新品",
       type="new_product", country="JP", startDate="2026-10-01",
       locationName="寶可夢中心", sourceTitle="戰敗系列玩偶與皮卡丘刺繡帽子"),
    source_url="https://www.nownews.com/news/6882679",
    page_text=fainted_page, ref_year=2026,
)
check("台灣Pokémon混合商品文反校正國家地點日期並只留Fainted",
      (fainted["country"], fainted["city"], fainted["startDate"],
       fainted["title"], "Pokémon GO" in fainted["summaryZh"]),
      ("TW", "Taipei", "2026-10-17",
       "Pokémon Center TAIPEI「Fainted」系列吉祥物", False))
check("已用來源鎖定Fainted時不被同篇服飾內容誤刪",
      scrape.is_apparel_new_product(
          fainted, source_title="戰敗系列玩偶與皮卡丘刺繡帽子", page_text=fainted_page),
      False)
check("日本Pokémon來源不被台灣規則改寫",
      scrape.normalize_source_event(ev(
          brand="pokemon", title="日本Pokémon Center新品", type="new_product",
          country="JP", city="Tokyo", startDate="2026-10-17",
          locationName="日本全國 Pokémon Center",
          sourceUrl="https://www.pokemon.co.jp/goods/example"))["country"],
      "JP")

flower = scrape.normalize_source_event(ev(
    id="mi-flower-xmas", brand="miffy", title="米飛聖誕花禮登場", type="store",
    sourceTitle="2026年11月上旬よりフラワーミッフィーにて",
    sourceUrl="https://prtimes.jp/main/html/rd/p/000002237.000022901.html"))
saved_today = scrape.TODAY
scrape.TODAY = "2026-10-13"
check("Flower Miffy上旬預定新品不虛構日期也不提前過期",
      (flower["type"], flower["startDate"], "即日起" in flower["summaryZh"],
       scrape._is_past(flower)),
      ("new_product", "", False, False))
scrape.TODAY = saved_today

official_review_regressions = [
    audit_official_coverage.OfficialCandidate(
        "pokemon", "pokemon-store-news",
        "https://shop.pokemon.co.jp/ja/shop/pokemoncenter-shibuya/news/202610/000611.html",
        "10月17日（土）、18日（日）の「ポケモンデザインラボ」案内方法について"),
    audit_official_coverage.OfficialCandidate(
        "miffy", "miffy-kiddyland-search",
        "https://www.kiddyland.co.jp/event/miffy_popup2026_rule/",
        "「miffy style POP UP SHOP」10月4日(日)の入場に関して"),
    audit_official_coverage.OfficialCandidate(
        "miffy", "miffy-kiddyland-search",
        "https://www.kiddyland.co.jp/event/miffy_popup_umeda2026_info/",
        "「miffy style POP UP SHOP」がキデイランド大阪梅田店に期間限定オープン！"),
    audit_official_coverage.OfficialCandidate(
        "miffy", "miffy-kiddyland-search",
        "https://www.kiddyland.co.jp/event/miffy_popup2026/",
        "2026年10月2日(金)～随時開催! miffy style POP UP SHOP 有楽町・大阪梅田店・札幌アピア"),
]
official_review_rows = audit_official_coverage.audit_candidates(
    official_review_regressions,
    details_by_url={
        "https://shop.pokemon.co.jp/ja/shop/pokemoncenter-shibuya/news/202610/000611.html":
            "10月17日（土）、18日（日）のポケモンデザインラボ案内方法について",
        "https://www.kiddyland.co.jp/event/miffy_popup2026_rule/":
            "miffy style POP UP SHOP 10月4日(日)の入場に関して",
        "https://www.kiddyland.co.jp/event/miffy_popup_umeda2026_info/":
            kiddy_osaka_range_before_marker,
        "https://www.kiddyland.co.jp/event/miffy_popup2026/":
            kiddy_incomplete_roundup,
    },
    current_events=[
        ev(id="mi-yurakucho-official", brand="miffy",
           title="Miffy miffy style POP UP SHOP in 有楽町", type="popup", city="Tokyo",
           startDate="2026-10-02", endDate="2026-10-19", locationName="有楽町マルイ"),
        ev(id="mi-osaka-official", brand="miffy",
           title="Miffy miffy style POP UP SHOP in 大阪梅田", type="popup", city="Osaka",
           startDate="2026-10-31", endDate="2026-11-17",
           locationName="キデイランド大阪梅田店",
           sourceUrl="https://dickbruna.jp/news/202609/48222/"),
        ev(id="mi-sapporo-official", brand="miffy",
           title="Miffy miffy style POP UP SHOP in 札幌", type="popup", city="Hokkaido",
           startDate="2026-11-06", endDate="2026-11-24", locationName="札幌アピア"),
    ],
    today="2026-10-13",
)
check("官方稽核忽略入場公告並辨識大阪替代官方頁",
      [(row.status, row.event_ids) for row in official_review_rows],
      [("ignored", ()), ("ignored", ()), ("ignored", ("mi-osaka-official",)),
       ("ignored", ("mi-yurakucho-official", "mi-osaka-official", "mi-sapporo-official"))])

miffy_osaka_zakka_url = "https://dickbruna.jp/news/202612/50369/"
miffy_zakka_overview_url = "https://dickbruna.jp/news/202612/50363/"
miffy_osaka_zakka_title = "大阪・あべのハルカス近鉄本店で2027年ニューバージョン「ミッフィーzakkaフェスタ」開催"
miffy_zakka_overview_title = "2027年ニューバージョン「ミッフィーzakkaフェスタ」開催"
miffy_december_news = f"""<a href="{miffy_zakka_overview_url}">
  <h3>{miffy_zakka_overview_title}</h3><date>2026.12.16</date></a>
<a href="{miffy_osaka_zakka_url}">
  <h3>{miffy_osaka_zakka_title}</h3><date>2026.12.16</date></a>"""
miffy_osaka_zakka_html = f"""<main>
  <h1>{miffy_osaka_zakka_title}</h1><date>2026.12.16</date>
  <p>10周年を記念したアイテムやイベント限定品など、1,000点以上のグッズが大集合します。</p>
  <p>期間 2027年1月2日（土）～1月13日（水）</p>
  <p>会場 あべのハルカス近鉄本店 ウイング館4階第2催会場</p>
  <p>1/3（日）、1/4（月）の一部の時間帯のご入場は、事前予約お申込制となります。
  （お申込み期間：12/18 12:00～12/20 23:59）</p></main>"""
miffy_osaka_pages = {
    "https://dickbruna.jp/event/": "",
    "https://dickbruna.jp/news/": miffy_december_news,
    miffy_osaka_zakka_url: miffy_osaka_zakka_html,
}
with mock.patch.object(official_sources, "_page_text", side_effect=miffy_osaka_pages.__getitem__) as miffy_page, \
     mock.patch.object(official_sources, "_today_iso", return_value="2026-12-23"), \
     mock.patch.object(official_sources, "fetch_kiddyland_miffy_events", return_value=[]):
    miffy_osaka_zakka = official_sources.fetch_miffy_events(scrape.extract_dates, scrape.correct_city)
check("米飛兔官方活動索引不可用時仍從全部消息取得大阪場",
      [event["id"] for event in miffy_osaka_zakka], ["mi-22ae81"])
check("米飛兔年度總覽不擷取內文且保留大阪官方單場",
      [call.args[0] for call in miffy_page.call_args_list], list(miffy_osaka_pages))
check("大阪米飛兔雜貨祭使用官方展期、完整場館，部分預約不標全場預約",
      [(event["startDate"], event["endDate"], event["locationName"], event["needReservation"])
       for event in miffy_osaka_zakka],
      [("2027-01-02", "2027-01-13", "あべのハルカス近鉄本店 ウイング館4階第2催会場", False)])
miffy_osaka_display = [display_zh.apply_event_display(event) for event in miffy_osaka_zakka]
check("大阪米飛兔雜貨祭保留已核對繁中顯示",
      [(event.get("titleZh"), event.get("locationNameZh"), display_zh.event_display_errors(event))
       for event in miffy_osaka_display],
      [("米飛兔雜貨祭 10 週年｜大阪阿倍野 HARUKAS", "阿倍野 HARUKAS 近鐵本店 Wing 館 4 樓第 2 活動會場", [])])
check("大阪米飛兔雜貨祭缺少會場時不採用未確認資訊",
      official_sources._miffy_osaka_zakka_event(
          miffy_osaka_zakka_title, "期間 2027年1月2日（土）～1月13日（水）", today="2026-12-23"), None)
miffy_zakka_overview_audit = audit_official_coverage.audit_candidates(
    [audit_official_coverage.OfficialCandidate(
        "miffy", "miffy-dickbruna-event", miffy_zakka_overview_url, miffy_zakka_overview_title)],
    details_by_url={miffy_zakka_overview_url: miffy_osaka_zakka_html},
    today="2026-12-23",
)
check("米飛兔官方稽核排除年度總覽", miffy_zakka_overview_audit[0].status, "ignored")

towel_art_title = "愛媛・今治「タオル美術館」で「ディック・ブルーナ タオルアート展」開催"
towel_art_detail = (
    "関連イベントは2026年12月25日～2027年1月1日。"
    "会場ではここでしか手に入らない限定グッズも販売。"
    "会場 タオル美術館5階 有料ギャラリー 所在地 愛媛県今治市 "
    "期間 2027年1月30日(土)～2028年2月1日（火）"
)
towel_art = official_sources._miffy_imabari_towel_art_event(
    towel_art_title, towel_art_detail, 2026, scrape.extract_dates, today="2026-12-27",
)
towel_art_display = display_zh.apply_event_display(towel_art or {})
check("今治毛巾藝術展沿用官方跨年展期、付費展廳與限定商品", (
    towel_art_display.get("startDate"), towel_art_display.get("endDate"),
    towel_art_display.get("locationNameZh"), towel_art_display.get("hasLimitedGoods"),
    display_zh.event_display_errors(towel_art_display),
), ("2027-01-30", "2028-02-01", "今治毛巾美術館 5 樓付費展廳", True, []))
check("今治展缺少限定商品證據時不匯入", official_sources._miffy_imabari_towel_art_event(
    towel_art_title, towel_art_detail.replace("ここでしか手に入らない限定グッズ", ""),
    2026, scrape.extract_dates, today="2026-12-27",
), None)

kitasenju_notice = audit_official_coverage.OfficialCandidate(
    "miffy", "miffy-dickbruna-event", official_sources._MIFFY_KITASENJU_NOTICE,
    "Flower Miffy Pop-Up Marche ルミネ北千住 2026年12月28日～2027年2月28日",
)
kitasenju_canonical = ev(
    id="mi-a37155", brand="miffy", sourceUrl=official_sources._MIFFY_KITASENJU_PRESS_RELEASE,
    startDate="2026-12-28", endDate="2027-02-28", locationName="ルミネ北千住 3F POP-UP SPACE",
)
check("北千住的官方轉載有正式場次時才標記已涵蓋", [
    audit_official_coverage.audit_candidates(
        [kitasenju_notice], current_events=events, today="2026-12-27",
    )[0].status for events in ([kitasenju_canonical], [])
], ["ignored", "needs_review"])
expired_kitasenju = audit_official_coverage.audit_candidates(
    [kitasenju_notice], today="2027-03-01",
)[0]
check("官方覆蓋依指定稽核日期判定展期結束", expired_kitasenju.reason,
      "official page appears expired")
with mock.patch.object(scrape, "_REJECTED", scrape.load_rejected()):
    check("維梅爾玩偶線上重販兩種網址均排除，原展覽頁不受影響", (
        scrape.is_rejected_url("https://prtimes.jp/main/html/rd/p/000000020.000186695.html"),
        scrape.is_rejected_url("https://prtimes.com/main/html/rd/p/000000020.000186695.html"),
        scrape.is_rejected_url("https://dickbruna.jp/news/202605/46308/"),
    ), (True, True, False))

roundup_after_yurakucho = audit_official_coverage.audit_candidates(
    [official_review_regressions[-1]],
    details_by_url={
        "https://www.kiddyland.co.jp/event/miffy_popup2026/": kiddy_incomplete_roundup,
    },
    current_events=[
        ev(id="mi-osaka-official", brand="miffy",
           title="Miffy miffy style POP UP SHOP in 大阪梅田", type="popup", city="Osaka",
           startDate="2026-10-31", endDate="2026-11-17",
           locationName="キデイランド大阪梅田店"),
        ev(id="mi-sapporo-official", brand="miffy",
           title="Miffy miffy style POP UP SHOP in 札幌", type="popup", city="Hokkaido",
           startDate="2026-11-06", endDate="2026-11-24", locationName="札幌アピア"),
    ],
    today="2026-10-20",
)
check("三城市總覽不要求已結束場次但仍要求未來場次",
      (roundup_after_yurakucho[0].status, roundup_after_yurakucho[0].event_ids),
      ("ignored", ("mi-osaka-official", "mi-sapporo-official")))

# 2026-10-23: official aliases, venue-specific dining, and source corrections.
for marker, venue in (("札幌アピア", "札幌アピア"), ("キデイランド大阪梅田店", "キデイランド大阪梅田店")):
    heading = f"「miffy style ミッフィースタイル」ポップアップショップが{marker}に期間限定オープン"
    check("Miffy單店標題取實際會場" + marker,
          official_sources._miffy_venue_from_title(heading), venue)
    check("Miffy單店標題保留popup識別" + marker,
          "POP UP SHOP" in official_sources._miffy_display_name(heading, "miffy style ミッフィースタイル"), True)
check("非popup不被Miffy店名規則覆蓋",
      official_sources._miffy_venue_from_title("札幌アピアの新商品"), "")
canonical_sapporo = ev(id="sapporo-old", brand="miffy", type="popup", city="Hokkaido",
    title="Miffy miffy style POP UP SHOP in 札幌", locationName="札幌アピア",
    startDate="2026-11-06", endDate="2026-11-24")
sapporo_alias = scrape.normalize_source_event(ev(id="sapporo-new", brand="miffy", type="popup",
    title="Miffy miffy style ミッフィースタイル", city="Hokkaido",
    sourceUrl="https://dickbruna.jp/news/202610/49227/"))
check("札幌官方別頁不能成為今日新增", scrape.is_same_event_for_update_diff(canonical_sapporo,sapporo_alias), True)
check("札幌大阪不同場次不合併", scrape.is_same_event_for_update_diff(canonical_sapporo,
    scrape.normalize_source_event(ev(brand="miffy",sourceUrl="https://dickbruna.jp/news/202610/49063/"))), False)
for url in (
    "https://dickbruna.jp/news/202610/49227/",
    "https://dickbruna.jp/news/202610/49063/",
):
    duplicate_page = audit_official_coverage.OfficialCandidate(
        "miffy", "miffy-dickbruna-event", url, "miffy style POP UP SHOP"
    )
    check("Miffy單店官方頁已有總表場次時不重複告警" + url,
          audit_official_coverage.audit_candidates(
              [duplicate_page], ignored_pages=audit_official_coverage.IGNORED_OFFICIAL_PAGES
          )[0].status,
          "ignored")
for rule in scrape.STRONG_EVENT_IDENTITY_RULES[:7]:
    alias = " ".join(group[0] for group in rule["patterns"][0])
    a=ev(brand=rule["brand"],type=next(iter(rule["types"])),title=alias,country="JP",startDate="2026-10-24")
    b=dict(a, id="other",type=next(iter(rule["types"])))
    check("明確主題穩定識別"+rule["concept"],scrape.is_same_event_for_update_diff(a,b),True)
    check("主題識別不同國家不合併"+rule["concept"],scrape.strong_event_identity_key(a)==scrape.strong_event_identity_key(dict(b,country="TW")),False)
for official, media in (
    (ev(brand="chiikawa", country="TW", startDate="2026-12-12", type="popup",
        locationName="臺中驛鐵道文化園區 A2"),
     {"sourceUrl": "https://sounova.com/anime/chiikawa-pop-up-store-taichung-2026",
      "locationName": "SouNova 少女星", "type": "campaign"}),
    (ev(brand="pokemon", type="new_product", startDate="2026-11-28", title="ゆきだるまぬいぐるみ"),
     {"title": "阿羅拉六尾、可達鴨、百變怪雪人玩偶", "city": "Tokyo"}),
    (ev(brand="pokemon", type="new_product", startDate="2026-12-05",
        title="ウインド・ウェーブ 最初のパートナー ぬいぐるみ"),
     {"title": "《寶可夢 風與波》御三家玩偶"}),
    (ev(brand="pokemon", type="new_product", startDate="2026-11-28", title="PIKA PIKA Fresh Farm"),
     {"title": "農場寶可夢周邊", "sourceUrl": "https://www.ndw.jp/pokemon-goods-261123-02/"}),
):
    official_key = scrape.strong_event_identity_key(official)
    check(f"官方與媒體只收一筆 {official['title'] or official['locationName']}",
          (bool(official_key), scrape.strong_event_identity_key(dict(official, **media))), (True, official_key))
    check(f"不同場期不共用主題識別 {official['title'] or official['locationName']}",
          scrape.strong_event_identity_key(dict(official, startDate="2027-08-20")) == official_key, False)
check("9090聯名活動頁是主辦公告", scrape.source_type_for_url("https://yz-store.com/en-tw/pages/9090-chiikawa"), "official_site")
check("9090普通網路商店商品頁不視為活動公告",
      scrape.source_type_for_url("https://yz-store.com/products/9090-shirt"), "media")
check("PR TIMES 兩個官網的同一新聞稿共用去重識別", (
    scrape.source_type_for_url("https://prtimes.com/main/html/rd/p/000002311.000022901.html"),
    scrape._real_source_url({"sourceUrl": "https://prtimes.com/main/html/rd/p/000002311.000022901.html?x=1"}),
), ("official_social", "https://prtimes.jp/main/html/rd/p/000002311.000022901.html"))
check("駁二、義享與梵谷展單一會場或商品公告標為官方，媒體報導仍分開", [
    scrape.source_type_for_url(url) for url in (
        "https://pier2.khcc.gov.tw/exhibition/info/2033/",
        "https://www.esky-mall.com.tw/News/all?code=c-Aw6sHEcpG78",
        "https://grand-van-gogh.com/The-Langlois-Bridge-at-Arles/merch/",
        "https://www.nownews.com/news/6901284",
    )
], ["official_site", "official_site", "official_site", "media"])
ceramic_url = "https://www.pokemon.co.jp/goods/2026/11/261120_go01.html"
ceramic_center = ev(brand="pokemon", type="new_product", startDate="2026-11-28",
                    sourceUrl=ceramic_url, locationName="ポケモンセンター")
check("同一官方新品的日文與全國門市寫法只算既有商品",
      scrape.is_same_event_for_update_diff(ceramic_center, dict(ceramic_center, locationName="日本全國 Pokémon Center")),
      True)
with mock.patch.object(scrape, "_REJECTED", scrape.load_rejected()):
    check("已核對的 9090 新聞總覽不再排入抓取，保留主辦完整巡迴表",
          (scrape.is_rejected_url("https://prtimes.jp/main/html/rd/p/000000211.000034263.html"),
           scrape.is_rejected_url("https://yz-store.com/en-tw/pages/9090-chiikawa")), (True, False))
    check("NOWnews 排除範圍僅及重複報導",
          (scrape.is_rejected_url("https://www.nownews.com/news/6899174"),
           scrape.is_rejected_url("https://www.nownews.com/news/6899708")), (True, False))
shizuoka_cafe = ev(brand="chiikawa", type="cafe", city="Shizuoka", startDate="2026-11-06",
                   endDate="2026-12-13",
                   sourceUrl="https://cafe.parco.jp/event/chiikawarestaurant_drinkT_shizuoka?area=031750")
shizuoka_release = scrape.normalize_source_event(shizuoka_cafe)
check("靜岡飲品攤改用 PARCO 新聞稿且不算今日新增",
      (shizuoka_release["sourceUrl"], shizuoka_release["sourceType"], scrape.is_same_event_for_update_diff(
          dict(shizuoka_cafe, id="ch-1f47f1"), dict(shizuoka_release, id="ch-1f47f1"))),
      ("https://prtimes.jp/main/html/rd/p/000004138.000003639.html", "official_social", True))
dining=ev(id="dining-tokyo",brand="miffy",type="cafe",city="Tokyo",
    sourceUrl="https://prtimes.jp/main/html/rd/p/000000334.000086964.html")
with mock.patch.object(scrape, "TODAY", "2026-12-23"):
    dining_rows, *_ = scrape.clean_events([dining])
    dining_repeat, *_ = scrape.clean_events(dining_rows)
check("Miffy餐廳拆成兩地獨立檔期",
      [(e["city"],e["startDate"],e["endDate"]) for e in dining_rows],
      [("Tokyo","2026-10-31","2027-01-24"),("Osaka","2026-11-26","2027-01-11")])
check("餐廳兩地清理可重複執行", len(dining_repeat), 2)
check("台北新品延期只修特定來源",
      scrape.normalize_source_event(ev(brand="pokemon",sourceUrl="https://www.nownews.com/news/6884725"))["startDate"],"2026-10-31")
check("日本同日新品不被台北延期改寫",
      scrape.normalize_source_event(ev(brand="pokemon",startDate="2026-10-24",sourceUrl="https://www.pokemon.co.jp/goods/2026/10/261016_to01.html"))["startDate"],"2026-10-24")
food_release = ev(
    brand="pokemon", type="new_product", startDate="2026-10-17", sourceTitle="やさしいクッキーが登場",
    sourceUrl="https://www.pokemon.co.jp/goods/2026/10/261009_fo01.html",
)
nonfood_release = ev(
    brand="pokemon", type="new_product", startDate="2026-10-24", sourceTitle="クリスマスじゅんびチュウ！",
    sourceUrl="https://www.pokemon.co.jp/goods/2026/10/261016_to01.html",
)
with mock.patch.object(scrape, "TODAY", "2026-10-24"):
    check("官方餅乾食品不納入商品", scrape.clean_events([food_release])[0], [])
    check("官方非食品商品不受影響", len(scrape.clean_events([nonfood_release])[0]), 1)
with mock.patch.object(scrape, "TODAY", "2026-12-24"):
    check("非食品即使符合收錄範圍也依一般新品時效移除", scrape.clean_events([nonfood_release])[0], [])
workshop=audit_official_coverage.OfficialCandidate("pokemon","pokemon-store-events","https://shop.pokemon.co.jp/ja/shop/pokemoncenter-kyoto/events/202610/000608.html","10月伝統工芸体験イベント開催！")
check("官方手作工作坊明確列為不收",audit_official_coverage.audit_candidates([workshop],ignored_pages=audit_official_coverage.IGNORED_OFFICIAL_PAGES)[0].status,"ignored")

check("一般販售餐具即使公司新聞稿也不收",scrape.is_general_retail_new_product(ev(brand="miffy",type="new_product",sourceTitle="スケーター ミッフィー食器 一般販売開始")),True)
check("明確店頭一般販售商品不誤刪",scrape.is_general_retail_new_product(ev(brand="miffy",type="new_product",sourceTitle="ミッフィー食器 一般販売開始",locationName="miffy style 原宿店")),False)
check("快閃店的餐具一般販售字眼不誤刪",scrape.is_general_retail_new_product(ev(brand="miffy",type="popup",sourceTitle="ミッフィー食器 一般販売開始")),False)
check("Pokexciting新聞日期不能充作活動日期",(scrape.normalize_source_event(ev(brand="pokemon",sourceUrl="https://www.tcpttw.com/life/2026/10/13/319676/"))["startDate"],scrape.normalize_source_event(ev(brand="pokemon",sourceUrl="https://www.tcpttw.com/life/2026/10/13/319676/"))["endDate"]),("2026-10-10","2026-10-11"))
christmas_official=ev(id="xmas-old",brand="chiikawa",country="JP",city="Chiba",title="吉伊卡哇聖誕市集",type="popup",locationName="豊砂公園",startDate="2026-11-24",endDate="2026-12-25")
christmas_media=ev(id="xmas-new",brand="chiikawa",country="JP",city="Tokyo",title="ちいかわクリスマスマーケット",type="campaign",locationName="幕張豊砂",startDate="2026-11-24",endDate="2026-12-25")
check("聖誕市集跨媒體標題類型城市誤植仍只是一筆",len(scrape.dedup_events([christmas_official,christmas_media])[0]),1)
check("同市集不同年度檔期不得合併",scrape.strong_event_identity_key(christmas_official)==scrape.strong_event_identity_key(dict(christmas_media,startDate="2027-11-24",endDate="2027-12-25")),False)

similar_left = ev(
    id="similar-left", brand="miffy", type="popup", city="Nagasaki",
    title="Miffy 生日季限定活動", locationName="ハウステンボス",
    startDate="2026-05-29", endDate="2026-08-30",
)
similar_right = ev(
    id="similar-right", brand="miffy", type="campaign", city="Tokyo",
    title="Miffy 生日季活動限定商品", locationName="豪斯登堡",
    startDate="2026-05-29", endDate="2026-08-30",
)
check("發布閘門攔截同場館同檔期但城市誤植的相似活動",
      bool(audit_similar_events.suspicious_pair(similar_left, similar_right)), True)
check("發布閘門不誤擋同日不同具體場館",
      audit_similar_events.suspicious_pair(
          similar_left,
          dict(similar_right, id="other-venue", city="Nagasaki", locationName="長崎美術館"),
      ),
      None)
check("發布閘門保留明確母子活動",
      audit_similar_events.suspicious_pair(
          similar_left,
          dict(similar_right, id="child", parentEventId="similar-left"),
      ),
      None)

health_metrics = scrape.new_run_metrics(
    scrape.DEFAULT_BRANDS,
    False,
    ("gemini", ["secret-key-marker-a", "secret-key-marker-b"]),
)
health_metrics["runDate"] = "2026-10-25"
health_metrics["brands"]["miffy"]["pendingArticles"] = 2
health_metrics["translationPendingCount"] = 1
health = write_health.build_health(
    [],
    {"date": "2026-10-25", "newEventCount": 0},
    health_metrics,
    now=datetime.fromisoformat("2026-10-25T16:20:00+08:00"),
)
check("健康快照公開積壓但不洩漏key內容",
      (
          health["status"],
          health["metrics"]["pendingArticleCount"],
          health["metrics"]["translationPendingCount"],
          health["metrics"]["keyCount"],
          "secret-key-marker" in str(health),
      ),
      ("limited", 2, 1, 2, False))
check("健康快照與正式資料一致時通過lint",
      data_lint.health_data_errors(
          [],
          {"date": "2026-10-25", "newEventCount": 0},
          health,
          {"updatedAt": health["generatedAt"]},
      ),
      [])

translation_only_metrics = scrape.new_run_metrics(
    scrape.DEFAULT_BRANDS,
    True,
    None,
)
translation_only_metrics["runDate"] = "2026-10-25"
translation_only_metrics["translationPendingCount"] = 1
translation_only_health = write_health.build_health(
    [],
    {"date": "2026-10-25", "newEventCount": 0},
    translation_only_metrics,
    now=datetime.fromisoformat("2026-10-25T16:20:00+08:00"),
)
check("僅有待翻譯結構化事件也會標示limited", (
    translation_only_health["status"],
    translation_only_health["metrics"]["translationPendingCount"],
), ("limited", 1))

with mock.patch.object(
    data_lint.agent_verify_candidates,
    "build_candidates",
    return_value=[{"id": "unexpected-candidate"}],
):
    candidate_count_errors = data_lint.health_data_errors(
        [],
        {"date": "2026-10-25", "newEventCount": 0},
        health,
        {"updatedAt": health["generatedAt"]},
    )
check("lint重新計算候選數而非盲信health快照",
      any("agentCandidateCount mismatch" in error for error in candidate_count_errors),
      True)

with mock.patch.object(
    write_health.agent_verify_candidates,
    "build_candidates",
    return_value=[{"id": "needs-review"}],
):
    candidate_health = write_health.build_health(
        [],
        {"date": "2026-10-25", "newEventCount": 0},
        {},
        now=datetime.fromisoformat("2026-10-25T16:20:00+08:00"),
    )
check("待人工確認候選會明確標示為limited",
      (
          candidate_health["status"],
          candidate_health["metrics"]["agentCandidateCount"],
      ),
      ("limited", 1))

stale_health_metrics = scrape.new_run_metrics(
    scrape.DEFAULT_BRANDS,
    False,
    ("gemini", ["key"]),
)
stale_health_metrics["runDate"] = "2026-10-24"
stale_health_metrics["brands"]["miffy"]["pendingArticles"] = 9
stale_health = write_health.build_health(
    [],
    {"date": "2026-10-25", "newEventCount": 0},
    stale_health_metrics,
    now=datetime.fromisoformat("2026-10-25T16:20:00+08:00"),
)
check("健康快照不沿用前一天的執行積壓",
      (
          stale_health["status"],
          stale_health["metrics"]["pendingArticleCount"],
          stale_health["metrics"]["aiBackend"],
      ),
      ("healthy", 0, "unknown"))

with tempfile.TemporaryDirectory() as processed_tmp:
    processed_path = Path(processed_tmp) / "processed.json"
    legacy_titles = [f"legacy title {i}" for i in range(2001)]
    legacy_titles.append("ちいかわ　新商品！")
    processed_path.write_text(
        json.dumps(legacy_titles, ensure_ascii=False),
        encoding="utf-8",
    )
    with mock.patch.object(scrape, "PROCESSED_JSON", processed_path):
        processed_cache = scrape.load_processed()
        normalized_hit = "ちいかわ 新商品" in processed_cache
        processed_cache.add("new title")
        scrape.save_processed(processed_cache)
        processed_payload = json.loads(processed_path.read_text(encoding="utf-8"))
        processed_reload = scrape.load_processed()
check("processed舊格式穩定遷移且不再隨機裁成2000筆",
      (
          processed_payload.get("schemaVersion"),
          len(processed_payload.get("titles", {})),
          normalized_hit,
          "new title" in processed_reload,
      ),
      (2, 2003, True, True))

shared_budget = scrape.allocate_processing_limits({
    "miffy": [{} for _ in range(5)],
    "pokemon": [{} for _ in range(10)],
    "chiikawa": [{} for _ in range(45)],
})
check("未用品牌額度自動借給積壓品牌且不提高總上限",
      (
          shared_budget["miffy"],
          shared_budget["pokemon"],
          shared_budget["chiikawa"],
          sum(shared_budget.values()),
      ),
      (5, 10, 24, 39))

queue_items = [
    {"title": "fresh media", "source": "media", "pubDate": "fresh"},
    {"title": "official", "source": "PR TIMES", "pubDate": "fresh"},
    {"title": "old media", "source": "media", "pubDate": "old"},
]
with mock.patch.object(
    scrape,
    "pubdate_age_days",
    side_effect=lambda value: {"fresh": 1, "old": 20}.get(value),
):
    queue_order = [
        item["title"]
        for item in sorted(queue_items, key=scrape.article_queue_sort_key)
    ]
check("新聞佇列官方優先且舊積壓不被每日新文餓死",
      queue_order,
      ["official", "old media", "fresh media"])

metric_items = [
    {
        "title": f"ミッフィー期間限定候補{i}",
        "description": "",
        "source": "PR TIMES",
        "pubDate": "",
        "link": f"https://example.com/{i}",
    }
    for i in range(15)
]
captured_metrics = []
with (
    mock.patch.object(scrape, "load_rejected", return_value={}),
    mock.patch.object(scrape, "load_env", return_value={}),
    mock.patch.object(scrape, "detect_ai_backend", return_value=("gemini", ["key"])),
    mock.patch.object(scrape, "load_events", return_value=[]),
    mock.patch.object(scrape, "load_published_baseline", return_value=([], "2026-10-24")),
    mock.patch.object(scrape, "fetch_miffy_events", return_value=[]),
    mock.patch.object(scrape, "fetch_official", return_value=metric_items),
    mock.patch.object(scrape, "fetch_rss", return_value=[]),
    mock.patch.object(scrape, "load_processed", return_value=set()),
    mock.patch.object(scrape, "save_processed"),
    mock.patch.object(scrape, "extract_event", return_value=None),
    mock.patch.object(scrape, "pubdate_age_days", return_value=0),
    mock.patch.object(scrape, "is_rejected_title", return_value=False),
    mock.patch.object(scrape, "save_events"),
    mock.patch.object(scrape, "clean_events", side_effect=lambda rows: (rows, 0, 0, 0)),
    mock.patch.object(scrape, "ai_dedup", side_effect=lambda rows, _rotator: (rows, 0)),
    mock.patch.object(scrape, "save_update_diff", return_value={"newEventCount": 0}),
    mock.patch.object(scrape, "save_run_metrics", side_effect=captured_metrics.append),
    mock.patch.object(scrape, "write_pending") as staged_media,
    mock.patch.object(scrape.time, "sleep"),
):
    scrape.run(["miffy"])
check("模擬執行不觸碰正式翻譯待辦且空執行生成空清單",
      staged_media.call_args_list, [mock.call(scrape.TODAY, [])])
check("超出每日額度的候選保留原始標題、來源與品牌供核對",
      [(item["brand"], item["title"], bool(item["url"])) for item in captured_metrics[0]["unattemptedArticles"]],
      [("miffy", "ミッフィー期間限定候補8", True), ("miffy", "ミッフィー期間限定候補9", True)])

rss_limit_response = scrape.requests.Response()
rss_limit_response.status_code = 429
rss_limit_response.headers["Retry-After"] = "2"
rss_ok_response = mock.Mock(content=b"<rss><channel/></rss>")
with mock.patch.object(scrape.requests, "get", side_effect=[rss_limit_response, rss_ok_response]) as fetch, \
        mock.patch.object(scrape.time, "sleep") as pause:
    check("新聞來源短暫限流後只重試一次，合法空資料仍是成功",
          (scrape.fetch_rss("ちいかわ", False), fetch.call_count, pause.call_args.args), ([], 2, (2,)))
rss_limit_response.headers["Retry-After"] = "3600"
with mock.patch.object(scrape.requests, "get", return_value=rss_limit_response) as fetch:
    try:
        scrape.fetch_rss("ちいかわ", False)
    except scrape.RSSFetchError as error:
        limited_feed = str(error)
    else:
        limited_feed = "missing error"
    check("長時間限流保留失敗訊號並尊重 Retry-After", (limited_feed, fetch.call_count), ("HTTP 429", 1))
failed_rss_metrics = {
    "runDate": "2026-12-12", "rssSourceFailures": [{"brand": "pokemon", "locale": "JP", "reason": "HTTP 429"}],
}
failed_rss_health = write_health.build_health([], {"date": "2026-12-12"}, failed_rss_metrics)
check("新聞來源抓取失敗即使待處理歸零也維持 limited",
      (failed_rss_health["status"], failed_rss_health["metrics"]["rssSourceFailureCount"]), ("limited", 1))
retired_rss_metrics = {
    "runDate": "2026-12-12", "rssSourceFailures": [{"brand": "chiikawa", "locale": "JP", "reason": "HTTP 429"}],
    "structuredSourceFailures": ["chiikawa"],
}
retired_rss_health = write_health.build_health([], {"date": "2026-12-12"}, retired_rss_metrics)
check("舊吉伊卡哇來源失敗不列入現行兩品牌健康紀錄",
      (retired_rss_health["status"], set(retired_rss_health["brands"]), retired_rss_health["metrics"]["rssSourceFailureCount"],
       retired_rss_health["metrics"]["structuredSourceFailureCount"]), ("healthy", {"miffy", "pokemon"}, 0, 0))
check("常設店稽核拒絕已停用品牌",
      "stores.json inactive brands: chiikawa" in data_lint.store_data_errors({"chiikawa": {}}), True)
with mock.patch.object(scrape, "load_env", side_effect=AssertionError):
    try:
        scrape.run(["chiikawa"])
    except ValueError:
        inactive_brand_rejected = True
    else:
        inactive_brand_rejected = False
check("直接呼叫抓取停用品牌會在讀取環境前拒絕", inactive_brand_rejected, True)
with (mock.patch.object(verify_links, "_CHECK_CACHE", {}),
      mock.patch.object(verify_links, "_raw_fetch", return_value=(False, 403, "")),
      mock.patch.object(verify_links, "_reader_markdown_fetch", return_value="むちゃうま!!ちいかわ寿司") as retry_reader):
    check("吉伊卡哇壽司官方總表遇防爬時啟用有限重抓",
          (verify_links.check_url("https://chiikawa-info.jp/ck_sushi.html#new_chitose-2026-11-27"),
           retry_reader.call_args.kwargs), ((True, 200), {"retry_transient": True}))
metric_brand = captured_metrics[0]["brands"]["miffy"]
check("單品牌處理上限留下可見積壓而不標記processed",
      (
          metric_brand["eligibleArticles"],
          metric_brand["processedArticles"],
          metric_brand["pendingArticles"],
          metric_brand["capReached"],
      ),
      (15, 13, 2, True))

# Opening-date guard must recognize the actual quoted OBANYAKI shop name.
obanyaki_fixture = '「CHIIKAWA OBANYAKI in TAIPEI」常設店舗を2026年11月21日（土）にグランドオープン。場所：台北市大同區赤峰街41巷9號'
obanyaki_event = ev(brand="chiikawa", type="store", startDate="2026-11-21",
                    sourceTitle='「CHIIKAWA OBANYAKI in TAIPEI」台北店オープン')
check("OBANYAKI明確開幕日不被清除",
      scrape.clear_unsubstantiated_store_dates(obanyaki_event, obanyaki_fixture), False)
unrelated_opening = dict(obanyaki_event)
check("OBANYAKI不能借用其他店的開幕日",
      scrape.clear_unsubstantiated_store_dates(unrelated_opening,
          '「別のショップ」2026年11月21日にグランドオープン'), True)
check("台北大判燒常設店納入官方稽核",
      [x.name for x in audit_chiikawa_stores.extract_obanyaki_store(obanyaki_fixture)],
      ["CHIIKAWA OBANYAKI in TAIPEI"])
check("台北大判燒快閃不能當常設店",
      audit_chiikawa_stores.extract_obanyaki_store(obanyaki_fixture.replace("常設店舗", "期間限定")), [])
mini_product = scrape.normalize_source_event(ev(brand="pokemon", type="new_product",
    sourceUrl="https://www.nownews.com/news/6886951", title="台灣寶可夢中心10月底新品",
    sourceTitle="台灣寶可夢中心10月底新品！迷你持有物系列登場",
    startDate="2026-10-31"))
check("10月底報導只列新迷你持有物避免重複延期商品",
      (mini_product["title"], "蛋糕架" in mini_product["summaryZh"], mini_product["sourceType"]),
      ("Pokémon Center TAIPEI 迷你持有物系列", False, "media"))
other_product = scrape.normalize_source_event(ev(brand="pokemon", type="new_product",
    sourceUrl="https://www.nownews.com/news/6884725", title="合眾延期商品",
    sourceTitle="台北寶可夢中心10/24新品", startDate="2026-10-24"))
check("延期公告優先於媒體標題的原定日期",
      ("蛋糕架" in other_product["summaryZh"], other_product["startDate"]),
      (True, "2026-10-31"))

mini_hubs = scrape.normalize_source_event(ev(
    id="mini-hubs", brand="pokemon", type="new_product", country="TW", city="Taipei",
    title="台北寶可夢中心 新品開賣", startDate="2026-10-30", createdAt="2026-10-30",
    locationName="Pokémon Center TAIPEI",
    sourceTitle="台北寶可夢中心 新品10/31開賣！5款迷你持有物每款150元",
    sourceUrl="https://pokemonhubs.com/news/pokemon-center-taipei-mini-held-items/",
))
check("台北迷你持有物媒體文改用實體店開賣日並標為媒體",
      (mini_hubs["startDate"], mini_hubs["title"], mini_hubs["sourceType"]),
      ("2026-10-31", "Pokémon Center TAIPEI 迷你持有物系列", "media"))
check("台北迷你持有物跨媒體來源具有相同穩定身分",
      scrape.strong_event_identity_key(mini_product),
      scrape.strong_event_identity_key(mini_hubs))
check("台北迷你持有物跨媒體重複只留一筆",
      len(scrape.dedup_events([mini_product, mini_hubs])[0]), 1)

erabu_official = scrape.normalize_source_event(ev(
    id="erabu-official", brand="pokemon", type="new_product", country="JP",
    title="Pokémon Center ピックアップテーマ「えらぶ」のイラストを使用したグッズ",
    startDate="2026-11-07", locationName="日本全國 Pokémon Center",
    sourceUrl="https://www.pokemon.co.jp/goods/2026/10/261030_to01.html",
))
erabu_media = scrape.normalize_source_event(ev(
    id="erabu-media", brand="pokemon", type="new_product", country="JP",
    title="Pokémon Timeless Adventure 周邊登場", startDate="2026-11-07",
    sourceTitle="ポケモン30周年テーマ「えらぶ」を描いたグッズ「Pokémon Timeless Adventure」",
    sourceUrl="https://www.ndw.jp/pokemon-goods-261030-04/",
))
check("えらぶ官方頁與媒體轉載具有相同穩定身分",
      scrape.strong_event_identity_key(erabu_official),
      scrape.strong_event_identity_key(erabu_media))
erabu_rows, _ = scrape.dedup_events([erabu_media, erabu_official])
check("えらぶ跨來源重複只留官方資料",
      (len(erabu_rows), erabu_rows[0]["id"], erabu_media["sourceType"]),
      (1, "erabu-official", "media"))
party_official = scrape.normalize_source_event(ev(
    id="party-official", brand="pokemon", type="new_product", country="JP",
    title="キミだけの「てもち」が作れるカスタマイズグッズがポケモンセンターに登場",
    startDate="2026-11-07", locationName="日本全國 Pokémon Center",
    sourceUrl="https://www.pokemon.co.jp/goods/2026/10/261030_to02.html",
))
check("同日My Pokémon Party與えらぶ主題一般周邊保持分開",
      len(scrape.dedup_events([erabu_official, party_official])[0]), 2)
check("新聞稿、品牌官網與媒體依網域分類",
      [scrape.source_type_for_url(url) for url in (
          "https://prtimes.jp/main/html/rd/p/example.html",
          "https://www.pokemon.co.jp/goods/example.html",
          "https://chiikawapark-tokyo.jp/news/example/",
          "https://contents-abema.com/chiikawa-christmas-market/",
          "https://www.ndw.jp/example/",
      )],
      ["official_social", "official_site", "official_site", "official_site", "media"])

marche_old = ev(id="marche-old", brand="miffy", type="popup", city="Kanagawa",
    title="Flower Miffy Pop-Up Marche", locationName="横浜赤レンガ倉庫 2号館1F",
    startDate="2026-11-06", endDate="2026-12-08")
marche_alias = ev(id="marche-alias", brand="miffy", type="campaign", city="Kanagawa",
    title="Miffy Flower Miffy Pop-Up Marche", locationName="Flower Miffy Pop-Up Marche",
    sourceTitle="Flower Miffy Pop-Up Marche 横浜赤レンガ倉庫にオープン",
    startDate="2026-11-06", endDate="2026-12-08")
check("橫濱Marche跨媒體類型仍為同場", scrape.special_activity_key(marche_old), scrape.special_activity_key(marche_alias))
marche_later = dict(marche_alias, startDate="2027-11-06")
check("橫濱Marche不同年度不合併", scrape.is_same_event_for_update_diff(marche_old, marche_later), False)
check("Marche官方頁取實際場館不是品牌名稱",
      official_sources._miffy_venue_from_title('「Flower Miffy Pop-Up Marche」が横浜赤レンガ倉庫に期間限定オープン', 'Flower Miffy Pop-Up Marche'),
      "横浜赤レンガ倉庫 2号館1F")
check("Marche購物特典不改變快閃類型",
      official_sources._miffy_type('Flower Miffy Pop-Up Marche 横浜赤レンガ倉庫', '', 'キャンペーン'), "popup")

# Taipei Xinyi A9 aliases must not create a new event or evade the release gate.
xinyi_official = ev(id="xinyi-official", brand="chiikawa", type="popup", country="TW", city="Taipei",
    title="吉伊卡哇 POP UP STORE 新光三越台北信義新天地",
    locationName="新光三越台北信義新天地 A9 9F 宴會展演館",
    startDate="2026-10-07", endDate="2026-11-15",
    sourceUrl="https://chiikawa-info.jp/p26/pus_smtk/index.html")
xinyi_media = dict(xinyi_official, id="xinyi-media", title="吉伊卡哇快閃店 台北信義新光三越登場",
    locationName="信義新光三越", sourceUrl="https://universe.oneone.com.tw/posts/6969", sourceType="media")
check("信義A9場館簡稱共用穩定身分", scrape.special_activity_key(xinyi_official), scrape.special_activity_key(xinyi_media))
check("信義A9跨媒體重複只留一筆", len(scrape.dedup_events([xinyi_official, xinyi_media])[0]), 1)
check("信義A9媒體別名不算新情報", scrape.build_update_diff([xinyi_official], [xinyi_media])["newEventCount"], 0)
check("信義A9別名重複阻擋發布", bool(audit_similar_events.suspicious_pair(xinyi_official, xinyi_media)), True)
check("信義不同A11館不可誤併", scrape.is_same_event_for_update_diff(xinyi_official,
    dict(xinyi_media, locationName="新光三越台北信義新天地 A11 6F")), False)
check("信義A9不同檔期不可誤併", scrape.is_same_event_for_update_diff(xinyi_official,
    dict(xinyi_media, startDate="2027-10-07", endDate="2027-11-15")), False)
check("台中中港不可誤併信義A9", scrape.is_same_event_for_update_diff(xinyi_official,
    dict(xinyi_media, city="Taichung", locationName="新光三越台中中港店")), False)

# Daily verification 2026-11-02: media aliases and multi-branch Castella cards.
party_media = ev(id="party-media", brand="pokemon", type="new_product", country="JP",
    title="寶可夢客製化周邊登場", startDate="2026-11-07", locationName="ポケモンセンター",
    sourceTitle="1025匹から自分だけの「てもち」を作れるグッズ",
    sourceUrl="https://www.ndw.jp/pokemon-goods-261030-05/")
check("Party媒體與官方共用身分", scrape.special_activity_key(party_media), scrape.special_activity_key(party_official))
check("Party別名重複只留一筆", len(scrape.dedup_events([party_official, party_media])[0]), 1)
check("Party重複阻擋發布", bool(audit_similar_events.suspicious_pair(party_official, party_media)), True)
check("Party別名不是今日新增", scrape.build_update_diff([party_media], [party_official])["newEventCount"], 0)
check("Party不同國家不併", scrape.is_same_event_for_update_diff(party_official, dict(party_media, country="TW")), False)
check("Party不同發售日不併", scrape.is_same_event_for_update_diff(party_official, dict(party_media, startDate="2027-11-07")), False)
kyoto_shop = "ちいかわベビーカステラ 京都錦店（2026年11月18日OPEN） 京都府京都市中京区鍛冶屋町205番地 GOODS オリジナルグッズ 入店予約"
kyoto_event = official_sources._chiikawa_kyoto_castella_event(kyoto_shop)
check("京都開幕日期與常設店型態", (kyoto_event["startDate"], kyoto_event["endDate"], kyoto_event["city"], kyoto_event["type"]), ("2026-11-18", "", "Kyoto", "store"))
check("京都不採旁邊的抽選日期", official_sources._chiikawa_kyoto_castella_event("2026年11月4日 抽選受付 " + kyoto_shop)["startDate"], "2026-11-18")
check("京都缺開幕卡不可猜日期", official_sources._chiikawa_kyoto_castella_event(kyoto_shop.replace("（2026年11月18日OPEN）", "")), None)
check("京都無周邊不入庫", official_sources._chiikawa_kyoto_castella_event(kyoto_shop.replace("GOODS オリジナルグッズ", "")), None)
castella_cards = '<title>ちいかわ ベビーカステラ | ちいかわもぐもぐ本舗</title><h3>ちいかわベビーカステラ 小樽店</h3><h3>ちいかわベビーカステラ 京都錦店<br>（2026年11月18日OPEN）</h3><h3>ちいかわベビーカステラ京都錦店の入店予約について</h3>'
check("同頁小樽與京都分店都列入常設店稽核", [x.name for x in audit_chiikawa_stores.extract_mogumogu_stores(castella_cards)], ["ちいかわベビーカステラ 小樽店", "ちいかわベビーカステラ 京都錦店"])
check("京都商品與開幕母體不拆紀錄", scrape.special_activity_key(dict(kyoto_event, id="old", title="吉伊卡哇京都錦市場新店開幕", startDate="")), scrape.special_activity_key(kyoto_event))

check("錦市場不同業態店不可誤併", scrape.special_activity_key(ev(brand="chiikawa", type="store", city="Kyoto", country="JP", title="吉伊卡哇京都錦市場新店開幕", locationName="錦市場")), None)
check("未來新Castella分店不可漏接", [x.name for x in audit_chiikawa_stores.extract_mogumogu_stores('<title>Castella</title><h3>ちいかわベビーカステラ 神戸店</h3><h3>ちいかわベビーカステラ 京都錦店の入店予約について</h3>')], ["ちいかわベビーカステラ 神戸店"])

# Daily verification 2026-11-03: restock dates must come from the story.
pixel_source = "像素皮卡丘 11/7 台北寶可夢中心再到貨！毛絨玩具、吉祥物價格與購買資訊"
pixel_input = ev(brand="pokemon", country="TW", type="new_product", startDate="2026-10-30",
    title="像素皮卡丘 台北寶可夢中心再到貨", sourceTitle=pixel_source,
    summaryZh="10月30日開賣", sourceUrl="https://pokemonhubs.com/news/pixel-pikachu-pokemon-center-taipei-restock-2026/")
pixel_fixed = scrape.normalize_source_event(pixel_input, ref_year=2026,
    page_text="PChome 11月6日販售。相關文章 UNIQLO 新加坡10月30日開賣")
check("補貨日取原標題不取AI摘要或線上販售與相關文章", pixel_fixed["startDate"], "2026-11-07")
check("空白分隔實體店再到貨日期", scrape._taiwan_store_sale_date("2026 年 11 月 7 日（六）在 Pokémon Center TAIPEI 再到貨。", 2026), "2026-11-07")
check("無販售訊號不把文章日期當開賣日", scrape._taiwan_store_sale_date("11/3 像素皮卡丘新聞", 2026), "")
check("無效補貨日期不接受", scrape._taiwan_store_sale_date("11/31 再到貨", 2026), "")
check("台北寶可夢實體開賣日採來源明示的跨年年份", [
    scrape._taiwan_store_sale_date("2027年1月1日在台北門市發售", 2026),
    scrape._taiwan_store_sale_date("開賣日為 2027/1/1", 2026),
    scrape._taiwan_store_sale_date("將在1月1日（五）2027年元旦當天推出新品", 2026),
    scrape._taiwan_store_sale_date("2026年1月1日發售，另有2027年元旦活動", 2026),
    scrape._taiwan_store_sale_date("12月25日門市開賣。2027年元旦另有更新", 2026),
], ["2027-01-01", "2027-01-01", "2027-01-01", "2026-01-01", "2026-12-25"])
check("台北寶可夢來源明示同月日的年份優先於標題預設年", scrape.normalize_source_event(
    ev(brand="pokemon", type="new_product", startDate="2026-01-01",
       sourceTitle="台北寶可夢中心新品1月1日開賣", locationName="Pokémon Center TAIPEI"),
    page_text="<p>新品於1月1日（五）2027年元旦在台北門市發售。</p>",
    ref_year=2026,
)["startDate"], "2027-01-01")
check("3COINS 一般上架排除，實體快閃和角色專賣店不受影響", [
    scrape.is_variety_store_launch("３ＣＯＩＮＳ 寶可夢聯名商品", "<p>武昌門市與網路同步開賣。</p>"),
    scrape.is_variety_store_launch("3 COINS 寶可夢聯名開賣",
                                  "<p>常設門市到貨。</p><p>米飛兔快閃店登場。</p>"),
    scrape.is_variety_store_launch("3COINS 寶可夢聯名快閃店", ""),
    scrape.is_variety_store_launch("3COINS 聯名情報",
                                  "<p>3COINS 將在百貨舉辦期間限定 POP-UP STORE。</p>"),
    scrape.is_variety_store_launch("台北寶可夢中心元旦新品", "<p>前三天發放入店整理券。</p>"),
], [True, True, False, False, False])
check("Kiddy Land 閉店公告不當成活動，閉店紀念商品仍可稽核", [
    official_sources.is_kiddy_store_closure_notice("2027年1月31日(日) miffy style神戸店 閉店のお知らせ"),
    official_sources.is_kiddy_store_closure_notice("miffy style 神戸店 閉店記念ノベルティ"),
], [True, False])
check("來源無日期不採生成摘要日期", scrape.normalize_source_event(dict(pixel_input,
    startDate="", sourceTitle="台北寶可夢中心商品消息"), ref_year=2026)["startDate"], "")

# Okinawa event venue must not inherit Tokyo from the product brand.
banana = ev(brand="chiikawa", country="JP", city="Tokyo", locationName="東京ばな奈ワールド",
            sourceUrl="https://dtimes.jp/post-1436887/")
banana_fixed = scrape.normalize_source_event(banana)
check("東京香蕉沖繩會場校正", banana_fixed["city"], "Okinawa")
check("東京香蕉沖繩實際樓層", banana_fixed["locationName"], "サンエー浦添西海岸 PARCO CITY 2階センタープラザ")
check("東京香蕉沖繩官方檔期", (banana_fixed["startDate"], banana_fixed["endDate"]), ("2026-10-30", "2026-11-08"))
check("其他東京香蕉場次不改城市", scrape.normalize_source_event(dict(banana, sourceUrl="https://dtimes.jp/post-other/"))["city"], "Tokyo")
check("其他品牌不採沖繩校正", scrape.normalize_source_event(dict(banana, brand="miffy"))["city"], "Tokyo")

# Christmas menu articles share the existing venue campaign identity.
winter_parent = ev(brand="miffy", type="campaign", country="JP", startDate="2026-11-06", title="ミッフィー・クリスマス", locationName="ハウステンボス")
for menu in ("ミッフィーのサンタチーズケーキバー", "ミッフィーのストロベリーティーオーレ"):
    detail = dict(winter_parent, type="cafe", title=menu, sourceTitle=menu)
    check("Christmas menu identity " + menu, scrape.special_activity_key(detail), scrape.special_activity_key(winter_parent))
    check("Other venue menu separate " + menu, scrape.special_activity_key(dict(detail, locationName="神戸店")) == scrape.special_activity_key(winter_parent), False)

# Daily verification 2026-11-07: cross-media venue identity and popup dates.
banana_parent = ev(brand="chiikawa", country="JP", type="popup", title="東京ばな奈 沖縄", startDate="2026-10-30")
banana_detail = dict(banana_parent, type="new_product", title="東京ばな奈 限定バッグ", locationName="PARCO CITY")
check("Okinawa banana cross-type identity", scrape.special_activity_key(banana_parent), scrape.special_activity_key(banana_detail))
check("Other banana venue separate", scrape.special_activity_key(dict(banana_detail, locationName="秋田")) == scrape.special_activity_key(banana_parent), False)
check("Other banana period separate", scrape.special_activity_key(dict(banana_detail, startDate="2026-12-01")) == scrape.special_activity_key(banana_parent), False)
zuoying = ev(brand="pokemon", sourceUrl="https://news.pchome.com.tw/society/news586/20261105/index-79388506644076290002.html", startDate="2026-11-05", endDate="2026-11-29")
fixed = scrape.normalize_source_event(zuoying)
check("Zuoying popup dates not anniversary", (fixed["startDate"],fixed["endDate"]), ("2026-11-13","2026-11-22"))
check("Other article dates unchanged", scrape.normalize_source_event(dict(zuoying,sourceUrl="https://example.com/other"))["startDate"], "2026-11-05")

tour = ev(brand="chiikawa", sourceUrl="https://mezamashi.media/articles/-/359207", locationName="全國5箇所")
check("Pocket tour generic row selects concrete Tokyo venue", scrape.normalize_source_event(tour)["locationName"], "池袋PARCO 本館6F 0% IKEBUKURO")
check("Pocket specific Osaka stop preserved", scrape.normalize_source_event(dict(tour, locationName="天王寺ミオ", city="Osaka"))["city"], "Osaka")
check("Other tour source unchanged", scrape.normalize_source_event(dict(tour, sourceUrl="https://example.com/tour"))["locationName"], "全國5箇所")

# Daily verification: same Kalos goods, unrelated roundup dates, named store opening.
kalos = ev(brand="pokemon", country="TW", type="new_product", title="Pokémon Timeless Adventure 卡洛斯", startDate="2026-11-14")
check("Kalos media identity", scrape.special_activity_key(kalos), scrape.special_activity_key(dict(kalos,title="台北新品",sourceTitle="30週年卡洛斯週邊")))
check("Kalos other period separate", scrape.special_activity_key(kalos) == scrape.special_activity_key(dict(kalos,startDate="2026-12-14")), False)
kobe = ev(brand="chiikawa",sourceUrl="https://kobe-journal.com/archives/5635643478.html",startDate="2026-11-13",endDate="2026-12-13")
check("Kobe popup not stamp rally", (scrape.normalize_source_event(kobe)["startDate"],scrape.normalize_source_event(kobe)["endDate"]), ("2026-11-11","2026-11-25"))
check("Other Kobe source unchanged", scrape.normalize_source_event(dict(kobe,sourceUrl="https://example.com/"))["startDate"], "2026-11-13")
nagano = ev(brand="chiikawa",sourceUrl="https://report.iko-yo.net/articles/35571")
check("Nagano opening date", scrape.normalize_source_event(nagano)["startDate"], "2026-11-24")
check("Other shop date unchanged", scrape.normalize_source_event(dict(nagano,sourceUrl="https://example.com/" )).get("startDate", ""), nagano.get("startDate", ""))

# Clinic venue metadata is bounded separately; overseas non-JP/TW venues are excluded.
clinic_fixture = '<title>ちいかわクリニック 華山</title><meta name="description" content="2026/12/18(金)～2027/1/10(日)華山1914文化創意産業園區 中2館にて「ちいかわクリニック POP UP STORE」を開催！">'
check("Clinic explicit cross-year period", (official_sources._clinic_event(
    clinic_fixture, "kazan", today="2027-01-10",
) or {}).get("endDate"), "2027-01-10")
check("Clinic is omitted the day after closing", official_sources._clinic_event(
    clinic_fixture, "kazan", today="2027-01-11",
), None)
check("Clinic overseas excluded", official_sources._clinic_event(clinic_fixture, "seoul"), None)
check("Clinic missing period rejected", official_sources._clinic_event('<title>clinic</title>', "tokyo"), None)
check("Clinic media wrong dates corrected", scrape.normalize_source_event(ev(brand="chiikawa",sourceUrl="https://sounova.com/anime/chiikawa-clinic-pop-up-store-taiwan"))["startDate"], "2026-12-18")
clinic_from_pr = scrape.normalize_source_event(ev(brand="chiikawa",sourceUrl="https://prtimes.jp/main/html/rd/p/000000412.000001117.html"))
check("Clinic JP generic becomes Tokyo venue", clinic_from_pr["locationName"], "東京駅一番街 東京キャラクターストリートいちばんプラザ")
check("Clinic aliases use official aggregate source", clinic_from_pr["sourceUrl"], "https://chiikawa-info.jp/p26/chiikawaclinic/index.html#tokyo")
with mock.patch.object(scrape, "_REJECTED", scrape.load_rejected()):
    check("Online holiday campaign blocked", scrape.is_rejected_url("https://prtimes.jp/main/html/rd/p/000000181.000050227.html"), True)
    check("Other Miffy release allowed", scrape.is_rejected_url("https://prtimes.jp/main/html/rd/p/000000182.000050227.html"), False)


with tempfile.TemporaryDirectory() as clinic_tmp:
    import audit_chiikawa_subpages as clinic_audit
    clinic_path = Path(clinic_tmp) / "events.json"
    clinic_rows = [dict(brand="chiikawa", id=slug, sourceUrl=official_sources.CLINIC_BASE + slug + ".html") for slug in official_sources.CLINIC_VENUES]
    clinic_path.write_text(json.dumps(clinic_rows), encoding="utf-8")
    check("Clinic complete venue coverage maps parent", official_sources.CLINIC_BASE + "index.html" in clinic_audit.load_parsed_event_pages(clinic_path), True)
    clinic_path.write_text(json.dumps(clinic_rows[:-1]), encoding="utf-8")
    check("Clinic incomplete venue coverage remains review", official_sources.CLINIC_BASE + "index.html" in clinic_audit.load_parsed_event_pages(clinic_path), False)
    clinic_fragment_rows = [dict(
        brand="chiikawa", id=slug,
        sourceUrl=official_sources.CLINIC_BASE + "index.html#" + slug,
    ) for slug in official_sources.CLINIC_VENUES]
    clinic_path.write_text(json.dumps(clinic_fragment_rows), encoding="utf-8")
    check("Clinic complete aggregate fragments map parent", official_sources.CLINIC_BASE + "index.html" in clinic_audit.load_parsed_event_pages(clinic_path), True)
    clinic_path.write_text(json.dumps(clinic_fragment_rows[:-1]), encoding="utf-8")
    check("Clinic incomplete aggregate fragments remain review", official_sources.CLINIC_BASE + "index.html" in clinic_audit.load_parsed_event_pages(clinic_path), False)

clinic_shop = scrape.normalize_source_event(ev(brand="chiikawa", type="popup", endDate="2026-12-24", sourceUrl="https://yashion.jp/event/46928/"))
check("Clinic permanent shop goods are not popup", clinic_shop["type"], "new_product")
check("Clinic permanent shop has no invented end", clinic_shop["endDate"], "")
check("Clinic permanent shop precise venue", "mori 3F" in clinic_shop["locationName"], True)
check("Other shop article unchanged", scrape.normalize_source_event(ev(brand="chiikawa", type="popup", sourceUrl="https://yashion.jp/event/other"))["type"], "popup")

# Daily verification 2026-11-14: media aliases preserve official venue identity.
for source, target in [
    ("https://news.infoseek.co.jp/article/20261113bgmania20262704040/", "https://chiikawa-info.jp/p26/chiikawaclinic/index.html#tokyo"),
    ("https://collabo-cafe.com/events/collabo/chiikawa-nov-popup-ekimaru-jr-kyoto-2026/", "https://chiikawa-info.jp/p26/pus_ekky/index.html"),
]:
    check("Media resolves official venue " + source, scrape.normalize_source_event(ev(brand="chiikawa",sourceUrl=source))["sourceUrl"], target)
    check("Other brand alias unchanged " + source, scrape.normalize_source_event(ev(brand="miffy",sourceUrl=source))["sourceUrl"], source)
with mock.patch.object(scrape, "_REJECTED", scrape.load_rejected()):
    check("Broad retail tuner excluded", scrape.is_rejected_url("https://prtimes.jp/main/html/rd/p/000000004.000135390.html"), True)
    check("Other manufacturer release unaffected", scrape.is_rejected_url("https://prtimes.jp/main/html/rd/p/000000005.000135390.html"), False)

# ── 結語 ──────────────────────────────────────────────────────────────────────
utsunomiya_url = "https://utsunomiya.goguynet.jp/2026/11/14/chiikawa_tobu-2/"
check("Utsunomiya Christmas goods resolve popup identity", scrape.normalize_source_event(ev(brand="chiikawa", sourceUrl=utsunomiya_url))["sourceUrl"], "https://chiikawa-info.jp/p26/pus_tbun/index.html")
check("Other Utsunomiya article unchanged", scrape.normalize_source_event(ev(brand="chiikawa", sourceUrl=utsunomiya_url.replace("tobu-2", "other")))["sourceUrl"], utsunomiya_url.replace("tobu-2", "other"))
check("Other brand Utsunomiya unchanged", scrape.normalize_source_event(ev(brand="miffy", sourceUrl=utsunomiya_url))["sourceUrl"], utsunomiya_url)

for source, target, city, venue, start, end in [
    ("https://ure.pia.co.jp/articles/-/3560227", "https://chiikawa-info.jp/p26/chiikawaclinic/index.html#tokyo", "Tokyo", "", "", ""),
    ("https://collabo-cafe.com/events/collabo/chiikawa-nov-popup-aeonmall-hanyu-2026/", "https://chiikawa-info.jp/p26/pus_ahny/index.html", "Saitama", "", "", ""),
    ("https://collabo-cafe.com/events/collabo/chiikawa-muchauma-sushi-popup-new-chitose-2026/", "https://chiikawa-info.jp/ck_sushi.html#new_chitose-2026-11-27", "Chitose", "", "", ""),
]:
    result = scrape.normalize_source_event(ev(brand="chiikawa",sourceUrl=source))
    check("Nov16 official identity " + source, result["sourceUrl"], target)
    check("Nov16 venue city " + source, result["city"], city)
    check("Nov16 other brand preserved " + source, scrape.normalize_source_event(ev(brand="miffy",sourceUrl=source))["sourceUrl"], source)


# Nov18: apparel launch and challenge-page audit regressions.
check("Crocs shoe launch excluded", scrape.is_apparel_new_product(ev(type="new_product", title="寶可夢 Crocs 聯名鞋")), True)
check("Footwear popup retained", scrape.is_apparel_new_product(ev(type="popup", title="Crocs 快閃店", summaryZh="鞋款", locationName="Tokyo", startDate="2026-11-18", endDate="2026-11-30")), False)
import verify_links as vl
with mock.patch.object(vl, "_raw_fetch", return_value=(True, 200, "<title>Just a moment...</title>")), mock.patch.object(vl.requests, "get") as get:
    get.return_value.status_code = 200
    get.return_value.content = b"<title>Official source</title><h2>Stores</h2>"
    check("HTTP200 challenge invokes reader", vl.fetch_html("https://example.com"), "<title>Official source</title><h2>Stores</h2>")
    get.return_value.content = b"<title>Just a moment...</title>"
    check("Reader challenge rejected", vl.fetch_html("https://example.com"), "")
vl._CHECK_CACHE.clear()
with mock.patch.object(vl, "_raw_fetch", side_effect=[
    (True, 200, "<title>Just a moment...</title>"),
    (True, 200, "Title: Official source"),
]) as raw_fetch:
    check("check_url rejects direct HTTP200 challenge", vl.check_url("https://challenge.example/direct"), (True, 200))
    check("check_url HTTP200 challenge uses proxy", raw_fetch.call_count, 2)
vl._CHECK_CACHE.clear()
with mock.patch.object(vl, "_proxy_fetch", return_value=(False, 403, "")) as proxy_fetch, mock.patch.object(
    vl, "_raw_fetch", return_value=(False, 403, "")
), mock.patch.object(
    vl, "_reader_markdown_fetch", return_value="<title>Official Chiikawa page</title>"
) as markdown_fetch:
    check("check_url Chiikawa 403 uses canonical markdown fallback", vl.check_url(
        "https://chiikawa-info.jp/p26/current/index.html"
    ), (True, 200))
    check("check_url does not repeat failed preferred proxy", proxy_fetch.call_count, 1)
    check("check_url requests Chiikawa markdown fallback", markdown_fetch.call_count, 1)
with mock.patch.object(vl, "_reader_markdown_fetch", return_value=(
    '<a href="https://chiikawa-info.jp/p26/pus_example/index.html">Current popup</a>'
)):
    check("Official PUS listing corroborates exact protected child", vl._official_listing_confirms_url(
        "https://chiikawa-info.jp/p26/pus_example/index.html", 20
    ), True)
    check("Official PUS listing rejects an unlisted child", vl._official_listing_confirms_url(
        "https://chiikawa-info.jp/p26/pus_other/index.html", 20
    ), False)
vl._CHECK_CACHE.clear()
vl._OFFICIAL_LISTING_CACHE.clear()
with mock.patch.object(vl, "_proxy_fetch", return_value=(False, 403, "")), mock.patch.object(
    vl, "_raw_fetch", return_value=(False, 403, "")
), mock.patch.object(vl, "_reader_markdown_fetch", side_effect=[
    "", '<a href="https://chiikawa-info.jp/p26/pus_example/index.html">Current popup</a>'
]):
    check("Listing corroboration cannot satisfy return_text callers", vl.check_url(
        "https://chiikawa-info.jp/p26/pus_example/index.html", return_text=True
    ), (False, 403, ""))
clinic_page_fixture = '<title>Clinic</title><meta name="description" content="2026/11/27(金)～2026/12/24(木)東京駅一番街にて「ちいかわクリニック POP UP STORE」を開催">'
check("Clinic parser cites official aggregate with venue fragment", (official_sources._clinic_event(
    clinic_page_fixture, "tokyo", today="2026-12-24",
) or {}).get("sourceUrl"), "https://chiikawa-info.jp/p26/chiikawaclinic/index.html#tokyo")
challenge = mock.Mock(status_code=200, content=b"## chiikawa-info.jp\n## Performing security verification")
reader_page = mock.Mock(status_code=200, content=(
    "Title: ちいかわらんど ｜ スパイラルキュート\n"
    "## ちいかわらんど(常設店)\n"
    "### [ちいかわらんど 原宿店](https://chiikawa-info.jp/land/harajuku/)\n"
    "## ちいかわらんど POP UP SHOP\n"
    "### [ちいかわらんど POP UP SHOP大分](https://chiikawa-info.jp/p26/example/index.html)\n"
).encode("utf-8"))
with mock.patch.object(vl, "_raw_fetch", return_value=(True, 200, "<title>Just a moment...</title>")), mock.patch.object(
    vl.requests, "get", side_effect=[challenge, challenge, reader_page]
) as get:
    compatible = vl.fetch_html("https://chiikawa-info.jp/ck_land")
    check("Chiikawa reader markdown cache-busts challenge", any("chara_radar=" in call.args[0] for call in get.call_args_list), True)
    reader_headers = [call.kwargs["headers"] for call in get.call_args_list]
    check("Canonical reader cache remains enabled", (
        "X-No-Cache" not in reader_headers[0],
        reader_headers[1].get("X-No-Cache"),
        "X-No-Cache" not in reader_headers[2],
    ), (True, "true", True))
    check("Reader markdown keeps official permanent section", [store.name for store in audit_chiikawa_stores.extract_info_permanent_stores(compatible)], ["ちいかわらんど 原宿店"])
check("Reader markdown title remains parser compatible", [store.name for store in audit_chiikawa_stores.extract_taipei_store(vl._reader_markdown_as_html("Title: CHIIKAWA SHOP in TAIPEI(2025/12/27(土)～)"))], ["CHIIKAWA SHOP in TAIPEI"])
check("Markdown challenge detected", vl._is_challenge_page("Title: Just a moment...\n## Performing security verification"), True)
check("Reader terminal 404 rejected", vl._is_unusable_reader_page(
    "Warning: Target URL returned error 404: Not Found"
), True)
check("Reader terminal 410 rejected", vl._is_unusable_reader_page(
    "Warning: Target URL returned error 410: Gone"
), True)
magical_store_url = "https://chiikawa-info.jp/magical_s.html"
cached_store_challenge = mock.Mock(status_code=200, content=b"Title: Just a moment...")
valid_magical_store = mock.Mock(
    status_code=200,
    content="## まじかるちいかわストア(常設店)\n### まじかるちいかわストア名古屋パルコ店".encode(),
)
with (
    mock.patch.object(vl, "_raw_fetch", return_value=(False, 403, "")),
    mock.patch.object(vl, "_polite_wait"),
    mock.patch.object(vl.time, "sleep"),
    mock.patch.object(vl.requests, "get", side_effect=[cached_store_challenge] * 4 + [valid_magical_store]) as get,
):
    magical_page = vl.fetch_html(magical_store_url, timeout=30, retry_transient=True)
    check("Chiikawa store audit retries a cached reader challenge once",
          ([store.name for store in audit_chiikawa_stores.extract_info_permanent_stores(magical_page)],
           get.call_count, get.call_args.kwargs["timeout"]),
          (["まじかるちいかわストア名古屋パルコ店"], 5, 20))
gone_magical_store = mock.Mock(
    status_code=200, content=b"Warning: Target URL returned error 410: Gone",
)
with (
    mock.patch.object(vl, "_raw_fetch", return_value=(False, 403, "")),
    mock.patch.object(vl, "_polite_wait"),
    mock.patch.object(vl.time, "sleep"),
    mock.patch.object(vl.requests, "get", side_effect=[cached_store_challenge] * 3 + [gone_magical_store]) as get,
):
    check("Chiikawa store audit does not retry a permanently unavailable listing",
          (vl.fetch_html(magical_store_url, retry_transient=True), get.call_count), ("", 4))
check("Reader rate warning with cached content remains usable", vl._is_unusable_reader_page(
    "Warning: Target URL returned error 429: Too Many Requests\n## Current official schedule"
), False)
check("Taipei homepage evidence remains usable", [store.name for store in audit_chiikawa_stores.extract_taipei_store("<h3>CHIIKAWA SHOP in TAIPEI</h3> 2025年12月27日 台北市中山區長安西路19號")], ["CHIIKAWA SHOP in TAIPEI"])
with mock.patch.object(audit_chiikawa_stores, "fetch_html", return_value="<html>unexpected official response</html>"):
    try:
        audit_chiikawa_stores.fetch_official_stores()
        empty_store_source_blocked = False
    except RuntimeError:
        empty_store_source_blocked = True
    check("Nonempty official page with zero stores blocks audit", empty_store_source_blocked, True)
proxy_challenge = mock.Mock(status_code=200, text="Title: Just a moment...\nPerforming security verification")
proxy_official = mock.Mock(status_code=200, text="Title: Official Chiikawa page\n## Store")
with mock.patch.object(official_sources.requests, "get", side_effect=[proxy_challenge, proxy_official]) as proxy_get, mock.patch.object(official_sources, "_polite_wait"):
    check("Fresh reader challenge falls back to canonical", official_sources._proxy_markdown("https://chiikawa-info.jp/index.html", fresh=True), proxy_official.text)
    check("Official source canonical request keeps reader cache", (
        proxy_get.call_args_list[0].kwargs["headers"].get("X-No-Cache"),
        "X-No-Cache" not in proxy_get.call_args_list[1].kwargs["headers"],
    ), ("true", True))
with mock.patch.object(vl, "_raw_fetch", return_value=(True, 200, "<title>Official</title>")):
    check("Normal source preserved", vl.fetch_html("https://example.com"), "<title>Official</title>")
with mock.patch.object(audit_chiikawa_subpages, "fetch_html", return_value="<html>unexpected response</html>"):
    try:
        audit_chiikawa_subpages.fetch_homepage_links()
        empty_blocked = False
    except RuntimeError:
        empty_blocked = True
    check("Empty official coverage blocks publication", empty_blocked, True)
home_listing = '<a href="/p26/home_current/index.html">Current event</a>'
pus_listing = '<a href="/p26/pus_current/index.html">Current popup</a>'
with mock.patch.object(audit_chiikawa_subpages, "fetch_html", side_effect=lambda url: {
    audit_chiikawa_subpages.HOME_URL: home_listing,
    audit_chiikawa_subpages.PUS_URL: pus_listing,
}.get(url, "")) as coverage_fetch:
    coverage_links = audit_chiikawa_subpages.fetch_homepage_links()
    check("Chiikawa coverage uses canonical PUS URL", [call.args[0] for call in coverage_fetch.call_args_list], [
        audit_chiikawa_subpages.HOME_URL, audit_chiikawa_subpages.PUS_URL,
    ])
    check("Chiikawa coverage unions home and PUS", len(coverage_links), 2)
with mock.patch.object(audit_chiikawa_subpages, "fetch_html", side_effect=lambda url: {
    audit_chiikawa_subpages.HOME_URL: home_listing,
    audit_chiikawa_subpages.PUS_URL: "",
    audit_chiikawa_subpages.PUS_FALLBACK_URL: pus_listing,
}.get(url, "")) as fallback_coverage_fetch:
    fallback_coverage_links = audit_chiikawa_subpages.fetch_homepage_links()
    check("Chiikawa coverage falls back to official extensionless PUS", (
        [call.args[0] for call in fallback_coverage_fetch.call_args_list],
        len(fallback_coverage_links),
    ), ([
        audit_chiikawa_subpages.HOME_URL,
        audit_chiikawa_subpages.PUS_URL,
        audit_chiikawa_subpages.PUS_FALLBACK_URL,
    ], 2))
with mock.patch.object(audit_chiikawa_subpages, "fetch_html", side_effect=lambda url: home_listing if url == audit_chiikawa_subpages.HOME_URL else ""):
    try:
        audit_chiikawa_subpages.fetch_homepage_links()
        missing_pus_blocked = False
    except RuntimeError:
        missing_pus_blocked = True
    check("Missing Chiikawa PUS listing blocks publication", missing_pus_blocked, True)
unknown_link = audit_chiikawa_subpages.ChiikawaLink(
    "https://chiikawa-info.jp/p26/unknown_current/index.html", "Unknown current event"
)
with mock.patch.object(audit_chiikawa_subpages, "fetch_html", return_value=""):
    try:
        audit_chiikawa_subpages.fetch_review_details([unknown_link], {})
        missing_detail_blocked = False
    except RuntimeError:
        missing_detail_blocked = True
    check("Unclassified Chiikawa detail fetch failure blocks publication", missing_detail_blocked, True)
expired_link = audit_chiikawa_subpages.ChiikawaLink(
    "https://chiikawa-info.jp/p26/pus_expired/index.html",
    "ちいかわPOP UP STORE 新光三越(2026/10/7(水)～11/15(日))",
)
with mock.patch.object(audit_chiikawa_subpages, "fetch_html") as expired_fetch:
    expired_details = audit_chiikawa_subpages.fetch_review_details(
        [expired_link], {}, today="2026-11-18"
    )
    check("Expired official listing does not require blocked child", (
        expired_link.url in expired_details, expired_fetch.call_count,
    ), (True, 0))
expired_listing_html = """
<h3><a href="/p26/pus_aonr/index.html">ちいかわPOP UP STORE 0%OKINAWA</a></h3>
2026年6月5日(金)～8月30日(日)
イオンモール沖縄ライカム 2F 0%OKINAWA
<h3><a href="/p26/pus_current/index.html">ちいかわPOP UP STORE 現行会場</a></h3>
2026年11月28日(土)～12月13日(日)
"""
listing_context_links = audit_chiikawa_subpages.extract_p26_links(expired_listing_html)
check("Official PUS link keeps adjacent schedule context", [
    (link.url.rsplit("/p26/", 1)[1], link.title) for link in listing_context_links
], [
    ("pus_aonr/index.html", "ちいかわPOP UP STORE 0%OKINAWA(2026年6月5日(金)～8月30日(日))"),
    ("pus_current/index.html", "ちいかわPOP UP STORE 現行会場(2026年11月28日(土)～12月13日(日))"),
])
with mock.patch.object(audit_chiikawa_subpages, "fetch_html") as listing_context_fetch:
    listing_context_details = audit_chiikawa_subpages.fetch_review_details(
        listing_context_links, {}, today="2026-11-18"
    )
    check("Expired adjacent PUS schedule avoids protected child", (
        listing_context_links[0].url in listing_context_details,
        listing_context_fetch.call_args_list[0].args[0],
    ), (
        True, listing_context_links[1].url,
    ))
check("Press-release source type mismatch fails lint", len(data_lint.source_metadata_errors([
    ev(id="bad-pr", sourceUrl="https://prtimes.jp/main/html/rd/p/example.html", sourceType="official_site")
])), 1)
published_events = json.loads(data_lint.EVENTS_JSON.read_text(encoding="utf-8-sig"))
waffle = next(event for event in published_events if event.get("id") == "mi-994ad0")
check("Miffy PR replacement metadata stays synchronized", (
    waffle["sourceType"], "Dtimes" in waffle["sourceTitle"],
), ("official_social", False))
sushi_fixture = """
### [むちゃうま!!ちいかわ寿司 POP UP STORE 新千歳空港](https://chiikawa-info.jp/p26/muchauma-chiikawasushi/new_chitose/index.html)
2026年11月27日(金)～12月20日(日)
新千歳空港 国内線旅客ターミナルビル 2階 センタープラザにて開催！
### [【終了】むちゃうま!!ちいかわ寿司 POP UP STORE 横浜スカイビル](https://chiikawa-info.jp/p26/muchauma-chiikawasushi/yokohama/index.html)
2026年10月22日(木)～11月1日(日)
横浜スカイビル 8階 イベントスペース byマルイにて開催！
"""
sushi_events = official_sources._chiikawa_sushi_events_from_text(
    sushi_fixture, correct_city=scrape.correct_city, today="2026-11-18"
)
check("Chiikawa Sushi official index keeps only current venue", len(sushi_events), 1)
check("Chiikawa Sushi official index preserves published identity", (
    sushi_events[0]["id"], sushi_events[0]["city"], sushi_events[0]["startDate"],
    sushi_events[0]["endDate"], sushi_events[0]["sourceUrl"],
), (
    "ch-2fc781", "Chitose", "2026-11-27", "2026-12-20",
    "https://chiikawa-info.jp/ck_sushi.html#new_chitose-2026-11-27",
))
tw_sushi_fixture = """
### [むちゃうま!!ちいかわ寿司 POP UP STORE 華山](https://chiikawa-info.jp/p26/muchauma-chiikawasushi/taipei/index.html)
2026年12月18日(金)～2027年1月10日(日)
華山1914文化創意産業園區 中2館にて開催！
"""
tw_sushi = official_sources._chiikawa_sushi_events_from_text(
    tw_sushi_fixture, correct_city=scrape.correct_city, today="2026-11-18"
)
check("Chiikawa Sushi Taiwan venue is not mislabeled JP", (
    tw_sushi[0]["country"], tw_sushi[0]["city"],
), ("TW", "Taipei"))
future_sushi = official_sources._chiikawa_sushi_events_from_text(
    sushi_fixture.replace("2026年11月27日", "2027年11月27日").replace(
        "12月20日", "2027年12月20日", 1
    ), correct_city=scrape.correct_city, today="2027-01-01"
)
check("Chiikawa Sushi reused slug gets a new annual identity", (
    future_sushi[0]["id"] != "ch-2fc781",
    future_sushi[0]["sourceUrl"],
), (True, "https://chiikawa-info.jp/ck_sushi.html#new_chitose-2027-11-27"))
with mock.patch.object(official_sources, "_proxy_markdown", return_value=""), mock.patch.object(
    official_sources, "fetch_html", return_value=""
):
    try:
        official_sources.fetch_chiikawa_sushi_popups()
        missing_sushi_blocked = False
    except RuntimeError:
        missing_sushi_blocked = True
    check("Missing Chiikawa Sushi source records structured failure", missing_sushi_blocked, True)
with mock.patch.object(official_sources, "_proxy_markdown", return_value="unexpected layout"):
    try:
        official_sources.fetch_chiikawa_sushi_popups()
        malformed_sushi_blocked = False
    except RuntimeError:
        malformed_sushi_blocked = True
    check("Malformed Chiikawa Sushi source records structured failure", malformed_sushi_blocked, True)

# Public UI copy is zh-TW only; original Japanese stays available for identity
# matching and source verification without ever becoming a frontend fallback.
check("Japanese kana is rejected from public display", (
    display_zh.contains_japanese_display("ちいかわ快閃店"),
    display_zh.contains_japanese_display("イオンモール成田"),
    display_zh.contains_japanese_display("Pokémon Center 出張所 in 東京"),
    display_zh.contains_japanese_display("特設会場で先着販売"),
    display_zh.contains_japanese_display("京都四条河原町店"),
), (True, True, True, True, True))
check("Traditional Chinese address separator remains valid",
      display_zh.contains_japanese_display("東京・池袋"), False)
gransta_raw = {
    "brand": "chiikawa",
    "id": "ch-a27833",
    "type": "popup",
    "country": "JP",
    "city": "Tokyo",
    "title": "「ちいかわ」×「東京ばな奈」快閃店",
    "locationName": "グランスタ東京",
    "sourceTitle": "ちいかわ×東京ばな奈 POP UP",
    "startDate": "2026-11-24",
    "endDate": "2026-12-07",
    "needReservation": False,
    "hasLimitedGoods": True,
    "sourceUrl": "https://example.test/gransta",
}
translated_gransta = display_zh.apply_event_display({
    **gransta_raw,
    "titleZh": "吉伊卡哇 × 東京香蕉（Tokyo Banana）快閃店",
    "locationNameZh": "GRANSTA 東京 POP UP GRANSTA GREEN（JR東京站1樓閘內）",
    "summaryZh": "販售吉伊卡哇與東京香蕉聯名限定商品。",
    "tags": ["快閃店", "限定商品"],
}, approve_current=True)
check("Display translation preserves internal Japanese identity", (
    translated_gransta["title"],
    translated_gransta["locationName"],
    translated_gransta["titleZh"],
    translated_gransta["locationNameZh"],
    translated_gransta["displaySourceHash"],
), (
    "「ちいかわ」×「東京ばな奈」快閃店",
    "グランスタ東京",
    "吉伊卡哇 × 東京香蕉（Tokyo Banana）快閃店",
    "GRANSTA 東京 POP UP GRANSTA GREEN（JR東京站1樓閘內）",
    display_zh.display_source_fingerprint(gransta_raw),
))
fresh_gransta = dict(gransta_raw)
check("Verified display copy carries only across the same fingerprint", (
    display_zh.carry_event_display(translated_gransta, fresh_gransta),
    fresh_gransta.get("titleZh"),
    display_zh.event_display_errors(fresh_gransta),
), (True, translated_gransta["titleZh"], []))
changed_gransta = dict(gransta_raw, locationName="東京ビッグサイト")
stale_gransta = display_zh.apply_event_display({
    **translated_gransta,
    "locationName": "東京ビッグサイト",
})
check("Changed source identity cannot reuse or re-stamp stale display copy", (
    display_zh.carry_event_display(translated_gransta, changed_gransta),
    stale_gransta.get("displaySourceHash"),
), (False, None))
check("City and reservation changes invalidate translated copy", (
    display_zh.carry_event_display(translated_gransta, dict(gransta_raw, city="Osaka")),
    display_zh.carry_event_display(translated_gransta, dict(gransta_raw, needReservation=True)),
), (False, False))
source_proof = display_zh.apply_event_display({
    "brand": "chiikawa",
    "id": "source-proof",
    "title": "ちいかわポップアップストア",
    "locationName": "東京駅",
    "titleZh": "吉伊卡哇快閃店",
    "locationNameZh": "東京站",
    "summaryZh": "販售限定周邊商品。",
    "tags": ["快閃店"],
    "sourceTitle": "ちいかわポップアップストア",
    "startDate": "2026-11-24",
    "endDate": "2026-12-07",
}, approve_current=True)
check("Original Japanese source title is allowed",
      display_zh.event_display_errors(source_proof), [])
bad_display_errors = display_zh.event_display_errors({
    "id": "bad-display",
    "titleZh": "ちいかわ快閃店",
    "locationNameZh": "",
    "summaryZh": "繁中摘要",
    "tags": ["限定商品"],
})
check("Missing or Japanese public translation is blocked", (
    any("titleZh contains Japanese" in error for error in bad_display_errors),
    any("blank public display field locationNameZh" in error for error in bad_display_errors),
    any("stale public translation fingerprint" in error for error in bad_display_errors),
), (True, True, True))
corrected_identity = {
    "title": "same title",
    "locationName": "old venue",
    "type": "popup",
    "country": "JP",
    "city": "Tokyo",
    "startDate": "2026-10-10",
    "endDate": "2026-10-11",
    "titleZh": "相同標題",
    "locationNameZh": "舊場館",
    "summaryZh": "活動於舊場館舉辦。",
    "tags": ["快閃店"],
    "displaySourceHash": "old",
}
corrected_snapshot = scrape.display_identity_snapshot(corrected_identity)
corrected_identity["locationName"] = "corrected venue"
scrape.invalidate_changed_display_identity(corrected_identity, corrected_snapshot)
check("Source venue correction invalidates unchanged public copy", (
    corrected_identity.get("titleZh"),
    corrected_identity.get("locationNameZh"),
    corrected_identity.get("summaryZh"),
    corrected_identity.get("tags"),
    corrected_identity.get("displaySourceHash"),
), (None, None, None, None, None))
corrected_dates = {
    "title": "same title",
    "locationName": "same venue",
    "type": "popup",
    "country": "JP",
    "city": "Tokyo",
    "startDate": "2026-10-13",
    "endDate": "",
    "titleZh": "10月13日活動",
    "locationNameZh": "相同場館",
    "summaryZh": "活動於10月13日舉辦。",
    "tags": ["快閃店"],
    "displaySourceHash": "old",
}
date_snapshot = scrape.display_identity_snapshot(corrected_dates)
corrected_dates.update(startDate="2026-10-10", endDate="2026-10-11")
scrape.invalidate_changed_display_identity(corrected_dates, date_snapshot)
check("Source date correction invalidates dated public copy", (
    corrected_dates.get("titleZh"),
    corrected_dates.get("summaryZh"),
    corrected_dates.get("displaySourceHash"),
), (None, None, None))

simplified_event = display_zh.apply_event_display({
    "brand": "pokemon", "id": "simplified", "type": "popup",
    "country": "JP", "city": "Tokyo", "title": "internal",
    "locationName": "internal", "sourceTitle": "internal",
    "startDate": "2026-12-01", "endDate": "2026-12-02",
    "titleZh": "宝可梦快闪店", "locationNameZh": "东京车站一楼",
    "summaryZh": "现场贩卖限定商品。", "tags": ["限定商品"],
}, approve_current=True)
check("Simplified Chinese public copy is blocked", (
    display_zh.contains_simplified_display("宝可梦快闪店"),
    any("simplified Chinese" in error for error in display_zh.event_display_errors(simplified_event)),
    simplified_event.get("displaySourceHash"),
), (True, True, None))

mito_raw = official_sources._chiikawa_popup_event(
    "水戸エクセル本館",
    "https://chiikawa-info.jp/p26/pus_mtes/index.html",
    "2026-12-04",
    "2026-12-20",
    correct_city=scrape.correct_city,
)
mito_display = display_zh.apply_event_display(mito_raw)
check("New Mito official popup uses exact-fingerprint zh-TW override", (
    display_zh.display_source_fingerprint(mito_raw),
    mito_display.get("titleZh"),
    mito_display.get("locationNameZh"),
    display_zh.event_display_errors(mito_display),
), (
    "fe1d55a0803d74d0f41e",
    "吉伊卡哇快閃店 水戶 EXCEL 本館",
    "水戶 EXCEL 本館",
    [],
))

december_popup_specs = [
    ("sgom", "そごう大宮店", "7階 催事場", "2026-12-18", "2027-01-12", "Saitama"),
    ("kthn", "近鉄百貨店奈良店", "3階 催事場", "2026-12-18", "2027-01-04", "Nara"),
    ("amsr", "イオンモール新利府", "2F ライブスクエア", "2026-12-18", "2027-01-05", "Miyagi"),
    ("tsts", "高崎髙島屋", "6階 催会場", "2026-12-16", "2027-01-04", "Gunma"),
    ("aksr", "イオンモール木更津", "1F サウスアトリウム", "2026-12-16", "2026-12-27", "Chiba"),
    ("ticg", "臺中驛鐵道文化園區 A2", "臺中市中區台灣大道一段1號", "2026-12-12", "2027-02-14", "Taichung"),
    ("asmn", "イオンモール佐野新都市", "1F グランサックス前", "2026-12-11", "2026-12-27", "Tochigi"),
    ("amsd", "イオンモール下田", "1F 中央北口前通路", "2026-12-11", "2026-12-27", "Aomori"),
    ("mfmg", "マルイファミリー溝口", "4F 溝ノ口テラス", "2026-12-11", "2027-01-10", "Kanagawa"),
    ("mtes", "水戸エクセル本館", "3階 特設会場", "2026-12-04", "2026-12-20", "Ibaraki"),
]
for slug, venue, floor_or_address, start, end, city in december_popup_specs:
    translations = [
        display_zh.apply_event_display(official_sources._chiikawa_popup_event(
            venue, f"https://chiikawa-info.jp/p26/pus_{slug}/index.html", start, end,
            location=location, correct_city=scrape.correct_city,
        ))
        for location in (f"{venue} {floor_or_address}", "")
    ]
    country = "TW" if city == "Taichung" else "JP"
    check(f"Chiikawa December POP UP accepts both official venue layouts: {slug}",
          [(row["country"], row["city"], display_zh.event_display_errors(row))
           for row in translations],
          [(country, city, []), (country, city, [])])

kiddy_product_raw = [
    {
        "brand": "miffy", "id": "mi-6b73fb", "type": "new_product",
        "country": "JP", "city": "",
        "title": "Miffy miffy style 限定 干支ひつじ アイテム",
        "locationName": "miffy style 各店",
        "sourceTitle": (
            "2026年12月5日(土)発売予定!miffy style 限定 干支ひつじ "
            "アイテム - キデイランド"
        ),
        "startDate": "2026-12-05", "endDate": "",
        "needReservation": False, "hasLimitedGoods": True,
    },
    {
        "brand": "miffy", "id": "mi-9a386e", "type": "new_product",
        "country": "JP", "city": "Kyoto",
        "title": "Miffy miffy style 京都四条河原町限定 ミッフィーマスコット",
        "locationName": "miffy style 京都四条河原町店",
        "sourceTitle": (
            "2026年12月5日(土)発売予定!miffy style 京都四条河原町限定 "
            "ミッフィーマスコット - キデイランド"
        ),
        "startDate": "2026-12-05", "endDate": "",
        "needReservation": False, "hasLimitedGoods": True,
    },
]
kiddy_product_display = [
    display_zh.apply_event_display(dict(event)) for event in kiddy_product_raw
]
check("New Kiddy Land products use exact-fingerprint zh-TW overrides", (
    [display_zh.display_source_fingerprint(event) for event in kiddy_product_raw],
    [event.get("titleZh") for event in kiddy_product_display],
    [display_zh.event_display_errors(event) for event in kiddy_product_display],
), (
    ["d6b173ac7cd927949c67", "13bfb0aaa2439b24dc40"],
    [
        "miffy style 生肖羊系列限定商品",
        "miffy style 京都四條河原町店限定巫女造型米飛兔小布偶",
    ],
    [[], []],
))

translation_metrics = {"translationPendingCount": 0}
pending_metrics = {"translationPendingCount": 0}
new_year_miffy = display_zh.apply_event_display({
    "brand": "miffy", "id": "mi-fe3169", "type": "campaign", "country": "JP", "city": "",
    "title": "Miffy miffy style 各店ノベルティデイ", "locationName": "miffy style 各店＋キデイランド対象店",
    "sourceTitle": "2027年1月1日(金・祝)～スタート!miffy style 各店ノベルティデイ - キデイランド",
    "startDate": "2027-01-01", "endDate": "", "needReservation": False, "hasLimitedGoods": True,
})
check("miffy style 新年贈禮與同日的生肖玩偶合併顯示，贈完為止", (
    new_year_miffy.get("displaySourceHash"),
    "2,970 日圓" in new_year_miffy.get("summaryZh", ""),
    "送完為止" in new_year_miffy.get("summaryZh", ""),
    display_zh.event_display_errors(new_year_miffy),
), ("c75d2ead99361b3b42c0", True, True, []))
with mock.patch.object(scrape, "TODAY", "2026-12-05"):
    ready, pending_ids, pending_urls = scrape.translated_events_only(
        [dict(gransta_raw)], [translated_gransta], "test", translation_metrics
    )
    pending_ready, changed_pending_ids, changed_pending_urls = scrape.translated_events_only(
        [dict(gransta_raw, locationName="東京ビッグサイト")],
        [translated_gransta], "test", pending_metrics
    )
    expired_official = [
        ev(id="closed-popup", type="popup", startDate="2026-09-18", endDate="2026-09-27"),
        ev(id="old-opening", type="store", startDate="2026-07-18"),
        ev(id="old-menu", type="cafe", startDate="2026-07-17"),
    ]
    expired_translation_metrics = {"translationPendingCount": 0}
    expired_ready, expired_ids, expired_urls = scrape.translated_events_only(
        expired_official, [], "expired test", expired_translation_metrics,
    )
check("官方已過期活動與開幕不計待翻譯",
      (expired_ready, expired_ids, expired_urls, expired_translation_metrics["translationPendingCount"]),
      ([], set(), set(), 0))
pending_kept = scrape.replace_in_place(
    [translated_gransta],
    [],
    lambda event: (
        event.get("id") not in changed_pending_ids
        and event.get("sourceUrl") not in changed_pending_urls
    ),
)
withdrawn_removed = scrape.replace_in_place(
    [translated_gransta],
    [],
    lambda event: True,
)
check("Structured sources carry exact translations and hold changed identities", (
    len(ready), pending_ids, pending_urls, translation_metrics["translationPendingCount"],
    len(pending_ready), changed_pending_ids, changed_pending_urls,
    pending_metrics["translationPendingCount"], len(pending_kept), len(withdrawn_removed),
), (
    1, set(), set(), 0,
    0, {gransta_raw["id"]}, {gransta_raw["sourceUrl"]}, 1, 1, 0,
))
check("All published events have zh-TW display fields", [
    error for event in published_events for error in display_zh.event_display_errors(event)
], [])
cleaned_public_events, *_ = scrape.clean_events(published_events)
check("Daily cleanup preserves verified display on active published events", [
    error for event in cleaned_public_events
    for error in display_zh.event_display_errors(
        display_zh.apply_event_display(scrape.normalize_display_terms(event))
    )
], [])

# A manually verified media item may still use a shorter store name. Cleanup
# canonicalizes its venue, so its translation must match the new fingerprint.
galar_original = {
    "id": "po-taipei-galar-20261212", "brand": "pokemon", "type": "new_product",
    "country": "TW", "city": "Taipei", "locationName": "Pokémon Center TAIPEI",
    "title": "Pokémon Center TAIPEI Pokémon Timeless Adventure 伽勒爾系列",
    "sourceTitle": "寶可夢中心12月中新品！「聖誕樹皮卡丘、土王雪橇」線上再到貨",
    "sourceUrl": "https://www.nownews.com/news/6898831", "sourceType": "media",
    "startDate": "2026-12-12", "endDate": "", "createdAt": "2026-12-13",
    "needReservation": False, "hasLimitedGoods": False,
    "titleZh": "台北寶可夢中心 Pokémon Timeless Adventure 伽勒爾系列",
    "locationNameZh": "台北寶可夢中心", "summaryZh": "台北寶可夢中心推出伽勒爾地區系列。",
    "tags": ["寶可夢", "伽勒爾"], "displaySourceHash": "a2a3b54d1884df68511a",
}
with mock.patch.object(scrape, "TODAY", "2026-12-16"):
    cleaned_galar, *_ = scrape.clean_events([galar_original])
galar = display_zh.apply_event_display(cleaned_galar[0])
check("台北伽勒爾新品的已驗證繁中在場館正規化後仍可發布", (
    galar.get("displaySourceHash"), galar["locationNameZh"], display_zh.event_display_errors(galar),
), ("b5d040b1bf7559c5e62c", "台北寶可夢中心（新光三越台北信義新天地 A11 館 3 樓）", []))
rescheduled_galar = display_zh.apply_event_display(dict(galar, startDate="2026-12-19"))
check("伽勒爾新品日期變動時仍須重新確認譯文", bool(display_zh.event_display_errors(rescheduled_galar)), True)
frontend_source = (data_lint.ROOT / "js" / "app.js").read_text(encoding="utf-8")
city_map_match = re.search(r"const CITY_LABELS = \{(.*?)\};", frontend_source, re.DOTALL)
frontend_city_keys = set(re.findall(
    r"\b([A-Z][A-Za-z]+)\s*:", city_map_match.group(1) if city_map_match else ""
))
check("Frontend renders translated event fields only", (
    "event?.titleZh" in frontend_source,
    "event?.locationNameZh" in frontend_source,
    '${escapeHtml(event.title)}' not in frontend_source,
    "CITY_LABELS[event.city] || event.city" not in frontend_source,
    "等待繁中整理" in frontend_source,
), (True, True, True, True, True))
check("Frontend has a Chinese label for every published city", sorted(
    {event.get("city") for event in published_events if event.get("city")}
    - frontend_city_keys
), [])
check("AI extraction explicitly requests zh-TW display fields", (
    '"titleZh"' in scrape.EXTRACT_PROMPT,
    '"locationNameZh"' in scrape.EXTRACT_PROMPT,
), (True, True))

# Gransta popup media aliases share one venue/product/date identity.
gransta = ev(brand="chiikawa", country="JP", type="popup", title="東京ばな奈", locationName="グランスタ東京", startDate="2026-11-24")
gransta_media = dict(gransta, type="new_product", locationName="東京駅", title="Chiikawa x 東京ばな奈")
check("Gransta cross-media identity", scrape.special_activity_key(gransta), scrape.special_activity_key(gransta_media))
check("Gransta different period", scrape.special_activity_key(gransta) == scrape.special_activity_key(dict(gransta_media,startDate="2027-11-24")), False)
check("Gransta different venue", scrape.special_activity_key(gransta) == scrape.special_activity_key(dict(gransta_media,locationName="大阪駅")), False)
ueno_banana = dict(gransta, startDate="2026-12-01", locationName="JR上野駅中央改札外")
ueno_banana_media = dict(ueno_banana, type="new_product", title="吉伊卡哇 × 東京香蕉", locationName="JR上野站")
check("上野東京香蕉媒體轉載共用同一身分，與東京站場次分開",
      (scrape.special_activity_key(ueno_banana) == scrape.special_activity_key(ueno_banana_media),
       scrape.is_same_event_for_update_diff(gransta, ueno_banana)), (True, False))
flower_new_year_fixed = scrape.normalize_source_event(ev(
    brand="miffy", type="popup", startDate="2026-11-06", endDate="2026-12-08",
    city="Kanagawa", locationName="横浜赤レンガ倉庫",
    sourceUrl="https://prtimes.jp/main/html/rd/p/000002293.000022901.html",
))
check("米飛兔迎春新品採實體店日期，排除正文尾端橫濱快閃日期",
      (flower_new_year_fixed["type"], flower_new_year_fixed["city"],
       flower_new_year_fixed["startDate"], flower_new_year_fixed["endDate"]),
      ("new_product", "", "2026-12-01", ""))
epos_card_title = "ハウステンボス限定デザインの「ミッフィー エポスカード」登場"
check("豪斯登堡米飛兔信用卡申辦不進新品或官方待查",
      (scrape.is_noise(epos_card_title),
       any(word in epos_card_title for word in official_sources._MIFFY_EXCLUDE),
       bool(audit_official_coverage.detect_signals(epos_card_title).auto_ignore_reason)),
      (True, True, True))
check("彰化與新北場館保留正確城市名稱", (
    scrape.correct_city("八卦山大佛風景區遊客中心"),
    scrape.correct_city("板橋大遠百 9 樓威尼斯廣場"),
    scrape.correct_city("林口三井 OUTLET 1 樓"),
), ("Changhua", "NewTaipei", "NewTaipei"))

kyoto_sushi = ev(
    id="ch-8b886b", brand="chiikawa", type="popup",
    sourceUrl=official_sources.CHIIKAWA_KYOTO_SUSHI_URL,
    startDate="2026-12-23", endDate="2027-01-06",
)
kyoto_general = dict(kyoto_sushi, id="ch-c1a41f", sourceUrl=official_sources.CHIIKAWA_KYOTO_POPUP_URL)
kyoto_rescheduled = dict(kyoto_general, endDate="2027-01-07")
check("京都高島屋同場同期的普通與壽司快閃只發布一筆", (
    official_sources.coalesce_chiikawa_official_popups([kyoto_general, kyoto_sushi]),
    official_sources.coalesce_chiikawa_official_popups([kyoto_general]),
    official_sources.coalesce_chiikawa_official_popups([kyoto_rescheduled, kyoto_sushi]),
), ([kyoto_sushi], [kyoto_general], [kyoto_rescheduled, kyoto_sushi]))
with tempfile.TemporaryDirectory() as kyoto_audit_dir:
    kyoto_audit_path = Path(kyoto_audit_dir) / "events.json"
    kyoto_audit_path.write_text(json.dumps([kyoto_sushi]), encoding="utf-8")
    check("京都高島屋兩官方頁由同一筆事件覆蓋",
          audit_chiikawa_subpages.load_parsed_event_pages(kyoto_audit_path),
          {official_sources.CHIIKAWA_KYOTO_POPUP_URL: ["ch-8b886b"]})
    kyoto_audit_path.write_text("[]", encoding="utf-8")
    check("京都高島屋壽司條目缺席時稽核仍可發現一般快閃缺漏",
          audit_chiikawa_subpages.load_parsed_event_pages(kyoto_audit_path), {})
check("Kiddy Land Black Bear 單獨商品排除，保留米飛兔聯名及其他原創新品", tuple(
    official_sources._kiddy_is_out_of_scope_product(title) for title in (
        "2026年11月7日(土)発売予定!miffy style 限定 ブラック・ベア アイテム",
        "miffy style 限定 ミッフィーとブラック・ベア ぬいぐるみ",
        "miffy style 限定 DREAM TOMICA ミッフィー(レッド)",
    )
), (True, False, False))

megatokyo_holiday = audit_official_coverage.OfficialCandidate(
    "pokemon", "pokemon-shop-event",
    "https://shop.pokemon.co.jp/ja/shop/pokemoncenter-megatokyo/events/202612/000744.html",
    "ポケモンセンターメガトウキョーではサンシャインシティ噴水広場にてイベントを開催するよ",
)
check("池袋陽光城聖誕見面會及工作坊不計入限定商品情報",
      audit_official_coverage.audit_candidates(
          [megatokyo_holiday], ignored_pages=audit_official_coverage.IGNORED_OFFICIAL_PAGES,
      )[0].status, "ignored")

clinic_index = audit_chiikawa_subpages.CLINIC_INDEX_URL
clinic_link = audit_chiikawa_subpages.ChiikawaLink(clinic_index, "ちいかわクリニック")
clinic_child = audit_chiikawa_subpages.CLINIC_VENUE_URLS["umeda"]
clinic_published = {
    url: [slug] for slug, url in audit_chiikawa_subpages.CLINIC_VENUE_URLS.items()
    if slug != "umeda"
}
clinic_ended_title = "<title>ちいかわクリニック 大阪梅田(2026/11/27(金)～12/9(水))</title>"
with mock.patch.object(audit_chiikawa_subpages, "fetch_html", side_effect={
    clinic_index: "<title>ちいかわクリニック 第1弾＆第2弾</title>",
    clinic_child: clinic_ended_title,
}.get) as clinic_fetch:
    clinic_details = audit_chiikawa_subpages.fetch_review_details([clinic_link], clinic_published)
    check("診所總頁稽核只補抓未有資料的官方分會場",
          [entry.args[0] for entry in clinic_fetch.call_args_list], [clinic_index, clinic_child])
clinic_row = audit_chiikawa_subpages.audit_links(
    [clinic_link], clinic_published, details_by_url=clinic_details, today="2026-12-12")[0]
check("診所總頁其餘現行活動齊全時，已結束的會場不算缺漏",
      (clinic_row.status, len(clinic_row.event_ids)), ("parsed", len(clinic_published)))
for clinic_detail, clinic_risk in ((clinic_ended_title.replace("12/9", "12/12"), "high"), ("", "low")):
    clinic_row = audit_chiikawa_subpages.audit_links(
        [clinic_link], clinic_published, details_by_url={clinic_child: clinic_detail}, today="2026-12-12")[0]
    check("未發布的診所會場仍待查，僅按可核實的日期判風險 " + clinic_risk,
          (clinic_row.status, clinic_row.risk), ("needs_review", clinic_risk))

pocket_release = """
全国5箇所で『ちいかわぽけっと POP UP STORE』を開催
開催期間・場所
＜東京＞ 2026年12月19日（土）〜2027年1月17日（日）10:00〜20:00 西武池袋本店 1階 特設会場（明治通り側）
＜仙台＞ 2026年12月25日（金）〜2027年1月11日（月・祝）10:00〜20:00 仙台PARCO1/5F PARCO FACTORY SENDAI
＜大阪＞ 2026年12月26日（土）〜2027年1月12日（火）10:30〜20:30 天王寺ミオ 本館6F ミオラボ
＜名古屋＞ 2027年1月16日（土）〜2027年1月31日（日）10:00〜20:00 名古屋PARCO 西館8F イベントスペース
＜福岡＞ 2027年1月29日（金）〜2027年2月14日（日）10:00〜19:00 博多マルイ 7F イベントスペース
※販売商品、各会場の入場について公式ページをご確認ください。
"""
pocket_tour = official_sources._chiikawa_pocket_tour_events_from_text(pocket_release, today="2026-12-12")
check("吉伊卡哇袋著走五站各用主辦方的實體會場檔期", [
    (row["city"], row["startDate"], row["endDate"]) for row in pocket_tour
], [
    ("Tokyo", "2026-12-19", "2027-01-17"), ("Sendai", "2026-12-25", "2027-01-11"),
    ("Osaka", "2026-12-26", "2027-01-12"), ("Nagoya", "2027-01-16", "2027-01-31"),
    ("Fukuoka", "2027-01-29", "2027-02-14"),
])
check("袋著走檔期缺列時不套用整個巡迴日期", official_sources._chiikawa_pocket_tour_events_from_text(
    pocket_release.replace("2026年12月25日（金）", "2026年12月下旬"), today="2026-12-12"), [])
check("袋著走逐站依結束日過濾", [row["city"] for row in
    official_sources._chiikawa_pocket_tour_events_from_text(pocket_release, today="2027-01-18")],
    ["Nagoya", "Fukuoka"])
check("袋著走五站繁中譯文可發布且互不蓋掉", (
    [display_zh.event_display_errors(display_zh.apply_event_display(row)) for row in pocket_tour],
    scrape.dedup_events(pocket_tour)[1],
), ([[], [], [], [], []], 0))

print(f"\n{'=' * 40}\n結果：{_passed} 通過、{_failed} 失敗")
sys.exit(1 if _failed else 0)
