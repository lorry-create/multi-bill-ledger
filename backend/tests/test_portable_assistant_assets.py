"""Regression coverage for portable public assistant assets (no network or accounts)."""

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


LAUNCHER = Path(__file__).resolve().parents[2] / "tools" / "start_portable.py"
SPEC = importlib.util.spec_from_file_location("ledger_portable_assets_test", LAUNCHER)
portable = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(portable)
CATALOG = Path("backend/app/assistant/kb/catalog.json")
KNOWLEDGE = Path("backend/app/assistant/knowledge.py")


class PortableAssistantAssetsTest(unittest.TestCase):
    def test_catalog_is_staged_hashed_and_private_neighbors_are_excluded(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            stage = Path(folder) / "stage"
            private = CATALOG.with_name("private-settings.json")
            for path in (KNOWLEDGE, CATALOG, private, Path("web/package-lock.json"),
                         Path("contracts/examples.json"), Path("agent/requirements-direct.txt"),
                         *(Path("web") / name for name in
                           ("index.html", "package.json", "vite.config.ts", "tsconfig.json"))):
                dest = root / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text("[]", encoding="utf-8")
            with patch.object(portable, "ROOT", root), patch.object(portable, "WEB", root / "web"), \
                    patch.object(portable.subprocess, "run") as build:
                before = portable.stage(stage, "npm", {})
                build.assert_called_once()
                self.assertEqual((stage / CATALOG).read_bytes(), (root / CATALOG).read_bytes())
                self.assertFalse((stage / private).exists())
                self.assertEqual(before, portable.code_version(root, portable.source_files()))
                (root / CATALOG).write_text('[{"id":"new"}]', encoding="utf-8")
                self.assertNotEqual(before, portable.code_version(root, portable.source_files()))

    def test_model_config_only_passed_to_normal_api(self):
        with patch.dict(os.environ, {
            "ASSISTANT_DEEPSEEK_API_KEY": "synthetic-only", "ASSISTANT_DEEPSEEK_ENABLED": "1",
            "ASSISTANT_DEEPSEEK_MODEL": "deepseek-flash", "DEEPSEEK_API_KEY": "other-private",
        }, clear=True):
            self.assertNotIn("ASSISTANT_DEEPSEEK_API_KEY", portable.clean_env())
            self.assertEqual({}, portable.assistant_api_env(True))
            self.assertEqual({
                "ASSISTANT_DEEPSEEK_API_KEY": "synthetic-only", "ASSISTANT_DEEPSEEK_ENABLED": "1",
                "ASSISTANT_DEEPSEEK_MODEL": "deepseek-flash",
            }, portable.assistant_api_env(False))

    def test_portable_reads_only_dotenv_assistant_fields(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / ".env").write_text(
                "# private settings\n"
                "DATABASE_URL=ignored\nDEEPSEEK_API_KEY=another-key\n"
                "ASSISTANT_DEEPSEEK_ENABLED=1 # model switch\n"
                "ASSISTANT_DEEPSEEK_API_KEY='synthetic=key'\n"
                "export ASSISTANT_DEEPSEEK_MODEL=deepseek-flash\n",
                encoding="utf-8-sig",
            )
            with patch.object(portable, "ROOT", root), patch.dict(os.environ, {}, clear=True):
                self.assertEqual({
                    "ASSISTANT_DEEPSEEK_ENABLED": "1",
                    "ASSISTANT_DEEPSEEK_API_KEY": "synthetic=key",
                    "ASSISTANT_DEEPSEEK_MODEL": "deepseek-flash",
                }, portable.assistant_api_env(False))
                self.assertNotIn(Path(".env"), portable.source_files())
                self.assertNotIn("ASSISTANT_DEEPSEEK_API_KEY", portable.clean_env())
                with patch.dict(os.environ, {"ASSISTANT_DEEPSEEK_ENABLED": "0"}):
                    self.assertEqual("0", portable.assistant_api_env(False)["ASSISTANT_DEEPSEEK_ENABLED"])

    def test_smoke_does_not_open_dotenv_or_expose_invalid_value(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / ".env").write_text("ASSISTANT_DEEPSEEK_API_KEY='synthetic-unclosed", encoding="utf-8")
            with patch.object(portable, "ROOT", root), patch.dict(os.environ, {}, clear=True):
                self.assertEqual({}, portable.assistant_api_env(True))
                with self.assertRaisesRegex(RuntimeError, "UTF-8") as err:
                    portable.assistant_api_env(False)
                self.assertNotIn("synthetic-unclosed", str(err.exception))

    def test_missing_source_catalog_fails_before_npm_build(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / KNOWLEDGE).parent.mkdir(parents=True)
            (root / KNOWLEDGE).touch()
            with patch.object(portable, "ROOT", root), patch.object(portable.subprocess, "run") as build:
                with self.assertRaisesRegex(RuntimeError, "catalog.json"):
                    portable.stage(root / "stage", "npm", {})
                build.assert_not_called()


if __name__ == "__main__":
    unittest.main()
