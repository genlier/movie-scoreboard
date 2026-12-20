# 双站电影榜

[打开排行榜](https://genlier.github.io/movie-scoreboard/)

从豆瓣电影 Top 250 取候选。用 Wikidata 的豆瓣电影 ID 和 IMDb ID 对应条目，IMDb 原分和评分人数由 OMDb 提供。只纳入两边评分齐全、ID 匹配明确的电影。候选范围是豆瓣 Top 250。

网页默认两站各占 50%，支持自定义权重和按两站评分人数加权。可搜中文及英文片名，按上映年份和起止日期筛选，并按综合评分或上映时间排序。上映日期优先使用 OMDb 的上映日期；只有年份时，完整年份落入所选范围才纳入。

## 启用数据更新

1. 在 [OMDb API Key 申请页](https://www.omdbapi.com/apikey.aspx) 申请免费 Key，然后在收到的邮件里激活。
2. 到 [GitHub Actions 的 New repository secret 页面](https://github.com/genlier/movie-scoreboard/settings/secrets/actions/new)，用 `OMDB_API_KEY` 作为名称，粘贴 Key 作为值。
3. 打开[更新工作流](https://github.com/genlier/movie-scoreboard/actions/workflows/publish.yml)，选择 **Run workflow → main → Run workflow**。

GitHub Actions 每周一北京时间 10:17 附近自动更新。抓取失败时保留上一份已发布的数据。手动运行会按同一流程更新。

## 本地预览

在项目目录运行 `python -m http.server 8765 --bind 127.0.0.1 --directory site`，再浏览 `http://127.0.0.1:8765/`。需要本机运行收集器时，安装 `requirements.txt`，在当前终端设置 `OMDB_API_KEY` 后运行 `python update.py`。更新会写入 `site/data.json`。

数据来源：[豆瓣电影 Top 250](https://movie.douban.com/top250)、[Wikidata](https://www.wikidata.org/wiki/Property:P4529)、[OMDb](https://www.omdbapi.com/)（[CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)）。综合评分为本站按所选权重计算。
