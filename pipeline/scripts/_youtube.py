"""YouTube OAuth 共用元件: device flow 認證 + token 管理 + 上傳 helper。

純 httpx 實作,不依賴 google SDK。
Token 存在 output/youtube_token.json(0600),憑證在 output/client_secret.json。
"""

import base64
import hashlib
import json
import os
import secrets
import sys
import time
import urllib.parse
from pathlib import Path

import httpx
from _common import OUTPUT_DIR, fail

TOKEN_PATH = OUTPUT_DIR / "youtube_token.json"
CLIENT_SECRET_PATH = OUTPUT_DIR / "client_secret.json"
DEVICE_CODE_URL = "https://oauth2.googleapis.com/device/code"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/youtube.upload"  # 最小權限: 只上傳
# Desktop app OAuth client 的 loopback redirect URI(瀏覽器會跳轉到這裡;
# 無 listener 時顯示無法連線是正常的,使用者把網址列完整網址貼回即可)。
LOOPBACK_REDIRECT_URI = "http://127.0.0.1:8765"


def load_client_secret(logger, path: Path | None = None) -> dict:
    """讀取 Google Cloud OAuth client JSON,回傳 client_id/secret。"""
    path = path or CLIENT_SECRET_PATH
    if not path.exists():
        fail(
            logger,
            f"找不到 {path}",
            f"請從 Google Cloud Console 下載 OAuth 用戶端 JSON 並存成 {path}",
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        installed = data.get("installed", data.get("web", {}))
        # 憑證必須 0600(曾以 0644 躺在磁碟上)— 強制收緊,避免被其他本機使用者讀走
        os.chmod(path, 0o600)
        return {
            "client_id": installed["client_id"],
            "client_secret": installed["client_secret"],
        }
    except (json.JSONDecodeError, KeyError) as exc:
        fail(logger, f"{path.name} 格式不正確", str(exc))


def device_auth(logger, client: dict, scope: str = SCOPE) -> dict:
    """OAuth device flow — 印出網址與代碼,由使用者在任何裝置的瀏覽器完成。

    scope 預設為上傳權限;唯讀流程傳入 READ_SCOPE 以取得不同用途的權杖。
    注意 device flow 只接受特定 scope 清單 — `yt-analytics.readonly` 實測會被拒
    (invalid_scope),`youtube.readonly` 與 `youtube.upload` 皆可。
    """
    logger.info("[INFO] 取得裝置授權碼 ...")
    resp = httpx.post(
        DEVICE_CODE_URL,
        data={"client_id": client["client_id"], "scope": scope},
        timeout=30.0,
    )
    if resp.status_code != 200:
        fail(
            logger,
            f"取得裝置授權碼失敗 (HTTP {resp.status_code})",
            resp.text[:800]
            + "\n注意: device flow 需要 OAuth client 類型為「TVs and Limited Input devices」(桌面應用程式類型會被拒絕)",
        )
    d = resp.json()
    logger.info("=" * 60)
    logger.info(f"  1. 在瀏覽器打開: {d['verification_url']}")
    logger.info(f"  2. 輸入代碼:     {d['user_code']}")
    logger.info("=" * 60)

    deadline = time.time() + d.get("expires_in", 1800)
    interval = d.get("interval", 5)
    while time.time() < deadline:
        time.sleep(interval)
        poll = httpx.post(
            TOKEN_URL,
            data={
                "client_id": client["client_id"],
                "client_secret": client["client_secret"],
                "device_code": d["device_code"],
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            },
            timeout=30.0,
        )
        body = poll.json()
        if poll.status_code == 200 and "access_token" in body:
            if "refresh_token" not in body:
                fail(
                    logger,
                    "授權回應缺少 refresh_token(重複授權時 Google 可能省略)",
                    "請刪除 output/youtube_token.json 後重新執行 youtube_auth.py",
                )
            body["client_id"] = client["client_id"]
            body["client_secret"] = client["client_secret"]
            body["expires_at"] = time.time() + body.get("expires_in", 3600) - 60
            return body
        err = body.get("error", "")
        if err in ("authorization_pending", "slow_down"):
            if err == "slow_down":
                interval += 5
            continue
        fail(
            logger,
            f"裝置授權失敗: {err or 'unknown'}",
            json.dumps(body, ensure_ascii=False),
        )
    fail(logger, "裝置授權逾時(5 分鐘內未完成授權)")


def _pkce_pair() -> tuple[str, str]:
    """產生 PKCE code_verifier 與 S256 code_challenge。"""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def build_loopback_auth_url(
    client_id: str,
    scope: str,
    code_challenge: str,
    state: str,
    redirect_uri: str = LOOPBACK_REDIRECT_URI,
) -> str:
    """組 authorization code + PKCE 授權網址(Desktop app client)。"""
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": scope,
        "access_type": "offline",
        "prompt": "consent",
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "state": state,
    }
    return f"{AUTH_URL}?{urllib.parse.urlencode(params)}"


def parse_loopback_code(user_input: str, expected_state: str) -> str:
    """從使用者貼回的 redirect URL(或裸 code)取出 authorization code。

    貼回網址時驗證 error 與 state;裸 code 無法驗 state,但授權碼仍綁定
    PKCE code_verifier,別處無法兌換。
    """
    text = (user_input or "").strip()
    if not text:
        raise ValueError("輸入為空")
    if "://" in text or "code=" in text:
        parsed = urllib.parse.urlparse(text)
        qs = urllib.parse.parse_qs(parsed.query)
        if "error" in qs:
            detail = (qs.get("error_description") or [""])[0]
            raise ValueError(f"授權被拒: {qs['error'][0]} {detail}".strip())
        code = (qs.get("code") or [""])[0]
        if not code:
            raise ValueError("網址中找不到 code 參數")
        state = (qs.get("state") or [""])[0]
        if not state:
            raise ValueError("網址中找不到 state 參數(請複製完整網址)")
        if state != expected_state:
            raise ValueError("state 不符(請重新執行授權)")
        return code
    if any(ch.isspace() for ch in text):
        raise ValueError("輸入含空白,請貼上完整網址或單一 code")
    return text


def loopback_auth(logger, client: dict, scope: str) -> dict:
    """Desktop app 的 authorization code + PKCE 流程(手動貼回 redirect URL)。

    為什麼需要:device flow 實測不接受 `youtube.force-ssl`(invalid_scope),
    而 TVs/limited-input client 也要不了 localhost redirect
    (`Localhost URI is not allowed for 'NATIVE_DEVICE' clients`)。改用
    Desktop app 類型的 OAuth client 開瀏覽器授權,使用者把跳轉後的網址貼回
    終端(瀏覽器顯示 127.0.0.1 無法連線是正常的,code 在網址列上)。
    """
    verifier, challenge = _pkce_pair()
    state = secrets.token_urlsafe(16)
    url = build_loopback_auth_url(client["client_id"], scope, challenge, state)
    logger.info("=" * 60)
    logger.info(f"  1. 在瀏覽器打開: {url}")
    logger.info("  2. 登入並在帳號／頻道選擇畫面選 TechSnack Daily,同意授權")
    logger.info(
        f"  3. 瀏覽器會跳到 {LOOPBACK_REDIRECT_URI}/?code=...(無法載入是正常的)"
    )
    logger.info("  4. 把網址列上的完整網址貼回這裡(或只貼 code 值)")
    logger.info("=" * 60)
    raw = sys.stdin.readline()
    if not raw:
        fail(
            logger,
            "沒有讀到授權回應(非互動輸入)",
            "請在互動式終端執行 python scripts/youtube_manage_auth.py",
        )
    try:
        code = parse_loopback_code(raw, state)
    except ValueError as exc:
        fail(logger, f"授權輸入無法解析: {exc}")
    resp = httpx.post(
        TOKEN_URL,
        data={
            "client_id": client["client_id"],
            "client_secret": client["client_secret"],
            "code": code,
            "code_verifier": verifier,
            "grant_type": "authorization_code",
            "redirect_uri": LOOPBACK_REDIRECT_URI,
        },
        timeout=30.0,
    )
    if resp.status_code != 200:
        fail(
            logger,
            f"兌換 token 失敗 (HTTP {resp.status_code})",
            resp.text[:800],
        )
    body = resp.json()
    if "refresh_token" not in body:
        fail(
            logger,
            "授權回應缺少 refresh_token(重複授權時 Google 可能省略)",
            "請撤銷舊授權後重跑 python scripts/youtube_manage_auth.py",
        )
    body["client_id"] = client["client_id"]
    body["client_secret"] = client["client_secret"]
    body["expires_at"] = time.time() + body.get("expires_in", 3600) - 60
    return body


def _save_token(token: dict, path: Path = TOKEN_PATH) -> None:
    """原子寫入權杖: 先寫 temp + chmod,再 os.replace — 中間過程不會出現
    0644 權限或截斷內容的正式檔案(VM 暫停/斷電也不留殘骸)。"""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(token, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def ensure_token(
    logger, token_path: Path, scope: str, auth_script: str, fatal: bool = True
) -> str | None:
    """通用權杖管理: 讀取快取 → 過期則 refresh → 不存在則走 device flow。

    抽成通用形式是為了讓唯讀權杖(見 _youtube_read.py)共用同一套
    refresh 重試 / 快速失敗 / 原子寫入行為,不必複製一份邏輯。

    fatal=False: 任何權杖問題只 WARN 並回 None、不 sys.exit — 給 best-effort
    的 hooks 用(管理權杖壞掉不能拖垮已成功的上傳);預設 True 維持原契約。
    """

    def _abort(message: str, details: str = "") -> None:
        if fatal:
            fail(logger, message, details)
        logger.warning(f"[WARN] {message}" + (f" — {details}" if details else ""))

    if not token_path.exists():
        # 非互動環境(cron)沒有「人」能開瀏覽器 — 直接快速失敗,不啟動 device flow
        # 空等(2026-08-14 實測: cron 下啟動後卡 2 小時直到 expired_token,整日癱瘓)。
        if not sys.stdin.isatty():
            _abort(
                f"沒有有效的 {token_path.name},且目前不是互動式終端(cron 環境)",
                f"請在互動式終端執行 python scripts/{auth_script} 完成授權後重跑",
            )
            return None
        client = load_client_secret(logger)
        token = device_auth(logger, client, scope=scope)
        _save_token(token, token_path)
        logger.info(f"[OK] 授權完成,token 已存到 {token_path}")
        return token["access_token"]

    try:
        token = json.loads(token_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        _abort(
            f"{token_path} 內容損壞(不是 JSON)",
            f"刪除該檔後重跑 python scripts/{auth_script} 即可重新授權(device flow)",
        )
        return None
    if token.get("expires_at", 0) > time.time():
        return token["access_token"]
    if not token.get("refresh_token"):
        _abort(
            "token 檔缺少 refresh_token(檔案可能損壞)",
            f"請刪除 {token_path} 後重跑 python scripts/{auth_script}",
        )
        return None

    # refresh: 暫時性錯誤(429/5xx)重試並保留 token;認證錯誤(400 級)才清除
    logger.info("[INFO] access token 過期,自動 refresh ...")
    resp = None
    for _attempt in range(2):
        resp = httpx.post(
            TOKEN_URL,
            data={
                "client_id": token["client_id"],
                "client_secret": token["client_secret"],
                "refresh_token": token["refresh_token"],
                "grant_type": "refresh_token",
            },
            timeout=30.0,
        )
        if resp.status_code == 200:
            break
        if resp.status_code in (429,) or resp.status_code >= 500:
            logger.warning(
                f"[WARN] refresh 暫時失敗 (HTTP {resp.status_code}),5s 後重試 ..."
            )
            time.sleep(5)
            continue
        token_path.unlink(missing_ok=True)
        _abort(
            f"refresh 失敗 (HTTP {resp.status_code}) — 已清除 token,請重跑 {auth_script}",
            resp.text[:500]
            + "\n(若為測試模式 OAuth app,refresh token 約 7 天到期,屬預期現象;重新授權即可)",
        )
        return None
    else:
        _abort(
            f"refresh 暫時失敗 (HTTP {resp.status_code}) — token 已保留,稍後重試",
            resp.text[:500],
        )
        return None
    new = resp.json()
    token.update(
        {
            "access_token": new["access_token"],
            "expires_at": time.time() + new.get("expires_in", 3600) - 60,
        }
    )
    _save_token(token, token_path)
    logger.info("[OK] token 已 refresh")
    return token["access_token"]


def ensure_access_token(logger) -> str:
    """回傳有效的上傳用 access token(必要時自動 refresh / 首次授權)。"""
    token = ensure_token(logger, TOKEN_PATH, SCOPE, "youtube_auth.py")
    if token is None:  # pragma: no cover - fatal=True 時 ensure_token 直接 fail
        fail(logger, "無法取得上傳用 access token")
    return token
