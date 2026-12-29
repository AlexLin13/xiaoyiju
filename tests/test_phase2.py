"""二期新增验收。PDF 内容和模型答卷均为本地构造。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pymupdf

from fakes import Case, contracts
import doctor
import drivers
import run_book
import s01_pages
import s02_transcribe
import s05_notes as notes
from test_s02 import B, W, A, RECEIPT, Base, prose


class IntakeAcceptance(Base):
    def test_blank_needs_both_independent_look_and_empty_text_layer(self):
        with pymupdf.open() as doc:
            doc.new_page()
            doc.new_page().draw_rect(pymupdf.Rect(-2, -2, 597, 844), color=None, fill=(0.72, 0.63, 0.55))
            p = doc.new_page()
            p.insert_text((55, 55), "I", fontsize=6)
            p = doc.new_page()
            p.insert_image(pymupdf.Rect(200, 300, 206, 306), stream=pymupdf.Pixmap(pymupdf.csRGB, 5, 5, bytes([11] * 75), False).tobytes("png"))
            doc.new_page().insert_text((55, 55), "T", fontsize=6)
            source = self.tmp / "test.pdf"
            doc.save(source)
        desk = self.desk()
        index = s01_pages.pdf_pages(desk, source)
        self.index = index
        self.sent = []
        seen = A((1, None, [], 0), (2, None, [], 0), (3, ["I"], [], 0), (4, [], [], 1), (5, None, [], 0))
        out = self.run_s02(desk, seen, W(B("body", 3, text="I"), B("figure", 4, bbox=(0, 0, 500, 500))),
                           W(B("body", 5, text="T")))
        self.assertEqual(out["blank_pages"], [1, 2])
        self.assertEqual(self.kinds(), ["look", "copy", "copy"])
        self.assertEqual([labels for step, _, _, labels in self.sent if step == "copy"], [["p3", "p4", "p5"], ["p4", "p5"]])

    def test_good_text_layer_still_gets_audit_and_word_loss_checks_tail(self):
        raw = prose("p", 200)
        good = W(B("body", 1, text=raw))
        seen = A((1, ["p0 p1 p2 p3"], [], 0))
        self.run_s02(self.book(raw), seen, good)
        self.assertEqual(self.kinds(), ["look", "copy"])
        self.run_s02(self.book(raw), seen, W(B("body", 1, text=prose("p", 80))), good)
        self.assertEqual(self.kinds(), ["look", "copy", "copy"])


class Options(unittest.TestCase):
    def test_step_slot_override_and_doctor_dedup(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            common = {"model": "different", "effort": "low"}
            contracts.write_json(path, {"ai_notes": True, "step_slots": {"transcribe": common, "notes": common, "translate": {"model": "text"}}})
            cfg = contracts.load_config(path.parent)
            self.assertEqual(contracts.model_slot(cfg, "transcribe"), common)
            self.assertEqual(contracts.model_slot(cfg, "review"), cfg["slots"]["fast"])
            jobs = doctor.slots_to_try(cfg)
            self.assertTrue(any(sees and {"transcribe", "notes"} <= set(names) for names, sees in jobs))
            self.assertTrue(any(not sees and "translate" in names for names, sees in jobs))
            contracts.write_json(path, {"step_slots": {"note_typo": common}})
            with self.assertRaisesRegex(contracts.SafeStop, "note_typo"):
                contracts.load_config(path.parent)

    def test_safe_title(self):
        self.assertEqual(run_book.safe_title(' 某书:卷一<>. '), "某书 卷一")
        self.assertEqual(run_book.safe_title("CON.txt"), "_CON.txt")


class Annotations(Case):
    def seed(self, long=False):
        desk = self.desk()
        lengths = (2500, 2500, 1) if long else (2499, 2500, 1)
        zhs = ["先读的独有字句。", "卡点甲在这里，卡点乙也在这里。", "之后才揭晓的独有字句。"]
        blocks = [{"id": f"b{n}", "kind": "body", "level": 0, "start_page": n, "end_page": n,
                   "text": prose(f"foreign{n}x", size)} for n, size in enumerate(lengths, 1)]
        contracts.write_json(desk.path("02_source", "02_blocks.json"), {"blocks": blocks})
        contracts.write_json(desk.path("译文.json"),
                             {"items": [{"id": b["id"], "en_sha": contracts.digest(b["text"]), "zh": z, "status": "ok"}
                                        for b, z in zip(blocks, zhs)], "doubts": []})
        return desk

    def fake(self, cfg, slot, prompt, images, schema):
        data = json.loads(prompt.split(notes.CHINESE)[-1])
        self.calls.append((slot, schema, data))
        if schema is notes.POINTS:
            self.assertNotIn("foreign", prompt)
            rows = data.get("译稿", []) if isinstance(data, dict) else data
            points = [{"block_id": "b2", "anchor_zh": a, "difficulty": "之后才揭晓的独有字句。"} for a in ("卡点甲", "卡点乙")]
            return {"points": points if any(x.get("id") == "b2" or "卡点" in x for x in rows) else []}, RECEIPT
        if schema is notes.DRAFT:
            self.assertNotIn("之后才揭晓的独有字句", prompt)
            self.assertEqual(data["截至卡点的译文"][-1]["id"], "b2")
            self.assertNotIn("也在这里", prompt)
            return {"notes": [{"id": x["id"], "skip": False, "text": f"{x['anchor_zh']}的解释。"} for x in data["锚点"]]}, RECEIPT
        if schema is notes.GUIDE:
            return {"title": "AI 导读", "paragraphs": ["留用", "整段删除"]}, RECEIPT
        if schema is notes.DECISIONS:
            return {"notes": [{"id": x["id"], "decision": "keep"} for x in data["本批"]]}, RECEIPT
        self.assertIs(schema, notes.FIRST_DECISIONS)
        self.assertEqual(schema["properties"]["notes"]["items"]["properties"]["decision"]["enum"], ["keep", "drop"])
        self.assertEqual(schema["properties"]["guide"]["properties"]["decision"]["enum"], ["keep", "drop", "drop_paragraphs"])
        return {"notes": [{"id": x["id"], "decision": "keep" if i == 0 else "drop"} for i, x in enumerate(data["本批"])],
                "guide": {"decision": "drop_paragraphs", "paragraphs": [2]}}, RECEIPT

    def test_short_boundary_physical_cut_and_end_review(self):
        self.calls = []
        desk = self.seed()
        desk.cfg["guide"] = True
        with mock.patch.object(drivers, "call", side_effect=self.fake):
            extra = notes.run(desk, enabled=True)
            self.assertEqual([schema for _, schema, _ in self.calls], [notes.POINTS, notes.DRAFT, notes.GUIDE, notes.FIRST_DECISIONS])
            self.assertEqual([x["text"] for x in extra["ai_notes"]], ["卡点甲的解释。"])
            self.assertEqual(extra["guide"]["paragraphs"], ["留用"])
            self.calls.clear()
            self.assertEqual(notes.run(desk, enabled=True), extra)
            self.assertEqual(self.calls, [])

    def test_long_book_drafts_candidates_then_global_plan(self):
        self.calls = []
        desk = self.seed(long=True)
        desk.cfg["guide"] = True
        with mock.patch.object(drivers, "call", side_effect=self.fake):
            progress = []
            desk.say = progress.append
            notes.run(desk, enabled=True)
            for stage in ("候选扫描", "规划", "写注", "导读", "终审"):
                self.assertIn("05 " + stage, str(progress))
        phases = [schema for _, schema, _ in self.calls]
        self.assertEqual(phases.count(notes.POINTS), 4)
        self.assertEqual(phases.count(notes.DRAFT), 1)


    def test_independent_switches(self):
        desk = self.seed()
        self.calls = []
        with mock.patch.object(drivers, "call", side_effect=self.fake):
            self.assertFalse(notes.run(desk)["enabled"])
            self.assertEqual(self.calls, [])
            desk.cfg["guide"] = True
            only_guide = notes.run(desk)
            self.assertTrue(only_guide["guide"])
            self.assertEqual(only_guide["ai_notes"], [])
            self.assertEqual([x[1] for x in self.calls], [notes.GUIDE, notes.FIRST_DECISIONS])
            self.calls.clear()
            desk.cfg.update(guide=False, ai_notes=True)
            only_notes = notes.run(desk)
            self.assertIsNone(only_notes["guide"])
            self.assertEqual(len(only_notes["ai_notes"]), 2)
            self.assertEqual([x[1] for x in self.calls], [notes.POINTS, notes.DRAFT, notes.DECISIONS])

    def test_LS05(self):
        self.calls = []
        desk = self.seed()
        desk.cfg["guide"] = True
        path = desk.path("02_source", "02_blocks.json")
        blocks = contracts.read_json(path)
        trans = contracts.read_json(desk.path("译文.json"))
        for b, item, title in zip(blocks["blocks"], trans["items"], ("前言", "第一章", "第二章")):
            b["kind"] = "front_matter" if title == "前言" else "heading"
            item["zh"] = title + "文" * 5000 + title + "末"
        contracts.write_json(path, blocks)
        contracts.write_json(desk.path("译文.json"), trans)
        with mock.patch.object(drivers, "call", side_effect=self.fake) as call:
            notes.run(desk)
            notes.run(desk)
            self.assertEqual(call.call_count, 2)
            extracts = self.calls[0][2]["卷首及各章首尾摘录"]
            self.assertEqual(sum(map(len, extracts)), 12000)
            for text, name in zip(extracts, ("前言", "第一章", "第二章"), strict=True):
                self.assertTrue(text.startswith(name) and text.endswith(name + "末"))
            self.assertIn("仅随文短注不得提前说破后文", call.call_args.args[2])
            self.assertIn("导读仅审", call.call_args.args[2])
