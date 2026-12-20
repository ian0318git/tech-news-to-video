"""播放清單定義與影片分類(純函式,不連網)。

為什麼要有播放清單:頻道頁上 373 支影片散排,新訪客看不懂頻道在做什麼;
清單是店面分類,也是連續播放拉長 session 的入口。分類規則刻意簡單可預測:
先看節目 slug(embedded/tech,來自 channels.json 或說明裡的 program: 標記),
再看標題關鍵字分主題。一支影片最多進「主清單 + 一個主題清單」——
每多加一個清單就多花 50 quota units(playlistItems.insert),全量回填時
373 支 × 2 = 746 次寫入 ≈ 37,300 units,遠超每日 10,000 units 共用池,
所以上限要卡住,不能無限疊加。
"""

import re

# key → (YouTube 上顯示的標題, 說明)。標題是冪等比對的鍵:
# ensure_playlists 先用標題找既有清單,找不到才建 — 改標題等於換一個清單,
# 舊清單不會被自動刪除(刻意:刪除是不可逆操作,不在自動化範圍)。
PLAYLISTS: dict[str, tuple[str, str]] = {
    "embedded": (
        "Embedded Linux Daily",
        (
            "Embedded Linux, kernel, drivers, boards and firmware — "
            "the day's key stories explained in minutes, every morning."
        ),
    ),
    "sbc": (
        "Raspberry Pi & SBC",
        (
            "Raspberry Pi and single-board computers: boards, boot, "
            "storage, power and Linux support."
        ),
    ),
    "ai": (
        "AI & Nvidia",
        "AI chips, Nvidia, GPUs and the models that matter — explained fast.",
    ),
    "security": (
        "Cybersecurity",
        (
            "Botnets, malware, vulnerabilities and security incidents, "
            "distilled daily."
        ),
    ),
    "shorts": (
        "TechSnack Shorts",
        (
            "60-second tech and embedded Linux briefings. "
            "Full videos on the channel every morning."
        ),
    ),
    "tech": (
        "TechSnack Daily",
        "The day's top tech and AI stories, explained fast — every morning.",
    ),
}

# 主題關鍵字(標題比對,不分大小寫,詞界)。順序即優先序:
# 一支影片同時命中多個主題時只取第一個(見模組 docstring 的配額理由)。
_TOPIC_RULES: list[tuple[str, re.Pattern]] = [
    (
        "sbc",
        re.compile(
            r"\b(raspberry pi|pi 5|pi 4|orange pi|rockchip|radxa|"
            r"single[- ]board|sbc|jetson)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "security",
        re.compile(
            r"\b(botnet|malware|ransomware|vulnerabilit\w*|exploit|"
            r"backdoor|zero[- ]day|hacked|breach|phishing)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "ai",
        re.compile(
            r"\b(nvidia|gpu|llm|chatgpt|openai|anthropic|gemini|"
            r"ai chip|ai model|artificial intelligence)\b",
            re.IGNORECASE,
        ),
    ),
]


def classify(slug: str | None, title: str, is_shorts: bool) -> list[str]:
    """影片 → 應加入的播放清單 key 清單(主清單在前,主題清單至多一個)。

    - Shorts 只進 shorts 清單:它在頻道頁有自己的格子,混進長片清單
      會打斷連續播放的節奏(60 秒一支跳來跳去)。
    - embedded 長片主清單是 embedded;tech 長片主清單是 tech。
    - slug 不明(舊影片無標記也無前綴)時不猜主清單,只給主題清單;
      兩者都沒有就回空清單,由呼叫端記錄跳過 — 寧可漏分,不要分錯。
    """
    if is_shorts:
        return ["shorts"]
    keys: list[str] = []
    if slug in ("embedded", "tech"):
        keys.append(slug)
    for key, pattern in _TOPIC_RULES:
        if pattern.search(title or ""):
            if key not in keys:
                keys.append(key)
            break
    return keys


def shorts_comment_text(long_title: str, long_url: str) -> str:
    """Shorts 導流留言文字。

    注意:Shorts 留言/說明裡的連結**不可點**(YouTube 防垃圾政策),
    這則留言的價值在一般觀看頁與搜尋;Shorts 播放器裡真正可點的
    related video 連結沒有 API,只能 Studio 手動設(見計畫文件)。
    文字因此要能獨立成立:標題寫全,連結附上,不寫「點這裡」。
    """
    return (
        f"Full story: {long_title}\n"
        f"Watch the full briefing: {long_url}\n"
        "New embedded Linux & tech briefings every morning — "
        "subscribe to TechSnack Daily."
    )
