"""Release membership, against a small real repository made with git in a temporary directory."""

import os
import subprocess

import pytest

from uberwatch import git, render
from uberwatch.config import RepoConfig
from uberwatch.git import ELSEWHERE, UNRELEASED, release_membership


class Repo:
    def __init__(self, path):
        self.path = path
        self.day = 0
        self.git("init", "--quiet", "--initial-branch=main")

    def git(self, *args):
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.org",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.org",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        if self.day:
            env["GIT_COMMITTER_DATE"] = env["GIT_AUTHOR_DATE"] = f"2024-01-{self.day:02d}T12:00:00Z"
        out = subprocess.run(["git", "-C", str(self.path), *args], env=env, capture_output=True, text=True)
        assert out.returncode == 0, out.stderr
        return out.stdout.strip()

    def commit(self, message):
        self.day += 1
        self.git("commit", "--quiet", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")


def release(tag, **extra):
    return {"tagName": tag, "name": tag, "publishedAt": "2024-06-01T00:00:00Z", "isPrerelease": False} | extra


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path)


def test_each_merge_goes_to_the_first_release_that_contains_it(repo):
    a = repo.commit("a")
    repo.git("tag", "v1.0")
    b = repo.commit("b")
    repo.git("tag", "-a", "v1.1", "-m", "annotated")  # annotated tags are peeled to their commit
    c = repo.commit("c")

    m = release_membership(repo.path, [release("v1.1"), release("v1.0")], "main", [a, b, c])

    assert [r["tag"] for r in m.releases] == ["v1.0", "v1.1"]  # by tag date, not list order
    assert m.of_commit == {a: "v1.0", b: "v1.1", c: UNRELEASED}


def test_release_order_follows_the_tagged_commit_not_publication(repo):
    a = repo.commit("a")
    repo.git("tag", "v2")
    b = repo.commit("b")
    repo.git("tag", "v3")
    # v3 was published before v2, as happens when old releases are published late.
    published = [
        release("v3", publishedAt="2024-02-01T00:00:00Z"),
        release("v2", publishedAt="2024-09-01T00:00:00Z"),
    ]

    m = release_membership(repo.path, published, "main", [a, b])

    assert [r["tag"] for r in m.releases] == ["v2", "v3"]
    assert m.of_commit == {a: "v2", b: "v3"}


def test_tags_without_a_release_are_listed_and_not_counted(repo):
    a = repo.commit("a")
    repo.git("tag", "v1.0")
    b = repo.commit("b")
    repo.git("tag", "v1.0.1")  # tagged, never released
    repo.git("tag", "nightly")  # these three do not look like versions
    repo.git("tag", "2025aug26")
    repo.git("tag", "v1")
    repo.git("tag", "v0.9.1-pre1")  # a prerelease and a bare number do
    repo.git("tag", "1.2.3+build.5")
    c = repo.commit("c")
    repo.git("tag", "v1.1")

    m = release_membership(repo.path, [release("v1.0"), release("v1.1")], "main", [a, b, c])

    assert sorted(t["tag"] for t in m.ignored_tags) == ["1.2.3+build.5", "v0.9.1-pre1", "v1.0.1"]
    assert m.of_commit[b] == "v1.1"


def test_drafts_do_not_count_and_missing_tags_are_reported(repo):
    a = repo.commit("a")
    repo.git("tag", "v1.0")
    releases = [release("v1.0", isDraft=True), release("v0-deleted")]

    m = release_membership(repo.path, releases, "main", [a])

    assert m.releases == [] and m.missing_tags == ["v0-deleted"]
    assert m.of_commit == {a: UNRELEASED}
    assert [t["tag"] for t in m.ignored_tags] == ["v1.0"]  # a draft is no release yet


def test_merges_into_a_side_branch(repo):
    repo.commit("a")
    repo.git("switch", "--quiet", "-c", "feature")
    side = repo.commit("merged into feature, which reached a release")
    repo.git("switch", "--quiet", "main")
    repo.git("merge", "--quiet", "--no-ff", "-m", "merge feature", "feature")
    repo.git("tag", "v1")
    repo.git("switch", "--quiet", "-c", "abandoned")
    stuck = repo.commit("merged into a branch that went nowhere")
    repo.git("switch", "--quiet", "main")

    m = release_membership(repo.path, [release("v1")], "main", [side, stuck])

    assert m.of_commit == {side: "v1", stuck: ELSEWHERE}


def test_a_clone_that_cannot_be_made_is_reported_not_raised(tmp_path, monkeypatch, capsys):
    def no_git(*args):
        raise FileNotFoundError("git")

    monkeypatch.setattr(git, "_git", no_git)
    assert git.sync_clone("o/private", tmp_path) is None
    assert "could not make the clone, so the release charts will be left out" in capsys.readouterr().err


def test_build_goes_on_without_release_charts_when_the_clone_is_unreadable(tmp_path, capsys):
    (tmp_path / "git").mkdir()
    (tmp_path / "git" / "HEAD").write_text("not a repository\n")
    meta = {"releases": [release("v1")], "defaultBranchRef": {"name": "main"}}
    config = RepoConfig()

    assert render._membership(tmp_path, meta, [], config) is None
    assert "no release charts" in capsys.readouterr().err
