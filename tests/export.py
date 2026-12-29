"""FT10。先检查暂存区。冻结后从提交对象双导出到两个全新目录。"""
import hashlib
import io
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
WORK = BASE / "work"
PROG = "程序区"
GUIDE = "先看这里.txt"
ZONES = (PROG, "办书区", "运行资料", "待办区", "成品区")
CHECKS = {
    "local_path": r"(?i)(?:\b[A-Z]:[\\/]|/(?:Users|home)/[\w. -]+/)",
    "key": r"(?i)(?:sk-[\w-]{20,}|AKIA[A-Z0-9]{16}|BEGIN [A-Z ]*PRIVATE KEY|Bearer\s+[A-Za-z0-9_.-]{24,})",
    "service_id": r"(?i)\b(?:req|msg|thread|chatcmpl|sess|org|proj|resp)[_-][a-z0-9_-]{15,}",
    "identifier": r"(?i)\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b",
}


def git(root, *args):
    return subprocess.check_output(["git", "--no-optional-locks", "-c", "safe.directory=" + root.as_posix(),
                                    "-c", "core.quotePath=false", *args], cwd=root)


def archive(which):
    raw = git(BASE, "archive", "--format=zip", which)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        return {p.filename: z.read(p) for p in z.infolist() if not p.is_dir()}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def dump(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def samples():
    import pymupdf
    # 只在本机内存比对连续十二词，不导出原句。
    def texts():
        for file in (BASE.parent / "样书").glob("*.pdf"):
            with pymupdf.open(file) as pdf:
                for page in pdf:
                    yield page.get_text()
        for path in (BASE.parent / "样书/回放").rglob("02_blocks.json"):
            for b in json.loads(path.read_bytes())["blocks"]:
                yield b["text"]
        from s01_pages import Book
        for file in (BASE.parent / "样书").glob("*.epub"):
            for b in Book(file).write_out()[0]:
                yield b["text"]
    return {phrase for text in texts() for phrase in phrases(text)}


def phrases(text):
    words = re.findall(r"[^\W_]+", text.casefold())
    for i in range(len(words)-11):
        yield tuple(words[i:i+12])


def private_rules(lines):
    """普通行按子串，“词:”按整词，“正则:”按正则，都不分大小写。"""
    rules = []
    for line in map(str.strip, lines):
        if not line or line.startswith("#"):
            continue
        kind, _, rest = line.replace("：", ":", 1).partition(":")
        if kind == "词":
            line = rf"(?<![A-Za-z0-9_]){re.escape(rest.strip())}(?![A-Za-z0-9_])"
        else:
            line = rest.strip() if kind == "正则" else re.escape(line)
        rules.append(re.compile(line, re.I))
    assert rules and not any(r.search("") for r in rules)
    return rules


def scan(files):
    private = private_rules((Path.home() / ".private-words.txt").read_text(encoding="utf-8-sig").splitlines())
    known = samples()
    assert known
    for name, data in files.items():
        text = name + "\n" + data.decode("utf8", "replace")
        for key, pattern in CHECKS.items():
            if re.search(pattern, text):
                raise ValueError((name, key))
        if any(r.search(text) for r in private):
            raise ValueError((name, "private"))
        if any(p in known for p in phrases(text)):
            raise ValueError((name, "sample"))
    return dict(files=len(files), checks=list(CHECKS), private_rules=len(private), sample_12_word_windows=len(known),
                sample_matches=0, private_matches=0, sensitive_matches=0)


def package(files):
    content = {n: v for n,v in files.items() if n in ("requirements.txt", "README.md", "SKILL.md", "LICENSE", "docs/已知问题.md", "docs/附加许可.txt")
               or n.startswith("assets/") or n.startswith("tools/") and n.endswith(".py")}
    assert "LICENSE" in content and "docs/附加许可.txt" in content and "requirements.txt" in content and "tools/run_book.py" in content and "assets/template.html" in content
    manifest = {n: {"bytes": len(v), "sha256": sha(v)} for n,v in content.items()}
    digest = sha(dump(manifest))
    content["程序清单.json"] = dump({"files": manifest, "sha256": digest})
    return content, digest


def export(files, guide, root):
    root.mkdir(exist_ok=False)
    for zone in ZONES:
        (root / zone).mkdir()
    for n, data in files.items():
        path = root / PROG / n
        path.parent.mkdir(exist_ok=True, parents=True)
        with path.open("xb") as f:
            f.write(data)
    (root / GUIDE).write_bytes(guide)
    assert {p.name for p in root.iterdir()} == {*ZONES, GUIDE}
    actual = {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert actual == {GUIDE: guide, **{PROG+"/"+k:v for k,v in files.items()}}
    return sha(dump({n:sha(v) for n,v in actual.items()}))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("不要用 -O")
    sys.path.insert(0, str(BASE / "tools"))
    preflight = sys.argv[1:] == ["--staged"]
    if len(sys.argv) > 2 or (not preflight and len(sys.argv) == 2 and sys.argv[1].startswith("-")):
        raise SystemExit("用法：export.py [--staged | 输出目录]")
    assert git(BASE, "branch", "--show-current").strip() == b"main"
    tree = git(BASE, "write-tree" if preflight else "rev-parse", *([] if preflight else ["HEAD"])).decode().strip()
    files = archive(tree)
    program, digest = package(files)
    report = dict(object=tree, scan=scan(files), candidate_scan=scan(program), program_sha256=digest)
    if not preflight:
        assert not git(BASE, "status", "--porcelain")
        target = Path(sys.argv[1]) if len(sys.argv) == 2 else BASE.parents[1] / "成品区/xiaoyiju"
        from tempfile import TemporaryDirectory
        WORK.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=WORK) as first:
            a = export(program, files[GUIDE], Path(first) / "copy")
            b = export(program, files[GUIDE], target)
        assert a == b
        report.update(first=a, second=b, clean=True)
    print(dump(report).decode())
