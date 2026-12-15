"""Thin PyGithub wrapper. No local clone: everything goes through the API."""
import base64
import hashlib
from typing import Optional

from github import Auth, Github, GithubException, InputGitTreeElement

from .helper import Contract, DraftError, Review, check_scope, check_source


def blob_id(source: str) -> str:
    raw = source.encode("utf-8")
    return hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()


class GitHubRepo:
    def __init__(self, token: str, repo_name: str, branch: str = "main"):
        self.repo = Github(auth=Auth.Token(token)).get_repo(repo_name)
        self.branch = branch

    # --- read side (Monitor) ---
    def read_text(self, path: str) -> Optional[str]:
        try:
            item = self.repo.get_contents(path, ref=self.branch)
        except GithubException as e:
            if e.status == 404:
                return None
            raise
        if isinstance(item, list):  # a directory
            return ""
        return item.decoded_content.decode("utf-8", errors="replace")

    def ci_passed(self) -> Optional[bool]:
        runs = self.repo.get_workflow_runs(branch=self.branch, status="completed")
        for run in runs:
            return run.conclusion == "success"
        return None

    # --- write side (Helper, assisted mode only) ---
    def head(self) -> str:
        return self.repo.get_branch(self.branch).commit.sha

    def _exists(self, name: str) -> bool:
        try:
            self.repo.get_branch(name)
        except GithubException as exc:
            if exc.status == 404:
                return False
            raise
        return True

    def plan_branch(self, contract: Contract) -> None:
        check_scope(contract)
        if contract.branch == self.branch or self._exists(contract.branch):
            # Preserve earlier proposals, including empty branches from the old bot.
            contract.suffix = "-" + contract.id.rsplit("-", 1)[-1]

    def _snapshot(self, base):
        tree = self.repo.get_git_tree(base.tree.sha, recursive=True)
        if tree.truncated:
            raise DraftError("The repository tree was incomplete. No branch created.")
        return {e.path: e for e in tree.tree}

    def read_for_edit(self, contract: Contract, sha: str) -> dict[str, str]:
        check_scope(contract)
        entries = self._snapshot(self.repo.get_git_commit(sha))
        originals = {}
        budget = 12000
        for path in contract.files:
            item = entries.get(path)
            if not item or item.type != "blob" or item.mode not in ("100644", "100755"):
                raise DraftError(f"{path} must be a regular file on {self.branch}.")
            if item.size > budget:
                raise DraftError("Select smaller files (12 KB total per request).")
            blob = self.repo.get_git_blob(item.sha)
            try:
                source = base64.b64decode(blob.content).decode("utf-8")
            except (UnicodeError, ValueError) as exc:
                raise DraftError("Only UTF-8 source files are supported.") from exc
            if blob_id(source) != item.sha:
                raise DraftError("File content did not match the selected commit.")
            check_source(source.replace("\r\n", "\n"))
            if "\r\n" in source and "\n" in source.replace("\r\n", ""):
                raise DraftError("Mixed line endings. Normalize the file first.")
            budget -= item.size
            originals[path] = source
        return originals

    def ci_for_commit(self, branch, sha):
        runs = list(self.repo.get_workflow_runs(branch=branch, head_sha=sha, event="push"))
        matching = [r for r in runs if r.head_sha == sha and r.head_branch == branch]
        if not matching or any(r.status != "completed" for r in matching):
            return None
        return ", ".join(f"{r.name}: {r.conclusion}" for r in matching)[:1000]

    def publish(self, review: Review) -> str:
        contract = review.contract
        check_scope(contract)
        if set(review.files) != set(contract.files):
            raise DraftError("Draft no longer matches the approved filenames.")
        if self.head() != review.base_sha:
            raise DraftError("The base branch changed. Request a fresh preview.")
        if contract.branch == self.branch or self._exists(contract.branch):
            raise DraftError("The branch already exists. Check it before requesting another draft.")
        base = self.repo.get_git_commit(review.base_sha)
        snapshot = self._snapshot(base)
        entries = {path.casefold(): entry.type for path, entry in snapshot.items()}
        if set(review.originals) != (set(contract.files) if contract.editing else set()):
            raise DraftError("Review no longer matches the approved operation.")
        modes = {}
        for path in contract.files:
            if contract.editing:
                item = snapshot.get(path)
                if (not item or item.type != "blob" or item.mode not in ("100644", "100755")
                        or item.sha != blob_id(review.originals[path])):
                    raise DraftError("Original file changed or disappeared. Request a new diff.")
                modes[path] = item.mode
                continue
            parent = path.split("/")[0].casefold()
            if path.casefold() in entries or entries.get(parent, "tree") != "tree":
                raise DraftError(f"Cannot create {path} without editing an existing path.")
        # Create the branch last. A failure building the tree/commit cannot leave
        # an empty branch behind. There is no update-ref or force-push path.
        entries = [
            InputGitTreeElement(path=path, mode=modes.get(path, "100644"), type="blob", content=body)
            for path, body in review.files.items()
        ]
        tree = self.repo.create_git_tree(entries, base_tree=base.tree)
        message = ("Edit " + ", ".join(contract.files) if contract.editing
                   else f"Add proposed files for {contract.requirement}")
        commit = self.repo.create_git_commit(message, tree, [base])
        self.repo.create_git_ref(f"refs/heads/{contract.branch}", commit.sha)
        return commit.sha
