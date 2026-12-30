"""The commit script stops with a failure code, and commits nothing, when a check fails."""

import json
import os
import subprocess
import sys

import pytest

from scripts import commit_checked
from src.data import ROOT

IDS = [str(number) for number in range(101, 106)]
AUTHOR = ["--name", "Test Author", "--email", "author@example.com"]


@pytest.fixture
def repo(tmp_path, monkeypatch):
    folder = tmp_path / "repo"
    folder.mkdir()
    monkeypatch.chdir(folder)
    git("init", "-q")
    stage("start.txt", "start\n")
    git("-c", "user.name=Start", "-c", "user.email=start@example.com", "commit", "-qm", "start")
    (tmp_path / "message.txt").write_text("Add a file\n", encoding="utf-8")
    return folder


def git(*arguments):
    command = ["git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false", *arguments]
    return subprocess.run(command, capture_output=True, check=True, text=True).stdout.strip()


def stage(name, content):
    with open(name, "wb") as file:
        file.write(content if isinstance(content, bytes) else content.encode("utf-8"))
    git("add", name)


def commit():
    return commit_checked.main([*AUTHOR, "--message-file", "../message.txt"])


def commits():
    return int(git("rev-list", "--count", "HEAD"))


@pytest.mark.parametrize(
    ("name", "content", "problem"),
    [
        ("row.py", f"users = [{', '.join(IDS)}]\n", "user ID"),
        ("keys.json", json.dumps({"x": dict.fromkeys(IDS, 0.1)}), "user ID"),
        ("lines.txt", "one\r\ntwo\r\n", "CR"),
        ("windows.md", "See C:" + "\\Users\\someone\\notes\n", "private path"),
        ("mail.md", "Write to someone@" + "gmail.com\n", "private path"),
        ("key.py", "tok" + "en = '0123456789abcdef'\n", "secret"),
        ("picture.png", b"\x89PNG\xff\x00", "not text"),
    ],
)
def test_a_failed_check_commits_nothing(repo, capsys, name, content, problem):
    stage("good.txt", "good\n")
    stage(name, content)

    assert commit() == 1

    assert commits() == 1
    assert set(git("diff", "--cached", "--name-only").split()) == {"good.txt", name}
    output = "".join(capsys.readouterr())
    assert name in output and problem in output
    assert IDS[0] not in output and "someone" not in output and "0123456789abcdef" not in output


def test_a_shell_sees_the_failure_code(repo):
    stage("row.txt", " ".join(IDS))
    command = [sys.executable, "-m", "scripts.commit_checked", *AUTHOR]
    result = subprocess.run(
        [*command, "--message-file", "../message.txt"],
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        capture_output=True,
    )
    assert result.returncode == 1
    assert commits() == 1


def test_clean_files_are_committed_with_the_given_author(repo):
    stage("good.txt", "good\n")
    assert commit() == 0
    assert commits() == 2
    assert (
        git("log", "-1", "--format=%an <%ae> %s") == "Test Author <author@example.com> Add a file"
    )


def test_a_number_row_already_in_the_last_commit_does_not_stop_a_new_one(repo):
    row = f"options = [{', '.join(IDS)}]\n"
    stage("page.py", row)
    git("-c", "user.name=Start", "-c", "user.email=start@example.com", "commit", "-qm", "page")
    stage("page.py", row + "title = 1\n")
    assert commit() == 0

    stage("page.py", row.replace("]", ", 106]"))
    assert commit() == 1
    assert commits() == 3


def test_nothing_staged_is_a_failure(repo, capsys):
    assert commit() == 1
    assert commits() == 1
    assert "nothing is staged" in "".join(capsys.readouterr())


def test_a_refusal_of_git_itself_is_passed_on(repo):
    stage("good.txt", "good\n")
    (repo.parent / "message.txt").write_text("", encoding="utf-8")
    assert commit() != 0
    assert commits() == 1
