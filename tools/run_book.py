"""单书命令。所有写操作在安装级文件锁内。"""
import unicodedata
import argparse, os, re, sys
from contextlib import contextmanager
from pathlib import Path

from contracts import ROOT, BadDelivery, SafeStop, NOTES_OFF, load_config, load_trans, needs_zh, read_json, utf8_console, write_json
try:
    import pymupdf, PIL.Image
except ModuleNotFoundError as exc:
    if exc.name not in ("pymupdf", "PIL", "PIL.Image"):
        raise
    print("缺少运行依赖，请在程序区执行 python -m pip install -r requirements.txt")
    sys.exit(2)
from desk import Desk
import doctor, inspect_book, revise, safety, s01_pages, s02_transcribe, s03_glossary, s04_translate, s05_notes, s06_render

@contextmanager
def only_one(book):
    """同一安装只许一个进程办，免得重复花钱。用系统文件锁，进程无论怎么死，锁都自动松开。"""
    with open(book / ".lock", "a+b") as f:
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (PermissionError, BlockingIOError):
            raise SafeStop("busy", "这本书正在另一个窗口里办，为免重复花额度，这边没有开工") from None
        try:
            yield
        finally:
            if os.name == "nt":
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)

def safe_title(title):
    title = unicodedata.normalize("NFC", title)
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", title)
    stem = " ".join(stem.split())[:64].strip(" .")
    if re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9¹²³]", stem.split(".")[0].rstrip(), re.I):
        stem = "_" + stem
    return stem

class Once(argparse.Action):
    """同一上限写两次不能让后一个值盖掉前面的零。"""
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            parser.error(f"{option_string} 重复，请只给一个上限")
        setattr(namespace, self.dest, values)

def parser():
    ap = argparse.ArgumentParser(description="小译局")
    subs = ap.add_subparsers(dest="action", required=True)
    group = subs.add_parser("init").add_mutually_exclusive_group(required=True)
    group.add_argument("--first", action="store_true")
    group.add_argument("--legacy")
    for action in ("look", "run", "doctor", "fix-page", "term", "retranslate", "render", "clean-cache"):
        sub = subs.add_parser(action, allow_abbrev=False)
        if action != "doctor":
            sub.add_argument("source")
        else:
            sub.add_argument("--real", action="store_true")
        if action in ("render", "clean-cache"):
            continue
        sub.add_argument("--limit", action=Once, type=int)
        sub.add_argument("--max-tokens", action=Once, type=int)
        sub.add_argument("--max-usd", action=Once, type=float)
        if action in ("run", "look"):
            sub.add_argument("--review", action="store_true")
        if action == "run":
            sub.add_argument("--trial", action="store_true")
            sub.add_argument("--gaps", action="store_true")
            sub.add_argument("--guide", action=argparse.BooleanOptionalAction)
            sub.add_argument("--ai-notes", action=argparse.BooleanOptionalAction)
        if action == "fix-page":
            sub.add_argument("page", type=int)
        if action == "term":
            sub.add_argument("--set", required=True)
        if action == "retranslate":
            pick = sub.add_mutually_exclusive_group(required=True)
            pick.add_argument("--at")
            pick.add_argument("--text")
    ap.set_defaults(at=None, text=None, set=None, page=None, trial=False, review=False, gaps=False)
    return ap

def publish(desk, root, source, manifest, trial):
    if not trial:
        for name in ("底本.json", "03_glossary.json", "05_notes/05_approved.json"):
            if not desk.path(name).is_file():
                raise SafeStop("incomplete", f"缺少 {name}，保留原成品")
    bottom = read_json(desk.path("底本.json"))
    blocks = bottom["blocks"]
    items = load_trans(desk, blocks)[0]
    if not trial and any(needs_zh(b) and b["id"] not in items for b in blocks):
        raise SafeStop("incomplete", "译文缺件，保留原成品")
    if any(b.get("fig_webp") and not desk.path(b["fig_webp"]).is_file() for b in blocks):
        raise SafeStop("incomplete", "缺少插图，保留原成品")
    mode = "trial" if trial else "full"
    record = manifest.setdefault("outputs", {}).get(mode, {})
    folder = root / "成品区"
    file = folder / record.get("name", "")
    if not file.is_file() or inspect_book.sha(file) != record["sha"]:
        stem = (safe_title(Path(manifest["source_name"]).stem) or "书")[:48] + ("-试读版" if trial else "")
        file = folder / (stem + ".html")
        n = 1
        while file.exists():
            n += 1
            file = folder / f"{stem}-{n}.html"
    s06_render.run(desk, source, file, trial=trial)
    manifest["outputs"][mode] = {"name": file.name, "sha": inspect_book.sha(file)}
    manifest[mode] = True
    write_json(desk.path("00_manifest.json"), manifest)
    print("成品区", file.name)

def report(cfg, args, manifest):
    print("开工配置小报 · 通道", cfg["provider"], "订阅护栏", cfg["max_utilization"],
          "次数 / Token / 美元上限", *(cfg[k] if cfg[k] is not None else "不限" for k in ("limit", "max_total_tokens", "max_cost_usd")))
    for name in ("heavy", "fast", "vision"):
        slot = cfg["slots"].get(name)
        effective = slot or cfg["slots"]["heavy"]
        print(name, effective["model"], "effort", effective.get("effort") or "默认", "" if slot else "沿用 heavy")
    trial = getattr(args, "trial", False)
    for k, label in zip(("review", "guide", "ai_notes", "gaps"), ("译校", "导读", "随文短注", "允许缺译")):
        flag = getattr(args, k, None)
        on = cfg["review"] if k == "review" else manifest.get(k, cfg.get(k)) if flag is None else flag
        print(label, "开" if on and not (trial and k in ("guide", "ai_notes")) else "关", "开启用 run --" + k.replace("_", "-"))

def process(args, root):
    action, home = args.action, root / "运行资料"
    if action == "init":
        if not args.first and not args.legacy:
            raise SafeStop("bad_source", "旧目录不能为空")
        safety.initialize(home, args.legacy)
        if not (home / "config.json").exists():
            write_json(home / "config.json", load_config(home))
        print("初始化完成")
        return
    cfg = safety.limits(load_config(home), args)
    cfg["review"] |= args.review
    if action == "look":
        if Path(args.source).name != args.source:
            raise SafeStop("bad_source", "请给待办区文件名")
        inspect_book.estimate(root / "待办区" / args.source, cfg)
        return report(cfg, args, {})
    if action == "doctor":
        if not args.real:
            print("仅检查配置，未发请求", cfg["provider"])
            return
        desk = Desk(home / "体检", cfg)
        desk.home = home
        return doctor.run(desk)
    if action != "run":
        entries = [p for p in (root / "办书区").iterdir() if p.is_dir() and
                   (p.name == args.source or (p / "办理/00_manifest.json").exists() and
                    read_json(p / "办理/00_manifest.json")["source_name"] == args.source)]
        if len(entries) != 1:
            raise SafeStop("bad_source", "请指定唯一的已办书目录名")
        args.source = entries[0].name
    book, manifest, source = inspect_book.accept(root, args.source)
    if action == "run":
        report(cfg, args, manifest)
    if action == "clean-cache":
        folder = book / "缓存"
        if folder.resolve() != folder.absolute() or not folder.resolve().is_relative_to(root.resolve()):
            raise SafeStop("bad_source", "缓存目录位置异常")
        for file in folder.iterdir():
            if re.fullmatch(r"p\d+\.(png|webp)", file.name) and file.is_file() and not file.is_symlink():
                file.unlink()
        print("页图缓存清理完成")
        return
    desk = Desk(book / "办理", cfg)
    journal = desk.path("修订.json")
    if action in ("run", "render") and journal.exists():
        raise SafeStop("incomplete", "有未完成的修订，请用原命令接着办")
    if action != "render":
        if manifest.get("provider", cfg["provider"]) != cfg["provider"]:
            raise SafeStop("guard", "通道变更，请改回原通道再续办")
        safety.recover(home)
        manifest["provider"] = cfg["provider"]
        write_json(desk.path("00_manifest.json"), manifest)
    if args.trial and manifest.get("full"):
        if args.review:
            raise SafeStop("bad_source", "正式本已完成，试读不能追加译校")
        print("正式本已完成，请直接阅读成品区的", manifest["outputs"]["full"]["name"])
        return
    pdf = manifest["format"] == "pdf"
    if action == "render":
        if not manifest.get("full"):
            raise SafeStop("incomplete", "请先完成全书")
        if pdf:
            s01_pages.run(desk, source, manifest)
        return publish(desk, root, source, manifest, False)
    index = s01_pages.run(desk, source, manifest, wanted=() if args.trial and pdf else None)
    if action == "run":
        if args.trial and desk.path("03_glossary.json").exists():
            raise SafeStop("incomplete", "正式通读已开始，请续办全书")
        if pdf:
            if args.trial:
                s02_transcribe.run(desk, index, 24, body_windows=2,
                                   render=lambda pages: s01_pages.run(desk, source, manifest, wanted=pages))
            else:
                s02_transcribe.run(desk, index)
        s03_glossary.run(desk, trial=args.trial)
        if not args.trial or not manifest.get("trial"):
            s04_translate.run(desk, max_batches=int(args.trial and not pdf), allow_gaps=args.gaps)
        if not args.trial:
            for key in ("guide", "ai_notes"):
                flag = getattr(args, key)
                desk.cfg[key] = manifest.get(key, cfg[key]) if flag is None else flag
                manifest[key] = desk.cfg[key]
            s05_notes.run(desk)
    else:
        revise.run(args, desk, root, manifest, index)
        if manifest.get("guide") or manifest.get("ai_notes"):
            print("原注疏已留在旧稿，修订本先不附 AI 注疏。要重新生成请明确开启。")
        manifest.update(guide=False, ai_notes=False)
        write_json(desk.path("05_notes/05_approved.json"), NOTES_OFF)
    publish(desk, root, source, manifest, args.trial)
    if journal.exists():
        journal.unlink()

def main(argv=None, root=None):
    args = parser().parse_args(argv)
    root = Path(root or ROOT.parent)
    try:
        with only_one(root / "运行资料"):
            process(args, root)
        return 0
    except BadDelivery as exc:
        print("停车，交件不合格，请核查后按原命令续办", exc.batch_id)
        return 4
    except SafeStop as exc:
        print("停车", exc)
        return 3
    except KeyboardInterrupt:
        print("已中止，请用原命令续办")
        return 3
    except Exception as exc:
        print("文件、配置或程序异常，已停下", type(exc).__name__)
        return 2

if __name__ == "__main__":
    utf8_console()
    sys.exit(main())
