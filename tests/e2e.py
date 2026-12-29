"""FT09。离线假 CLI 实收计数，参数为五区导出目录，省略时仅做工作树预演。"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pymupdf

from fakes import HERE, ROOT, auth, claude
from test_intake import doc, epub
from test_s02 import A, B, W


ZONES = {"程序区", "待办区", "办书区", "运行资料", "成品区"}
GUIDE = "先看这里.txt"
SOURCE = "The keeper guided a small boat into the harbour at dawn."
DRAFT = "清晨，守望者引着小船驶进港口。"
FIXED = "清晨，守灯人引小船进港。"
LOOK = A((1, ["The keeper guided a small"], [], 0))
COPY = W(B("body", 1, text=SOURCE))
WORDS = dict(book_title_zh="海港", author_zh="", headings=[], terms=[])
FAKE = HERE / "claude.cmd"


def store(file, value):
    file.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def read(file):
    return json.loads(file.read_text(encoding="utf-8"))


def fingerprint(root, exclude=None):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file() and (exclude is None or exclude not in p.parents)}


def stage(folder):
    for name in ZONES:
        (folder / name).mkdir(parents=True)
    for name in ("assets", "tools", "docs"):
        shutil.copytree(ROOT / name, folder / "程序区" / name,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name in ("README.md", "SKILL.md", "requirements.txt"):
        shutil.copy2(ROOT / name, folder / "程序区" / name)
    shutil.copy2(ROOT / GUIDE, folder)
    return folder


def run(source, work):
    assert {p.name for p in source.iterdir()} == ZONES | {GUIDE} and FAKE.is_file()
    assert (source / "程序区/requirements.txt").read_text("utf8").splitlines() == ["pymupdf", "pillow"]
    checksum = hashlib.sha256(json.dumps(fingerprint(source), sort_keys=True).encode()).hexdigest()
    print("五区逐文件摘要映射 SHA256", checksum, flush=True)
    root = work / "A B"
    shutil.copytree(source, root)
    program, home = root / "程序区", root / "运行资料"
    config = home / "config.json"
    assert not config.exists() and not (home / "安全.json").exists()
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT") if k in os.environ}
    env.update(FAKE_DIR=str(work), FAKE_PYTHON=sys.executable, TMP=str(work), TEMP=str(work),
               PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", PATH=str(HERE))
    store(work / "auth.json", auth())
    plans, report = [], []
    trace = work / "calls.jsonl"

    def execute(*args, replies=(), code=0):
        if args[0] != "init":
            cfg = read(config)
            assert cfg["exe"] == str(FAKE) and cfg["provider"] == "claude-cli" and not cfg["allow_paid_api"]
        plans.extend(claude(r) for r in replies)
        store(work / "plays.json", plans)
        proc = subprocess.run([sys.executable, "-B", str(program / "tools/run_book.py"), *args],
                              env=env, cwd=root, capture_output=True, encoding="utf-8", timeout=75)
        calls = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()] if trace.exists() else []
        entry = dict(command=" ".join(args), exit=proc.returncode, expected=len(replies),
                     received=len(calls) - len(plans) + len(replies), output=proc.stdout.strip())
        report.append(entry)
        store(work / "steps.json", report)
        print(json.dumps(entry, ensure_ascii=False), flush=True)
        assert proc.returncode == code, proc.stderr[-800:]
        assert len(calls) == len(plans) and all(c["name"] == "claude" for c in calls)
        return proc.stdout

    assert "初始化完成" in execute("init", "--first")
    cfg = read(config)
    cfg.update(provider="claude-cli", exe=str(FAKE), allow_paid_api=False, max_utilization=0.85)
    store(config, cfg)
    for ext in ("pdf", "epub"):
        name = f"a {ext}.{ext}"
        path = root / "待办区" / name
        pdf = ext == "pdf"
        if pdf:
            with pymupdf.open() as book:
                book.new_page().insert_text((50, 80), SOURCE)
                book.save(path)
        else:
            epub(path, {"a.xhtml": doc(f"<p>{SOURCE}</p>")})
        original = path.read_bytes()
        look = execute("look", name)
        for term in ("输入 Token", "输出 Token", "未知", "上限", "出机"):
            assert term in look
        trial = root / "成品区" / f"{path.stem}-试读版.html"
        final = root / "成品区" / f"{path.stem}.html"
        stop = execute("run", name, "--trial", "--limit", "1", replies=[LOOK if pdf else WORDS], code=3)
        for out in (look, stop):
            for key in ("通道", "heavy", "fast", "vision", "effort", "护栏", "上限", "--guide", "--ai-notes", "--review", "--gaps"):
                assert key in out
        if not pdf:
            assert "直接提取 请求 0" in look
        assert "请求" in stop and not trial.exists() and not final.exists()
        book = next(p.parent.parent for p in (root / "办书区").glob("*/办理/00_manifest.json")
                    if read(p)["source_name"] == name)
        assert {p.name for p in book.iterdir()} == {"办理", "缓存", "原件", "旧稿"}
        current = book / "办理"
        if pdf:
            execute("run", name, "--trial", "--limit", "2", replies=[COPY, WORDS], code=3)
        blocks = read(current / "底本.json")["blocks"]
        assert len(blocks) == 1 and blocks[0]["text"] == SOURCE
        identity = blocks[0]["id"]

        def translation(zh):
            return {"items": [{"id": identity, "zh": zh}]}

        execute("run", name, "--trial", replies=[translation(DRAFT)])
        previous = trial.read_bytes()
        assert DRAFT.encode() in previous and not final.exists()
        store(config, {**cfg, "max_utilization": 0.1})
        assert "额度" in execute("run", name, code=3)
        before = fingerprint(root, program)
        program.rename(work / ("old-" + ext))
        shutil.copytree(source / "程序区", program)
        assert before == fingerprint(root, program)
        assert "额度" in execute("run", name, code=3)
        print(ext, "升级前后程序区外文件逐字节一致，停车仍有效", flush=True)
        store(config, cfg)
        execute("run", name, replies=[WORDS])
        assert DRAFT.encode() in final.read_bytes() and trial.read_bytes() == previous
        execute("run", name, "--trial")
        old = final.read_bytes()
        execute("retranslate", name, "--at", identity, replies=[translation("拂晓，守望者引一艘小船进港。")])
        assert old != final.read_bytes()
        copies = list((book / "旧稿").glob("*/*.html"))
        assert any(p.read_bytes() == old for p in copies)
        if pdf:
            execute("fix-page", name, "1", replies=[LOOK, COPY])
        execute("term", name, "--set", "keeper=守灯人", replies=[translation(FIXED)])
        assert FIXED.encode() in final.read_bytes()
        cache = book / "缓存"
        assert bool(list(cache.iterdir())) == pdf
        before = fingerprint(root, cache)
        assert "清理完成" in execute("clean-cache", name)
        assert not list(cache.iterdir()) and before == fingerprint(root, cache)
        execute("render", name)
        assert bool(list(cache.iterdir())) == pdf
        assert FIXED.encode() in final.read_bytes() and trial.read_bytes() == previous
        assert original == path.read_bytes() == next((book / "原件").iterdir()).read_bytes()
        assert len([p for p in (book / "旧稿").iterdir() if p.is_dir()]) == 2 + int(pdf)
        assert not (book / "候选").exists()
        print(ext, "旧稿、试读、正式成品、原件及清缓存前后逐件核对通过", flush=True)
    assert fingerprint(program) == fingerprint(source / "程序区")
    assert len(list((root / "成品区").glob("*.html"))) == 4
    assert sum(r["received"] for r in report) == len(plans)
    print(f"PASS  命令 {len(report)}  假端实收 {len(plans)}  真实请求 0  付费 0")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("请勿使用 -O")
    base = ROOT / "work/e2e"
    base.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=base))
    print("证据", work.relative_to(ROOT), flush=True)
    source = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else stage(work / "draft")
    run(source, work)
