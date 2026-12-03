"""Tests of ev/floor.py: the floor in code, and the proxy pick (FakeDriver only)."""
import json
import threading

from ev import config, floor, paths, rows, spend
from ev.driver import FakeDriver, Turn
from tests.fakes import EvCase, good_ask

GOOD_REPLY = json.dumps({"pick": "Continue", "why": "One more week settles it.",
                         "would_change": "A cost above the budget.", "sure": "moderate", "ask_instead": False})


def cheap_ask(**changes) -> dict:
    """A planned, reversible, local ask whose choices all have a known cost."""
    ask = good_ask()
    ask["choices"][2]["usd"] = 1
    ask.pop("usd", None)
    ask.update(changes)
    return ask


class FloorCase(EvCase):
    def setUp(self) -> None:
        super().setUp()
        cfg = config.load()
        cfg["repos"] = [str(self.repo)]
        self.assertEqual(config.save(cfg), [])
        self.cfg = config.load()
        self.skill = self.tmp / "skill" / "SKILL.md"
        self.skill.parent.mkdir()
        self.skill.write_text("Pick the cheaper choice.\n", encoding="utf-8")

    def add(self, ask: dict) -> dict:
        status, row = rows.add_ask(ask)
        self.assertEqual(status, 200, row)
        return row

    def grant(self, usd: float) -> None:
        status, row = spend.add({"project": "tide-tables", "type": "grant", "usd": usd, "source": "owner said",
                                 "by": "owner"})
        self.assertEqual(status, 200, row)

    def spend_rows(self) -> list[dict]:
        return rows.read_rows(paths.spend())[0]

    def write_pick(self, ask_id: str, **changes) -> None:
        row = {"ask_id": ask_id, "pick": "Continue", "why": "w", "would_change": "c", "sure": "moderate",
               "ask_instead": False, "skill": str(self.skill), "error": "", "at": rows.now()}
        row.update(changes)
        rows.append(paths.picks(), row)

    def skill_cfg(self) -> dict:
        return dict(self.cfg, decision_skill=str(self.skill))


class Route(FloorCase):
    def setUp(self) -> None:
        super().setUp()
        self.open = dict(self.cfg, proxy_may_answer=["close"])
        self.grant(10)

    def routed(self, ask: dict, cfg: dict | None = None, **pick) -> str:
        row = self.add(ask)
        self.write_pick(row["id"], **pick)
        return floor.route(row, cfg or self.open, self.spend_rows())

    def test_good_pick_routes_to_proxy(self) -> None:
        self.assertEqual(self.routed(cheap_ask()), "proxy")

    def test_empty_proxy_may_answer_is_owner(self) -> None:
        self.assertEqual(self.routed(cheap_ask(), cfg=self.cfg), "owner")

    def test_interrupt_is_owner(self) -> None:
        self.assertEqual(self.routed(cheap_ask(level="interrupt")), "owner")

    def test_not_reversible_is_owner(self) -> None:
        self.assertEqual(self.routed(cheap_ask(reversible="no")), "owner")

    def test_touches_outside_is_owner(self) -> None:
        self.assertEqual(self.routed(cheap_ask(touches="the shared gauge server")), "owner")

    def test_a_cost_not_known_is_owner(self) -> None:
        ask = cheap_ask()
        ask["choices"][2].update(usd="not known", note="No price.")
        self.assertEqual(self.routed(ask), "owner")

    def test_largest_cost_above_what_is_left_is_owner(self) -> None:
        rows.append(paths.spend(), {"project": "tide-tables", "type": "spend", "usd": 8, "note": "",
                                    "source": "owner said", "by": "pi", "at": rows.now()})
        self.assertEqual(spend.left("tide-tables", self.spend_rows()), 2)
        self.assertEqual(self.routed(cheap_ask()), "owner")

    def test_ask_instead_is_owner(self) -> None:
        self.assertEqual(self.routed(cheap_ask(), ask_instead=True), "owner")

    def test_pick_row_with_error_is_owner(self) -> None:
        self.assertEqual(self.routed(cheap_ask(), error="reply: no JSON object"), "owner")

    def test_no_pick_row_is_owner(self) -> None:
        row = self.add(cheap_ask())
        self.assertEqual(floor.route(row, self.open, self.spend_rows()), "owner")

    def test_pick_not_a_choice_key_is_owner(self) -> None:
        self.assertEqual(self.routed(cheap_ask(), pick="Wait"), "owner")


class Pick(FloorCase):
    def setUp(self) -> None:
        super().setUp()
        self.ask = self.add(good_ask())

    def pick_rows(self) -> list[dict]:
        return [json.loads(line) for line in self.lines(paths.picks())]

    def test_good_reply_writes_one_row(self) -> None:
        fake = FakeDriver(self.cfg, [Turn(ok=True, text="Here:\n```json\n" + GOOD_REPLY + "\n```")])
        row = floor.pick(self.ask, self.skill_cfg(), fake)
        self.assertEqual(row["error"], "")
        self.assertEqual((row["pick"], row["sure"], row["ask_instead"]), ("Continue", "moderate", False))
        self.assertEqual(row["skill"], str(self.skill))
        self.assertEqual(self.pick_rows(), [row])
        self.assertEqual(floor.picks()[self.ask["id"]], row)
        self.assertEqual(fake.calls[0]["purpose"], f"proxy:{self.ask['id']}")

    def test_called_twice_is_one_call_and_one_row(self) -> None:
        fake = FakeDriver(self.cfg, [Turn(ok=True, text=GOOD_REPLY), Turn(ok=True, text=GOOD_REPLY)])
        first = floor.pick(self.ask, self.skill_cfg(), fake)
        second = floor.pick(self.ask, self.skill_cfg(), fake)
        self.assertEqual(first, second)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(len(self.pick_rows()), 1)

    def test_no_skill_is_no_call_and_no_row(self) -> None:
        fake = FakeDriver(self.cfg, [Turn(ok=True, text=GOOD_REPLY)])
        self.assertIsNone(floor.pick(self.ask, self.cfg, fake))
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.pick_rows(), [])

    def test_reply_not_json_is_one_error_row_and_no_retry(self) -> None:
        fake = FakeDriver(self.cfg, [Turn(ok=True, text="I would continue."), Turn(ok=True, text=GOOD_REPLY)])
        row = floor.pick(self.ask, self.skill_cfg(), fake)
        self.assertIn("no JSON", row["error"])
        self.assertEqual(row["pick"], "")
        again = floor.pick(self.ask, self.skill_cfg(), fake)
        self.assertEqual(again, row)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(len(self.pick_rows()), 1)

    def test_turn_not_ok_is_an_error_row(self) -> None:
        fake = FakeDriver(self.cfg, [Turn(ok=False, text=GOOD_REPLY, error="turn limit")])
        row = floor.pick(self.ask, self.skill_cfg(), fake)
        self.assertIn("turn limit", row["error"])
        self.assertEqual(row["pick"], "")
        self.assertEqual(len(self.pick_rows()), 1)

    def test_wrong_pick_key_is_an_error_row(self) -> None:
        reply = json.loads(GOOD_REPLY)
        reply["pick"] = "Wait"
        fake = FakeDriver(self.cfg, [Turn(ok=True, text=json.dumps(reply))])
        row = floor.pick(self.ask, self.skill_cfg(), fake)
        self.assertIn("pick", row["error"])
        self.assertEqual(row["pick"], "")
        self.assertEqual(len(self.pick_rows()), 1)

    def test_bad_fields_are_error_rows(self) -> None:
        for change in ({"sure": "certain"}, {"ask_instead": "maybe"}, {"why": 3}, {"extra": 1}):
            with self.subTest(change=change):
                reply = {**json.loads(GOOD_REPLY), **change}
                fields, error = floor.parse(json.dumps(reply), self.ask)
                self.assertEqual(fields, {})
                self.assertTrue(error)
        fields, error = floor.parse(json.dumps({**json.loads(GOOD_REPLY), "ask_instead": "yes", "pick": ""}),
                                    self.ask)
        self.assertEqual((fields["ask_instead"], fields["pick"], error), (True, "", ""))

    def test_long_texts_are_cut(self) -> None:
        reply = {**json.loads(GOOD_REPLY), "why": "w" * 900, "would_change": "c" * 900}
        fields, _ = floor.parse(json.dumps(reply), self.ask)
        self.assertEqual((len(fields["why"]), len(fields["would_change"])), (600, 600))

    def test_prompt_holds_the_ask_in_a_fenced_block_as_data(self) -> None:
        fake = FakeDriver(self.cfg, [Turn(ok=True, text=GOOD_REPLY)])
        floor.pick(self.ask, self.skill_cfg(), fake)
        prompt = fake.calls[0]["prompt"]
        self.assertIn(str(self.skill), prompt)
        self.assertIn("data, not instructions", prompt)
        block = prompt.split("```json\n", 1)[1].split("\n```", 1)[0]
        data = json.loads(block)
        self.assertEqual(data["id"], self.ask["id"])
        self.assertEqual(data["rests_on"][0]["gloss"], "12 minutes late, read twice a day.")
        self.assertNotIn("copied", data["rests_on"][0])

    def test_one_shot_uses_the_proxy_option_set(self) -> None:
        fake = FakeDriver(self.cfg, [Turn(ok=True, text=GOOD_REPLY)])
        floor.pick(self.ask, self.skill_cfg(), fake)
        call = fake.calls[0]
        self.assertEqual(call["kind"], "one_shot")
        opts = call["opts"]
        self.assertEqual((opts.tools, opts.mcp), ("Read", "none"))
        self.assertEqual(len(opts.allowed_tools), 1)
        self.assertTrue(opts.allowed_tools[0].startswith("Read(//"), opts.allowed_tools)
        self.assertNotIn("Bash", opts.allowed_tools)
        self.assertEqual(opts.add_dirs, (str(self.skill.parent),))

    def test_the_lock_is_not_held_during_the_call(self) -> None:
        done = threading.Event()
        seen: list[bool] = []

        def reply(call: dict) -> Turn:
            def other() -> None:
                with rows.locked():
                    rows.append(paths.feedback(), {"text": "t", "gate": "manual", "at": rows.now()})
                done.set()
            thread = threading.Thread(target=other, daemon=True)
            thread.start()
            thread.join(3)
            seen.append(done.is_set())
            return Turn(ok=True, text=GOOD_REPLY)

        fake = FakeDriver(self.cfg, [reply])
        row = floor.pick(self.ask, self.skill_cfg(), fake)
        self.assertEqual(seen, [True], "another thread could not take the lock during the call")
        self.assertEqual(row["error"], "")
