"""YouTube 管理權杖與播放清單/留言 API(與上傳、唯讀權杖分離)。

為什麼是第三份 token,而不是把現有上傳 token 的 scope 擴大:
- 同 _youtube_read 的理由:重新授權生產中的上傳權杖有失效窗口
  (2026-08-14 refresh token 失效導致整日癱瘓)。管理權杖壞了,
  播放清單/留言停擺,但每日上傳照常 — 故障半徑最小。
- scope 用 `youtube.force-ssl`:playlists.* 需要 `youtube` 或
  `youtube.force-ssl`,commentThreads.insert 只接受 force-ssl,
  一個 scope 涵蓋兩者,不必申請兩個。
- device flow 實測 2026-12-20 **不接受** `youtube.force-ssl`
  (`invalid_scope`),且 TVs/limited-input client 也拒絕 localhost redirect
  (`Localhost URI is not allowed for 'NATIVE_DEVICE' clients`)。因此管理權杖
  改走 Desktop app OAuth client(`output/client_secret_desktop.json`)的
  authorization code + PKCE loopback 流程,見 authorize_manage_token 與
  youtube_manage_auth.py 說明。

所有寫入函式都是 best-effort:失敗回 None/False 並 WARN,絕不 raise 到
上傳主流程。播放清單是轉換優化,不是上傳的必要條件。

品牌帳號(Brand Account)注意:實測 2026-09-16 / 2026-12-20 `channels.list(mine=true)`
與 `playlists.list(mine=true)` 在品牌帳號情境下會回空或 404,但 `channels.list(forHandle=...)`
與 `playlists.list(channelId=...)` 查得到。fallback 需要明確設
`YOUTUBE_MANAGE_BRAND_FALLBACK=1` 才啟用 — forHandle 是公開資料,不能證明
token 有寫入權,所以預設寧可停下來;且 playlists.insert 後會驗證回傳的
snippet.channelId 必須等於目標頻道,不符就刪掉剛建的清單(避免建到錯頻道)。
"""

import os

import httpx
from _common import OUTPUT_DIR, save_json
from _playlists import PLAYLISTS
from _youtube import _save_token, ensure_token, load_client_secret, loopback_auth
from channel_stats import CHANNEL_HANDLE_ENV, DEFAULT_CHANNEL_HANDLE

MANAGE_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"
MANAGE_TOKEN_PATH = OUTPUT_DIR / "youtube_manage_token.json"
# 管理權杖的 Desktop app OAuth client(device flow 實測不接受 force-ssl,
# 且 TVs/limited-input client 不接受 localhost redirect — 需獨立的桌面應用程式 client)。
DESKTOP_CLIENT_SECRET_PATH = OUTPUT_DIR / "client_secret_desktop.json"
# key → playlist_id 的記錄檔(供人工排查用;冪等一律以 YouTube 現況標題比對為準,
# 不信任這份可能過期的快取)。
PLAYLISTS_CACHE = OUTPUT_DIR / "playlists.json"
API = "https://www.googleapis.com/youtube/v3"
# 品牌帳號 fallback 開關:設 1 才允許在 channels.list(mine=true) 回空時改用
# forHandle/channelId。詳見模組 docstring。
BRAND_FALLBACK_ENV = "YOUTUBE_MANAGE_BRAND_FALLBACK"


def _expected_handle() -> str:
    """預期的頻道 handle;load_env 之後才讀,支援 .env 覆寫。"""
    return os.environ.get(CHANNEL_HANDLE_ENV) or DEFAULT_CHANNEL_HANDLE


def _brand_fallback_allowed() -> bool:
    return os.environ.get(BRAND_FALLBACK_ENV, "0") == "1"


def ensure_manage_token(logger, fatal: bool = True) -> str | None:
    """回傳有效的管理用 access token(不存在時啟動 device flow 首次授權)。

    fatal=False: 任何權杖問題只 WARN 回 None — 給上傳後的 best-effort hooks 用,
    不能讓管理權杖壞掉把已成功的上傳變成非零退出(cron 會整天重跑)。
    """
    try:
        return ensure_token(
            logger,
            MANAGE_TOKEN_PATH,
            MANAGE_SCOPE,
            "youtube_manage_auth.py",
            fatal=fatal,
        )
    except SystemExit:
        # ensure_token(fatal=False) 已避開大部分 fail();剩下的來自
        # load_client_secret / device_auth 內的 fail()(僅互動 tty 路徑),
        # 這裡再兜一層確保 hooks 永不被 SystemExit 中斷。
        if fatal:
            raise
        logger.warning("[WARN] 管理權杖取得失敗(非致命),跳過播放清單/留言")
        return None


def authorize_manage_token(logger) -> str:
    """首次/重新取得管理權杖:Desktop app loopback flow(authorization code + PKCE)。

    scope `youtube.force-ssl` 不支援 device flow(實測 invalid_scope),所以
    不能用上傳權杖那套;改讀 `output/client_secret_desktop.json` 走瀏覽器授權,
    成功後存到 MANAGE_TOKEN_PATH(0600)。
    """
    client = load_client_secret(logger, DESKTOP_CLIENT_SECRET_PATH)
    token = loopback_auth(logger, client, MANAGE_SCOPE)
    _save_token(token, MANAGE_TOKEN_PATH)
    logger.info(f"[OK] 授權完成,token 已存到 {MANAGE_TOKEN_PATH}")
    return token["access_token"]


def _api(logger, method: str, path: str, token: str, **kwargs) -> dict | None:
    """呼叫 Data API;非 2xx / 非 JSON 回 None 並 WARN(best-effort,不 fail 主流程)。"""
    try:
        resp = httpx.request(
            method,
            f"{API}/{path}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=30.0,
            **kwargs,
        )
    except httpx.HTTPError as exc:
        logger.warning(f"[WARN] YouTube API {path} 連線失敗: {exc}")
        return None
    if resp.status_code not in (200, 201, 204):
        logger.warning(
            f"[WARN] YouTube API {path} 失敗 (HTTP {resp.status_code}): {resp.text[:300]}"
        )
        return None
    if resp.status_code == 204:
        return {}
    try:
        data = resp.json()
    except ValueError as exc:
        logger.warning(f"[WARN] YouTube API {path} 回應不是 JSON: {exc}")
        return None
    if not isinstance(data, dict):
        logger.warning(f"[WARN] YouTube API {path} 回應格式異常")
        return None
    return data


def _resolve_target(logger, token: str) -> dict | None:
    """解析 token 對應/目標的頻道資訊。

    先試 `channels.list(mine=true)`(owned=True);回空表示品牌帳號或授權時
    沒選到頻道,改用 `forHandle` 查(owned=False,僅公開資料)。
    查不到回 None。
    """
    data = _api(
        logger,
        "GET",
        "channels",
        token,
        params={"part": "snippet", "mine": "true"},
    )
    items = (data or {}).get("items") or []
    owned = bool(items)
    if not items:
        data = _api(
            logger,
            "GET",
            "channels",
            token,
            params={"part": "snippet", "forHandle": _expected_handle()},
        )
        items = (data or {}).get("items") or []
    if not items:
        logger.warning(
            "[WARN] 管理權杖查不到頻道(已試 mine=true 與 "
            f"forHandle={_expected_handle()})— 跳過播放清單/留言"
        )
        return None
    item = items[0]
    channel_id = item.get("id", "")
    if not channel_id:
        logger.warning("[WARN] 頻道回應缺少 id — 跳過播放清單/留言")
        return None
    snippet = item.get("snippet") or {}
    return {
        "id": channel_id,
        "handle": snippet.get("customUrl", "") or "",
        "owned": owned,
    }


def verify_channel(logger, token: str) -> bool:
    """確認 token 對應的頻道是 EXPECTED_HANDLE;不是就拒絕所有寫入。"""
    info = _resolve_target(logger, token)
    if info is None:
        return False
    expected = _expected_handle()
    handle = info["handle"]
    if handle.lower() != expected.lower():
        logger.warning(
            f"[WARN] 管理權杖的頻道是 {handle!r},不是 {expected!r} — 拒絕寫入,避免清單建到錯的頻道"
        )
        return False
    if not info["owned"]:
        if not _brand_fallback_allowed():
            logger.warning(
                "[WARN] channels.list(mine=true) 回空(品牌帳號)— 無法用 mine=true "
                f"驗證權杖擁有 {expected};確認授權帳號/頻道正確後,如要使用 "
                f"forHandle fallback 請在 .env 設 {BRAND_FALLBACK_ENV}=1"
            )
            return False
        logger.warning(
            f"[WARN] channels.list(mine=true) 回空(品牌帳號)— 以 forHandle "
            f"{expected} 解析到頻道 {info['id']} 繼續"
            f"({BRAND_FALLBACK_ENV}=1;forHandle 無法證明寫入權,"
            "建立清單時會再驗證 channelId)"
        )
    return True


def ensure_playlists(logger, token: str) -> dict[str, str]:
    """確保 PLAYLISTS 定義的清單都存在,回傳 key → playlist_id。

    冪等:先列舉既有清單以標題比對,缺的才建(playlists.insert 50 units)。
    列舉失敗回空 dict,呼叫端據此跳過 — 不在未知狀態下亂建清單。
    品牌帳號(owned=False)列舉改用 channelId;建立後驗證回傳的 channelId,
    不是目標頻道就立刻刪除剛建的清單並拒絕回報成功。
    """
    info = _resolve_target(logger, token)
    if info is None:
        return {}
    if not info["owned"] and not _brand_fallback_allowed():
        logger.warning(
            f"[WARN] 品牌帳號 fallback 未啟用({BRAND_FALLBACK_ENV}!=1) — 不列舉/建立播放清單"
        )
        return {}

    existing: dict[str, str] = {}
    page = None
    while True:
        params = {"part": "snippet", "maxResults": 50}
        if info["owned"]:
            params["mine"] = "true"
        else:
            params["channelId"] = info["id"]
        if page:
            params["pageToken"] = page
        data = _api(logger, "GET", "playlists", token, params=params)
        if data is None:
            return {}
        for item in data.get("items", []):
            existing[item["snippet"]["title"]] = item["id"]
        page = data.get("nextPageToken")
        if not page:
            break

    result: dict[str, str] = {}
    for key, (title, description) in PLAYLISTS.items():
        if title in existing:
            result[key] = existing[title]
            continue
        created = _api(
            logger,
            "POST",
            "playlists",
            token,
            params={"part": "snippet,status"},
            json={
                "snippet": {"title": title, "description": description},
                "status": {"privacyStatus": "public"},
            },
        )
        if not created or not created.get("id"):
            continue
        created_channel = (created.get("snippet") or {}).get("channelId", "")
        if created_channel != info["id"]:
            logger.error(
                f"[FAIL] 建立清單 {title!r} 落在錯誤頻道 {created_channel!r}"
                f" (預期 {info['id']!r}) — 刪除剛建立的清單並中止"
            )
            delete_playlist(logger, token, created["id"])
            return {}
        result[key] = created["id"]
        logger.info(f"[INFO] 已建立播放清單 {title}: {created['id']}")
    if result:
        # 只作人工排查記錄;不用於冪等判斷(見 PLAYLISTS_CACHE 註解)
        save_json(result, PLAYLISTS_CACHE)
    return result


def delete_playlist(logger, token: str, playlist_id: str) -> bool:
    """刪除播放清單(僅用於清掉剛建到錯誤頻道的清單)。"""
    data = _api(
        logger,
        "DELETE",
        "playlists",
        token,
        params={"id": playlist_id},
    )
    return data is not None


def playlist_video_ids(logger, token: str, playlist_id: str) -> set[str] | None:
    """清單內現有 video_id 集合;列舉失敗回 None(呼叫端應跳過,避免重複加入)。"""
    ids: set[str] = set()
    page = None
    while True:
        params = {
            "part": "contentDetails",
            "playlistId": playlist_id,
            "maxResults": 50,
        }
        if page:
            params["pageToken"] = page
        data = _api(logger, "GET", "playlistItems", token, params=params)
        if data is None:
            return None
        for item in data.get("items", []):
            vid = (item.get("contentDetails") or {}).get("videoId")
            if vid:
                ids.add(vid)
        page = data.get("nextPageToken")
        if not page:
            return ids


def add_to_playlist(logger, token: str, playlist_id: str, video_id: str, position: int = 0) -> bool:
    """把影片加進清單(預設放最前面,新片在上)。50 units。"""
    data = _api(
        logger,
        "POST",
        "playlistItems",
        token,
        params={"part": "snippet"},
        json={
            "snippet": {
                "playlistId": playlist_id,
                "position": position,
                "resourceId": {"kind": "youtube#video", "videoId": video_id},
            }
        },
    )
    return data is not None


def post_comment(logger, token: str, video_id: str, text: str) -> str | None:
    """在影片下發一則留言,回傳 comment id。50 units。

    置頂沒有 API,只能 Studio 手動 — 這裡只負責把留言發出去。
    """
    data = _api(
        logger,
        "POST",
        "commentThreads",
        token,
        params={"part": "snippet"},
        json={
            "snippet": {
                "videoId": video_id,
                "topLevelComment": {"snippet": {"textOriginal": text}},
            }
        },
    )
    if not data:
        return None
    try:
        return data["snippet"]["topLevelComment"]["id"]
    except (KeyError, TypeError):
        return data.get("id")
