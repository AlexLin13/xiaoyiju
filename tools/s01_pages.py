"""01 切页底账。PDF 切成长边 1860px 的页图并记原文字层词数；EPUB 不用模型，直接从原包提出全书文字、插图与原注。"""
import base64, hashlib, html, io, posixpath, re, unicodedata, warnings, zipfile, zlib
from bisect import bisect_right
from collections import Counter
from html.parser import HTMLParser
from itertools import islice, takewhile
from urllib.parse import unquote, urlsplit

import pymupdf
from PIL import Image

from contracts import MARK, SafeStop, read_json, words, write_json
from s02_transcribe import unpaired

LONG_SIDE, PNG_MAX = 1860, 900_000  # 八张页图转 base64 后仍在 CLI 的 10MB 管道上限内
TEXT_MAX, IMAGE_MAX, BOOK_MAX = 32 << 20, 64 << 20, 1 << 30  # EPUB 是不可信输入，解压到多大为止
DEPTH = 400

BLOCK = set("address article aside blockquote body caption center dd details dialog div dl dt fieldset figcaption figure footer form h1 h2 h3 h4 h5 h6 "
            "header hgroup hr html legend li main menu nav ol p pre section summary table tbody tfoot thead tr ul".split())
VOID = set("area base br col embed hr img input link meta param source track wbr".split())
MUTE = {"head", "script", "style", "rp", "iframe"}
LOST = {"audio": "音频", "video": "视频", "iframe": "内嵌网页", "embed": "内嵌对象", "canvas": "动态画布", "math": "数学公式", "svg": "矢量图"}
PUB = {"copyright-page", "colophon", "imprint", "toc", "toc-brief", "landmarks", "page-list", "index", "loi", "lot", "loa", "lov"}
FRONT = {"titlepage", "halftitlepage", "dedication"}
NOTE, NOTES = {"footnote", "endnote", "rearnote"}, {"footnotes", "endnotes", "rearnotes"}
NOTEISH = re.compile(r"foot_?-?note|end_?-?note|rear_?-?note|note_?-?ref|fn_?-?ref|(?<![a-z])(?:fn|en|note|ftn|anmerkung|nota)(?![a-z])", re.I)
LABEL = re.compile(r"(?:(?:foot|end)?notes?|fn|n|注|註|原注)?\d{1,4}[a-z]?|[a-z]{1,2}|[ivxlc]{1,8}|(?:foot|end)?note|注|註|原注|[*†‡§‖¶#]{1,4}", re.I)
PAGE_NO = re.compile(r"[\[({]?\s*(?:pg|page|p)?\.?\s*(?:\d{1,4}|[ivxlc]{1,8})\s*[\])}]?", re.I)
GO_BACK = re.compile(r"\W*(?:go |jump )?(?:back|return|retour|zurück|volver)\b.{0,24}", re.I)
SUP, SUB = str.maketrans("0123456789+-−", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻"), str.maketrans("0123456789+-−", "₀₁₂₃₄₅₆₇₈₉₊₋₋")
INVISIBLE = {c: None for c in [*range(9), *range(14, 32), 0xAD, 0x200B, 0x2060, 0xFEFF]}  # 控制字符另作拼装记号，原文里的先清掉
ON, OFF, BACK, PIC = "\x01", "\x02", "\x03", "\x04"


def bad(text):
    return SafeStop("bad_source", text)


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


class Node:
    """标签及其在文字流里的位置：first、last 为所跨文字块的序号，off 为起点在块内的片段序号。inherit 里的属性向下传。"""
    inherit = ("mute", "pre", "level", "caption", "figure", "meta", "front", "note", "notes", "ordered", "link", "sup", "sub", "rt", "pg", "svg", "box")

    def __init__(self, tag, attrs, up, first=0, off=0):
        self.tag, self.attrs, self.up, self.first, self.off, self.last = tag, attrs, up, first, off, None
        self.text, self.drawn = "", False
        for k in self.inherit:
            setattr(self, k, getattr(up, k, None))
        self.sem = set(re.sub(r"\bdoc-", "", " ".join(v for k, v in attrs.items() if k == "role" or k.endswith(":type"))).lower().split())
        self.href = attrs.get("href") or attrs.get("xlink:href") or ""
        if tag in MUTE or (self.svg and tag in ("title", "desc", "metadata")):
            self.mute = True
        if tag[:1] == "h" and tag[1:] in "123456" and len(tag) == 2:
            self.level = int(tag[1])
        small = tag in ("a", "span", "small") and attrs.get("class", "")
        raised = small and re.search(r"(?<![a-z])sup(er(script)?)?(?![a-z])", small, re.I)
        for k, on in (("pre", tag == "pre"), ("caption", tag == "figcaption"), ("figure", tag == "figure"), ("sup", tag == "sup" or raised), ("sub", tag == "sub"), ("rt", tag == "rt"), ("svg", tag == "svg"),
                      ("link", tag == "a" and self.href), ("meta", tag == "nav" or self.sem & PUB or "pg-boilerplate" in attrs.get("class", "").split()), ("front", self.sem & FRONT), ("note", self.sem & NOTE), ("notes", self.sem & NOTES)):
            if on:
                setattr(self, k, self)
        if tag in ("ol", "ul"):
            self.ordered = tag == "ol"
        # 夹在文中的纸书页码：要么有语义标记，要么类名和内容都像
        if "pagebreak" in self.sem or (small and re.search(r"page-?_?(num|no|break)", small, re.I)):
            self.pg = self
        self.block = tag in BLOCK or self.note is self
        if self.block:
            self.box = self  # 最近的块级标签

    def key(self):
        return self.attrs.get("id") or self.attrs.get("xml:id") or self.attrs.get("name") or ""

    def chain(self):
        node = self
        while node:
            yield node
            node = node.up


class Page(HTMLParser):
    """把一个 XHTML 读成顺序的文字块，每块是 (文字或 None, 所在标签) 的片段表，None 为插图。
    只在块级标签的边界断开，所以不论标签怎样嵌套、有没有写错，每个字都恰好落进一块。不展开自定义实体，也就没有实体膨胀。"""
    def __init__(self, text, cuts=()):
        super().__init__(convert_charrefs=True)
        self.cuts, self.blocks, self.runs, self.ids, self.links, self.odd = cuts, [], [], {}, [], []
        self.meta, self.metas = False, set()
        self.root = self.top = Node("", {}, None)
        self.depth, self.open, self.body = 0, Counter(), self.root
        self.feed(text)
        self.close()
        while self.top is not self.root:
            self.pop()
        self.flush()
        self.root.last = len(self.blocks)
        self.solid = [any(t and t.strip() for t, _ in b) for b in self.blocks]

    def flush(self):
        if any(t is None or t.strip() for t, _ in self.runs):
            self.blocks.append(self.runs)
        self.runs = []

    def pop(self):
        node = self.top
        if node.block:
            self.flush()
        self.close_node(node)
        self.open[node.tag] -= 1
        self.top, self.depth = node.up, self.depth - 1

    def close_node(self, node):
        if node.tag == "q" and not node.mute:
            self.runs.append(("”", node))
        if node.link is node:
            self.runs.append(("", node))  # 空链接也占一席，注号可能是样式表画出来的
        if node.tag == "svg" and not node.drawn:
            self.odd.append((node, len(self.blocks)))
        node.last = len(self.blocks)

    def handle_starttag(self, tag, attrs, closed=False):
        tag, attrs = tag.rpartition(":")[2], {k: v or "" for k, v in attrs}
        if tag == "body":
            while self.top.up and self.top.tag != "html":
                self.pop()
        elif tag == "p" and self.top.box and self.top.box.tag == "p":  # 老书常不写 </p>
            self.handle_endtag("p")
        node = Node(tag, attrs, self.top)
        if node.block or (node.key() and node.key() in self.cuts):
            self.flush()
        if tag in ("td", "th") and any((t or "").strip() for t, _ in self.runs):
            self.runs.append((" | ", node))
        node.first, node.off = len(self.blocks), len(self.runs)
        for k in ("id", "xml:id") + (("name",) if tag == "a" else ()):
            if attrs.get(k):
                self.ids.setdefault(attrs[k], node)
        if node.link is node:
            self.links.append(node)
        if tag == "body":
            self.body = node
        if tag == "br":
            self.runs.append((" ", node))
        elif tag == "q" and not node.mute:
            self.runs.append(("“", node))
        elif tag in ("img", "image") or (tag == "object" and attrs.get("type", "").startswith("image/")):
            self.runs.append((None, node))
            if node.svg:
                node.svg.drawn = True
        elif tag in LOST and tag != "svg":
            self.odd.append((node, len(self.blocks)))
        if closed or tag in VOID:
            self.close_node(node)
        elif self.depth < DEPTH:
            self.top, self.depth = node, self.depth + 1
            self.open[tag] += 1

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs, closed=True)

    def handle_endtag(self, tag):
        tag = tag.rpartition(":")[2]
        if self.open[tag] > 0:
            while self.top.tag != tag:
                self.pop()
            self.pop()

    def handle_data(self, data):
        top, data = self.top, data.translate(INVISIBLE)
        if top.mute:
            return
        for n in {top.link, top.pg} - {None}:
            n.text += data
        if top.rt and data.strip():
            data = f"({data.strip()})"
        for i, part in enumerate(re.split(r"\n[ \t\r]*\n\s*", data) if top.pre else [data]):
            if i:
                self.flush()
            self.runs.append((part, top))

    def unknown_decl(self, data):
        if data.startswith("CDATA["):
            self.handle_data(data[6:])


class Tags(HTMLParser):
    """只收标签和属性，读 container、opf、encryption 用。"""
    def __init__(self, text):
        super().__init__()
        self.all = []
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.all.append((tag.rpartition(":")[2], {k: v or "" for k, v in attrs}))

    def get(self, tag):
        return [a for t, a in self.all if t == tag]


class Package:
    """EPUB 原包。只在包内按名字取内容，从不按包里的路径往外写文件。"""
    def __init__(self, source):
        self.spent, self.alerts = 0, []
        try:
            self.zip = zipfile.ZipFile(source)
        except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError):
            raise bad("这份 EPUB 打不开，文件可能损坏或没有下载完整，请重新获取一份") from None
        infos = self.zip.infolist()
        if sum(i.file_size for i in infos) > 2 * BOOK_MAX or len(infos) > 50_000:
            raise bad("这份 EPUB 解压后大得不正常，为安全起见没有打开")
        for info in infos:
            path = unquote(info.filename).replace("\\", "/")
            if path.startswith("/") or ":" in path or ".." in path.split("/"):
                raise bad("EPUB 包内路径越界")
            if info.file_size > 1024 * max(1, info.compress_size):
                raise bad("EPUB 压缩比异常")
        self.exact = {i.filename.replace("\\", "/"): i for i in infos}
        if len(self.exact) != len(infos):
            raise bad("EPUB 包内部存在重名资源")
        self.loose = {self.fold(n): n for n in self.exact}
        box = self.find("", "META-INF/container.xml")
        roots = [r["full-path"] for r in Tags(self.text(box)).get("rootfile") if r.get("full-path", "").lower().endswith(".opf")] if box else []
        self.opf = next(filter(None, (self.find("", r) for r in roots)), None) or next((n for n in self.exact if n.lower().endswith(".opf")), None)
        if not self.opf:
            raise bad("这份文件里没有电子书的目录信息，可能不是完整的 EPUB")
        self.locked = self.find_locked()
        if self.opf in self.locked:
            raise self.drm()
        tags = Tags(self.text(self.opf))
        self.items = {a.get("id", ""): a for a in tags.get("item")}
        self.spine = [a.get("idref", "") for a in tags.get("itemref")]
        self.guide = [(a.get("type", "").lower(), a.get("href", "")) for a in tags.get("reference")]
        self.nav = next((self.find(self.opf, a.get("href", "")) for a in self.items.values() if "nav" in a.get("properties", "").split()), None)
        if not self.spine:
            raise bad("这份 EPUB 没有写明阅读顺序，无法可靠地提取")

    @staticmethod
    def fold(name):
        return unicodedata.normalize("NFC", name).casefold()

    @staticmethod
    def drm():
        return bad("这份 EPUB 的正文加了密（DRM 版权保护），小译局读不了，也不会去破解。请换一份没有加密的版本")

    def find_locked(self):
        box = self.find("", "META-INF/encryption.xml")
        uris = [a.get("uri", "") for a in Tags(self.text(box)).get("cipherreference")] if box else []
        return {self.find("", u) for u in uris} - {None}

    def find(self, base, href):
        """把相对链接化成包内真实文件名；没有这个文件或跳出包外时返回 None。"""
        for h in (unquote(href), href):
            name = posixpath.normpath(posixpath.join(posixpath.dirname(base), h.replace("\\", "/")))
            if h and not name.startswith(("/", "..")):
                hit = name if name in self.exact else self.loose.get(self.fold(name))
                if hit:
                    return hit
        return None

    def read(self, name, cap):
        info = self.exact[name]
        if info.flag_bits & 1:
            raise self.drm()
        if info.file_size > cap or self.spent + info.file_size > BOOK_MAX:
            raise bad(f"包里的 {posixpath.basename(name)} 解压后大得不正常，为安全起见没有打开")
        try:
            with self.zip.open(info) as f:
                data = f.read(cap + 1)
        except (zipfile.BadZipFile, zlib.error, EOFError, OSError, NotImplementedError, RuntimeError, ValueError):
            raise ValueError("文件已损坏") from None
        self.spent += len(data)
        return data

    def text(self, name, data=b""):
        try:
            data = data or self.read(name, TEXT_MAX)
        except ValueError:
            raise bad(f"包里的 {posixpath.basename(name)} 已损坏，请重新获取一份 EPUB") from None
        head = re.search(rb"(?:encoding|charset)\s*=\s*[\"']?([\w.\-]+)", data[:1024])
        first = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig" if data[:3] == b"\xef\xbb\xbf" else head[1].decode() if head else "utf-8"
        for code in (first, "utf-8"):
            try:
                decoded = data.decode(code)
                break
            except (UnicodeDecodeError, LookupError):
                pass
        else:
            self.alerts.append((name, "文字编码与声明不符，个别字符可能有误"))
            decoded = data.decode("cp1252", "replace")
        if re.search(r"<!\s*(?:ENTITY|DOCTYPE[^>]*(?:\[|\bSYSTEM\b|\bPUBLIC\b))", decoded, re.I):
            raise bad("不支持含自定义或外部 DTD 的 EPUB")
        return decoded


def label(text):
    return re.sub(r"[\s\[\](){}.,:^]+", "", text)


def number(n):
    """全书注号。contracts 认得的纯数字注号到 999 为止，往后接 1a 至 999a、1b 至 999b……"""
    return str(n) if n <= 999 else f"{(n - 1) % 999 + 1}{chr(96 + (n - 1) // 999)}"


class Book:
    """读通全书结构：先认出哪些链接是注号、各指向哪条原注，再逐块写成底本。"""
    def __init__(self, source):
        self.pkg = pkg = Package(source)
        self.alerts, self.names, self.pages, self.cuts, self.raw = [], [], [], {}, {}
        for idref in pkg.spine:
            item = pkg.items.get(idref, {})
            self.add(pkg.find(pkg.opf, item.get("href", "")), item.get("href") or idref)
        self.add_linked()
        if not any(self.pages):
            raise bad("这份 EPUB 的正文文件一个也没有找到，文件可能不完整")
        self.link_up()
        if self.cuts:
            for i, cuts in self.cuts.items():
                self.pages[i] = Page(self.raw[i], cuts)
            self.link_up()
        self.mark_pub()

    def add(self, name, shown):
        """收进一个阅读资源。收不进来也占一个序号，与原书的阅读顺序对得上。"""
        again = name in self.names
        self.names.append(name)
        self.pages.append(None)
        i, why = len(self.pages) - 1, "找不到"
        if name in self.pkg.locked:
            raise self.pkg.drm()
        if name and again:
            why = "前面已经收过"
        elif name and re.search(r"\.(jpe?g|png|gif|webp|bmp)$", name, re.I):
            self.raw[i] = f'<img src="/{html.escape(name)}"/>'
        elif name:
            try:
                data = self.pkg.read(name, TEXT_MAX)
                self.raw[i] = "" if data[:4] == b"%PDF" else self.pkg.text(name, data)
                why = "不是可读的网页格式"
            except ValueError:
                why = "已损坏"
        if self.raw.get(i):
            self.pages[i] = page = Page(self.raw[i])
            if not page.blocks and re.sub(r"<title.*?</title>|<style.*?</style>|<script.*?</script>|<[^>]*>|\s", "", self.raw[i][:1 << 18], flags=re.S | re.I):
                self.tell(i, None, "这个文件里有内容，但没能取出来")
        else:
            self.tell(i, None, f"阅读顺序里的 {posixpath.basename(shown)} {why}，这一部分没有收进来")

    def add_linked(self):
        """注释文件有时没列进阅读顺序。正文链得到的收在书末，链不到的写明。"""
        docs = [self.pkg.find(self.pkg.opf, a.get("href", "")) for a in self.pkg.items.values() if "html" in a.get("media-type", "")]
        i = 0
        while i < len(self.pages):
            for a in self.pages[i].links if self.pages[i] else ():
                name = self.path_of(i, a)
                if name in docs and name not in self.names and name != self.pkg.nav:
                    self.add(name, name)
                    self.tell(len(self.pages) - 1, None, f"{posixpath.basename(name)} 不在原书的阅读顺序里，正文有链接指向它，收在书末")
            i += 1
        for name in docs:
            if name and name not in self.names and name != self.pkg.nav:
                self.tell(len(self.pages) - 1, None, f"{posixpath.basename(name)} 不在原书的阅读顺序里，也没有链接指向它，没有收进来")

    def tell(self, i, k, msg):
        self.alerts.append((i, k, msg))

    def path_of(self, i, a):
        try:
            url = urlsplit(a.href)
        except ValueError:
            return None
        if url.scheme or url.netloc:
            return None
        return self.pkg.find(self.names[i], url.path) if url.path else self.names[i]

    def aim(self, i, href_node):
        """链接指向的 (资源序号, 标签)。"""
        name = self.path_of(i, href_node)
        j = self.names.index(name) if name in self.names else None
        if j is None or not self.pages[j]:
            return None
        page, (path, _, frag) = self.pages[j], href_node.href.partition("#")
        if not path and not frag:
            return None
        node = (page.ids.get(frag) or page.ids.get(unquote(frag))) if frag else page.body
        return (j, node) if node else None

    def landing(self, j, node):
        """标签起头处的第一个有字的块；空锚点落在紧随其后的那一块。"""
        page, k = self.pages[j], node.first
        while k < len(page.blocks) and not page.solid[k]:
            k += 1
        return (j, k) if k < len(page.blocks) else None

    def link_up(self):
        """认注号。凭据只有语义标记、上标或括号加注释样子的去处、正文与注互相链接，不看普通段落的首字。"""
        links, starts, order, self.note_of, self.span, self.home, self.first_ref, self.callers = {}, {}, {}, {}, {}, {}, {}, {}
        for i, page in enumerate(self.pages):
            for a in page.links if page else ():
                to = self.aim(i, a)
                a.src, a.dst, a.to = (i, a.first), to and self.landing(*to), to and to[1]
                if a.dst and a.dst != a.src and a.first < len(page.blocks):
                    links.setdefault(a.src, []).append(a)
        chosen = [a for group in links.values() for a in group if self.is_ref(a, links)]
        for a in chosen:
            starts.setdefault(a.dst, {})[a.to.off if a.to.first == a.dst[1] else 0] = a.to
        for (j, k), marks in starts.items():
            # 几条注挤在一段里：在各条的锚点处断开，重读这个文件
            runs, offs = self.pages[j].blocks[k], sorted(marks)
            if any(len(words("".join(t or "" for t, _ in runs[x:y]))) > 1 for x, y in zip(offs, offs[1:])):
                self.cuts.setdefault(j, set()).update(filter(None, (marks[o].key() for o in offs[1:])))
        heads = {j: sorted(k for i, k in starts if i == j) for j in {j for j, _ in starts}}
        fans = {}
        for a in chosen:
            fans.setdefault(a.dst, []).append(a)
        ends = {spot: self.extent(spot, marks[min(marks)], heads[spot[0]], fans[spot]) for spot, marks in starts.items()}
        for a in sorted(chosen, key=lambda a: (a.src, a.off)):
            spot = a.dst
            if ends[spot] and (spot in order or len(order) < 999 * 27):
                order.setdefault(spot, len(order) + 1)
                self.first_ref.setdefault(spot, a)
                self.callers.setdefault(spot, set()).add(a.src)
                self.note_of[a] = spot
        self.number = {spot: number(n) for spot, n in order.items()}
        self.span = {spot: ends[spot] for spot in order}
        self.home = {(j, q): (j, k) for (j, k), end in self.span.items() for q in range(k, end)}

    def runs_of(self, a, before=False):
        runs = self.pages[a.src[0]].blocks[a.src[1]]
        return islice(runs, a.off) if before else takewhile(lambda r: r[1].link is a, islice(runs, a.off, None))

    def at_start(self, a):
        return not any(t and re.search(r"\w", t) for t, _ in self.runs_of(a, before=True))

    def icon(self, a):
        return not a.text.strip() and any(t is None for t, _ in self.runs_of(a))

    def shaped(self, a):
        return bool(LABEL.fullmatch(label(a.text))) or (not a.text.strip() and "noteref" in a.sem) or self.icon(a)

    def styled(self, a):
        """看着像注号：上标、方括号、星号剑号，或类名写明。"""
        runs = self.pages[a.src[0]].blocks[a.src[1]]
        inner = [n.sup for t, n in self.runs_of(a) if t and t.strip()]
        return bool(a.sup or (inner and all(inner)) or (a.off and (runs[a.off - 1][0] or "").endswith("[")) or re.match(r"\s*[\[(].*[\])]\s*$|\s*[*†‡§‖¶]+\s*$", a.text)
                    or NOTEISH.search(a.attrs.get("class", "")) or self.icon(a))

    def is_ref(self, a, links):
        page, to = self.pages[a.dst[0]], a.to
        land = page.blocks[a.dst[1]][0][1]
        if a.sem & {"biblioref", "glossref", "backlink"} or to.figure or land.caption or (not to.note and (to.level or land.level)):
            return False
        shaped, inward = self.shaped(a), not (a.note or a.notes) and (to.note or (to.notes and self.shaped(a)))
        back = [b for b in links.get(a.dst, ()) if b.dst == a.src and self.shaped(b)]
        if back and not inward:  # 两头互链时，段首的那个是注条自己的编号
            rank = lambda x: (self.at_start(x), x.src, x.off)
            return shaped and rank(a) < min(map(rank, back)) and ("noteref" in a.sem or self.styled(a) or (not self.at_start(a) and any(map(self.at_start, back))))
        if "noteref" in a.sem or (inward and not a.meta):
            return True
        if not shaped or a.meta or self.at_start(a) or not self.styled(a):
            return False
        start = to.off if to.first == a.dst[1] else 0
        near, tag = "".join(t or "" for t, _ in islice(page.blocks[a.dst[1]], start, start + 9)).lstrip(" \n\t[("), label(a.text)
        return bool(NOTEISH.search(" ".join((a.attrs.get("class", ""), a.href.partition("#")[2], to.attrs.get("class", "")))) or any(n.tag == "li" for n in to.chain())
                    or (tag and re.match(re.escape(tag) + r"(?!\w)", near, re.I)))

    def strip_label(self, text, spot):
        """去掉注条开头重复的记号。自动编号的列表本来就没有写出记号，不去动它。"""
        text, hit = re.subn(rf"^\s*[\[(]?\s*{BACK}[\s\])|]*[.:]?\s*", "", text)
        text = text.replace(BACK, "").strip()
        if hit:
            return text
        tag, land = label(self.first_ref[spot].text), self.pages[spot[0]].blocks[spot[1]][0][1]
        if not tag or (land.ordered and not land.sup):
            return text
        tag, sup = re.escape(tag), re.escape(tag.translate(SUP))
        return re.sub(rf"^\s*(?:[\[(]\s*{tag}\s*[\])][.:]?|{tag}(?:\s*[.:)]|(?=[\s|]))|{sup}(?=\D))[\s|]*", "", text, count=1, flags=re.I)

    def extent(self, spot, to, heads, refs):
        """一条注占到哪一块为止。返回末块的后一位，0 表示去处不像注。"""
        (j, k), page = spot, self.pages[spot[0]]
        after = bisect_right(heads, k)
        stop = heads[after] if after < len(heads) else len(page.blocks)
        end = max(k + 1, to.last or 0) if to.first <= k else k + 1
        land = page.blocks[k][0][1]
        for box in land.chain():
            if box.first < k or box.tag in ("body", "html", ""):
                break
            if box.block and (box.tag in ("li", "dd", "aside") or box.note is box or NOTEISH.search(f"{box.attrs.get('class')} {box.key()}")) and box.last <= stop:
                end = max(end, box.last)
        end = min(end, stop)
        gist = lambda e: re.sub(r"\W", "", "".join(t or "" for q in range(k, e) for t, n in page.blocks[q] if not (n.link and LABEL.fullmatch(label(n.link.text)))))
        tags = {label(a.text).lower() for a in refs}
        if gist(end).lower() in tags | {""} and end < stop:  # 编号与注文分成两块，如 dt 与 dd
            end += 1
        fits = gist(end) and (to.note or not any(n.level or n.caption for q in range(k, end) for _, n in page.blocks[q])) and not any(a.src[0] == j and k <= a.src[1] < end for a in refs)
        return end if fits else 0

    def mark_pub(self):
        """出版事务只认导航文件、guide、landmarks 与语义标记。"""
        points = [(t, self.pkg.opf, h) for t, h in self.pkg.guide]
        if self.pkg.nav:
            points += [(t, self.pkg.nav, a.href) for a in Page(self.pkg.text(self.pkg.nav)).links for t in a.sem]
        spots = []
        for kind, base, href in points:
            path, _, frag = href.partition("#")
            name = self.pkg.find(base, path)
            if name in self.names and self.pages[self.names.index(name)]:
                spots.append((kind in PUB, self.pages[self.names.index(name)], unquote(frag)))
        for pub, page, frag in spots:
            node = page.ids.get(frag)
            if pub and not frag and not any(p is page and not other for other, p, _ in spots):
                page.meta = True
            elif pub and node and node.block and not node.level:
                page.metas.update(range(node.first, node.last))
        if self.pkg.nav in self.names and self.pages[self.names.index(self.pkg.nav)]:
            self.pages[self.names.index(self.pkg.nav)].meta = True

    def write_out(self):
        """逐块写成底本，返回 (块清单, 提醒)。插图块暂带 img，由落盘的一方转存。"""
        blocks, at, self.trimmed = [], {}, 0
        for i, page in enumerate(self.pages):
            loose = {}
            for k in range(len(page.blocks) if page else 0):
                at[i, k] = len(blocks)
                spot = self.home.get((i, k))
                if spot and spot != (i, k):
                    continue
                parts, before, after = [], [], []
                for q in range(k, self.span[spot] if spot else k + 1):
                    text, pics = self.compose(i, q, spot, loose)
                    lead = 0 if spot else re.match(rf"[\s{PIC}]*", text)[0].count(PIC)
                    first, last = re.search(r"\w", text), re.search(r"\w", text[::-1])
                    if first and (PIC in text[first.start():len(text) - last.start()] or text[:first.start()].endswith(PIC)):
                        said = "、".join(f"“{n.attrs['alt'].strip()[:80]}”" for n in pics if n.attrs.get("alt", "").strip())
                        self.tell(i, k, "这一段文字中间夹着小图，图已移到段落旁边" + (f"，原书给图写的说明是{said}" if said else ""))
                    before += pics[:lead]
                    after += pics[lead:]
                    parts.append(self.tidy(text.replace(PIC, "")))
                nodes = [n for _, n in page.blocks[k]]
                body = "\n".join(filter(None, parts))
                if spot:
                    body = self.strip_label(body, spot)
                body = MARK.sub(r"〔\1〕", body).replace(ON, "[").replace(OFF, "]")  # 原文自带的方括号数字换个括号，免得当成注号
                n = nodes[0]
                meta = page.meta or k in page.metas or any(x.meta for x in nodes)
                kind = "footnote" if spot else "pub_meta" if meta else "heading" if n.level else "caption" if n.caption else "front_matter" if n.front else "body"
                ref = self.names[i] + next(("#" + x.key() for x in n.chain() if x.key()), "")
                make = lambda kind, text="", **more: {"id": "", "kind": kind, "level": n.level or 0 if kind == "heading" else 0, "start_page": i + 1, "end_page": i + 1, "note_id": self.number[spot] if kind == "footnote" else "",
                                                      "bbox": [0, 0, 0, 0], "text": text, "illegible": [], "still_open": False, "src_ref": ref, "fig_webp": "", **more}
                blocks += [make("figure", img=x) for x in before] + ([make(kind, body)] if body else []) + [make("figure", img=x) for x in after]
            if loose:
                k = min(loose)
                self.tell(i, k, f"有 {sum(loose.values())} 处上标数字没有可靠的注释链接，可能是注号，也可能是乘方，照原样写成上标")
            for node, k in page.odd if page else ():
                self.tell(i, k, f"这里有{LOST[node.tag]}，" + ("已压成一行文字，式子的上下结构没有保留" if node.tag == "math" else "没有取出"))
        for n, b in enumerate(blocks, 1):
            b["id"] = f"b{n:04d}"
        self.tell_astray()
        by_name = [(self.names.index(n) if n in self.names else 0, None, m) for n, m in self.pkg.alerts]
        if self.trimmed:
            by_name.append((0, None, f"原书在文中夹了 {self.trimmed} 处纸书页码，已略去"))
        if len(self.number) > 999:
            by_name.append((0, None, f"全书原注有 {len(self.number)} 条，第 1000 条起注号写作 1a、2a……999a、1b，以保证不重号"))
        alerts = [{"page": i + 1, "id": blocks[min(at.get((i, k), 0), len(blocks) - 1)]["id"] if k is not None and blocks and (i, k) in at else "", "msg": m} for i, k, m in self.alerts + by_name]
        return blocks, sorted(alerts, key=lambda a: a["page"]) + unpaired(blocks, len(self.pages))

    def tell_astray(self):
        for i, page in enumerate(self.pages):
            for a in page.links if page else ():
                if a not in self.note_of and a.first < len(page.blocks) and a.src not in self.home and ("noteref" in a.sem or (self.shaped(a) and (a.sup or NOTEISH.search(a.attrs.get("class", ""))))) and not re.match(r"\w+:", a.href):
                    self.tell(i, a.first, f"注号“{a.text.strip()[:12]}”没有指到可认的原注，照原样留在文中")
            seen = None
            for k, runs in enumerate(page.blocks if page else ()):
                note = runs[0][1].note
                if note and note is not seen and (i, k) not in self.home:
                    self.tell(i, k, "这条原注在正文里没有注号指向它，按正文保留")
                seen = note

    def returns(self, a):
        """注里跳回正文的链接：去处正是引用这条注的那一段。"""
        home = self.home.get(a.src)
        return home and ("backlink" in a.sem or a.dst in self.callers[home])

    def compose(self, i, k, spot, loose):
        """拼出一块的文字。注号、返回链接、插图处先放记号，收尾时再换。"""
        out, pics, runs = "", [], self.pages[i].blocks[k]
        last = {n.link: x for x, (_, n) in enumerate(runs) if n.link}
        for x, (t, node) in enumerate(runs):
            a = node.link
            mark = f"{ON}{self.number[self.note_of[a]]}{OFF}" if a in self.note_of and last[a] == x else ""
            if t is None:
                if not (a in self.note_of and self.icon(a)):
                    pics.append(node)
                    out += PIC
            elif node.pg and not node.level and PAGE_NO.fullmatch(node.pg.text.strip()):
                self.trimmed += bool(t.strip())
            elif a in self.note_of:
                own = self.shaped(a) or (node.sup and LABEL.fullmatch(label(t)))
                out += "" if own else t
            elif spot and a and self.returns(a) and (self.shaped(a) or not re.search(r"\w", a.text) or GO_BACK.fullmatch(a.text.strip())):
                out += BACK if self.shaped(a) and last[a] == x else ""
            elif spot and a and a.dst and not re.search(r"\w", a.text):
                pass
            elif (node.sup or node.sub) and re.fullmatch(r"\s*[\d+\-−]+\s*", t):
                if node.sup and not spot and not a and re.search(r"\d", t):
                    loose[k] = loose.get(k, 0) + 1
                out += t.strip().translate(SUP if node.sup else SUB)
            else:
                out += t
            out += mark
        if runs[0][1].tag in ("tr", "td", "th") or any(n.tag in ("td", "th") for _, n in runs):
            out = out.rstrip(" \t\r\n|")
        return out, pics

    @staticmethod
    def tidy(text):
        one = rf"{ON}\w+{OFF}"
        text = re.sub(r"\s+", " ", text).strip()
        text = re.sub(rf"\[\s*({one}(?:\s*[,;–-]?\s*{one})*)\s*\]", r"\1", text)
        return re.sub(rf"\(\s*({one})\s*\)", r"\1", text)


def picture(book, i, node):
    """插图的出处：内嵌数据原样返回，否则为包内文件名，找不到为 None。"""
    src = node.attrs.get("src") or node.attrs.get("data") or node.href
    return src if src.startswith("data:") else book.names[i] if src == f"/{book.names[i]}" else book.pkg.find(book.names[i], src.partition("#")[0])


def save_figure(pkg, src, target):
    """插图转 WebP，长边不过 1600。返回没办成的原因，空串为成功。"""
    if src in pkg.locked:
        return "被加密了"
    if src.lower().endswith((".svg", ".svgz")):
        return "是矢量图，转不了"
    try:
        data = base64.b64decode(unquote(src.partition(",")[2])) if src.startswith("data:") else pkg.read(src, IMAGE_MAX)
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "GIF", "WEBP", "BMP", "TIFF", "JPEG2000")) as im:
                im = im.convert("RGBA" if "A" in im.getbands() or "transparency" in im.info else "RGB")
                im.thumbnail((1600, 1600))
                buf = io.BytesIO()
                im.save(buf, "WEBP", quality=82)
    except (SafeStop, Image.DecompressionBombWarning, Image.DecompressionBombError):
        return "大得不正常，没有打开"
    except Exception:  # 图片来路不明，解码器什么错都可能抛；坏一张图不该停下整本书
        return "已损坏或格式不认识"
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".tmp")
    temp.write_bytes(buf.getvalue())
    temp.replace(target)
    return ""


def epub_direct(desk, source):
    index, target = desk.path("01_pages", "index.json"), desk.path("02_source", "02_blocks.json")
    if index.exists() and target.exists():
        return read_json(index)
    book = Book(source)
    blocks, alerts = book.write_out()
    figures = {}
    done = {None: ("", "在包里找不到")}
    for b in blocks:
        node = b.pop("img", None)
        if node:
            src, name = picture(book, b["start_page"] - 1, node), f"02_source/figures/{b['id']}.webp"
            if src not in done:  # 花饰之类反复用的图只存一份
                why = save_figure(book.pkg, src, desk.path(name))
                done[src] = ("" if why else name, why)
            b["fig_webp"], why = done[src]
            if not why:
                image = desk.path(b["fig_webp"])
                key = hashlib.sha256(image.read_bytes()).hexdigest()
                if key in figures and figures[key] != b["fig_webp"]:
                    image.unlink()
                    b["fig_webp"] = figures[key]
                    done[src] = (figures[key], "")
                figures[key] = b["fig_webp"]
            if why:
                alt = node.attrs.get("alt", "").strip()[:80]
                alerts.append({"page": b["start_page"], "id": b["id"], "msg": f"插图没有取到：图片{why}" + (f"。原书给图写的说明是“{alt}”" if alt else "")})
    write_json(target, {"mode": "epub_direct", "blocks": blocks, "source_alerts": alerts})
    count = lambda n, fig: sum(b["start_page"] == n and (b["kind"] == "figure") == fig for b in blocks)
    return write_json(index, {"mode": "epub_direct", "pages": [{"page": n, "src": name or "", "blocks": count(n, False), "figures": count(n, True)} for n, name in enumerate(book.names, 1)]})


def run(desk, source, manifest, wanted=None):
    if manifest["format"] == "epub":
        return epub_direct(desk, source)
    try:
        return pdf_pages(desk, source, wanted)
    except (RuntimeError, ValueError, ZeroDivisionError, pymupdf.mupdf.FzErrorBase) as exc:
        raise bad("这份 PDF 有页面画不出来，文件可能损坏。可以先用阅读器另存一份再试") from exc
