"""探书：看清是什么书、有多长，建好书档。不用模型，不花额度。"""
import hashlib, re, shutil, unicodedata
from pathlib import Path

import pymupdf

from contracts import SafeStop, needs_zh, read_json, words, write_json
from contracts import bad_source as bad
from s01_epub import Book
from s01_pages import survey_pdf

BODY = {"epub": "EPUB 电子书，文字直接从原包提取，这一步不花额度",
        "pdf_digital": "排版软件直接生成的 PDF，自带可靠的文字层",
        "pdf_scan_ocr": "扫描件，带一层机器识别的文字；正文以页图为准重新抄录，旧文字只用来核对有没有漏",
        "pdf_scan_blank": "没有可用文字层的 PDF，全靠看页图抄录"}
SAMPLE, BLANK_PAGE_WORDS = 60, 300

UNSUPPORTED = "小译局只支持 PDF 和 EPUB。请先将文档导出为 PDF，或将照片按阅读顺序合并为一个 PDF，再放入待办区。转换后请检查页序、正文、插图和脚注。纯文字材料也可以转成 EPUB，减少读页用量。小译局不会自动转换或上传不支持的文件。"

def sniff(source):
    if source.suffix.lower() not in (".pdf", ".epub"):
        raise bad(UNSUPPORTED)
    if not source.exists():
        raise bad(f"找不到文件：{source.name}")
    if source.is_dir():
        raise bad(f"{source.name} 是文件夹，请给一个 PDF 或 EPUB 文件")
    with open(source, "rb") as f:
        head = f.read(1024)
    if not head:
        raise bad(f"{source.name} 是空文件，请重新获取一份")
    if b"%PDF-" in head and source.suffix.lower() == ".pdf":
        return "pdf"
    if head[:2] == b"PK" and source.suffix.lower() == ".epub":
        return "epub"
    raise bad(f"{source.name} 不是能读的 PDF 或 EPUB。" + ("文件可能损坏或没有下载完整，请重新获取一份" if source.suffix.lower() in (".pdf", ".epub") else "目前只认这两种格式，请先用别的工具转换"))

def covered(page):
    """最大的铺底图占页面几成。扫描件常把同一页拆成几层或几条，所以按不同位置的图累加。"""
    area = abs(page.rect.get_area()) or 1
    boxes = {tuple(round(v) for v in pymupdf.Rect(x["bbox"]) & page.rect) for x in page.get_image_info()}
    return min(1, sum(pymupdf.Rect(b).get_area() for b in boxes if not pymupdf.Rect(b).is_empty) / area)

def look_pdf(source):
    """返回 (页数, 体质, 估计词数)。长书均匀抽 60 页看。"""
    pymupdf.TOOLS.mupdf_display_errors(False)
    try:
        with pymupdf.open(source) as doc:
            if doc.needs_pass:
                raise bad("这份 PDF 设了打开密码，小译局不会去破解。请先用你自己的密码另存一份不带密码的，再拿来")
            total = doc.page_count
            if not total:
                raise bad("这份 PDF 里一页也没有，文件可能损坏，请重新获取一份")
            picks = sorted({n * total // min(total, SAMPLE) for n in range(min(total, SAMPLE))})
            seen = survey_pdf(doc, picks, covered)
    except (RuntimeError, ValueError, pymupdf.mupdf.FzErrorBase) as exc:
        if isinstance(exc, SafeStop):
            raise
        raise bad("这份 PDF 打不开，文件可能损坏或没有下载完整，请重新获取一份") from exc
    # 整页只有三五个词的，多半是网站盖的水印，不算文字层
    text = sum(n >= 20 for n, _ in seen) * 4 >= len(seen) or (len(seen) < 4 and any(n for n, _ in seen))
    body = "pdf_scan_blank" if not text else "pdf_scan_ocr" if sum(s for _, s in seen) * 2 > len(seen) else "pdf_digital"
    return total, body, BLANK_PAGE_WORDS * total if not text else sum(n for n, _ in seen) * total // len(seen)

def look_epub(source):
    """返回 (阅读资源数, 需译词数, 提醒数)。"""
    book = Book(source)
    blocks, alerts = book.write_out()
    count = sum(len(words(b["text"])) for b in blocks if needs_zh(b))
    if not count:
        raise bad("这份 EPUB 里没有可译的文字，多半整本都是图片。请换一份有文字的 EPUB，或换成 PDF")
    return len(book.names), count, len(alerts)

def slug_of(source, sha):
    stem = re.sub(r"[^\w\-]+", "_", unicodedata.normalize("NFC", source.stem)).strip("_-")[:24].strip("_-")
    return f"{stem or 'book'}-{sha[:12]}"

def estimate(source, cfg):
    kind = sniff(source)
    if kind == "pdf":
        total, body, count = look_pdf(source)
    else:
        total, count, _ = look_epub(source)
        body = "epub"
    print(source.name, BODY[body], total, "页或资源")
    caps = ["不限" if cfg[k] is None else str(cfg[k]) for k in ("limit", "max_total_tokens", "max_cost_usd")]
    print("通道", cfg["provider"], "次数、Token、美元上限", " / ".join(caps))

    def line(name, calls, inputs, outputs, material):
        print(f"{name} 请求 {calls}–{calls*2}，输入 Token {inputs}–{inputs*4}，输出 Token {outputs}–{outputs*4}，出机材料 {material}")

    if kind == "pdf":
        line("盲看", (total+7)//8, total*1400 + (total+7)//8*1600, total*80, "原页图")
        line("抄录", (total+1)//2, total*3800 + (total+1)//2*2200, count, "原页图及邻页")
    else:
        line("直接提取", 0, 0, 0, "无")
    line("通读", (count+4999)//5000, count + (count+4999)//5000*1200, count//20+1, "应译原文与暂译")
    line("翻译", (count+1499)//1500, count + (count+1499)//1500*1800, count, "原段、前文与定译")
    if cfg["review"]:
        line("译校", (count+1499)//1500, count*2 + (count+1499)//1500*1800, count//4, "原段及初译")
    print("粗估，未知项未计入：无文字层按每页约300词估算，冲突汇总、导读、短注、拆批重试、服务端图像折算差异。开启 --ai-notes 时会按章扫描候选并逐段写注，常额外增加数十次请求与较多前文输入，具体次数取决于选出的注点数。")

def sha(path):
    with path.open("rb") as f:
        h = hashlib.sha256()
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
        return h.hexdigest()

def accept(root, name):
    shelf = root / "办书区"
    if not name or Path(name).name != name or ":" in name:
        raise bad("请给待办区内的文件名或书目录名")
    found = [p for p in shelf.iterdir() if p.is_dir() and p.name == name]
    if found:
        book = found[0]
    else:
        source = root / "待办区" / name
        kind = sniff(source)
        key = sha(source)
        book = next((p for p in shelf.iterdir() if (p / "办理/00_manifest.json").is_file()
                     and read_json(p / "办理/00_manifest.json").get("source_sha256") == key), None)
        if book is None:
            book = shelf / slug_of(source, key)
            if book.exists():
                raise bad("书档短名已占用，请核对已有书档")
        if not (book / "办理/00_manifest.json").exists():
            if kind == "pdf":
                total, body, count = look_pdf(source)
            else:
                total, count, _ = look_epub(source)
                body = "epub"
            for folder in ("办理", "缓存", "原件", "旧稿"):
                (book / folder).mkdir(parents=True, exist_ok=True)
            copy = book / "原件" / ("source."+kind)
            if not copy.exists():
                with source.open("rb") as src, copy.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
            if sha(copy) != key:
                raise bad("原件核验失败")
            copy.chmod(0o444)
            write_json(book / "办理/00_manifest.json", dict(source_name=name, source_sha256=key,
                       format=kind, total_units=total, body_type=body))
    manifest = read_json(book / "办理/00_manifest.json")
    copy = book / "原件" / ("source."+manifest["format"])
    if sha(copy) != manifest["source_sha256"]:
        raise bad("原件副本已变，停止办理")
    return book, manifest, copy
