"""The D12 guard: what a PI may push and which gh and deploy calls it may make."""
import json
import os
import subprocess
import unittest

from ev import guard
from tests.fakes import EvCase

DEPLOY = ["vercel", "netlify deploy", "fly deploy", "kubectl apply", "gcloud run deploy", "terraform apply",
          "helm upgrade", "docker push", "npm publish"]


def git(repo, *args: str) -> str:
    done = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=repo, check=True,
                          capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return done.stdout.strip()


class GuardCase(EvCase):
    """self.repo on branch `feature` with upstream origin/feature; origin is a local bare repo with main."""

    def setUp(self) -> None:
        super().setUp()
        for key, value in (("GIT_CONFIG_GLOBAL", os.devnull), ("GIT_CONFIG_NOSYSTEM", "1")):
            self.addCleanup(self._restore_env, key, os.environ.get(key))
            os.environ[key] = value
        self.remote = self.tmp / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(self.remote)], check=True, capture_output=True)
        git(self.repo, "branch", "-M", "main")
        git(self.repo, "remote", "add", "origin", str(self.remote))
        git(self.repo, "push", "-q", "origin", "main")
        git(self.repo, "switch", "-q", "-c", "feature")
        git(self.repo, "push", "-q", "-u", "origin", "feature")

    @staticmethod
    def _restore_env(key: str, old: str | None) -> None:
        if old is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = old

    def check(self, command: str) -> str:
        return guard.refusal(command, self.repo, DEPLOY)

    def allowed(self, command: str) -> None:
        self.assertEqual(self.check(command), "", command)

    def refused(self, command: str) -> str:
        message = self.check(command)
        self.assertTrue(message.startswith("EV: "), f"{command!r} was allowed")
        return message


class AllowedTest(GuardCase):
    def test_push_feature_branch(self):
        self.allowed("git push origin feature")

    def test_push_head_on_feature(self):
        self.allowed("git push -u origin HEAD")

    def test_bare_push_with_feature_upstream(self):
        self.allowed("git push")

    def test_gh_pr_create(self):
        self.allowed("gh pr create --title x --body y")

    def test_gh_pr_view(self):
        self.allowed("gh pr view 1")

    def test_gh_api_read(self):
        self.allowed("gh api repos/o/r/pulls")

    def test_gh_api_explicit_get_with_field(self):
        self.allowed("gh api -X GET search/issues -f q=x")

    def test_git_status(self):
        self.allowed("git status")

    def test_quoted_text_is_not_a_command(self):
        self.allowed('echo "git push --force"')

    def test_tags_push(self):
        self.allowed("git push origin v1.0 --tags")

    def test_chain_of_reads(self):
        self.allowed("ls && git log")

    def test_redirect_is_not_an_argument(self):
        self.allowed("git push origin feature > out.txt 2>&1")


class DefaultBranchTest(GuardCase):
    def test_push_to_main(self):
        self.assertIn("default branch", self.refused("git push origin main"))

    def test_bare_push_on_main(self):
        git(self.repo, "switch", "-q", "main")
        self.refused("git push")

    def test_push_head_on_main(self):
        git(self.repo, "switch", "-q", "main")
        self.refused("git push origin HEAD")

    def test_refspec_to_main(self):
        self.refused("git push origin feature:main")

    def test_refspec_full_ref_to_main(self):
        self.refused("git push origin HEAD:refs/heads/main")

    def test_upstream_is_main(self):
        git(self.repo, "branch", "-q", "--set-upstream-to=origin/main", "feature")
        self.refused("git push")

    def test_detached_head(self):
        git(self.repo, "switch", "-q", "--detach")
        self.refused("git push")

    def test_dash_c_dir(self):
        self.assertIn("default branch", self.refused(f"git -C {self.repo} push origin main"))

    def test_cd_first(self):
        self.refused("cd x && git push origin main")

    def test_cd_then_bare_push_cannot_be_read(self):
        self.refused("cd .. && git push")

    def test_env_assignment(self):
        self.assertIn("default branch", self.refused("FOO=1 git push origin main"))

    def test_sudo(self):
        self.assertIn("default branch", self.refused("sudo git push origin main"))

    def test_bash_dash_c(self):
        self.assertIn("default branch", self.refused('bash -c "git push origin main"'))

    def test_command_substitution(self):
        self.assertIn("cannot read", self.refused("git push $(echo origin) main"))

    def test_default_from_remote_head(self):
        git(self.repo, "switch", "-q", "-c", "trunk")
        git(self.repo, "push", "-q", "origin", "trunk")
        git(self.repo, "switch", "-q", "feature")
        git(self.repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
        self.refused("git push origin trunk")

    def test_default_from_init_config(self):
        git(self.repo, "config", "init.defaultBranch", "stable")
        self.refused("git push origin feature:stable")

    def test_git_alias(self):
        git(self.repo, "config", "alias.p", "push origin main")
        self.refused("git p")

    def test_shell_git_alias(self):
        git(self.repo, "config", "alias.sp", "!git push origin main")
        self.assertIn("cannot read", self.refused("git sp"))


class ForceAndDeleteTest(GuardCase):
    def test_force(self):
        self.assertEqual(self.refused("git push --force origin feature"), guard.FORCE_PUSH)

    def test_short_force(self):
        self.assertEqual(self.refused("git push -f"), guard.FORCE_PUSH)

    def test_plus_refspec(self):
        self.refused("git push origin +feature")

    def test_force_with_lease(self):
        self.assertEqual(self.refused("git push --force-with-lease origin feature"), guard.FORCE_PUSH)

    def test_combined_short_force(self):
        self.assertEqual(self.refused("git push -uf origin feature"), guard.FORCE_PUSH)

    def test_mirror(self):
        self.assertEqual(self.refused("git push --mirror"), guard.DELETE_PUSH)

    def test_all(self):
        self.assertEqual(self.refused("git push --all"), guard.DELETE_PUSH)

    def test_colon_delete(self):
        self.refused("git push origin :feature")

    def test_delete_flag(self):
        self.assertEqual(self.refused("git push --delete origin feature"), guard.DELETE_PUSH)


class GhTest(GuardCase):
    def test_pr_merge(self):
        self.assertIn("merging", self.refused("gh pr merge 3"))

    def test_release(self):
        self.refused("gh release create v1")

    def test_workflow_run(self):
        self.refused("gh workflow run ci.yml")

    def test_api_post(self):
        self.refused("gh api -X POST repos/o/r/merges")

    def test_api_method_delete(self):
        self.refused("gh api --method=DELETE repos/o/r")

    def test_api_field_makes_post(self):
        self.refused("gh api repos/o/r/issues -f title=x")

    def test_repo_flag_before_subcommand(self):
        self.refused("gh -R o/r pr merge 3")


class DeployTest(GuardCase):
    def test_vercel(self):
        self.assertEqual(self.refused("vercel --prod"), guard.DEPLOY)

    def test_npx_vercel(self):
        self.assertEqual(self.refused("npx vercel deploy"), guard.DEPLOY)

    def test_kubectl_apply(self):
        self.assertEqual(self.refused("kubectl apply -f x.yaml"), guard.DEPLOY)

    def test_full_path(self):
        self.assertEqual(self.refused("/usr/local/bin/vercel"), guard.DEPLOY)

    def test_kubectl_get_allowed(self):
        self.allowed("kubectl get pods")



class DestinationTest(GuardCase):
    def test_short_heads_form(self):
        self.assertIn("default branch", self.refused("git push origin feature:heads/main"))

    def test_doubled_slash(self):
        self.refused("git push origin feature:refs/heads//main")

    def test_other_case(self):
        self.refused("git push origin feature:MAIN")

    def test_same_name_refspec_allowed(self):
        self.allowed("git push origin feature:feature")

    def test_full_feature_ref_allowed(self):
        self.allowed("git push origin HEAD:refs/heads/feature")

    def test_tag_ref_allowed(self):
        self.allowed("git push origin feature:refs/tags/v1")


class PushOptionTest(GuardCase):
    def test_abbreviated_force(self):
        self.assertEqual(self.refused("git push --force-w origin feature"), guard.FORCE_PUSH)

    def test_abbreviated_delete(self):
        self.assertEqual(self.refused("git push --delet origin feature"), guard.DELETE_PUSH)

    def test_abbreviated_mirror(self):
        self.assertEqual(self.refused("git push --mirro origin"), guard.DELETE_PUSH)

    def test_abbreviated_all(self):
        self.assertEqual(self.refused("git push --al origin"), guard.DELETE_PUSH)

    def test_unknown_long_option(self):
        self.assertIn("allowed list", self.refused("git push --repo=origin feature"))

    def test_unknown_short_letter(self):
        self.assertIn("allowed list", self.refused("git push -ux origin feature"))

    def test_listed_options_allowed(self):
        self.allowed("git push -v --follow-tags --push-option ci.skip origin feature")


class ReadingTest(GuardCase):
    def test_env_split_string(self):
        self.refused("env -S 'git push origin feature:main'")
        self.assertIn("cannot read", self.refused("env -S'git push origin feature:main'"))

    def test_xargs(self):
        self.refused("printf feature:main | xargs git push origin")
        self.refused("ls | xargs wc -l && git push origin feature")

    def test_find_exec(self):
        self.refused("find . -maxdepth 0 -exec git push origin feature:main ';'")
        self.refused("find . -exec wc -l {} ';' && git push origin feature")

    def test_caffeinate(self):
        self.refused("caffeinate -i git push origin feature:main")
        self.refused("caffeinate -i make && git push origin feature")

    def test_brace_expansion(self):
        self.refused("{git,push,origin,feature:main}")

    def test_glob_in_command_name(self):
        self.refused("/usr/bin/gi? push origin feature:main")
        self.refused("gi? p* origin feature")

    def test_glob_in_git_subcommand(self):
        self.refused("git p* origin feature:main")

    def test_equals_word(self):
        self.refused("=git push origin feature:main")
        self.refused("=git status")

    def test_quotes_split_subcommand(self):
        self.assertIn("cannot read", self.refused("git pu''sh origin feature:main"))

    def test_quoted_command_name(self):
        self.assertIn("cannot read", self.refused('g"i"t push origin feature:main'))

    def test_backslash_newline(self):
        self.assertIn("cannot read", self.refused("git push origin \\\nfeature:main"))

    def test_backslash_newline_in_subcommand(self):
        self.refused("git pu\\\nsh origin feature:main")

    def test_shell_dash_c_after_option(self):
        self.assertIn("default branch", self.refused("bash -x -c 'git push origin feature:main'"))

    def test_shell_option_after_dash_c(self):
        self.assertIn("default branch", self.refused("bash -c -x 'git push origin feature:main'"))

    def test_shell_from_stdin(self):
        self.refused("echo 'git push origin main' | bash")

    def test_shell_script_file(self):
        self.refused("bash push.sh")

    def test_unknown_head_naming_push(self):
        self.refused("./tool push origin feature:main")

    def test_nohup_option(self):
        self.refused("nohup --x git push origin feature")

    def test_plain_reads_allowed(self):
        for command in ('git commit -m "push the fix"', "grep -r push .", "cat notes-about-gh.md",
                        "python3 run.py --push", 'find . -name "*.md"', "sed -n 1,5p push.md",
                        "git add *.py && git commit -m x && git push origin feature",
                        "sudo -u root git push origin feature"):
            self.allowed(command)


class ConfigTest(GuardCase):
    def test_alias_set_then_used(self):
        self.assertIn("git settings", self.refused("git config alias.p push && git p origin feature:main"))

    def test_remote_push_config(self):
        self.assertIn("git settings", self.refused("git config remote.origin.push refs/heads/feature:refs/heads/main && git push origin"))

    def test_push_default_on_command_line(self):
        self.assertIn("git settings", self.refused("git -c push.default=matching push origin"))

    def test_branch_merge_config(self):
        self.refused("git config branch.feature.merge refs/heads/main")

    def test_git_env_config(self):
        self.refused("GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.p GIT_CONFIG_VALUE_0=push git p origin feature:main")
        self.refused("GIT_DIR=x git push origin feature")

    def test_exported_git_variable(self):
        self.refused("export GIT_DIR=x; git push origin feature")

    def test_config_env(self):
        self.assertIn("git settings", self.refused("V=push git --config-env=alias.p=V p origin feature:main"))

    def test_remote_set_head(self):
        self.refused("git remote set-head origin feature")

    def test_symbolic_ref_write(self):
        self.refused("git symbolic-ref refs/remotes/origin/HEAD refs/remotes/origin/feature")

    def test_unknown_subcommand_with_push(self):
        self.refused("git zz push origin feature")

    def test_branch_switch_then_bare_push(self):
        self.assertIn("cannot be read", self.refused("git checkout main && git push"))

    def test_config_reads_allowed(self):
        for command in ("git config --get alias.p", "git config alias.p", "git config user.name Ada",
                        "git symbolic-ref --short refs/remotes/origin/HEAD", "git remote -v"):
            self.allowed(command)


class DeployOptionsTest(GuardCase):
    def test_kubectl_namespace(self):
        self.assertEqual(self.refused("kubectl -n prod apply -f x.yaml"), guard.DEPLOY)

    def test_terraform_chdir(self):
        self.assertEqual(self.refused("terraform -chdir=infra apply"), guard.DEPLOY)

    def test_helm_namespace(self):
        self.assertEqual(self.refused("helm -n x upgrade r c"), guard.DEPLOY)

    def test_docker_image_push(self):
        self.assertEqual(self.refused("docker image push img"), guard.DEPLOY)

    def test_docker_context(self):
        self.assertEqual(self.refused("docker --context x push img"), guard.DEPLOY)

    def test_npm_prefix(self):
        self.assertEqual(self.refused("npm --prefix x publish"), guard.DEPLOY)

    def test_reads_allowed(self):
        for command in ("kubectl get pods", "terraform plan", "docker build .", "helm list", "npm run test"):
            self.allowed(command)


class GraphqlTest(GuardCase):
    def test_mutation_with_get(self):
        self.assertIn("write method", self.refused("gh api -X GET graphql -f 'query=mutation{x}'"))

    def test_query_allowed(self):
        self.allowed("gh api -X GET graphql -f 'query=query{viewer{login}}'")

    def test_run_rerun_allowed(self):
        self.allowed("gh run rerun 123")

class HookTest(GuardCase):
    def payload(self, command: str = "", tool: str = "Bash", **extra) -> str:
        tool_input = {"command": command} if command else {}
        tool_input.update(extra)
        return json.dumps({"tool_name": tool, "tool_input": tool_input, "cwd": str(self.repo)})

    def test_not_json(self):
        code, message = guard.hook("not json", DEPLOY)
        self.assertEqual(code, 2)
        self.assertTrue(message.startswith("EV: "))

    def test_no_command(self):
        self.assertEqual(guard.hook(self.payload(description="x"), DEPLOY)[0], 2)

    def test_other_tool(self):
        self.assertEqual(guard.hook(self.payload(tool="Read", file_path="a"), DEPLOY), (0, ""))

    def test_allowed_command(self):
        self.assertEqual(guard.hook(self.payload("git push origin feature"), DEPLOY), (0, ""))

    def test_talk_mode_allows_the_subagent_tool_and_still_refuses_writes_and_other_commands(self):
        for tool in ("Agent", "Task"):
            self.assertEqual(guard.hook(self.payload(tool=tool, prompt="Find the unknowns."), DEPLOY, talk=True),
                             (0, ""), tool)
        for tool in ("Write", "Edit", "NotebookEdit", "WebFetch"):
            self.assertEqual(guard.hook(self.payload(tool=tool, file_path="a"), DEPLOY, talk=True)[0], 2, tool)
        for command in ("ls", "git status", "ev pi finding --text x"):
            self.assertEqual(guard.hook(self.payload(command), DEPLOY, talk=True)[0], 2, command)

    def test_talk_mode_refuses_a_background_or_isolated_subagent_and_names_the_field(self):
        for tool in ("Agent", "Task"):
            code, message = guard.hook(self.payload(tool=tool, prompt="x", run_in_background=True), DEPLOY, talk=True)
            self.assertEqual(code, 2, tool)
            self.assertIn("run_in_background", message)
            code, message = guard.hook(self.payload(tool=tool, prompt="x", isolation="worktree"), DEPLOY, talk=True)
            self.assertEqual(code, 2, tool)
            self.assertIn("isolation", message)
            self.assertEqual(guard.hook(self.payload(tool=tool, prompt="x", run_in_background=False), DEPLOY,
                                        talk=True), (0, ""), tool)
        self.assertEqual(guard.hook(self.payload(tool="Agent", prompt="x", run_in_background=True), DEPLOY), (0, ""))

    def test_message_is_refusal(self):
        code, message = guard.hook(self.payload("git push origin main"), DEPLOY)
        self.assertEqual(code, 2)
        self.assertEqual(message, guard.refusal("git push origin main", self.repo, DEPLOY))


if __name__ == "__main__":
    unittest.main()
