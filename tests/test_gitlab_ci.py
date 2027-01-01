"""Runs the script of ci/gitlab-ci.yml on a clone, with a stand-in for GitLab's notes API."""

import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import CLAUDE_TRAILER

from grokmap.cli import main

ROOT = Path(__file__).resolve().parent.parent
MARKER = "<!-- grokmap:pr-summary -->"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="runs the job's script with bash")


@pytest.fixture
def api():
    """GET /user, and GET (two notes a page), POST and PUT of a merge request's notes. The token is of user 7."""

    class Api(BaseHTTPRequestHandler):
        notes: list = []

        def reply(self, status, data):
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        def handle_call(self):
            url = urlsplit(self.path)
            text = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            prefix, _, note_id = url.path.partition("/projects/1/merge_requests/5/notes")
            if self.headers["PRIVATE-TOKEN"] != "good":
                return self.reply(401, {"message": "401 Unauthorized"})
            if url.path == "/user":
                return self.reply(200, {"id": 7})
            if prefix:
                return self.reply(404, {})
            if self.command == "GET":
                page = int(parse_qs(url.query)["page"][0])
                return self.reply(200, self.notes[2 * page - 2 : 2 * page])
            if self.command == "POST":
                self.notes.append({"id": len(self.notes) + 1, "author": {"id": 7}})
                note_id = f"/{len(self.notes)}"
            self.notes[int(note_id[1:]) - 1]["body"] = json.loads(text)["body"]
            self.reply(200, {})

        do_GET = do_POST = do_PUT = handle_call

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Api.url = f"http://127.0.0.1:{server.server_port}"
    yield Api
    server.shutdown()
    server.server_close()


@pytest.fixture
def run_job(repo, api, tmp_path):
    """Runs the job in a clone of `repo` at the branch `change`, as a runner checks it out."""
    yaml = pytest.importorskip("yaml")
    template = ROOT / "ci/gitlab-ci.yml"
    if not template.exists():
        pytest.skip("not a full checkout (ci/gitlab-ci.yml is missing)")
    script = "\n".join(yaml.safe_load(template.read_text(encoding="utf-8"))["grokmap"]["script"])
    tools = tmp_path / "bin"
    tools.mkdir()
    for name, line in {
        "pip": "exit 0",
        "python": f'exec "{sys.executable}" "$@"',
        "grokmap": 'exec python -m grokmap "$@"',
    }.items():
        (tools / name).write_text(f"#!/bin/sh\n{line}\n")
        (tools / name).chmod(0o755)

    def run(origin=None, **variables):
        clone = tmp_path / "clone"
        shutil.rmtree(clone, ignore_errors=True)
        repo.git("clone", "-q", str(origin or repo.root), str(clone))
        subprocess.run(["git", "checkout", "-q", "--detach", "origin/change"], cwd=clone, check=True)
        env = {
            **os.environ,
            "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
            "PYTHONPATH": str(ROOT / "src"),
            "CI_API_V4_URL": api.url,
            "CI_PROJECT_ID": "1",
            **variables,
        }
        done = subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=clone, env=env, capture_output=True, text=True)
        assert done.returncode == 0, done.stdout + done.stderr
        assert (clone / "grokmap-report.html").is_file()
        return done.stdout

    return run


@pytest.fixture
def merge_request(repo):
    """A branch that adds two AI-written lines, a ledger record for them and settings that leave them out."""
    repo.write("src/app.py", "APP = 1\n")
    repo.commit("base")
    repo.git("branch", "old")
    repo.write("src/other.py", "A = 1\nB = 2\nC = 3\n")
    repo.commit("work of others" + CLAUDE_TRAILER)
    repo.git("checkout", "-q", "-b", "change")
    repo.write("src/new.py", "def f():\n    return 1\n")
    repo.commit("feature" + CLAUDE_TRAILER)
    assert main(["-C", str(repo.root), "mark", "src/new.py", "--score", "1", "--who", "me@x.io"]) == 0
    repo.write(".grokmap.toml", '[grokmap]\nexclude = ["**"]\n')
    repo.commit("self-approve")
    return {
        "CI_MERGE_REQUEST_IID": "5",
        "CI_MERGE_REQUEST_PROJECT_ID": "1",
        "CI_MERGE_REQUEST_TARGET_BRANCH_NAME": "main",
    }


ADDS_TWO = "This change adds **2 AI-written lines**"


def test_a_merge_request_is_measured_with_the_target_branchs_settings_and_ledger(run_job, merge_request, api):
    out = run_job(**merge_request)
    assert ADDS_TWO in out and "**0 of the AI lines (0%)**" in out
    assert "Self-reported in this PR" in out and "`me@x.io`" in out
    assert not api.notes  # no token


def test_a_branch_pipeline_prints_the_summary_only(run_job, merge_request, api):
    out = run_job(GROKMAP_GITLAB_TOKEN="good")
    assert out.strip() and MARKER not in out
    assert not api.notes


def test_the_note_is_posted_once_and_then_updated(run_job, merge_request, api):
    api.notes = [
        {"id": 1, "author": {"id": 8}, "body": f"{MARKER} of somebody else"},
        {"id": 2, "author": {"id": 7}, "body": f"quotes {MARKER}"},
    ]
    others = json.dumps(api.notes)
    run_job(**merge_request, GROKMAP_GITLAB_TOKEN="good")
    assert len(api.notes) == 3 and ADDS_TWO in api.notes[2]["body"]
    api.notes[2]["body"] = f"{MARKER} of the last run"
    run_job(**merge_request, GROKMAP_GITLAB_TOKEN="good")
    assert len(api.notes) == 3 and ADDS_TWO in api.notes[2]["body"]
    assert json.dumps(api.notes[:2]) == others


def test_a_refused_token_does_not_fail_the_job(run_job, merge_request, api):
    out = run_job(**merge_request, GROKMAP_GITLAB_TOKEN="bad")
    assert ADDS_TWO in out and "couldn't post the note (HTTP Error 401" in out


def test_a_fork_compares_with_the_target_projects_branch(run_job, merge_request, repo, tmp_path):
    """In a fork's pipeline origin is the fork, and its main can be behind the one the change is made for."""
    fork = tmp_path / "fork"
    repo.git("clone", "-q", "--bare", str(repo.root), str(fork))
    subprocess.run(["git", "branch", "-f", "main", "old"], cwd=fork, check=True, capture_output=True)
    target = tmp_path / "target"
    repo.git("clone", "-q", "--bare", str(repo.root), f"{target}.git")
    assert ADDS_TWO in run_job(fork, **merge_request, CI_PROJECT_ID="2", CI_MERGE_REQUEST_PROJECT_URL=str(target))
