"""Thin wrapper around the git CLI. No Qt imports here, so it is easy to test."""
from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass, field

from .i18n import tr

EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
_NOWIN = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
MAX_DIFF_BYTES = 2_000_000


class GitError(Exception):
    pass


@dataclass
class Ref:
    name: str          # short name, e.g. "main", "origin/main", "v1.0"
    kind: str          # "head" (current branch), "local", "remote", "tag"


@dataclass
class Commit:
    hash: str
    parents: list[str]
    author: str
    timestamp: int
    subject: str
    refs: list[Ref] = field(default_factory=list)

    @property
    def short(self) -> str:
        return self.hash[:8]


@dataclass
class BranchInfo:
    name: str          # short name
    kind: str          # "local" | "remote" | "tag"
    hash: str
    upstream: str = ""
    is_current: bool = False


@dataclass
class FileChange:
    path: str
    index: str         # status letter in index ('?' for untracked, ' ' none)
    worktree: str      # status letter in worktree
    orig: str = ""     # original path for renames

    @property
    def staged(self) -> bool:
        return self.index not in (" ", "?", "!")

    @property
    def unstaged(self) -> bool:
        return self.worktree != " "

    @property
    def conflicted(self) -> bool:
        return (self.index, self.worktree) in {
            ("U", "U"), ("A", "A"), ("D", "D"), ("A", "U"), ("U", "A"), ("D", "U"), ("U", "D"),
        }


class Git:
    def __init__(self, path: str):
        self.path = path

    # ------------------------------------------------------------------ core
    def run(self, *args: str, check: bool = True, input: str | None = None) -> str:
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_OPTIONAL_LOCKS"] = "0"
        env["GIT_EDITOR"] = "true"
        try:
            proc = subprocess.run(
                ["git", "-c", "core.quotepath=false", *args],
                cwd=self.path,
                capture_output=True,
                input=input.encode("utf-8") if input is not None else None,
                creationflags=_NOWIN,
                env=env,
            )
        except FileNotFoundError as exc:
            raise GitError(tr("git не найден в PATH")) from exc
        out = proc.stdout.decode("utf-8", errors="replace")
        err = proc.stderr.decode("utf-8", errors="replace")
        if check and proc.returncode != 0:
            raise GitError((err or out).strip() or tr('git {0} завершился с кодом {1}', ' '.join(args), proc.returncode))
        return out

    @staticmethod
    def toplevel(path: str) -> str | None:
        try:
            out = Git(path).run("rev-parse", "--show-toplevel", check=False).strip()
        except (GitError, OSError):
            return None
        return os.path.normpath(out) if out else None

    # ------------------------------------------------------------- repo state
    def has_commits(self) -> bool:
        return bool(self.run("rev-parse", "--verify", "-q", "HEAD", check=False).strip())

    def current_branch(self) -> str | None:
        out = self.run("symbolic-ref", "--short", "-q", "HEAD", check=False).strip()
        return out or None

    def head_hash(self) -> str:
        return self.run("rev-parse", "--verify", "-q", "HEAD", check=False).strip()

    def upstream(self) -> str:
        return self.run("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", check=False).strip()

    def ahead_behind(self) -> tuple[int, int]:
        """(ahead, behind) relative to the upstream; (0, 0) when there is none."""
        if not self.upstream():
            return 0, 0
        out = self.run("rev-list", "--left-right", "--count", "@{u}...HEAD", check=False).split()
        if len(out) != 2:
            return 0, 0
        behind, ahead = int(out[0]), int(out[1])
        return ahead, behind

    def remotes(self) -> list[str]:
        return [r for r in self.run("remote", check=False).split() if r]

    def is_merging(self) -> bool:
        return bool(self.run("rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).strip())

    # ------------------------------------------------------------------- log
    def log(self, limit: int = 5000) -> list[Commit]:
        fmt = "%H%x1f%P%x1f%an%x1f%at%x1f%D%x1f%s%x1e"
        out = self.run(
            "log", "--branches", "--remotes", "--tags", "HEAD",
            "--topo-order", "--decorate=full", f"--max-count={limit}", f"--pretty=format:{fmt}",
            check=False,
        )
        commits: list[Commit] = []
        for rec in out.split("\x1e"):
            rec = rec.strip("\n")
            if not rec:
                continue
            parts = rec.split("\x1f")
            if len(parts) < 6:
                continue
            h, parents, author, ts, deco, subject = parts[:6]
            commits.append(Commit(
                hash=h,
                parents=parents.split(),
                author=author,
                timestamp=int(ts or 0),
                subject=subject,
                refs=_parse_decorations(deco),
            ))
        return commits

    def branches(self) -> list[BranchInfo]:
        fmt = "%(refname)%1f%(objectname)%1f%(*objectname)%1f%(upstream:short)%1f%(HEAD)"
        out = self.run("for-each-ref", f"--format={fmt}", "refs/heads", "refs/remotes", "refs/tags", check=False)
        res: list[BranchInfo] = []
        for line in out.splitlines():
            p = line.split("\x1f")
            if len(p) < 5:
                continue
            ref, obj, deref, up, head = p[:5]
            if ref.startswith("refs/heads/"):
                res.append(BranchInfo(ref[11:], "local", obj, up, head == "*"))
            elif ref.startswith("refs/remotes/"):
                name = ref[13:]
                if name.endswith("/HEAD"):
                    continue
                res.append(BranchInfo(name, "remote", obj))
            elif ref.startswith("refs/tags/"):
                res.append(BranchInfo(ref[10:], "tag", deref or obj))
        return res

    # ---------------------------------------------------------------- status
    def status(self) -> list[FileChange]:
        out = self.run("status", "--porcelain=v1", "-z", "-uall", check=False)
        items = out.split("\0")
        res: list[FileChange] = []
        i = 0
        while i < len(items):
            e = items[i]
            i += 1
            if len(e) < 4:
                continue
            x, y, path = e[0], e[1], e[3:]
            orig = ""
            if x in "RC" or y in "RC":
                orig = items[i] if i < len(items) else ""
                i += 1
            res.append(FileChange(path=path, index=x, worktree=y, orig=orig))
        return res

    def diff_worktree(self, change: FileChange, staged: bool) -> str:
        if not staged and change.index == "?":
            out = self.run("diff", "--no-color", "--no-index", "--", os.devnull, change.path, check=False)
        elif staged:
            out = self.run("diff", "--no-color", "--cached", "--", change.path, check=False)
        else:
            out = self.run("diff", "--no-color", "--", change.path, check=False)
        return _cap(out)

    # --------------------------------------------------------- commit details
    def commit_info(self, h: str) -> dict:
        fmt = "%H%x1f%an%x1f%ae%x1f%aI%x1f%P%x1f%B"
        out = self.run("show", "-s", f"--format={fmt}", h)
        p = out.split("\x1f", 5)
        return {
            "hash": p[0].strip(), "author": p[1], "email": p[2], "date": p[3],
            "parents": p[4].split(), "message": p[5].strip() if len(p) > 5 else "",
        }

    def commit_files(self, h: str) -> list[tuple[str, str]]:
        base = self._base(h)
        out = self.run("diff", "--name-status", "-z", "-M", base, h, check=False)
        items = out.split("\0")
        res = []
        i = 0
        while i < len(items) and items[i]:
            st = items[i]
            i += 1
            if st[0] in "RC":
                old, new = items[i], items[i + 1]
                i += 2
                res.append((st[0], f"{old} → {new}" if old != new else new))
            else:
                res.append((st[0], items[i]))
                i += 1
        return res

    def commit_diff(self, h: str, path: str) -> str:
        base = self._base(h)
        if " → " in path:
            path = path.split(" → ", 1)[1]
        return _cap(self.run("diff", "--no-color", "-M", base, h, "--", path, check=False))

    def _base(self, h: str) -> str:
        parents = self.run("rev-list", "--parents", "-n", "1", h).split()[1:]
        return parents[0] if parents else EMPTY_TREE

    # -------------------------------------------------------------- mutations
    def stage(self, paths: list[str]) -> None:
        self.run("add", "-A", "--", *paths)

    def unstage(self, paths: list[str]) -> None:
        if self.has_commits():
            self.run("restore", "--staged", "--", *paths)
        else:
            self.run("rm", "--cached", "-r", "-q", "--", *paths)

    def discard(self, changes: list[FileChange]) -> None:
        tracked = [c.path for c in changes if c.index != "?"]
        untracked = [c.path for c in changes if c.index == "?"]
        if tracked:
            self.run("restore", "--", *tracked)
        if untracked:
            self.run("clean", "-f", "-q", "--", *untracked)

    def commit(self, message: str, amend: bool = False) -> None:
        args = ["commit", "-F", "-"]
        if amend:
            args.append("--amend")
        self.run(*args, input=message)

    def push(self) -> str:
        branch = self.current_branch()
        if not branch:
            raise GitError(tr("Нельзя сделать push из detached HEAD — сначала создайте ветку."))
        if self.upstream():
            return self.run("push", "--progress")
        remotes = self.remotes()
        if not remotes:
            raise GitError(tr("У репозитория нет удалённых (remote). Добавьте: git remote add origin <url>"))
        remote = "origin" if "origin" in remotes else remotes[0]
        return self.run("push", "--progress", "-u", remote, branch)

    def pull(self) -> str:
        return self.run("pull", "--no-edit")

    def fetch(self) -> str:
        return self.run("fetch", "--all", "--prune")

    def checkout(self, name: str) -> None:
        self.run("checkout", name)

    def checkout_remote(self, remote_ref: str) -> None:
        local = remote_ref.split("/", 1)[1]
        existing = {b.name for b in self.branches() if b.kind == "local"}
        if local in existing:
            self.run("checkout", local)
        else:
            self.run("checkout", "--track", remote_ref)

    def create_branch(self, name: str, start: str = "HEAD", checkout: bool = True) -> None:
        if checkout:
            self.run("checkout", "-b", name, start)
        else:
            self.run("branch", name, start)

    def delete_branch(self, name: str, force: bool = False) -> None:
        self.run("branch", "-D" if force else "-d", name)

    def merge(self, name: str) -> str:
        return self.run("merge", "--no-edit", name)

    def merge_abort(self) -> None:
        self.run("merge", "--abort")


def _cap(text: str) -> str:
    if len(text.encode("utf-8", errors="ignore")) > MAX_DIFF_BYTES:
        return text[:MAX_DIFF_BYTES] + tr("\n\n… diff обрезан (слишком большой) …")
    return text


def _parse_decorations(deco: str) -> list[Ref]:
    refs: list[Ref] = []
    for part in [p.strip() for p in deco.split(",") if p.strip()]:
        if part.startswith("HEAD -> "):
            name = part[8:]
            if name.startswith("refs/heads/"):
                refs.append(Ref(name[11:], "head"))
            continue
        if part == "HEAD":
            refs.append(Ref("HEAD", "head"))
        elif part.startswith("tag: refs/tags/"):
            refs.append(Ref(part[15:], "tag"))
        elif part.startswith("refs/heads/"):
            refs.append(Ref(part[11:], "local"))
        elif part.startswith("refs/remotes/"):
            name = part[13:]
            if not name.endswith("/HEAD"):
                refs.append(Ref(name, "remote"))
    return refs
