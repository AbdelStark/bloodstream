"""Checks the links between the documents of this repository: files and headings."""

import os
import re
import subprocess
import sys

os.chdir(os.path.join(os.path.dirname(__file__), ".."))
files = subprocess.run(["git", "ls-files", "*.md"], capture_output=True, text=True, check=True).stdout.split()


def anchors(path):
    text = re.sub(r"```.*?```", "", open(path, encoding="utf-8").read(), flags=re.S)
    return {re.sub(r"[^\w\- ]", "", h.lower()).strip().replace(" ", "-") for h in re.findall(r"^#+ (.+)$", text, re.M)}


bad = 0
for f in files:
    text = re.sub(r"```.*?```", "", open(f, encoding="utf-8").read(), flags=re.S)
    for link in re.findall(r"\]\(([^)\s]+)\)", text):
        if re.match(r"[a-z]+:", link):
            continue
        path, _, anchor = link.partition("#")
        target = os.path.normpath(os.path.join(os.path.dirname(f), path)) if path else f
        if not os.path.exists(target) or (anchor and anchor not in anchors(target)):
            print(f"{f}: {link}")
            bad += 1
print(f"{len(files)} documents, {bad} broken links")
sys.exit(1 if bad else 0)
