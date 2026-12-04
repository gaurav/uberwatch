"""A local clone of the repository, used only to tell which release each pull request went into.

GitHub's API can say when a pull request merged and when a release was published, but not
whether one commit is in the history of another, and that is the only reliable way to say which
release a pull request shipped in. Publish dates do not work: several of Babel's releases were
published on the same day, long after they were tagged. So `fetch` keeps a bare, blob-less clone
at data/<owner>/<repo>/git (commits and trees only, no file contents), and `build` asks it.

The clone is anonymous over HTTPS, so this works only for public repositories.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any


def clone_dir(base: Path) -> Path:
    """`base` is data/<owner>/<repo>."""
    return base / "git"


def sync_clone(repo: str, base: Path) -> Path | None:
    """Clone the repository, or bring an existing clone up to date: every branch and tag.

    If git is missing or the clone cannot be made or updated (a private repository, no network),
    say so and return None rather than raise: the issues and pull requests are already fetched by
    then, and `build` goes on without the release charts, or with an older clone's.
    """
    target = clone_dir(base)
    existed = (target / "HEAD").exists()
    try:
        if not existed:
            _log(f"  cloning https://github.com/{repo} (commits only) into {target}")
            _git(
                None,
                "clone",
                "--bare",
                "--filter=blob:none",
                "--quiet",
                f"https://github.com/{repo}.git",
                str(target),
            )
        # A bare clone maps branches straight onto refs/heads, so a plain fetch with --prune keeps
        # them in step, deleted branches included. --tags also moves a tag that was re-pointed.
        _git(
            target,
            "fetch",
            "--quiet",
            "--prune",
            "--prune-tags",
            "--tags",
            "--force",
            "origin",
            "+refs/heads/*:refs/heads/*",
        )
    except (OSError, RuntimeError) as exc:
        verb, consequence = ("update", "may be out of date") if existed else ("make", "will be left out")
        _log(f"  could not {verb} the clone, so the release charts {consequence}: {exc}")
        return None
    return target


@dataclass
class Membership:
    """Which release each merge commit first appeared in."""

    # Releases that could be placed, in release order: {tag, name, date, published, prerelease}.
    releases: list[dict[str, Any]] = field(default_factory=list)
    # merge commit oid -> the tag of the first release whose history holds it, or one of
    # UNRELEASED (on the default branch, in no release yet) or ELSEWHERE (on neither).
    of_commit: dict[str, str] = field(default_factory=dict)
    # Tags that look like version numbers (VERSION_TAG) but are not published GitHub releases,
    # so they are not counted: [{tag, date}].
    ignored_tags: list[dict[str, Any]] = field(default_factory=list)
    # Published releases whose tag is not in the clone (deleted, or never pushed).
    missing_tags: list[str] = field(default_factory=list)
    default_branch: str | None = None


# A tag that looks like a version number: an optional "v", then MAJOR.MINOR with an optional
# .PATCH (Babel's own releases have two parts, v1.18), an optional -prerelease and +build. Only
# such a tag is listed when it has no published release; anything else (a date, "nightly") is
# ignored, since a release that is needed will be noticed missing and made anyway.
VERSION_TAG = re.compile(r"^v?\d+\.\d+(\.\d+)?(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?$")

UNRELEASED = ":unreleased"
ELSEWHERE = ":elsewhere"


def release_membership(
    git_dir: Path,
    releases: list[dict[str, Any]],
    default_branch: str | None,
    merge_oids: list[str],
) -> Membership:
    """Give every merge commit the earliest release whose history contains it.

    A release is a published (non-draft) GitHub release; prereleases count. Releases are put in
    order by the date of the commit their tag points at, not by when they were published, since
    a release can be published long after it was tagged.
    """
    tags = _tags(git_dir)
    published = [r for r in releases if not r.get("isDraft")]
    released_tags = {r["tagName"] for r in published}
    result = Membership(default_branch=default_branch)
    result.missing_tags = sorted(r["tagName"] for r in published if r["tagName"] not in tags)
    placed = sorted(
        (r for r in published if r["tagName"] in tags),
        key=lambda r: (tags[r["tagName"]][1], r["tagName"]),
    )
    result.releases = [
        {
            "tag": r["tagName"],
            "name": r.get("name") or r["tagName"],
            "date": tags[r["tagName"]][1].isoformat(),
            "published": r.get("publishedAt"),
            "prerelease": bool(r.get("isPrerelease")),
        }
        for r in placed
    ]
    result.ignored_tags = [
        {"tag": tag, "date": date.isoformat()}
        for tag, (_, date) in sorted(tags.items(), key=lambda kv: kv[1][1])
        if tag not in released_tags and VERSION_TAG.search(tag)
    ]

    wanted = set(merge_oids)
    for release in placed:
        if not wanted:
            break
        history = set(_git(git_dir, "rev-list", tags[release["tagName"]][0]).split())
        for oid in wanted & history:
            result.of_commit[oid] = release["tagName"]
        wanted -= history
    on_default: set[str] = set()
    if wanted and default_branch and _has_ref(git_dir, f"refs/heads/{default_branch}"):
        on_default = set(_git(git_dir, "rev-list", f"refs/heads/{default_branch}").split())
    for oid in wanted:
        result.of_commit[oid] = UNRELEASED if oid in on_default else ELSEWHERE
    return result


def _tags(git_dir: Path) -> dict[str, tuple[str, datetime]]:
    """tag name -> (the commit it points at, that commit's committer date)."""
    # %(*objectname) is the commit behind an annotated tag; it is empty for a lightweight tag,
    # whose own objectname is the commit.
    out = _git(
        git_dir,
        "for-each-ref",
        "refs/tags",
        "--format=%(refname:strip=2)\t%(objectname)\t%(*objectname)\t%(objecttype)\t%(*objecttype)",
    )
    tags: dict[str, tuple[str, datetime]] = {}
    commits: dict[str, str] = {}
    for line in out.splitlines():
        name, oid, peeled, kind, peeled_kind = line.split("\t")
        commit = peeled if kind == "tag" else oid
        if (peeled_kind if kind == "tag" else kind) != "commit":
            continue  # a tag of a tree or blob is no release
        commits[name] = commit
    if not commits:
        return tags
    dates = _git(git_dir, "show", "-s", "--format=%H %cI", *sorted(set(commits.values())))
    when = {}
    for line in dates.splitlines():
        oid, _, iso = line.partition(" ")
        when[oid] = datetime.fromisoformat(iso)
    for name, commit in commits.items():
        tags[name] = (commit, when[commit])
    return tags


def _has_ref(git_dir: Path, ref: str) -> bool:
    return (
        subprocess.run(
            ["git", "-C", str(git_dir), "show-ref", "--verify", "--quiet", ref], check=False
        ).returncode
        == 0
    )


def _git(git_dir: Path | None, *args: str) -> str:
    command = ["git"] + (["-C", str(git_dir)] if git_dir else []) + list(args)
    # GIT_TERMINAL_PROMPT=0: a private or missing repository fails instead of asking for a password.
    result = subprocess.run(
        command, capture_output=True, text=True, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    )
    if result.returncode != 0:
        raise RuntimeError(f"{' '.join(command)} failed: {result.stderr.strip()}")
    return result.stdout


def _log(message: str) -> None:
    print(message, file=sys.stderr)
