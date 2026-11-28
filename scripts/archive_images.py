#!/usr/bin/env python3
"""为已归档的 Markdown 下载正文图片，并按网页原有图文顺序内嵌引用。

要点：
1. 正文容器由「候选容器中合格图片最多、且文本最短」的启发式规则确定，
   不依赖任何具体站点的选择器；候选容器来自通用选择器 + 通用类名/ID 关键词。
2. 图片按 DOM 文档顺序定位，插入到相邻文本块之间的对应位置，而非集中堆在文末。
3. 图片文件名保留来源 URL 的解码原名，便于人工核对。
4. 复用已下载文件，并先清理本脚本上次插入的引用，可反复执行（幂等）。
5. 当前解释器缺少 cloakbrowser 时，自动改用已配置的解释器重启自身，
   调用方无需关心用哪个 Python。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import ssl
import subprocess
import sys
import time
import unicodedata
import urllib.error
from pathlib import Path
from urllib.parse import unquote, urlparse
from urllib.request import Request, urlopen

# 通用正文容器选择器：覆盖主流文档站、博客与 CMS 的常见结构类名。
CANDIDATE_SELECTORS = (
    "article, main, [role=main], .doc-content, .content-detail, .content-body, "
    ".article-content, .article-body, .post-content, .entry-content, "
    ".markdown-body, .markdown, .richtext, .rich-text, .prose, .documentation"
)
# 通用关键词：凡 id/class 命中者一并纳入候选，用于兜住未知站点的自定义类名。
CANDIDATE_HINT = r"(content|article|post|entry|doc|markdown|main|body|text|rich|read|detail)"

MIN_IMG_WIDTH = 200
MIN_IMG_HEIGHT = 80
ANCHOR_MIN_LENGTH = 6
MAX_CANDIDATES = 20000
EXT_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
}

# 返回 {root, seq}：root 为选中的正文容器描述，seq 为容器内按文档顺序的
# 「文本块 / 合格图片」交错序列。
COLLECT_SEQUENCE = """
(args) => {
  const {selectors, hintSource, minW, minH, maxCandidates} = args;
  const hint = new RegExp(hintSource, 'i');
  const qualify = img =>
    img.naturalWidth >= minW && img.naturalHeight >= minH &&
    !(img.currentSrc || img.src || '').startsWith('data:');

  const candidates = new Set();
  for (const el of document.querySelectorAll(selectors)) candidates.add(el);
  let scanned = 0;
  for (const el of document.querySelectorAll('[class],[id]')) {
    if (++scanned > maxCandidates) break;
    const className = typeof el.className === 'string' ? el.className : '';
    if (hint.test((el.id || '') + ' ' + className)) candidates.add(el);
  }

  // 取「合格图片最多、文本最短」的容器：既覆盖全部图片，又尽量贴合正文，
  // 避免选中包住侧边栏/推荐位的大外壳。无容器含图时退回文本最长者。
  let best = null;
  for (const el of candidates) {
    // 无 img 的候选不必展开子树，大页面下这一句省掉绝大部分开销。
    const raw = el.querySelectorAll('img');
    if (!raw.length) continue;
    let imgs = 0;
    for (const img of raw) if (qualify(img)) imgs++;
    const text = (el.innerText || '').length;
    if (imgs > 0 && (!best || imgs > best.imgs || (imgs === best.imgs && text < best.text))) {
      best = {el, imgs, text};
    }
  }
  if (!best) {
    // 这条分支只用于日志里报出容器名（无图页面没有落点可算），
    // 因此用廉价的 textContent 代替会触发布局的 innerText。
    for (const el of candidates) {
      const text = (el.textContent || '').length;
      if (!best || text > best.text) best = {el, imgs: 0, text};
    }
  }
  if (!best) return {root: null, seq: [], candidates: candidates.size};

  const root = best.el;
  const seq = [];
  const walk = (el) => {
    for (const n of el.childNodes) {
      if (n.nodeType === 3) {
        const t = (n.textContent || '').replace(/\\s+/g, ' ').trim();
        if (t.length > 1) seq.push({type: 'T', text: t});
      } else if (n.nodeType === 1) {
        const tag = n.tagName;
        if (tag === 'IMG') {
          if (qualify(n)) {
            seq.push({type: 'IMG', src: n.currentSrc || n.src, width: n.naturalWidth, height: n.naturalHeight});
          }
        } else if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'NOSCRIPT') {
          continue;
        } else {
          walk(n);
        }
      }
    }
  };
  walk(root);
  // 记下容器，供后续在容器内部触发懒加载（type A 滚动只作用于窗口，够不到内部滚动区）。
  window.__archiveRoot = root;
  return {
    root: root.tagName + (root.id ? '#' + root.id : '') + (root.className ? '.' + root.className : ''),
    seq,
    candidates: candidates.size,
  };
}
"""

# 把正文容器自身及其各级滚动祖先滚到底，触发仅在被滚动时才加载的图片。
SCROLL_TO_BOTTOM = """
() => {
  const root = window.__archiveRoot || document.body;
  let scrolled = 0;
  for (let el = root; el; el = el.parentElement) {
    if (el.scrollHeight > el.clientHeight + 4) {
      el.scrollTop = el.scrollHeight;
      scrolled++;
    }
  }
  window.scrollTo(0, document.body.scrollHeight);
  return scrolled;
}
"""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="资料归档根目录")
    parser.add_argument(
        "--url-map", "--map", dest="mapping", type=Path, required=True,
        help="Markdown 相对路径与来源 URL 的 JSON 映射",
    )
    parser.add_argument("--dry-run", action="store_true", help="只报告插入位置，不写文件")
    return parser.parse_args()


def can_import_cloakbrowser(python: str) -> bool:
    return subprocess.run(
        [python, "-c", "import cloakbrowser"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode == 0


def cloak_fetch_conf() -> Path:
    """定位 cloak-fetch 的解释器配置。

    优先使用 CLOAK_FETCH_CONF；否则查找同级 cloak-fetch、Claude Code
    默认 skills 目录和 cc-switch skills 目录。返回第一个存在的路径；都不存在
    时返回同级候选，供错误信息展示。
    """
    override = os.environ.get("CLOAK_FETCH_CONF")
    if override:
        return Path(override).expanduser()
    here = Path(__file__).resolve()
    candidates = [
        here.parents[2] / "cloak-fetch" / "cloak_fetch.conf",
        Path.home() / ".claude" / "skills" / "cloak-fetch" / "cloak_fetch.conf",
        Path.home() / ".cc-switch" / "skills" / "cloak-fetch" / "cloak_fetch.conf",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


def resolve_interpreter() -> int | None:
    """当前解释器带不动 cloakbrowser 时，换用已配置的解释器重启本脚本。

    返回 None 表示当前解释器可用，应当直接继续；否则返回重启后的退出码。
    """
    if can_import_cloakbrowser(sys.executable):
        return None
    candidates = [os.environ.get("CLOAKBROWSER_PYTHON", "")]
    conf = cloak_fetch_conf()
    if conf.is_file():
        for line in conf.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                candidates.append(line)
    for python in candidates:
        if python and Path(python).is_file() and can_import_cloakbrowser(python):
            print(f"改用已配置的解释器：{python}", file=sys.stderr)
            # CLOAK_FETCH_EXEC 阻止接管后的进程再次自我重启，避免无限循环。
            env = {**os.environ, "CLOAK_FETCH_EXEC": "1"}
            return subprocess.run([python, __file__, *sys.argv[1:]], env=env).returncode
    print("当前解释器无法 import cloakbrowser，且未在 cloak-fetch 配置中找到可用解释器。", file=sys.stderr)
    print(f"请安装 CloakBrowser，或设置 CLOAKBROWSER_PYTHON / CLOAK_FETCH_CONF（当前查找：{conf}）", file=sys.stderr)
    return 1


def normalize(text: str) -> str:
    """把 Markdown 行与 DOM 文本块归一化到同一比较空间。"""
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = text.replace("**", "").replace("\\", "")
    text = re.sub(r"^[\s>#]+", "", text)
    text = re.sub(r"^[-*+]\s+", "", text)
    text = re.sub(r"\s+", "", text)
    return text


def safe_basename(url: str) -> str:
    """从来源 URL 取解码后的文件名主干，用于人工核对；无语义名时返回空串。"""
    name = unquote(Path(urlparse(url).path).name)
    if not name or "/" in name:
        return ""
    stem = name.rsplit(".", 1)[0]
    stem = unicodedata.normalize("NFC", stem)
    stem = re.sub(r'[\\/:*?"<>|\s]+', "-", stem).strip("-")
    # 纯数字、纯哈希或过短的名字没有核对价值，宁可不带。
    if len(stem) < 4 or not re.search(r"[A-Za-z一-鿿]", stem):
        return ""
    return stem[:40]


def existing_by_hash(image_dir: Path, digest: str) -> Path | None:
    if not image_dir.is_dir():
        return None
    for candidate in image_dir.glob(f"*-{digest}*"):
        if candidate.is_file():
            return candidate
    return None


def download_image(url: str, destination_stem: Path) -> Path:
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        response = urlopen(request, timeout=60)
    except urllib.error.URLError as error:
        # urllib 会把证书错误包进 URLError，必须检查 reason 才能识别并降级。
        if not isinstance(error.reason, ssl.SSLCertVerificationError):
            raise
        # 仅用于已由浏览器加载验证过的公开正文图片资源。
        response = urlopen(request, timeout=60, context=ssl._create_unverified_context())
    with response:
        content = response.read()
        mime = response.headers.get_content_type()
    suffix = EXT_BY_MIME.get(mime, Path(urlparse(url).path).suffix.lower() or ".img")
    destination = Path(str(destination_stem) + suffix)
    destination.write_bytes(content)
    return destination


def strip_own_references(markdown: str, stem: str) -> str:
    """移除本脚本此前插入的图片引用，使重复执行结果稳定（幂等）。

    只清理 alt 文本形如「<stem> 文档图片 N」的引用，用户手工加入的图片不受影响。
    """
    pattern = re.compile(r"^!\[" + re.escape(stem) + r" 文档图片 \d+\]\([^)]*\)[ \t]*$")
    lines = [line for line in markdown.split("\n") if not pattern.match(line.strip())]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines))


def strip_local_image_section(markdown: str) -> str:
    """移除旧版脚本留下的文末图片段，保证可重复执行。"""
    return re.sub(
        r"\n{0,2}---\n## 本地文档图片\n.*?\n(?=---\n|\Z)",
        "\n",
        markdown,
        flags=re.S,
    )


def locate_line(lines: list[str], anchor: str, start: int, used: set[int]) -> int | None:
    """在 lines[start:] 中找首个归一化后与 anchor 互相包含的行。"""
    if len(anchor) < ANCHOR_MIN_LENGTH:
        return None
    for index in range(start, len(lines)):
        if index in used:
            continue
        candidate = normalize(lines[index])
        if len(candidate) < ANCHOR_MIN_LENGTH:
            continue
        if anchor in candidate or candidate in anchor:
            return index
    return None


def place_image(
    lines: list[str],
    seq: list[dict],
    image_index: int,
    cursor: int,
    used: set[int],
) -> tuple[tuple[str, int | None], int]:
    """返回 ((插入方式, 行号), 新的 cursor)。

    插入方式：after=插在该行之后，before=插在该行之前，end=追加到文末。
    优先用图片紧邻的前一个文本块作锚点；前文锚点找不到时才退回用后文锚点。
    """
    before = [n["text"] for n in seq[:image_index] if n["type"] == "T"]
    after = [n["text"] for n in seq[image_index + 1:] if n["type"] == "T"]

    previous = None
    for text in reversed(before):
        anchor = normalize(text)
        if len(anchor) >= ANCHOR_MIN_LENGTH:
            previous = anchor
            break

    if previous is not None:
        previous_line = locate_line(lines, previous, cursor, used)
        if previous_line is not None:
            used.add(previous_line)
            return ("after", previous_line), previous_line + 1

    for text in after:
        anchor = normalize(text)
        if len(anchor) < ANCHOR_MIN_LENGTH:
            continue
        next_line = locate_line(lines, anchor, cursor, used)
        if next_line is not None:
            return ("before", next_line), cursor

    return ("end", None), cursor


def main() -> int:
    # 先解析参数：--help 不应因为当前解释器缺少 cloakbrowser 而失败。
    args = parse_args()

    # 换用能 import cloakbrowser 的解释器重启自己，调用方不必指定 Python。
    if not os.environ.get("CLOAK_FETCH_EXEC") and not can_import_cloakbrowser(sys.executable):
        code = resolve_interpreter()
        if code is not None:
            return code
    root = args.root.resolve()
    mapping = json.loads(args.mapping.read_text(encoding="utf-8"))
    if not isinstance(mapping, dict):
        raise ValueError("映射 JSON 顶层必须是对象：{Markdown 相对路径: 来源 URL}")

    try:
        from cloakbrowser import launch
    except ImportError as error:
        print(f"无法导入 cloakbrowser：{error}", file=sys.stderr)
        print(
            "未能自动找到可用解释器，请安装 CloakBrowser，"
            f"或把解释器路径写入 {cloak_fetch_conf()}",
            file=sys.stderr,
        )
        return 1

    collect_args = {
        "selectors": CANDIDATE_SELECTORS,
        "hintSource": CANDIDATE_HINT,
        "minW": MIN_IMG_WIDTH,
        "minH": MIN_IMG_HEIGHT,
        "maxCandidates": MAX_CANDIDATES,
    }

    image_root = root / "图片"
    if not args.dry_run:
        image_root.mkdir(exist_ok=True)
    browser = launch(headless=True)
    total_images = total_inline = total_fallback = 0
    try:
        for relative_markdown, url in mapping.items():
            markdown_path = root / relative_markdown
            if not markdown_path.is_file():
                print(f"跳过不存在的 Markdown：{relative_markdown}", file=sys.stderr)
                continue

            page = browser.new_page()
            try:
                page.goto(url, wait_until="networkidle", timeout=120000)
                time.sleep(4)
                # 先整体滚动触发懒加载，再取一次容器以便定位其内部滚动区。
                for _ in range(8):
                    page.evaluate("() => window.scrollBy(0, window.innerHeight)")
                    time.sleep(1)
                collected = page.evaluate(COLLECT_SEQUENCE, collect_args)
                page.evaluate(SCROLL_TO_BOTTOM)
                time.sleep(2)
                # 滚动会唤醒新图片，故以滚动后的结果为准重新采集一次。
                collected = page.evaluate(COLLECT_SEQUENCE, collect_args)
            except Exception as error:
                print(f"页面读取失败 {url}: {error}", file=sys.stderr)
                collected = {"root": None, "seq": [], "candidates": 0}
            finally:
                page.close()

            seq = collected.get("seq") or []
            image_positions = [i for i, node in enumerate(seq) if node["type"] == "IMG"]
            print(
                f"{relative_markdown}: 容器 {collected.get('root')}"
                f"（候选 {collected.get('candidates')}），合格图片 {len(image_positions)} 张"
            )
            if not image_positions:
                if not collected.get("root"):
                    print("  未找到任何候选正文容器，请检查页面是否需要更长渲染等待。", file=sys.stderr)
                continue

            image_dir = image_root / markdown_path.stem
            markdown = markdown_path.read_text(encoding="utf-8")
            if not args.dry_run:
                # 真跑时清理本脚本上次的产物；预览时绝不改动用户文件。
                markdown = strip_local_image_section(markdown)
                markdown = strip_own_references(markdown, markdown_path.stem)
            lines = markdown.split("\n")
            used: set[int] = set()
            cursor = 0
            placements: list[tuple[tuple[str, int | None], int, str]] = []

            for order, position in enumerate(image_positions, start=1):
                source = str(seq[position]["src"])
                digest = hashlib.sha256(source.encode()).hexdigest()[:10]
                if args.dry_run:
                    # 预览只推断文件名，不下载、不建目录：dry-run 不应触碰文件系统。
                    existing = existing_by_hash(image_dir, digest)
                    if existing is not None:
                        saved_name = existing.name
                    else:
                        # 真实后缀由响应 Content-Type 决定，预览阶段无从得知，用 * 表示。
                        saved_name = f"{order:02d}-{digest}"
                        basename = safe_basename(source)
                        if basename:
                            saved_name += f"__{basename}"
                        saved_name += ".*"
                else:
                    existing = existing_by_hash(image_dir, digest)
                    if existing is not None:
                        saved = existing
                    else:
                        basename = safe_basename(source)
                        stem = f"{order:02d}-{digest}"
                        if basename:
                            stem += f"__{basename}"
                        try:
                            saved = download_image(source, image_dir / stem)
                        except FileNotFoundError:
                            image_dir.mkdir(parents=True, exist_ok=True)
                            saved = download_image(source, image_dir / stem)
                        except Exception as error:
                            print(f"  图片下载失败 {source}: {error}", file=sys.stderr)
                            continue
                    saved_name = saved.name
                total_images += 1

                target, cursor = place_image(lines, seq, position, cursor, used)
                relative_image = (Path("..") / "图片" / markdown_path.stem / saved_name).as_posix()
                reference = f"![{markdown_path.stem} 文档图片 {order}]({relative_image})"
                mode, line_no = target
                if mode == "end":
                    placements.append((("end", None), order, reference))
                    total_fallback += 1
                    print(f"  [{order}] {saved_name} → 未能定位，追加到文末")
                else:
                    placements.append((target, order, reference))
                    total_inline += 1
                    context = lines[line_no][:40] if line_no is not None and line_no < len(lines) else "<文首>"
                    where = "之后" if mode == "after" else "之前"
                    print(f"  [{order}] {saved_name} → 插到「{context}」{where}")

            if args.dry_run:
                continue

            # 从后往前插入，保持行号有效。
            # 同一锚点承载多张图时，按 DOM 顺序倒序插入，使最终顺序与网页一致。
            def sort_key(item):
                (mode, line_no), order, _ = item
                primary = len(lines) if line_no is None else line_no
                return (primary, order)

            for (mode, line_no), _order, reference in sorted(placements, key=sort_key, reverse=True):
                if mode == "end" or line_no is None:
                    lines.extend(["", reference])
                elif mode == "before":
                    lines[line_no:line_no] = [reference, ""]
                else:
                    lines[line_no + 1:line_no + 1] = ["", reference]
            markdown_path.write_text(
                re.sub(r"\n{3,}", "\n\n", "\n".join(lines)), encoding="utf-8"
            )
    finally:
        browser.close()

    print(
        f"完成：下载 {total_images} 张正文图片，内嵌 {total_inline} 张，"
        f"文末兜底 {total_fallback} 张。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
