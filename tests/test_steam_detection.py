import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BPSS_DIR = Path(__file__).resolve().parent.parent
if str(BPSS_DIR) not in sys.path:
    sys.path.insert(0, str(BPSS_DIR))

import SteamDetect


def make_game(path: Path):
    (path / "SOUND").mkdir(parents=True, exist_ok=True)
    return path


class SteamDetectTests(unittest.TestCase):
    def test_find_game_in_steam_root_common(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Steam"
            game = make_game(root / "steamapps" / "common" / "Burnout Paradise Remastered")
            found = SteamDetect.find_burnout_installations([root])
            self.assertEqual(found, [game.resolve()])

    def test_parse_libraryfolders_vdf_and_find_game_in_second_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "Steam"
            (root / "steamapps").mkdir(parents=True)
            second = base / "SteamLibrary"
            game = make_game(second / "steamapps" / "common" / "Burnout Paradise Remastered")
            vdf = root / "steamapps" / "libraryfolders.vdf"
            vdf.write_text(
                '"libraryfolders"\n{\n'
                '\t"0"\n\t{\n\t\t"path"\t\t"' + str(second) + '"\n\t}\n'
                '\t"1"\n\t{\n\t\t"path"\t\t"' + str(base / "Other") + '"\n\t}\n'
                "}\n",
                encoding="utf-8",
            )
            libraries = SteamDetect.steam_libraries(root)
            self.assertIn(second, libraries)
            self.assertEqual(SteamDetect.find_burnout_installations([root]), [game.resolve()])

    def test_parse_old_libraryfolders_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "Steam"
            (root / "steamapps").mkdir(parents=True)
            vdf = root / "steamapps" / "libraryfolders.vdf"
            vdf.write_text('"LibraryFolders"\n{\n\t"1"\t"/media/games/SteamLibrary"\n}\n', encoding="utf-8")
            self.assertEqual(SteamDetect.parse_library_folder_paths(vdf), [Path("/media/games/SteamLibrary")])

    def test_appmanifest_appid_with_custom_installdir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Steam"
            custom = make_game(root / "steamapps" / "common" / "Custom Burnout Folder")
            manifest = root / "steamapps" / "appmanifest_1238080.acf"
            manifest.write_text(
                '"AppState"\n{\n'
                '\t"appid"\t\t"1238080"\n'
                '\t"name"\t\t"Burnout Paradise Remastered"\n'
                '\t"installdir"\t\t"Custom Burnout Folder"\n'
                "}\n",
                encoding="utf-8",
            )
            self.assertEqual(SteamDetect.find_burnout_installations([root]), [custom.resolve()])

    def test_default_roots_include_flatpak_and_regular_steam(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            with mock.patch.dict(os.environ, {"HOME": str(home), "STEAM_DIR": "", "STEAM_ROOT": ""}, clear=False):
                roots = SteamDetect.default_steam_roots()
                self.assertIn(home / ".local" / "share" / "Steam", roots)
                self.assertIn(
                    home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam",
                    roots,
                )

                flatpak_game = make_game(
                    home
                    / ".var"
                    / "app"
                    / "com.valvesoftware.Steam"
                    / ".local"
                    / "share"
                    / "Steam"
                    / "steamapps"
                    / "common"
                    / "Burnout Paradise Remastered"
                )
                regular_game = make_game(
                    home / ".local" / "share" / "Steam" / "steamapps" / "common" / "Burnout Paradise Remastered"
                )
                regular_config = home / ".local" / "share" / "Steam" / "config" / "config.vdf"
                regular_config.parent.mkdir(parents=True)
                regular_config.write_text("", encoding="utf-8")
                os.utime(regular_config, (1000, 1000))
                flatpak_config = (
                    home
                    / ".var"
                    / "app"
                    / "com.valvesoftware.Steam"
                    / ".local"
                    / "share"
                    / "Steam"
                    / "config"
                    / "config.vdf"
                )
                flatpak_config.parent.mkdir(parents=True)
                flatpak_config.write_text("", encoding="utf-8")
                os.utime(flatpak_config, (2000, 2000))
                found = SteamDetect.find_burnout_installations()
                self.assertIn(flatpak_game.resolve(), found)
                self.assertIn(regular_game.resolve(), found)
                self.assertEqual(SteamDetect.find_burnout_installation(), flatpak_game.resolve())

    def test_no_game_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Steam"
            (root / "steamapps" / "common" / "Other Game").mkdir(parents=True)
            self.assertIsNone(SteamDetect.find_burnout_installation([root]))


if __name__ == "__main__":
    unittest.main()
