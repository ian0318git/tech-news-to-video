"""youtube_upload 的 resumable 續傳決策邏輯測試(純函式,不連網)。

情境對應: 上傳完成但回應遺失 → 重跑查狀態補記;斷線 → 續傳;session 過期 → 重啟。
"""

import json
import logging
from pathlib import Path

import pytest
import youtube_upload
from _common import parse_program_marker
from youtube_upload import (
    DESCRIPTION_MAX,
    TAGS_MAX_CHARS,
    apply_custom_title,
    build_description,
    build_metadata,
    dates_agree,
    decide_resume,
    file_date,
    normalize_hashtags,
    normalize_tags,
    parse_range_end,
)

# --- build_metadata:真正決定 YouTube 標題的地方 ---------------------------
# 2026-10-08 reviewer 查出:爆款標題一度只被接到影片生成階段的 title,而那個
# title 只流向 NotebookLM 專案名稱(影片下載後該專案即被自動刪除),成品完全
# 沒套用。以下測試釘住「上傳標題的來源是 build_metadata」這件事。


def _write_top1(cdir, payload: dict) -> None:
    (cdir / "top1.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


def test_build_metadata_uses_viral_title(tmp_path):
    """長片取 video_title、Shorts 取 shorts_title — 兩者欄位不同,且**都不加前綴**。

    channel 這裡刻意帶 title_prefix:它必須被忽略。前綴會占掉最前面的字元,
    而那些字元該放數字與結果(2026-10-08 使用者指示)。
    """
    _write_top1(
        tmp_path,
        {
            "video_title": "Fined $5.7B! EU Hits Chip Giant",
            "shorts_title": "Chip Giant Fined $5.7B!",
            "news": {"title": "EU fines chip giant", "url": "https://x", "source": "S"},
        },
    )
    channel = {"title_prefix": "Embedded Linux Daily"}

    long_title, _, _ = build_metadata(
        tmp_path, channel, tmp_path / "video_2026-10-08.branded.mp4"
    )
    assert long_title == "Fined $5.7B! EU Hits Chip Giant"
    assert "Embedded Linux Daily" not in long_title

    shorts_title, _, _ = build_metadata(
        tmp_path, channel, tmp_path / "shorts_2026-10-08.mp4"
    )
    assert shorts_title == "Chip Giant Fined $5.7B!"


def test_build_metadata_switches_to_short_backup_when_over_limit(tmp_path, caplog):
    """主標題超過 TITLE_MAX → 整條換成 video_title_short,不腰斬。

    爆款標題為了鉤人常把最有力的字放在字尾,硬切等於白寫;Gemini 為前三名
    各寫的第三條(video_title_short)就是為此存在。prompt 已把長片壓到 55
    字元,但那是指示不是保證 —— 模型寫爆的時候要有東西接住。
    """
    long_title = (
        "Broadcom Just Shipped A Brand New AI-Powered Linux Implant, "
        "And Absolutely Nobody Saw This Coming!"
    )
    short_title = "Broadcom's New AI Linux Implant!"
    _write_top1(
        tmp_path,
        {
            "date": "2026-10-08",
            "video_title": long_title,
            "video_title_short": short_title,
            "news": {"title": "Broadcom implant", "url": "https://x", "source": "S"},
        },
    )
    assert len(long_title) > 95, "測試前提:主標題必須真的超長"
    with caplog.at_level(logging.WARNING):
        title, _, _ = build_metadata(
            tmp_path,
            {"title_prefix": "Embedded Linux Daily"},
            tmp_path / "video_2026-10-08.mp4",
        )
    assert title == short_title
    assert "已改用較短的備援標題" in caplog.text


def test_build_metadata_never_uses_long_short_backup_for_shorts(tmp_path):
    """Shorts 不取 video_title_short — 兩個欄位屬於不同片子。

    Shorts 有專屬的 shorts_title,拿長片的備援去補是張冠李戴;真的還是太長
    就照舊截斷,不換欄位。
    """
    shorts_title = (
        "Toshiba Fights Hackers With A Brand New Cyber-Resilient Linux "
        "Distro, And It Ships Today For Free!"
    )
    _write_top1(
        tmp_path,
        {
            "date": "2026-10-08",
            "shorts_title": shorts_title,
            "video_title_short": "Long-Form Backup!",
            "news": {"title": "n", "url": "https://x", "source": "S"},
        },
    )
    assert len(shorts_title) > 95, "測試前提:Shorts 標題要真的超長,否則測不到截斷"
    title, _, _ = build_metadata(
        tmp_path,
        {"title_prefix": "Embedded Linux Daily"},
        tmp_path / "shorts_2026-10-08.mp4",
    )
    assert "Long-Form Backup!" not in title
    assert title == shorts_title[:95]


def test_build_metadata_falls_back_to_news_title(tmp_path):
    """沒有爆款標題時退回原始新聞標題(舊行為不變,不會變成空的)。

    前綴一併不加:fallback 是**原始新聞標題**,它本身就是完整的內容標題。
    """
    _write_top1(
        tmp_path,
        {"news": {"title": "Plain headline", "url": "https://x", "source": "S"}},
    )
    title, _, _ = build_metadata(
        tmp_path, {"title_prefix": "P"}, tmp_path / "video_2026-10-08.mp4"
    )
    assert title == "Plain headline"


def test_build_metadata_without_top1_uses_filename(tmp_path):
    """top1.json 不存在(例如手動補傳)時用檔名,不崩潰。

    這裡**保留**前綴,與內容標題相反 —— 這條路徑只有日期可放,沒有內容可以
    前置,前綴是唯一認得出頻道的資訊。這條斷言就是那個例外的守門人:哪天有人
    順手把前綴全拔了,這裡會紅。
    """
    title, description, _ = build_metadata(
        tmp_path, {"title_prefix": "P"}, tmp_path / "video_2026-10-08.mp4"
    )
    assert title == "P - video 2026-10-08"
    assert description


def test_build_metadata_ignores_top1_from_another_day(tmp_path, caplog):
    """R3(2026-10-08 reviewer):top1.json 已被新的一天覆寫,而這支影片是舊的
    (當天生成成功、上傳失敗,隔天 --file 補傳)→ 不可把新主題的爆款標題掛上去。

    這是「A 的標題出現在 B 的影片上」唯一還存在的路徑:正常流程裡 top1.json
    與影片檔同一天產生;只有跨日補傳才會錯開。
    """
    _write_top1(
        tmp_path,
        {
            "date": "2026-10-08",
            "video_title": "Today's Viral Headline!",
            "news": {"title": "Today's article", "url": "https://x", "source": "S"},
        },
    )
    with caplog.at_level(logging.WARNING):
        title, description, _ = build_metadata(
            tmp_path,
            {"title_prefix": "P"},
            tmp_path / "video_2026-10-07.branded.mp4",  # 昨天的影片
        )
    assert title == "P - video 2026-10-07.branded"
    assert "Today's Viral Headline!" not in title
    assert "Today's article" not in description
    assert "不同天" in caplog.text


def test_build_metadata_uses_top1_when_dates_match(tmp_path):
    """同一天(正常流程)→ 日期閘門不得誤擋爆款標題。"""
    _write_top1(
        tmp_path,
        {
            "date": "2026-10-08",
            "video_title": "Fined $5.7B!",
            "news": {"title": "n", "url": "https://x", "source": "S"},
        },
    )
    title, _, _ = build_metadata(
        tmp_path, {"title_prefix": "P"}, tmp_path / "video_2026-10-08.branded.mp4"
    )
    assert title == "Fined $5.7B!"


def test_build_metadata_proceeds_when_date_unknown(tmp_path):
    """任一邊取不到日期(舊 top1.json 沒 date / 手動命名的檔案)→ 不擋。

    誤擋的代價比漏擋高:手動補傳一支名叫 final.mp4 的影片是合法操作。
    """
    _write_top1(
        tmp_path,
        {"video_title": "Viral!", "news": {"title": "n", "url": "u", "source": "S"}},
    )
    title, _, _ = build_metadata(tmp_path, {"title_prefix": "P"}, tmp_path / "final.mp4")
    assert title == "Viral!"


@pytest.mark.parametrize("bad_title", [None, "", "   ", "<>", 123, {"x": 1}, ["t"]])
def test_build_metadata_never_leaves_hanging_title(tmp_path, bad_title):
    """F1(2026-10-08 reviewer):`news.get("title", file.stem)` 只擋得住「鍵不存在」。

    `"title": null` 會回 None、`"title": "<>"` 淨化後成空 → build_title 兩邊
    都拿不到值,產出空標題直接上傳(而 build_title 的 docstring 把檔名標題的
    責任推給呼叫端,呼叫端卻做不到)。fallback 現在保證非空。
    """
    _write_top1(
        tmp_path,
        {"date": "2026-10-08", "video_title": None, "news": {"title": bad_title}},
    )
    title, _, _ = build_metadata(
        tmp_path, {"title_prefix": "P"}, tmp_path / "video_2026-10-08.mp4"
    )
    # 走的是 filename_title,所以**帶前綴** —— 內容標題不加前綴,這條沒有內容
    # 可放,前綴是唯一認得出節目的資訊(與下面 without_top1 同一條規則)。
    assert title == "P - video 2026-10-08"
    assert title.strip(), "空標題會被 YouTube 拒絕(或更糟:送出無標題的影片)"


def test_build_metadata_tolerates_non_dict_news(tmp_path):
    """JSON 的 "news": null / 字串 → 不可 AttributeError 崩在最後一步上傳。"""
    _write_top1(tmp_path, {"date": "2026-10-08", "news": None, "video_title": "V!"})
    title, _, _ = build_metadata(
        tmp_path, {"title_prefix": "P"}, tmp_path / "video_2026-10-08.mp4"
    )
    assert title == "V!"


# --- build_description:節目標記(2026-10-08)--------------------------------
# 標題從 2026-10-08 起不再帶前綴,說明裡的 "program: <slug>" 就成為
# backfill_history 歸屬節目的唯一線索。被截掉不會有任何錯誤訊息,只會在幾個月後
# 「補 0 筆」安靜地漏掉影片 —— 所以截斷只能砍可變的前段。


def test_build_description_carries_program_marker():
    desc = build_description("Headline\n來源: S  https://x", "embedded")

    assert parse_program_marker(desc) == "embedded"


@pytest.mark.parametrize("slug", ["", "   ", None, 123])
def test_build_description_omits_marker_for_missing_slug(slug):
    """沒有 slug 就不要寫半截 "program: " —— 解析端會把它當成沒有標記。"""
    desc = build_description("Headline", slug)

    assert "program" not in desc
    assert parse_program_marker(desc) == ""


def test_build_description_warns_when_slug_cannot_be_marked(caplog):
    """slug 有值但含非法字元 → 標記寫不出來,**必須發警告**。

    靜默的版本要幾個月後重建歷史時才會發現「補 0 筆」;頻道 slug 是人改的
    (config/channels.json),改了不會有任何徵兆。
    """
    with caplog.at_level(logging.WARNING):
        desc = build_description("Headline", "tech daily")
    assert parse_program_marker(desc) == ""
    assert "無法歸屬" in caplog.text


@pytest.mark.parametrize("slug", ["", "   ", None, 123])
def test_build_description_does_not_warn_when_there_is_no_slug(slug, caplog):
    """空白/非字串 = 沒有 slug,不是異常 → 不該發警告(避免狼來了)。"""
    with caplog.at_level(logging.WARNING):
        build_description("Headline", slug)
    assert "無法歸屬" not in caplog.text


@pytest.mark.parametrize("head_len", [10, 4800, 40000])
def test_build_description_keeps_marker_when_head_is_huge(head_len):
    """摘要在長也砍不到標記(整串 [:4900] 的寫法會把尾端標記裁掉)。"""
    head = "x" * head_len
    desc = build_description(head, "tech")

    assert len(desc) <= DESCRIPTION_MAX, "超過 YouTube 說明硬限會被拒收"
    assert parse_program_marker(desc) == "tech"


# --- tags / hashtags 與說明尾段(2026-12-20)----------------------------------
# tags 不再寫死 ["tech news", "notebooklm"](所有影片共用、embedded 掛
# "tech news" 等於叫演算法推給新聞觀眾) — 改由 rank_news 隨選題產生,經
# top1.json 傳進來;舊 top1.json 沒有這個欄位時退回頻道預設值。


def test_build_description_hashtags_line_before_attribution_and_marker():
    """hashtags 一行在訂閱引導之後、出處之前;program 標記仍是最後一行。"""
    desc = build_description(
        "Headline", "embedded", ["#EmbeddedLinux", "#Linux", "#Firmware"]
    )
    lines = desc.splitlines()
    assert lines[-1] == "program: embedded"
    assert "subscribe to TechSnack Daily" in desc
    assert lines.index("#EmbeddedLinux #Linux #Firmware") < lines.index(
        "由 tech-news-to-video pipeline 自動生成(Gemini 選題 → NotebookLM Video Overview)。"
    )


@pytest.mark.parametrize("hashtags", [None, "x", 123, {"a": 1}, []])
def test_build_description_omits_hashtags_line_for_non_list_or_empty(hashtags):
    """非 list / 空 list → 不寫 hashtag 行(不留半截或 "None")。"""
    desc = build_description("Headline", "tech", hashtags)
    assert "#" not in desc
    assert parse_program_marker(desc) == "tech"


def test_build_description_filters_non_hashtag_entries():
    desc = build_description("Headline", "tech", ["#Good", 123, "plain", None, "#Also"])
    assert "#Good #Also" in desc
    assert "123" not in desc
    assert "plain" not in desc
    assert parse_program_marker(desc) == "tech"


def test_build_description_normalizes_hashtags():
    """防呆(2026-12-20 補):含空白/第二個 # 的字串不是合法 hashtag;
    strip、不分大小寫去重、最多 3 個(契約是恰好 3 個,多回也不寫超過)。"""
    desc = build_description(
        "Headline",
        "tech",
        [
            " #Good ",
            "#embedded linux",
            "##bad",
            "#a#b",
            "#GOOD",
            "#Also",
            "#News",
            "#Fourth",
        ],
    )
    assert "\n#Good #Also #News\n" in desc
    assert "#Fourth" not in desc
    assert "#embedded" not in desc
    assert parse_program_marker(desc) == "tech"


def test_normalize_hashtags_non_list_and_rejects_malformed():
    assert normalize_hashtags(None) == []
    assert normalize_hashtags("#NotAList") == []
    assert normalize_hashtags(["#", "# ok", "#a b", "#a#b", "no-hash"]) == []


def test_normalize_tags_cleans_entries_and_dedupes():
    """只收字串、收斂空白、去空、不分大小寫去重(保留首次出現順序)。"""
    assert normalize_tags(None) == []
    assert normalize_tags("linux kernel") == []
    assert normalize_tags(
        [None, 123, "", "   ", "  linux   kernel  ", "Linux Kernel", "firmware"]
    ) == ["linux kernel", "firmware"]


@pytest.mark.parametrize("head_len", [10, 4800, 40000])
def test_build_description_keeps_hashtags_and_marker_when_head_is_huge(head_len):
    desc = build_description("x" * head_len, "tech", ["#AI", "#Tech", "#News"])
    assert len(desc) <= DESCRIPTION_MAX
    assert "#AI #Tech #News" in desc
    assert parse_program_marker(desc) == "tech"


def test_build_metadata_uses_generated_tags_and_hashtags(tmp_path):
    """top1.json 的 tags 成為 YouTube tags;hashtags 寫進說明尾段。"""
    _write_top1(
        tmp_path,
        {
            "date": "2026-10-08",
            "video_title": "V!",
            "tags": ["linux kernel", "firmware", "embedded linux"],
            "hashtags": ["#EmbeddedLinux", "#Linux", "#Firmware"],
            "news": {"title": "n", "url": "https://x", "source": "S"},
        },
    )
    _, description, tags = build_metadata(
        tmp_path,
        {"title_prefix": "P", "slug": "embedded"},
        tmp_path / "video_2026-10-08.mp4",
    )
    assert tags == ["linux kernel", "firmware", "embedded linux"]
    assert "#EmbeddedLinux #Linux #Firmware" in description
    assert parse_program_marker(description) == "embedded"


@pytest.mark.parametrize("bad_tags", [None, [], "embedded linux", 123, {"a": 1}])
def test_build_metadata_falls_back_to_channel_default_tags(tmp_path, bad_tags):
    """舊 top1.json 沒有 tags,或 Gemini 回了非 list / 空 list → 頻道預設值。"""
    _write_top1(
        tmp_path,
        {
            "date": "2026-10-08",
            "video_title": "V!",
            "tags": bad_tags,
            "news": {"title": "n", "url": "https://x", "source": "S"},
        },
    )
    _, _, tags = build_metadata(
        tmp_path,
        {"title_prefix": "P", "slug": "embedded"},
        tmp_path / "video_2026-10-08.mp4",
    )
    assert tags == ["embedded linux", "linux kernel", "firmware", "tech news"]


def test_build_metadata_default_tags_per_channel_and_unknown_slug(tmp_path):
    """沒 top1.json 的降級路徑也帶頻道預設 tags;未知/無 slug 退回 ["tech news"]。"""
    _, _, embedded_tags = build_metadata(
        tmp_path,
        {"title_prefix": "P", "slug": "embedded"},
        tmp_path / "video_2026-10-08.mp4",
    )
    _, _, tech_tags = build_metadata(
        tmp_path,
        {"title_prefix": "P", "slug": "tech"},
        tmp_path / "video_2026-10-08.mp4",
    )
    _, _, other_tags = build_metadata(
        tmp_path, {"title_prefix": "P"}, tmp_path / "video_2026-10-08.mp4"
    )
    assert embedded_tags == ["embedded linux", "linux kernel", "firmware", "tech news"]
    assert tech_tags == ["tech news", "ai", "technology"]
    assert other_tags == ["tech news"]


def test_build_metadata_caps_tags_at_fifteen(tmp_path):
    _write_top1(
        tmp_path,
        {
            "date": "2026-10-08",
            "video_title": "V!",
            "tags": [f"tag{i}" for i in range(30)],
            "news": {"title": "n", "url": "https://x", "source": "S"},
        },
    )
    _, _, tags = build_metadata(
        tmp_path,
        {"title_prefix": "P", "slug": "tech"},
        tmp_path / "video_2026-10-08.mp4",
    )
    assert len(tags) == 15
    assert tags[0] == "tag0"


def test_build_metadata_normalizes_generated_tags(tmp_path):
    """Gemini 的 tags 可能在清單裡混入非字串/空白/重複 — 全部清掉再上傳,
    不是 [str(t)] 把 None 變成 "None" 送給 API。"""
    _write_top1(
        tmp_path,
        {
            "date": "2026-10-08",
            "video_title": "V!",
            "tags": [
                None,
                123,
                "",
                "  linux   kernel  ",
                "Linux Kernel",
                "firmware",
                "embedded linux",
            ],
            "news": {"title": "n", "url": "https://x", "source": "S"},
        },
    )
    _, _, tags = build_metadata(
        tmp_path,
        {"title_prefix": "P", "slug": "embedded"},
        tmp_path / "video_2026-10-08.mp4",
    )
    assert tags == ["linux kernel", "firmware", "embedded linux"]


def test_build_metadata_all_invalid_tags_falls_back_to_defaults(tmp_path):
    """list 裡全是無效值 → 清洗後為空 → 退回頻道預設(不是送出空 tags)。"""
    _write_top1(
        tmp_path,
        {
            "date": "2026-10-08",
            "video_title": "V!",
            "tags": [None, "", "   ", 123, {"x": 1}],
            "news": {"title": "n", "url": "https://x", "source": "S"},
        },
    )
    _, _, tags = build_metadata(
        tmp_path,
        {"title_prefix": "P", "slug": "tech"},
        tmp_path / "video_2026-10-08.mp4",
    )
    assert tags == ["tech news", "ai", "technology"]


def test_build_metadata_caps_tag_total_characters(tmp_path):
    """YouTube tags 合計 500 字元上限(逗號也計入)— 超過的略過,保底 ≤500。"""
    _write_top1(
        tmp_path,
        {
            "date": "2026-10-08",
            "video_title": "V!",
            "tags": ["a" * 200, "b" * 200, "c" * 200],
            "news": {"title": "n", "url": "https://x", "source": "S"},
        },
    )
    _, _, tags = build_metadata(
        tmp_path,
        {"title_prefix": "P", "slug": "tech"},
        tmp_path / "video_2026-10-08.mp4",
    )
    assert tags == ["a" * 200, "b" * 200]
    assert len(",".join(tags)) <= TAGS_MAX_CHARS


def test_build_metadata_skips_overlong_tag_and_keeps_later_ones(tmp_path):
    _write_top1(
        tmp_path,
        {
            "date": "2026-10-08",
            "video_title": "V!",
            "tags": ["a" * 501, "firmware"],
            "news": {"title": "n", "url": "https://x", "source": "S"},
        },
    )
    _, _, tags = build_metadata(
        tmp_path,
        {"title_prefix": "P", "slug": "embedded"},
        tmp_path / "video_2026-10-08.mp4",
    )
    assert tags == ["firmware"]


def test_build_metadata_hashtags_missing_or_invalid_are_omitted(tmp_path):
    """hashtags 缺失/非 list/沒有 # 開頭項目 → 說明不加那一行,標記照常。"""
    for bad in (None, "#NotAList", [], ["no-hash", 123, ""]):
        _write_top1(
            tmp_path,
            {
                "date": "2026-10-08",
                "video_title": "V!",
                "hashtags": bad,
                "news": {"title": "n", "url": "https://x", "source": "S"},
            },
        )
        _, description, _ = build_metadata(
            tmp_path,
            {"title_prefix": "P", "slug": "tech"},
            tmp_path / "video_2026-10-08.mp4",
        )
        assert description.splitlines()[-1] == "program: tech"
        assert "#" not in description


def test_init_upload_sends_supplied_tags(monkeypatch):
    """tags 不再寫死 ["tech news", "notebooklm"] — 由 build_metadata 提供。"""
    captured = {}

    class _Resp:
        status_code = 200
        text = ""

        def __init__(self):
            self.headers = {"Location": "https://upload.example/session"}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["json"] = json
        return _Resp()

    monkeypatch.setattr(youtube_upload.httpx, "post", fake_post)
    uri = youtube_upload.init_upload(
        "tok", 123, "Title", "Desc", "private", ["linux kernel", "firmware"]
    )
    assert uri == "https://upload.example/session"
    assert captured["json"]["snippet"]["tags"] == ["linux kernel", "firmware"]
    assert "notebooklm" not in captured["json"]["snippet"]["tags"]


def test_build_metadata_description_carries_program_marker(tmp_path):
    """上傳說明的標記由 build_metadata 蓋上去,不是靠呼叫端記得加。"""
    _write_top1(
        tmp_path,
        {
            "date": "2026-10-08",
            "video_title": "V!",
            "news": {"title": "n", "url": "https://x", "source": "S"},
        },
    )
    _, description, _ = build_metadata(
        tmp_path,
        {"title_prefix": "P", "slug": "embedded"},
        tmp_path / "video_2026-10-08.mp4",
    )

    assert parse_program_marker(description) == "embedded"


def test_build_metadata_description_marker_on_the_no_content_path(tmp_path):
    """沒有 top1.json 的降級路徑也要帶標記 —— 手動補傳照樣會被 backfill 看見。"""
    _, description, _ = build_metadata(
        tmp_path,
        {"title_prefix": "P", "slug": "tech"},
        tmp_path / "video_2026-10-08.mp4",
    )

    assert parse_program_marker(description) == "tech"


# --- apply_custom_title:--title 的淨化 ------------------------------------


def test_apply_custom_title_uses_cleaned_value():
    assert apply_custom_title("  My  Title  ", "Auto", logging.getLogger("t")) == "My Title"


@pytest.mark.parametrize("bad", ["   ", "  <  >  ", "<>", "\n<\n", "\t"])
def test_apply_custom_title_ignores_empty_after_cleaning(bad, caplog):
    """`--title "   "` 是 truthy → 舊版會直接截上傳,送出一條空白標題。
    判斷必須在淨化之後(與 build_title 的 R1 同一道原則),且要留下警告。"""
    with caplog.at_level(logging.WARNING):
        title = apply_custom_title(bad, "Auto Title", logging.getLogger("t"))
    assert title == "Auto Title"
    assert "淨化後為空" in caplog.text


def test_apply_custom_title_passes_through_when_absent():
    """沒下 --title(值為 None)→ 不動自動標題,也不發警告。"""
    assert apply_custom_title(None, "Auto Title", logging.getLogger("t")) == "Auto Title"


def test_apply_custom_title_truncates_at_platform_limit():
    assert len(apply_custom_title("x" * 300, "Auto", logging.getLogger("t"))) <= 100


def test_file_date_and_dates_agree():
    assert file_date(Path("video_2026-10-08.branded.mp4")) == "2026-10-08"
    assert file_date(Path("shorts_2026-10-08.mp4")) == "2026-10-08"
    assert file_date(Path("final.mp4")) is None
    # 無法證明不一致 → 放行
    assert dates_agree({}, Path("final.mp4"))
    assert dates_agree({"date": "2026-10-08"}, Path("final.mp4"))
    assert dates_agree({"date": "2026-10-08"}, Path("video_2026-10-08.mp4"))
    assert not dates_agree({"date": "2026-10-08"}, Path("video_2026-10-07.mp4"))


def test_parse_range_end():
    assert parse_range_end("bytes=0-1234") == 1235
    assert parse_range_end("bytes=0-0") == 1
    assert parse_range_end("bytes=0-999999") == 1000000


def test_parse_range_end_missing_or_malformed():
    assert parse_range_end(None) is None
    assert parse_range_end("bytes=0-abc") is None
    assert parse_range_end("bytes=100-200") is None  # 起點不是 0 → 當作無 Range


def test_decide_done_when_response_lost():
    """最後 PUT 的 200/201 回應遺失 → 狀態查詢回 200/201 → 判定已完成。"""
    assert decide_resume(200, None, 100) == ("done", None)
    assert decide_resume(201, "bytes=0-50", 100) == ("done", None)


def test_decide_resume_offset():
    assert decide_resume(308, "bytes=0-1234", 10000) == ("resume", 1235)
    assert decide_resume(308, None, 10000) == ("resume", 0)


def test_decide_resume_clamped_to_size():
    """Range 顯示全收到 → offset==size,交由收尾流程處理。"""
    assert decide_resume(308, "bytes=0-999999", 1000) == ("resume", 1000)
    assert decide_resume(308, "bytes=0-1000000", 1000) == ("resume", 1000)


def test_decide_restart_when_session_expired():
    assert decide_resume(404, None, 100) == ("restart", None)
    assert decide_resume(410, None, 100) == ("restart", None)


def test_decide_fail_on_unknown_status():
    """無法判定的狀態 → fail,不冒重複上傳的險。"""
    assert decide_resume(500, None, 100) == ("fail", None)
    assert decide_resume(403, "bytes=0-10", 100) == ("fail", None)


# --- Shorts 導流:說明附同日長片連結 ---------------------------------------


def _seed_long_record(cdir, name="video_2026-12-20.branded.mp4"):
    youtube_upload.save_upload_records(
        {
            name: {
                "video_id": "LONGVID",
                "url": "https://youtu.be/LONGVID",
                "title": "Long Briefing",
                "status": "done",
            }
        },
        cdir,
    )


def test_build_metadata_shorts_description_gets_same_day_long_link(tmp_path):
    """Shorts 說明加長片連結、保留 hashtags,且 program: 標記仍在最後一行。"""
    _write_top1(
        tmp_path,
        {
            "date": "2026-12-20",
            "video_title": "Long Title",
            "shorts_title": "Short Title",
            "hashtags": ["#AI", "#Anthropic"],
            "news": {"title": "n", "url": "https://x", "source": "S"},
        },
    )
    _seed_long_record(tmp_path)
    _, description, _ = build_metadata(
        tmp_path,
        {"title_prefix": "P", "slug": "tech"},
        tmp_path / "shorts_2026-12-20.mp4",
    )
    assert "Full briefing: https://youtu.be/LONGVID" in description
    assert "#AI #Anthropic" in description
    assert description.splitlines()[-1] == "program: tech"


def test_build_metadata_long_video_description_has_no_shorts_link(tmp_path):
    _write_top1(
        tmp_path,
        {
            "date": "2026-12-20",
            "video_title": "Long Title",
            "news": {"title": "n", "url": "https://x", "source": "S"},
        },
    )
    _seed_long_record(tmp_path)
    _, description, _ = build_metadata(
        tmp_path,
        {"title_prefix": "P", "slug": "embedded"},
        tmp_path / "video_2026-12-20.branded.mp4",
    )
    assert "Full briefing:" not in description
    assert description.splitlines()[-1] == "program: embedded"


def test_build_metadata_shorts_fallback_description_gets_long_link(tmp_path):
    """沒有 top1.json 的降級路徑也要帶連結(Shorts 只有檔名標題時)。"""
    _seed_long_record(tmp_path)
    _, description, tags = build_metadata(
        tmp_path,
        {"title_prefix": "TechSnack Daily", "slug": "tech"},
        tmp_path / "shorts_2026-12-20.mp4",
    )
    assert "Full briefing: https://youtu.be/LONGVID" in description
    assert description.splitlines()[-1] == "program: tech"
    assert tags == ["tech news", "ai", "technology"]
