# 双站电影榜

[打开排行榜](https://genlier.github.io/movie-scoreboard/)

从豆瓣电影 Top 250、正在热映、一周口碑榜、实时热门、最新电影与近期热门汇总候选影片，并持续保留历史上已收录的影片。优先通过 Wikidata 的豆瓣电影 ID（`P4529`）与 IMDb ID（`P345`）配对，未收录于 Wikidata 的新片再通过豆瓣原片名与年份向 OMDb 精确匹配，IMDb 评分和评分人数由 OMDb 提供。仅纳入两站评分齐全且一对一配对明确的电影。

网页默认两站各占 50%，支持自定义权重、按两站评分人数加权、可调整的两站最少评分人数门槛（过滤冷门低人数高分条目），支持中英文片名搜索、上映年份与起止日期筛选、分页快速跳转，以及按综合评分或上映时间排序。

## 启用数据更新与快速改版

1. 在 [OMDb API Key 申请页](https://www.omdbapi.com/apikey.aspx) 申请免费 Key，然后在收到的邮件里激活。
2. 到 [GitHub Actions 的 New repository secret 页面](https://github.com/genlier/movie-scoreboard/settings/secrets/actions/new)，用 `OMDB_API_KEY` 作为名称，粘贴 Key 作为值。
3. 打开[更新工作流](https://github.com/genlier/movie-scoreboard/actions/workflows/publish.yml)，选择 **Run workflow → main → Run workflow**。

- **仅改页面布局快速发布**：只修改 `site/` 下的页面文件并推送到 `main`（不改 `update.py`），或手动运行工作流时取消勾选「重新抓取评分数据」，工作流会自动复用线上已有的 `data.json`，几十秒即可完成页面迭代。
- **每周定时更新**：GitHub Actions 每周一北京时间 10:17 附近自动抓取最新电影并刷新评分，保留历史已收录影片并控制在 OMDb 免费每日额度内。

## 本地预览

在项目目录运行 `python -m http.server 8765 --bind 127.0.0.1 --directory site`，再浏览 `http://127.0.0.1:8765/`。需要本机运行收集器时，安装 `requirements.txt`，在当前终端设置 `OMDB_API_KEY` 后运行 `python update.py`。更新会写入 `site/data.json`。

数据来源：[豆瓣电影](https://movie.douban.com/explore)、[Wikidata](https://www.wikidata.org/wiki/Property:P4529)、[OMDb](https://www.omdbapi.com/)（[CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)）。综合评分为本站按所选权重计算。
