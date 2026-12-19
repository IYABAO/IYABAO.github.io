# -*- coding: utf-8 -*-
"""检查文章 Markdown 中本地图片引用是否能在 static/images/ 找到。"""
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent
POST_DIR = ROOT / "content" / "posts"
STATIC_IMAGES = ROOT / "static" / "images"

IMAGE_RE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
SHORTCODE_RE = re.compile(r'\{\{<\s+img\s+src="([^"]+)"')
SKIP_PREFIXES = ("http://", "https://", "mailto:", "#", "data:")


def local_name(href: str) -> str:
    href = href.strip().lstrip("/")
    if href.startswith("images/"):
        href = href[len("images/"):]
    return href


def scan_markdown(path: Path):
    missing = []
    referenced = []
    in_fence = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        line = re.sub(r"`[^`]*`", "", line)
        matches = IMAGE_RE.findall(line) + SHORTCODE_RE.findall(line)
        for href in matches:
            if href.startswith(SKIP_PREFIXES):
                continue
            name = local_name(href)
            referenced.append(name)
            if not (STATIC_IMAGES / name).is_file():
                missing.append((str(path.relative_to(ROOT)), href, name))
    return referenced, missing


def main() -> int:
    post_files = list(POST_DIR.rglob("*.md"))
    referenced = []
    missing = []
    for md in post_files:
        refs, fails = scan_markdown(md)
        referenced.extend(refs)
        missing.extend(fails)

    print(f"posts={len(post_files)} referenced_local_images={len(set(referenced))} missing={len(missing)}")
    for src, href, name in missing:
        print(f"MISSING {src}: {href} -> static/images/{name}")

    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
