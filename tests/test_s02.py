"""02 底本的离线回归。除一条走真实假进程外，其余在 drivers.call 处换成剧本，只验抄录、核漏、合卷与注号配对。"""
import copy, re, shutil, sys, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes import Case, claude, contracts
import drivers, s02_transcribe as s02
from PIL import Image

RECEIPT = {"provider": "claude-cli", "input_tokens": 1, "output_tokens": 1, "est_cost_usd": 0, "util_5h": 0.1, "util_7d": 0.1, "resets_at": None, "resets_7d": None, "overage": False, "paid": False}


def prose(tag, n):
    return " ".join(f"{tag}{i}" for i in range(n))


def B(kind, start, end=None, text="", note="", bbox=(0, 0, 0, 0), carry=False, still=False):
    return {"kind": kind, "level": int(kind == "heading"), "start_page": start, "end_page": end or start, "note_id": note, "bbox": list(bbox), "text": text, "illegible": [], "carry_over": carry, "still_open": still}


def W(*blocks):
    return {"blocks": [{"local_id": i, **b} for i, b in enumerate(blocks, 1)]}


def A(*pages):
    """每页 (页号, 头词数组或 None（空白）, 注号, 图数)。"""
    return {"pages": [{"page": p, "has_content": heads is not None, "anchors": heads or [], "footnote_ids": list(ids), "figure_count": f}
                      for p, heads, ids, f in pages]}


def head(text):
    return " ".join(text.split()[:5])


class Base(Case):
    def book(self, *raw, limit=None):
        """重起一本新书。raw 是各页原文字层，填数字表示没有文字层。"""
        shutil.rmtree(self.tmp / "book", ignore_errors=True)
        self.index = {"mode": "pdf_pages", "pages": [{"page": n, "img": self.png(f"01_pages/p{n:04d}.png", (100, 200)).relative_to(self.tmp / "book").as_posix(), "w": 100, "h": 200, "raw_word_count": len(w.split()) if isinstance(w, str) else 0, "raw_text": w if isinstance(w, str) else ""} for n, w in enumerate(raw, 1)]}
        self.sent = []
        return self.desk(limit=limit)

    def run_s02(self, desk, *script, upto=0):
        """盲看按页作答，抄录按剧本顺序；传字典时同一窗问几次都答同一份。"""
        from collections import deque
        from itertools import chain
        table = script[0] if ("copy", 1) in script[0] else None
        responses = table.values() if table else script
        looks = {row["page"]: row for row in chain.from_iterable(x.get("pages", []) for x in responses)}
        queue = deque(x for x in script if "blocks" in x)

        def call(cfg, slot, prompt, images, schema):
            kind = "look" if schema is contracts.AUDIT else "copy"
            labels = [label for label, _ in images]
            self.sent.append((kind, slot, prompt, labels))
            if kind == "look":
                self.assertLessEqual(len(labels), 8)
                return {"pages": [copy.deepcopy(looks.pop(int(label[1:]))) for label in labels]}, dict(RECEIPT)
            if table:
                return copy.deepcopy(table[kind, int(re.search(r"\d+", prompt.split("本次主责")[1])[0])]), dict(RECEIPT)
            if not queue:
                raise AssertionError(f"多发了一次 {kind}")
            return copy.deepcopy(queue.popleft()), dict(RECEIPT)
        with mock.patch.object(drivers, "call", call):
            out = s02.run(desk, self.index, upto)
        self.assertFalse(queue or looks and not table, "有剧本没有用上")
        return out

    def texts(self, out, kind="body"):
        return [b["text"] for b in out["blocks"] if b["kind"] == kind]

    def kinds(self):
        return [k for k, *_ in self.sent]


class Flow(Base):
    def test_假进程走通一窗(self):
        desk = self.book(50)
        self.play(claude(A((1, [head(prose("a", 50))], [], 0))), claude(W(B("body", 1, text=prose("a", 50)))))
        out = s02.run(desk, self.index)
        self.assertEqual((len(out["blocks"]), out["source_alerts"]), (1, []))
        self.assertEqual([r["requested_model"] for r in desk.rows], ["sonnet", "opus"])

    def test_跨窗接续与断词(self):
        desk = self.book(100, 100, 100, 100)
        one = W(B("body", 1, text=prose("a", 100)), B("body", 2, 3, prose("b", 190) + " Hip-", still=True), B("footnote", 2, 3, prose("n", 20), "45"))
        two = W(B("body", 3, 4, "parchia " + prose("c", 30), carry=True), B("body", 4, text=prose("d", 60) + " [45]"))
        out = self.run_s02(desk, one, A((1, [], [], 0), (2, [], ["45"], 0)), two, A((3, [], [], 0), (4, [], [], 0)))
        self.assertEqual([b["id"] for b in out["blocks"]], ["b0001", "b0002", "b0003", "b0004"])
        self.assertIn("b189 Hipparchia c0", out["blocks"][1]["text"])
        self.assertEqual((out["blocks"][1]["end_page"], out["blocks"][1]["still_open"]), (4, False))
        self.assertEqual([s[3] for s in self.sent], [["p1", "p2", "p3", "p4"], ["p1", "p2", "p3"], ["p2", "p3", "p4"]])
        self.assertIn("n19」为止", self.sent[2][2])
        self.assertIn("Hip-」，还没有完", self.sent[2][2])

    def test_续跑不重发_奇数页尾(self):
        desk = self.book(50, 50, 50)
        first = [W(B("body", 1, text=prose("a", 50)), B("body", 2, text=prose("b", 50))), A((1, [], [], 0), (2, [], [], 0), (3, [], [], 0))]
        trial = self.run_s02(desk, *first, upto=2)
        full = self.run_s02(self.desk(), W(B("body", 3, text=prose("c", 50))))
        self.assertEqual((full["blocks"][:2], len(self.sent)), (trial["blocks"], 3))
        self.assertEqual(self.sent[2][3], ["p2", "p3"])

    def test_空白页_整页图_同页多图(self):
        desk = self.book(0, 0, 0, 0)
        with Image.open(desk.path("01_pages/p0003.png")) as im:
            im = im.copy()
        im.paste("black", (10, 20, 50, 80))
        im.save(desk.path("01_pages/p0003.png"))
        out = self.run_s02(desk, W(B("figure", 2, bbox=(0, 0, 1000, 1000))), A((1, None, [], 0), (2, [], [], 1)),
                           W(B("figure", 3, bbox=(100, 100, 500, 400)), B("figure", 3, bbox=(500, 400, 1000, 1000))), A((3, [], [], 2), (4, None, [], 0)))
        self.assertEqual(out["blank_pages"], [1, 4])
        self.assertEqual([s[3] for s in self.sent if s[0] == "copy"], [["p2", "p3"], ["p2", "p3"]])
        self.assertEqual(out["source_alerts"], [])
        shots = [Image.open(desk.path(b["fig_webp"])).convert("L") for b in out["blocks"]]
        self.assertEqual([im.size for im in shots], [(100, 200), (40, 60), (50, 120)])
        self.assertLess(shots[1].getextrema()[1], 40, "裁片带进了框外的内容")
        self.assertGreater(shots[2].getextrema()[0], 215)


class Money(Base):
    def test_抄好的底本停车时不能丢(self):
        """每次只准发一笔，盲看落盘后重新开工只补抄录。"""
        copied, look = W(B("body", 1, text=prose("a", 50))), A((1, [], [], 0))
        desk = self.book(50, limit=1)
        with self.assertRaises(contracts.SafeStop):
            self.run_s02(desk, look)
        out = self.run_s02(self.desk(limit=1), copied)
        self.assertEqual((len(out["blocks"]), self.kinds()), (1, ["look", "copy"]))

    def test_重读前停车不多花一次(self):
        desk = self.book(50, limit=2)
        with self.assertRaises(contracts.SafeStop):
            self.run_s02(desk, W(B("body", 1, text=prose("a", 50))), A((1, [], ["1"], 0)))
        self.run_s02(self.desk(), W(B("body", 1, text=prose("a", 40)), B("footnote", 1, text=prose("n", 10), note="1")))
        self.assertEqual(self.kinds(), ["look", "copy", "copy"])

    def test_对得上就不重读(self):
        """多抄一块不报警，页首半段也拿头词核对。"""
        h, a = head(prose("h", 9)), head(prose("a", 190))
        for name, first in {"多一块": (1, [h], [], 0), "首页半段": (1, [a], [], 0), "刚好": (1, [h, a], [], 0)}.items():
            with self.subTest(name):
                self.run_s02(self.book(100, 100), W(B("body", 1, text=prose("h", 9)), B("body", 1, 2, prose("a", 190))), A(first, (2, [], [], 0)))
                self.assertEqual(self.kinds(), ["look", "copy"])

    def test_旧版盲看少几项就补问(self):
        desk = self.book(50)
        contracts.write_json(desk.path("02_source/audit_0001_0001.json"), {"pages": [{"page": 1, "new_block_starts": 1, "footnote_ids": [], "figure_count": 0}]})
        self.run_s02(desk, W(B("body", 1, text=prose("a", 50))), A((1, [], [], 0)))
        self.assertEqual(self.kinds(), ["look", "copy"])

    def test_程序用不到的序号不该引发重派(self):
        desk, win = self.book(50), W(B("body", 1, text=prose("a", 50)))
        win["blocks"][0]["local_id"] = 0
        self.run_s02(desk, win, A((1, [], [], 0)))

    def test_索引页不该每窗重读(self):
        desk = self.book(200)
        self.run_s02(desk, W(B("pub_meta", 1, text=prose("a", 200))), A((1, [head(prose("a", 200))], [], 0)))

    def test_注号写法不同不该重读(self):
        for mine, seen, body in (("[45]", "45", "45"), ("45.", "45", "45"), ("¹", "1", "1"), ("*", "∗", "*")):
            with self.subTest(f"{mine} 与 {seen}"):
                desk = self.book(60)
                out = self.run_s02(desk, W(B("body", 1, text=prose("a", 50) + f"[{body}]"), B("footnote", 1, text=prose("n", 10), note=mine)), A((1, [], [seen], 0)))
                self.assertEqual(out["source_alerts"], [])

    def test_重办前窗不作废全部译文(self):
        """run_book 告诉读者“底本文字有变的段落要重译”，可多出一块，其后编号全移位，未变的段落也认不回来。"""
        desk, old = self.book(50), [{"id": f"b{i:04d}", "text": prose(f"t{i}x", 9)} for i in range(1, 6)]
        contracts.write_json(desk.path("译文.json"), {"items": [{"id": b["id"], "en_sha": contracts.digest(b["text"]), "zh": "译", "status": "ok"} for b in old], "doubts": []})
        new = [{"id": f"b{i:04d}", "text": t} for i, t in enumerate(["new heading"] + [b["text"] for b in old], 1)]
        s02.align(old, new)
        self.assertEqual(len(contracts.load_trans(desk, new)[0]), 5)


class Loss(Base):
    TAIL = "the quick brown fox jumps over the lazy dog near river banks"
    JSTOR = "This content was downloaded from JSTOR by a library patron on this date. All use is subject to the terms and conditions posted on the website."
    HATHI = "Digitized by HathiTrust. Downloaded for personal use only. Original held by a member library. Please see the digital library website for additional information."

    def test_漏抄一整段要有提醒(self):
        """照 V1 真书的分量，第 2 窗里约 300 词的一段整个没抄，段数只差一。"""
        one, look = W(B("body", 1, text=prose("a", 300)), B("body", 2, 3, prose("b", 230))), A((1, [], [], 0), (2, [], [], 0))
        full = [B("body", 3, 4, prose("c", 320)), B("heading", 4, text="TITLE"), B("body", 4, 5, prose("d", 450))]
        for name, blocks, clean in (("齐全", full, True), ("漏第一段", full[1:], False), ("漏最后一段", full[:2], False)):
            with self.subTest(name):
                b, d = prose("b", 230).split(), prose("d", 450).split()
                desk = self.book("HEAD 1 " + prose("a", 300), "HEAD 2 " + " ".join(b[:180]), "HEAD 3 " + " ".join(b[180:]) + " " + " ".join(prose("c", 320).split()[:270]),
                                 "HEAD 4 " + " ".join(prose("c", 320).split()[270:]) + " TITLE " + " ".join(d[:250]), "HEAD 5 " + " ".join(d[250:]), "")
                out = self.run_s02(desk, {("copy", 1): one, ("look", 1): look, ("copy", 3): W(*blocks),
                                          ("look", 3): A((3, [head(" ".join(b[180:])), head(prose("c", 320))], [], 0),
                                                         (4, ["TITLE", head(prose("d", 450))], [], 0), (5, [], [], 0))}, upto=4)
                self.assertEqual(out["source_alerts"] == [], clean)

    def drops(self):
        """独审点名的漏法。每项是 (各页文字层, 齐全的块, 漏掉第几块, 盲看)。"""
        long, short = prose("c", 300), prose("k", 12)
        fig = B("figure", 1, bbox=(0, 0, 500, 500))
        cases = {"纯扫描漏长段": ((0, 0), [B("body", 1, text=prose("a", 90)), B("body", 2, text=long), B("body", 2, text=prose("d", 80))], 1, A((1, [], [], 0), (2, [head(long)], [], 0))),
                "纯扫描漏首页一段": ((0, 0), [B("body", 1, text=prose("h", 20)), B("body", 1, text=long), B("body", 2, text=prose("d", 80))], 1, A((1, [head(prose("h", 20)), head(long)], [], 0), (2, [], [], 0))),
                "纯扫描漏图说": ((0,), [B("body", 1, text=prose("a", 90)), fig, B("caption", 1, text=short)], 2, A((1, [head(short)], [], 1))),
                "有文字层漏短图说": ((prose("a", 90) + " " + short,), [B("body", 1, text=prose("a", 90)), fig, B("caption", 1, text=short)], 2, A((1, [head(short)], [], 1))),
                "有文字层漏短段": ((prose("a", 300) + " " + short,), [B("body", 1, text=prose("a", 300)), B("body", 1, text=short)], 1, A((1, [head(short)], [], 0)))}
        self.assertEqual(tuple(len(contracts.words(t)) for t in (self.JSTOR, self.HATHI)), (26, 23))
        missing_section = "Mist drifted across the harbour before sunrise."
        imprint = "An independent publishing statement."
        for name, left, right in (("双水印漏段", self.JSTOR, self.HATHI), ("混合窗漏整页", prose("a", 200), self.HATHI)):
            mixed = name.startswith("混合")
            full = [B("body", 1, text=prose("a", 200)), B("body", 2, text=missing_section)]
            anchors = [head(missing_section)]
            if not mixed:
                full.append(B("pub_meta", 2, text=imprint))
                anchors.append(head(imprint))
            cases[name] = ((left, right), full, 1, A((1, [head(full[0]["text"])], [], 0), (2, anchors, [], 0)))
        return cases

    def test_漏一块就重读_补齐后不留提醒(self):
        for name, (raw, whole, gone, look) in self.drops().items():
            with self.subTest(name):
                out = self.run_s02(self.book(*raw), W(*whole[:gone], *whole[gone + 1:]), look, W(*whole))
                self.assertEqual((self.kinds(), len(out["blocks"]), out["source_alerts"]), (["look", "copy", "copy"], len(whole), []))
                self.assertIn("对着页图核实", self.sent[-1][2])

    def test_重读仍漏_成书里标得出页(self):
        import s06_render
        for name, (raw, whole, gone, look) in self.drops().items():
            with self.subTest(name):
                desk, bad = self.book(*raw), W(*whole[:gone], *whole[gone + 1:])
                out = self.run_s02(desk, bad, look, bad)
                page = whole[gone]["start_page"]
                self.assertEqual([a["page"] for a in out["source_alerts"]], [page])
                for file, data in {"01_pages/index.json": self.index, "00_manifest.json": {"format": "pdf", "source_name": "假书.pdf", "total_units": len(raw)}, "05_notes/05_approved.json": contracts.NOTES_OFF,
                                   "03_glossary.json": {"book_title_zh": "假书", "author_zh": "", "headings": [], "terms": []},
                                   "译文.json": {"items": [{"id": b["id"], "en_sha": contracts.digest(b["text"]), "zh": "译文", "status": "ok"} for b in out["blocks"] if b["text"]], "doubts": []}}.items():
                    contracts.write_json(desk.path(file), data)
                import pymupdf
                with pymupdf.open() as doc:
                    for _ in raw:
                        doc.new_page(width=100, height=200)
                    doc.save(self.tmp / "假书.pdf")
                html = s06_render.run(desk, self.tmp / "假书.pdf", self.tmp / "out.html").read_text(encoding="utf-8")
                tail = html[html.index("底本核对时的提醒"):]
                self.assertTrue(tail.startswith("底本核对时的提醒（1）"))
                self.assertRegex(tail[:900], f"第 {page} 页</a>.*?可能漏抄")
                self.assertEqual("核漏较弱的页" in html, any(not isinstance(t, str) or len(contracts.words(t)) < 30 for t in raw))
                self.assertNotIn(head(whole[gone]["text"]), str(out["source_alerts"]))

    def test_水印页整页都是上一窗段落的下半段(self):
        desk = self.book(prose("a", 120), prose("b", 100), self.HATHI, prose("d", 100))
        continuation = "Storm clouds gathered over the headland"
        look = A((1, [], [], 0), (2, [], [], 0), (3, [continuation], [], 0), (4, [], [], 0))
        bad = W(B("body", 4, text=prose("d", 100)))
        out = self.run_s02(desk, look, W(B("body", 1, text=prose("a", 120)), B("body", 2, text=prose("b", 100))), bad, bad)
        self.assertEqual(self.kinds(), ["look", "copy", "copy", "copy"])
        self.assertIn(continuation, self.sent[-1][2])
        self.assertEqual([alert["page"] for alert in out["source_alerts"]], [3])
        self.assertNotIn(continuation, str(out["source_alerts"]))

    def test_头词核对短串须全等_长串容许断词和小错(self):
        self.assertFalse(s02.has_anchor("BRNO", s02.anchor_words("BRNA")))
        self.assertTrue(s02.has_anchor("A north-east[¹] wind is rising", s02.anchor_words("a north east wind is rlsing")))
        self.assertFalse(s02.has_anchor("A north-east wind is rising", s02.anchor_words("The frost broke next morning")))

    def test_单页尾窗漏抄要有提醒(self):
        desk = self.book(prose("a", 100), prose("b", 100), prose("c", 400))
        out = self.run_s02(desk, {("copy", 1): W(B("body", 1, text=prose("a", 100)), B("body", 2, 3, prose("b", 110))), ("look", 1): A((1, [], [], 0), (2, [], [], 0)),
                                  ("copy", 3): W(B("body", 3, text=prose("c", 10))), ("look", 3): A((3, [], [], 0))})
        self.assertNotEqual(out["source_alerts"], [])

    def test_页眉与错字逐窗累积也不误报(self):
        """曾按累计词数推算下限，页眉词一窗窗攒起来，办到后面窗窗误报，每窗白付一次重读。"""
        sour = lambda t: re.sub(r"(\w+[37])\b", r"\1zz", t)
        desk = self.book(*(f"SEXUAL SELECTION BIRDS PART II {p} " + sour(prose(f"w{p}x", 90)) for p in range(1, 41)))
        table = {}
        for p in range(1, 41, 2):
            table["copy", p] = W(*(B("body", q, text=prose(f"w{q}x", 90)) for q in (p, p + 1)))
            table["look", p] = A((p, [], [], 0), (p + 1, [], [], 0))
        self.assertEqual((self.run_s02(desk, table)["source_alerts"], self.kinds().count("copy"), self.kinds().count("look")), ([], 20, 5))

    def test_漏整页或漏图漏注要重读(self):
        good = W(B("body", 1, text=prose("a", 90)), B("figure", 2, bbox=(0, 0, 500, 500)), B("footnote", 2, text=prose("n", 90), note="*"))
        look = A((1, [], [], 0), (2, [], ["*"], 1))
        for drop in (1, 2):
            with self.subTest(drop):
                desk = self.book(100, 100)
                bad = W(*[{k: v for k, v in b.items() if k != "local_id"} for i, b in enumerate(good["blocks"]) if i != drop])
                out = self.run_s02(desk, bad, look, good)
                self.assertEqual(len(out["blocks"]), 3)
                self.assertIn("对着页图核实", self.sent[-1][2])

    def test_重读仍不合只记提醒(self):
        desk = self.book(0)
        win = W(B("body", 1, text="a b"))
        out = self.run_s02(desk, win, A((1, ["The keeper watched the waves"], [], 0)), win)
        self.assertEqual((self.kinds(), len(out["source_alerts"])), (["look", "copy", "copy"], 1))

    def test_重读交坏件时保住头一稿(self):
        desk = self.book(0)
        out = self.run_s02(desk, W(B("body", 1, text="a b")), A((1, ["The keeper watched the waves"], [], 0)), W(B("body", 9, text="bad")))
        self.assertEqual(self.texts(out), ["a b"])

    def worse(self, *raw):
        """头一稿齐全，只是盲看认错一个注号；重读迎合了注号，却少了两段正文。"""
        body = [B("body", 1, text=prose(t, 45)) for t in "abc"] + [B("body", 2, text=prose("d", 45))]
        first = W(*body, B("footnote", 2, text=prose("n", 9), note="45"))
        again = W(body[0], body[3], B("footnote", 2, text=prose("n", 9), note="46"))
        heads = [head(b["text"]) for b in body[1:3]] if raw[0] else [head(body[1]["text"])]
        return len(self.texts(self.run_s02(self.book(*raw), first, A((1, heads, [], 0), (2, [], ["46"], 0)), again)))

    def test_重读出入更多时不顶替(self):
        self.assertEqual(self.worse(100, 100), 4)

    def test_重读出入一样多也不能丢段(self):
        self.assertEqual(self.worse(0, 0), 4, "两稿都只有一条出入，漏段的那稿顶替了齐全的")

    def test_隔着整页插图的未完段要交给下一窗(self):
        """段落停在第 2 页尾，第 3 页是整页图，余下在第 4 页。下一窗既不知情，又被告知不抄延续的内容。"""
        desk = self.book(100, 100, 0, 100)
        one = W(B("body", 1, 2, prose("a", 200), still=True))
        two = W(B("figure", 3, bbox=(0, 0, 1000, 1000)), B("body", 4, text=prose("c", 100), carry=True))
        out = self.run_s02(desk, one, A((1, [], [], 0), (2, [], [], 0)), two, A((3, [], [], 1), (4, [], [], 0)))
        self.assertIn("还没有完", self.sent[2][2])
        self.assertEqual(self.texts(out), [prose("a", 200) + " " + prose("c", 100)])

    def test_误报未完不能把全书卡死(self):
        """段落恰好在页尾结束却被标成未完：下一窗无从接续，如实交件两次都被拒，重跑还是一样。"""
        desk = self.book(100, 100, 100, 100)
        one = W(B("body", 1, 3, prose("a", 300), still=True))
        out = self.run_s02(desk, {("copy", 1): one, ("look", 1): A((1, [], [], 0), (2, [], [], 0)), ("copy", 3): W(B("body", 4, text=prose("c", 100))), ("look", 3): A((3, [], [], 0), (4, [], [], 0))})
        self.assertNotEqual(out["source_alerts"], [])

    def silent(self, *second):
        """第 1 窗的正文与脚注 7 都没完。第 2 窗交来 second，既没拒收也没提醒才算悄悄放过。"""
        one = W(B("body", 1, text=prose("a", 9) + "[7]"), B("body", 2, 3, prose("b", 9), still=True), B("footnote", 2, 3, prose("n", 9), "7", still=True))
        table = {("copy", 1): one, ("look", 1): A((1, [], [], 0), (2, [], ["7"], 0)), ("copy", 3): W(*second), ("look", 3): A((3, [], [], 0), (4, [], [], 0))}
        try:
            return not self.run_s02(self.book(0, 0, 0, 0), table)["source_alerts"]
        except contracts.BadDelivery:
            return False

    def test_未完的正文与脚注要各有下文(self):
        self.assertTrue(self.silent(B("body", 3, text="rest", carry=True), B("footnote", 3, text="rest", note="7", carry=True)))

    def test_少了脚注的下文要察觉(self):
        self.assertFalse(self.silent(B("body", 3, text="rest", carry=True)))

    def test_两段正文续抄不能顶替脚注的下文(self):
        self.assertFalse(self.silent(B("body", 3, text="rest", carry=True), B("body", 4, text="more", carry=True)))

    def test_两条未完脚注各接各的(self):
        desk = self.book(0, 0, 0, 0)
        one = W(B("body", 1, text="x [7] y [8]"), B("footnote", 2, 3, "seven", "7", still=True), B("footnote", 2, 3, "eight", "8", still=True))
        two = W(B("footnote", 3, text="SEVEN", note="7", carry=True), B("footnote", 3, text="EIGHT", note="8", carry=True))
        out = self.run_s02(desk, one, A((1, [], [], 0), (2, [], ["7", "8"], 0)), two, A((3, [], [], 0), (4, [], [], 0)))
        self.assertEqual(self.texts(out, "footnote"), ["seven SEVEN", "eight EIGHT"])

    def test_一段跨两页各有一个星号(self):
        """配对的键是（块，注号），一块里两个同号只能配一条，读者点第二个星号看到的是第一条注。"""
        notes = [B("footnote", n, text=f"note {n}", note="*") for n in (1, 2)]
        out = self.run_s02(self.book(0, 0), W(B("body", 1, 2, "a[*] b[*]"), *notes), A((1, [], ["*"], 0), (2, [], ["*"], 0)))
        self.assertEqual(out["source_alerts"], [])

    def test_单独重办前一窗后接缝要对得上(self):
        """设计 2.3 允许删单个 JSON 重办。前窗这次把段落抄完了，后窗的续抄就成了没头的重复段。"""
        desk = self.book(100, 100, 100, 100)
        look = A((1, [], [], 0), (2, [], [], 0))
        after = {("look", 1): look, ("look", 3): A((3, [], [], 0), (4, [], [], 0))}
        self.run_s02(desk, {**after, ("copy", 1): W(B("body", 1, 3, prose("a", 290), still=True)), ("copy", 3): W(B("body", 3, text=prose("z", 10), carry=True), B("body", 4, text=prose("c", 90)))})
        desk.path("02_source/win_0001_0002.json").unlink()
        out = self.run_s02(self.desk(), {**after, ("copy", 1): W(B("body", 1, 3, prose("a", 290) + " " + prose("z", 10))), ("copy", 3): W(B("body", 4, text=prose("c", 90)))})
        self.assertTrue(prose("z", 10) not in self.texts(out) or out["source_alerts"], "重复段混进底本，没有任何提醒")

    def test_重抄已收内容要拦下(self):
        claimed = [("body", "", self.TAIL, False)]
        self.assertNotEqual(s02.check_window(W(B("body", 3, text="Then " + self.TAIL + ".")), [3, 4], 8, claimed), [])
        self.assertEqual(s02.check_window(W(B("body", 3, text="Something else entirely")), [3, 4], 8, claimed), [])

    def test_重抄时读错一个字母也要认得出(self):
        win = W(B("body", 3, text="Then " + self.TAIL.replace("lazy", "Iazy") + "."))
        self.assertNotEqual(s02.check_window(win, [3, 4], 8, [("body", "", self.TAIL, False)]), [])

    def test_坏件逐项拦下(self):
        ok = B("body", 3, text="t")
        for bad in (B("body", 2, text="t"), B("body", 3, 6, "t"), B("body", 4, 3, "t"), B("body", 3, text=" "), B("footnote", 3, text="t"), B("figure", 3), B("figure", 3, bbox=(0, 0, 1001, 5)), B("body", 3, text="t", carry=True)):
            self.assertNotEqual(s02.check_window(W(ok, bad), [3, 4], 8, []), [], bad)
        self.assertNotEqual(s02.check_window(W(B("body", 3, 4, "t")), [3], 3, []), [])


class Notes(unittest.TestCase):
    def pair(self, *blocks):
        blocks = [{"id": f"b{i}", **b} for i, b in enumerate(blocks)]
        return contracts.pair_notes(blocks)

    def test_符号注号每页重复(self):
        got = self.pair(B("body", 1, text="a[*] b[†]"), B("footnote", 1, text="n", note="*"), B("footnote", 1, text="n", note="†"), B("body", 2, text="c[*]"), B("footnote", 2, text="n", note="*"))
        self.assertEqual(got, ({("b0", "*"): "b1", ("b0", "†"): "b2", ("b3", "*"): "b4"}, [], []))

    def test_跨页段里的第二个星号(self):
        """前一段用掉第 1 页的星号注，跨到第 2 页的这一段该配第 2 页那条。"""
        paired, _, idle = self.pair(B("body", 1, text="a[*]"), B("body", 1, 2, "b c[*]"), B("footnote", 1, text="n", note="*"), B("footnote", 2, text="n", note="*"))
        self.assertEqual((paired["b0", "*"], paired["b1", "*"], idle), ("b2", "b3", []))

    def test_章末注重新编号(self):
        blocks = [B("body", 1, text="a[1] b[2]"), B("footnote", 9, text="n", note="1"), B("footnote", 9, text="n", note="2"), B("body", 11, text="c[1]"), B("footnote", 20, text="n", note="1")]
        self.assertEqual(self.pair(*blocks), ({("b0", "1"): "b1", ("b0", "2"): "b2", ("b3", "1"): "b4"}, [], []))

    def test_章末注与下一章同页(self):
        """第 9 页上半是第一章的注，下半起第二章。两章的注不能对调。"""
        paired, *_ = self.pair(B("body", 1, text="a[1]"), B("footnote", 9, text="n", note="1"), B("body", 9, text="c[1]"), B("footnote", 20, text="n", note="1"))
        self.assertEqual(paired, {("b0", "1"): "b1", ("b2", "1"): "b3"})

    def test_数不齐时宁可不配(self):
        paired, lost, idle = self.pair(B("body", 1, text="a[1]"), B("body", 5, text="b[1]"), B("footnote", 20, text="n", note="1"))
        self.assertEqual((paired, len(lost), len(idle)), ({}, 2, 1))

    def test_编辑补字不是注号(self):
        """学术书引文里 [t]he、say[s] 极常见，当成注号会报一串缺注，译校的注号硬检也会反复退稿。"""
        self.assertEqual(contracts.note_marks("He say[s] that [t]he book[45] ends[*][12a]"), ["45", "*", "12a"])


if __name__ == "__main__":
    unittest.main()
