"""Tests added by the review fixes: the two talk lists agree, and the CLI config folder is one rule."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ev import config, driver, guard, spend


class TalkLists(unittest.TestCase):
    def test_talk_commands_and_tools_agree_with_the_guard(self) -> None:
        self.assertEqual(set(driver.TALK_COMMANDS), set(guard.TALK_COMMANDS))
        self.assertEqual(set(driver.TALK_TOOLS.split(",")), set(guard.TALK_TOOLS))


class ClaudeDir(unittest.TestCase):
    def test_transcripts_root_follows_claude_config_dir(self) -> None:
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": folder}):
            self.assertEqual(spend.transcripts_root(), Path(folder) / "projects")
            self.assertEqual(config.installed_plugins_file().parent.parent, spend.transcripts_root().parent)

    def test_without_claude_config_dir_it_is_the_home_folder(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CLAUDE_CONFIG_DIR", None)
            self.assertEqual(spend.transcripts_root(), Path.home() / ".claude" / "projects")


if __name__ == "__main__":
    unittest.main()
