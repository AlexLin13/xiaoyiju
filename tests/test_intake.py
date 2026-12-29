"""进书的离线测试：EPUB 直提、原注配对、PDF 体质与书档。样书都现造，真书只在本机有样本时对账。"""
import io, os, random, re, sys, tempfile, unittest, zipfile
from contextlib import redirect_stdout
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import pymupdf
from PIL import Image

import contracts, drivers, inspect_book, s01_pages
from contracts import SafeStop, note_marks, pair_notes, read_json

SAMPLES = Path(__file__).resolve().parents[2] / "样书"


def prepare(source, root):
    import shutil
    (root / "办书区").mkdir(exist_ok=True)
    (root / "待办区").mkdir(exist_ok=True)
    if source.is_dir():
        raise SafeStop("bad_source", "文件夹")
    if source.exists():
        shutil.copyfile(source, root / "待办区" / source.name)
    book, m, _ = inspect_book.accept(root, source.name)
    return book / "办理", m


FIELDS = "id kind level start_page end_page note_id bbox text illegible still_open src_ref fig_webp".split()


def picture(size=(40, 30), kind="PNG"):
    buf = io.BytesIO()
    Image.new("RGB", size, "red").save(buf, kind)
    return buf.getvalue()


def doc(body, head=""):
    return f'<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><head><title>不该出现</title>{head}</head><body>{body}</body></html>'


def epub(path, files, spine=None, items="", guide="", extra=None, attrs=None):
    """files 是 {OEBPS 下的文件名: 内容}；spine 缺省按 files 里的网页次序。"""
    pages = [n for n in files if n.endswith("html")]
    attrs, hide = attrs or {}, ' linear="no"'
    manifest = "".join(f'<item id="i{k}" href="{n.replace(" ", "%20")}" media-type="{"application/xhtml+xml" if n in pages else "image/png"}" {attrs.get(n, "")}/>' for k, n in enumerate(files))
    order = "".join(f'<itemref idref="i{list(files).index(n)}"{hide if "cover" in n else ""}/>' if n in files else f'<itemref idref="{n}"/>' for n in (pages if spine is None else spine))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="OEBPS/book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        z.writestr("OEBPS/book.opf", f"<package><manifest>{manifest}{items}</manifest><spine>{order}</spine><guide>{guide}</guide></package>")
        for n, text in files.items():
            z.writestr("OEBPS/" + n, text)
        for n, text in (extra or {}).items():
            z.writestr(n, text)
    return path


class Case(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.root = Path(box.name)
        guard = mock.patch.object(drivers, "call", side_effect=AssertionError("进书不该用模型"))
        guard.start()
        self.addCleanup(guard.stop)

    def take(self, files, **more):
        """走完整入口，返回底本。"""
        source = epub(self.root / "书.epub", files, **more)
        book, manifest = prepare(source, self.root)
        self.desk = contracts.Desk(book, contracts.DEFAULTS)
        self.index = s01_pages.run(self.desk, source, manifest)
        out = read_json(book / "底本.json")
        for b in out["blocks"]:
            self.assertEqual(sorted(b), sorted(FIELDS))
        self.assertEqual([b["id"] for b in out["blocks"]], [f"b{n:04d}" for n in range(1, len(out["blocks"]) + 1)])
        self.said = " ".join(a["msg"] for a in out["source_alerts"])
        return out["blocks"]

    def one(self, body, **more):
        return self.take({"a.xhtml": doc(body)}, **more)

    def texts(self, body):
        return [b["text"] for b in self.one(body) if b["kind"] != "figure"]

    def paired(self, blocks, notes):
        """注号从 1 连续编号，原注依次为 notes，且全部配上。"""
        got = [b for b in blocks if b["kind"] == "footnote"]
        self.assertEqual({b["note_id"]: b["text"] for b in got}, {str(n): t for n, t in enumerate(notes, 1)})
        pairs, lost, idle = pair_notes(blocks)
        self.assertEqual((lost, idle), ([], []))
        text_of = {b["id"]: b["text"] for b in blocks}
        for (_, mark), note in pairs.items():
            self.assertEqual(text_of[note], notes[int(mark) - 1])


class Extract(Case):
    def test_nesting_and_loose_text(self):
        body = """裸字一<div>外<section><blockquote><p>引一</p>引后<p>引二</p></blockquote></section>尾</div>
        <ul><li>甲</li><li><p>乙一</p><p>乙二</p></li><li>丙<ul><li>丙一</li></ul>丙尾</li></ul><dl><dt>词</dt><dd>释</dd></dl>末"""
        self.assertEqual(self.texts(body), "裸字一 外 引一 引后 引二 尾 甲 乙一 乙二 丙 丙一 丙尾 词 释 末".split())

    def test_kinds_levels_and_spaces(self):
        blocks = self.one('<h1 id="t">A <br/> B</h1><p>one\n  two&nbsp;three</p><h3>C</h3><pre>x  y\n\nz</pre><p> &#160; </p>')
        self.assertEqual([(b["kind"], b["level"], b["text"]) for b in blocks], [("heading", 1, "A B"), ("body", 0, "one two three"), ("heading", 3, "C"), ("body", 0, "x y"), ("body", 0, "z")])
        self.assertEqual(blocks[0]["src_ref"], "OEBPS/a.xhtml#t")

    def test_table_ruby_entities_quotes(self):
        got = self.texts("<table><tr><th>年</th><th>数</th></tr><tr><td>1868</td><td>7</td></tr><tr><td><p>甲</p></td><td></td></tr></table>"
                         "<p><ruby>東<rp>(</rp><rt>とう</rt><rp>)</rp></ruby>&eacute;&#x4E2D;&amp;&lt;<![CDATA[<b>&]]></p><p>He said <q>no</q>.</p><p>10<sup>5</sup> m<sup>2</sup> H<sub>2</sub>O 1<sup>st</sup></p>")
        self.assertEqual(got, ["年 | 数", "1868 | 7", "甲", "東(とう)é中&<<b>&", "He said “no”.", "10⁵ m² H₂O 1st"])
        self.assertIn("2 处上标数字", self.said)

    def test_sloppy_markup(self):
        self.assertEqual(self.texts("<p>一<p>二<b><p>三</b>四</p></div>五<p/>六<div/>七"), ["一", "二", "三四", "五", "六", "七"])

    def test_nothing_lost_in_random_nesting(self):
        rng, tags = random.Random(7), "div p section blockquote li ul table tr td span em b h2 aside figure figcaption pre a sup dt".split()
        for _ in range(60):
            count, parts, open_ = 0, [], []
            for _ in range(120):
                roll = rng.random()
                if roll < 0.4:
                    count += 1
                    parts.append(f" w{count}x ")
                elif roll < 0.72:
                    open_.append(rng.choice(tags))
                    parts.append(f"<{open_[-1]}>")
                elif open_:
                    parts.append(f"</{open_.pop() if roll < 0.95 else rng.choice(tags)}>")
            page = s01_pages.Page(doc("".join(parts)))
            got = [w for k in range(len(page.blocks)) for w in re.findall(r"w\d+x", "".join(t or "" for t, _ in page.blocks[k]))]
            self.assertEqual(got, [f"w{n}x" for n in range(1, count + 1)])

    def test_order_paths_and_units(self):
        files = {"text/ch 1.xhtml": doc('<p>一</p><img src="../im%20g/x.png"/>'), "text/b.xhtml": doc("<p>二</p>"), "cover.xhtml": doc("<p>封</p>"), "im g/x.png": picture()}
        blocks = self.take(files, spine=["cover.xhtml", "text/b.xhtml", "nope", "text/ch 1.xhtml", "cover.xhtml"])
        self.assertEqual([(b["start_page"], b["text"]) for b in blocks], [(1, "封"), (2, "二"), (4, "一"), (4, "")])
        self.assertTrue(self.desk.path(blocks[-1]["fig_webp"]).is_file())
        self.assertEqual([(p["page"], p["blocks"], p["figures"]) for p in self.index["pages"]], [(1, 1, 0), (2, 1, 0), (3, 0, 0), (4, 1, 1), (5, 0, 0)])
        self.assertIn("前面已经收过", self.said)
        self.assertIn("nope 找不到", self.said)

    def test_non_spine_documents(self):
        blocks = self.take({"a.xhtml": doc('<p>正文<a epub:type="noteref" href="n.xhtml#n1">1</a></p>'), "n.xhtml": doc('<p id="n1">1. 注文</p>'), "z.xhtml": doc("<p>无人问津</p>")}, spine=["a.xhtml"])
        self.paired(blocks, ["注文"])
        self.assertIn("z.xhtml 不在原书的阅读顺序里，也没有链接指向它", self.said)

    def test_encodings(self):
        text = doc("<p>café</p>").replace("不该出现", "")
        for data in (text.replace("utf-8", "latin-1").encode("latin-1"), text.replace("utf-8", "utf-16").encode("utf-16"), b"\xef\xbb\xbf" + text.encode()):
            with self.subTest(data[:4]):
                self.assertEqual([b["text"] for b in self.take({"a.xhtml": data})], ["café"])

    def test_page_numbers_dropped(self):
        self.assertEqual(self.texts('<p>一半<span class="pagenum">[Pg 33]</span>一半<span epub:type="pagebreak" id="p34">34</span></p><h2 class="pagebreak">IV</h2>'), ["一半一半", "IV"])
        self.assertIn("2 处纸书页码", self.said)


class Notes(Case):
    def test_epub3_aside_with_backlink(self):
        blocks = self.one('<p>正文<a epub:type="noteref" id="r1" href="#n1">1</a>，又一处<sup><a epub:type="noteref" href="#n2">2</a></sup>。</p>'
                          '<aside epub:type="footnote" id="n1"><p>第一条<a href="#r1">↩</a></p><p>第二段</p></aside><aside epub:type="footnote" id="n2">2. 第二条</aside>')
        self.assertEqual(blocks[0]["text"], "正文[1]，又一处[2]。")
        self.paired(blocks, ["第一条\n第二段", "第二条"])

    def test_gutenberg_style_mutual_links(self):
        blocks = self.one('<p>word<a id="FNanchor_1" href="#Footnote_1" class="fnanchor">[1]</a> more <a id="FNanchor_2" href="#Footnote_2" class="fnanchor">[2]</a></p>'
                          '<div class="footnote"><p><a id="Footnote_1" href="#FNanchor_1"><span class="label">[1]</span></a> Note one.</p><p>Second para.</p></div>'
                          '<div class="footnote"><p><a id="Footnote_2" href="#FNanchor_2">[2]</a> 1868, p. 3.</p></div><p>After.</p>')
        self.assertEqual(blocks[0]["text"], "word[1] more [2]")
        self.paired(blocks, ["Note one.\nSecond para.", "1868, p. 3."])
        self.assertEqual(blocks[-1]["text"], "After.")

    def test_endnotes_in_last_file_renumbered(self):
        chapter = '<h2>{0}</h2><p>text<sup><a id="r{0}" href="notes.xhtml#c{0}n1">1</a></sup></p>'
        files = {f"c{n}.xhtml": doc(chapter.format(n)) for n in (1, 2, 3)}
        files["notes.xhtml"] = doc("<h2>Notes</h2><ol>" + "".join(f'<li id="c{n}n1"><p>1914 note {n} <a href="c{n}.xhtml#r{n}">1</a></p></li>' for n in (1, 2, 3)) + "</ol>")
        blocks = self.take(files)
        self.assertEqual([b["text"] for b in blocks if b["kind"] == "body"], ["text[1]", "text[2]", "text[3]"])
        self.paired(blocks, ["1914 note 1", "1914 note 2", "1914 note 3"])

    def test_anchor_shapes(self):
        cases = {"空锚点在注前": '<div><a id="n1"></a><p>1. 甲</p><a id="n2"></a><p>2. 乙</p></div>',
                 "一段里挤着两条": '<p><sup id="n1">1</sup> 甲<br/><sup id="n2">2</sup> 乙</p>',
                 "定义表": '<dl class="notes"><dt id="n1">1</dt><dd>甲</dd><dt id="n2">2</dt><dd>乙</dd></dl>',
                 "表格": '<table><tr><td id="n1">1</td><td>甲</td></tr><tr><td id="n2">2</td><td>乙</td></tr></table>',
                 "老式 name": '<p><a name="n1">[1]</a> 甲</p><p><a name="n2">[2]</a> 乙</p>'}
        for name, notes in cases.items():
            with self.subTest(name):
                blocks = self.one('<p>文<sup><a href="#n1">1</a></sup>字[<a href="#n2">2</a>]。</p>' + notes)
                self.assertEqual(blocks[0]["text"], "文[1]字[2]。")
                self.paired(blocks, ["甲", "乙"])

    def test_many_refs_to_one_note(self):
        blocks = self.one('<p>a<sup><a id="r1" href="#n1">*</a></sup></p><p>b<sup><a id="r2" href="#n1">*</a></sup></p><p id="n1">* 注 <a href="#r1">a</a> <a href="#r2">b</a></p>')
        self.assertEqual([b["text"] for b in blocks], ["a[1]", "b[1]", "注"])
        self.paired(blocks, ["注"])

    def test_inline_note_and_icon_and_phrase(self):
        blocks = self.take({"a.xhtml": doc('<p>文<a epub:type="noteref" href="#n1"><img src="i.png" alt="注"/></a>中<span epub:type="footnote" id="n1">夹注</span>尾</p>'
                                           '<p><a epub:type="noteref" href="#n2">某个说法</a>，<a epub:type="noteref" href="#n3"></a>完</p><aside id="n2" epub:type="footnote">解说</aside><aside id="n3" epub:type="footnote">三</aside>'), "i.png": picture()})
        self.assertEqual([b["text"] for b in blocks if b["kind"] == "body"], ["文[1]中", "尾", "某个说法[2]，[3]完"])
        self.assertFalse([b for b in blocks if b["kind"] == "figure"])
        self.paired(blocks, ["夹注", "解说", "三"])

    def test_brackets_and_links_that_are_not_notes(self):
        body = ('<p>见 [3]、[a] 与 [t]he，[*]，参看<a href="#c3">3</a>，式(<a href="#eq">3</a>)，图<sup><a href="#fig">3</a></sup></p>'
                '<h2 id="c3">3</h2><p>章文</p><div id="eq">x = y</div><figure id="fig"><figcaption>3 图说</figcaption></figure>')
        blocks = self.one(body)
        self.assertEqual(blocks[0]["text"], "见 〔3〕、[a] 与 [t]he，〔*〕，参看3，式(3)，图³")
        self.assertEqual([b["kind"] for b in blocks], ["body", "heading", "body", "body", "caption"])
        self.assertFalse([m for b in blocks for m in note_marks(b["text"])])

    def test_mutual_links_between_toc_and_chapters(self):
        blocks = self.take({"t.xhtml": doc('<p><a id="t1" href="c.xhtml#c1">1</a></p>'), "c.xhtml": doc('<p><a id="c1" href="t.xhtml#t1">1</a></p><p>章文</p>')})
        self.assertEqual([(b["kind"], b["text"]) for b in blocks], [("body", "1"), ("body", "1"), ("body", "章文")])

    def test_dangling_and_orphan(self):
        blocks = self.one('<p>文<sup><a href="#gone">7</a></sup>字<a epub:type="noteref" href="#lost">[8]</a></p><aside epub:type="footnote" id="x">没人引用</aside>')
        self.assertEqual([(b["kind"], b["text"]) for b in blocks], [("body", "文⁷字〔8〕"), ("body", "没人引用")])
        for said in ("“7”没有指到", "“[8]”没有指到", "没有注号指向它"):
            self.assertIn(said, self.said)

    def test_over_999(self):
        body = "".join(f'<p>w<sup><a href="#n{n}">{n}</a></sup></p>' for n in range(1, 1202)) + "".join(f'<p id="n{n}">{n}. note{n}</p>' for n in range(1, 1202))
        blocks = self.one(body)
        ids = [b["note_id"] for b in blocks if b["kind"] == "footnote"]
        self.assertEqual((ids[998], ids[999], ids[1200], len(set(ids))), ("999", "1a", "202a", 1201))
        self.assertEqual(pair_notes(blocks)[1:], ([], []))
        self.assertIn("第 1000 条起", self.said)


class Publishing(Case):
    def test_marked_parts_only(self):
        files = {"cr.xhtml": doc("<h1>Copyright</h1><p>1999</p>"), "toc.xhtml": doc("<h1>目录</h1><p>第一章</p>"), "nav.xhtml": doc('<nav epub:type="toc"><ol><li><a href="a.xhtml">一</a></li></ol></nav><nav epub:type="landmarks"><a epub:type="index" href="ix.xhtml">索引</a><a epub:type="bodymatter" href="a.xhtml">正文</a></nav>'),
                 "a.xhtml": doc('<section epub:type="copyright-page"><p>版权</p></section><p>Copyright 是个词</p>'), "ix.xhtml": doc("<p>甲 3</p>"), "d.xhtml": doc('<section epub:type="dedication"><p>给某人</p></section>')}
        blocks = self.take(files, guide='<reference type="copyright-page" href="cr.xhtml"/><reference type="toc" href="toc.xhtml#x"/>', attrs={"nav.xhtml": 'properties="nav"'})
        kinds = {}
        for b in blocks:
            kinds.setdefault(b["start_page"], []).append(b["kind"])
        self.assertEqual(kinds, {1: ["pub_meta"] * 2, 2: ["heading", "body"], 3: ["pub_meta"] * 2, 4: ["pub_meta", "body"], 5: ["pub_meta"], 6: ["front_matter"]})


class Pictures(Case):
    def test_figures_captions_and_damage(self):
        big = picture((2000, 900), "JPEG")
        blocks = self.take({"a.xhtml": doc('<figure><svg><image xlink:href="big.png"/></svg><figcaption>图说</figcaption></figure><p>前<img src="ok.png" alt="花"/>后</p>'
                                           '<img src="bad.png" alt="坏图"/><img src="../../../secret.png"/><img src="http://x.test/a.png"/><svg><path d="M0 0"/></svg><math><mi>x</mi></math><img src="ok.png"/>'),
                            "big.png": big, "ok.png": picture(), "bad.png": b"\x89PNG broken"})
        self.assertEqual([b["kind"] for b in blocks], ["figure", "caption", "body", "figure", "figure", "figure", "figure", "body", "figure"])
        with Image.open(self.desk.path(blocks[0]["fig_webp"])) as im:
            self.assertEqual((im.format, max(im.size)), ("WEBP", 1600))
        self.assertEqual([bool(b["fig_webp"]) for b in blocks if b["kind"] == "figure"], [True, True, False, False, False, True])
        self.assertEqual(blocks[3]["fig_webp"], blocks[8]["fig_webp"])
        for said in ("夹着小图", "“花”", "已损坏", "“坏图”", "在包里找不到", "矢量图", "数学公式"):
            self.assertIn(said, self.said)
        self.assertEqual(len(list(self.desk.path("02_source", "figures").iterdir())), 2)


class Hostile(Case):
    def stop(self, *said, **more):
        shelf = sorted((self.root / "书档").glob("*"))
        with self.assertRaises(SafeStop) as e:
            self.take(**more)
        for s in said:
            self.assertIn(s, str(e.exception))
        self.assertEqual(sorted((self.root / "书档").glob("*")), shelf)

    def test_drm(self):
        lock = '<encryption xmlns:enc="e"><enc:EncryptedData><enc:CipherData><enc:CipherReference URI="OEBPS/{}"/></enc:CipherData></enc:EncryptedData></encryption>'
        self.stop("DRM", files={"a.xhtml": doc("<p>x</p>")}, extra={"META-INF/encryption.xml": lock.format("a.xhtml")})
        self.assertEqual(len(self.take({"a.xhtml": doc("<p>x</p>"), "f.png": b""}, extra={"META-INF/encryption.xml": lock.format("f.png")})), 1)  # 只混淆字体的书照常读

    def test_bombs_and_escapes(self):
        bomb = '<!DOCTYPE html [<!ENTITY a "ha"><!ENTITY b "&a;&a;&a;&a;">]><html><body><p>见 &b;</p></body></html>'
        self.stop("DTD", files={"a.xhtml": bomb})
        self.stop("越界", files={"a.xhtml": doc("ok")}, extra={"../outside": "bad"})
        with mock.patch.object(s01_pages, "TEXT_MAX", 10_000):
            self.stop("大得不正常", files={"a.xhtml": doc("x" * 20_000)})
        self.stop("一个也没有找到", files={}, spine=["out"], items='<item id="out" href="../../../../a.xhtml" media-type="application/xhtml+xml"/>')
        self.assertEqual(len(self.take({"a.xhtml": "<html><body>" + "<div>" * 50_000 + "深"})), 1)

    def test_not_really_epub(self):
        self.stop("没有写明阅读顺序", files={"a.xhtml": doc("x")}, spine=[])
        self.stop("没有可译的文字", files={"a.xhtml": doc('<img src="p.png"/>'), "p.png": picture()})
        for name, data, said in (("a.epub", b"PK\x03\x04junk", "打不开"), ("b.epub", b"", "空文件"), ("c.epub", b"hello", "不是能读的"), ("d.mobi", b"BOOKMOBI", "只支持 PDF 和 EPUB")):
            (self.root / name).write_bytes(data)
            with self.subTest(name), self.assertRaisesRegex(SafeStop, said):
                prepare(self.root / name, self.root)


class Pdf(Case):
    def make(self, name, pages=4, scan=False, text=True, **save):
        out = self.root / name
        with pymupdf.open() as pdf:
            for _ in range(pages):
                page = pdf.new_page(width=300, height=500)
                if scan:
                    page.insert_image(page.rect, stream=picture((300, 500)), keep_proportion=False)
                if text:
                    page.insert_textbox(page.rect + (20, 20, -20, -20), "plain words on a page " * 12, fontsize=9, render_mode=3 if scan else 0)
            pdf.save(out, **save)
        return out

    def test_body_types(self):
        for scan, text, body in ((True, True, "pdf_scan_ocr"), (True, False, "pdf_scan_blank"), (False, True, "pdf_digital"), (False, False, "pdf_scan_blank")):
            with self.subTest(body):
                _, m = prepare(self.make(f"{scan}{text}.pdf", scan=scan, text=text), self.root)
                self.assertEqual((m["body_type"], m["total_units"], m["format"]), (body, 4, "pdf"))
                self.assertEqual(m["format"], "pdf")

    def test_run_cuts_pages(self):
        source = self.make("s.pdf", pages=2)
        book, m = prepare(source, self.root)
        index = s01_pages.run(contracts.Desk(book, contracts.DEFAULTS), source, m)
        self.assertEqual((index["mode"], len(index["pages"]), index["pages"][0]["h"], index["pages"][0]["raw_word_count"]), ("pdf_pages", 2, 1860, 60))
        self.assertFalse((book / "02_source").exists())

    def test_bad_files(self):
        locked = self.make("锁.pdf", encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
        (self.root / "坏.pdf").write_bytes(b"%PDF-1.7\nnothing here")
        (self.root / "空.pdf").write_bytes(b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj 2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF")
        for source, said in ((locked, "打开密码"), (self.root / "坏.pdf", "打不开|一页也没有"), (self.root / "空.pdf", "一页也没有"), (self.root / "无.pdf", "找不到"), (self.root, "文件夹")):
            with self.subTest(source.name), self.assertRaisesRegex(SafeStop, said):
                prepare(source, self.root)


class Shelf(Case):
    def test_same_book_keeps_progress(self):
        source = epub(self.root / "我的 书：上.epub".replace("：", "_"), {"a.xhtml": doc("<p>一</p>")})
        book, m = prepare(source, self.root)
        self.assertRegex(book.parent.name, r"^我的_书_上-[0-9a-f]{12}$")
        desk = contracts.Desk(book, contracts.DEFAULTS)
        s01_pages.run(desk, source, m)
        mine, blocks = {**m, "options": {"enable_ai_notes": True, "enable_guide": False}}, book / "底本.json"
        contracts.write_json(book / "00_manifest.json", mine)
        stamp = blocks.stat().st_mtime_ns
        moved = source.rename(self.root / "改名.epub")
        self.assertEqual(prepare(moved, self.root), (book, mine))
        s01_pages.run(desk, moved, m)
        self.assertEqual(blocks.stat().st_mtime_ns, stamp)
        legacy = book.parent.rename(book.parent.with_name("旧档-" + m["source_sha256"]))
        self.assertEqual(prepare(moved, self.root), (legacy / "办理", mine))
        self.assertEqual((legacy / "办理/底本.json").stat().st_mtime_ns, stamp)
        self.assertEqual(list(legacy.parent.iterdir()), [legacy])

    def test_same_name_other_book(self):
        first = prepare(epub(self.root / "x.epub", {"a.xhtml": doc("<p>一</p>")}), self.root)[0]
        second = prepare(epub(self.root / "x.epub", {"a.xhtml": doc("<p>二</p>")}), self.root)[0]
        self.assertNotEqual(first, second)

    def test_command_line(self):
        source, out = epub(self.root / "a b.epub", {"a.xhtml": doc("<p>一</p>")}), io.StringIO()
        with redirect_stdout(out):
            inspect_book.estimate(source, contracts.DEFAULTS)
        for said in ("输入 Token", "输出 Token", "不花额度"):
            self.assertIn(said, out.getvalue())
        with self.assertRaises(SafeStop):
            inspect_book.estimate(self.root / "没有.pdf", contracts.DEFAULTS)


class Old(HTMLParser):
    """调研基线的数法：只数标题、段落、列表项。"""
    def __init__(self, text):
        super().__init__()
        self.on, self.found = None, []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        if re.fullmatch("h[1-6]|p|li", tag):
            self.on = tag
            self.found.append("")

    def handle_endtag(self, tag):
        self.on = None if tag == self.on else self.on

    def handle_data(self, data):
        if self.on:
            self.found[-1] += data


class RealBooks(Case):
    def sample(self, name):
        if not (SAMPLES / name).is_file():
            self.skipTest("本机没有这份样书")
        return SAMPLES / name

    def test_misery_of_boots(self):
        source = self.sample("This Misery of Boots.epub")
        book, m = prepare(source, self.root)
        index = s01_pages.run(contracts.Desk(book, contracts.DEFAULTS), source, m)
        out = read_json(book / "底本.json")
        texts = [[b["text"] for b in out["blocks"] if b["start_page"] == p["page"] and b["text"]] for p in index["pages"]]
        base = []
        with zipfile.ZipFile(source) as z:
            for p, mine in zip(index["pages"], texts):
                raw = z.read(p["src"]).decode()
                old = [t for t in (" ".join(t.split()) for t in Old(raw).found) if t]
                base.append(len(old))
                rest = iter(mine)
                self.assertTrue(all(t in rest for t in old), "基线里的块应当按原次序全部在内")
                whole = re.sub(r"<head.*?</head>|<!--.*?-->|<[^>]+>|\s", "", raw.split("?>", 1)[-1], flags=re.S)
                self.assertEqual(re.sub(r"\s", "", "".join(mine)), whole.replace("&amp;", "&"))
        self.assertEqual(base, [0, 32, 8, 12, 7, 12, 5])
        # 基线只数 h、p、li，漏掉直接写在 div 里的扉页、署名和许可证正文
        self.assertEqual([len(t) for t in texts], [0, 45, 8, 12, 7, 13, 51])
        self.assertEqual((sum(b["kind"] == "figure" for b in out["blocks"]), out["source_alerts"]), (2, []))
        self.assertEqual(sum(b["kind"] == "pub_meta" for b in out["blocks"]), 61)
        self.assertFalse((book / "ledger.jsonl").exists())

    def test_scans(self):
        for name, pages in (("达尔文_人类的由来_卷二_132-139页.pdf", 8), ("The Barbarism of Berlin.pdf", 112)):
            with self.subTest(name):
                _, m = prepare(self.sample(name), self.root)
                self.assertEqual((m["body_type"], m["total_units"]), ("pdf_scan_ocr", pages))


if __name__ == "__main__":
    unittest.main()
