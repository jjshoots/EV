"""Leaf parts of the p7 build: the checkpoint config keys, the event kind, the once-per-ask readers."""
import json

from ev import asks, config, floor, items, paths, rows
from tests.fakes import EvCase


class CheckpointConfig(EvCase):
    def test_kinds_are_ask_kinds(self):
        self.assertTrue(set(config.CHECKPOINT_KINDS) <= set(asks.KINDS))

    def test_defaults_are_valid(self):
        cfg = config.load()
        self.assertEqual(cfg["checkpoint_kinds"], ["close", "direction", "budget"])
        self.assertFalse([p for p in config.validate(cfg) if p.startswith("checkpoint")])

    def test_empty_kinds_turn_it_off(self):
        cfg = {**config.load(), "checkpoint_kinds": []}
        self.assertFalse([p for p in config.validate(cfg) if p.startswith("checkpoint")])

    def test_refusals_name_the_field(self):
        for key, value in (("checkpoint_kinds", ["intake"]), ("checkpoint_kinds", "close"),
                           ("checkpoint_model", ""), ("checkpoint_max", 0), ("checkpoint_max", 5),
                           ("checkpoint_max", True)):
            with self.subTest(key=key, value=value):
                problems = config.validate({**config.load(), key: value})
                self.assertTrue(any(p.startswith(f"{key}:") for p in problems), problems)


class Readers(EvCase):
    def test_first_row_per_ask(self):
        for path, reader in ((paths.picks(), items.picks), (paths.checkpoints(), items.checkpoints)):
            with self.subTest(path=path.name):
                rows.append(path, {"ask_id": "p1-close-1", "n": 1, "at": rows.now()})
                rows.append(path, {"ask_id": "p1-close-1", "n": 2, "at": rows.now()})
                self.assertEqual(reader()["p1-close-1"]["n"], 1)

    def test_floor_reads_the_same_rows(self):
        rows.append(paths.picks(), {"ask_id": "a-close-1", "pick": "x", "at": rows.now()})
        self.assertEqual(floor.picks(), items.picks())

    def test_checkpoint_event_kind(self):
        self.assertIn("checkpoint", items.EVENT_KINDS)

    def test_checkpoint_dir_refuses_a_bad_name(self):
        with self.assertRaises(ValueError):
            paths.checkpoint_dir("../x")
