"""成书一步的离线测试：书档全用假件，不发请求。"""
import html, json, re, shutil, sys, tempfile, unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

import pymupdf
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import s05_notes, s06_render
from contracts import DEFAULTS, NOTES_OFF, SafeStop, digest, read_json, write_json
from desk import Desk

EVIL = '</script><script>window.bad=1</script><img src=x onerror="bad()"> & "双引号" \'单引号\' {{ledger}} </style>'


def block(kind, text="", page=1, end=0, note="", level=0, **more):
    return {"kind": kind, "level": level, "start_page": page, "end_page": end or page, "note_id": note, "bbox": [0, 0, 0, 0], "text": text,
            "illegible": [], "still_open": False, "src_ref": "", "fig_webp": "", **more}


class Page(HTMLParser):
    """收集 id、链接、外部地址，并核对标签配对。"""
    VOID = {"meta", "img", "br", "link", "input", "hr"}

    def __init__(self, text):
        super().__init__()
        self.ids, self.links, self.srcs, self.tags, self.open, self.wrong = [], [], [], [], [], []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.tags.append((tag, a))
        self.ids += [a["id"]] if "id" in a else []
        self.links += [a["href"]] if "href" in a else []
        self.srcs += [a["src"]] if "src" in a else []
        if tag not in self.VOID:
            self.open.append(tag)

    def handle_endtag(self, tag):
        if not self.open or self.open.pop() != tag:
            self.wrong.append(tag)

    def has(self, cls):
        return [a for _, a in self.tags if cls in a.get("class", "").split()]


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.source, self.out = self.root / "假书.pdf", self.root / "成品" / "假书.html"

    def book(self, blocks, pages=1, layer=(), zh=None, skip=(), gaps=(), doubts=(), alerts=(), notes=None, rows=(), title="假书", epub=False):
        """layer 是 {页: [文字行]}，放进源 PDF 的文字层。"""
        book = self.root / "书档"
        for n, b in enumerate(blocks, 1):
            b["id"] = f"b{n:04d}"
            if b["kind"] == "figure" and b["fig_webp"] != "丢失":
                b["fig_webp"] = f"02_source/figures/{b['id']}.webp"
                (book / b["fig_webp"]).parent.mkdir(parents=True, exist_ok=True)
                Image.effect_noise((300, 200), 60).save(book / b["fig_webp"])
        if epub:
            write_json(book / "01_pages/index.json", {"mode": "epub_direct", "pages": [{"page": n, "src": "", "blocks": 1, "figures": 0} for n in range(1, pages + 1)]})
        else:
            layer, doc = dict(layer), pymupdf.open()
            (book / "01_pages").mkdir(parents=True, exist_ok=True)
            for n in range(1, pages + 1):
                page = doc.new_page(width=300, height=500)
                for k, line in enumerate(layer.get(n, [])):
                    page.insert_text((20, 40 + 20 * k), line, fontsize=9)
                page.get_pixmap(dpi=150).save(book / f"01_pages/p{n:04d}.png")
            doc.save(self.source)
            write_json(book / "01_pages/index.json", {"mode": "pdf_pages", "pages": [{"page": n, "img": f"01_pages/p{n:04d}.png", "w": 625, "h": 1042, "raw_word_count": 50 * (n in layer)} for n in range(1, pages + 1)]})
            write_json(book / "02_source/win_0001_0002.json", {"main": list(range(1, pages + 1)), "blocks": [], "alerts": []})
        write_json(book / "00_manifest.json", {"source_name": "假书.epub" if epub else "假书.pdf", "total_units": pages})
        write_json(book / "02_source/02_blocks.json", {"mode": "epub_direct" if epub else "pdf_pages", "blocks": blocks, "source_alerts": list(alerts)})
        write_json(book / "03_glossary.json", {"book_title_zh": title, "author_zh": "某人", "headings": [], "terms": []})
        items = [{"id": b["id"], "en_sha": digest(b["text"]), "zh": "" if b["id"] in gaps else (zh or {}).get(b["id"], "译" + b["text"]), "status": "gap" if b["id"] in gaps else "ok"}
                 for b in blocks if b["kind"] not in ("figure", "pub_meta") and b["id"] not in skip]
        write_json(book / "译文.json", {"items": items, "doubts": list(doubts)})
        write_json(book / "05_notes/05_approved.json", notes or NOTES_OFF)
        (book / "ledger.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return Desk(book, DEFAULTS)

    def render(self, *args, trial=False, **kw):
        s06_render.run(self.book(*args, **kw), self.source, self.out, trial=trial)
        text = self.out.read_text(encoding="utf-8")
        page = Page(text)
        self.assertEqual((page.open, page.wrong), ([], []), "标签没有配对")
        self.assertEqual(len(page.ids), len(set(page.ids)), "锚点重复")
        self.assertEqual([h for h in page.links if not h.startswith("#") or h[1:] not in page.ids], [], "链接落空")
        self.assertTrue(all(s.startswith("data:image/webp;base64,") for s in page.srcs))
        self.assertFalse(re.search(r"https?://|@import|url\(", text), "不许有外部地址")
        self.assertFalse(list(self.out.parent.glob("*.tmp")))
        return text, page

    def row_of(self, text, anchor):
        return next(r for r in text.split('<section class="row">') if f'id="{anchor}"' in r)

    def test_empty_notes_slot(self):
        desk = Desk(self.root, DEFAULTS)
        self.assertEqual(s05_notes.run(desk), NOTES_OFF)
        self.assertEqual(read_json(desk.path("05_notes/05_approved.json")), NOTES_OFF)

    def test_no_notes_centered_with_cross_page_doubt_and_no_imprint_doubt(self):
        text, _ = self.render([block("body", "printed paragraph", 8, 10, illegible=["unclear body"]),
                               block("pub_meta", "library label", 10, illegible=["unclear library label"])], pages=10)
        self.assertIn('class="single-column"', text)
        self.assertIn("第 8–10 页</a>", text)
        self.assertIn("译文存疑与字迹模糊处（1）", text)
        self.assertNotIn("unclear library label", text)

    def test_notes_sit_with_their_paragraph(self):
        text, page = self.render([block("body", "one[1] two[2] again[1]"), block("body", "plain"), block("footnote", "n1", note="1"), block("footnote", "n2" * 900, note="2"),
                                  block("body", "later[1]"), block("footnote", "idle", note="9")])
        row = self.row_of(text, "b0001")
        self.assertIn('id="b0003"', row)
        self.assertIn('id="b0004"', row)
        self.assertIn('id="b0002"', row, "没有注的段落并入上一行，给长注留地方")
        self.assertLess(row.index('id="b0003"'), row.index('id="b0002"'), "窄屏时注卡要紧跟自己的段落")
        self.assertEqual(text.count("译n1<"), 1, "同一条注只出一张卡")
        self.assertIn("见前文", self.row_of(text, "b0005"))
        self.assertIn("正文里没有找到注号", self.row_of(text, "b0006"))
        self.assertEqual(sum(h == "#b0003" for h in page.links), 4)  # 三处注号，一处“见前文”
        self.assertEqual(len(re.findall(r'href="#ref\d+"', row)), 4)

    def test_unmatched_marks_stay_visible(self):
        text, _ = self.render([block("body", "lost[7] and [s]he")])
        self.assertIn('class="mark lost" title="没有找到这条注">[7]', text)
        self.assertIn("[s]he", text)

    def test_only_footnotes(self):
        text, _ = self.render([block("footnote", "alone", note="1")])
        self.assertIn("译alone", text)

    def test_figure_and_caption_together(self):
        text, page = self.render([block("body", "a"), block("figure"), block("footnote", "n", note="1"), block("caption", "cap[1]"), block("figure"), block("body", "z"), block("figure", fig_webp="丢失")])
        plates = re.findall(r'<figure class="plate">.*?</figure>', text)
        self.assertEqual(len(plates), 3)
        self.assertRegex(plates[0], r'id="b0002".*id="b0004"')
        self.assertIn('id="b0003"', self.row_of(text, "b0004"))
        self.assertIn("这里的插图没有取到", plates[2])
        self.assertIn("插图没有取到", text.split("底本核对时的提醒")[1])
        self.assertEqual(len(page.has("plate")), 3)

    def test_heading_ranks_and_nav(self):
        text, _ = self.render([block("heading", "Chapter One", level=2), block("heading", "Part A", level=3), block("heading", "Of Birds.—", level=3), block("body", "x"), block("heading", "Chapter Two[1]", level=2),
                               block("footnote", "n", note="1")], zh={"b0003": "论鸟类。——"})
        for i, cls in (("b0001", "h1"), ("b0002", "h2"), ("b0003", "h4"), ("b0005", "h1")):
            self.assertRegex(text, f'class="{cls}" id="{i}"')
        self.assertIn(">论鸟类</h5>", text)
        strip = re.search(r'<div class="strip">(.*?)</div>', text)[1]
        self.assertEqual(re.findall(r"#(\w+)", strip), ["b0001", "b0005", "about"])
        self.assertNotIn("[1]", strip)
        self.assertEqual(len(re.findall(r'<li class="l\d">', text)), 5)

    def test_gap_shows_source(self):
        text, _ = self.render([block("body", "Untranslated <b>words</b>[1]."), block("footnote", "note", note="1"), block("heading", "Head", level=1)], gaps=("b0001", "b0002", "b0003"))
        self.assertIn("这一段没有译成", self.row_of(text, "b0001"))
        self.assertIn("Untranslated &lt;b&gt;words&lt;/b&gt;", self.row_of(text, "b0001"))
        self.assertIn("没有译成的段落（3）", text)

    def test_refuses_incomplete_book(self):
        for kw in ({"skip": ("b0002",)}, {"pages": 1}):
            with self.subTest(kw):
                desk = self.book([block("body", "a"), block("body", "b")], **kw)
                if "pages" in kw:
                    write_json(desk.path("01_pages/index.json"), {"mode": "pdf_pages", "pages": [{"page": n, "img": "", "w": 1, "h": 1, "raw_word_count": 0} for n in (1, 2, 3)]})
                with self.assertRaises(SafeStop) as got:
                    s06_render.run(desk, self.source, self.out)
                self.assertEqual(got.exception.code, "incomplete")
                self.assertFalse(self.out.exists())

    def test_trial_stops_at_last_translated(self):
        blocks = [block("body", "a[1] b[2]", 1), block("footnote", "n", 1, note="1"), block("body", "b", 2), block("footnote", "far", 2, note="2"), block("body", "secret", 3)]
        text, _ = self.render(blocks, pages=3, skip=("b0004", "b0005"), trial=True, alerts=[{"page": 3, "id": "", "msg": "第三页的提醒"}, {"page": 1, "id": "", "msg": "第一页的提醒"}])
        self.assertIn("这是试读版。</b>已办理第 2 页（全书共 3 页），全书尚未办完", text)
        self.assertNotIn("secret", text)
        self.assertIn("核查摘要 · 缺译 0", text)
        self.assertIn('title="这条注不在试读范围内">[2]', text)
        self.assertNotIn("第三页的提醒", text)
        self.assertIn("第一页的提醒", text)
        s06_render.run(self.book([block("body", "a")], skip=("b0001",)), self.source, self.out, trial=True)
        self.assertIn("本次未译到实质正文", self.out.read_text(encoding="utf-8"))

    def test_hostile_text_is_data(self):
        notes = {"enabled": True, "guide": {"title": EVIL, "paragraphs": [EVIL]}, "ai_notes": [{"id": EVIL, "block_id": "b0001", "anchor_zh": EVIL, "text": EVIL}]}
        text, page = self.render([block("body", EVIL + "[1]", illegible=[EVIL]), block("footnote", EVIL, note="1"), block("heading", EVIL + "\x00", level=1), block("figure"), block("caption", EVIL)],
                                 title=EVIL, notes=notes, gaps=("b0005",), alerts=[{"page": 1, "id": "", "msg": EVIL}], doubts=[{"id": "b0001", "kind": "term", "quote_zh": EVIL, "reason": EVIL}],
                                 rows=[{"step": EVIL, "batch_id": EVIL, "actual_model": EVIL, "ok": True}])
        self.assertEqual([t for t, _ in page.tags].count("script"), 1)
        self.assertFalse([a for _, a in page.tags if any(k.startswith("on") for k in a)])
        self.assertGreater(text.count(html.escape(EVIL)), 8)
        self.assertEqual(s06_render.esc("a\ud800\x00\x1bb"), "ab")
        self.assertRegex(text, r"Content-Security-Policy\" content=\"default-src 'none'; img-src data:;")

    def test_ai_notes_light_up(self):
        blocks = [block("body", "x[1]y"), block("footnote", "n", note="1"), block("body", "z")]
        zh = {"b0001": "甲乙丙[1]丁戊", "b0002": "注文里的典故"}
        ai = lambda b, anchor: {"id": "x", "block_id": b, "anchor_zh": anchor, "text": f"解释{anchor}"}
        notes = {"enabled": True, "guide": {"title": "AI 导读", "paragraphs": ["导读第一段"]}, "ai_notes": [ai("b0001", "乙丙[1]丁"), ai("b0001", "丙"), ai("b0002", "典故"), ai("b0003", "不在文中"), ai("b9999", "没有这块")]}
        text, page = self.render(blocks, zh=zh, notes=notes)
        self.assertEqual({a["id"] for a in page.has("ai")}, {"ai1", "ai2", "ai3", "ai4"})
        self.assertRegex(text, r'<span class="pin">丙</span>&#8288;<sup class="aimark" id="ain2">')
        self.assertIn('id="toggle"', text)
        self.assertRegex(text, r'<details class="guide"><summary>.*可能含剧透.*导读第一段')
        self.assertEqual(len(page.has("has-ai")), 1)
        text, page = self.render(blocks, zh=zh, notes={**notes, "enabled": False})
        self.assertFalse(page.has("ai") or page.has("guide") or page.has("has-ai") or 'id="toggle"' in text)
        self.assertIn('id="toggle-side"', text)
        self.assertIn('class="has-notes"', text)
        self.assertIn('<span class="hint">本书由 AI 翻译，重要引用请核对原书</span>', text)
        plain, _ = self.render([block("body", "no notes at all")])
        self.assertNotIn('id="toggle-side"', plain)
        self.assertIn('class="single-column"', plain)

    def test_source_strips(self):
        words = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike november oscar papa".split()
        first, second = " ".join(words[:8]), " ".join(words[8:])
        layer = {1: ["head line of the page here"] + ["filler text nobody asked about"] * 12 + [first], 2: [second] + ["other matter entirely on this page"] * 12}
        d = lambda i, why: {"id": i, "kind": "meaning", "quote_zh": "", "reason": why}
        text, page = self.render([block("body", f"{first} {second}", 1, 2), block("body", "words that are not in the layer at all", 2)], pages=2, layer=layer, doubts=[d("b0001", "甲"), d("b0001", "乙"), d("b0002", "丙")])
        shots = re.findall(r"<figcaption>(原书文件第 \d 页，[^<]*)", text)
        self.assertEqual(shots, ["原书文件第 1 页，本段所在的部分", "原书文件第 2 页，本段所在的部分", "原书文件第 2 页，整页"])
        self.assertEqual(text.count("data-shot="), 2, "同一张裁片不重复内嵌")
        self.assertEqual(len(page.srcs), 3)
        proofs = s06_render.Proofs(Desk(self.root / "书档", DEFAULTS), read_json(self.root / "书档/01_pages/index.json"), self.source)
        (top, bottom), b = proofs.band({**block("body", f"{first} {second}", 1, 2)}, 1), None
        proofs.doc.close()
        self.assertTrue(0.55 < top < 0.59 < 0.6 < bottom < 0.64, (top, bottom))  # 那一行在 300/500 处

    def test_no_text_layer_and_size_cap(self):
        doubts = [{"id": f"b{n:04d}", "kind": "missing", "quote_zh": "", "reason": "x"} for n in range(1, 7)]
        blocks = lambda: [block("body", f"p{n}", n // 2 + 1) for n in range(6)]
        text, page = self.render(blocks(), pages=3, doubts=doubts)
        self.assertEqual((len(page.srcs), text.count("data-shot=")), (3, 3))
        with mock.patch.object(s06_render, "PROOFS_MAX", len(page.srcs[0])):
            text, page = self.render(blocks(), pages=3, doubts=doubts)
            self.assertEqual(len(page.srcs), 1)
            self.assertIn("请翻看原书文件第 3 页", text)
        with mock.patch.object(s06_render, "PROOFS_MAX", 1):
            text, page = self.render(blocks(), pages=3, doubts=doubts)
            self.assertFalse(page.srcs)
            for n in range(1, 4):
                self.assertIn(f"请翻看原书文件第 {n} 页", text)
            self.assertNotIn("替换缓存", text)
            desk = self.book(blocks(), pages=3, doubts=doubts)
            desk.path("01_pages/p0002.png").unlink()
            with self.assertRaisesRegex(SafeStop, "证据图缺失") as error:
                s06_render.run(desk, self.source, self.out)
            self.assertEqual(error.exception.code, "incomplete")
        self.assertEqual(self.out.read_text(encoding="utf8"), text)
        plain = self.render([block("figure"), block("body", "a")])[1].srcs[0]
        with mock.patch.object(s06_render, "FIGURES_MAX", 1):
            self.assertLess(len(self.render([block("figure"), block("body", "a")])[1].srcs[0]), len(plain))

    def test_epub(self):
        text, page = self.render([block("body", "a", 1, src_ref="text/ch1.xhtml"), block("body", "b", 3, src_ref="text/ch3.xhtml")], pages=3, epub=True, doubts=[{"id": "b0002", "kind": "term", "quote_zh": "", "reason": "x"}])
        self.assertIn("原书位置：第 3 个章节文件，text/ch3.xhtml", text)
        self.assertIn("第 1–3 个章节文件", text)
        self.assertEqual(page.srcs, [])

    def test_colophon_from_ledger(self):
        row = {"step": "02_copy", "actual_model": "claude-opus-5-6", "input_tokens": 1000, "output_tokens": 200, "est_cost_usd": 0.5, "paid": False}
        text, _ = self.render([block("pub_meta", "copyright", 1), block("pub_meta", "ads", 2), block("body", "a", 3), block("pub_meta", "index", 5)], pages=5, rows=[
            {**row, "batch_id": "p1-2", "ok": False, "error_code": "rejected"}, {**row, "batch_id": "p1-2", "ok": True}, {**row, "batch_id": "p1-2-重读", "ok": True},
            {"step": "04_draft", "batch_id": "1", "ok": False, "error_code": "interrupted"}, {**row, "step": "04_draft", "batch_id": "1", "actual_model": "claude-sonnet-5-6", "ok": True}])
        self.assertIn("第 1–2、5 页", text)
        self.assertNotIn("copyright", text)
        self.assertIn('抄录底本</th><td>claude-opus-5-6</td><td>1</td><td>3</td><td>1</td><td>3,000</td><td>600</td>', text)
        self.assertIn("累计 4,800 Token", text)
        self.assertIn("另有 1 次请求没有拿到用量", text)
        self.assertRegex(text, r"按标价折算约合 2\.00 美元。计入订阅额度，未另行付费")

    def test_large_book(self):
        blocks = []
        for n in range(1, 401):
            blocks += [block("heading", f"Chapter {n}", n, level=1), block("body", f"text {n}[{n % 9 + 1}]" * 20, n), block("footnote", "note", n, note=str(n % 9 + 1))]
        text, page = self.render(blocks, pages=400, epub=True)
        self.assertEqual(len(page.has("note")), 400)
        self.assertLess(len(text), 2 << 20)

    def test_chapters_keep_adjacent_headings_together(self):
        rows = [
            {"id": "h1", "kind": "heading", "level": 1, "zh": "第一章"},
            {"id": "h2", "kind": "heading", "level": 2, "zh": "革命的构成"},
            {"id": "b1", "kind": "body", "level": 0, "zh": "正文第一段"},
            {"id": "h3", "kind": "heading", "level": 1, "zh": "第二章"},
            {"id": "h4", "kind": "heading", "level": 2, "zh": "公开动机"},
            {"id": "b2", "kind": "body", "level": 0, "zh": "正文第二段"},
        ]
        sizes = {r["id"]: 10 for r in rows}
        groups = [[r["id"] for r in g] for g in s05_notes.chapters(rows, sizes)]
        self.assertEqual(groups, [["h1", "h2", "b1"], ["h3", "h4", "b2"]])


if __name__ == "__main__":
    unittest.main()
