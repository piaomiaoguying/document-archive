# Document Archive

[![tests](https://github.com/piaomiaoguying/document-archive/actions/workflows/test.yml/badge.svg)](https://github.com/piaomiaoguying/document-archive/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

一个 Claude Code skill：把公开网页或 SPA 官方文档归档成可离线阅读的本地 Markdown 资料包，保留来源、正文、关联链接和正文图片，并按网页原有图文顺序把图片插回正文。

它由两层组成：

- **SKILL.md**：描述归档流程——用 `cloak-fetch` 抓正文和链接、补抓关联文档、生成目录与 README、校验归档结果。
- **scripts/archive_images.py**：用 CloakBrowser 重新打开页面，选出正文容器，下载合格图片，并按 DOM 顺序把图片引用插到对应文本附近。

## 使用边界

- 只归档用户有权访问的公开内容。
- 不绕过登录、付费墙、验证码、访问控制或数字版权保护；需要登录的页面只保留公开页面状态与来源 URL，并在索引中说明。
- 默认只处理给定 URL 及其直接引用、且与当前主题相关的官方文档，不做无边界整站爬取。
- 默认使用 `cloak-fetch` / CloakBrowser；必须改用真实浏览器时，先征得用户同意，不要接管用户正在使用的浏览器。

## 依赖

- Python 3.9+
- [`cloak-fetch`](https://github.com/Agents365-ai/cloakFetch) skill（提供 `cloak_fetch.sh`）
- `cloakbrowser` Python 包（CloakBrowser）；安装、浏览器准备和 license 配置见 cloak-fetch 的说明
- `trafilatura`（由 cloak-fetch 用于 HTML → Markdown）

CloakBrowser 需要通过一个可 `import cloakbrowser` 的 Python 解释器运行。图片脚本找不到时会读取 `cloak-fetch/cloak_fetch.conf`，也支持手动指定：

```bash
export CLOAKBROWSER_PYTHON=/path/to/python-with-cloakbrowser
export CLOAK_FETCH_CONF=/path/to/cloak-fetch/cloak_fetch.conf
```

## 安装

把本仓库放到你的 skills 目录，并确保 `cloak-fetch` 与它同级：

```text
<SKILLS_DIR>/
├── document-archive/
│   ├── SKILL.md
│   └── scripts/archive_images.py
└── cloak-fetch/
    ├── cloak_fetch.sh
    └── cloak_fetch.conf
```

Claude Code 默认的 `<SKILLS_DIR>` 是 `~/.claude/skills`；使用 cc-switch 时可能是 `~/.cc-switch/skills`。

```bash
git clone https://github.com/piaomiaoguying/document-archive.git
mkdir -p ~/.claude/skills
ln -s "$PWD/document-archive" ~/.claude/skills/document-archive
```

## 归档流程

### 1. 抓正文和页面链接

```bash
<SKILLS_DIR>/cloak-fetch/cloak_fetch.sh "<URL>" --links > "<目标 Markdown>"
```

`--links` 会在正文后附加 `## 页面链接`，用于发现同一主题的官方文档。

### 2. 准备 URL 映射

图片脚本需要知道每个 Markdown 文件对应的原始 URL：

```json
{
  "原始页面/example.md": "https://example.com/docs/1",
  "官网关联文档/example-2.md": "https://example.com/docs/2"
}
```

### 3. 先预览，再写入图片

```bash
python3 <SKILLS_DIR>/document-archive/scripts/archive_images.py \
  --root "<归档子目录>" \
  --url-map "<URL 映射 JSON 文件>" \
  --dry-run
```

确认容器和落点后去掉 `--dry-run` 正式执行。脚本会：

- 重新打开每个 URL，等待 SPA 渲染和懒加载；
- 用「合格图片最多、文本最短」的候选容器选正文；
- 过滤 `data:` URI、尺寸过小的 Logo/图标等；
- 下载图片到 `图片/<Markdown 文件名>/`，用 URL 哈希复用；
- 按 DOM 中文本/图片的顺序，把图片引用插到相邻文本附近；
- 先清理自己上次插入的引用，重复执行不会累积重复图片。

## 目录结构

```text
<归档子目录>/
├── 原始页面/
├── 官网关联文档/
├── 图片/
└── README.md
```

小规模归档可以平铺；多主题或大规模归档再按主题分层。索引 README 只描述本次归档本身，不写项目全局说明。

## 已知限制

- 正文容器是通用启发式，不保证所有站点命中；图片数异常时先用 `--dry-run` 检查。
- 只处理 `<img>` 元素；CSS `background-image` 等配图不会被提取。
- 图片下载使用独立 HTTP 请求，不携带浏览器登录态；需要登录/签名的图片不会被归档。
- 某些站点需要 Referer 或特殊图片 CDN 配置，下载可能失败；脚本会跳过并继续。
- 自动测试只覆盖纯函数和参数/帮助行为，完整归档需要在目标站点上人工验收。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT，见 [LICENSE](LICENSE)。`cloak-fetch` 和 CloakBrowser 分别遵循其自身许可证；本仓库不包含它们的代码。
