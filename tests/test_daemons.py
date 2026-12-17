"""ev/daemons.py: which pid is recorded, and whether it is EV's."""
import subprocess
import sys
from unittest import mock

from ev import daemons, paths
from tests.fakes import EvCase


class DaemonsTest(EvCase):
    def test_is_ours_is_false_for_pid_0_and_1(self):
        with mock.patch.object(daemons.os, "kill"), \
                mock.patch.object(daemons, "command_of", return_value="python3 -m ev run"):
            self.assertTrue(daemons.is_ours(4242))
            self.assertFalse(daemons.is_ours(0))
            self.assertFalse(daemons.is_ours(1))

    def test_is_ours_is_false_for_another_program(self):
        with mock.patch.object(daemons.os, "kill"), \
                mock.patch.object(daemons, "command_of", return_value="python3 -m evil run"):
            self.assertFalse(daemons.is_ours(4242))

    def test_command_of_a_gone_process_is_empty(self):
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait()
        self.assertEqual(daemons.command_of(child.pid), "")
        self.assertEqual(daemons.command_of("x"), "")

    def test_the_recorded_pid_is_0_when_it_cannot_be_read(self):
        self.assertEqual(daemons.recorded_pid("run"), 0)
        for text, pid in (("4242\n", 4242), ("", 0), ("-1", 0), ("pid", 0)):
            with self.subTest(text=text):
                paths.pid_file("run").parent.mkdir(parents=True, exist_ok=True)
                paths.pid_file("run").write_text(text)
                self.assertEqual(daemons.recorded_pid("run"), pid)

    def test_all_ours_needs_both(self):
        paths.pid_file("run").parent.mkdir(parents=True, exist_ok=True)
        paths.pid_file("run").write_text("4242")
        with mock.patch.object(daemons, "is_ours", side_effect=lambda pid: pid == 4242):
            self.assertFalse(daemons.all_ours())
            paths.pid_file("serve").write_text("4242")
            self.assertTrue(daemons.all_ours())
