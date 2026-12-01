"""Check the staged Git snapshot for common publication hazards without printing values."""
from io import BytesIO
from pathlib import PurePosixPath
import re
import subprocess
from xml.etree import ElementTree
from zipfile import ZipFile

RULES = {
    "private key": re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"),
    "model or GitHub token": re.compile(r"(?:sk-(?:proj-|svcacct-)?[\w-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    "AWS access identifier": re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    "private email": re.compile(r"\b[A-Za-z0-9._%+-]+@(?!example\.(?:com|org|invalid)\b|[^\s<>]+\.noreply\.github\.com\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    "personal phone or identity number": re.compile(r"(?<!\d)(?:1[3-9]\d{9}|[1-8]\d{5}(?:19|20)\d{9}[\dXx])(?!\d)"),
    "credential assignment": re.compile(
        r"(?im)^[ \t]*(?:export[ \t]+)?(?:[A-Z_]{0,48}API_KEY|PASSWORD|GITHUB_TOKEN|ACCESS_TOKEN)[ \t]*=[ \t]*['\"]?[^#'\s\"\$]{12,}"
    ),
}
EXCLUDED_DIRECTORIES = {".git", ".venv", "__pycache__", "logs", "uploads", "private_data", "secrets", ".secrets", "output", "artifacts"}
EXCLUDED_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".kdbx", ".log", ".jsonl", ".sqlite", ".db", ".zip", ".b64"}


def git(*args):
    return subprocess.check_output(["git", *args])


def check_text(path, data, findings):
    for name, pattern in RULES.items():
        if pattern.search(data):
            findings.append(f"{path}: {name}")


def check_docx(path, blob, findings):
    with ZipFile(BytesIO(blob)) as docx:
        if docx.testzip() is not None:
            findings.append(f"{path}: damaged document archive")
        for member in docx.namelist():
            if member.startswith(("customXml/", "word/embeddings/", "word/media/", "word/comments", "word/vba", "word/people", "docProps/thumbnail", "docProps/custom")):
                findings.append(f"{path}: embedded data or comments in {member}")
            if not member.endswith((".xml", ".rels")):
                continue
            root = ElementTree.fromstring(docx.read(member))
            if member in {"docProps/core.xml", "docProps/app.xml"} and len(root):
                findings.append(f"{path}: retained document properties in {member}")
            for node in root.iter():
                if node.get("TargetMode") == "External":
                    findings.append(f"{path}: external document relationship")
                if any(k.split("}")[-1] in {"author", "initials", "email", "userId"} for k in node.attrib):
                    findings.append(f"{path}: document identity attribute")
            check_text(path, "".join(root.itertext()), findings)


def main():
    findings = []
    entries = git("ls-files", "-z", "--stage").split(b"\0")
    count = 0
    for entry in filter(None, entries):
        mode_blob_stage, raw_path = entry.split(b"\t", 1)
        mode, blob_id, stage = mode_blob_stage.decode().split()
        path = PurePosixPath(raw_path.decode("utf-8"))
        count += 1
        if mode not in {"100644", "100755"} or stage != "0":
            findings.append(f"{path}: unexpected file type or merge stage")
            continue
        if (
            EXCLUDED_DIRECTORIES.intersection(path.parts[:-1])
            or path.suffix.lower() in EXCLUDED_SUFFIXES
            or (path.name.startswith(".env") and path.name != ".env.example")
            or path.name in {"secrets.toml", "credentials.json"}
        ):
            findings.append(f"{path}: local-only artifact")
            continue
        blob = git("cat-file", "blob", blob_id)
        if path.suffix.lower() == ".docx":
            check_docx(path, blob, findings)
        else:
            try:
                check_text(path, blob.decode("utf-8"), findings)
            except UnicodeDecodeError:
                findings.append(f"{path}: unreviewed binary")
    if findings:
        raise SystemExit("\n".join(findings))
    print(f"Public snapshot checks passed for {count} files.")


if __name__ == "__main__":
    main()
