"""播放清單分類、管理 API 安全閘與上傳後 hooks 的測試(不連網)。"""

import json
import logging

import _youtube_manage as ym
import httpx
import pytest
import youtube_upload
from _playlists import classify, shorts_comment_text
from backfill_playlists import duration_seconds, plan, slug_of
from youtube_upload import post_upload_hooks, same_day_long


def _logger():
    return logging.getLogger("test_playlists")


@pytest.fixture(autouse=True)
def _clean_playlist_env(monkeypatch):
    """避免外部/機器環境的開關與 handle 影響測試。"""
    for name in (
        "PLAYLISTS",
        "SHORTS_COMMENT",
        "YOUTUBE_CHANNEL_HANDLE",
        "YOUTUBE_MANAGE_BRAND_FALLBACK",
    ):
        monkeypatch.delenv(name, raising=False)


def _set_env(monkeypatch, *, playlists="1", shorts_comment="1"):
    monkeypatch.setenv("PLAYLISTS", playlists)
    monkeypatch.setenv("SHORTS_COMMENT", shorts_comment)


def _seed_records(cdir, extra=None):
    """建立含同日長片與 Shorts 的上傳記錄檔。"""
    records = {
        "video_2026-12-20.branded.mp4": {
            "video_id": "LONGVID",
            "url": "https://youtu.be/LONGVID",
            "title": "Long Briefing",
            "status": "done",
        },
        "shorts_2026-12-20.mp4": {
            "video_id": "SHORTVID",
            "url": "https://youtu.be/SHORTVID",
            "title": "Short Briefing",
            "status": "done",
        },
    }
    for name, patch in (extra or {}).items():
        records[name].update(patch)
    youtube_upload.save_upload_records(records, cdir)


def _install_fake_manage(
    monkeypatch, tmp_path, *, playlists=None, existing=None, comment_id="CMT1"
):
    """把 _youtube_manage 的網路/權杖層換成記錄呼叫的假函式。"""
    calls = {
        "ensure_token": 0,
        "verify": 0,
        "ensure_playlists": 0,
        "playlist_video_ids": [],
        "add": [],
        "comment": [],
    }
    token_path = tmp_path / "youtube_manage_token.json"
    token_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(ym, "MANAGE_TOKEN_PATH", token_path)

    def fake_token(logger, fatal=True):
        calls["ensure_token"] += 1
        return "TOK"

    def fake_verify(logger, token):
        calls["verify"] += 1
        return True

    def fake_ensure_playlists(logger, token):
        calls["ensure_playlists"] += 1
        return dict(playlists or {})

    def fake_existing(logger, token, pid):
        calls["playlist_video_ids"].append(pid)
        return set((existing or {}).get(pid, set()))

    def fake_add(logger, token, pid, vid, position=0):
        calls["add"].append((pid, vid))
        return True

    def fake_comment(logger, token, vid, text):
        calls["comment"].append((vid, text))
        return comment_id

    monkeypatch.setattr(ym, "ensure_manage_token", fake_token)
    monkeypatch.setattr(ym, "verify_channel", fake_verify)
    monkeypatch.setattr(ym, "ensure_playlists", fake_ensure_playlists)
    monkeypatch.setattr(ym, "playlist_video_ids", fake_existing)
    monkeypatch.setattr(ym, "add_to_playlist", fake_add)
    monkeypatch.setattr(ym, "post_comment", fake_comment)
    return calls


# --- 分類與文字純函式 ------------------------------------------------------


def test_shorts_only_go_to_shorts_playlist():
    assert classify("tech", "Nvidia GPU in 60 seconds", True) == ["shorts"]


def test_embedded_main_plus_one_topic():
    assert classify("embedded", "Raspberry Pi 5 NVMe Boot Fix", False) == [
        "embedded",
        "sbc",
    ]


def test_topic_priority_sbc_over_security_over_ai():
    # 同時命中多主題只取一個(配額:每多一個清單多 50 units)
    assert classify("tech", "Nvidia GPU Botnet on Raspberry Pi", False) == [
        "tech",
        "sbc",
    ]
    assert classify("tech", "Botnet Exploits Nvidia GPU", False) == [
        "tech",
        "security",
    ]


def test_unknown_slug_only_topic_or_empty():
    assert classify(None, "OpenAI Launches New Model", False) == ["ai"]
    assert classify(None, "Some Random Video", False) == []


def test_no_topic_match_keeps_main_only():
    assert classify("embedded", "AMD Zen 6 ECC on Linux", False) == ["embedded"]


def test_shorts_comment_contains_title_and_url():
    text = shorts_comment_text("AMD Zen 6 ECC", "https://youtu.be/abc")
    assert "AMD Zen 6 ECC" in text
    assert "https://youtu.be/abc" in text


def test_duration_seconds():
    assert duration_seconds("PT58S") == 58
    assert duration_seconds("PT5M18S") == 318
    assert duration_seconds("PT1H2M3S") == 3723
    assert duration_seconds("") == 0
    assert duration_seconds("garbage") == 0


def test_slug_of_marker_wins_over_prefix():
    video = {
        "vid": "x",
        "title": "TechSnack Daily - Something",
        "desc": "summary\nprogram: embedded",
    }
    assert slug_of(video) == "embedded"


def test_plan_sorts_oldest_first_and_detects_shorts_by_duration():
    videos = [
        {
            "vid": "new",
            "title": "Kernel News",
            "published": "2026-10-09T00:00:00Z",
            "desc": "program: embedded",
        },
        {
            "vid": "old",
            "title": "Quick Tip",
            "published": "2026-10-08T00:00:00Z",
            "desc": "program: tech",
        },
    ]
    rows = plan(videos, {"new": 318, "old": 58})
    assert [v["vid"] for v, _ in rows] == ["old", "new"]
    assert rows[0][1] == ["shorts"]
    assert rows[1][1] == ["embedded"]


def test_plan_skips_unknown_duration_instead_of_guessing():
    video = {
        "vid": "x",
        "title": "Kernel News",
        "published": "2026-10-08T00:00:00Z",
        "desc": "program: embedded",
    }
    assert plan([video], {}) == [(video, [])]
    assert plan([video], {"x": 0}) == [(video, [])]


def test_same_day_long_requires_done_record(tmp_path):
    (tmp_path / "youtube_uploads.json").write_text(
        json.dumps(
            {
                "video_2026-10-08.branded.mp4": {
                    "status": "done",
                    "url": "https://youtu.be/long1",
                    "title": "Long",
                },
                "video_2026-10-07.branded.mp4": {"status": "uploading"},
            }
        ),
        encoding="utf-8",
    )
    rec = same_day_long(tmp_path, tmp_path / "shorts_2026-10-08.mp4")
    assert rec["url"] == "https://youtu.be/long1"
    assert same_day_long(tmp_path, tmp_path / "shorts_2026-10-07.mp4") is None
    assert same_day_long(tmp_path, tmp_path / "shorts_2026-10-09.mp4") is None


# --- 上傳後 hooks(best-effort、冪等、重試) ---------------------------------


def test_post_upload_hooks_persists_playlists_and_comment(tmp_path, monkeypatch):
    """hooks 成功後必須寫回 youtube_uploads.json(曾因函式名寫錯而靜默不存)。"""
    _set_env(monkeypatch)
    _seed_records(tmp_path)
    calls = _install_fake_manage(
        monkeypatch,
        tmp_path,
        playlists={"shorts": "P_SHORTS"},
        existing={"P_SHORTS": set()},
    )
    records = youtube_upload.load_upload_records(tmp_path)
    post_upload_hooks(
        records,
        tmp_path,
        tmp_path / "shorts_2026-12-20.mp4",
        {"slug": "tech"},
        "SHORTVID",
        "Anthropic Restricts AI Research Access",
    )

    saved = json.loads(
        (tmp_path / "youtube_uploads.json").read_text(encoding="utf-8")
    )
    rec = saved["shorts_2026-12-20.mp4"]
    assert rec["playlists"] == ["shorts"]
    assert rec["comment_id"] == "CMT1"
    assert calls["add"] == [("P_SHORTS", "SHORTVID")]
    assert calls["comment"][0][0] == "SHORTVID"
    assert "https://youtu.be/LONGVID" in calls["comment"][0][1]
    assert "Long Briefing" in calls["comment"][0][1]


def test_post_upload_hooks_second_run_makes_no_api_calls(tmp_path, monkeypatch):
    _set_env(monkeypatch)
    _seed_records(
        tmp_path,
        {"shorts_2026-12-20.mp4": {"playlists": ["shorts"], "comment_id": "CMT1"}},
    )
    calls = _install_fake_manage(
        monkeypatch, tmp_path, playlists={"shorts": "P_SHORTS"}
    )
    records = youtube_upload.load_upload_records(tmp_path)
    post_upload_hooks(
        records,
        tmp_path,
        tmp_path / "shorts_2026-12-20.mp4",
        {"slug": "tech"},
        "SHORTVID",
        "x",
    )
    assert calls["ensure_token"] == 0
    assert calls["ensure_playlists"] == 0
    assert calls["playlist_video_ids"] == []
    assert calls["add"] == []
    assert calls["comment"] == []


def test_post_upload_hooks_retries_missing_comment_after_playlists_done(
    tmp_path, monkeypatch
):
    """playlists 已完成但 comment_id 缺(上次失敗/長片晚到)→ 仍要補留言。"""
    _set_env(monkeypatch)
    _seed_records(tmp_path, {"shorts_2026-12-20.mp4": {"playlists": ["shorts"]}})
    calls = _install_fake_manage(
        monkeypatch, tmp_path, playlists={"shorts": "P_SHORTS"}
    )
    records = youtube_upload.load_upload_records(tmp_path)
    post_upload_hooks(
        records,
        tmp_path,
        tmp_path / "shorts_2026-12-20.mp4",
        {"slug": "tech"},
        "SHORTVID",
        "x",
    )
    saved = json.loads((tmp_path / "youtube_uploads.json").read_text(encoding="utf-8"))
    assert saved["shorts_2026-12-20.mp4"]["comment_id"] == "CMT1"
    assert calls["ensure_playlists"] == 0
    assert calls["add"] == []
    assert calls["comment"]


def test_post_upload_hooks_retries_only_missing_playlist_keys(tmp_path, monkeypatch):
    """部分清單成功(embedded 已存)後,下次只補缺的 sbc。"""
    _set_env(monkeypatch)
    _seed_records(
        tmp_path,
        {
            "video_2026-12-20.branded.mp4": {
                "title": "Raspberry Pi 5 NVMe Boot Fix",
                "playlists": ["embedded"],
            }
        },
    )
    calls = _install_fake_manage(
        monkeypatch,
        tmp_path,
        playlists={"embedded": "P_EMB", "sbc": "P_SBC"},
        existing={"P_EMB": {"LONGVID"}, "P_SBC": set()},
    )
    records = youtube_upload.load_upload_records(tmp_path)
    post_upload_hooks(
        records,
        tmp_path,
        tmp_path / "video_2026-12-20.branded.mp4",
        {"slug": "embedded"},
        "LONGVID",
        "Raspberry Pi 5 NVMe Boot Fix",
    )
    saved = json.loads((tmp_path / "youtube_uploads.json").read_text(encoding="utf-8"))
    assert saved["video_2026-12-20.branded.mp4"]["playlists"] == ["embedded", "sbc"]
    assert calls["playlist_video_ids"] == ["P_SBC"]
    assert calls["add"] == [("P_SBC", "LONGVID")]


def test_playlists_toggle_off_does_not_disable_shorts_comment(tmp_path, monkeypatch):
    _set_env(monkeypatch, playlists="0", shorts_comment="1")
    _seed_records(tmp_path)
    calls = _install_fake_manage(
        monkeypatch, tmp_path, playlists={"shorts": "P_SHORTS"}
    )
    records = youtube_upload.load_upload_records(tmp_path)
    post_upload_hooks(
        records,
        tmp_path,
        tmp_path / "shorts_2026-12-20.mp4",
        {"slug": "tech"},
        "SHORTVID",
        "x",
    )
    saved = json.loads((tmp_path / "youtube_uploads.json").read_text(encoding="utf-8"))
    assert saved["shorts_2026-12-20.mp4"]["comment_id"] == "CMT1"
    assert "playlists" not in saved["shorts_2026-12-20.mp4"]
    assert calls["ensure_playlists"] == 0
    assert calls["add"] == []
    assert calls["comment"]


def test_shorts_comment_toggle_off_keeps_playlists(tmp_path, monkeypatch):
    _set_env(monkeypatch, playlists="1", shorts_comment="0")
    _seed_records(tmp_path)
    calls = _install_fake_manage(
        monkeypatch,
        tmp_path,
        playlists={"shorts": "P_SHORTS"},
        existing={"P_SHORTS": set()},
    )
    records = youtube_upload.load_upload_records(tmp_path)
    post_upload_hooks(
        records,
        tmp_path,
        tmp_path / "shorts_2026-12-20.mp4",
        {"slug": "tech"},
        "SHORTVID",
        "x",
    )
    saved = json.loads((tmp_path / "youtube_uploads.json").read_text(encoding="utf-8"))
    assert saved["shorts_2026-12-20.mp4"]["playlists"] == ["shorts"]
    assert "comment_id" not in saved["shorts_2026-12-20.mp4"]
    assert calls["add"] == [("P_SHORTS", "SHORTVID")]
    assert calls["comment"] == []


def test_both_toggles_off_returns_before_any_manage_call(tmp_path, monkeypatch):
    _set_env(monkeypatch, playlists="0", shorts_comment="0")
    _seed_records(tmp_path)
    calls = _install_fake_manage(monkeypatch, tmp_path)
    records = youtube_upload.load_upload_records(tmp_path)
    post_upload_hooks(
        records,
        tmp_path,
        tmp_path / "shorts_2026-12-20.mp4",
        {"slug": "tech"},
        "SHORTVID",
        "x",
    )
    assert calls["ensure_token"] == 0


def test_post_upload_hooks_skips_when_manage_token_missing(tmp_path, monkeypatch):
    _set_env(monkeypatch)
    _seed_records(tmp_path)
    calls = _install_fake_manage(
        monkeypatch, tmp_path, playlists={"shorts": "P_SHORTS"}
    )
    monkeypatch.setattr(ym, "MANAGE_TOKEN_PATH", tmp_path / "absent.json")
    records = youtube_upload.load_upload_records(tmp_path)
    post_upload_hooks(
        records,
        tmp_path,
        tmp_path / "shorts_2026-12-20.mp4",
        {"slug": "tech"},
        "SHORTVID",
        "x",
    )
    saved = json.loads((tmp_path / "youtube_uploads.json").read_text(encoding="utf-8"))
    assert calls["ensure_token"] == 0
    assert "playlists" not in saved["shorts_2026-12-20.mp4"]
    assert "comment_id" not in saved["shorts_2026-12-20.mp4"]


def test_post_upload_hooks_swallows_manage_token_system_exit(
    tmp_path, monkeypatch, caplog
):
    """管理權杖 fail() 的 SystemExit 不得傳出 hooks(會讓上傳腳本非零退出)。"""
    _set_env(monkeypatch)
    _seed_records(tmp_path)
    _install_fake_manage(monkeypatch, tmp_path, playlists={"shorts": "P_SHORTS"})

    def boom(logger, fatal=True):
        raise SystemExit(1)

    monkeypatch.setattr(ym, "ensure_manage_token", boom)
    records = youtube_upload.load_upload_records(tmp_path)
    with caplog.at_level(logging.WARNING):
        post_upload_hooks(
            records,
            tmp_path,
            tmp_path / "shorts_2026-12-20.mp4",
            {"slug": "tech"},
            "SHORTVID",
            "x",
        )
    saved = json.loads((tmp_path / "youtube_uploads.json").read_text(encoding="utf-8"))
    assert "playlists" not in saved["shorts_2026-12-20.mp4"]
    assert "hooks 失敗" in caplog.text


def test_ensure_manage_token_nonfatal_catches_system_exit(monkeypatch):
    def boom(*args, **kwargs):
        raise SystemExit(1)

    monkeypatch.setattr(ym, "ensure_token", boom)
    assert ym.ensure_manage_token(_logger(), fatal=False) is None
    with pytest.raises(SystemExit):
        ym.ensure_manage_token(_logger(), fatal=True)


# --- verify_channel / ensure_playlists 安全閘 -------------------------------


def _fake_channels_api(mine_items, handle_items):
    def fake(logger, method, path, token, **kwargs):
        params = kwargs.get("params", {})
        assert path == "channels"
        if params.get("mine") == "true":
            return {"items": mine_items}
        if "forHandle" in params:
            return {"items": handle_items}
        raise AssertionError(f"unexpected params {params}")

    return fake


def test_verify_channel_accepts_owned_matching_channel(monkeypatch):
    monkeypatch.setattr(
        ym,
        "_api",
        _fake_channels_api(
            [{"id": "UCX", "snippet": {"customUrl": "@techsnack-daily"}}], []
        ),
    )
    assert ym.verify_channel(_logger(), "TOK") is True


def test_verify_channel_rejects_wrong_handle(monkeypatch):
    monkeypatch.setattr(
        ym,
        "_api",
        _fake_channels_api(
            [{"id": "UCY", "snippet": {"customUrl": "@someone-else"}}], []
        ),
    )
    assert ym.verify_channel(_logger(), "TOK") is False


def test_verify_channel_brand_fallback_requires_env_flag(monkeypatch):
    """mine=true 回空(品牌帳號)時,未設 fallback 開關一律拒絕。"""
    monkeypatch.setattr(
        ym,
        "_api",
        _fake_channels_api(
            [], [{"id": "UCX", "snippet": {"customUrl": "@techsnack-daily"}}]
        ),
    )
    assert ym.verify_channel(_logger(), "TOK") is False
    monkeypatch.setenv("YOUTUBE_MANAGE_BRAND_FALLBACK", "1")
    assert ym.verify_channel(_logger(), "TOK") is True


def test_verify_channel_rejects_unknown_channel(monkeypatch):
    monkeypatch.setattr(ym, "_api", _fake_channels_api([], []))
    assert ym.verify_channel(_logger(), "TOK") is False


def test_ensure_playlists_refuses_brand_account_without_flag(monkeypatch):
    calls = []

    def fake_api(logger, method, path, token, **kwargs):
        params = kwargs.get("params", {})
        calls.append((method, path, params))
        if params.get("mine") == "true":
            return {"items": []}
        return {"items": [{"id": "UCX", "snippet": {"customUrl": "@techsnack-daily"}}]}

    monkeypatch.setattr(ym, "_api", fake_api)
    assert ym.ensure_playlists(_logger(), "TOK") == {}
    assert not any(path == "playlists" for _, path, _ in calls)


def test_ensure_playlists_brand_account_lists_by_channel_id(monkeypatch, tmp_path):
    monkeypatch.setenv("YOUTUBE_MANAGE_BRAND_FALLBACK", "1")
    monkeypatch.setattr(ym, "PLAYLISTS", {"tech": ("TechSnack Daily", "desc")})
    monkeypatch.setattr(ym, "PLAYLISTS_CACHE", tmp_path / "playlists.json")
    calls = []

    def fake_api(logger, method, path, token, **kwargs):
        params = kwargs.get("params", {})
        calls.append((method, path, params))
        if path == "channels":
            if params.get("mine") == "true":
                return {"items": []}
            return {
                "items": [
                    {"id": "UCX", "snippet": {"customUrl": "@techsnack-daily"}}
                ]
            }
        if path == "playlists" and method == "GET":
            assert params.get("channelId") == "UCX", params
            assert "mine" not in params, params
            return {"items": []}
        if path == "playlists" and method == "POST":
            return {"id": "PL_NEW", "snippet": {"channelId": "UCX"}}
        raise AssertionError((method, path))

    monkeypatch.setattr(ym, "_api", fake_api)
    assert ym.ensure_playlists(_logger(), "TOK") == {"tech": "PL_NEW"}
    assert json.loads(
        (tmp_path / "playlists.json").read_text(encoding="utf-8")
    ) == {"tech": "PL_NEW"}


def test_ensure_playlists_deletes_playlist_created_on_wrong_channel(
    monkeypatch, tmp_path
):
    """品牌帳號 fallback 時,建立結果的 channelId 不符就刪掉剛建的清單。"""
    monkeypatch.setenv("YOUTUBE_MANAGE_BRAND_FALLBACK", "1")
    monkeypatch.setattr(ym, "PLAYLISTS", {"tech": ("TechSnack Daily", "desc")})
    monkeypatch.setattr(ym, "PLAYLISTS_CACHE", tmp_path / "playlists.json")
    deleted = []

    def fake_api(logger, method, path, token, **kwargs):
        params = kwargs.get("params", {})
        if path == "channels":
            if params.get("mine") == "true":
                return {"items": []}
            return {
                "items": [
                    {"id": "UCX", "snippet": {"customUrl": "@techsnack-daily"}}
                ]
            }
        if path == "playlists" and method == "GET":
            return {"items": []}
        if path == "playlists" and method == "POST":
            return {"id": "PL_BAD", "snippet": {"channelId": "UC_OTHER"}}
        if path == "playlists" and method == "DELETE":
            deleted.append(params.get("id"))
            return {}
        raise AssertionError((method, path))

    monkeypatch.setattr(ym, "_api", fake_api)
    assert ym.ensure_playlists(_logger(), "TOK") == {}
    assert deleted == ["PL_BAD"]
    assert not (tmp_path / "playlists.json").exists()


def test_api_returns_none_on_non_json_and_connection_error(monkeypatch):
    class BadJson:
        status_code = 200
        text = "not json"

        def json(self):
            raise ValueError("bad json")

    monkeypatch.setattr(ym.httpx, "request", lambda *a, **k: BadJson())
    assert ym._api(_logger(), "GET", "channels", "TOK") is None

    def boom(*args, **kwargs):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(ym.httpx, "request", boom)
    assert ym._api(_logger(), "GET", "channels", "TOK") is None

def test_authorize_manage_token_saves_token_to_manage_path(monkeypatch, tmp_path):
    monkeypatch.setattr(ym, "MANAGE_TOKEN_PATH", tmp_path / "manage.json")
    monkeypatch.setattr(
        ym, "DESKTOP_CLIENT_SECRET_PATH", tmp_path / "desktop.json"
    )
    calls = {}

    def fake_load(logger, path):
        calls["secret_path"] = path
        return {"client_id": "ci", "client_secret": "cs"}

    def fake_loopback(logger, client, scope):
        calls["client"] = client
        calls["scope"] = scope
        return {
            "access_token": "AT",
            "refresh_token": "RT",
            "expires_at": 1234567890,
        }

    monkeypatch.setattr(ym, "load_client_secret", fake_load)
    monkeypatch.setattr(ym, "loopback_auth", fake_loopback)
    assert ym.authorize_manage_token(_logger()) == "AT"
    assert calls["secret_path"] == tmp_path / "desktop.json"
    assert calls["scope"] == ym.MANAGE_SCOPE
    saved = json.loads((tmp_path / "manage.json").read_text(encoding="utf-8"))
    assert saved["refresh_token"] == "RT"
    assert (tmp_path / "manage.json").stat().st_mode & 0o777 == 0o600
