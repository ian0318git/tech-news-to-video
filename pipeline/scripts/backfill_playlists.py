#!/usr/bin/env python3
"""把頻道既有影片分類加入播放清單(一次性回填,可續跑)。

用法:
    python scripts/backfill_playlists.py              # 乾跑,只印計畫與配額估算
    python scripts/backfill_playlists.py --write      # 實際加入(預設上限 70 次寫入)
    python scripts/backfill_playlists.py --write --limit 50

為什麼要分批:playlistItems.insert 每支 50 quota units,每日共用池
10,000 units(還要留給當天上傳:3 支 videos.insert = 4,800 units、
hooks 約 300–350 units、清單建立 6 × 50 = 300 units 與少量讀取)。
373 支影片主清單+主題清單約 500-700 次寫入 → 預設每天跑 70 次
(3,500 units),留約 1,000 units 餘裕,約 8-10 天跑完。

**跑的時機很重要**:配額在太平洋午夜重置 = 雪梨 19:00(AEDT;AEST 18:00)。
請在當日 08:45 done marker 之後、19:00 之前跑(和當天上傳同一個配額日,
先扣掉上傳已用的額度);19:00 之後跑大額回填會吃掉隔天 08:00 上傳的
4,800 units,導致隔天缺片。

冪等:加入前先列舉每個清單現有影片,已在清單裡的跳過 — 重跑不會重複加。
分類:節目歸屬同 backfill_history(program: 標記 → 標題前綴 → ID 白名單),
主題分類同 _playlists.classify。Shorts 判定靠片長(<=180 秒視為 Shorts;
API 沒有 Shorts 旗標,這是官方定義的近似 — 長片最短也遠超過 3 分鐘)。
查不到片長的影片(API 失敗/格式異常)一律跳過,不猜 Shorts/長片。
排序:由舊到新逐支插到清單最前面(position=0),跑完後最新在最上面,
與每日 hooks 的行為一致。

前置:先跑 scripts/youtube_manage_auth.py 完成管理授權(選 TechSnack Daily),
再跑 scripts/youtube_manage_auth.py --check 確認頻道正確。
"""

import argparse
import re
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from _common import fail, load_env, parse_program_marker, setup_logging
from _playlists import PLAYLISTS, classify
from _youtube_manage import (
    _api,
    add_to_playlist,
    ensure_manage_token,
    ensure_playlists,
    playlist_video_ids,
    verify_channel,
)
from backfill_history import PREFIX_TO_SLUG, VID_TO_SLUG, fetch_uploads

logger = setup_logging("backfill_playlists")

DURATION_RE = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?")


def duration_seconds(iso: str) -> int:
    """ISO8601 片長(PT5M18S)→ 秒;解析失敗回 0(由 plan 視為未知並跳過)。"""
    m = DURATION_RE.fullmatch(iso or "")
    if not m:
        return 0
    h, mnt, s = (int(g) if g else 0 for g in m.groups())
    return h * 3600 + mnt * 60 + s


def slug_of(video: dict) -> str | None:
    """節目歸屬:program: 標記 → 標題前綴 → ID 白名單(同 backfill_history)。"""
    marked = parse_program_marker(video.get("desc"))
    prefix = (video.get("title") or "").split(" - ")[0]
    return marked or PREFIX_TO_SLUG.get(prefix) or VID_TO_SLUG.get(video.get("vid", ""))


def fetch_durations(logger, token: str, vids: list[str]) -> dict[str, int]:
    """批次查片長(videos.list 每 50 支 1 unit);查不到的 id 不出現在回傳 dict。"""
    out: dict[str, int] = {}
    for i in range(0, len(vids), 50):
        data = _api(
            logger, "GET", "videos", token,
            params={
                "part": "contentDetails",
                "id": ",".join(vids[i : i + 50]),
            },
        )
        if data is None:
            continue
        for item in data.get("items", []):
            vid = item.get("id")
            if vid:
                out[vid] = duration_seconds(
                    item.get("contentDetails", {}).get("duration", "")
                )
    return out


def plan(videos: list[dict], durations: dict[str, int]) -> list[tuple[dict, list[str]]]:
    """每支影片 → 應加入的清單 keys;由舊到新排序(position=0 插入用)。

    片長未知(不在 durations 或解析失敗為 0)的影片回空 keys 跳過 —
    與其猜錯 Shorts/長片,寧可漏分外由乾跑數字提醒。
    """
    rows = []
    for video in sorted(videos, key=lambda v: v["published"]):
        dur = durations.get(video["vid"], 0)
        if dur <= 0:
            rows.append((video, []))
            continue
        is_shorts = dur <= 180
        keys = classify(slug_of(video), video["title"], is_shorts)
        rows.append((video, keys))
    return rows


def main() -> None:
    load_env()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="實際寫入(預設乾跑)")
    parser.add_argument(
        "--limit", type=int, default=70,
        help="本次最多寫入次數(每次 50 units;預設 70 = 3,500 units,"
             "保留當天上傳 4,800 units 與 hooks 的配額)",
    )
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit 必須 >= 1")

    token = ensure_manage_token(logger)
    if not token or not verify_channel(logger, token):
        fail(logger, "管理權杖無效或頻道不對,停止(先跑 scripts/youtube_manage_auth.py --check)")

    videos = fetch_uploads(token)
    durations = fetch_durations(logger, token, [v["vid"] for v in videos])
    rows = plan(videos, durations)

    counts: dict[str, int] = {}
    unclassified = 0
    for _video, keys in rows:
        if not keys:
            unclassified += 1
        for key in keys:
            counts[key] = counts.get(key, 0) + 1
    total_writes = sum(counts.values())
    print(f"頻道共 {len(videos)} 支影片,分類結果:")
    for key, (title, _desc) in PLAYLISTS.items():
        print(f"  {title}: {counts.get(key, 0)} 支")
    print(f"  無法分類或片長不明(跳過): {unclassified} 支")
    print(
        f"全量加入需 {total_writes} 次寫入 ≈ {total_writes * 50} units"
        f"(每日池 10,000;本次上限 {args.limit} 次 ≈ {args.limit * 50} units)"
    )

    if not args.write:
        print(
            "\n[DRY-RUN] 未寫入。確認後於當日 08:45 後、19:00 AEDT 前加 --write;"
            "配額重置後重跑可續加。"
        )
        return

    playlists = ensure_playlists(logger, token)
    if not playlists:
        fail(logger, "取得/建立播放清單失敗,停止")
    existing = {
        key: playlist_video_ids(logger, token, pid)
        for key, pid in playlists.items()
    }
    for key, ids in existing.items():
        if ids is None:
            logger.warning(f"[WARN] 播放清單 {key} 列舉失敗 — 本次不寫入該清單")

    writes = skipped = failed = 0
    for video, keys in rows:
        for key in keys:
            if existing.get(key) is None:
                failed += 1  # 列舉失敗的清單不硬加,避免重複
                continue
            if video["vid"] in existing[key]:
                skipped += 1
                continue
            if writes >= args.limit:
                print(
                    f"\n已達本次上限 {args.limit} 次寫入"
                    f"(已加 {writes},跳過已存在 {skipped},失敗 {failed})。"
                    "配額重置(19:00 AEDT)後、隔天上傳完成再重跑即可續加。"
                )
                return
            if add_to_playlist(logger, token, playlists[key], video["vid"]):
                writes += 1
                existing[key].add(video["vid"])
            else:
                failed += 1
    if failed:
        logger.warning(
            f"[WARN] 回填結束但有失敗:加入 {writes},跳過已存在 {skipped},失敗 {failed}"
        )
        sys.exit(1)
    print(f"\n[PASS] 回填完成:加入 {writes},跳過已存在 {skipped},失敗 0")


if __name__ == "__main__":
    main()
