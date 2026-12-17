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


class GitHubRepo:
    """Reads the base branch, writes only new files on a new branch.
    Not exercised against live GitHub in the offline tests."""

    def __init__(self, token, full_name, base="main"):
        from github import Auth, Github
        self.repo = Github(auth=Auth.Token(token)).get_repo(full_name)
        self.base = base
        self._tree = None
        self._ci = None

    def refresh(self):
        branch = self.repo.get_branch(self.base)
        self._sha = branch.commit.sha
        tree = self.repo.get_git_tree(self._sha, recursive=True)
        self._tree = {e.path for e in tree.tree if e.type == "blob"}
        runs = list(self.repo.get_commit(self._sha).get_check_runs())
        if not runs:
            self._ci = None
        else:
            self._ci = all(r.conclusion == "success" for r in runs)

    def _ensure(self):
        if self._tree is None:
            self.refresh()

    def read_file(self, path):
        self._ensure()
        if path not in self._tree:
            return None
        return self.repo.get_contents(path, ref=self.base).decoded_content.decode("utf-8")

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
        base_sha = self.repo.get_branch(self.base).commit.sha
        name, n = branch, 1
        while True:
            try:
                self.repo.get_branch(name)
                n += 1
                name = f"{branch}-{n}"
            except Exception:
                break
        self.repo.create_git_ref(ref=f"refs/heads/{name}", sha=base_sha)
        for path, content in files.items():   # create_file refuses to overwrite
            self.repo.create_file(path, message, content, branch=name)
        return name, f"https://github.com/{self.repo.full_name}/tree/{name}"

    def links(self, branch, paths):
        """Built from names we control, so a link can never be invented by a model."""
        root = f"https://github.com/{self.repo.full_name}"
        return {"branch": f"{root}/tree/{branch}",
                "compare": f"{root}/compare/{self.base}...{branch}",
                "files": {p: f"{root}/blob/{branch}/{p}" for p in paths}}
