"""Tests of ev/config.py: defaults, round trip, merge, each refusal, repo_of, find_gate."""
import json
import os
import unittest

from ev import config, paths
from tests.fakes import EvCase, make_repo

GATE = {"kind": "slack", "channel": "C0TIDE", "mention": "@ev", "owner_user_id": "U0001", "post": False}


class ConfigCase(EvCase):
    def good(self, **changes) -> dict:
        cfg = config.load()
        cfg["repos"] = [str(self.repo)]
        cfg["gates"] = [dict(GATE)]
        cfg.update(changes)
        return cfg

    def refused(self, field: str, cfg: dict) -> None:
        """validate names the field, and save writes no file."""
        problems = config.validate(cfg)
        self.assertTrue(any(line.startswith(field) for line in problems), problems)
        self.assertEqual(config.save(cfg), problems)
        self.assertFalse(paths.config().exists())

    def bad_gate(self, **changes) -> dict:
        gate = dict(GATE)
        gate.update(changes)
        return self.good(gates=[gate])


class LoadSave(ConfigCase):
    def test_defaults_with_no_file(self):
        self.assertFalse(paths.config().exists())
        self.assertEqual(config.load(), config.DEFAULTS)

    def test_load_is_a_copy(self):
        cfg = config.load()
        cfg["repos"].append("/x")
        cfg["slack"]["send_tool"] = "x"
        self.assertEqual(config.DEFAULTS["repos"], [])
        self.assertEqual(config.DEFAULTS["slack"]["send_tool"], "")

    def test_save_then_load_round_trips(self):
        cfg = self.good(max_agents=3, model="haiku")
        self.assertEqual(config.save(cfg), [])
        self.assertEqual(config.load(), cfg)

    def test_slack_dict_merges(self):
        paths.ensure()
        paths.config().write_text(json.dumps({"slack": {"server_key": "s1"}}), encoding="utf-8")
        cfg = config.load()
        self.assertEqual(cfg["slack"], {"server_key": "s1", "read_tools": [], "send_tool": ""})

    def test_unknown_key_is_kept_on_load(self):
        paths.ensure()
        paths.config().write_text(json.dumps({"later_field": 1}), encoding="utf-8")
        self.assertEqual(config.load()["later_field"], 1)

    def test_good_config_validates_clean(self):
        self.assertEqual(config.validate(self.good()), [])

    def test_save_with_problem_writes_nothing(self):
        problems = config.save(self.good(port=80))
        self.assertTrue(problems)
        self.assertFalse(paths.config().exists())


class Refusals(ConfigCase):
    def test_repo_not_absolute(self):
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        os.chdir(self.tmp)
        self.refused("repos[0]", self.good(repos=["repo"]))

    def test_repo_not_a_git_work_tree(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        self.refused("repos[0]", self.good(repos=[str(plain)]))

    def test_repo_missing(self):
        self.refused("repos[0]", self.good(repos=[str(self.tmp / "nowhere")]))

    def test_repo_sub_folder(self):
        self.refused("repos[0]", self.good(repos=[str(self.repo / "notes")]))

    def test_gate_kind(self):
        self.refused("gates[0].kind", self.bad_gate(kind="email"))

    def test_gate_no_owner_user_id(self):
        self.refused("gates[0].owner_user_id", self.bad_gate(owner_user_id=""))

    def test_gate_no_channel(self):
        gate = dict(GATE)
        del gate["channel"]
        self.refused("gates[0].channel", self.good(gates=[gate]))

    def test_gate_post_not_bool(self):
        self.refused("gates[0].post", self.bad_gate(post="yes"))

    def test_max_agents_over_19(self):
        self.refused("max_agents", self.good(max_agents=20))

    def test_max_agents_zero(self):
        self.refused("max_agents", self.good(max_agents=0))

    def test_max_agents_not_int(self):
        self.refused("max_agents", self.good(max_agents=True))

    def test_permission_mode_bypass(self):
        self.refused("pi_permission_mode", self.good(pi_permission_mode="bypassPermissions"))

    def test_permission_mode_unknown(self):
        self.refused("pi_permission_mode", self.good(pi_permission_mode="auto"))

    def test_budget_default(self):
        self.refused("budget_default_usd", self.good(budget_default_usd=0))
        self.assertEqual([p for p in config.validate(self.good(budget_default_usd=30)) if "budget" in p], [])

    def test_an_old_config_with_budget_max_usd_loads_and_drops_it(self):
        paths.config().parent.mkdir(parents=True, exist_ok=True)
        paths.config().write_text(json.dumps({"budget_max_usd": 20, "repos": []}), encoding="utf-8")
        cfg = config.load()
        self.assertNotIn("budget_max_usd", cfg)
        self.assertEqual(config.validate(cfg), [])

    def test_an_old_config_with_channel_answerers_loads_and_drops_it(self):
        paths.config().parent.mkdir(parents=True, exist_ok=True)
        paths.config().write_text(json.dumps({"channel_answerers": "owner", "repos": []}), encoding="utf-8")
        cfg = config.load()
        self.assertNotIn("channel_answerers", cfg)
        self.assertEqual(cfg["budget_default_usd"], 5)
        self.assertNotIn("channel_answerers: not a known config field.", config.validate(cfg))

    def test_pi_plugins_shape(self):
        self.refused("pi_plugins", self.good(pi_plugins=["not a plugin"]))
        self.refused("pi_plugins", self.good(pi_plugins=["relative/path"]))
        self.assertEqual([p for p in config.validate(self.good(pi_plugins=["jet-skills@jet-skills", "/abs/dir"]))
                          if p.startswith("pi_plugins")], [])

    def test_port_low(self):
        self.refused("port", self.good(port=80))

    def test_port_not_int(self):
        self.refused("port", self.good(port="8765"))

    def test_budget_default_usd(self):
        self.refused("budget_default_usd", self.good(budget_default_usd=0))

    def test_compact_at_tokens(self):
        self.refused("compact_at_tokens", self.good(compact_at_tokens="300000"))

    def test_turn_limit_seconds(self):
        self.refused("turn_limit_seconds", self.good(turn_limit_seconds=-1))

    def test_tick_seconds_bool(self):
        self.refused("tick_seconds", self.good(tick_seconds=True))

    def test_number_fields_not_finite(self):
        for bad in (float("inf"), float("nan"), json.loads("1e400")):
            for field in config.NUMBER_FIELDS:
                self.refused(field, self.good(**{field: bad}))

    def test_tick_seconds_over_an_hour(self):
        self.refused("tick_seconds", self.good(tick_seconds=3601))
        self.assertEqual(config.validate(self.good(tick_seconds=3600)), [])

    def test_slack_not_an_object(self):
        self.refused("slack: must be an object", self.good(slack="C0TIDE"))

    def test_slack_send_tool_not_a_string(self):
        self.refused("slack.send_tool", self.good(slack={"server_key": "", "read_tools": [], "send_tool": 3}))

    def test_slack_read_tools_not_a_list_of_strings(self):
        for bad in ("slack_read_channel", [1]):
            self.refused("slack.read_tools", self.good(slack={"server_key": "", "read_tools": bad, "send_tool": ""}))

    def test_text_field_not_a_string(self):
        self.refused("model", self.good(model=7))
        self.refused("decision_skill", self.good(decision_skill=None))

    def test_list_field_not_list(self):
        self.refused("blocked_parts", self.good(blocked_parts="data"))

    def test_list_field_not_strings(self):
        self.refused("deploy_commands", self.good(deploy_commands=["vercel", 3]))

    def test_allowed_tools_mcp(self):
        self.refused("pi_allowed_tools", self.good(pi_allowed_tools=["Read", "mcp__tide__read"]))

    def test_unknown_key(self):
        cfg = self.good()
        cfg["later_field"] = 1
        self.refused("later_field", cfg)


class RepoOf(ConfigCase):
    def test_nested_path(self):
        cfg = self.good()
        self.assertEqual(config.repo_of(cfg, self.repo / "notes" / "findings.md"), self.repo.resolve())
        self.assertEqual(config.repo_of(cfg, self.repo), self.repo.resolve())

    def test_sibling_with_shared_prefix(self):
        other = make_repo(self.tmp, "repo-other")
        self.assertIsNone(config.repo_of(self.good(), other / "notes"))

    def test_symlink_out_of_repo(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        link = self.repo / "link"
        os.symlink(outside, link)
        self.assertIsNone(config.repo_of(self.good(), link / "x.md"))


class FindGate(ConfigCase):
    def test_find_gate(self):
        cfg = self.good()
        self.assertEqual(config.find_gate(cfg, "slack", "C0TIDE"), GATE)
        self.assertIsNone(config.find_gate(cfg, "linear", "C0TIDE"))
        self.assertIsNone(config.find_gate(cfg, "slack", "C0BRIDGE"))


if __name__ == "__main__":
    unittest.main()
