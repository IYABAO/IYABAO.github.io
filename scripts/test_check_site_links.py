# -*- coding: utf-8 -*-
"""check_site_links.py 的单元测试：用临时目录构造 Hugo 风格 public/ 产物。

运行：
    python scripts/test_check_site_links.py
或：
    python -m unittest discover -s scripts -p "test_*.py" -v
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import check_site_links as checker  # noqa: E402


def write(root: Path, rel: str, content: str = "x") -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p


class LinkCheckerTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_clean_site_has_no_missing(self) -> None:
        write(self.root, "index.html",
              '<a href="/posts/a/">A</a>'
              '<a href="posts/a/">relative</a>'
              '<img src="/images/ok.svg">'
              '<a href="/posts/a/page.html">html</a>')
        write(self.root, "posts/a/index.html", "<p>a</p>")
        write(self.root, "posts/a/page.html", "<p>page</p>")
        write(self.root, "images/ok.svg", "<svg/>")
        findings = checker.find_missing(self.root)
        self.assertEqual(findings, [])

    def test_broken_internal_href_and_relative_resolution(self) -> None:
        write(self.root, "posts/a/index.html",
              '<a href="/posts/missing/">gone</a>'
              '<a href="deep.html">same-dir</a>'
              '<a href="../b/">up</a>')
        findings = checker.find_missing(self.root)
        targets = {f.target for f in findings}
        self.assertIn(str(self.root / "posts" / "missing"), targets)
        self.assertIn(str(self.root / "posts" / "a" / "deep.html"), targets)
        # ../b/ 解析到 posts/b/ 目录（其下无 index.html）
        self.assertIn(str(self.root / "posts" / "b"), targets)
        # 每条都带引用页（referrer 统一为 POSIX 相对路径）
        self.assertTrue(all(f.referrer == "posts/a/index.html" for f in findings))

    def test_srcset_and_meta_og_image(self) -> None:
        write(self.root, "index.html",
              '<img srcset="/a.png 1x, /b.png 2x">'
              '<meta property="og:image" content="/og.png">')
        write(self.root, "a.png", "x")
        findings = checker.find_missing(self.root)
        targets = {f.target for f in findings}
        self.assertIn(str(self.root / "b.png"), targets)
        self.assertIn(str(self.root / "og.png"), targets)

    def test_external_and_non_http_schemes_skipped(self) -> None:
        write(self.root, "index.html",
              '<a href="https://example.com/x">ext</a>'
              '<a href="//cdn.example.com/y">proto-rel</a>'
              '<a href="mailto:a@b.c">mail</a>'
              '<a href="tel:+86123">tel</a>'
              '<a href="#section">anchor</a>'
              '<a href="data:image/png;base64,AAAA">data</a>'
              '<a href="javascript:void(0)">js</a>'
              '<a href="">empty</a>')
        self.assertEqual(checker.find_missing(self.root), [])

    def test_query_and_fragment_stripped(self) -> None:
        write(self.root, "index.html",
              '<a href="/posts/a/?utm_source=x#frag">with query</a>')
        write(self.root, "posts/a/index.html", "<p>a</p>")
        self.assertEqual(checker.find_missing(self.root), [])

    def test_main_exit_codes_and_json(self) -> None:
        import contextlib
        import io

        write(self.root, "index.html", '<a href="/nope/">x</a>')
        self.assertEqual(checker.main(["--root", str(self.root)]), 1)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = checker.main(["--root", str(self.root), "--json"])
        self.assertEqual(rc, 1)
        payload = json.loads(buf.getvalue())
        self.assertGreaterEqual(payload["missing_targets"], 1)

        # 修好后退出 0
        (self.root / "index.html").write_text('<a href="/ok.html">ok</a>', encoding="utf-8")
        write(self.root, "ok.html", "<p>ok</p>")
        self.assertEqual(checker.main(["--root", str(self.root)]), 0)

        # 根目录不存在退出 2
        self.assertEqual(checker.main(["--root", str(self.root / "no-such-dir")]), 2)

    def test_cli_subprocess_help(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(SCRIPT_DIR / "check_site_links.py"), "--help"],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("--root", proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
