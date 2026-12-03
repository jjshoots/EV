"""Tests of the titles and the `sure` values in /api/state (design section 13)."""
import json

from ev import asks, config, items, rows
from tests.test_server import ServerCase, an_item


class Titles(ServerCase):
    def test_every_project_carries_a_title_built_from_its_request(self) -> None:
        state = self.state()
        self.assertEqual([(p["id"], p["title"]) for p in state["projects"]],
                         [(self.project["id"], "Are the bridge loads within the limit?")])

    def test_the_project_row_title_wins_and_html_stays_text(self) -> None:
        items.set_project(self.project["id"], title="<b>Bridge</b> loads & <i>limits</i>\n")
        status, text = self.call("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(text)["projects"][0]["title"], "<b>Bridge</b> loads & <i>limits</i>")

    def test_a_waiting_item_carries_a_title_on_its_intake_ask(self) -> None:
        item = {**an_item("1700.02"), "text": "Hey EV, check the west span loads too. Budget is $5."}
        status, ask = items.add_item_with_intake(item)
        self.assertEqual(status, 200, ask)
        self.assertEqual(rows.end_ask(self.ask_id, "answer", "Close", "", by="owner", via="page")[0], 200)
        live = {a["id"]: a for a in self.state()["asks"]}
        self.assertEqual(live[ask["id"]].get("title"), "Hey EV, check the west span loads too")  # no mention set
        cfg = self.cfg
        cfg["gates"] = [{"kind": "slack", "channel": "tides", "mention": "Hey EV", "owner_user_id": "U0001",
                         "post": False}]
        self.assertEqual(config.save(cfg), [])
        live = {a["id"]: a for a in self.state()["asks"]}
        self.assertEqual(live[ask["id"]]["title"], "Check the west span loads too")

    def test_every_answer_carries_the_title_of_its_project_or_item(self) -> None:
        rows.end_ask(self.ask_id, "answer", "Close", "", by="owner", via="page")
        answers = self.state()["answers"]
        self.assertEqual({a["ask_id"]: a["title"] for a in answers},
                         {self.ask_id: "Are the bridge loads within the limit?",
                          "intake-intake-1": "Are the bridge loads within the limit?"})
        intake = next(a for a in answers if a["ask_id"] == "intake-intake-1")
        self.assertEqual(intake["item_id"], self.project["item_id"])


class SureValues(ServerCase):
    def test_state_carries_the_allowed_sure_values_from_python(self) -> None:
        self.assertEqual(self.state()["sure_values"], list(asks.SURE))
