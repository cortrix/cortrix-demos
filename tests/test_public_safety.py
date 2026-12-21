from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from cortrix_demo_runner.errors import DemoContractError
from cortrix_demo_runner.safety import scan_public_safety, scan_text, scenario_data_language

CJK_SAMPLE = "\u8ba2\u5355\u63a5\u53e3"


def build_repo(root: Path, files: dict[str, str], languages: dict[str, str]) -> None:
    (root / "LICENSE").write_text("Apache License\nVersion 2.0\n", encoding="utf-8")
    (root / "NOTICE").write_text("Notice\n", encoding="utf-8")
    for scenario_id, language in languages.items():
        contract = root / "scenarios" / scenario_id / "scenario.json"
        contract.parent.mkdir(parents=True, exist_ok=True)
        contract.write_text(json.dumps({"id": scenario_id, "data_language": language}), encoding="utf-8")
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)


class PublicSafetyTests(unittest.TestCase):
    def test_rejects_private_path_and_cjk(self) -> None:
        unsafe_text = "Internal path: /" + "Users/example. Private note: \u5185\u90e8.\n"
        failures = scan_text(unsafe_text, Path("unsafe.md"))
        self.assertTrue(any("local absolute path" in failure for failure in failures))
        self.assertTrue(any("CJK text" in failure for failure in failures))

    def test_rejects_secret_like_assignment(self) -> None:
        unsafe_text = "DEEPSEEK_API_KEY" + "=abcdefghijklmnopqrstuvwxyz\n"
        failures = scan_text(unsafe_text, Path("unsafe.txt"))
        self.assertTrue(any("secret-like assignment" in failure for failure in failures))

    def test_rejects_unintended_private_ipv4_literals(self) -> None:
        failures = scan_text("Bind to " + "192." + "168.1.44" + " for local access.\n", Path("docs/example.md"))
        self.assertTrue(any("private IPv4 literal" in failure for failure in failures))
        self.assertEqual([], scan_text("VIEWER_BIND ?= " + "192.168." + "50.75" + "\n", Path("Makefile")))


class CjkDataScopeTests(unittest.TestCase):
    def scan(self, files: dict[str, str], languages: dict[str, str]) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_repo(root, files, languages)
            return scan_public_safety(root)

    def test_zh_scenario_data_question_and_answer_files_pass(self) -> None:
        files = {
            "scenarios/zh-demo/fixtures/regulation.md": CJK_SAMPLE + "\n",
            "scenarios/zh-demo/fixtures/query.txt": CJK_SAMPLE + "\n",
            "scenarios/zh-demo/expected/validation.json": json.dumps({"gold_answer": CJK_SAMPLE}, ensure_ascii=False),
        }
        self.assertEqual([], self.scan(files, {"zh-demo": "zh-CN"}))

    def test_zh_scenario_readme_docs_and_code_are_rejected(self) -> None:
        for name in ("README.md", "docs/guide.md", "web/app.js", "scenario.json"):
            with self.subTest(name=name):
                text = json.dumps({"id": "zh-demo", "data_language": "zh-CN", "note": CJK_SAMPLE}, ensure_ascii=False) if name == "scenario.json" else CJK_SAMPLE
                failures = self.scan({f"scenarios/zh-demo/{name}": text}, {"zh-demo": "zh-CN"})
                self.assertTrue(any("CJK text" in failure for failure in failures))

    def test_zh_scenario_json_keys_must_stay_english(self) -> None:
        files = {"scenarios/zh-demo/expected/validation.json": json.dumps({CJK_SAMPLE: "value"}, ensure_ascii=False)}
        failures = self.scan(files, {"zh-demo": "zh-CN"})
        self.assertTrue(any("JSON keys" in failure for failure in failures))

    def test_english_scenarios_reject_cjk_in_data(self) -> None:
        files = {"scenarios/en-demo/fixtures/doc.md": CJK_SAMPLE}
        self.assertTrue(any("CJK text" in failure for failure in self.scan(files, {"en-demo": "en"})))
        self.assertTrue(any("CJK text" in failure for failure in self.scan(files, {"en-demo": "en", "other": "zh-CN"})))

    def test_zh_declaration_does_not_open_other_scenarios_or_locations(self) -> None:
        languages = {"zh-demo": "zh-CN"}
        for name in ("README.md", "docs/notes.md", "packages/runner/tool.py", "scenarios/other/fixtures/doc.md", "scenarios/zh-demo.md"):
            with self.subTest(name=name):
                failures = self.scan({name: CJK_SAMPLE}, languages)
                self.assertTrue(any("CJK text" in failure for failure in failures))

    def test_data_language_defaults_to_english_and_rejects_unknown_values(self) -> None:
        self.assertEqual("en", scenario_data_language({}))
        self.assertEqual("zh-CN", scenario_data_language({"data_language": "zh-CN"}))
        with self.assertRaises(DemoContractError):
            scenario_data_language({"data_language": "fr"})


if __name__ == "__main__":
    unittest.main()
