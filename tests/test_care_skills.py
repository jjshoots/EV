"""The repo's own stash and regain skills around a compact (owner, 2026-12-03: "EV runs a
/pre-compact-stashaway before the compact. It shouldn't just do a raw compact at 300k.")."""
from ev import care, config, paths
from tests.test_cli import CliCase

STASH = "pre-compact-stashaway"
REGAIN = "get-up-to-speed"


class Skills(CliCase):
    def setUp(self) -> None:
        super().setUp()
        self.row = {"id": "p1", "repo": str(self.repo)}
        self.cfg = {**config.load(), "stash_skill": STASH, "regain_skill": REGAIN}

    def add_skill(self, name: str) -> None:
        folder = self.repo / ".claude" / "skills" / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text("---\nname: x\n---\nDo it.\n", encoding="utf-8")

    def test_the_compact_suggestion_names_the_skill_and_still_the_hand_off_and_next_action(self) -> None:
        self.add_skill(STASH)
        text = care._hint_text(self.row, self.cfg, 5000)
        self.assertIn(f"run the skill `{STASH}`", text)
        self.assertIn(f"/{STASH}", text)
        self.assertIn(str(paths.handoff("p1")), text)
        self.assertIn("`Next action:`", text)
        self.assertLess(text.index(STASH), text.index(str(paths.handoff("p1"))))

    def test_without_the_skill_folder_the_suggestion_names_no_skill(self) -> None:
        before = care._hint_text(self.row, {**self.cfg, "stash_skill": ""}, 5000)
        self.assertEqual(care._hint_text(self.row, self.cfg, 5000), before)
        self.assertNotIn(STASH, before)

    def test_the_regain_prompt_names_the_skill_only_when_the_repo_has_it(self) -> None:
        before = care._regain_prompt(self.row, {**self.cfg, "regain_skill": ""})
        self.assertEqual(care._regain_prompt(self.row, self.cfg), before)
        self.add_skill(REGAIN)
        prompt = care._regain_prompt(self.row, self.cfg)
        self.assertIn(f"run the skill `{REGAIN}`", prompt)
        self.assertIn(str(paths.handoff("p1")), prompt)

    def test_a_bad_skill_name_is_refused(self) -> None:
        self.init()
        for key in config.SKILL_FIELDS:
            self.assertEqual(config.load()[key], "")
            for bad in ("two words", "a/b", "../x", "/abs", ".hidden", "x" * 65, 3, None):
                problems = config.save({**config.load(), key: bad})
                self.assertTrue(any(p.startswith(f"{key}:") for p in problems), (key, bad, problems))
            self.assertEqual(config.save({**config.load(), key: "get-up-to-speed"}), [])

    def test_init_sets_the_skills(self) -> None:
        code, _, err = self.ev("init", "--repo", str(self.repo), "--no-slack-probe", "--stash-skill", STASH,
                               "--regain-skill", REGAIN)
        self.assertEqual(code, 0, err)
        cfg = config.load()
        self.assertEqual((cfg["stash_skill"], cfg["regain_skill"]), (STASH, REGAIN))
        code, _, err = self.ev("init", "--stash-skill", "a b", "--no-slack-probe")
        self.assertNotEqual(code, 0)
        self.assertIn("stash_skill:", err)
