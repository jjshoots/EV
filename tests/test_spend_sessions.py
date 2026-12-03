"""Tests of spend.agents: sessions whose turns all ended long ago are not looked up on disk."""
import os
import re
import time
from datetime import datetime
from unittest import mock

from ev import paths, rows, spend
from tests.fakes import EvCase


class QuietSessions(EvCase):
    def setUp(self) -> None:
        super().setUp()
        self.root = self.tmp / "transcripts"
        (self.root / "work-a").mkdir(parents=True)
        (self.root / "work-b").mkdir(parents=True)
        patcher = mock.patch.object(spend, "transcripts_root", return_value=self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def session(self, session_id: str, project: str = "tide-tables") -> None:
        rows.append(paths.agent_sessions(), {"session_id": session_id, "project": project, "purpose": "pi",
                                             "at": rows.now()})

    def touch(self, path, age: float, at: float) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("never read")
        os.utime(path, (at - age, at - age))

    def turn(self, turn_id: str, project: str, session_id: str) -> None:
        rows.append(paths.turns(), {"turn_id": turn_id, "project": project, "session_id": session_id,
                                    "purpose": "continue", "pid": 0, "started": rows.now()})

    def test_sessions_whose_turns_ended_long_ago_are_not_looked_up(self) -> None:
        at = time.time()
        old = datetime.fromtimestamp(at - 3600).astimezone().isoformat(timespec="seconds")
        recent = datetime.fromtimestamp(at - 10).astimezone().isoformat(timespec="seconds")
        for n in range(40):
            self.session(f"q{n}", "")
            rows.append(paths.turns(), {"turn_id": f"tq{n}", "project": "", "session_id": f"q{n}", "purpose": "ingest",
                                        "pid": 0, "started": old})
            rows.append(paths.turns(), {"turn_id": f"tq{n}", "ended": old, "ok": True})
            self.touch(self.root / "work-b" / f"q{n}.jsonl", 3600, at)
        self.session("r1")
        rows.append(paths.turns(), {"turn_id": "tr1", "project": "tide-tables", "session_id": "r1", "purpose": "pi",
                                    "pid": 0, "started": old})
        rows.append(paths.turns(), {"turn_id": "tr1", "ended": recent, "ok": True})
        self.touch(self.root / "work-a" / "r1.jsonl", 10, at)
        self.session("l1")
        self.turn("tl1", "tide-tables", "l1")
        self.touch(self.root / "work-a" / "l1" / "subagents" / "agent-a.jsonl", 1, at)
        looked = []
        real_stat, real_scandir = os.stat, os.scandir

        def stat(target, *args, **kwargs):
            looked.append(os.fspath(target))
            return real_stat(target, *args, **kwargs)

        def scandir(target=".", *args, **kwargs):
            looked.append(os.fspath(target))
            return real_scandir(target, *args, **kwargs)

        with mock.patch("os.stat", stat), mock.patch("os.scandir", scandir):
            got = spend.agents(at)
        self.assertEqual((got["helpers"], got["total"], got["problems"]), (2, 1, []))
        self.assertEqual([p for p in looked if re.search(r"[/\\]q\d+(\.jsonl)?$", p)], [])
        self.assertEqual(looked.count(str(self.root)), 1, "the transcripts folder is listed once per call")
