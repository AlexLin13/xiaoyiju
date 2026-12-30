"""F1、F2。仅替换订阅程序和 HTTP 传输，保留真实的占额、收件、结算和续办。"""
import contextlib
import io
import socket
import urllib.error
from unittest import mock

from fakes import Case, SCHEMA, contracts, web
from test_drivers import openai
from test_intake import doc, epub
from test_translate import Model, RECEIPT
import doctor
import drivers
import quota
import run_book
import safety


class PowerLoss(BaseException):
    """越过普通异常处理，保留磁盘上的在途记录。"""


class Repair(Case):
    def setUp(self):
        super().setUp()
        self.home = self.tmp / "运行资料"
        self.file = self.home / "安全.json"
        for name in ("运行资料", "待办区", "办书区", "成品区"):
            (self.tmp / name).mkdir()
        self.go("init", "--first")
        for name in ("a", "b"):
            epub(self.tmp / "待办区" / (name + ".epub"), {"body.xhtml": doc(f"<p>text {name}</p>")})
        self.model = Model()
        for fn, side in (("confirm_subscription", None), ("claude_cli", self.answer), ("codex_cli", self.answer), ("agy_cli", self.answer)):
            patch = mock.patch.object(drivers, fn, side_effect=side)
            patch.start()
            self.addCleanup(patch.stop)

    def go(self, *args, code=0):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            result = run_book.main(list(args), self.tmp)
        self.assertEqual(result, code, out.getvalue())
        return out.getvalue()

    def state(self):
        return contracts.read_json(self.file)

    def answer(self, cfg, slot, prompt, images, schema, rc):
        assert self.state()["pending"]["reserve"]["paid"] is False
        rc.update(RECEIPT, provider=cfg["provider"])
        if schema is doctor.CARD:
            return doctor.ANSWER
        if schema is SCHEMA:
            return {"n": 1}
        return self.model(cfg, slot, prompt, images, schema)[0]

    def subscription(self, error, expected):
        def stop(*args):
            self.assertIs(self.state()["pending"]["reserve"]["paid"], False)
            raise error
        with mock.patch.object(drivers, "claude_cli", side_effect=stop) as sent:
            if expected == "interrupted":
                self.assertIn("原命令续办", self.go("run", "a.epub", code=3))
            else:
                with self.assertRaises(PowerLoss):
                    self.go("run", "a.epub")
                self.assertTrue(self.state()["pending"])
                safety.recover(self.home)
            self.assertEqual(sent.call_count, 1)
        state = self.state()
        self.assertIsNone(state["pending"])
        self.assertEqual([r["error_code"] for r in state["rows"]], [expected])
        self.assertFalse(quota.tells(state["rows"][0]))
        self.go("run", "a.epub")
        self.go("run", "b.epub")
        self.go("doctor", "--real")
        self.assertEqual(self.model.count("draft"), 2)

    def test_F1_interrupt(self):
        self.subscription(KeyboardInterrupt(), "interrupted")

    def test_F1_power_loss(self):
        self.subscription(PowerLoss(), "lost")

    def paid(self, url, cap=80000):
        return self.cfg("https-api", allow_paid_api=True, max_total_tokens=cap,
                        api={"base_url": url, "usd_per_mtok_in": 1, "usd_per_mtok_out": 2})

    def ask(self, cfg, failure=None):
        desk = self.desk(cfg)
        if failure is None:
            return desk.ask("t", "b", "fast", "sample", SCHEMA)
        with self.assertRaises(contracts.SafeStop) as exc:
            desk.ask("t", "b", "fast", "sample", SCHEMA)
        self.assertEqual(exc.exception.code, failure)

    def interrupt(self, cfg, error, code):
        def stop(*args, **kwargs):
            self.reserve = self.state()["pending"]["reserve"]
            self.assertGreater(self.reserve["est_cost_usd"], 0)
            raise error
        with mock.patch.object(drivers.urllib.request.OpenerDirector, "open", side_effect=stop) as sent:
            if code:
                self.ask(cfg, code)
            else:
                with self.assertRaises(PowerLoss):
                    self.ask(cfg)
            self.assertEqual(sent.call_count, 1)

    def test_F2_never_connected(self):
        with web(openai()) as (url, got):
            cfg = self.paid(url, 10000)
            for reason in (ConnectionRefusedError(), socket.gaierror()):
                for error in (reason, urllib.error.URLError(reason)):
                    self.interrupt(cfg, error, "network")
                    state = self.state()
                    self.assertIsNone(state["pending"])
                    for row in state["rows"]:
                        self.assertNotEqual(row.get("outcome"), "unknown")
                        self.assertEqual((row["input_tokens"], row["output_tokens"], row["est_cost_usd"]), (0, 0, 0))
            self.assertEqual(self.ask(cfg), {"n": 1})
            self.assertEqual(len(got), 1)

    def charged(self, cfg):
        state = self.state()
        self.assertIsNone(state["pending"])
        self.assertEqual(len(state["rows"]), 1)
        row = state["rows"][0]
        self.assertEqual(row["outcome"], "unknown")
        for key in ("input_tokens", "output_tokens", "est_cost_usd"):
            self.assertEqual(row[key], self.reserve[key])
        self.ask({**cfg, "max_total_tokens": row["input_tokens"] + row["output_tokens"]}, "paid_cap")
        self.ask({**cfg, "max_cost_usd": row["est_cost_usd"]}, "paid_cap")
        for provider in ("claude-cli", "codex-cli", "agy-cli"):
            self.assertEqual(self.ask(self.cfg(provider)), {"n": 1})
        self.assertEqual(self.ask(cfg), {"n": 1})

    def test_F2_timeout(self):
        with web(openai()) as (url, got):
            cfg = self.paid(url)
            self.interrupt(cfg, TimeoutError(), "unsettled")
            self.charged(cfg)
            self.assertEqual(len(got), 1)

    def test_F2_power_loss(self):
        with web(openai()) as (url, got):
            cfg = self.paid(url)
            self.interrupt(cfg, PowerLoss(), None)
            self.assertTrue(self.state()["pending"])
            self.ask(cfg, "unsettled")
            self.charged(cfg)
            self.assertEqual(len(got), 1)

    def test_F2_missing_usage_and_disconnect(self):
        for failure in (openai(usage=None), {"body": b"{", "claim": 500}):
            with self.subTest(failure), web(failure, openai()) as (url, got):
                self.file.unlink()
                cfg = self.paid(url)
                self.ask(cfg, "unsettled")
                self.assertEqual(len(got), 1)
                self.assertEqual(self.state()["rows"][0]["output_tokens"], got[0]["body"]["max_tokens"])
                self.assertEqual(self.state()["rows"][0]["outcome"], "unknown")
                self.ask({**cfg, "max_total_tokens": 32000}, "paid_cap")
                self.assertEqual(self.ask(cfg), {"n": 1})
                self.assertEqual(len(got), 2)

    def test_F2_over_only_blocks_paid(self):
        with web(openai(usage={"prompt_tokens": 100, "completion_tokens": 32001})) as (url, got):
            cfg = self.paid(url)
            self.ask(cfg)
            self.ask(cfg, "paid_cap")
            for provider in ("claude-cli", "codex-cli"):
                self.assertEqual(self.ask(self.cfg(provider)), {"n": 1})
            self.assertEqual(len(got), 1)


    def test_F2_public_exit_and_no_resend(self):
        with web({"status": 429, "body": {}}, openai()) as (url, got):
            contracts.write_json(self.home / "config.json", self.paid(url))
            message = self.go("run", "a.epub", code=3)
            self.assertIn("最坏估值", message)
            self.assertEqual(len(got), 1)
            self.assertEqual(self.state()["rows"][-1]["outcome"], "unknown")
            self.assertIsNone(self.state()["pending"])
            contracts.write_json(self.home / "config.json", self.cfg())
            self.go("run", "b.epub")
            self.go("doctor", "--real")
            self.assertEqual(len(got), 1)
