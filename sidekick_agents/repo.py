"""Repository ports. FakeRepo is for tests and the demo; GitHubRepo uses PyGithub."""
from __future__ import annotations


class FakeRepo:
    def __init__(self, files=None, ci=None):
        self.files = dict(files or {})
        self.ci = dict(ci or {})   # test path -> True/False
        self.branches = {}

    def refresh(self):
        pass

    def read_file(self, path):
        return self.files.get(path)

    def file_exists(self, path):
        return path in self.files

    def list_files(self):
        return sorted(self.files)

    def tests_pass(self, path):
        return self.ci.get(path)

    def publish(self, branch, files, message):
        name, n = branch, 1
        while name in self.branches:
            n += 1
            name = f"{branch}-{n}"
        self.branches[name] = dict(files)
        return name, f"fake://branch/{name}"

    def links(self, branch, paths):
        return {"branch": f"fake://branch/{branch}", "compare": f"fake://compare/main...{branch}",
                "files": {p: f"fake://blob/{branch}/{p}" for p in paths}}


def ci_result(runs):
    """True / False / None (no result yet) from GitHub check runs.

    Uses the newest FINISHED run of each check (by name). A re-run that is still
    queued, for example because Sidekick just created a branch on the same commit,
    must not hide a result the commit already has, and is never "failing"."""
    latest = {}
    names = set()
    for r in runs:
        name = getattr(r, "name", "")
        names.add(name)
        if getattr(r, "status", "completed") != "completed":
            continue
        when = getattr(r, "completed_at", None) or getattr(r, "started_at", None)
        if name not in latest or (when is not None and (latest[name][0] is None or when > latest[name][0])):
            latest[name] = (when, r)
    if not names or set(latest) != names:      # some check has never finished on this commit
        return None
    return all(r.conclusion in GitHubRepo.OK_CONCLUSIONS for _, r in latest.values())


class GitHubRepo:
    """Reads the base branch, writes only new files on a new branch.
    Not exercised against live GitHub in the offline tests."""

    OK_CONCLUSIONS = {"success", "skipped", "neutral"}

    def __init__(self, token, full_name, base=None):
        from github import Auth, Github
        # No token: public repositories can still be read (GitHub allows fewer requests).
        client = Github(auth=Auth.Token(token)) if token else Github()
        self.repo = client.get_repo(full_name)
        self.base = base or self.repo.default_branch     # not every repo calls it "main"
        self._tree = None
        self._ci = None
        self._sha = None

    def refresh(self):
        branch = self.repo.get_branch(self.base)
        self._sha = branch.commit.sha
        tree = self.repo.get_git_tree(self._sha, recursive=True)
        self._tree = {e.path for e in tree.tree if e.type == "blob"}
        self._ci = ci_result(self.repo.get_commit(self._sha).get_check_runs())

    def _ensure(self):
        if self._tree is None:
            self.refresh()

    def read_file(self, path):
        self._ensure()
        if path not in self._tree:
            return None
        # Read the commit the tree came from, so files and CI always describe the same state.
        return self.repo.get_contents(path, ref=self._sha or self.base).decoded_content.decode("utf-8")

    def file_exists(self, path):
        self._ensure()
        return path in self._tree

    def list_files(self):
        self._ensure()
        return sorted(self._tree)

    def tests_pass(self, path):
        # GitHub reports one result for the whole suite, so this is coarse.
        self._ensure()
        return self._ci

    def publish(self, branch, files, message):
        from github import GithubException, UnknownObjectException
        base_sha = self.repo.get_branch(self.base).commit.sha
        name, n = branch, 1
        while True:
            try:
                self.repo.get_branch(name)
                n += 1
                name = f"{branch}-{n}"
            except UnknownObjectException:     # free name; any other error must surface
                break
        ref = self.repo.create_git_ref(ref=f"refs/heads/{name}", sha=base_sha)
        try:
            for path, content in files.items():   # create_file refuses to overwrite
                self.repo.create_file(path, message, content, branch=name)
        except GithubException:
            try:
                ref.delete()                       # never leave a half-written branch behind
            except GithubException:
                pass
            raise
        return name, f"https://github.com/{self.repo.full_name}/tree/{name}"

    def links(self, branch, paths):
        """Built from names we control, so a link can never be invented by a model."""
        root = f"https://github.com/{self.repo.full_name}"
        return {"branch": f"{root}/tree/{branch}",
                "compare": f"{root}/compare/{self.base}...{branch}",
                "files": {p: f"{root}/blob/{branch}/{p}" for p in paths}}


class LocalRepo:
    """A local git clone, for running Sidekick without GitHub (for example from VS Code).

    Reads the base branch's last commit through git (uncommitted edits are ignored),
    runs each tests_pass file with pytest for a real per-file result, and publishes
    new files to a NEW local branch with git plumbing: no checkout, no change to the
    working tree or the base branch, and nothing is pushed."""

    def __init__(self, path, base=None, test_timeout=120):
        import os
        self.path = os.path.abspath(path)
        if not os.path.isdir(os.path.join(self.path, ".git")):
            raise ValueError(f"{self.path} is not a git clone (no .git folder)")
        self.base = base or self._git("symbolic-ref", "--short", "HEAD").strip() or "main"
        self.test_timeout = test_timeout
        self._sha = None
        self._tree = None
        self._ci = {}

    def _git(self, *args, data=None, env=None):
        import os
        import subprocess
        full_env = dict(os.environ, **(env or {}))
        p = subprocess.run(["git", "-C", self.path, *args], input=data, env=full_env,
                           capture_output=True, timeout=60)
        if p.returncode != 0:
            raise RuntimeError(f"git {args[0]} failed: {p.stderr.decode('utf-8', 'replace').strip()[:300]}")
        return p.stdout.decode("utf-8", "replace")

    def refresh(self):
        sha = self._git("rev-parse", f"{self.base}^{{commit}}").strip()
        if sha != self._sha:
            self._ci = {}                         # test results belong to one commit
        self._sha = sha
        self._tree = set(self._git("ls-tree", "-r", "--name-only", "-z", sha).split("\0")) - {""}

    def _ensure(self):
        if self._tree is None:
            self.refresh()

    def read_file(self, path):
        self._ensure()
        if path not in self._tree:
            return None
        return self._git("show", f"{self._sha}:{path}")

    def file_exists(self, path):
        self._ensure()
        return path in self._tree

    def list_files(self):
        self._ensure()
        return sorted(self._tree)

    def tests_pass(self, path):
        """Runs that one test file against the base commit, in a temporary copy."""
        import subprocess
        import sys
        import tempfile
        from pathlib import Path
        self._ensure()
        if path not in self._tree:
            return None
        if path in self._ci:
            return self._ci[path]
        with tempfile.TemporaryDirectory() as root:
            for p in self._tree:
                if p.endswith((".py", ".ini", ".cfg", ".toml", ".txt", ".json", ".yaml", ".yml")):
                    f = Path(root) / p
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_text(self.read_file(p), encoding="utf-8")
            try:
                proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", path],
                                      cwd=root, capture_output=True, timeout=self.test_timeout)
                result = proc.returncode == 0
            except subprocess.TimeoutExpired:
                result = False
        self._ci[path] = result
        return result

    def publish(self, branch, files, message):
        import os
        import tempfile
        self.refresh()
        clash = [p for p in files if p in self._tree]
        if clash:
            raise RuntimeError(f"refusing to overwrite existing files: {clash}")
        existing = set(self._git("for-each-ref", "--format=%(refname:short)", "refs/heads/").split())
        name, n = branch, 1
        while name in existing:
            n += 1
            name = f"{branch}-{n}"
        who = {"GIT_AUTHOR_NAME": "Sidekick", "GIT_AUTHOR_EMAIL": "sidekick@localhost",
               "GIT_COMMITTER_NAME": "Sidekick", "GIT_COMMITTER_EMAIL": "sidekick@localhost"}
        fd, index = tempfile.mkstemp(prefix="sidekick-index-")
        os.close(fd)
        os.remove(index)                          # git creates the index itself
        try:
            env = dict(who, GIT_INDEX_FILE=index)
            self._git("read-tree", self._sha, env=env)
            for path, content in files.items():
                blob = self._git("hash-object", "-w", "--stdin", data=content.encode("utf-8")).strip()
                self._git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env)
            tree = self._git("write-tree", env=env).strip()
            commit = self._git("commit-tree", tree, "-p", self._sha, data=message.encode("utf-8"), env=env).strip()
            # The empty old value makes git refuse if the branch appeared in the meantime.
            self._git("update-ref", f"refs/heads/{name}", commit, "")
        finally:
            if os.path.exists(index):
                os.remove(index)
        return name, f"local branch {name} in {self.path}"

    def links(self, branch, paths):
        """Local clones have no web pages, so the 'links' are the exact git commands."""
        return {"branch": f"git -C \"{self.path}\" log {self.base}..{branch}",
                "compare": f"git -C \"{self.path}\" diff {self.base}...{branch}",
                "files": {p: f"git -C \"{self.path}\" show {branch}:{p}" for p in paths}}
