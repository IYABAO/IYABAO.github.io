# -*- coding: utf-8 -*-
"""构建产物站内链接检查器（只读，零第三方依赖）。

在 `hugo --gc --minify` 之后运行，扫描 `public/` 下全部 HTML 的
href / src / poster / data-src / data-original / srcset 以及
og:image / twitter:image 的 content，按 Hugo 美化 URL 规则解析本地目标，
报告文件系统中不存在的站内资源（坏链、缺图、缺资源）。

不做网络请求：外部 http(s)、协议相对 URL、mailto/tel/data/javascript 等
一律跳过；外部链接可达性请用专门的外链巡检（如 scripts/check_links.py 友链）。

用法：
    python scripts/check_site_links.py                 # 默认检查 <repo>/public
    python scripts/check_site_links.py --root public
    python scripts/check_site_links.py --root public --json

退出码：
    0  未发现缺失目标
    1  发现缺失目标
    2  参数或根目录错误
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Dict, List, Optional, Set
from urllib.parse import unquote, urlsplit

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ROOT = REPO_ROOT / "public"

# 这些 scheme 不是站内资源；空串与纯锚点同样跳过
SKIP_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*:")
ATTRS_TO_CHECK = {"href", "src", "poster", "data-src", "data-original"}
META_IMAGE_PROPS = {"og:image", "twitter:image", "og:image:url", "twitter:image:src"}


@dataclass(frozen=True)
class Finding:
    referrer: str  # 相对 root 的引用页（POSIX 风格）
    raw: str       # HTML 里的原始 URL
    target: str    # 解析后的本地绝对路径（字符串，便于 JSON 输出）


class _RefParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.refs: List[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        for name, value in attr_map.items():
            if name in ATTRS_TO_CHECK and value.strip():
                self.refs.append(value.strip())
            elif name == "srcset" and value.strip():
                for part in value.split(","):
                    candidate = part.strip().split(" ", 1)[0].strip()
                    if candidate:
                        self.refs.append(candidate)
            elif tag == "meta" and name == "content":
                prop = (attr_map.get("property") or attr_map.get("name") or "").lower()
                if prop in META_IMAGE_PROPS and value.strip():
                    self.refs.append(value.strip())


def extract_refs(html_text: str) -> List[str]:
    parser = _RefParser()
    try:
        parser.feed(html_text)
    except Exception:
        # 畸形 HTML 不应让整个巡检失败；Hugo 产物一般合法
        pass
    return parser.refs


def _is_external_or_skipped(ref: str) -> bool:
    if not ref or ref.startswith("#"):
        return True
    if ref.startswith("//"):
        return True
    return bool(SKIP_SCHEME_RE.match(ref))


def resolve_target(html_path: Path, root: Path, ref: str) -> Optional[Path]:
    """把 HTML 中的 URL 解析为本地文件路径；外链/锚点返回 None。"""
    if _is_external_or_skipped(ref):
        return None
    # 去掉 query 与 fragment（fragment 可能是 %23 编码，urlsplit 只处理裸 #）
    path_part = ref.split("#", 1)[0]
    path_part = path_part.split("?", 1)[0]
    if not path_part:
        return None
    path_part = unquote(path_part)

    if path_part.startswith("/"):
        target = root / path_part.lstrip("/")
    else:
        target = html_path.parent / path_part
    return target.resolve()


def target_exists(target: Path) -> bool:
    if target.is_file():
        return True
    if target.is_dir() and (target / "index.html").is_file():
        return True
    # Hugo 美化 URL：/posts/foo -> posts/foo/index.html（上面 is_dir 已覆盖），
    # 以及无扩展名但实际生成 foo.html 的情况
    if not target.suffix:
        if (target / "index.html").is_file():
            return True
        if target.with_suffix(".html").is_file():
            return True
    return False


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def find_missing(root: Path) -> List[Finding]:
    root = root.resolve()
    if not root.is_dir():
        raise FileNotFoundError(str(root))

    missing: Dict[str, Set[str]] = {}
    raw_by_target: Dict[str, str] = {}
    html_count = 0

    for html_path in sorted(root.rglob("*.html")):
        html_count += 1
        try:
            text = html_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        referrer = _rel(html_path, root)
        for ref in extract_refs(text):
            target = resolve_target(html_path, root, ref)
            if target is None:
                continue
            if target_exists(target):
                continue
            key = str(target)
            missing.setdefault(key, set()).add(referrer)
            raw_by_target.setdefault(key, ref)

    findings: List[Finding] = []
    for target, referrers in sorted(missing.items()):
        for referrer in sorted(referrers):
            findings.append(Finding(referrer=referrer, raw=raw_by_target[target], target=target))
    # 把扫描页数挂到函数属性上，main 输出用
    find_missing.html_count = html_count  # type: ignore[attr-defined]
    return findings


def _build_payload(root: Path, findings: List[Finding]) -> dict:
    grouped: Dict[str, dict] = {}
    for f in findings:
        item = grouped.setdefault(
            f.target,
            {"target": _rel(Path(f.target), root), "raw": f.raw, "referrers": []},
        )
        item["referrers"].append(f.referrer)
    return {
        "root": str(root),
        "html_scanned": getattr(find_missing, "html_count", 0),
        "missing_targets": len(grouped),
        "missing_refs": len(findings),
        "items": list(grouped.values()),
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="检查 Hugo 构建产物 public/ 中的站内坏链与缺失资源")
    ap.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="构建产物目录（默认 <repo>/public）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args(argv)

    root: Path = args.root
    if not root.is_dir():
        print(f"[ERROR] 根目录不存在或不是目录: {root}", file=sys.stderr)
        print("        请先运行 hugo --gc --minify 生成 public/", file=sys.stderr)
        return 2

    try:
        findings = find_missing(root)
    except FileNotFoundError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(_build_payload(root, findings), ensure_ascii=False, indent=2))
    else:
        payload = _build_payload(root, findings)
        print(
            f"html_scanned={payload['html_scanned']} "
            f"missing_targets={payload['missing_targets']} "
            f"missing_refs={payload['missing_refs']}"
        )
        for item in payload["items"]:
            print(f"MISSING {item['target']}  (referrers={len(item['referrers'])})")
            for ref_page in item["referrers"][:5]:
                print(f"    <- {ref_page}  [{item['raw']}]")

    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
