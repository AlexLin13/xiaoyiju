"""01 PDF：切成长边 1860px 的页图并记原文字层词数。"""
import io, re
from collections import Counter

import pymupdf
from PIL import Image

from contracts import bad_source as bad
from contracts import read_json, words, write_json
from s01_epub import epub_direct

LONG_SIDE, PNG_MAX = 1860, 900_000  # 八张页图转 base64 后仍在 CLI 的 10MB 管道上限内


def draw(doc, n, side):
    """有些残卷能读到页数，却把缺失的内容流画成白纸。警告须从取页前开始收集。"""
    pymupdf.TOOLS.reset_mupdf_warnings()
    page = doc[n - 1]
    zoom = side / max(page.rect.width, page.rect.height)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    warnings = pymupdf.TOOLS.mupdf_warnings()
    if re.search(r"truncated image|cannot load content stream|page may not be correct|"
                 r"non-page object|treating as end of file|premature end of data|cannot find object", warnings, re.I):
        raise bad(f"PDF 第 {n} 页内容不完整，不能当作空白页跳过，请重新获取完整文件")
    return page, pix


def stamps(doc, picks):
    """只滤去同一位置重复出现的短平台声明，整页出版说明与重复诗句保留。"""
    counts = Counter()
    for i in picks:
        counts.update({(round(x), round(y), text.strip()) for x, y, _, _, text, _, kind in doc[i].get_text("blocks")
                       if not kind and len(text) < 420 and re.search(
                           r"downloaded from|digitized by|scanned by|hathitrust|jstor|google books", text, re.I)})
    return {k for k, count in counts.items() if count >= 2}


def layer(page, repeated):
    text = "".join(t for x, y, _, _, t, _, kind in page.get_text("blocks")
                   if not kind and (round(x), round(y), t.strip()) not in repeated)
    return re.sub(r"[\ud800-\udfff]", "", text)


def survey_pdf(doc, picks, covered):
    if doc.is_repaired:
        for n in range(1, doc.page_count + 1):
            draw(doc, n, 100)
    repeated = stamps(doc, picks)
    return [(len(words(layer(doc[i], repeated))), covered(doc[i]) >= 0.8) for i in picks]


def pdf_pages(desk, source, wanted=None):
    index = desk.path("01_pages", "index.json")
    old = read_json(index) if index.exists() else {"mode": "pdf_pages", "pages": []}
    folder, pages = index.parent, {p["page"]: p for p in old["pages"]}
    changed = False
    folder.mkdir(parents=True, exist_ok=True)
    with pymupdf.open(source) as doc:
        total = doc.page_count
        numbers = wanted if wanted is not None else range(1, total + 1)
        todo = [n for n in numbers if n not in pages or not desk.path(pages[n]["img"]).is_file()]
        repeated = stamps(doc, (n - 1 for n in todo))
        for n in todo:
            page, pix = draw(doc, n, LONG_SIDE)
            data, name = pix.tobytes("png"), f"p{n:04d}.png"
            raw = layer(page, repeated)
            if len(data) > PNG_MAX:
                im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                for quality in (90, 80, 70, 60, 50):
                    buf = io.BytesIO()
                    im.save(buf, "WEBP", quality=quality)
                    data, name = buf.getvalue(), f"p{n:04d}.webp"
                    if len(data) <= PNG_MAX:
                        break
                else:
                    raise bad(f"第 {n} 页在最低画质下仍超过单页上限，请检查原件")
            image = desk.path("01_pages", name)
            image.parent.mkdir(exist_ok=True)
            temp = image.with_suffix(".tmp")
            temp.write_bytes(data)
            temp.replace(image)
            changed = True
            pages[n] = {"page": n, "img": f"01_pages/{name}", "w": pix.width, "h": pix.height,
                        "raw_word_count": len(words(raw)), "raw_text": raw}  # 原文字层只供程序核漏
    if old.get("total") == total and not changed:
        return old
    return write_json(index, {"mode": "pdf_pages", "total": total, "pages": sorted(pages.values(), key=lambda p: p["page"])})


def run(desk, source, manifest, wanted=None):
    if manifest["format"] == "epub":
        return epub_direct(desk, source)
    try:
        return pdf_pages(desk, source, wanted)
    except (RuntimeError, ValueError, ZeroDivisionError, pymupdf.mupdf.FzErrorBase) as exc:
        raise bad("这份 PDF 有页面画不出来，文件可能损坏。可以先用阅读器另存一份再试") from exc
