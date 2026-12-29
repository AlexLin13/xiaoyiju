"""单层修订。先留快照，再按明确目标更新，未完成时只接受原命令。"""
import shutil
from datetime import datetime

from contracts import SafeStop, digest, load_trans, needs_zh, read_json, write_json
from s03_glossary import hit
import s02_transcribe as pdf
import s04_translate as translate


def snapshot(desk, root, manifest):
    folder = desk.book.parent / "旧稿" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    shutil.copytree(desk.book, folder / "办理")
    for info in manifest.get("outputs", {}).values():
        file = root / "成品区" / info["name"]
        if file.is_file():
            shutil.copy2(file, folder)
    return folder


def targets(args, blocks, desk):
    if args.action == "term":
        src, sep, zh = args.set.partition("=")
        if not sep or not src.strip() or not zh.strip():
            raise SafeStop("bad_source", "请用 --set 原文=译名")
        return [b for b in blocks if hit(src.strip(), b["text"])]
    if args.text is not None and len(args.text.strip()) < 4:
        raise SafeStop("bad_source", "请摘录至少四个字")
    if args.at is not None:
        return [b for b in blocks if args.at == b["id"]]
    items = load_trans(desk, blocks)[0]
    text = args.text.strip()
    found = [b for b in blocks if text in b["text"] or text in items.get(b["id"], {}).get("zh", "")]
    if len(found) > 1:
        raise SafeStop("bad_source", "摘录重复，请用 --at 指定：" + "、".join(b["id"] for b in found))
    return found


def run(args, desk, root, manifest, index):
    journal = desk.path("修订.json")
    request = [args.action, args.at, args.text, args.set, args.page]
    bottom = desk.path("底本.json")
    read = lambda: [b for b in read_json(bottom)["blocks"] if needs_zh(b)]
    if journal.exists():
        info = read_json(journal)
        if request != info["request"]:
            raise SafeStop("incomplete", "请先用原修订命令续办")
    else:
        if not manifest.get("full"):
            raise SafeStop("incomplete", "请先完成全书")
        if args.action == "fix-page":
            if manifest["format"] != "pdf" or not 1 <= args.page <= manifest["total_units"]:
                raise SafeStop("bad_source", "回炉仅适用于有效 PDF 页")
            ids = None
        else:
            ids = [b["id"] for b in targets(args, read(), desk)]
            if not ids:
                raise SafeStop("bad_source", "没有匹配的段落")
        folder = snapshot(desk, root, manifest)
        info = write_json(journal, dict(request=request, stamp=folder.name, ids=ids))
    desk.cfg["revision"] = info["stamp"]
    if info["ids"] is None:
        first = args.page - (args.page - 1) % 2
        main = list(range(first, min(first+1, manifest["total_units"])+1))
        for alert in read_json(desk.path("02_source", "02_blocks.json"))["source_alerts"]:
            if alert["page"] in main and "上一窗未完" in alert["msg"]:
                desk.say(f"上一窗未完，可改回炉前一页（上一窗），用 fix-page 指定第 {first-1} 页")
                break
        backup = desk.book.parent / "旧稿" / info["stamp"] / "办理"
        if not info.get("started"):
            for path in [pdf.look_path(desk, n) for n in main] + [desk.path("02_source", pdf.window_name(k, main)) for k in ("draft", "win")]:
                if path.exists() and (backup / path.relative_to(desk.book)).exists():
                    path.unlink()
            write_json(journal, {**info, "started": True})
        old = {b["id"] for b in read_json(backup / "底本.json")["blocks"]}
        pdf.run(desk, index)
        info["ids"] = [b["id"] for b in read() if b["id"] not in old]
        write_json(journal, info)
    glossary = desk.path("03_glossary.json")
    names = read_json(glossary)
    if args.action == "term":
        src, zh = map(str.strip, args.set.split("=", 1))
        names["terms"] = [dict(src=src, zh=zh, note_en_once=False, fixed=True)] + [
            t for t in names["terms"] if t["src"].casefold() != src.casefold()]
        write_json(glossary, names)
    translate.run(desk, targets=set(info["ids"]))
    current = read()
    items = load_trans(desk, current)[0]
    names["headings"] = [dict(id=b["id"], en_sha=digest(b["text"]), zh=items[b["id"]]["zh"])
                         for b in current if b["kind"] == "heading" and b["id"] in items]
    write_json(glossary, names)
