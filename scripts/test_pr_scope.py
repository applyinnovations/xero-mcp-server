#!/usr/bin/env python3
"""Unit and contract tests for scripts/pr-scope.sh and .tekton/pull-request.yaml.

Stdlib only (uses `sh`, `git`, and optionally `yq` if present, with a stdlib
fallback for YAML verification via json/text assertions).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "pr-scope.sh"
PR_PIPELINE = REPO_ROOT / ".tekton" / "pull-request.yaml"


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        env=env,
        text=True,
        capture_output=True,
        check=check,
    )


def write_and_commit(repo: Path, files: dict[str, str], message: str) -> str:
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", message)
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def init_base_repo(tmp: Path) -> Path:
    repo = tmp / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    write_and_commit(
        repo,
        {
            "README.md": "# xero-mcp-server\n",
            "docs/guide.md": "Guide\n",
            "src/index.ts": "export const version = 1;\n",
            "src/helper.ts": "export const helper = () => true;\n",
            "package.json": '{"name": "xero-mcp-server"}\n',
        },
        "initial commit",
    )
    git(repo, "update-ref", "refs/remotes/origin/ci-base", "HEAD")
    return repo


class PrScopeScriptTest(unittest.TestCase):
    def run_scope(
        self,
        repo: Path,
        *,
        base: str = "refs/remotes/origin/ci-base",
        head: str = "HEAD",
        extra_args: list[str] | None = None,
    ) -> tuple[subprocess.CompletedProcess[str], bytes | None]:
        with tempfile.TemporaryDirectory() as out_dir:
            result_file = Path(out_dir) / "RUN_VERIFY"
            cmd = [
                "sh",
                str(SCRIPT),
                "--repo",
                str(repo),
                "--base",
                base,
                "--head",
                head,
                "--result",
                str(result_file),
            ]
            if extra_args:
                cmd.extend(extra_args)
            proc = subprocess.run(cmd, text=True, capture_output=True, check=False)
            raw = result_file.read_bytes() if result_file.exists() else None
            return proc, raw

    def assert_decision(
        self,
        repo: Path,
        expected: bytes,
        *,
        base: str = "refs/remotes/origin/ci-base",
        head: str = "HEAD",
    ) -> subprocess.CompletedProcess[str]:
        proc, raw = self.run_scope(repo, base=base, head=head)
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr!r} stdout={proc.stdout!r}")
        # Exact bytes with no trailing newline so Tekton `when` matches verbatim.
        self.assertEqual(raw, expected, f"stdout={proc.stdout!r} stderr={proc.stderr!r}")
        return proc

    def test_root_markdown_only_fast_skips(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = init_base_repo(Path(td))
            git(repo, "checkout", "-b", "pr-docs")
            write_and_commit(
                repo,
                {"README.md": "# Updated\n", "CHANGELOG.md": "## Unreleased\n"},
                "docs: update root markdown",
            )
            self.assert_decision(repo, b"false")

    def test_nested_docs_and_markdown_fast_skips(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = init_base_repo(Path(td))
            git(repo, "checkout", "-b", "pr-nested-docs")
            write_and_commit(
                repo,
                {
                    "docs/nested/architecture/diagram.svg": "<svg/>\n",
                    "docs/user guide.md": "Spaces in filename\n",
                    "src/auth/README.md": "Nested markdown\n",
                },
                "docs: add nested docs and markdown",
            )
            self.assert_decision(repo, b"false")

    def test_docs_rename_and_delete_fast_skips(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = init_base_repo(Path(td))
            git(repo, "checkout", "-b", "pr-docs-mv")
            git(repo, "mv", "docs/guide.md", "docs/new-guide.md")
            git(repo, "rm", "README.md")
            git(repo, "commit", "-m", "docs: move and remove docs")
            self.assert_decision(repo, b"false")

    def test_docs_only_pr_behind_main_code_changes_fast_skips(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = init_base_repo(Path(td))
            git(repo, "checkout", "-b", "pr-behind")
            write_and_commit(repo, {"docs/guide.md": "PR docs edit\n"}, "docs: edit guide")

            # Advance ci-base with a code change after the PR forked.
            git(repo, "checkout", "main")
            write_and_commit(repo, {"src/index.ts": "export const version = 2;\n"}, "feat: bump")
            git(repo, "update-ref", "refs/remotes/origin/ci-base", "HEAD")

            git(repo, "checkout", "pr-behind")
            self.assert_decision(repo, b"false")

    def test_mixed_docs_and_code_runs_verify(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = init_base_repo(Path(td))
            git(repo, "checkout", "-b", "pr-mixed")
            write_and_commit(
                repo,
                {
                    "README.md": "# Updated\n",
                    "docs/guide.md": "Updated\n",
                    "src/index.ts": "export const version = 2;\n",
                },
                "feat: code plus docs",
            )
            self.assert_decision(repo, b"true")

    def test_code_renamed_into_docs_runs_verify(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = init_base_repo(Path(td))
            git(repo, "checkout", "-b", "pr-rename-code-to-docs")
            git(repo, "mv", "src/helper.ts", "docs/helper.md")
            git(repo, "commit", "-m", "refactor: move code file into docs")
            self.assert_decision(repo, b"true")

    def test_code_renamed_into_root_markdown_runs_verify(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = init_base_repo(Path(td))
            git(repo, "checkout", "-b", "pr-rename-code-to-root-md")
            git(repo, "mv", "src/helper.ts", "HELPER.md")
            git(repo, "commit", "-m", "refactor: move code file into root markdown")
            self.assert_decision(repo, b"true")

    def test_docs_renamed_into_code_runs_verify(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = init_base_repo(Path(td))
            git(repo, "checkout", "-b", "pr-rename-docs-to-code")
            git(repo, "mv", "docs/guide.md", "src/guide.ts")
            git(repo, "commit", "-m", "feat: move docs file into src")
            self.assert_decision(repo, b"true")

    def test_lookalike_non_docs_paths_run_verify(self) -> None:
        non_docs_paths = [
            "docs.ts",
            "docs-helper/index.ts",
            "src/docs/helper.ts",
            "README.md.bak",
            "README.mdx",
            "foo.md/bar.ts",
            ".md",
            "src/.md",
            ".tekton/pull-request.yaml",
            "scripts/pr-scope.sh",
        ]
        with tempfile.TemporaryDirectory() as td:
            repo = init_base_repo(Path(td))
            for idx, rel in enumerate(non_docs_paths):
                with self.subTest(path=rel):
                    git(repo, "checkout", "-B", f"pr-lookalike-{idx}", "main")
                    write_and_commit(repo, {rel: "content\n"}, f"change {rel}")
                    self.assert_decision(repo, b"true")

    def test_uncertain_missing_base_ref_runs_verify(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = init_base_repo(Path(td))
            git(repo, "checkout", "-b", "pr-docs")
            write_and_commit(repo, {"README.md": "docs only\n"}, "docs: update")
            self.assert_decision(repo, b"true", base="refs/remotes/origin/missing")

    def test_uncertain_missing_head_ref_runs_verify(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = init_base_repo(Path(td))
            self.assert_decision(repo, b"true", head="refs/heads/does-not-exist")

    def test_uncertain_unrelated_histories_runs_verify(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = init_base_repo(Path(td))
            git(repo, "checkout", "--orphan", "orphan-pr")
            git(repo, "rm", "-rf", ".")
            write_and_commit(repo, {"README.md": "orphan\n"}, "docs: orphan commit")
            self.assert_decision(repo, b"true")

    def test_uncertain_multiple_merge_bases_runs_verify(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = init_base_repo(Path(td))
            # Create a criss-cross merge so merge-base --all returns 2 commits.
            git(repo, "checkout", "-b", "branch-a")
            a1 = write_and_commit(repo, {"docs/a.md": "a1\n"}, "docs: a1")
            git(repo, "checkout", "main")
            git(repo, "checkout", "-b", "branch-b")
            b1 = write_and_commit(repo, {"docs/b.md": "b1\n"}, "docs: b1")

            git(repo, "checkout", "branch-a")
            git(repo, "merge", "--no-ff", b1, "-m", "merge b1 into a")
            git(repo, "checkout", "branch-b")
            git(repo, "merge", "--no-ff", a1, "-m", "merge a1 into b")
            git(repo, "update-ref", "refs/remotes/origin/ci-base", "branch-b")

            git(repo, "checkout", "branch-a")
            write_and_commit(repo, {"README.md": "criss-cross\n"}, "docs: edit after criss-cross")
            self.assert_decision(repo, b"true")

    def test_uncertain_empty_diff_runs_verify(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = init_base_repo(Path(td))
            git(repo, "checkout", "-b", "pr-empty")
            git(repo, "commit", "--allow-empty", "-m", "ci: rerun checks")
            self.assert_decision(repo, b"true")

    def test_uncertain_non_git_directory_runs_verify(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            plain = Path(td) / "not-a-repo"
            plain.mkdir()
            self.assert_decision(plain, b"true")

    def test_uncertain_quoted_special_path_runs_verify(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = init_base_repo(Path(td))
            git(repo, "checkout", "-b", "pr-quoted")
            write_and_commit(repo, {'docs/weird"name.md': "quoted\n"}, "docs: quoted path")
            self.assert_decision(repo, b"true")

    def test_partial_blob_none_clone_offline_works_for_docs_and_code_rename(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            origin = root / "origin.git"
            git(root, "init", "--bare", str(origin))
            git(origin, "config", "uploadpack.allowFilter", "true")

            work = root / "work"
            git(root, "clone", str(origin), str(work))
            git(work, "checkout", "-b", "main")
            write_and_commit(
                work,
                {"README.md": "v1\n", "src/index.ts": "export const x = 1;\n"},
                "initial",
            )
            git(work, "push", "origin", "main")

            git(work, "checkout", "-b", "docs-only")
            write_and_commit(work, {"docs/note.md": "note\n"}, "docs: add note")
            docs_sha = git(work, "rev-parse", "HEAD").stdout.strip()
            git(work, "push", "origin", "docs-only")

            git(work, "checkout", "main")
            git(work, "checkout", "-b", "rename-code")
            (work / "docs").mkdir(parents=True, exist_ok=True)
            git(work, "mv", "src/index.ts", "docs/index.md")
            git(work, "commit", "-m", "rename code into docs")
            rename_sha = git(work, "rev-parse", "HEAD").stdout.strip()
            git(work, "push", "origin", "rename-code")

            for name, sha, expected in (
                ("docs", docs_sha, b"false"),
                ("rename", rename_sha, b"true"),
            ):
                with self.subTest(case=name):
                    clone_dir = root / f"partial-{name}"
                    git(
                        root,
                        "clone",
                        "--filter=blob:none",
                        "--no-tags",
                        f"file://{origin}",
                        str(clone_dir),
                    )
                    git(
                        clone_dir,
                        "fetch",
                        "--filter=blob:none",
                        "--no-tags",
                        "origin",
                        sha,
                        "+refs/heads/main:refs/remotes/origin/ci-base",
                    )
                    git(clone_dir, "checkout", "--detach", sha)
                    # Point origin at a nonexistent path so any lazy fetch fails immediately,
                    # while keeping refs/remotes/origin/ci-base intact (as in Tekton).
                    git(clone_dir, "remote", "set-url", "origin", str(root / "offline-missing.git"))
                    self.assert_decision(clone_dir, expected)

    def test_unknown_option_and_extra_args_fail_closed_exit_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = init_base_repo(Path(td))
            for bad_args in (["--unknown"], ["extra-positional"], ["--base"]):
                with self.subTest(args=bad_args):
                    proc, raw = self.run_scope(repo, extra_args=bad_args)
                    self.assertEqual(proc.returncode, 2, f"stdout={proc.stdout!r} stderr={proc.stderr!r}")
                    self.assertIsNone(raw)


class PullRequestPipelineContractTest(unittest.TestCase):
    def load_pipeline(self) -> dict:
        yq = shutil.which("yq")
        if yq:
            out = subprocess.check_output([yq, "-o=json", ".", str(PR_PIPELINE)], text=True)
            return json.loads(out)
        self.skipTest("yq is not installed")

    def test_pull_request_pipeline_preserves_required_check_isolation_and_zero_pvcs(self) -> None:
        doc = self.load_pipeline()
        meta = doc["metadata"]
        annotations = meta["annotations"]
        spec = doc["spec"]

        # Required GitHub status check stays `tekton-xlab / test-` with no PaC path skip.
        self.assertEqual(meta["generateName"], "test-")
        self.assertEqual(annotations["pipelinesascode.tekton.dev/cancel-in-progress"], "true")
        self.assertNotIn("pipelinesascode.tekton.dev/on-path-change", annotations)
        self.assertNotIn("pipelinesascode.tekton.dev/on-path-change-ignore", annotations)

        # Zero PR PVCs.
        for ws in spec.get("workspaces", []):
            self.assertNotIn("volumeClaimTemplate", ws)
            self.assertNotIn("persistentVolumeClaim", ws)

        tasks = {t["name"]: t for t in spec["pipelineSpec"]["tasks"]}
        self.assertEqual(set(tasks.keys()), {"secret-scan", "scope", "verify"})

        # Scope task: pod-local emptyDir, credential isolation in leading git-clone StepAction.
        scope = tasks["scope"]
        task_spec = scope["taskSpec"]
        volumes = {v["name"]: v for v in task_spec["volumes"]}
        self.assertIn("checkout", volumes)
        self.assertIn("emptyDir", volumes["checkout"])
        self.assertTrue(volumes["checkout"]["emptyDir"].get("sizeLimit"))

        steps = task_spec["steps"]
        self.assertEqual([s["name"] for s in steps], ["clone", "classify"])

        clone_step, classify_step = steps
        self.assertEqual(clone_step["ref"], {"name": "git-clone"})
        self.assertEqual(clone_step["workspaces"], [{"name": "basic-auth"}])
        clone_params = {p["name"]: p["value"] for p in clone_step["params"]}
        self.assertEqual(clone_params["depth"], "0")
        self.assertEqual(clone_params["objectFilter"], "blob:none")
        self.assertEqual(
            clone_params["additionalRefspecs"],
            "+refs/heads/main:refs/remotes/origin/ci-base",
        )

        # Classify step has no credentials, runs non-root with read-only rootfs & checkout.
        self.assertNotIn("workspaces", classify_step)
        sc = classify_step["securityContext"]
        self.assertFalse(sc["privileged"])
        self.assertFalse(sc["allowPrivilegeEscalation"])
        self.assertTrue(sc["runAsNonRoot"])
        self.assertTrue(sc["readOnlyRootFilesystem"])
        self.assertEqual(sc["capabilities"]["drop"], ["ALL"])
        self.assertNotIn("cpu", classify_step["computeResources"].get("limits", {}))
        checkout_mounts = [m for m in classify_step["volumeMounts"] if m["name"] == "checkout"]
        self.assertEqual(len(checkout_mounts), 1)
        self.assertTrue(checkout_mounts[0]["readOnly"])
        self.assertIn("scripts/pr-scope.sh", classify_step["script"])

        # Verify task gates on scope's RUN_VERIFY result.
        verify = tasks["verify"]
        self.assertEqual(
            verify["when"],
            [
                {
                    "input": "$(tasks.scope.results.RUN_VERIFY)",
                    "operator": "in",
                    "values": ["true"],
                }
            ],
        )


if __name__ == "__main__":
    unittest.main()
