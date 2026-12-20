# Repository Guidelines

本 repo 是 tech-news-to-video 專案(notebooklm-py 的 fork),專案指引見 [CLAUDE.md](CLAUDE.md)。

- 工作重點在 `pipeline/`:每日新聞 → 影片 pipeline、測試、docs。
- 貢獻者環境安裝(上游 canonical,詳見 [docs/installation.md](docs/installation.md)):`uv sync --frozen --extra browser --extra dev --extra markdown`
- 上游 notebooklm-py 函式庫完整貢獻者指南保留在 git 歷史及 `docs/`;一般情況不要修改 `src/`。
