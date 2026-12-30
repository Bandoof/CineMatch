"""Check the staged files and commit them only when every check passes.

A failed check ends with exit code 1 before git commit is called, so a shell that goes on after an
error cannot commit by mistake. Messages give the file and a count, never the text that was found.

python -m scripts.commit_checked --name NAME --email EMAIL --message-file FILE
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

from tests.test_protocol_v4 import RUN, id_lists

PRIVATE = re.compile(
    rf"[a-z]:[/\\]+users[/\\]|/home/\w|one[d]rive|app[d]ata|@g[m]ail|{re.escape(Path.home().name)}",
    re.IGNORECASE,
)
SECRET = re.compile(
    r"gh[p]_|github_[p]at_|hf_[a-z0-9]{20}|sk-[a-z0-9]{20}|-{5}BEGIN"
    r"|(?:token|password|secret|api_key)\s*[=:]\s*['\"][^'\"]{8,}",
    re.IGNORECASE,
)


def git(*arguments):
    return subprocess.run(["git", *arguments], capture_output=True, check=True).stdout


def id_findings(text, before):
    """Possible user ID lists. A number row already in the last commit of the file is not new."""
    rows = [match.group() for match in RUN.finditer(text)]
    known = {match.group() for match in RUN.finditer(before)}
    return [row for row in rows if row not in known] + id_lists(text)[len(rows) :]


def problems(blob, before):
    try:
        text = blob.decode("utf-8")
    except UnicodeDecodeError:
        return ["not text, check it by hand"]
    counts = {
        "CR line endings": blob.count(b"\r"),
        "possible user ID lists": len(id_findings(text, before)),
        "private paths or addresses": len(PRIVATE.findall(text)),
        "possible secrets": len(SECRET.findall(text)),
    }
    return [f"{name}: {count}" for name, count in counts.items() if count]


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--name", required=True, help="commit author")
    parser.add_argument("--email", required=True, help="commit author's address")
    parser.add_argument("--message-file", required=True)
    options = parser.parse_args(arguments)

    staged = git("diff", "--cached", "--name-only", "--no-renames", "-z").decode("utf-8")
    names = [name for name in staged.split("\0") if name]
    committed = set(git("ls-tree", "-r", "--name-only", "-z", "HEAD").decode("utf-8").split("\0"))
    failed = not names
    if not names:
        print("STOP: nothing is staged")
    for name in names:
        before = git("cat-file", "blob", f"HEAD:{name}") if name in committed else b""
        found = problems(git("cat-file", "blob", f":{name}"), before.decode("utf-8", "replace"))
        print(f"{'STOP' if found else 'ok':5}{name}{': ' if found else ''}{'; '.join(found)}")
        failed = failed or bool(found)
    if failed:
        print("Nothing was committed.")
        return 1

    author = ["-c", f"user.name={options.name}", "-c", f"user.email={options.email}"]
    print(git(*author, "var", "GIT_AUTHOR_IDENT").decode("utf-8").strip(), flush=True)
    return subprocess.run(["git", *author, "commit", "-F", options.message_file]).returncode


if __name__ == "__main__":
    sys.exit(main())
