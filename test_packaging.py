"""Offline checks for the installed Windows app's per-user configuration."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import app
from brand_rules import load_settings, new_group, save_settings


class InstalledSettingsTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows installer paths")
    def test_frozen_app_seeds_only_first_launch(self):
        with TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "bundle"
            local = Path(tmp) / "Local AppData"
            seed = bundle / "installer" / "team-defaults.json"
            seed.parent.mkdir(parents=True)
            original = (Path(__file__).parent / "installer" / seed.name).read_bytes()
            seed.write_bytes(original)
            defaults, _ = load_settings(seed)

            with (
                patch.dict(os.environ, {"LOCALAPPDATA": str(local)}),
                patch.object(sys, "frozen", True, create=True),
                patch.object(sys, "_MEIPASS", str(bundle), create=True),
            ):
                data = app._default_base_dir()
                self.assertEqual(data, local / "KOL Tracker" / "Data")
                config = data / "config.json"
                self.assertFalse(config.exists())
                first = app.App._load_config(SimpleNamespace(base_dir=data))
                self.assertEqual(first, defaults)
                self.assertTrue(config.is_file())
                self.assertEqual(load_settings(config)[0], defaults)

                first["brand_groups"] = [new_group("Local test brand")]
                first["excluded_keywords"] = ["local test exclusion"]
                save_settings(config, first)
                customized = config.read_bytes()
                reopened = app.App._load_config(SimpleNamespace(base_dir=app._default_base_dir()))
                self.assertEqual(reopened["brand_groups"], first["brand_groups"])
                self.assertEqual(reopened["excluded_keywords"], first["excluded_keywords"])
                self.assertEqual(config.read_bytes(), customized)
                self.assertEqual(seed.read_bytes(), original)
