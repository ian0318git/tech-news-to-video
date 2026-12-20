# 🎬 Tech News to Video

> **A self-running AI newsroom: news → AI editorial desk → NotebookLM → YouTube.**
> Three videos a day, on a headless server, with zero human intervention.

Built on [**notebooklm-py**](https://github.com/teng-lin/notebooklm-py) — the unofficial Google NotebookLM Python API by [Teng Lin](https://github.com/teng-lin).

![Python](https://img.shields.io/badge/Python-3.12-blue)
![Status](https://img.shields.io/badge/status-live%20%E2%80%94%203%20videos%2Fday-green)
![Tests](https://img.shields.io/badge/tests-447%20passing-green)
![AI](https://img.shields.io/badge/AI-Gemini%203.5%20Flash-8E75B2)

**[English](#english) | [繁體中文](#zh-tw)**

---

## English <a id="english"></a>

### What it is

Tech News to Video is a production pipeline that runs every morning at **08:00 Australia/Sydney** on a headless Ubuntu VM. It watches a curated set of **13 publisher RSS feeds plus Google News**, organised as two editorial tracks — **Embedded Linux** and **Consumer & AI Tech** — picks the most important story of the day with Gemini, gathers primary sources, generates a NotebookLM video (long-form explainer + a 60-second vertical Short), adds a branded intro/outro, and publishes to YouTube.

As of **November 2026**: **270+ videos published**, **447 automated tests**, **0 manual steps per day** in normal operation.

Live channel: [TechSnack Daily](https://www.youtube.com/@techsnack-daily)

### Why I built this

As an embedded software engineer, I wanted a system that keeps me current with the news that actually affects my field — embedded Linux, silicon, AI hardware — and turns it into something shareable instead of another link in a chat. Building it also forced me to solve the less glamorous parts of AI systems: noisy inputs, quota limits, flaky models, and state that must never lie.

### By the numbers

| Metric | Value |
|---|---|
| Daily output | **3 videos** — 2 long-form + 1 Short |
| Published since Aug 2026 | **270+ videos** |
| News sources | **13 publisher RSS feeds + Google News** |
| Topic memory | **90 days** of deduplicated stories |
| Automated tests | **447** (pytest, no network required) |
| Manual steps per day | **0** in normal operation |

### How a run works

```mermaid
flowchart LR
    subgraph S["1 · Source"]
        P["13 publisher feeds<br/>Phoronix · LWN · BBC · Ars · Wired · …"]
        G["Google News RSS<br/>(one source among many)"]
    end

    P --> M["2 · Merge<br/>round-robin sampling<br/>URL + title dedup<br/>≤ 20 items"]
    G --> M
    M --> D["3 · Dedup gate<br/>90-day topic memory<br/>runs before the LLM"]
    D --> R["4 · Gemini 3.5 Flash<br/>editorial ranking<br/>+ 9 headline candidates"]
    R --> C["5 · Source collector<br/>docs · GitHub · vendor<br/>reachability check"]
    C --> N["6 · NotebookLM<br/>long-form explainer<br/>+ 60s vertical Short"]
    N --> B["7 · Post-production<br/>end-card trim<br/>brand intro/outro"]
    B --> Y["8 · YouTube API<br/>resumable upload<br/>duplicate-safe"]
```

1. **Source** — each track has its own curated feeds. A dead feed only produces a warning and is skipped; the track fails only if every source fails.
2. **Merge** — sources are sampled **round-robin**, so no single publisher can fill the whole pool. Duplicates are removed by canonical URL and normalized title.
3. **Dedup gate** — stories already used in the last **90 days** are removed *before* the LLM call. This protects both topic quality and the daily quota.
4. **Rank & write** — one structured Gemini call returns a full ranking, a rationale, and **three headline variants for each of the top 3 stories**.
5. **Collect** — Gemini proposes 3–5 authoritative primary sources; every URL is checked for reachability. Google News redirects are resolved to the real article with Playwright.
6. **Generate** — NotebookLM produces a long-form Explainer video and a 60-second vertical Short, using a per-track visual style prompt and simple A2-level English narration.
7. **Post-produce** — the pipeline detects and trims NotebookLM's end card (audio silence + freeze detection), then concatenates the branded intro and outro while preserving audio.
8. **Publish** — resumable upload via YouTube Data API v3, with a date gate, duplicate protection, and a `program: <slug>` marker in the description so videos stay attributable. Best-effort post-upload hooks then file the video into the right topic playlists and leave a cross-link on Shorts pointing to the same day's full briefing.

### The AI layer

This is the part that turns a collection of API calls into a system.

#### 1. Multi-source retrieval, not a single RSS query

A single Google News query is relevance-sorted: the top 20 results can stay the same for weeks, and a quiet topic slowly starves. The pipeline now treats publisher RSS as the primary source and Google News as breadth. Each feed is fetched and parsed independently (RSS 2.0 and Atom), and a failure is isolated to that feed.

**Result:** the candidate pool is time-sorted, diverse, and no longer depends on one query's ranking.

#### 2. Dedup before the LLM, not after

The expensive mistake is sending 20 stale stories to Gemini and *then* discovering they are all in the 90-day blocklist. The pipeline keeps a per-track topic history keyed by **canonical URL first, normalized title second**, and filters the pool before any API request.

- Same-day re-runs do **not** block the day's topic — a catch-up must not flip the story.
- If **every** candidate is blocked, the pipeline fails loudly. It never silently reuses the #1 story and republishes an old video.
- The history is also rebuildable from YouTube itself (`backfill_history.py`), so a machine migration or a state loss does not silently reopen old topics.

**Result:** the LLM only sees genuinely new candidates, and duplicates become a visible failure instead of a silent one.

#### 3. An editorial policy the model has to follow

Ranking is not a generic "summarize the news" prompt. The prompt encodes an explicit editorial order:

1. Major technology companies
2. Business and competitive conflict — lawsuits, antitrust, licensing, strategy
3. Breakthrough hardware or AI products

Medical and pure-academic stories are **de-prioritized but never dropped**. Dropping them would shorten the ranking and shift downstream indices; the prompt therefore requires every item to be ranked, including the ones at the bottom.

**Result:** the model behaves like a news editor with a brief, not like a generic summarizer.

#### 4. A headline engine with measurable constraints

The YouTube title is generated in the **same Gemini call** as the ranking — zero extra quota. For each of the top 3 stories the model writes three title variants (long-form title, shorter backup, and Shorts title), plus 8–12 English YouTube tags and exactly 3 hashtags.

The prompt encodes eight CTR rules: lead with the **search keyword** — a product, company or technology name that is central to the story, never one merely mentioned in passing — followed by the result, conflict or number; withhold the reason for the click; declarative sentences only; use contrast; no channel prefix; real numbers only, placed right after the keyword; no unverifiable hype; no first person.

Length limits are explicit: **55 characters** for long-form (with the keyword and number inside the first 40, where phone displays cut off), **35** for the backup, **40** for Shorts. The prompt makes the model count characters, includes rewrite examples, and ends with a self-check. The examples deliberately teach *what to cut* — verbs, adjectives and backstory — not the keyword itself.

Tags and hashtags travel in `top1.json` and are normalized on the upload side: strings only, whitespace collapsed, case-insensitive dedupe, at most 15 tags and 500 characters in total, and at most 3 well-formed single-token hashtags. Missing or invalid values fall back to per-channel `DEFAULT_TAGS`. The description tail carries a subscribe line, the hashtag line, an attribution line, and the `program: <slug>` marker last; truncation only ever cuts the variable head.

In code, a single function (`build_title`) is the only place that handles generated content titles: sanitize, validate, fall back, and truncate. If the primary headline would exceed the platform limit, the shorter variant for the **same story** is used; if no generated headline is usable, the pipeline falls back to the original news title and logs a warning.

**Result:** titles are short, specific, measurable — and never silently empty or 95 characters of cut-off text.

#### 5. A quota-aware LLM client

The free Gemini tier is **20 requests per day per project × model**, and every HTTP attempt counts — including retries. That makes retry policy a production concern, not a detail.

- **Daily quota 429** — detected from `quotaId` containing `PerDay`; fail immediately instead of retrying into the same wall.
- **Per-minute 429** — retry twice with 5s/10s backoff.
- **5xx** — one retry only. If it still fails, switch to `gemini-3.1-flash-lite`, which has its own daily quota.
- **Read timeout** — 180s (raised from 90s on 2026-12-20: normal responses already take 54–85s, and 90s timeouts burned a full day's quota); no in-round retry, left to the 15-minute catch-up.
- **Fallback** — one attempt, no 5xx retry, and never for daily-quota, 4xx or connection errors.
- **No floating aliases** — the model is pinned (`gemini-3.5-flash`), so the JSON contract cannot drift underneath the pipeline.

**Result:** a transient Google outage no longer burns the whole day's quota, and the 15-minute catch-up can still recover later.

#### 6. Structured outputs at every LLM boundary

Every LLM step returns JSON with a fixed shape: ranking entries, titles, sources. The response is parsed and schema-checked; malformed indices, missing fields and wrong types are counted, warned about, and handled — not allowed to become an `IndexError` three steps later.

**Result:** the model is a component with a contract, not a text box.

#### 7. Evaluation beyond green tests

The test suite pins the contracts: dedup windows, title fallbacks, quota detection, retry budgets, upload metadata, program markers, idempotent catch-up. But tests cannot tell whether a headline is *good*.

The project therefore validates prompt changes with **real candidate data**: measured character-limit compliance, plus human review of the actual output. A headline can be 100% within the limit and still be useless ("A Big Change Is Coming!"). That distinction is part of the engineering process, not an afterthought.

### Reliability & operations

| Concern | How it is handled |
|---|---|
| **Idempotency** | Each stage checks its own artifact: today's `top1.json`, `sources.json` for the same topic, the video file, the upload record. Re-running is safe at any point. |
| **Catch-up** | Main run at 08:00, then every 15 minutes until 14:59. A short outage or a sleeping VM heals itself. Completed stages cost zero API calls on re-run. |
| **Fail-fast** | A failing track does not block the other track. Every step has its own log with a typed diagnosis. |
| **Day boundary** | "Today" is the Sydney date everywhere — filenames, dedup, freshness, upload metadata. |
| **Stale-title guard** | If `top1.json` and the video filename disagree on the date, the uploader uses a neutral filename title instead of attaching story A's headline to story B's video. |
| **Notebook hygiene** | NotebookLM notebooks are deleted after a successful download; the daily sweep only removes old notebooks whose day completed successfully. |
| **Secrets** | `.env` (0600) and all tokens are gitignored. Upload, read-only, and playlist/comment (`youtube.force-ssl`) YouTube tokens are separate, all least-privilege; a broken manage token never blocks uploads. |

### Problems solved along the way

1. **Timezone/day-boundary bug** — UTC-based filenames landed on "yesterday"; the idempotency check then skipped the day's videos. Fixed by defining "today" once, in Sydney time.
2. **Google News redirects are JavaScript-only** — NotebookLM cannot fetch them. Solved with a headless Playwright resolver and a graceful fallback.
3. **OAuth device flow rejects "Desktop app" clients** — Google requires a *TVs and Limited Input devices* client. One console setting, hours of debugging.
4. **Resumable upload + chunked encoding** — a streaming generator sends `Transfer-Encoding: chunked` without `Content-Length`. Fixed by sending bytes with an explicit length.
5. **A relevance-sorted feed starved a whole track** — the same 20 old stories came back every day, and 90-day dedup correctly blocked all of them. Fixed with publisher feeds and a `when:14d` freshness operator.
6. **Retries burned the daily LLM quota** — each HTTP attempt counts. Fixed with pre-LLM dedup, per-attempt quota accounting, and idempotent catch-up gates.
7. **A 503 morning took down all three videos** — fixed with a fallback model that has a separate daily quota, without spending the backup quota on retries.
8. **Silent duplicates looked like success** — the old code fell back to the #1 story when everything was deduplicated. Now it fails explicitly; a missing video is better than a republished one.
9. **Removing the channel prefix broke program attribution** — the upload description now carries `program: <slug>`, written and parsed by the same shared functions.

### Tech stack

| Component | Tool |
|---|---|
| News ingestion | RSS 2.0 / Atom, 13 publisher feeds + Google News (`httpx`) |
| Ranking, titles, sources | [Gemini API](https://ai.google.dev/) — `gemini-3.5-flash`, fallback `gemini-3.1-flash-lite` |
| NotebookLM automation | **[notebooklm-py](https://github.com/teng-lin/notebooklm-py)** by Teng Lin (MIT) |
| Video post-production | `ffmpeg` — end-card detection, intro/outro concat |
| Upload | YouTube Data API v3 (resumable) |
| Headless browser | Playwright |
| Scheduling | cron (`Australia/Sydney`) + 15-minute catch-up |
| Quality gates | pytest (447 tests) · ruff |

**Special thanks to [Teng Lin](https://github.com/teng-lin)** — built on [notebooklm-py](https://github.com/teng-lin/notebooklm-py) (MIT), an unofficial Python client for Google NotebookLM. Note: NotebookLM was rebranded to **Gemini Notebook** in July 2026; the library works unchanged.

### What is original work

Everything above the vendored library is original. The library itself is used as-is.

| # | Feature | Files |
|---|---|---|
| 1 | Multi-source news ingestion — publisher RSS + Google News, fault-isolated, round-robin sampling | `fetch_news.py` |
| 2 | AI editorial ranking — 90-day dedup, editorial priorities, structured JSON | `rank_news.py` |
| 3 | CTR headline engine — 9 candidates per run, strict length rules, tested fallbacks | `pipeline/scripts/rank_news.py` · `pipeline/scripts/_config.py` |
| 4 | Source collector — primary sources, reachability checks, redirect resolution | `collect_sources.py` |
| 5 | End-to-end video — notebook → sources → Video Overview → MP4 | `run_video_pipeline.py` |
| 6 | Daily Shorts — 60-second vertical video | `run_shorts_pipeline.py` |
| 7 | Post-production — end-card trim, branded intro/outro, audio preserved | `brand_video.py` |
| 8 | YouTube upload — device-flow auth, resumable upload, dedup, date gate, program marker | `youtube_upload.py` |
| 9 | Quota-aware LLM client — daily-quota detection, retry budget, model fallback | `pipeline/scripts/_gemini.py` |
| 10 | Idempotent scheduling — catch-up, per-track fail-fast, all-success marker | `run_daily_cron.sh` · `run_daily.py` |
| 11 | Analytics & recovery — channel stats, history backfill from YouTube | `channel_stats.py` · `backfill_history.py` |
| 12 | Playlists & Shorts funnel — auto-classify uploads into 6 topic playlists, cross-link Shorts to the full briefing | `pipeline/scripts/_playlists.py` · `pipeline/scripts/_youtube_manage.py` · `pipeline/scripts/youtube_upload.py` |
| 13 | 447 tests and bilingual documentation | `tests/` · `docs/` |

### Repository layout

```
├── src/            # notebooklm-py (vendored dependency, by Teng Lin)
└── pipeline/       # this project's pipeline (self-contained)
    ├── scripts/    # deep modules (_config / _gemini / _cli) + step scripts + cron
    ├── config/     # channels.json (tracks, feeds, visual styles)
    ├── tests/      # 447 unit tests (pytest, contract-tested)
    └── docs/       # auth guide · design decisions
```

### Quick start

```bash
git clone https://github.com/ian0318git/tech-news-to-video.git
cd tech-news-to-video
python3 -m venv .venv && .venv/bin/pip install ".[headless,browser]"
cp pipeline/.env.example pipeline/.env   # fill in GEMINI_API_KEY (load_env reads pipeline/.env)

# news → top story → sources
.venv/bin/python pipeline/scripts/run_daily.py --channel tech

# notebook → video → MP4 (idempotent, safe to re-run)
.venv/bin/python pipeline/scripts/run_video_pipeline.py --channel tech

# post-produce and upload (default private; UPLOAD_PRIVACY=public to auto-publish)
.venv/bin/python pipeline/scripts/brand_video.py --file output/tech/video_$(TZ=Australia/Sydney date +%F).mp4
.venv/bin/python pipeline/scripts/youtube_upload.py --channel tech

# tests
.venv/bin/python -m pytest pipeline/tests
```

> Operations docs: [master-token auth](pipeline/docs/master-token-auth.md) · [design decisions](pipeline/docs/design-decisions.md)

### Future work

- Daily result notification (email / Telegram)
- More editorial tracks — the quota-aware client keeps LLM usage inside the free tier
- Optional paid-tier mode for more tracks and shorter catch-up intervals

### Contact

📧 Portfolio & LinkedIn: [linkedin.com/in/ian-chang-56136479](https://www.linkedin.com/in/ian-chang-56136479) — happy to discuss the design.

### License

- [notebooklm-py](https://github.com/teng-lin/notebooklm-py): **MIT** © 2026 Teng Lin
- Pipeline (`pipeline/`): © 2026 Ian (ian0318git)

---

## 繁體中文 <a id="zh-tw"></a>

### 專案簡介

Tech News to Video 是一條**每天 08:00（澳洲雪梨時間）自動運行**的產片流水線，跑在一台只有命令列、沒有桌面也沒有瀏覽器的 Ubuntu VM 上。它監看一組精選的 **13 個 publisher RSS 與 Google News**，分成兩條編輯線——**嵌入式 Linux** 與 **消費科技／AI**——用 Gemini 選出當天最重要的一則新聞，收集主要來源，透過 NotebookLM 生成影片（長片 Explainer + 60 秒直式 Shorts），加上品牌片頭／片尾後自動上傳 YouTube。

截至 **2026 年 11 月**：已發佈 **270+ 支影片**、**447 個自動化測試**、正常運作下每天 **0 個人為步驟**。

實際頻道：[TechSnack Daily](https://www.youtube.com/@techsnack-daily)

### 為什麼做這個專案

身為嵌入式軟體工程師，我想要一個系統，能持續追蹤真正影響這個領域的新聞——嵌入式 Linux、晶片、AI 硬體——並把它變成可分享的內容，而不是聊天室裡又一條連結。建置過程也逼我處理 AI 系統裡不那麼光鮮的部分：嘈雜的輸入、配額限制、不穩定的模型，以及「狀態絕不能說謊」的設計。

### 量化成果

| 指標 | 數值 |
|---|---|
| 每日產出 | **3 支影片**——2 支長片 + 1 支 Shorts |
| 2026 年 8 月起累計 | **270+ 支影片** |
| 新聞來源 | **13 個 publisher RSS + Google News** |
| 選題記憶 | **90 天**去重窗口 |
| 自動化測試 | **447 個**（pytest，不需連網） |
| 每日人為步驟 | **0**（正常運作下） |

### 一次執行如何運作

```mermaid
flowchart LR
    subgraph S["1 · 取材"]
        P["13 個 publisher feed<br/>Phoronix · LWN · BBC · Ars · Wired · …"]
        G["Google News RSS<br/>（只是其中一個來源）"]
    end

    P --> M["2 · 合併<br/>各來源輪流取樣<br/>URL + 標題去重<br/>≤ 20 則"]
    G --> M
    M --> D["3 · 去重閘門<br/>90 天主題記憶<br/>在呼叫 LLM 之前"]
    D --> R["4 · Gemini 3.5 Flash<br/>編輯排名<br/>+ 9 條標題候選"]
    R --> C["5 · 來源收集<br/>官方文件 · GitHub · vendor<br/>可達性驗證"]
    C --> N["6 · NotebookLM<br/>長片 Explainer<br/>+ 60 秒直式 Shorts"]
    N --> B["7 · 後製<br/>裁掉結束卡<br/>拼接品牌片頭／片尾"]
    B --> Y["8 · YouTube API<br/>resumable 上傳<br/>防重複"]
```

1. **取材**——每條編輯線有自己的來源清單。單一 feed 故障只會留下警告並跳過；只有全部來源都失敗時，該條線才會失敗。
2. **合併**——各來源**輪流取樣**，避免排前面的媒體吃滿 20 個名額；再依正規化 URL 與標題去重。
3. **去重閘門**——90 天內已用過的故事，在**呼叫 LLM 之前**就移除，同時保護選題品質與每日配額。
4. **排名與標題**——一次 Gemini 結構化呼叫回傳完整排名、理由，以及**前三名各三條標題候選**。
5. **來源收集**——Gemini 建議 3–5 個權威主要來源，逐一驗證可達性；Google News 轉址用 Playwright 解析成真實文章網址。
6. **生成**——NotebookLM 產出長片 Explainer 與 60 秒直式 Shorts，使用每條編輯線專屬的視覺風格 prompt 與 A2 基礎英文旁白。
7. **後製**——以音訊靜音 + 畫面凍結偵測裁掉 NotebookLM 結束卡，再拼接品牌片頭／片尾並保留音訊。
8. **上傳**——YouTube Data API v3 resumable 上傳，具備日期閘門、防重複，並在說明寫入 `program: <slug>` 標記以保留節目歸屬。上傳後以 best-effort hooks 把影片歸進正確的主題播放清單，並在 Shorts 留下指向同日完整影片的交叉連結。

### AI 工程層

這一段是「一串 API 呼叫」與「一套系統」的差別。

#### 1. 多來源取材，而不是單一 RSS 查詢

單一 Google News 查詢是**相關性排序**：前 20 則可能連續數週不變，冷門主題會慢慢餓死。現在以 publisher RSS 為主要來源、Google News 補廣度；每個 feed 獨立抓取與解析（RSS 2.0／Atom），單站故障只影響自己。

**結果**：候選池具備時間排序與來源多樣性，不再被單一查詢的排名綁死。

#### 2. 去重放在 LLM 之前，而不是之後

最昂貴的錯誤，是把 20 則過期新聞送進 Gemini 之後，才發現它們全在 90 天封鎖名單裡。Pipeline 會為每條編輯線維護主題歷史，以**正規化 URL 為主鍵、標題為次鍵**，並在**任何 API 請求之前**過濾。

- 同一天重跑不會封鎖當天主題——補跑不該把早上選好的故事換掉。
- 若**所有**候選都被封鎖，pipeline 會明確失敗，絕不默默退回第一名、重製一支舊影片。
- 主題歷史可從 YouTube 實際產出反推重建（`backfill_history.py`），機器遷移或狀態遺失不會悄悄重新開放舊主題。

**結果**：LLM 只看到真正的新候選；重複從「靜默錯誤」變成「看得見的失敗」。

#### 3. 模型必須遵守的編輯政策

排名不是「幫我總結新聞」的通用 prompt，而是明確的編輯順序：

1. 主要科技公司
2. 商業與競爭衝突——訴訟、反壟斷、授權、策略對撞
3. 突破性硬體或 AI 產品

醫療與純學術新聞會被**降權、但不會被剔除**。若模型直接省略，排名長度會浮動、下游 index 會位移；因此 prompt 要求**每一則都必須排名**，包含被降權的項目。

**結果**：模型表現得像一位有編輯方針的主編，而不是通用摘要器。

#### 4. 有可量測約束的標題引擎

YouTube 標題與排名在**同一次 Gemini 呼叫**產生，零額外配額。前三名各寫三條標題變體（長片主標題、較短的長片備援、Shorts 標題），以及 8–12 個英文 YouTube tags 與恰好 3 個 hashtags。

Prompt 寫入八條 CTR 規則：**搜尋關鍵字先行**——產品／公司／技術名必須是新聞核心主體，不能是順便提到的名字——後面接結果／衝突／數字、把原因留給影片、直述句、反差、不加頻道前綴、數字必須真實且緊接關鍵字、禁無法查證的誇大、禁第一人稱。

長度限制明確：長片 **55 字元**（關鍵字與數字在前 40 字內，手機顯示的截斷位置）、備援 **35 字元**、Shorts **40 字元**。Prompt 要求模型自己數字數、提供改寫範例、結尾再複查。範例刻意教「該砍什麼」——動詞、形容詞、鋪陳——而不是砍掉搜尋關鍵字本身。

tags 與 hashtags 由 `top1.json` 帶到上傳端清洗：只收字串、收斂空白、不分大小寫去重、tags 最多 15 個且合計 ≤500 字元、hashtags 最多 3 個且必須是單一 `#` token；缺省或無效值退回頻道 `DEFAULT_TAGS`。說明尾段依序帶訂閱引導、hashtag 行、出處與最後一行的 `program: <slug>` 標記；截斷只砍可變前段。

程式端只有一個函式（`build_title`）負責產生內容標題的淨化、驗證、備援與截斷。主標題會超過平台上限時，改用**同一篇故事**的較短版本；沒有可用標題時退回原始新聞標題並留下警告。

**結果**：標題短、具體、可量測，而且不會默默變成空白或 95 字元的腰斬文字。

#### 5. 把配額當成一等公民的 LLM client

Gemini 免費層是**每專案 × 每模型、每天 20 次請求**，而且**每一次 HTTP 嘗試都算**——包含重試。這讓重試策略成為生產環境問題，而不是實作細節。

- **每日配額 429**——從 `quotaId` 的 `PerDay` 判定，立刻失敗，不對同一道牆重試。
- **每分鐘 429**——重試兩次，backoff 5s／10s。
- **5xx**——只重試一次；仍失敗就切換到 `gemini-3.1-flash-lite`，它有自己的每日配額。
- **讀取 timeout**——180 秒（2026-12-20 由 90 秒放寬：正常回應已需 54–85 秒，90 秒逾時會把當日配額燒光）；同輪不重試，交給 15 分鐘後的補跑。
- **備援**——只打一次、不再重試 5xx；每日配額、4xx、連線錯誤不切換。
- **不用浮動別名**——模型固定為 `gemini-3.5-flash`，避免 JSON 契約在背後漂移。

**結果**：Google 短暫故障不再燒掉整天的額度，15 分鐘後的補跑仍有機會救回。

#### 6. 每個 LLM 邊界都是結構化輸出

每個 LLM 步驟都回傳固定形狀的 JSON：排名、標題、來源。回應會被解析與 schema 檢查；畸形 index、缺欄位、型別錯誤都會被計數、警告、處理，而不是三步之後變成 `IndexError`。

**結果**：模型是有契約的元件，不是一個文字框。

#### 7. 測試綠燈之外的驗證

測試套件釘住的是契約：去重窗口、標題備援、配額判定、重試預算、上傳 metadata、節目標記、補跑冪等。但測試無法判斷一條標題**好不好**。

因此 prompt 的改動會用**真實候選資料**驗證：程式量測長度合規率，人眼檢查實際產出。一條標題可以 100% 符合長度限制，卻完全沒有資訊量（「A Big Change Is Coming!」）。這個區分是工程流程的一部分，不是事後補救。

### 可靠性與營運

| 關注點 | 做法 |
|---|---|
| **冪等** | 每一步檢查自己的產物：今天的 `top1.json`、同主題的 `sources.json`、影片檔、上傳記錄。任何時點重跑都安全。 |
| **補跑** | 08:00 主 run，之後每 15 分鐘到 14:59。短暫故障或 VM 休眠可自癒；已完成的步驟重跑零成本。 |
| **Fail-fast** | 一條編輯線失敗不影響另一條；每一步有獨立 log 與明確診斷。 |
| **日期邊界** | 「今天」在檔名、去重、新鮮度、上傳 metadata 全部統一為雪梨日期。 |
| **標題錯位防護** | `top1.json` 與影片檔名日期不一致時，上傳改用中性的檔名標題，不把 A 故事的標題掛到 B 影片上。 |
| **Notebook 衛生** | 影片下載成功後自動刪除 NotebookLM 專案；每日掃描只清「當天全成功」的舊專案。 |
| **機密** | `.env`（0600）與所有 token 都 gitignore；上傳、唯讀、播放清單／留言（`youtube.force-ssl`）三份 YouTube token 分離，皆為最小權限；管理權杖壞掉不會阻擋上傳。 |

### 踩過的坑與解法

1. **時區／日期邊界 bug**——用 UTC 日期命名會落在「昨天」，被冪等誤判跳過。修法：全系統統一以雪梨日期定義「今天」。
2. **Google News 轉址只有 JS 才能解析**——NotebookLM 抓不到。改用 Playwright 無頭瀏覽器解析，失敗則優雅降級。
3. **OAuth device flow 拒絕「桌面應用程式」client**——必須建為 *TVs and Limited Input devices*。Console 一個設定，debug 好幾小時。
4. **Resumable 上傳 + chunked 編碼**——generator 串流會送 `Transfer-Encoding: chunked` 且無 `Content-Length`。改成直接送 bytes 並明確帶長度。
5. **相關性排序的 feed 餓死整條編輯線**——每天都是同一批舊文，90 天去重正確地全部封鎖。改用 publisher feeds + `when:14d` 新鮮度條件。
6. **重試燒光每日 LLM 配額**——每一次 HTTP 嘗試都算。改用 LLM 前去重、逐次配額計算、冪等補跑閘門。
7. **一次 503 早上就讓三支影片全滅**——加入有獨立每日配額的備援模型，且備援不重試 5xx。
8. **靜默重複看起來像成功**——舊版在全部被去重時退回第一名。現在明確失敗；少一支影片，好過重製一支舊片。
9. **移除頻道前綴弄瞎了節目歸屬**——上傳說明改帶 `program: <slug>`，產生端與解析端共用同一組函式。

### 技術棧

| 元件 | 工具 |
|---|---|
| 新聞取材 | RSS 2.0／Atom，13 個 publisher feed + Google News（`httpx`） |
| 排名、標題、來源 | [Gemini API](https://ai.google.dev/)——`gemini-3.5-flash`，備援 `gemini-3.1-flash-lite` |
| NotebookLM 自動化 | **[notebooklm-py](https://github.com/teng-lin/notebooklm-py)** by Teng Lin（MIT） |
| 影片後製 | `ffmpeg`——結束卡偵測、片頭／片尾拼接 |
| 上傳 | YouTube Data API v3（resumable） |
| 無頭瀏覽器 | Playwright |
| 排程 | cron（`Australia/Sydney`）+ 15 分鐘補跑 |
| 品質門檻 | pytest（447 tests）· ruff |

**特別感謝 [Teng Lin](https://github.com/teng-lin)**——本專案建立在 [notebooklm-py](https://github.com/teng-lin/notebooklm-py)（MIT 授權）之上。附註：NotebookLM 已於 2026 年 7 月更名為 **Gemini Notebook**，函式庫照常運作。

### 原創功能

架構圖中所有在函式庫**之上**的東西都是原創的；函式庫本身一行未改。

| # | 功能 | 對應檔案 |
|---|---|---|
| 1 | 多來源新聞取材——publisher RSS + Google News、故障隔離、輪流取樣 | `fetch_news.py` |
| 2 | AI 編輯排名——90 天去重、編輯優先序、結構化 JSON | `rank_news.py` |
| 3 | CTR 標題引擎——每次 9 條候選、嚴格長度規則、可測試的備援 | `pipeline/scripts/rank_news.py` · `pipeline/scripts/_config.py` |
| 4 | 來源收集——主要來源、可達性驗證、轉址解析 | `collect_sources.py` |
| 5 | 端到端影片——notebook → 來源 → Video Overview → MP4 | `run_video_pipeline.py` |
| 6 | 每日 Shorts——60 秒直式影片 | `run_shorts_pipeline.py` |
| 7 | 後製——結束卡裁切、品牌片頭／片尾、保留音訊 | `brand_video.py` |
| 8 | YouTube 上傳——device flow、resumable、防重複、日期閘門、節目標記 | `youtube_upload.py` |
| 9 | 配額感知 LLM client——每日配額判定、重試預算、模型備援 | `pipeline/scripts/_gemini.py` |
| 10 | 冪等排程——補跑、逐編輯線 fail-fast、全成功 marker | `run_daily_cron.sh` · `run_daily.py` |
| 11 | 數據與復原——頻道數據快照、從 YouTube 反推歷史 | `channel_stats.py` · `backfill_history.py` |
| 12 | 播放清單與 Shorts 導流——自動把上傳影片分類到 6 個主題清單、Shorts 交叉連結到完整影片 | `pipeline/scripts/_playlists.py` · `pipeline/scripts/_youtube_manage.py` · `pipeline/scripts/youtube_upload.py` |
| 13 | 447 個測試與雙語文件 | `tests/` · `docs/` |

### Repository 佈局

```
├── src/            # notebooklm-py（原作者的 vendored 依賴）
└── pipeline/       # 本專案的 pipeline（自包含）
    ├── scripts/    # deep 模組（_config / _gemini / _cli）+ 步驟腳本 + cron
    ├── config/     # channels.json（編輯線、來源、視覺風格）
    ├── tests/      # 447 個單元測試（pytest，契約測試）
    └── docs/       # 認證指南 · 設計決策
```

### 快速開始

```bash
git clone https://github.com/ian0318git/tech-news-to-video.git
cd tech-news-to-video
python3 -m venv .venv && .venv/bin/pip install ".[headless,browser]"
cp pipeline/.env.example pipeline/.env   # 填入 GEMINI_API_KEY（load_env 讀 pipeline/.env）

# 新聞 → TOP 1 → 來源
.venv/bin/python pipeline/scripts/run_daily.py --channel tech

# notebook → 影片 → MP4（冪等，可安全重跑）
.venv/bin/python pipeline/scripts/run_video_pipeline.py --channel tech

# 後製與上傳（預設 private；UPLOAD_PRIVACY=public 自動公開）
.venv/bin/python pipeline/scripts/brand_video.py --file output/tech/video_$(TZ=Australia/Sydney date +%F).mp4
.venv/bin/python pipeline/scripts/youtube_upload.py --channel tech

# 測試
.venv/bin/python -m pytest pipeline/tests
```

> 營運文件：[master-token 認證](pipeline/docs/master-token-auth.md) · [設計決策](pipeline/docs/design-decisions.md)

### 未來規劃

- 每日結果通知（email／Telegram）
- 更多編輯線——配額感知 client 讓 LLM 用量維持在免費層內
- 選用付費層模式，支援更多編輯線與更短的補跑間隔

### 聯絡

📧 作品集與 LinkedIn：[linkedin.com/in/ian-chang-56136479](https://www.linkedin.com/in/ian-chang-56136479)——歡迎討論設計細節。

### 授權

- [notebooklm-py](https://github.com/teng-lin/notebooklm-py)：**MIT** © 2026 Teng Lin
- Pipeline（`pipeline/`）：© 2026 Ian（ian0318git）
