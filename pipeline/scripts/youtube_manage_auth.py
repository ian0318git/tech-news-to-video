#!/usr/bin/env python3
"""YouTube 管理授權(device flow) — 供播放清單/留言寫入使用。

用法:
  python scripts/youtube_manage_auth.py           # 首次授權(管理)
  python scripts/youtube_manage_auth.py --check   # 驗證現有管理權杖

與 youtube_auth.py / youtube_read_auth.py 分離:此權杖可寫播放清單與留言,
壞了也不影響每日上傳。授權時請選 TechSnack Daily 頻道
(ian0318ai@gmail.com 帳號下),選錯頻道寫入會被 verify_channel 擋下。
前置: output/client_secret.json 已就位(與上傳共用同一組 OAuth 憑證)。
輸出: output/youtube_manage_token.json (0600)

注意:device flow 是否接受 youtube.force-ssl scope 尚未實測。
若回 invalid_scope,改走桌面 OAuth loopback(瀏覽器授權)取得 token
存成同一路徑即可,其餘程式不需改。
品牌帳號:若 channels.list(mine=true) 回空,--check 會提示設定
YOUTUBE_MANAGE_BRAND_FALLBACK=1(詳見 _youtube_manage.py 說明)。
"""

import sys

from _common import fail, load_env, setup_logging
from _youtube import load_client_secret
from _youtube_manage import MANAGE_TOKEN_PATH, ensure_manage_token, verify_channel

logger = setup_logging("youtube_manage_auth")


def main() -> None:
    load_env()
    if "--check" in sys.argv:
        if not MANAGE_TOKEN_PATH.exists():
            fail(logger, "沒有管理 token — 請先執行 python scripts/youtube_manage_auth.py")
        token = ensure_manage_token(logger)
        if not token or not verify_channel(logger, token):
            fail(logger, "管理權杖無效或頻道不對 — 請刪除 token 後重新授權並選對頻道")
        logger.info("[PASS] 管理權杖有效,頻道正確")
        return

    load_client_secret(logger)  # 先驗證憑證存在,避免等到授權才發現缺檔案
    token = ensure_manage_token(logger)
    if not token or not verify_channel(logger, token):
        fail(
            logger,
            "授權完成但失敗 — 請移除 output/youtube_manage_token.json 後重新授權,"
            "並在授權畫面選 TechSnack Daily 頻道",
        )
    logger.info("[PASS] 管理授權完成 — 播放清單/留言寫入可用")


if __name__ == "__main__":
    main()
