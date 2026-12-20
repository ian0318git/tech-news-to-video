# Design Decisions — Tech News to Video

> 中文為主;這份文件記錄 pipeline 的設計決策、里程碑與已知修正。
> (Design decisions, milestones, and known fixes for the pipeline. See the README for a bilingual overview.)

## 背景(任務錨點)

POC(notebooklm-py 影片流程)驗證通過後,實作正式系統:
① Google News RSS 抓取 → ② Gemini 排名選 TOP 1 → ③ Source Collector 收集官方來源
→ ④ NotebookLM 生成影片 → ⑤ YouTube 上傳,每日 08:00 Australia/Sydney cron 排程。

## 設計決策

| # | 決策 | 理由 |
|---|---|---|
| D1 | 新聞來源用 **Google News RSS**(`news.google.com/rss/search`) | 免費、不需 API key;關鍵字與語系經 `config/channels.json` 調整 |
| D2 | Gemini 用**直接 REST 呼叫**(`generativelanguage.googleapis.com`),不新增 SDK | venv 已有 `httpx`(notebooklm-py 依賴),零新依賴 |
| D3 | 模型預設 `gemini-2.5-flash`,可經 `GEMINI_MODEL` 覆寫 | flash 便宜快;有 Pro 需求再換 |
| D4 | 排名/收集皆要求 **JSON 結構化輸出**(`responseMimeType=application/json`)並驗證 schema | 下游 pipeline 可直接吃,避免解析自由文字 |
| D5 | 每步獨立腳本、可單獨重跑、fail-fast | 失敗停住並留 log,不猜測 |
| D6 | 祕密(API key)放 `.env`(chmod 600),`load_env()` 載入 | 不進 repo、不進 env 歷史 |
| D7 | `collect_sources.py` 對每個建議 URL 做 **HTTP 可達性檢查** | 避免把壞連結餵給 NotebookLM 當來源 |
| D8 | 原文新聞 URL 用 **playwright 跟隨 Google News 轉址**解析成真實文章網址;解析失敗則略過原文來源 | Google News 轉址是 JS 重導,HTTP 層解析不到,且 NotebookLM 抓不到轉址頁;保證至少保留 Gemini 建議來源 |
| D9 | YouTube OAuth 用 **device flow**(`/device/code` + 輪詢 `/token`),純 httpx | VM 無瀏覽器;任何裝置開網址輸入代碼即可 |
| D10 | scope 用最小權限 `youtube.upload` | 只上傳,不讀取/修改頻道其他資料 |
| D11 | 上傳用 **resumable upload**(`uploadType=resumable`,session URI + PUT 串流) | Google 官方建議;4 MB 分塊串流避免整檔載入記憶體 |
| D12 | `privacyStatus` 可設(預設 private;`.env` 的 `UPLOAD_PRIVACY=public` 自動公開)+ `categoryId: 28` + `selfDeclaredMadeForKids: false` | 部署環境目前為 public 自動公開 |
| D13 | token 存 `output/youtube_token.json`(0600),refresh token 自動續用 | 與 master_token 相同安全原則 |
| D14 | 憑證放 `output/client_secret.json`(已 gitignore);**OAuth client 類型必須是「TVs and Limited Input devices」**(桌面應用程式類型不支援 device flow,會回 `invalid_client / Invalid client type`) | 實測踩過的坑 |
| D15 | **多頻道架構**: `config/channels.json` 定義頻道,每個頻道獨立 `output/<slug>/` 目錄,所有腳本吃 `--channel` | 產出不互相覆蓋;新增頻道只需改 config |
| D16 | `tech` 頻道關鍵字用 OR 語法(2026-08-26 擴充):`technology OR artificial intelligence OR smartphone OR apple OR samsung OR tesla OR spacex OR "electric vehicle"` | 一支影片涵蓋 AI + 消費電子 + 太空 + 電動車新聞(用戶要求納入創新科技範圍);Gemini 排名從候選池挑 TOP 1 |
| D17 | **冪等設計**: notebook 重用(`pipeline_state.json`)、來源 URL 去重、當天影片已存在即整個跳過、上傳記錄(`youtube_uploads.json`)防重複 | cron 無人監督環境,重跑必須安全 |
| D18 | Gemini 呼叫對暫時性錯誤(429/5xx)**自動重試 2 次**(backoff 5s/10s) | 實測遇過 503;cron 環境不能因暫時錯誤整日失敗 |
| D19 | cron 逐頻道 fail-fast:單一頻道失敗記錄 `[FAIL]` 並繼續其他頻道 | 一個頻道故障不拖垮當日全部產出 |
| D20 | **每日 Shorts**: `run_shorts_pipeline.py` 用 tech 頻道 TOP 1 製作 60 秒直式影片(`--format short`),cron 加在長片之後 | 每天 3 支(2 長片 + 1 Shorts);Shorts 為 Pro/Ultra 限定、英文、分階段開放,生成可能 30+ 分鐘(等待預算 3600s) |
| D21 | **自動刪除 NotebookLM 專案**: 每支影片下載成功後立即刪當天該 channel 的 notebook(`_orchestrator.run_video_flow` 尾部 hook)+ `cleanup_notebooks.py` 每日掃描舊專案(state 日期 < 今天 且 `done_<日期>.marker` 存在才刪,支援 `--dry-run`) | 影片下載後 notebook 不再被使用,不刪會永久堆積在帳號介面;安全原則: 失敗不刪、刪除失敗只警告絕不影響主流程;CLI `delete -n <id> -y --json` 冪等;`AUTO_DELETE_NOTEBOOKS` 開關(預設 true) |
| D22 | **唯讀權杖與上傳權杖分離**:`_youtube_read.py` 另存 `output/youtube_read_token.json`(scope `youtube.readonly`),`_youtube.py` 的權杖管理抽成通用 `ensure_token(path, scope, script)` 供兩者共用 | 重新授權生產中的上傳權杖會有失效窗口(2026-08-14 實測 refresh token 失效導致整日 pipeline 癱瘓);唯讀權杖獨立,壞了不影響上傳,也符合最小權限。**device flow 的 scope 限制(實測)**:`youtube.readonly` ✅、`youtube.upload` ✅(文件稱不在允許清單,實測可用)、`yt-analytics.readonly` ❌ `invalid_scope` → Analytics API(留存率/流量來源/CTR)無法用 device flow 取得 |
| D23 | **歷史去重記錄可從 YouTube 重建**(`backfill_history.py`):讀唯讀 API 的已上傳影片清單,反推每支影片對應的文章標題/日期,回填 `topic_history.json`;預設乾跑,`--write` 才寫入 | 去重狀態是**每台機器獨立**的檔案,而 `topic_history.json` 只從本機跑過的日子開始累積 — VPS 遷移後本機那份就停在遷移日,且早期資料沒有 `url` 欄位。這正是去重漏洞的溫床:狀態一旦落後,人工補跑 fallback 就會重製既有主題。以 YouTube 實際產出為真相來源重建,與哪台機器跑過無關。安全:預設乾跑、只增不減、`save_json` 原子寫入 |

| D24 | **選題準則:科技巨頭 / 商業衝突 / 突破性硬體,並由同一次 Gemini 呼叫產生爆款標題**(2026-10-08):`RANK_PROMPT_TEMPLATE` 加入明確編輯優先序(①主要科技公司 ②商業與競爭衝突 ③突破性硬體或 AI 產品),醫療臨床與純學術**降權但不剔除**;同時要求 Gemini 為 #1 產出兩條英文爆款標題(四公式擇一:數字與天價 / 對立與衝突 / 反直覺未來感 / 強烈懸念),寫入 `top1.json` 的 `video_title`(長片,≤60 字元)與 `shorts_title`(Shorts,≤50 字元) | **不另開 Gemini 呼叫是關鍵** — 免費層每日僅 20 次配額,多一次就是少一天的產能。兩者合併進既有呼叫 = 零額外成本。標題串接集中在 `_config.build_title()`(淨化 `\n`/`<`/`>`、`TITLE_MAX=95` 截斷、爆款標題從缺時退回新聞標題並警告);消費端是 `youtube_upload.build_metadata()`,Shorts 依檔名前綴取用專屬欄位。選題準則的取捨:頻道受眾是科技新聞,醫療/學術選題點閱與定位都不合。**已知未解**:`relevance to the topic` 被寫成 tie-breaker、embedded 頻道沒有對應的 PRIORITISE 類別 — 觀察數日再決定是否加 per-channel 準則 |
| D25 | **Gemini 配額保護三件套**(2026-10-08,接 D24 的 20 次/天前提):**A** `_gemini.daily_quota_hit()` 解析 429 body,`quotaId`/`quotaMetric` 含 `PerDay` → 立刻 fail 不重試;**B** `run_daily` 在 `top1.json` 的 `date == 今天` 時跳過 fetch/rank;**C** `sources.json` 的 `topic` 等於今天選題且 `sources` 非空時跳過 collect | 起因:cron 08:00 主 run + `*/15 8-14` 補跑 = 28 次/天,而唯一的冪等閘門是「今天的影片檔存在」— **失敗時該條件永遠不成立**,所以一次短暫故障會在兩個 tick 內燒光當日 20 次額度,之後整天 429(實測 274 筆同型)。**判準只看 `quotaId` 不看 `retryDelay`**:同一種 429 的 `retryDelay` 實測 32s–85477s 都有,拿它判斷會把每分鐘速率限制誤判成每日;而每分鐘版本的 `quotaMetric` 與每日版本逐字元相同,只有 `quotaId` 的 `PerMinute`/`PerDay` 不同(兩種情境各有測試釘住)。**C 的 `topic` 比對不是冗餘**:top1.json 被換題時,舊 sources.json 是別的題目的來源。判斷抽成純函式(`load_top1`/`locked_topic`/`sources_ready`/`skip_reason`)以便離線測試;畸形輸入一律當「沒跑過」重跑而非當「已完成」跳過,未知步驟一律執行。**未採用 D(補跑間隔 15→60 分)**:B/C 讓已完成時每 tick 零成本,15 分鐘密度反而是短暫故障能快速自癒的優點 |
| D26 | **模型世代切換 `gemini-2.5-flash` → `gemini-3.5-flash`**(2026-10-08):`_gemini.gemini_json` 預設值、`rank_news.DEFAULT_MODEL`、`collect_sources.DEFAULT_MODEL` 三處與兩台 `.env` 的 `GEMINI_MODEL` 同步 | **2.5 世代對新建立的 GCP 專案已下線**(404 `"no longer available to new users"`;`2.5-flash-lite`、`2.0-flash` 亦同),而舊專案僅因建立得早而沿用 — 換 key 就會踩到。**`ListModels` 仍列出這些模型,清單不反映生成權限,不能當判準**。3.6 / 3.7 / 3.8 在實測時段全部 503(3.8 甚至直接 429),3.5 能穩定吃下完整 prompt(20 則 / 14KB / 約 24s)。**不用 `gemini-flash-latest` 這類浮動別名** — 模型會在背後被換掉,回應風格與 JSON 契約跟著漂移 |
| D27 | **爆款標題改為「前三名各三條」+ `video_title_short` 備援**(2026-10-08,修正 D24):prompt 要求 Gemini 為**前三名**各寫三條標題(`video_title` 長片 ≤60 / `video_title_short` **同一篇**的較短寫法 ≤40 / `shorts_title` ≤50),**掛在前三名各自的 `ranking` 條目上**;`build_metadata` 取用順序為 `prefix + video_title` ≤95 → 超長改用 `prefix + video_title_short`(整條替換不截斷)→ 都不可用才退回原始新聞標題 | D24 上線首日就暴露兩個問題:①`pick_topic` 沿排名取第一則沒被去重封鎖的,而實測 **20 則候選有 18 則落在 90 天窗口內** → 改選幾乎是常態,而舊設計只為 #1 寫標題且一改選就清空 → 標題等於白做(首日 `top1.json` 兩個標題欄位都是空的);②爆款標題常寫到 60 字元,加 `title_prefix` 就超過 95,硬切砍掉的正是最有力的字尾。**掛 `ranking` 而非另開 `top3` 鍵的理由**:`apply_dedup_choice()` 簽章本來就收 `chosen_entry`(被選中那篇的 ranking 條目)→ 零介面變動就能取到正確那篇的標題。**`video_title_short` 不得從 fallback 路徑取用**:它是同一篇的另一種寫法,而 fallback 是別篇(改選到前三名外) — 混用就是「A 標題 + B 影片」;Shorts 亦不取此欄位(有自己的 `shorts_title`) |
| D28 | **爆款標題改用 CTR 規則集:內容標題去前綴、結果/數字先行、長片 ≤25 字元**(2026-10-08,使用者指示;取代 D24/D27 的**風格與長度**部分):prompt 標題段改為八條規則(①先給結果/衝突/數字,不鋪陳 ②只說發生什麼、**原因留給影片** ③直述句、**不用問號結尾** ④反差 ⑤**禁頻道/系列/固定前綴** ⑥數字放最前且必須真實 ⑦禁無法查證的誇大 ⑧不用第一人稱),長度改為長片 ≤25 字元(重點在前 15)、備援 ≤15、Shorts ≤15;`build_metadata` 改傳**空 head** → 內容標題不再加 `title_prefix`;**`filename_title()` 的降級路徑仍保留前綴** | 舊四公式(A 數字 / B 衝突 / C 反直覺 / D 強烈懸念)是被**取代而非補充** — 規則③直接推翻 D(其範例就是問句)。**前綴只在內容標題移除**:降級路徑(top1.json 不可用 / 跨日)本來就沒有內容可前置,拔掉前綴只剩裸的 `video 2026-10-08.branded`,連哪個頻道都認不出;前綴的用途是「辨識」而不是搶版面。**長度只有實測才收得住**:同一天用真實候選(20 則 / 15KB)實跑三輪 — ①只寫規則:合規 **0/18**(25 字上限回 37–56 字)②加「自己數字數」+ 改寫範例:合規 **18/18**,但**範例把模型教錯了方向** —— 範例示範「刪字」,模型就刪掉主體換長度(`Forcing EU Approval!`、`AI PC War Is On!`、`Linux At Risk!`,`Tesla`/`Microsoft`/`Apple` 全不見)③範例改成「**保留主體與數字,砍動詞/形容詞/鋪陳**」→ `$40B Nvidia Chip Bid`(20)、`EU Bows on Tesla FSD`(20)、`AI PC War on Apple`(18)、`AI Linux Implant Exposed`(24)。**教訓:對 LLM 下長度限制,只說「要短」它會刪掉最該留的字 — 必須同時指定「什麼不准刪」**。**未解 / 待觀察**:ⓐ「25 字」的單位按使用者原文是中文字數,而產出是英文,本輪讀作**英文字元**;若原意是「25 個中文字的資訊量」(≈40 英文字元),只要改 prompt 裡那兩個數字 ⓑ 15 字上限下 `video_title_short` 與 `shorts_title` 約半數情況收斂成同一條(單一事實型故事),目前視為可接受冗餘 ⓒ 今日已上傳的 3 支公開影片仍是舊標題(要改需 `youtube.force-ssl` 重新授權)ⓓ **去前綴的隱形連帶損害**:`backfill_history` 原本靠標題的 `"<prefix> - "` 歸屬節目,而去前綴後標題沒有任何節目線索 —— 兩個節目**共用同一個 YouTube 頻道的上傳清單**(實測 187 支影片:tech 122 / embedded 63 / 其他 2),所以「無法歸屬」等於整個重建工具對新影片失效(2026-09-16 的重複上傳事件就是靠這支工具補救的)。修法是上傳時在說明寫一行 `program: <slug>`(產生端 `build_description`、消費端 `parse_program_marker`,兩者共用 `_config` 的同一組函式),**舊影片沒有標記,所以標題前綴與影片 ID 白名單兩條路徑都保留**;兩者衝突時以標記為準並發 WARN(靜默選一個正是這支工具存在的理由) |

**前置(一次性,使用者操作)**: Google Cloud 專案 → 啟用 YouTube Data API v3 →
OAuth 同意畫面(External,加入測試使用者)→ 建立 OAuth 用戶端 ID(**TVs and Limited Input devices**)
→ 下載 JSON 存成 `output/client_secret.json`。

## 測試

`pipeline/tests/` — **317 個單元測試**(pytest,mock 不連網):
RSS 解析(標題/來源/摘要/上限/壞 XML)、`flag_value` 參數解析、頻道解析、來源過濾
(Google 轉址排除、去重、非 http 排除)、選題去重(`title_key` / `url_key` / `pick_topic`)、
權杖管理(refresh 重試、缺 refresh_token、原子寫入)、`channel_stats` 品牌帳號
fallback(`mine=true` 空 → `forHandle`)、`backfill_history` 標題解析(含 `\xa0\xa0`
分隔的來源名剝離)與乾跑/寫入行為。

2026-10-08 追加:排名 prompt 的護欄(prompt 必須渲染得出來、必須要求每一則都排名、
標題風格規則集與欄位名契約)、`build_title`(爆款標題取用 / 型別與淨化後為空的
退回 / 截斷上限 / YouTube 非法字元)、`apply_dedup_choice`(index 一致保留、改選覆寫、
畸形 index、缺 key)、`entry_index` 與畸形 ranking 跳過、`youtube_upload.build_metadata`
(真的決定 YouTube 標題的地方 — 長片/Shorts 各取專屬欄位、跨日 top1 的日期閘門、
news 欄位畸形)、resumable 續傳決策、Gemini 每日配額判準(`daily_quota_hit`)、
補跑冪等(`load_top1` / `locked_topic` / `sources_ready` / `skip_reason`)。

2026-10-08 追加(D27 前三名各三條):欄位名契約改為檢查**前三條 ranking 範例各自
帶齊三欄位**且 `top1` 那行不得出現標題欄位(兩處都寫會讓 Gemini 兩邊都填,而程式
只讀 ranking)、契約文字與三個長度上限、`apply_dedup_choice` 攜帶被選中那篇的標題
(改選到前三名內 vs 前三名外 vs 自己的 #1 缺欄位,三種路徑的訊息分級)、備援短標題的
四條路徑(超長換掉、備援也塞不下就走截斷、**fallback 路徑不得取用備援**、型別錯誤)。

2026-10-08 追加(D28 標題規則集):八條風格規則逐條釘住(少了任一條,Gemini
就會漂回原本的寫法)、**舊公式 `SUSPENSE` 必須不存在**(它與新規則「不用問號
結尾」互斥,留著模型會挑它)、prompt 裡要明文出現使用者點名的兩個前綴字串、
「自己數字數」與結尾複查指令 (**這兩句是長度從 0/18 合規變成 18/18 合規的
關鍵**,拿掉等於讓長度回到失控)、`build_title` 空 head 不得拼出前導 `" - "`
(三條分支各自驗),`build_metadata` 不加前綴 / `filename_title` **保留**前綴
(兩者互為守門人:把前綴全拔或全留,都會有一條紅)。**複審後再實測兩輪**:reviewer
指出四組改寫範例有三組以公司名開頭、第一組又把數字放在第二個字(違反自己寫的規則
①⑥),改成 `$40B Nvidia Chip Bid`(20)/`AI PCs Challenge Apple`(22)/
`$5.7B Fine For Chip Giant`(25)/`Free Linux Beats Paid`(21)並補一句「主體要留,
但不必佔開頭那個位置」→ 第 4 輪合規仍 **18/18**,然而**人眼看出第 2 輪的病灶半回來**:
embedded 把具體名稱換成泛稱(`U-Boot` CVE → `Bug Exposes Linux Gear`、`Broadcom RedC2`
→ `AI Implant Targets Linux`)。第 5 輪再加一句「具體名稱勝過泛稱:`U-Boot Bug Exposes
Gear` 勝過 `Bug Exposes Linux Gear`;`Linux`/`AI`/`chip`/`tool` 不是名稱」→ 合規仍
**18/18**,U-Boot 那則保住主體,但 Broadcom 那則仍寫泛稱、tech 的 SpaceX 那則反而退成
`40 Billion Chip Bid`(掉了 `$` 與兩個主體名)。**結論:`temperature=0.2` 下長度合規容易
達成(第 3/4/5 輪都是 18/18,但第 4、5 輪各自都動過 prompt,**不是同一設定的重複**,只能
說「改動後重跑仍合規」),實體保留率則逐輪浮動(各輪 3–6/6,**每輪的 prompt 都不一樣**,
每輪 n=1 → 無法區分「取樣變異」與「prompt 措辭的影響」,只能說沒有一輪穩定保住主體)** ——
不可拿單輪結果宣稱「修好了」,這也是「合規率用程式量、產出用人眼看、且要看多輪」的具體案例。
**第 6 輪**(修掉「說明句把 rule 1 窄化成 number/result 開頭」與舉例不符之後)重跑:
長度仍 **18/18**,實體保留 **3/6**(`Speed Up Kria Dev` 保住 Kria、`$40B Nvidia Chip Bid`
保住數字與主體;`Bug Exposes Linux`(17 字,離上限還有 8 字)、`AI Malware Hits Linux`、
`Self-Drive Forced On EU` 則把 U-Boot / Broadcom / Tesla 換成泛稱)—— 與上方結論一致:
**長度可控、主體保留不可控**;**每輪 n=1 且各輪 prompt 不同,無法區分取樣變異與 prompt 措辭的影響**,只能確定沒有一輪穩定保住主體(要下定論得固定 prompt 重跑數輪,成本是每輪 2 次配額)。**第 7 輪沒跑成**:11:51 配額已耗盡(本日生產用掉 4–6 次 + 本輪探測 6 次,合計 20)—— 當日最後一個複審 NIT(說明句的列舉補上 contrast)因此**先回退不部署**:專案規則寫明「改動 prompt 標題段必須用真實候選實跑一次」,而配額要 18:00(墨爾本)才重置,留著就等於讓**未驗證的 prompt 隔天 08:00 直接產出公開影片**。「已部署的版本 == 最後驗證過的版本」這條不變式優先於一個措辭瑕疵,等配額重置再改並驗證。

2026-10-08 追加(D28 節目標記):`program_marker` / `parse_program_marker` 的往返
契約、非字串與空白 slug 不得寫出半截 `program: `、**整行比對**(摘要裡**行內**提到
`program:`/`reprogram:` 不算標記 —— 誤判會把影片歸給錯的節目)、**寫不回來的 slug
一律不寫**(產生端與解析端共用同一個 `_PROGRAM_SLUG_RE`,含空白/句點的 slug 會寫出
一行解析成空字串的標記,而且沒有錯誤訊息)+ 一條「用 `config/channels.json` 的每個
實際 slug 做往返」的守門測試,以及 `build_description` 對這種 slug **必須發警告**;
**取最後一個匹配**(行錨擋不住「摘要自己有一整行 `program: embedded`」,取最左會讓
偽造值蓋過管線寫的真值,而新標題沒有前綴可衝突 → 連 WARN 都發不出來;真值永遠是
說明最後一行)。
`build_description` **在超長摘要下仍保得住標記**(截斷只砍可變前段,寫成整串
`[:4900]` 就會把尾端標記裁掉而不報錯)、沒有 slug 時不留半截標記也不誤發警告、
`build_metadata` 兩條路徑(正常 / 沒有 top1.json 的降級)都帶標記;
`backfill_history.parse_video` 的歸屬順序 — **說明標記 → 標題前綴 → 影片 ID**,
無前綴的新標題靠標記歸屬、沒有標記的舊影片仍靠前綴、兩者衝突時以標記為準且必須
留下 WARN。

2026-10-08 追加(D25):`_gemini.daily_quota_hit` 的判準 — 真實的每日配額 payload、
每分鐘速率限制(quotaMetric 相同、只有 quotaId 不同)必須**不**被誤判、非 JSON /
JSON 陣列 / `error` 是字串 / `details` 畸形等一律回空字串(→ 照常重試),以及兩個
行為測試(每日配額 → 只打 1 次 HTTP、不 sleep;每分鐘 → 照舊 3 次、sleep 5/10);
`run_daily` 的冪等判斷 — `load_top1` 對損壞/非物件 JSON 回空 dict、`locked_topic`
只認今天的 date 且容忍畸形的 `news`、`sources_ready` 拒絕空的/壞的來源清單、
`skip_reason` 在換題後必須重收來源、未知步驟一律執行。

執行: `cd pipeline && pytest tests -q`

手動驗證方式: 依序執行 `run_daily.py` 各步,檢查 `logs/*.log` 的 `[PASS]`/`[FAIL]`
與 `output/<slug>/` 的 JSON 內容(`news_raw.json` → `ranking.json`/`top1.json` → `sources.json`)。

## 里程碑

- [x] fetch_news.py — Google News RSS 抓取 + XML 解析
- [x] rank_news.py — Gemini 排名 + TOP 1
- [x] collect_sources.py — 官方來源收集 + 可達性驗證
- [x] run_daily.py — pipeline 串接
- [x] run_video_pipeline.py — 端到端(新聞 → NotebookLM 影片)實測通過
- [x] youtube_auth.py + youtube_upload.py — device flow + resumable 上傳
- [x] 首次授權實測(device flow + 測試使用者 + channel 建立)
- [x] 上傳實測(tech: `2oN6Z-4Oi2U`;embedded: `kFttyvxMZFw`)
- [x] 多頻道: embedded + tech(AI),`config/channels.json` + `--channel`
- [x] cron 每日 08:00(TZ=Australia/Sydney)+ `auth refresh` + 逐頻道 fail-fast
- [x] 冪等強化: notebook 重用、來源去重、影片存在跳過、上傳防重複
- [x] 真實文章 URL 解析(playwright 跟隨 Google News 轉址)
- [x] 單元測試 144 個(pytest,不連網)+ 文件
- [x] 唯讀工具: `youtube_read_auth.py`(device flow,scope `youtube.readonly`)+ `channel_stats.py`(頻道數據;品牌帳號需 `forHandle` fallback)+ `backfill_history.py`(從 YouTube 重建去重歷史)+ `deploy.sh`

## 部署佈局(by-design)

VM 營運目錄 `/home/ian/github-project/notebooklm-py/`(非 git)是**實際執行**的副本,
cron 指向這裡;GitHub repo 的 `pipeline/` 是**作品集快照**。兩者需同步 — 每次改腳本
都要 `cp` 到 repo 並 commit(已建立此習慣)。已知影響:雙副本,改動時需記得同步。

**VPS 部署**:`./deploy.sh`(在營運目錄,不進本 repo — 內含主機資訊)。
流程為 比對兩端 md5 → 只列變更計畫 →(`-y` 或確認後)備份即將被覆蓋的遠端檔案
→ `rsync` → 重讀遠端 md5 逐檔驗證 → 遠端 `compileall` → 遠端 `pytest`。
只同步 `scripts/` 與 `tests/`,**刻意不同步** `output/`(各機器狀態:token、
`topic_history.json`、`youtube_uploads.json`)、`logs/`、`.env`;`config/` 只偵測差異
並警告,不自動覆蓋。

這支腳本的存在理由:VPS 沒有 git、沒有自動部署,改動只能手動 scp,很容易漏 —
2026-09-16 就是這樣(選題去重修好了但 VPS 跑舊版,重複上傳照樣發生;`_youtube.py`
的權杖重構也同樣沒部署)。**`--dry-run` 可隨時確認兩端差異。**
## 已知修正紀錄

- `flag_value()` helper: 原本 `--channel` 等旗標解析回傳旗標本身而非下一個值,6 支腳本皆受影響,已統一改用 helper
- resumable upload 需 `part=snippet,status` query;streaming 回應需先 `read()` 再 `json()`
- OAuth client 類型必須是「TVs and Limited Input devices」,桌面應用程式類型被 device flow 拒絕
- Google News RSS 的 description 第一個 href 也是轉址,真實文章網址需瀏覽器跟隨 JS 重導
- pipeline 的「今天」以**雪梨當地日期**為準(`today_str()` + cron 用 `TZ=Australia/Sydney date`)— 若用 UTC 日期,08:00 Australia/Sydney(前一日 21:00/22:00 UTC)產出的檔名會落在「昨天」,重跑時誤判已存在而跳過
- 7 天選題去重失效(2026-08-10 重構後 `pick_topic` 未被 `main()` 呼叫、歷史檔無人寫入)→ embedded 連日選中同一篇 FIT 新聞;已接回去重呼叫 + 回寫 `topic_history.json`(同日 catch-up 重跑不封鎖,維持當天主題穩定)
- 2026-08-13 code-review 批量強化: 零位元影片殘骸不再被當完成品(刪除重跑)、新鮮度閘門移到存在跳過之後、cron 主 run 自行持 flock 與 catch-up 互斥、ffmpeg 加 timeout + temp 檔原子替換、token/secret 權限收緊 0600 + 原子寫入、suggested 非物件元素防呆、全部來源 error 時提早停、run_cli 預設 timeout
- **2026-08-14 flock 雙鎖教訓(修正 08-13 的「cron 主 run 自行持 flock」)**: code-review #4 是假警報 — reviewer 只看腳本、沒看 crontab;crontab 主 run 本來就用 `flock -n pipeline.lock` 包住 run_daily_cron.sh。08-13 誤加 cron 內層鎖後,crontab 外層持鎖 → 內層 flock 失敗 → 主 run 自己 SKIP 自己(08-14 實測 08:00 連兩次 `[SKIP]`,只能靠 08:15 catch-up 才跑)。已回退 cron 內層鎖與 catchup 的直接呼叫,互斥回到原始設計:單一 `pipeline.lock`,crontab(08:00 主 run)與 catchup 外層各持一把 — 主 run 持鎖時 catchup 預檢查失敗跳出;catchup 持鎖執行時 08:00 主 run 被 crontab 層 flock -n 擋下,永遠不會並發
- **2026-09-16 選題去重三個漏洞**: 用 YouTube 唯讀 API 反查 135 支歷史影片,發現 47 組重複故事、17 組跨日重複(同一篇文章重製後再次上傳),占上傳 12.6% — 同一篇 Phoronix 文章被製作了 14 次。三個獨立漏洞:①去重窗口只有 14 天,而文章會在 RSS feed 存活數週,撐過窗口即可重新選中;②`title_key` 的來源名尾綴剝離只認單一 token,多字來源名與其網域寫法因此產生不同鍵(有記錄卻封鎖不住);③全部候選被封鎖時靜默退回第一名。已修:改以文章 URL 為主要去重鍵(標題為輔,兼顧舊資料)、窗口拉長至 90 天、尾綴一律剝除(留下限防過度剝離)、無可用主題時明確失敗並在候選過少時預警。教訓:**「有寫入去重記錄」不等於「去重有效」** — 只有從外部(實際產出)反查才看得出來
- **2026-09-16 唯讀授權 + `channel_stats.py` 品牌帳號坑**: 新增唯讀授權(device flow,scope `youtube.readonly`)作為量測工具,才得以從 YouTube 反查歷史影片、發現上表的去重漏洞。`channels.list(mine=true)` 對**品牌帳號(Brand Account)**回 `items=0` — 授權明明成功卻查不到頻道;改為 `mine` 空時 fallback `forHandle=@handle`(可用 `YOUTUBE_CHANNEL_HANDLE` 覆寫)。同時發現 `_youtube.py` 的權杖重構一直沒部署到 VPS(本機改了、正式環境還是舊版)—— 這正是 `deploy.sh` 存在的理由
- **2026-10-08 換 Gemini key:權限綁「專案」、額度綁「專案 × 模型」,而 2.5 世代對新專案已下線**:新 key 對 2.5 世代一律 404,`ListModels` **仍列出**它們(清單不等於權限)。換 3.x 之後,第一支 key 全數 503 或永不回應(curl / httpx、本機 / VPS、`v1beta` / `v1` / Interactions API 六種組合一致,180s 逾時),**第二支 key 的 3.5 與 3.1-lite 卻正常** → 有一部分是「專案運氣」,不能只看一支 key 就下「Google 掛了」的結論。三個必須記住的觀念:**① 模型權限綁專案**,新專案拿不到 2.5 世代,換 key 沒用,要換的是專案;**② 額度綁「專案 × 模型」各 20 次/天**(由 3.8-flash 的 429 證實:`quotaId=GenerateRequestsPerDayPerProjectPerModel-FreeTier, quotaValue=20`)—— 同專案新增 key 不會增加額度,但**換模型會換到一份新的 20 次**;**③ 配額在太平洋午夜重置 = 墨爾本 18:00**,遠早於隔天 08:00 的 cron,所以每天早上都是滿額;一天正常只需 4 次。**兩個程序上的教訓**:更換 key **前必須先備份舊 key**(當時直接覆寫兩台 `.env`,舊 key 就此失去);驗證順序應是「**先拿新 key 打真實 prompt,確認可用,再寫入 `.env`**」— 第一次反過來做,把可用狀態換成不可用狀態。第二次用真實 prompt(20 則 / 14KB)才發現**玩具 prompt 過得了、真實 prompt 會被 503 擋下 — 測試資料的規模本身就是一個變因**

- **2026-10-08 爆款標題接錯線(C1,reviewer 查出)**: 初版把爆款標題接到 `run_video_pipeline.py` / `run_shorts_pipeline.py` 的 `title` 變數,而那個 title 只流向 `cli.ensure_notebook()` — 是 NotebookLM 的**專案名稱**,影片下載後專案立刻被自動刪除,**成品完全沒套用**,整個功能等於白做。真正決定 YouTube 標題的是 `youtube_upload.build_metadata()`(讀 `top1.json`)。已修正並補回歸測試(`tests/test_youtube_upload.py` 釘住「上傳標題的來源是 build_metadata」),兩支 pipeline 檔改回原樣並加註解標明「這裡的 title 不是 YouTube 標題」。**教訓:接好線之後要一路追到「誰消費這個值、使用者最後看到什麼」才算完成 — 變數存在且測試綠燈 ≠ 功能生效**
- **2026-10-08 同批加固(與 D24 同一輪 review)**: ①`build_title` 把「可用性判斷」移到淨化**之後** — 舊寫法下 `viral="<>"` 會被判定有值、淨化後成空字串、fallback 被跳過,產出尾端懸空的 `"prefix - "` 直接上傳;②`pick_topic` 對 ranking 條目 index 全壞時改報專屬訊息(舊版一律報「全部落在 N 天去重窗口內」,會把排查帶去翻沒問題的 `topic_history.json`);③`youtube_upload` 加上傳端**日期閘門**(`dates_agree`):`top1.json` 的 `date` 與影片檔名日期不符 → 標題與說明改用檔名並警告。這是「A 的標題出現在 B 的影片上」唯一殘存路徑(跨日補傳),正常流程不受影響,任一邊取不到日期時放行以免誤擋手動補傳;④`news.title` 為 `null` 或淨化後成空時仍會產生懸空標題 → fallback 改為「保證非空」(兩條 fallback 路徑共用 `stem_label`,避免同一件事有兩種輸出);⑤畸形 ranking 條目不再丟未捕捉例外(`entry_index`)。測試 144 → **203 passed**
- **2026-10-08 Gemini 免費配額被 429 打爆(A+B+C 已實作,見 D25)**: 症狀「早上跑得動、10:00 之後整天 429」。根因是配額算術:免費層 **20 次/天**;一次完整 run 要 4 次呼叫(2 頻道 × (`rank_news` + `collect_sources`)),`_gemini.py` 對 429/5xx 重試 2 次(每次呼叫最多 3 個 HTTP 請求);cron 08:00 主 run + `*/15 8-14` 補跑 = **28 次/天**,而唯一的冪等閘門是「今天的影片檔存在」,失敗時該條件永不成立 → 一次短暫故障就在約兩個 tick 內燒光當日額度。**教訓:重試機制在有限配額下會把單次失敗放大成整日癱瘓**。**已實作 A+B+C**(不重試每日配額型 429 / 補跑冪等 / `collect_sources` 同樣處理,見 D25);**D(補跑間隔 15→60 分)已評估後不採用** — A+B+C 讓已完成時每個 tick 零成本;**E(付費 key)仍為備案**,目前免費層 20 次/天對「2 頻道 × 2 次呼叫 + 餘裕」足夠
- **2026-10-08 爆款標題「只有 #1 有、且一改選就清空」(D27)**: D24 上線**首日**的 `top1.json` 兩個標題欄位都是空的 — 不是 Gemini 沒回(它回了),而是它排 #1 的那篇被去重擋掉、`pick_topic` 改選了別篇,而 `apply_dedup_choice` 依設計清空標題。去重擋掉的比率是 **18/20**,所以「改選」是常態而非例外 → 只為 #1 寫標題等於白做。**教訓:LLM 回了值 ≠ 這個值會走到使用者眼前 — 中間每一段都可能把它丟掉,而丟掉的方式是靜默的**(清空 + 下游退回,只有 WARN)。同輪加上 `video_title_short` 備援,並以 1 次真實 Gemini 呼叫驗證契約(20 則 / 16.6KB → 恰好 3 條帶標題、欄位齊全、`top1` 不殘留)。測試 246 → **265 passed**
- **2026-10-08 標題長度改了三次才對,而問題出在範例教錯方向(D28)**: 使用者給的 CTR 規則集把長片從 60 字元壓到 25。第一輪照抄規則進 prompt → 18 條標題**全數超標**(25 上限實回 37–56,15 上限實回 30–41),即模型對「MAXIMUM N characters」幾乎不設防。第二輪補上「輸出前自己數字數、超過就刪字再數」與五組「太長 → 改寫」範例 → **18/18 合規**,但檢查產出才發現:範例教的是「刪字」,於是模型刪的是 **Tesla / Microsoft / Apple 這些主體**(`Forcing EU Approval!`、`AI PC War Is On!`)—— 短了,卻變成沒有主詞的標題,**比超長更糟**。第三輪把範例改成保留主體與數字、只砍動詞形容詞 → 才同時得到合規與可用的標題。**教訓:對 LLM 下數值限制時,限制本身只決定「多長」,範例決定「犧牲什麼」;只驗合規率會讓「刪掉重點」的解法全綠過關,必須同時人眼看產出**。這也是本專案一貫的做法:契約用測試釘住,但**遵從度只能靠真實呼叫驗證**(測試只證明 prompt 裡有那句話,不證明模型照做)
- **2026-10-08 拿掉標題前綴的同時,弄瞎了另一支工具(D28)**: 前綴不只是版面裝飾,它同時是 `backfill_history` 判斷「這支影片屬於哪個節目」的**唯一識別鍵** —— 兩個節目共用同一個 YouTube 頻道的上傳清單(`forHandle` 實測 187 支影片混在一起)。拔掉前綴後,那支工具會把所有新影片歸成「無法歸屬」**安靜跳過**,只在幾個月後需要重建去重歷史時才發現「怎麼補 0 筆」。這是 reviewer 在程式碼裡追出來的,不是執行時報的錯。**教訓:要移除的欄位若可能被下游當成識別鍵,先問「誰在讀它」——而且在 YouTube 這種外部系統上,唯一的驗證方式是去把真實資料撈回來看**,不能只看自己的程式(標題格式是上傳時自己寫的,但頻道上混了 187 支歷史影片,只有列出來看才知道)。修法用**新增**訊號(說明裡的 `program:` 標記)而不是恢復舊行為,兩條舊路徑都保留 → 舊影片不會因此歸屬不了
- **2026-10-08 測試會汙染正式 log(已修)**: 步驟腳本在 import 時就呼叫 `setup_logging()`,而它建的 `FileHandler` 在**建構時**就 `open()` 了 `logs/<step>.log` → 光是匯入就寫正式 log。`deploy.sh` 每次都在 VPS 跑遠端 pytest,於是測試 WARN 落進正式 log;實測 `logs/youtube_upload.log` 出現「top1.json 是 2026-10-08 的選題,影片檔名日期是 2026-10-07 — 兩者不同天」,**看起來就像真的跨日補傳事件**(同日 01:05 的部署也留了 6 筆)。修在 `tests/conftest.py`(唯一保證先於任何 `test_*` 模組執行的位置;fixture 來不及,檔案早開了):匯入 `_base` 後把 `LOGS_DIR` 指向 `mkdtemp()` 並 `atexit` 清除,手動 `pytest` 也涵蓋。**驗證**:`touch` 蓋章 → 跑 pytest → `find logs -name '*.log' -newer <stamp>` 修好前有、修好後 0 筆。既有的 17 筆汙染行不自行改寫(log 是事實紀錄)
- **2026-10-20 embedded 頻道連日停產 + tech 缺日:新聞池過期與配額被重試燒光**:使用者回報「這幾天好像沒有每天都生產兩則影片」。查 VPS 產出後確認:**embedded 自 2026-10-12 起完全沒有影片**(最後一支是 10-11),tech/shorts 缺 10-14、10-15、10-19。cron 本身 29 次/天都有觸發,`done_<date>.marker` 也正確只在全頻道成功時才寫入 → 問題在步驟內部,不是排程。
  - **根因 1 — Google News RSS 是「相關性排序」,不是時間排序**:`q=embedded linux` 無日期條件時回 100 則,**前 20 則常年是同一批舊文**(實測最新只到 10-07,15 天內僅 1 則,最舊可到 1 月),而 `fetch_news` 只取前 20 → 每天送進 `rank_news` 的都是同一池;90 天去重把 20 則全部封鎖 → `pick_topic` 找不到新主題 → fail。VPS 的 embedded `top1.json` 從 10-13 起就沒再更新。**修法**:`config/channels.json` 新增選用欄位 `freshness`(embedded 設 `14d`),`fetch_news.search_keyword()` 把它轉成 Google News 的 `when:<期間>` 運算子(實測 `when:14d` 回 28 則、全部在 14 天內);關鍵字已自帶 `when:` 就不重複附加,格式錯誤直接 fail,不會把垃圾送出去才空手而回。channel 沒設 freshness 時行為完全不變(tech 不受影響)。
  - **根因 2 — 去重太晚做,白燒每日配額**:舊流程先把 20 則(含大量已封鎖的舊文)整包送 Gemini 排名,選題時才去重;配額一旦在早上被 503 重試吃掉,後續 catch-up 就算新聞池是好的也無力回天。**修法**:`rank_news` 在呼叫 Gemini **之前**先以 `fresh_item_indices()` 過濾 90 天窗口內的主題(與 `pick_topic` 共用 `recent_topic_keys()`,保證兩邊判準一致);全數被封鎖時直接 fail 並提示檢查 `freshness`,不浪費配額。
  - **根因 3 — 5xx 重試把 20 次/天燒成 21 次**:配額制是「**每一次 HTTP 嘗試**都算」,不是「每次邏輯呼叫算一次」。10-20 當天實測 9 次呼叫 + 12 次重試 = 21 次請求 → 10:00 就撞每日配額 429,而 catch-up 每 15 分鐘再打同一道牆。**修法**:`_gemini` 對 5xx 最多再試 1 次(429 的每分鐘限速仍維持 5s/10s 兩次重試),失敗交給 15 分鐘後的 catch-up,不在單輪連續重打。
  - **驗證**:新增 9 支測試(326 passed;修改前 317),ruff 對修改檔案全綠。**真實資料驗證**:修正後 `fetch_news --channel embedded` 取回 20 則,發布日期分布 0–12 天、20/20 都在 14 天內(修正前同一關鍵字前 20 則最舊數月)。**未解**:NotebookLM 偶發 `GENERATION_FAILED`(10-13 embedded 連 26 次、10-19 tech 連 28 次)屬 Google 端暫時性故障,catch-up 多數能救回,但 10-19 直到額度/時間用盡仍未成功 — 這部分不可由本專案修,只能靠補跑與來源多樣性降低影響。
- **2026-10-21 新聞來源改為「publisher RSS 為主、Google News 為輔」的多來源架構**:2026-10-20 的停產根因之一,是整個頻道的候選池只依賴**單一** Google News 關鍵字搜尋 — 而它是相關性排序、會節流、且一個查詢就決定整池。使用者問「除了 Google News RSS,還有什麼管道可以獲得穩定的新聞?BBC?」後,實測 18 個候選來源,改接直接 publisher feed。
  - **實測(2026-10-20/21)**:Phoronix 32 則全在 14 天內、CNX Software 24/32、LWN 15/15、Hackaday 7/7、BBC Tech 16/21、Ars Technica 20/20、The Verge 10/10、TechCrunch 20/20、Engadget 20/20、Wired 50/50、The Register 50/50、MIT Tech Review 10/10。**不可用**:Bing News RSS(HTTP 200 但回 2001 年佔位資料)、Reddit 公開 RSS(內容停在 2021 / 被擋)、HN Algolia(embedded 查詢最新 11.7 天、來源稀疏)、Embedded.com 與 EE Times(XML 壞掉)、LinuxGizmos(讀取逾時,先不列入,失敗容忍機制已可日後加回)。**部署後 VPS 實測推翻了一項本機結果**:The Register 對資料中心 IP 回傳 HTML 反爬挑戰頁(`_labrador/pow/slow.js`)而非 Atom — 本機可解析、VPS 不可,已換成 VPS 實測可行的 Tom's Hardware(50/50)與 GSMArena(20/20);失敗容忍機制正確地只警告並跳過,沒有拖垮頻道。**教訓:來源可用性要在正式環境驗證,本機測過不代表 VPS 過得了反爬。**
  - **為什麼直接 feed 比 Google News 穩**:publisher RSS 是**時間排序**(不會出現「相關性前 20 則永遠同一批」)、逐站獨立(單站掛掉只少一份)、無每日配額。Google News 保留為**其中一個來源**(廣度:涵蓋不在名單內的媒體),不再是唯一來源。BBC 的科技 feed 可用,但只適用 tech;embedded 需要 Phoronix/CNX/LWN/Hackaday 這類專門來源。
  - **實作**:`config/channels.json` 每個 channel 新增 `feeds` 陣列(name + url);`fetch_news` 新增 `parse_feed()`(同時支援 RSS 2.0 與 Atom、正規化成既有 item schema)、`fetch_source(strict=False)`(單一來源失敗只警告,不拖垮頻道)、`merge_items()`(**各來源輪流取樣**,避免排前面的來源吃滿 20 個名額;依 URL/標題去重,URL 忽略 www/尾斜線/追蹤參數,標題剝掉 Google News 的「 - 來源」尾綴)。全部來源都失敗才 `fail`;Google News 單獨失敗不再致命。
  - **回歸相容**:`fetch_rss()`/`parse_items()` 維持既有簽章與 strict 行為(既有測試不動即通過);`news_raw.json` 的 **item schema 不變**(`title/url/source/summary/published`),下游 `rank_news`/`collect_sources` 零改動;頂層新增 `feeds` 清單(只有直接來源、不含 Google News)屬 additive。直接來源給的是真實網址,collect 階段反而少一層轉址。
  - **複審修正(同輪,測試 340 → 347)**:reviewer 實測抓到三個邊界問題,已修 —①`item_title_key` 原本無條件剝「 - 尾綴」,會把 `Tech Life - BBC` 與 `Tech Now - BBC` 壓成同一個 key 而誤殺候選;改為對齊 `rank_news.MIN_BASE_LEN`(剝完的正規化字元 <20 就保留原標題)。②`item_url_key` 對 `http://[` 這類畸形 URL 會拋 `ValueError`,任何一個 publisher 的壞 link 就能讓整個頻道 crash;改為捕獲後退回字串正規化。③`fetch_source` 只捕捉 `httpx.HTTPError`,而 `httpx.InvalidURL` 不是它的子類;改為一併捕捉,且 `feed_defs` 先驗證 scheme/netloc(config 錯誤 fail-fast)。並修正「全部來源都失敗」與「來源有回應但解析為空」的錯誤訊息混淆,補上對應測試(短標題不誤殺、畸形 URL、InvalidURL、非 http(s) URL)。
  - **驗證**:測試 327 → **340 passed**;ruff 對修改檔全綠。真實抓取:embedded 20 則(Phoronix/CNX/LWN/Hackaday 各 4 + Google 4),20/20 在 14 天內;tech 20 則(BBC 3、Ars 3、其餘 2 + Google 2),20/20 為當天。輪流取樣確實讓每個來源都有代表。
  - **未解**:直接 feed 的 summary 多為文章摘要、長度不一(已截 500 字);跨來源同一新聞的不同寫法仍可能同時入池(URL/標題鍵只能抓近似重複),由 `rank_news` 的 90 天去重與 Gemini 排名處理。

- **2026-10-21 503 自動切換備援模型(已實作)**:2026-10-21 08:00 起 `gemini-3.5-flash` 連續回 503;`run_daily_cron` 每個頻道的 rank/collect 各有 1 次重試,`*/15` 的 catch-up 每 tick 打 4 個請求,09:00 前 20 次/天的配額就被「失敗的重試」燒光,之後全部 fast-fail,兩支長片與 Shorts 整天缺產。當晚 18:10 手動補跑時 3.5 仍 503,改用 `gemini-3.1-flash-lite`(配額按「專案 × 模型」各自計算)才成功。
  - **修法**:`scripts/_gemini.py` 把單一模型的呼叫抽成 `_call_model(...)`;5xx 重試耗盡時拋 `GeminiServerError`(而不是直接 `fail()`),由 `gemini_json()` 改打 `GEMINI_FALLBACK_MODEL`(預設 `gemini-3.1-flash-lite`)一次。主模型純 5xx 序列最多 2 個請求(1 次重試);若中間夾雜每分鐘 429,則共用 429 的 3 次 attempt 上限(最多 3 個請求)。備援遇到 5xx **只打 1 次、不重試**(429 每分鐘限速仍照常重試) — 兩個模型同時 5xx 時不要把第二份 20/天也燒光,交給 15 分鐘後的 catch-up。
  - **不切換的情況**:每日配額 429(換模型前先由 `daily_quota_hit()` 攔下 → fast-fail)、4xx、連線錯誤。這些換模型救不了,只會多燒一次請求。備援與主模型相同、或 `GEMINI_FALLBACK_MODEL=""` 時停用備援。
  - **設定**:`.env.example` 新增 `GEMINI_FALLBACK_MODEL=gemini-3.1-flash-lite`,並把過時的 `GEMINI_MODEL=gemini-2.5-flash` 更正為 3.5(2.5 世代對新專案已下線);本機與 VPS 的 `.env` 都已加入。程式有預設值,就算 `.env` 沒這行也會啟用。
  - **測試**:初版新增 9 個測試函式(含 500/502/503/504 參數化,共 12 個案例);複審後再補 5 個函式(混合 5xx/429、備援壞 JSON×2、備援每分鐘 429、連線錯誤、最後 5xx),全套 347 → **365 passed**,ruff 全綠。
  - **複審**:reviewer 以舊版 `_gemini.py` 實測 **12 failed / 29 passed**(新版測試),證明備援行為測試不是假綠;並實測停用/同主模型/每日 429 的錯誤訊息。6 項 MINOR/NIT 修正後複核 `[REVIEW_PASSED]`。
  - **驗證範圍(誠實說明)**:今晚的手動補跑是**用 `GEMINI_MODEL` 覆寫**證明 lite 在同一個 503 時段可用,不是這支自動切換程式跑出來的;自動切換要等下一個 503 事件才會走到。`deploy.sh -y` 已於 22:09 部署,VPS md5 相符、`compileall` 通過、**365 passed**;自動切換的實際 503 路徑仍待下一次事件驗證。
  - **未解**:每日配額 429 目前仍直接 fail、不切換備援。若日後主模型配額常態性先耗盡,可再考慮「每日 429 也切 lite」;本輪先依使用者要求只處理 503,避免改變既有的配額失敗語意。

- **2026-12-20 標題引擎改為「搜尋關鍵字優先」+ tags/hashtags、說明改版**:頻道數據顯示有搜尋需求的長尾影片表現最好(WinPodX 148、V4L2 123、AMD EDF 104 次觀看),而近期 25 字元標題 20 支平均僅約 2 次觀看 — 舊規則「禁止以產品/公司名開頭」+「長片 ≤25 / 備援 ≤15 / Shorts ≤15」讓標題塞不下觀眾會搜尋的關鍵字。改為**關鍵字優先 + 放寬長度**,並在同一次 Gemini 呼叫一併產生 tags/hashtags(零額外 API 成本)。
  - **rank_news**:規則 1 改為 `Lead with the SEARCH KEYWORD`(產品/公司/技術名,例:Raspberry Pi 5、Nvidia、Linux kernel、U-Boot),後面接結果/衝突/數字;長片 `video_title` ≤55(關鍵字與數字在前 40)、`video_title_short` ≤35、`shorts_title` ≤40;範例改為 4 組關鍵字開頭的新標題(字數採實際長度 41/39/34/40)。**超出原 diff 的配套修正**:規則 6「數字放最前」改「緊接在關鍵字之後」、說明句「opening slot 屬於數字/結果/衝突」改「名稱依觀眾搜尋寫法放開頭」—— 原稿只改規則 1 會和這兩句直接矛盾。規則 1 另加「關鍵字必須是新聞核心主體,不能是順便提到的公司/產品」防止關鍵字釣魚。前三名 ranking 條目各新增 `tags`(8-12 個,embedded 必含 `embedded linux`/`linux kernel`/`firmware` 之一)與 `hashtags`(恰 3 個);`apply_dedup_choice` 比照標題欄位一律取自 `chosen_entry`(非 list 收成 `[]`),避免去重改選把 A 的 tags 掛到 B 的影片。
  - **youtube_upload**:`build_metadata` 回傳 `(標題, 說明, tags)`;`init_upload` 改收 `tags`(移除固定 `["tech news", "notebooklm"]`)。tags 經 `normalize_tags()` 清洗(只收字串、收斂空白、去重、≤15 個、合計 ≤500 字元),缺省/空/全無效/非 list 退回 `DEFAULT_TAGS`(embedded / tech / 未知 slug)。`build_description` 尾段新增訂閱引導與 hashtag 行(經 `normalize_hashtags()`:單一 `#` token 不含空白/第二個 #、去重、≤3 個),`program: <slug>` 仍是最後一行,截斷仍只砍可變前段。舊 `top1.json` 無 tags/hashtags 相容。
  - **_config**:新增 `TAGS_FIELD`/`HASHTAGS_FIELD` 並經 `_common` 匯出;排程註解 06:00 AEST → 08:00 Australia/Sydney(含 `today_str()` docstring 與本文件兩處);DTZ007 lint 修正。
  - **驗證**:365 → **399 passed**;ruff 修改檔全綠;README/CLAUDE.md/`run_daily_cron.sh` 註解已同步。**真實 Gemini 實跑(2026-12-20,embedded 新抓 20 則 / prompt 17,791 字元)**:第一次 90s read timeout,重試 79.1s 成功;ranking 20/20、前三名欄位齊全、top1 乾淨、9/9 標題合規(44/41/46、31/34/34、36/39/39)、關鍵字皆為故事主體且在前 40 字、tags 各 8 個含 embedded 必含詞、hashtags 各 3 個合法、build_metadata 端到端正確。**上線**:`deploy.sh -y` 已於 2026-12-20 00:23 AEDT 部署(8 檔更新,備份 `logs/backup-20261220-002324/`,md5 8/8、遠端 compileall + 399 passed,config 一致);上線後觀察 2 週 Studio 搜尋流量占比。延遲 79s 接近 90s timeout 的風險在檢查 12-19 log 後確認為真(見下一條),已改 180s。

- **2026-12-20 Gemini read timeout 90s → 180s(已測試,待部署)**:12-18 08:00 起 `gemini-3.5-flash` 多輪 90s `ReadTimeout`(成功回應 54–85s;新標題 prompt 79.1s);12-19 08:00–14:45 補跑全敗,timeout/503 重試每個 HTTP 嘗試都計入 20 次/日配額 → 10:30 起每日配額 429 fast-fail,整天無 done marker/影片(新標題程式 12-20 00:23 才部署,與 12-19 失敗無關)。修法:`_gemini.py` 常數 `GEMINI_REQUEST_TIMEOUT = 180.0`(原 90.0),timeout 同輪不重試(可能已計入配額)、交 15 分鐘後 catch-up;新增 `test_gemini_json_uses_extended_read_timeout`,測試 399 → **400 passed**(雙副本),ruff 修改檔全綠;README/CLAUDE 同步。**未部署**:`deploy.sh` 被權限拒絕(使用者僅要求檢查 08:00 結果),待明確指示後部署。

- **2026-12-20 播放清單＋Shorts 導流整合(原 diff 已審閱並修正,已測試,待授權/部署)**:新增 6 個主題播放清單與上傳後自動分類:長片進節目主清單(embedded/tech)＋標題關鍵字命中至多一個主題清單(Raspberry Pi & SBC > Cybersecurity > AI & Nvidia),Shorts 只進 TechSnack Shorts;Shorts 說明附「`Full briefing: <同日長片 url>`」並在上傳後留一則導流留言(連結在 Shorts 播放器不可點、置頂無 API → 需 Studio 手動)。需求合理(頻道 373 支影片散排、新訪客看不懂頻道主題;Shorts 可把 60 秒觀眾帶回長片),但原 diff 有 3 blocker、2 major、2 usability、多項 minor,修完才套用。
  - **原 diff 的錯與修法**:
    - **B1 靜默不存**:hooks 呼叫不存在的 `save_load_records`(應為 `save_upload_records`)→ 例外被 `except Exception` 吞掉,`playlists`/`comment_id` 永不落盤 → 每次重跑重加清單、重發留言。改用 `save_upload_records` 並加測試釘住落盤。
    - **B2 SystemExit 穿透**:`ensure_token` 走 `fail()` 會 `sys.exit`(`SystemExit` 非 `Exception`)→ 管理權杖壞掉會讓已成功上傳的 `youtube_upload.py` 非零退出。`_youtube.ensure_token` 新增 `fatal: bool = True`(非致命只 WARN 回 `None`:非互動缺 token 不啟動 device flow、壞 JSON、缺 refresh_token、refresh 4xx 清死權杖、5xx 保留權杖);`ensure_manage_token(fatal=False)` 再兜一層 `SystemExit`;hooks 改 `except (Exception, SystemExit)` 且 token 檔不存在時直接跳過(不觸發互動授權)。
    - **B3 品牌帳號 `mine=true` 回空**:2026-12-20 17:44 AEDT 以唯讀權杖實測 `channels.list(mine=true)` 回 200/items=[](品牌帳號),`channels.list(forHandle=@techsnack-daily)` 回 `UCwg4TBdH_jRxx0bU88t9ZNA`,`playlists.list(mine=true)` 回 404 channelNotFound,`playlists.list(channelId=...)` 回 200。`_resolve_target` 先試 mine=true,空則查 `forHandle`(owned=False);owned=False 預設拒絕寫入,須在 `.env` 明設 `YOUTUBE_MANAGE_BRAND_FALLBACK=1` 才啟用(forHandle 是公開資料,不能證明寫入權),列舉改用 `channelId`,且 `playlists.insert` 後驗證 `snippet.channelId` 必須等於目標頻道,不符立刻 DELETE 並中止。
    - **M1 基底衝突**:diff 以舊 `build_metadata`(2-tuple、無 hashtags)為基底 → 手動合併保留 3-tuple + tags/hashtags + `top1.get("hashtags")`,只在說明前段加 Shorts 長片連結行(長片不動)與降級路徑同步加。
    - **M2 配額超載**:原 `--limit 160` = 8,000 units,加當天上傳 4,800 + hooks/建清單必爆 10,000/日 → 預設改 70(3,500 units),僅在當日 08:45 done marker 後、19:00 AEDT 前跑(配額太平洋午夜重置;19:00 後跑會吃隔天 08:00 上傳額度),全量約 8–10 天。
    - **U1 開關連坐**:拆成 `PLAYLISTS` 與 `SHORTS_COMMENT` 獨立開關(原 `PLAYLISTS=0` 連留言一起停)。
    - **U2 冪等太粗**:原 diff 只看 `rec.get("playlists")` 存在就跳過所有重試且 skip 路徑不跑 hooks → 改逐 action 判斷缺的 playlist keys 與缺 `comment_id`、skip 路徑有 `video_id` 就跑 hooks、只重試缺的部分。
    - **其他 minor**:`_api` 支援 204/非 JSON 回 `None`;`EXPECTED_HANDLE` 改 `_expected_handle()` 在 `load_env` 後才讀;`playlists.json` 改純記錄不當冪等快取(一律以 YouTube 現況標題比對為準);新 CLI 補 `load_env()`;`plan()` 片長未知跳過不猜;新腳本加執行權限。
  - **實作**:`_youtube_manage.py` 第三份 token(`youtube.force-ssl`,與 upload/read 分離,壞了不影響每日上傳;device flow 是否接受 force-ssl 未實測,若 invalid_scope 改桌面 OAuth loopback);`_playlists.py` 定義 6 清單與純函式分類(一支最多 2 次寫入,每次 50 units);`youtube_upload.py` 在 4 個完成路徑(正常、done recovery、resume finalize、skip)呼叫 hooks 並把結果寫回 `youtube_uploads.json`;回填 `backfill_playlists.py` 預設乾跑、`--write --limit 70`,加入前列舉清單現有影片做冪等。
  - **驗證**:新增 `test_playlists.py`(分類、hooks 持久化/冪等/部分重試、開關獨立、權杖缺失跳過、`SystemExit` 不穿透、`verify_channel` fallback 開關、`ensure_playlists` channelId 與錯頻道刪除、`_api` 錯誤、`plan` 未知片長跳過)、`test_youtube_token.py` 4 條 `fatal=False`、`test_youtube_upload.py` 3 條 Shorts 連結測試;測試 400 → **436 passed**(雙副本),ruff 修改檔全綠;`.env.example`／README／CLAUDE.md 同步。
  - **待決策/未做**:commit/push 到 `ian`;`deploy.sh` 到 VPS;在 VPS 互動終端跑 `youtube_manage_auth.py` 授權並選 TechSnack Daily(`output/` 不隨 deploy 同步,管理 token 必須在 VPS 本機產生)再 `--check`;品牌帳號很可能需在 VPS `.env` 設 `YOUTUBE_MANAGE_BRAND_FALLBACK=1`;當日 08:45 後、19:00 AEDT 前先乾跑 `backfill_playlists.py`,再 `--write --limit 70` 分批回填。

- **2026-12-20 管理權杖授權改走 Desktop app loopback flow(device flow 實測不接受 force-ssl)**:在 VPS 執行 `youtube_manage_auth.py` 的 device flow 被 Google 以 `invalid_scope: Invalid device flow scope: https://www.googleapis.com/auth/youtube.force-ssl` 拒絕;查 YouTube Data API discovery 文件確認 `commentThreads.insert` 只接受 `youtube.force-ssl`(playlists 可用 `youtube` 或 `youtube.force-ssl`),故不能用 `youtube` scope 替代(否則 Shorts 留言全失效)。現有 TVs/limited-input client(`output/client_secret.json`)也拒絕 localhost redirect(`Localhost URI is not allowed for 'NATIVE_DEVICE' clients`),OOB redirect 被 Google 政策封鎖 → 需另一個 **Desktop app** 類型的 OAuth client(`output/client_secret_desktop.json`)。
  - **實作**:`_youtube.py` 新增 `LOOPBACK_REDIRECT_URI = "http://127.0.0.1:8765"`、`_pkce_pair()`、`build_loopback_auth_url()`、`parse_loopback_code()`(解析貼回的 redirect URL 並驗 error/state,或接受裸 code;授權碼綁 PKCE `code_verifier`)、`loopback_auth()`(印授權網址 → 讀終端貼上的完整網址 → 兌換 token,要求 `refresh_token`);`load_client_secret(logger, path=None)` 支援自訂路徑;`_youtube_manage.authorize_manage_token()` 讀 `client_secret_desktop.json` 並以 `_save_token` 寫入 `youtube_manage_token.json`(0600);`youtube_manage_auth.py` 無 token 時走 loopback、已有 token 維持 refresh 路徑。
  - **驗證**:新增 11 條測試(PKCE/URL 參數、URL/裸 code 解析、錯誤輸入拒絕、兌換參數、缺 refresh_token/HTTP 錯誤/空 stdin、自訂 client secret 路徑與 0600、`authorize_manage_token` 存檔);測試 436 → **447 passed**(營運目錄);ruff 修改檔全綠;README/CLAUDE/design-decisions/.env.example 已同步。
  - **待辦**:使用者在 Google Cloud Console 建立 Desktop app OAuth client、下載 JSON 存 VPS `output/client_secret_desktop.json` → 同步 snapshot、部署、執行 `youtube_manage_auth.py` 並把跳轉（127.0.0.1 無法載入）的完整網址貼回終端（選 TechSnack Daily）。

- **2026-12-20 19:57 管理權杖授權完成(VPS)**:使用者建立 Desktop app OAuth client(`tech-news-to-video` 專案)放 `output/client_secret_desktop.json`(0600;同步到 VPS、不進 git),部署 loopback 版(備份 `logs/backup-20261220-194209/`,VPS pytest 447 passed)。以互動 pty SSH 執行 `youtube_manage_auth.py`,瀏覽器通過未驗證應用警示並選 TechSnack Daily 後貼回 redirect URL,兌換成功存 `output/youtube_manage_token.json`(0600);`--check` PASS,代表 `mine=true` 有回傳且 handle 相符,不需 `YOUTUBE_MANAGE_BRAND_FALLBACK`。乾跑 `backfill_playlists.py`:390 支影片、463 次寫入;未 `--write`(19:58 已過重置,待隔日 08:45 後、19:00 前分批執行)。loopback 修改尚未 commit/push。

- **2026-12-20 20:31 CI 全綠修復(ruff／Playwright／Windows tzdb／文件守門／依賴稽核)**:推送 `546c571e` 後 GitHub Actions 紅燈,逐項修正:
  - **ruff / pre-commit**:修正 `pipeline/scripts/_config.py`、`pipeline/scripts/_gemini.py` 的 B904(`raise ... from exc`)、`pipeline/scripts/collect_sources.py` 的 I001、`pipeline/tests/test_collect_sources.py` 的 F401/I001;`pyproject.toml` 的 ruff per-file-ignores 改為 table 並對 `pipeline/scripts/*.py` 保留 E402(腳本需先將自身目錄加入 sys.path 才能 import 同目錄模組);以 ruff 0.16.1 格式化 `pipeline/scripts/` 與 `pipeline/tests/` 全部檔案,營運目錄與 snapshot 同步。
  - **Playwright / Ubuntu 26.04**:`ubuntu-latest` 已解析為 ubuntu-26.04,而 Playwright 1.57.0 不支援該平台 chromium;`.github/workflows/test.yml` 與 `.github/workflows/nightly.yml` 的 Linux runner 改釘 `ubuntu-24.04`,同步更新 `tests/unit/test_ci_test_matrix.py`。
  - **Windows 測試收集失敗**:測試使用 `ZoneInfo("Australia/Sydney")`,Windows runner 無系統 tzdb;`pyproject.toml` dev extras 加入 `tzdata>=2024.1,<2027; sys_platform == 'win32'` 並更新 `uv.lock`。
  - **guardrail 文件**:`CLAUDE.md`/`AGENTS.md` 補上 canonical `uv sync --frozen --extra browser --extra dev --extra markdown` 與 `docs/installation.md` 連結;`README.md` 功能表的 pipeline 模組引用補成 `pipeline/scripts/...` 完整路徑,並在 `pyproject.toml` fancy-pypi-readme 增加 `pipeline/docs/` 相對連結的 substitution。
  - **依賴稽核 (pip-audit)**:升級 anyio、certifi、filelock、soupsieve、tzdata、virtualenv(21.14.13,含 distlib 0.4.5/packaging 26.4);`filelock` 以 python_version marker 分流(>=3.11 用 4.x 已修補版,3.10 留最新 3.x,因 4.3+ 不支援 3.10)。保留 Python 3.10 CI matrix;未來可評估依上游政策移除 EOL 3.10。
  - **驗證**:營運目錄 pytest 447 passed;snapshot 全套 12,230 passed / 85 skipped / 1 xfailed;ruff check + format、pre-commit、mypy、Code Quality 所有 scripts、guardrail/pipeline tests 全通過;CI 等價 `uv export ... | pip-audit --strict --require-hashes ...` 回 `No known vulnerabilities found`。
  - **第二輪 CI 追修**:fork 缺少 release tag 導致 `audit_public_api_compat.py --check-stale` 在 `git describe` 失敗,已推送 `v0.8.0` tag 到 `ian`(不動 upstream);Windows 無 POSIX mode bits,兩個 0600 斷言改為 `sys.platform != "win32"` 才檢查;macOS 上 filelock 4.x 清理鎖檔會呼叫 `Path.unlink`,原測試把整個 `Path.unlink` 換成拋錯會讓 CLI 啟動就失敗,改為只對目標 storage file 拋錯、其餘路徑走原 unlink。營運目錄 pytest 447 passed、snapshot targeted 57 passed、pre-commit 與 API audit 全綠。
