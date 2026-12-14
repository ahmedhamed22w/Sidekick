"""Thin PyGithub wrapper. No local clone: everything goes through the API."""
from typing import Optional

from github import Auth, Github, GithubException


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
    def create_branch(self, name: str) -> str:
        sha = self.repo.get_branch(self.branch).commit.sha
        self.repo.create_git_ref(f"refs/heads/{name}", sha)
        return name
