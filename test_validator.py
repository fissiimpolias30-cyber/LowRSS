#!/usr/bin/env python3
"""Тесты валидатора адаптеров tools/validate_adapter.py (без сети)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FIXTURES = ROOT / "tests" / "fixtures"
VALIDATOR = ROOT / "tools" / "validate_adapter.py"

URLS = {
    "opennet_article.html": "https://www.opennet.ru/opennews/art.shtml?num=67002",
    "kodru_article.html": "https://kod.ru/iphone-18-18e-air-2-makety",
    "overclockers_article.html": (
        "https://overclockers.ru/world/show/143770/"
        "krupnyj-vetropark-verbnaya-ves-v-rostovskoj-oblasti-planirujut-"
        "zapustit-v-pervom-kvartale-2027-goda"
    ),
    "shazoo_article.html": (
        "https://shazoo.ru/2026/12/26/196171/"
        "microsoft-perepisala-galereiu-fotografii-v-windows-11-s-pomoshhiu-ii-"
        "i-otkazalas-ot-nativnogo-interfeisa"
    ),
}


def run_validator(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(VALIDATOR), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


class FixtureValidatorTest(unittest.TestCase):
    def test_existing_fixtures_pass_or_warn_offline(self) -> None:
        for name, url in URLS.items():
            with self.subTest(fixture=name):
                proc = run_validator(
                    "--html-file", str(FIXTURES / name),
                    "--url", url,
                    "--json",
                )
                self.assertIn(proc.returncode, (0, 1), proc.stderr or proc.stdout)
                data = json.loads(proc.stdout)
                self.assertEqual(data["mode"], "offline")
                self.assertIn(data["status"], ("PASS", "WARN"))
                self.assertEqual(data["exit_code"], proc.returncode)
                self.assertGreater(data["result"]["content_chars"], 100)
                self.assertFalse(data["robots"]["checked"])

    def test_opennet_fixture_details(self) -> None:
        proc = run_validator(
            "--html-file", str(FIXTURES / "opennet_article.html"),
            "--url", URLS["opennet_article.html"],
            "--json",
        )
        self.assertEqual(proc.returncode, 0, proc.stdout)
        data = json.loads(proc.stdout)
        self.assertEqual(data["status"], "PASS")
        self.assertEqual(data["adapter"], "opennet")
        self.assertEqual(data["result"]["image_count"], 2)
        self.assertEqual(data["result"]["comments_count"], 3)
        self.assertEqual(data["result"]["comments_parsed_count"], 3)

    def test_domain_option_selects_adapter_offline(self) -> None:
        proc = run_validator(
            "--html-file", str(FIXTURES / "kodru_article.html"),
            "--domain", "kod.ru",
            "--json",
        )
        self.assertIn(proc.returncode, (0, 1))
        data = json.loads(proc.stdout)
        self.assertEqual(data["adapter"], "kodru")


class BadFixtureValidatorTest(unittest.TestCase):
    def _write(self, html: str) -> str:
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".html", encoding="utf-8", delete=False
        )
        self.addCleanup(Path(handle.name).unlink, missing_ok=True)
        with handle:
            handle.write(html)
        return handle.name

    def test_short_content_warns(self) -> None:
        path = self._write("<html><body><article><p>Коротко.</p></article></body></html>")
        proc = run_validator(
            "--html-file", path,
            "--url", "https://example.test/news/1",
            "--json",
        )
        self.assertEqual(proc.returncode, 1, proc.stdout)
        data = json.loads(proc.stdout)
        self.assertEqual(data["status"], "WARN")
        self.assertTrue(any(i["field"] == "content_text" for i in data["issues"]))

    def test_empty_content_fails(self) -> None:
        path = self._write("<html><body><article></article></body></html>")
        proc = run_validator(
            "--html-file", path,
            "--url", "https://example.test/news/1",
            "--json",
        )
        self.assertEqual(proc.returncode, 2, proc.stdout)
        data = json.loads(proc.stdout)
        self.assertEqual(data["status"], "FAIL")
        self.assertFalse(data["ok"])
        self.assertTrue(any(i["level"] == "fail" for i in data["issues"]))

    def test_navigation_garbage_warns(self) -> None:
        lines = "".join(f"<p>Пункт {index}</p>" for index in range(10))
        path = self._write(f"<html><body><article>{lines}</article></body></html>")
        proc = run_validator(
            "--html-file", path,
            "--url", "https://example.test/news/1",
            "--json",
        )
        self.assertEqual(proc.returncode, 1, proc.stdout)
        data = json.loads(proc.stdout)
        self.assertTrue(
            any("мусор" in issue["message"] for issue in data["issues"])
        )


class CliOutputValidatorTest(unittest.TestCase):
    def test_human_report_and_save_fixture_strips_scripts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src.html"
            src.write_text(
                "<html><head><script>evil()</script></head>"
                "<body><article><p>" + ("Текст статьи. " * 20) + "</p></article></body></html>",
                encoding="utf-8",
            )
            saved = Path(tmp) / "saved.html"
            proc = run_validator(
                "--html-file", str(src),
                "--url", "https://example.test/news/1",
                "--save-fixture", str(saved),
            )
            self.assertEqual(proc.returncode, 0, proc.stdout)
            self.assertIn("ИТОГ: PASS", proc.stdout)
            content = saved.read_text(encoding="utf-8")
            self.assertIn("Текст статьи.", content)
            self.assertNotIn("evil()", content)

    def test_json_output_is_single_object(self) -> None:
        proc = run_validator(
            "--html-file", str(FIXTURES / "shazoo_article.html"),
            "--source-name", "Shazoo.ru",
            "--json",
        )
        self.assertIn(proc.returncode, (0, 1))
        data = json.loads(proc.stdout)
        self.assertIsInstance(data, dict)
        for key in ("status", "exit_code", "adapter", "issues", "result"):
            self.assertIn(key, data)

    def test_requires_url_or_html_file(self) -> None:
        proc = run_validator()
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
