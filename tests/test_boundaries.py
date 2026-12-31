"""公开入口回归。全部模型调用被本地替身截获。"""
import contextlib
import io
import json
import shutil
import time
from unittest import mock

import fakes
from fakes import contracts, web
from test_intake import doc, epub
from test_translate import Model, block, RECEIPT
import doctor
import drivers
import quota
import run_book
import safety
import s02_transcribe
from contracts import read_json, write_json
from desk import Desk


class Boundary(fakes.Case):
    name = "sample.epub"

    def setUp(self):
        super().setUp()
        for name in ("待办区", "办书区", "成品区", "运行资料"):
            (self.tmp / name).mkdir()
        self.home = self.tmp / "运行资料"
        self.file = self.home / "安全.json"
        self.config = self.home / "config.json"
        self.source = epub(self.tmp / "待办区" / self.name, {"a.xhtml": doc(
            "<h1>The keeper</h1><p>keeper spoke today.</p><p>other thing here.</p><p>gap secret lives.</p>")})
        self.model = Model()
        self.fake = mock.patch.object(drivers, "call", side_effect=self.model)
        self.send = self.fake.start()
        self.addCleanup(self.fake.stop)
        self.out = self.tmp / "成品区/sample.html"

    def go(self, *args, code=0):
        with contextlib.redirect_stdout(io.StringIO()) as message:
            actual = run_book.main(list(args), self.tmp)
        self.assertEqual(actual, code, (args, message.getvalue()))
        return message.getvalue()

    def start(self):
        self.go("init", "--first")
        write_json(self.config, self.cfg())

    @property
    def current(self):
        return next((self.tmp / "办书区").glob("*/办理"))

    def test_FT01_format_and_first_use(self):
        for ext in ("md", "doc", "docx", "txt", "png", "jpg", "mobi"):
            other = self.source.with_suffix("." + ext)
            shutil.copyfile(self.source, other)
            for cmd in ("look", "run"):
                self.assertIn(run_book.inspect_book.UNSUPPORTED, self.go(cmd, other.name, code=3))
            self.assertEqual(other.read_bytes(), self.source.read_bytes())
        self.assertFalse(list((self.tmp / "办书区").iterdir()))
        self.assertIn("init", self.go("run", self.name, code=3))
        self.go("doctor", "--real", code=3)
        shelf = self.tmp / "旧/书档/旧书"
        shelf.mkdir(parents=True)
        hold = write_json(shelf / "在途请求.json", {"paid": True})
        self.go("init", "--legacy", str(shelf.parents[1]), code=3)
        self.assertEqual(read_json(shelf / "在途请求.json"), hold)
        (shelf / "在途请求.json").unlink()
        quota.append(shelf / "ledger.jsonl", {**RECEIPT, "util_5h": 1, "resets_at": time.time()+300})
        self.go("init", "--legacy", str(shelf.parents[1]))
        self.go("init", "--first", code=3)
        self.assertIn("额度", self.go("run", self.name, code=3))
        self.send.assert_not_called()

    def test_FT02_zero_matrix_and_doctor(self):
        self.start()
        for action in (["doctor", "--real"], ["run", self.name], ["run", self.name, "--trial"]):
            for cli, key in (("--limit", "limit"), ("--max-tokens", "max_total_tokens"), ("--max-usd", "max_cost_usd")):
                for config, arg in ((None, "0"), (5, "0"), (0, "5"), (0, "0")):
                    write_json(self.config, self.cfg(**{key: config}))
                    self.go(*action, cli, arg, code=3)
        self.send.assert_not_called()
        write_json(self.config, self.cfg())
        self.send.side_effect = lambda *a: (doctor.ANSWER, RECEIPT.copy())
        self.go("doctor", "--real", "--limit", "1", code=3)
        self.assertEqual(self.send.call_count, 1)
        self.send.side_effect = self.model
        self.go("run", self.name)
        self.send.reset_mock()
        for flag in ("--limit", "--max-tokens", "--max-usd"):
            self.go("retranslate", self.name, "--at", "b0002", flag, "0", code=3)
        self.send.assert_not_called()

    def test_FT03_bound_provider(self):
        self.start()
        self.go("run", self.name, "--limit", "1", code=3)
        self.assertEqual(self.send.call_count, 1)
        for alt in ("https-api", "codex-cli", "agy-cli"):
            write_json(self.config, self.cfg(alt, allow_paid_api=True, max_total_tokens=100000))
            self.assertIn("通道变更", self.go("run", self.name, code=3))
        self.assertEqual(self.send.call_count, 1)
        write_json(self.config, self.cfg())
        self.go("run", self.name)
        self.assertTrue(self.out.is_file())

    def test_FT03_inbox_after_power_loss(self):
        self.start()
        def answer(cfg, *args):
            cfg["hold"](RECEIPT)
            self.assertTrue(read_json(self.file)["pending"])
            return self.model(cfg, *args)
        self.send.side_effect = answer
        def interrupt(path, data):
            if path == self.file and data["rows"]:
                raise KeyboardInterrupt
            return write_json(path, data)
        with mock.patch.object(safety, "write_json", side_effect=interrupt):
            self.go("run", self.name, code=3)
        self.assertTrue(read_json(self.file)["pending"])
        self.go("run", self.name)
        self.assertEqual(self.model.count("glossary"), 1)
        self.assertEqual(self.model.count("draft"), 1)
        self.assertEqual(len(read_json(self.file)["rows"]), 2)

    def test_FT03_unproven_http_cost(self):
        self.fake.stop()
        from test_drivers import openai
        for status in (400, 401, 402, 403, 404, 409, 422, 429, 500, 503):
            with self.subTest(status), web({"status": status, "body": {}}, openai(), openai()) as (url, got):
                home = self.tmp / str(status)
                safety.initialize(home, None)
                cfg = self.cfg("https-api", allow_paid_api=True, max_total_tokens=100000, api={"base_url": url})
                desk = Desk(self.tmp / "A", cfg)
                desk.home = home
                with self.assertRaisesRegex(contracts.SafeStop, "挂账") as err:
                    desk.ask("t", "b", "fast", "fake", fakes.SCHEMA)
                self.assertEqual(err.exception.code, "unsettled")
                self.assertEqual(len(got), 1)
                row = read_json(home / "安全.json")["rows"][0]
                self.assertEqual(row["outcome"], "unknown")
                self.assertEqual(row["output_tokens"], got[0]["body"]["max_tokens"])
                self.assertGreater(row["input_tokens"], 0)
                desk.cfg["max_total_tokens"] = row["output_tokens"] + row["input_tokens"]
                with self.assertRaises(contracts.SafeStop) as cap:
                    desk.ask("t", "b", "fast", "fake", fakes.SCHEMA)
                self.assertEqual(cap.exception.code, "paid_cap")
                self.assertEqual(len(got), 1)
                for book in ("B", "A"):
                    desk = Desk(self.tmp / book, cfg)
                    desk.home = home
                    self.assertEqual(desk.ask("t", "b", "fast", "fake", fakes.SCHEMA), {"n": 1})
                self.assertEqual(len(got), 3)

    def test_FT06_gap_isolation_and_explicit_fill(self):
        self.start()
        def omit(step, items, data):
            if step == "draft":
                data["items"] = [v for v in data["items"] if v["id"] != "b0004"]
            return data
        self.model.bend = omit
        self.go("run", self.name, "--gaps")
        file = self.current / "译文.json"
        before = file.read_bytes()
        gap = lambda: next(it for it in read_json(file)["items"] if it["id"] == "b0004")
        old = gap()
        self.assertEqual(old["status"], "gap")
        self.send.reset_mock()
        self.go("run", self.name, "--trial")
        self.send.assert_not_called()
        self.assertEqual(before, file.read_bytes())
        self.model.bend = lambda s,i,d: d
        for args, want in ((["retranslate", "--at", "b0003"], ["b0003"]),
                           (["term", "--set", "keeper=守灯人"], ["b0001", "b0002"])):
            self.model.calls.clear()
            self.go(args[0], self.name, *args[1:])
            self.assertEqual(self.model.ids("draft"), [want])
            self.assertNotIn("gap secret", str(self.model.calls))
            self.assertEqual(gap(), old)
        self.model.calls.clear()
        names = self.current / "03_glossary.json"
        fixed = names.read_bytes()
        self.go("run", self.name)
        self.assertEqual(self.model.ids("draft"), [["b0004"]])
        self.assertEqual(gap()["status"], "ok")
        self.assertEqual(names.read_bytes(), fixed)
        before = file.read_bytes()
        self.send.reset_mock()
        self.go("run", self.name, "--trial", "--review", code=3)
        self.send.assert_not_called()
        self.assertEqual(file.read_bytes(), before)

    def test_FT06_identity(self):
        old = [block(n, t) for n,t in enumerate("river bank water loan bank money".split())]
        new = [dict(b) for b in old[3:] + old[:3]]
        s02_transcribe.align(old, new)
        self.assertEqual([b["id"] for b in new], [b["id"] for b in old[3:]+old[:3]])
        new = [block(1, "bank")]
        s02_transcribe.align(old, new)
        self.assertNotIn(new[0]["id"], {b["id"] for b in old})

    def test_FT06_excerpt_backup_and_failure(self):
        self.start()
        self.go("run", self.name)
        saved = self.out.read_bytes()
        self.send.reset_mock()
        for text in ("kee", "keeper", "absent"):
            self.go("retranslate", self.name, "--text", text, code=3)
        self.send.assert_not_called()
        self.send.side_effect = KeyboardInterrupt
        self.go("retranslate", self.name, "--text", "other thing", code=3)
        self.assertEqual(self.out.read_bytes(), saved)
        archive = next((self.current.parent / "旧稿").iterdir())
        self.assertEqual((archive / self.out.name).read_bytes(), saved)
        for name in ("底本.json", "译文.json", "03_glossary.json"):
            self.assertEqual((archive / "办理" / name).read_bytes(), (self.current / name).read_bytes())
        self.send.side_effect = self.model
        self.go("retranslate", self.name, "--text", "other thing")
        self.assertEqual(self.model.ids("draft")[-1], ["b0003"])

    def test_FT07_pure_draft_and_render(self):
        self.start()
        def review(step, items, data):
            if step == "review":
                data["fixes"] = [{"id": "b0002", "fixed_zh": "改定译文"}]
            return data
        self.model.bend = review
        self.go("run", self.name, "--review")
        self.assertIn("改定译文", self.out.read_text(encoding="utf8"))
        raw = next((self.current / "04_trans").glob("raw_*.json"))
        self.assertNotIn("改定译文", raw.read_text(encoding="utf8"))
        self.send.side_effect = AssertionError
        self.out.write_bytes(b"external")
        self.go("render", self.name)
        self.assertEqual(self.out.read_bytes(), b"external")
        output = self.tmp / "成品区/sample-2.html"
        before = output.read_bytes()
        for name in ("译文.json", "底本.json", "03_glossary.json", "05_notes/05_approved.json"):
            file = self.current / name
            file.rename(self.current / "missing")
            self.go("render", self.name, code=3)
            self.assertEqual(before, output.read_bytes())
            (self.current / "missing").rename(file)
