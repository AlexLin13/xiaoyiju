"""FT04 离线回放。只比较本机回件与底本，不把真书内容写入日志。"""
import hashlib
import json
from pathlib import Path
import random
import re
import shutil
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import contracts
from desk import Desk
from s01_epub import epub_direct
import drivers
import inspect_book
import s01_pages as pages
import s02_transcribe as vision
import s06_render
import safety
from test_intake import epub, doc, picture
from test_s02 import RECEIPT
import test_s02

WORK = ROOT / "work" / "replay"
SAMPLES = ROOT.parent / "样书"
ARCHIVE = ROOT.parents[1] / "历史区" / "二期过程资料.zip"


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def anchors(name):
    """659935 的盲看只有过程资料里留存，仅读取各页答卷。"""
    with zipfile.ZipFile(ARCHIVE, "r") as bundle:
        files = [n for n in bundle.namelist() if re.fullmatch(fr"c-anchor8/real/{name}_\d+_\d+\.json", n)]
        return {p["page"]: p for n in files for p in json.loads(bundle.read(n))["data"]["pages"]}


def on_hand(name):
    return (SAMPLES / (name + ".pdf")).is_file() and ARCHIVE.is_file()


class Replay(unittest.TestCase):
    def setUp(self):
        WORK.mkdir(exist_ok=True, parents=True)
        temp = tempfile.TemporaryDirectory(dir=WORK)
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.desk = Desk(self.home / "办书区/隔离/办理", contracts.DEFAULTS)
        safety.initialize(self.desk.home, None)
        self.desk.say = lambda msg: None

    def replay(self, name, count, expected, blanks):
        desk = self.desk
        source = Path(shutil.copyfile(SAMPLES / (name + ".pdf"), self.home / "book.pdf"))
        records = self.home / "回件"
        old = SAMPLES / "回放" / (name + "-二期书档") / "02_source"
        shutil.copytree(old, records, ignore=shutil.ignore_patterns("figures"))
        reference = contracts.read_json(records / "02_blocks.json")
        looks = anchors(name) if name == "659935" else {
            n: contracts.read_json(records / "02_look" / f"p{n:04d}.json") for n in range(1, count + 1)}
        sizes, seen = [], set()

        def answer(cfg, slot, prompt, images, schema):
            ns = [int(label[1:]) for label, _ in images]
            size = sum(p.stat().st_size for _, p in images)
            sizes.append((slot, len(ns), size))
            self.assertLessEqual(len(ns), 8)
            self.assertLessEqual(size, 7_300_000)
            if schema is contracts.AUDIT:
                self.assertFalse(seen.intersection(ns))
                seen.update(ns)
                return {"pages": [looks[n] for n in ns]}, dict(RECEIPT)
            self.assertIs(schema, contracts.WIN)
            self.assertTrue(seen.issuperset(ns))
            self.assertFalse(set(blanks).intersection(ns))
            start = int(prompt.split("本次主责 p")[1].split("。")[0].split("、")[0])
            first = start - (start - 1) % 2
            file = records / vision.window_name("win", [first, first + 1] if first < count else [first])
            return {"blocks": contracts.read_json(file)["blocks"]}, dict(RECEIPT)

        with patch.object(drivers, "call", side_effect=answer):
            index = pages.pdf_pages(desk, source)
            self.assertEqual(index["total"], count)
            bottom = vision.run(desk, index)
        self.assertEqual(seen, set(range(1, count + 1)))
        self.assertEqual(bottom["blank_pages"], blanks)
        self.assertEqual(len(bottom["blocks"]), expected)
        self.assertEqual(fingerprint(bottom["blocks"]), fingerprint(reference["blocks"]))
        self.assertEqual(bottom["source_alerts"], [])
        if name == "659935":
            figures = [b for b in bottom["blocks"] if b["kind"] == "figure"]
            self.assertEqual(len(figures), 5)
            self.assertTrue(all(desk.path(b["fig_webp"]).stat().st_size > 5000 for b in figures))
            pairs, lost, idle = contracts.pair_notes(bottom["blocks"])
            self.assertEqual((len(set(pairs.values())), lost, idle), (13, [], []))
        items = [{"id": b["id"], "en_sha": contracts.digest(b["text"]), "zh": "模拟译文", "status": "ok"}
                 for b in bottom["blocks"] if contracts.needs_zh(b)]
        contracts.write_json(desk.path("译文.json"), {"items": items, "doubts": []})
        with patch.object(drivers, "call", side_effect=AssertionError("重排不得派活")):
            html = s06_render.run(desk, source, self.home / "book.html").read_text(encoding="utf8")
        for n in blanks:
            self.assertTrue(f'原书文件第 {n} 页，整页' in html, f"缺第 {n} 页原图")
        counts = {slot: sum(s == slot for s, _, _ in sizes) for slot in ("audit", "transcribe")}
        self.assertEqual(counts, {"audit": 3, "transcribe": 8} if name == "111" else {"audit": 2, "transcribe": 7})
        contracts.write_json(WORK / (name + ".json"), {
            "pdf_sha256": inspect_book.sha(source), "pages": count, "blocks": expected,
            "same_as_reference": True, "source_alerts": 0, "blank_proofs": blanks,
            "max_images": max(n for _, n, _ in sizes), "max_bytes": max(s for _, _, s in sizes),
            "replay_calls": counts, "real_requests": 0})

    @unittest.skipUnless(on_hand("111"), "本机没有这份样书")
    def test_111(self):
        self.replay("111", 20, 33, [2, 15, 16, 17, 18, 20])

    @unittest.skipUnless(on_hand("659935"), "本机没有这份样书")
    def test_659935(self):
        self.replay("659935", 13, 69, [])

    @unittest.skipUnless(ARCHIVE.is_file(), "本机没有历史过程资料")
    def test_deletion_parity(self):
        """同一批回件分别去掉一块或一页，报警数不低于二期删除对照。"""
        result = {}
        for name in ("111", "659935"):
            # 111 的二期最终稿删过两处出版事务，删除试验须比对当时的 37 块原样本。
            with zipfile.ZipFile(ARCHIVE, "r") as bundle:
                prefix = next(n[:-len("01_pages/index.json")] for n in bundle.namelist()
                              if n.startswith("phase2-real/书档/" + name + "-") and n.endswith("/01_pages/index.json"))
                data = json.loads(bundle.read(prefix + "01_pages/index.json"))
                raw = {p["page"]: p["raw_text"] for p in data["pages"]}
                windows = [json.loads(bundle.read(n)) for n in sorted(bundle.namelist())
                           if n.startswith(prefix + "02_source/win_") and n.endswith(".json")]
            looks = anchors(name)
            for bare in (False, True):
                previous = None
                hits, whole_pages = [], []
                for window in windows:
                    ns = window["main"]
                    audit = [looks[n] for n in ns if looks[n]["has_content"]]
                    if not audit:
                        continue
                    claimed = vision.claimed_before(previous, ns[0])
                    def alarm(blocks):
                        return bool(vision.collide({"blocks": blocks}, audit, {} if bare else raw, claimed, previous))
                    blocks = window["blocks"]
                    self.assertFalse(alarm(blocks))
                    hits.extend(alarm(blocks[:i] + blocks[i+1:]) for i in range(len(blocks)))
                    for n in {b["start_page"] for b in blocks}:
                        whole_pages.append(alarm([b for b in blocks if b["start_page"] != n]))
                    previous = window
                self.assertEqual((len(whole_pages), sum(whole_pages)), (13, 13))
                self.assertEqual(len(hits), 37 if name == "111" else 71)
                self.assertGreaterEqual(sum(hits), 32 if name == "111" else 68 - int(bare))
                result[name + ("-bare" if bare else "-layer")] = {
                    "blocks": [sum(hits), len(hits)], "pages": [sum(whole_pages), len(whole_pages)]}
        contracts.write_json(WORK / "deletion.json", result)

    def test_look_boundaries(self):
        shots, index = [], {}
        for n, size in enumerate([1] * 8 + [3_650_000, 3_650_000, 1, 7_300_001], 1):
            file = self.home / f"p{n}.png"
            with file.open("wb") as f:
                f.truncate(size)
            index[n] = {"img": str(file)}
        def capture(step, batch, slot, prompt, schema, check, images):
            shots.append((len(images), sum(f.stat().st_size for _, f in images)))
            return test_s02.A(*[(int(label[1:]), None, [], 0) for label, _ in images])
        with patch.object(self.desk, "ask", side_effect=capture):
            vision.look_batch(self.desk, index, range(1, 12))
            with self.assertRaises(contracts.BadDelivery):
                vision.look_batch(self.desk, index, [12])
        self.assertEqual(shots, [(8, 8), (2, 7_300_000), (1, 1)])

    def test_truncated_pdf(self):
        source = self.home / "torn.pdf"
        rng = random.Random(42)
        with pymupdf.open() as pdf:
            for _ in range(6):
                page = pdf.new_page()
                image = pymupdf.Pixmap(pymupdf.csRGB, 240, 320, rng.randbytes(240 * 320 * 3), False)
                page.insert_image(page.rect, pixmap=image)
            data = pdf.tobytes()
        for cutoff in (0.5, 0.9):
            source.write_bytes(data[:int(len(data) * cutoff)])
            with self.subTest(cutoff=cutoff), self.assertRaises(contracts.SafeStop):
                inspect_book.look_pdf(source)

    def test_repeated_platform_text(self):
        for body in (False, True):
            path = self.home / f"marks{body}.pdf"
            with pymupdf.open() as pdf:
                for n in range(6):
                    page = pdf.new_page()
                    stamp = (test_s02.Loss.JSTOR, test_s02.Loss.HATHI)[n % 2]
                    page.insert_textbox(pymupdf.Rect(20, 690, 500, 800), stamp, fontsize=9)
                    if body:
                        page.insert_text((20, 50), "ink " * 25, fontsize=9)
                pdf.save(path)
            _, kind, count = inspect_book.look_pdf(path)
            self.assertEqual(kind, "pdf_digital" if body else "pdf_scan_blank")
            if body:
                self.assertEqual(count, 150)
                index = pages.pdf_pages(self.desk, path)
                self.assertEqual([p["raw_word_count"] for p in index["pages"]], [25] * 6)

    def test_external_dtd(self):
        for head in (b'<!DOCTYPE html SYSTEM "file:///never.dtd">', b'\x81<!DOCTYPE html [<!ENTITY x "bad">]>'):
            source = epub(self.home / "dtd.epub", {"a.xhtml": head + doc("<p>body</p>").encode()})
            with self.assertRaisesRegex(contracts.SafeStop, "DTD"):
                inspect_book.look_epub(source)
            source = epub(self.home / "nav.epub", {"a.xhtml": doc("<p>ink</p>"), "index.xhtml": head},
                          spine=["a.xhtml"], attrs={"index.xhtml": 'properties="nav"'})
            with self.assertRaisesRegex(contracts.SafeStop, "DTD"):
                inspect_book.look_epub(source)

    def test_identical_illustrations(self):
        img = picture()
        source = epub(self.home / "images.epub", {"a.xhtml": doc('<p>ink</p><img src="a.png"/><p>gap</p><img src="b.png"/>'),
                                                 "a.png": img, "b.png": img})
        epub_direct(self.desk, source)
        blocks = contracts.read_json(self.desk.path("底本.json"))["blocks"]
        figures = [b["fig_webp"] for b in blocks if b["kind"] == "figure"]
        self.assertEqual((len(figures), len(set(figures))), (2, 1))
        self.assertEqual(len(list(self.desk.path("02_source/figures").glob("*.webp"))), 1)

    def test_unchanged_repetitions(self):
        old = [{"id": str(i), "text": "same"} for i in range(5)]
        new = [{"text": "same"} for _ in old]
        new.append({"text": "new", "start_page": 2})
        vision.align(old, new)
        self.assertEqual(new[:-1], old)
