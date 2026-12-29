"""离线回归，只用合成书和假端。"""
import io, os, re, subprocess, sys, tempfile, unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
import pymupdf
from test_s02 import Base, B, W, A, RECEIPT, contracts, drivers, s02
from test_translate import Model
import test_render
import run_book, revise


class Windows(Base):
    def test_R1_guide_only_in_first_review(self):
        import json
        import s05_notes as notes

        desk = self.book(1)
        desk.cfg.update(guide=True, ai_notes=True)
        block = dict(B("body", 1, text="A quiet harbour."), id="b1")
        contracts.write_json(desk.path("02_source/02_blocks.json"), {"blocks": [block]})
        item = dict(id="b1", en_sha=contracts.digest(block["text"]), zh="静谧的港湾。", status="ok")
        contracts.write_json(desk.path("译文.json"), {"items": [item], "doubts": []})
        drafts = [dict(id=str(i), block_id="b1", anchor_zh="港湾", text="短注") for i in range(notes.REVIEW_SIZE + 1)]
        sent = {}

        def ask(step, name, slot, prompt, schema, *args, **kwargs):
            data = sent[name] = json.loads(prompt.split(notes.CHINESE)[-1])
            if name == "05_guide":
                return dict(title="导读", paragraphs=["导读正文"])
            result = dict(notes=[dict(id=x["id"], decision="keep") for x in data["本批"]])
            if data["导读"]:
                result["guide"] = dict(decision="keep", paragraphs=[])
            return result

        with patch.object(notes.Notes, "make_plan", return_value=[]), patch.object(notes.Notes, "write_notes", return_value=drafts), patch.object(desk, "ask", side_effect=ask) as calls:
            approved = notes.run(desk)
            self.assertEqual(notes.run(desk), approved)
            self.assertEqual(calls.call_count, 3)
        self.assertEqual(approved["ai_notes"], drafts)
        key = "卷首及各章首尾摘录"
        self.assertEqual(sent["05_guide"][key], [item["zh"]])
        self.assertEqual(sent["05_review_0001"]["书情"], sent["05_guide"])
        second = sent["05_review_0002"]
        self.assertNotIn(key, str(second))
        self.assertEqual(second["书情"], {k: v for k, v in sent["05_guide"].items() if k != key})

    def test_LS01(self):
        win = W(B("body", 1, text="A boat arrived at noon."))
        for noise in ("ab c d " * 100, "ab$$% " * 100):
            for heads, notes, figs in [([], [], 0), (["missing paragraph under the bridge"], [], 0),
                                       ([], ["1"], 0), ([], [], 1)]:
                lost = bool(heads or notes or figs)
                out = self.run_s02(self.book(noise), A((1, ["A boat arrived at noon"] + heads, notes, figs)),
                                   *([win] * (1 + lost)))
                self.assertEqual(self.kinds().count("copy"), 1 + lost)
                self.assertEqual(bool(out["source_alerts"]), lost)

    def test_LS02(self):
        self.assertFalse(contracts.note_marks("[t]he say[s] [a]"))
        for mark, core in zip(("*)", "**)", "* *)", "1)"), ("*", "**", "**", "1")):
            out = self.run_s02(self.book(1), A((1, [], [mark], 0)),
                               W(B("body", 1, text=f"Sea[{mark}]"), B("footnote", 1, text="Harbour", note=mark)))
            blocks = out["blocks"]
            self.assertEqual(blocks[0]["text"], f"Sea[{core}]")
            self.assertEqual(contracts.pair_notes(blocks), ({("b0001", core): "b0002"}, [], []))
            self.assertFalse(out["source_alerts"])
            case = test_render.RenderTest()
            case.setUp()
            try:
                text, page = case.render(blocks)
                self.assertIn("#ref1", page.links)
                self.assertIn("#b0002", page.links)
            finally:
                case.doCleanups()

    def test_LS07_LS04(self):
        desk = self.book(1, 1, 1, 1)
        out = self.run_s02(desk, A((1, None, [], 0), (2, [], [], 0),
                                   (3, ["New chapter starts here"], [], 0), (4, None, [], 0)),
                           W(B("body", 2, text="Here the story ends.", still=True)),
                           W(B("body", 3, text="New chapter starts here.")))
        self.assertIn("上一窗未完", str(out["source_alerts"]))
        self.assertEqual(self.kinds().count("copy"), 2)
        log = []
        desk.say = log.append
        s02.run(desk, self.index)
        self.assertEqual(log, ["02 底本：复用 2 窗"])
        contracts.write_json(desk.path("底本.json"), out)
        contracts.write_json(desk.path("03_glossary.json"), {"terms": []})
        args = run_book.parser().parse_args(["fix-page", "test", "4"])
        with patch.object(drivers, "call", side_effect=AssertionError), patch.object(s02, "run"), patch.object(revise.translate, "run"):
            revise.run(args, desk, self.tmp, dict(full=True, format="pdf", total_units=4), self.index)
        self.assertIn("改回炉前一页（上一窗）", str(log))


class Trial(unittest.TestCase):
    def command(self, root, *args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = run_book.main(list(args), root)
        self.assertEqual(code, 0, buf.getvalue())
        return buf.getvalue()

    def test_LS03_LS04_LS06(self):
        for first, end in ((15, 18), (31, 24), (1, 4)):
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                for name in ("待办区", "办书区", "成品区", "运行资料"):
                    (root / name).mkdir()
                self.command(root, "init", "--first")
                sentence = "Morning light fills the harbour."
                with pymupdf.open() as doc:
                    for n in range(1, 31):
                        page = doc.new_page(width=150, height=200)
                        if n >= first:
                            page.insert_text((10, 30), sentence, fontsize=7)
                    doc.save(root / "待办区/t.pdf")
                seen, model = [], Model()

                def fake(cfg, slot, prompt, images, schema):
                    if schema is contracts.AUDIT:
                        nums = [int(label[1:]) for label, _ in images]
                        seen.extend(nums)
                        return A(*[(n, [sentence] if n >= first else None, [], 0) for n in nums]), RECEIPT.copy()
                    if schema is contracts.WIN:
                        start = int(re.search(r"本次主责 p(\d+)", prompt)[1])
                        return W(*(B("body", n, text=sentence) for n in (start, start+1))), RECEIPT.copy()
                    return model(cfg, slot, prompt, images, schema)

                with patch.object(drivers, "call", fake):
                    log = self.command(root, "run", "t.pdf", "--trial", *(["--review"] if first == 1 else []))
                self.assertLessEqual(max(seen), 24)
                data = contracts.read_json(next(root.glob("办书区/*/办理/底本.json")))
                self.assertEqual(data["pages_done"], list(range(1, end+1)))
                html = next(root.glob("成品区/*.html")).read_text("utf8")
                if first <= end:
                    self.assertIn("译译", html)
                    self.assertIn("04 译校" if first == 1 else "04 初译", log)
                if first > 1:
                    self.assertIn("<details><summary>空白页原图", html)
                self.assertIn("核查摘要 · 缺译 0 · 底本提醒 0 · 译文存疑 0", html)
                for old in ("用了哪些模型，用了多少", "并没有另外付这笔钱", "没有译成的段落（0）"):
                    self.assertNotIn(old, html)

    def test_LS08(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(drivers, "call", side_effect=AssertionError):
            root = Path(folder)
            (root / "待办区").mkdir()
            (root / "运行资料").mkdir()
            for ocr in (False, True):
                with pymupdf.open() as doc:
                    image = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 20, 20), 0)
                    image.clear_with(210)
                    for _ in range(368):
                        p = doc.new_page()
                        p.insert_image(p.rect, pixmap=image, keep_proportion=False)
                        if ocr:
                            p.insert_textbox(p.rect, "word " * 188, fontsize=9, render_mode=3)
                    doc.save(root / "待办区/t.pdf")
                log = self.command(root, "look", "t.pdf")
                self.assertIn("机器识别" if ocr else "没有可用文字层", log)
                self.assertIn("未知", log)
                for stage, target in zip(("盲看", "抄录", "翻译"), (1239109, 4411321, 583456)):
                    lo, hi = re.search(stage + r" 请求 .*输入 Token (\d+)–(\d+)，输出 Token", log).groups()
                    self.assertLessEqual(int(lo), target)
                    self.assertGreaterEqual(int(hi), target)

    def test_LS09(self):
        for package in ("pymupdf", "PIL"):
            code = f"import sys,runpy;sys.modules['{package}']=None;runpy.run_module('run_book',run_name='__main__')"
            result = subprocess.run([sys.executable, "-c", code], cwd=Path(run_book.__file__).parent,
                                    capture_output=True, encoding="utf8",
                                    env={**os.environ, "PYTHONIOENCODING": "utf8"})
            self.assertEqual(result.returncode, 2)
            self.assertIn("pip install -r requirements.txt", result.stdout)
            self.assertNotIn("Traceback", result.stderr)

