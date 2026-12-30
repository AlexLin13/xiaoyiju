"""通道、护栏、账本的离线回归。假 CLI 走真实子进程，假 HTTP 走真实回环，不发任何模型请求。"""
import json, os, shutil, sys, time, traceback, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes import BOOK, KEY, SCHEMA, Case, agy, agy_usage_json, auth, claude, codex, contracts, web
import drivers, quota

GOOD = {"n": 1}
PAID = {"allow_paid_api": True, "max_total_tokens": 10**6}


def openai(text='{"n": 1}', reason="stop", **more):
    return {"body": {"model": "fake-http-1", "choices": [{"finish_reason": reason, "message": {"content": text}}], "usage": {"prompt_tokens": 50, "completion_tokens": 5}, **more}}


class Base(Case):
    def fail_code(self, cfg, prompt=BOOK, images=(), schema=SCHEMA):
        with self.assertRaises(drivers.DriverError) as got:
            drivers.call(cfg, "fast", prompt, list(images), schema)
        shown = "".join(traceback.format_exception(got.exception)) + json.dumps(got.exception.receipt, ensure_ascii=False)
        self.assertNotIn(BOOK, shown)
        self.assertNotIn(KEY, shown)
        return got.exception.code

    def stops(self, desk, code, **kw):
        with self.assertRaises(contracts.SafeStop) as got:
            desk.ask("t", "b", "fast", BOOK, SCHEMA, **kw)
        self.assertEqual(got.exception.code, code)
        return str(got.exception)


class Claude(Base):
    def test_真实子进程往返(self):
        self.play(claude(GOOD))
        pic = self.png()
        data, rc = drivers.call(self.cfg(), "vision", BOOK, [("p1", pic)], SCHEMA)
        self.assertEqual(data, GOOD)
        self.assertEqual((rc["actual_model"], rc["input_tokens"], rc["output_tokens"], rc["util_5h"], rc["util_7d"], rc["paid"]), ("claude-fake-9", 100, 11, 0.2, 0.3, False))
        c, = self.calls()
        arg = lambda k: c["argv"][c["argv"].index(k) + 1]
        self.assertEqual((arg("--model"), arg("--tools"), json.loads(arg("--json-schema"))), ("opus", "", SCHEMA))
        self.assertTrue({"-p", "--safe-mode", "--strict-mcp-config", "--no-session-persistence"} <= set(c["argv"]))
        self.assertNotIn("--bare", c["argv"])
        self.assertNotIn(BOOK, " ".join(c["argv"]))
        parts = json.loads(c["stdin"])["message"]["content"]
        self.assertEqual([p["type"] for p in parts], ["text", "image", "text"])
        self.assertEqual((parts[0]["text"], parts[2]["text"]), ("p1", BOOK))
        self.assertFalse(Path(c["cwd"]).exists())

    def test_子进程拿不到按量密钥(self):
        self.play(claude(GOOD))
        drivers.call(self.cfg(), "fast", BOOK, [], SCHEMA)
        c, = self.calls()
        self.assertEqual([k for k in c["env"] if k.startswith(("CLAUDE", "ANTHROPIC"))], ["CLAUDE_CODE_MAX_RETRIES"], "长期令牌看不出是不是订阅，也不递")
        self.assertEqual(c["retries"], "2")

    def test_没说和没有分得清(self):
        """超额与计费来源，回执没提就记作没说，不能当成没有。"""
        said = claude(GOOD, key="none")
        silent = {**said, "stdout": said["stdout"].replace('"isUsingOverage": false, ', "").replace(', "apiKeySource": "none"', "")}
        self.play(said, silent, claude(GOOD, key="ANTHROPIC_API_KEY", overage=True))
        for want in ((False, False), (None, None), (True, True)):
            rc = drivers.call(self.cfg(), "fast", BOOK, [], SCHEMA)[1]
            self.assertEqual((rc["overage"], rc["paid"]), want)

    def test_别家的密钥不递给子进程(self):
        self.play(claude(GOOD), codex('{"n": 1}'))
        theirs = {"claude-cli": {"OPENAI_API_KEY", "CODEX_API_KEY", "FAKE_HTTP_KEY"}, "codex-cli": {"ANTHROPIC_API_KEY", "FAKE_HTTP_KEY"}}
        for provider, keys in theirs.items():
            drivers.call(self.cfg(provider), "fast", BOOK, [], SCHEMA)
            with self.subTest(provider):
                self.assertEqual(sorted(set(self.calls()[-1]["env"]) & keys), [])

    def test_假成功都拦下(self):
        cases = [(claude(GOOD, is_error=True, code=0), "cli_failed"), (claude(GOOD, code=1), "cli_failed"), (claude(None), "no_output"), ({"stdout": ""}, "cli_failed"),
                 (claude(None, is_error=True, code=1, api_error="usage_limit_reached", api_error_status=429), "usage_limit"),
                 (claude(None, is_error=True, code=1, api_error_status=429), "http_429"),
                 (claude(None, is_error=True, code=1, api_error="no_credential"), "not_logged_in"),
                 (claude(None, stop_reason="max_tokens"), "truncated")]
        self.play(*(p for p, _ in cases))
        for _, code in cases:
            self.assertEqual(self.fail_code(self.cfg()), code)

    def test_答卷含特殊换行符仍能收下(self):
        """Node 的 JSON.stringify 不转义 U+2028 与 U+0085，按 splitlines 切会把整行切碎。"""
        schema = contracts.obj(t=contracts.STR)
        for ch in ("\u2028", "\u0085"):
            (self.tmp / "calls.jsonl").unlink(missing_ok=True)
            self.play(claude({"t": f"a{ch}b"}))
            with self.subTest(f"U+{ord(ch):04X}"):
                self.assertEqual(drivers.call(self.cfg(), "fast", BOOK, [], schema)[0], {"t": f"a{ch}b"})

    def test_服务端错误名夹带的原文不外传(self):
        self.play(claude(None, is_error=True, code=1, api_error=f"bad request: {BOOK} {KEY}"))
        self.fail_code(self.cfg())

    def test_启动失败分流(self):
        self.play()
        huge = contracts.obj(**{f"field_{i:05d}": contracts.STR for i in range(2000)})
        self.assertEqual(self.fail_code(self.cfg(), schema=huge), "cmd_too_long")
        self.assertEqual(self.fail_code(self.cfg(exe=str(self.tmp / "无此程序.exe"))), "exe_not_found")
        with self.assertRaises(drivers.DriverError) as got:
            drivers.run_cli([str(self.tmp / "无此程序.exe")], "", None, None, 5)
        self.assertEqual(got.exception.code, "exe_not_found")
        self.assertEqual(self.calls(), [])

    def test_寻路(self):
        cfg = {"provider": "claude-cli"}
        home = self.tmp / ".local/bin" / ("claude.exe" if os.name == "nt" else "claude")
        with mock.patch.object(Path, "home", return_value=self.tmp), mock.patch("shutil.which", return_value=self.exe("claude")):
            self.assertEqual(drivers.find_exe(cfg), self.exe("claude"))
            home.parent.mkdir(parents=True)
            home.write_bytes(b"")
            self.assertEqual(drivers.find_exe(cfg), str(home))
        with mock.patch.object(Path, "home", return_value=self.tmp / "x"), mock.patch("shutil.which", return_value=None), self.assertRaises(drivers.DriverError):
            drivers.find_exe(cfg)

    def test_超时报成超时(self):
        self.play({**claude(GOOD), "sleep": 1})
        self.assertEqual(self.fail_code(self.cfg(timeout_s=0.5)), "timeout")

    def test_超时到点就要回来(self):
        """.cmd 外壳被杀后，真正干活的子进程还握着管道；等它自己退出就等于没有超时。"""
        self.play({**claude(GOOD), "sleep": 4})
        start = time.time()
        self.fail_code(self.cfg(timeout_s=1))
        self.assertLess(time.time() - start, 3)


class Codex(Base):
    def test_往返(self):
        self.play(codex('{"n": 1}'))
        pics = [self.png("a.png"), self.png("b.png")]
        data, rc = drivers.call(self.cfg("codex-cli"), "fast", BOOK, [("p1", pics[0]), ("p2", pics[1])], SCHEMA)
        self.assertEqual((data, rc["input_tokens"], rc["output_tokens"], rc["paid"]), (GOOD, 100, 10, False))
        c, = self.calls()
        self.assertEqual([c["argv"][i + 1] for i, a in enumerate(c["argv"]) if a == "-i"], [str(p) for p in pics])
        self.assertEqual((c["argv"][0], c["argv"][c["argv"].index("-s") + 1], c["argv"][-1]), ("exec", "read-only", "-"))
        self.assertTrue(c["stdin"].index("p1") < c["stdin"].index("p2") < c["stdin"].index(BOOK))
        self.assertEqual([k for k in c["env"] if k.startswith(("OPENAI", "CODEX"))], ["CODEX_HOME"])
        self.assertIn("--ignore-user-config", c["argv"])  # 用户配置可能把提供方指向自费的一家，登录状态却仍显示 ChatGPT
        self.assertIn("model_provider=openai", c["argv"])

    def test_退出码零却没有答卷(self):
        self.play(codex(None), codex(""), codex(f"sorry {BOOK}"), codex('{"n": 1}', code=1))
        for code in ("no_output", "no_output", "bad_json", "cli_failed"):
            self.assertEqual(self.fail_code(self.cfg("codex-cli")), code)

    def test_非订阅登录一律拒发(self):
        for login in ((f"Logged in using an API key - {KEY}", 0), ("", 0), ("Not logged in", 1), ("Not logged in. Run codex login to sign in with ChatGPT", 1)):
            self.play(codex('{"n": 1}'), login=login)
            with self.subTest(login[0][:40]):
                self.assertIn(self.fail_code(self.cfg("codex-cli")), ("paid_api_blocked", "not_logged_in"))
        self.assertEqual(len(self.calls()), 0)

    def test_开了按量也只认订阅(self):
        """命令行没法给单笔输出设硬上限，走按量就守不住预算。"""
        self.play(codex('{"n": 1}'), login=("Logged in using an API key", 0))
        self.stops(self.desk(self.cfg("codex-cli", allow_paid_api=True)), "paid_api_blocked")
        self.assertEqual(self.calls(), [])


class Agy(Base):
    def agy_cfg(self, model="gemini-4-hydrogen-low", effort="low", **over):
        slots = {"heavy": {"model": model, "effort": effort}, "fast": {"model": model, "effort": effort}, "vision": None}
        return self.cfg("agy-cli", slots=slots, **over)

    def test_纯文本往返与全禁工具(self):
        self.play(agy(GOOD, cid="conv-text-1"))
        data, rc = drivers.call(self.agy_cfg(), "fast", BOOK, [], SCHEMA)
        self.assertEqual(data, GOOD)
        self.assertEqual((rc["actual_model"], rc["input_tokens"], rc["output_tokens"], rc["paid"], rc["overage"]), ("gemini-4-hydrogen-low", 120, 15, False, False))
        self.assertAlmostEqual(rc["util_5h"], 0.2, places=3)
        self.assertAlmostEqual(rc["util_7d"], 0.3, places=3)
        c, = self.calls()
        self.assertEqual(c["name"], "agy")
        self.assertIn("--disable-slash-commands", c["argv"])
        self.assertNotIn(BOOK, " ".join(c["argv"]))
        msg = json.loads(c["stdin"])
        self.assertEqual(msg["event"], "user")
        self.assertIn(BOOK, msg["message"]["content"])
        self.assertFalse(c["settings"]["useG1Credits"])
        self.assertEqual(c["settings"]["permissions"]["allow"], [])
        self.assertEqual(set(c["settings"]["permissions"]["deny"]),
                         {"read_file(*)", "command(*)", "write_file(*)", "read_url(*)", "execute_url(*)", "download_url(*)", "mcp(*)"})
        self.assertEqual(c["env"], [])
        self.assertFalse(Path(c["cwd"]).exists())
        self.assertEqual(self.cleaned(), [["--yes", "conv-text-1"]])

    def test_带图只读隔离并清理会话(self):
        self.play(agy(GOOD, cid="conv-img-1"))
        pics = [self.png("a.png"), self.png("b.png")]
        data, _ = drivers.call(self.agy_cfg(), "vision", BOOK, [("p1", pics[0]), ("p2", pics[1])], SCHEMA)
        self.assertEqual(data, GOOD)
        c, = self.calls()
        self.assertEqual(c["settings"]["permissions"]["allow"], ["read_file(*)"])
        self.assertEqual(set(c["settings"]["permissions"]["deny"]),
                         {"command(*)", "write_file(*)", "read_url(*)", "execute_url(*)", "download_url(*)", "mcp(*)"})
        self.assertIn("img_1.png", c["cwd_files"])
        self.assertIn("img_2.png", c["cwd_files"])
        content = json.loads(c["stdin"])["message"]["content"]
        self.assertTrue(content.index("p1") < content.index("p2") < content.index(BOOK))
        self.assertEqual(self.cleaned(), [["--yes", "conv-img-1"]])

    def test_按模型选额度池与跨通道隔离(self):
        # Gemini 5h 用了 90%（剩余 10%），Claude 5h 只用了 10%（剩余 90%）
        usage = agy_usage_json(gem_5h=0.1, gem_7d=0.5, claude_5h=0.9, claude_7d=0.6)
        self.play(agy(GOOD, model="claude-sonnet-5-5-low"), agy(GOOD, model="gemini-4-hydrogen-low"), agy(GOOD, model="unknown-model"), agy_usage=usage)
        _, rc_claude = drivers.call(self.agy_cfg("claude-sonnet-5-5-low"), "fast", BOOK, [], SCHEMA)
        self.assertAlmostEqual(rc_claude["util_5h"], 0.1, places=3)
        _, rc_gem = drivers.call(self.agy_cfg("gemini-4-hydrogen-low"), "fast", BOOK, [], SCHEMA)
        self.assertAlmostEqual(rc_gem["util_5h"], 0.9, places=3)
        _, rc_unk = drivers.call(self.agy_cfg("unknown-model"), "fast", BOOK, [], SCHEMA)
        self.assertAlmostEqual(rc_unk["util_5h"], 0.9, places=3)

        # agy-cli 85% 触线只锁 agy-cli，不锁 claude-cli
        (self.tmp / "calls.jsonl").unlink()
        self.play(agy(GOOD, model="gemini-4-hydrogen-low"), claude(GOOD), agy_usage=usage)
        desk_agy = self.desk(self.agy_cfg("gemini-4-hydrogen-low"))
        self.assertEqual(desk_agy.ask("t", "b", "fast", BOOK, SCHEMA), GOOD)
        self.stops(desk_agy, "guard")
        desk_claude = contracts.Desk(self.tmp / "另一本", self.cfg("claude-cli"))
        self.assertEqual(desk_claude.ask("t", "b", "fast", BOOK, SCHEMA), GOOD)

    def test_额度读不到触发失明护栏(self):
        import doctor
        for name, play in (("有usage", agy(GOOD)), ("缺usage零token", agy(GOOD, usage=None))):
            with self.subTest(name):
                for fn in ("calls.jsonl", "book/ledger.jsonl", "运行资料/安全.json"):
                    (self.tmp / fn).unlink(missing_ok=True)
                self.play(play, agy(GOOD), agy_usage=("not json", 1))
                desk = self.desk(self.agy_cfg())
                self.assertEqual(desk.ask("t", "b", "fast", BOOK, SCHEMA), GOOD)
                self.stops(desk, "guard")
                # 恢复有效额度后，经 doctor --real 解除失明停车
                (self.tmp / "calls.jsonl").unlink(missing_ok=True)
                self.play(agy(doctor.ANSWER), agy(GOOD), agy_usage=agy_usage_json(gem_5h=0.8, gem_7d=0.7))
                doctor.run(desk, lambda level, text: None)
                self.assertEqual(desk.ask("t", "b", "fast", BOOK, SCHEMA), GOOD)
        (self.tmp / "calls.jsonl").unlink(missing_ok=True)
        self.play(agy(GOOD, usage=None), agy(GOOD), agy_usage=("not json", 1))
        desk_open = self.desk(self.agy_cfg(allow_unknown_limits=True))
        self.assertEqual(desk_open.ask("t", "b", "fast", BOOK, SCHEMA), GOOD)

    def test_会话清理失败有脱敏提醒且不重发(self):
        import io, contextlib
        self.play(agy(GOOD, cid="conv-keep-1"), agy_clean=1)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            data, _ = drivers.call(self.agy_cfg(), "fast", BOOK, [], SCHEMA)
        self.assertEqual(data, GOOD)
        self.assertEqual(len(self.calls()), 1)
        msg = err.getvalue()
        self.assertIn("清理未成功", msg)
        self.assertNotIn(BOOK, msg)
        self.assertNotIn(KEY, msg)

    def test_非订阅登录一律拒发(self):
        for agy_login, code in ((("Not logged in", 1), "not_logged_in"), ((f"Signed in as {KEY} (API Key)", 0), "paid_api_blocked"), (("", 0), "paid_api_blocked")):
            self.play(agy(GOOD), agy_login=agy_login)
            with self.subTest(agy_login[0][:30]):
                self.assertEqual(self.fail_code(self.agy_cfg(allow_paid_api=True)), code)
        self.assertEqual(self.calls(), [])

    def test_假成功与错误分流不泄密(self):
        cases = [
            (agy(None, response="", cid="c1"), "no_output"),
            (agy(None, response=f"not json {BOOK}", cid="c2"), "bad_json"),
            (agy(GOOD, denied=[{"action": "read_file"}], cid="c3"), "cli_failed"),
            (agy(None, status="ERROR", code=1, error=f"quota exhausted {BOOK} {KEY}", cid="c4"), "usage_limit"),
            (agy(None, status="ERROR", code=1, error=f"HTTP 429 rate limit {KEY}", cid="c5"), "http_429"),
            (agy(None, status="ERROR", code=1, error="unauthenticated", cid="c6"), "not_logged_in"),
            (agy(None, status="ERROR", code=1, error="max_tokens truncated", cid="c7"), "truncated"),
        ]
        self.play(*(p for p, _ in cases))
        for _, code in cases:
            self.assertEqual(self.fail_code(self.agy_cfg()), code)
        self.assertEqual(len(self.cleaned()), len(cases))

    def test_寻路(self):
        cfg = {"provider": "agy-cli"}
        local = (self.tmp / "agy/bin/agy.exe") if os.name == "nt" else (self.tmp / ".local/bin/agy")
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.tmp)}), mock.patch.object(Path, "home", return_value=self.tmp), mock.patch("shutil.which", return_value=self.exe("agy")):
            self.assertEqual(drivers.find_exe(cfg), self.exe("agy"))
            local.parent.mkdir(parents=True)
            local.write_bytes(b"")
            self.assertEqual(drivers.find_exe(cfg), str(local))
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.tmp / "x")}), mock.patch.object(Path, "home", return_value=self.tmp / "x"), mock.patch("shutil.which", return_value=None), self.assertRaises(drivers.DriverError):
            drivers.find_exe(cfg)


class Https(Base):
    def web_cfg(self, base, **over):
        return self.cfg("https-api", **{**PAID, **over, "api": {"base_url": base, **over.get("api", {})}})

    def test_未获准一律拒发(self):
        with web(openai()) as (base, got):
            for value in (False, None, 1, "true"):
                self.assertEqual(self.fail_code(self.web_cfg(base, allow_paid_api=value)), "paid_api_blocked")
                self.stops(self.desk(self.web_cfg(base, allow_paid_api=value)), "paid_api_blocked")
            self.assertEqual(got, [])

    def test_两种线格式(self):
        pic = self.png()
        image = {"max_tokens_per_image": 3000}
        messages = {"model": "fake-http-2", "stop_reason": "end_turn", "content": [{"type": "text", "text": '```json\n{"n": 1}\n```'}], "usage": {"input_tokens": 50, "output_tokens": 5}}
        for wire, reply, path in (("openai", openai(), "/v1/chat/completions"), ("anthropic", {"body": messages}, "/v1/v1/messages")):
            with web(reply) as (base, got):
                data, rc = drivers.call(self.web_cfg(base + "/v1", api={"wire_format": wire, **image}), "fast", BOOK, [("p1", pic)], SCHEMA)
            self.assertEqual((data, rc["input_tokens"], rc["output_tokens"], rc["paid"]), (GOOD, 50, 5, True))
            self.assertEqual((got[0]["path"], got[0]["head"]["authorization"]), (path, f"Bearer {KEY}"))
            self.assertIn({"openai": "image_url", "anthropic": "image"}[wire], [c["type"] for c in got[0]["body"]["messages"][-1]["content"]])

    def test_不跟跳转(self):
        with web(openai()) as (other, leaked):
            for status in (301, 302, 303, 307, 308):
                with web({"status": status, "head": {"Location": other + "/steal"}, "body": b""}) as (base, _):
                    self.assertEqual(self.fail_code(self.web_cfg(base)), "http_error")
            self.assertEqual(leaked, [])

    def test_只准加密或本机地址(self):
        for base in ("http://example.invalid", "ftp://127.0.0.1", "", "http://127.0.0.1.example.invalid"):
            self.assertEqual(self.fail_code(self.web_cfg(base)), "bad_config")

    def test_错误响应体不外传(self):
        for status, code in ((400, "http_error"), (401, "not_logged_in"), (402, "usage_limit"), (429, "http_429"), (500, "http_error")):
            with web({"status": status, "body": {"error": BOOK + KEY}}) as (base, _):
                self.assertEqual(self.fail_code(self.web_cfg(base)), code)
        self.assertNotIn(KEY, json.dumps(self.calls()))

    def test_截断空白与坏稿(self):
        for reply, code in ((openai('{"n":', "length"), "truncated"), (openai("  "), "no_output"), (openai(f"not json {BOOK}"), "bad_json"), (openai(reason="content_filter"), "no_output"), ({"body": BOOK.encode()}, "bad_json")):
            with web(reply) as (base, _):
                self.assertEqual(self.fail_code(self.web_cfg(base)), code)

    def test_半途断线与怪形状仍要收成错误并记费(self):
        odd = {"半途断线": {"body": b'{"model"', "claim": 500}, "顶层是数组": {"body": [1]}, "正文是分块数组": openai([{"type": "text", "text": "x"}])}
        for name, reply in odd.items():
            with self.subTest(name), web(reply, reply) as (base, _):
                (self.tmp / "运行资料/安全.json").unlink(missing_ok=True)
                desk = self.desk(self.web_cfg(base))
                try:
                    desk.ask("t", "b", "fast", BOOK, SCHEMA)
                except (contracts.SafeStop, contracts.BadDelivery):
                    pass
                finally:
                    self.assertGreater(desk.rows[-1].get("output_tokens", 0), 0, "这笔已经发出，账本却没有记用量")

    def test_没给用量时按最坏情形记(self):
        for usage in ({"prompt_tokens": 50}, None):
            with self.subTest(usage), web(openai(usage=usage)) as (base, got):
                with self.assertRaises(drivers.DriverError) as err:
                    drivers.call(self.web_cfg(base), "fast", BOOK, [], SCHEMA)
                rc = err.exception.receipt
                self.assertEqual(rc["outcome"], "unknown")
                self.assertEqual(rc["output_tokens"], got[0]["body"]["max_tokens"])

    def test_超时的按量请求也要记费(self):
        with mock.patch.object(drivers.urllib.request.OpenerDirector, "open", side_effect=TimeoutError), self.assertRaises(contracts.SafeStop) as got:
            desk = self.desk(self.web_cfg("http://127.0.0.1:9"))
            desk.ask("t", "b", "fast", BOOK, SCHEMA)
        self.assertEqual(got.exception.code, "unsettled")
        self.assertEqual(desk.rows[-1]["output_tokens"], 32000)


class Caps(Base):
    """按量上限。看的是假服务端真收到的请求：输入上限加它获准写的字数，任何一笔都不能越过剩余预算。"""
    PRICE = {"usd_per_mtok_in": 1, "usd_per_mtok_out": 2}

    def capped(self, base, cap=None, usd=None, **api):
        return self.cfg("https-api", allow_paid_api=True, max_total_tokens=cap, max_cost_usd=usd, api={"base_url": base, **(self.PRICE if usd else {}), **api})

    def greedy(self, got):
        """最贪心的服务端：每次都写满获准的字数，输入照字节数计。"""
        body = got[-1]["body"]
        text = "".join(p["text"] for m in body["messages"] for p in ([{"type": "text", "text": m["content"]}] if isinstance(m["content"], str) else m["content"]) if p["type"] == "text")
        return len(text.encode()), body["max_tokens"]

    def drain(self, cfg_of, answer='{"n": 1}'):
        """每笔都重启进程，一直办到停车。返回每笔的 (输入, 输出)。"""
        used = []

        def reply(got):
            used.append(self.greedy(got))
            return openai(answer, usage={"prompt_tokens": used[-1][0], "completion_tokens": used[-1][1]})
        with web(*[reply] * 40) as (base, _):
            for _ in range(20):
                try:
                    self.desk(cfg_of(base)).ask("t", "b", "fast", BOOK, SCHEMA)
                except contracts.BadDelivery:
                    continue
                except contracts.SafeStop as exc:
                    self.assertEqual(exc.code, "paid_cap")
                    return used
        self.fail("一直没有停车")

    def test_没设上限不发(self):
        with web(openai()) as (base, got):
            self.stops(self.desk(self.capped(base)), "paid_cap")
            self.assertEqual(got, [])

    def test_独审复现_首笔就放不下(self):
        with web(openai()) as (base, got):
            self.stops(self.desk(self.capped(base, 4000)), "paid_cap")
            self.assertEqual(got, [])

    def test_首笔的输出上限按预算写进请求(self):
        with web(openai()) as (base, got):
            self.desk(self.capped(base, 10000)).ask("t", "b", "fast", BOOK, SCHEMA)
        tin, tout = self.greedy(got)
        self.assertLess(tout, 32000)
        self.assertLessEqual(tin + tout, 10000)

    def test_写满也不越线_首笔到尾笔(self):
        for name, kw in {"Token": {"cap": 110000}, "金额": {"usd": 0.22}, "两样都设": {"cap": 110000, "usd": 0.15}}.items():
            with self.subTest(name):
                shutil.rmtree(self.tmp / "book", ignore_errors=True)
                (self.tmp / "运行资料/安全.json").unlink(missing_ok=True)
                used = self.drain(lambda base: self.capped(base, **kw))
                self.assertGreater(len(used), 1)
                self.assertLess(used[-1][1], 32000, "尾笔该按剩余收紧")
                if kw.get("cap"):
                    self.assertLessEqual(sum(a + b for a, b in used), kw["cap"])
                if kw.get("usd"):
                    self.assertLessEqual(sum(a + 2 * b for a, b in used) / 1e6, kw["usd"])

    def test_重派附文也算进输入(self):
        used = self.drain(lambda base: self.capped(base, 60000), answer='{"n": "x"}')
        self.assertGreater(used[1][0], used[0][0], "重派那笔带着退稿原因")
        self.assertLessEqual(sum(a + b for a, b in used), 60000)

    def test_中文按字节算(self):
        """一个汉字在有的分词法里不止一个 Token，按字数估会低。"""
        with web(openai()) as (base, got):
            with self.assertRaises(contracts.SafeStop):
                self.desk(self.capped(base, 40000)).ask("t", "b", "fast", "译" * 13000, SCHEMA)
            self.assertEqual(got, [])

    def test_页图没有填每张上限不发(self):
        pic = [("p1", self.png())]
        with web(openai(), openai()) as (base, got):
            with self.assertRaises(contracts.SafeStop) as stop:
                self.desk(self.capped(base, 10**6)).ask("t", "b", "fast", BOOK, SCHEMA, images=pic)
            self.assertIn("max_tokens_per_image", str(stop.exception))
            self.assertEqual(got, [])
            self.desk(self.capped(base, 60000, max_tokens_per_image=40000)).ask("t", "b", "fast", BOOK, SCHEMA, images=pic)
            self.assertLess(got[0]["body"]["max_tokens"], 20000)

    def test_服务端越过上限就不再续办(self):
        over_in, over_out = openai(usage={"prompt_tokens": 90000, "completion_tokens": 5}), openai(usage={"prompt_tokens": 50, "completion_tokens": 40000})
        with web(over_in, openai(), over_out, openai()) as (base, got):
            self.desk(self.capped(base, 10**6, max_tokens_per_image=10)).ask("t", "b", "fast", BOOK, SCHEMA)
            self.stops(self.desk(self.capped(base, 10**6, max_tokens_per_image=10)), "paid_cap")
            fixed = self.capped(base, 10**6, max_tokens_per_image=90000)
            self.desk(fixed).ask("t", "b", "fast", BOOK, SCHEMA)
            self.desk(fixed).ask("t", "b", "fast", BOOK, SCHEMA)
            self.stops(self.desk(fixed), "paid_cap")
            self.assertEqual(len(got), 3)

    def test_发出后断电也要入账(self):
        cfg = self.capped("http://127.0.0.1:9", 50000)
        with mock.patch.object(drivers.urllib.request.OpenerDirector, "open", side_effect=TimeoutError), mock.patch.object(contracts.Desk, "log"), self.assertRaises(contracts.SafeStop):
            self.desk(cfg).ask("t", "b", "fast", BOOK, SCHEMA)
        again = self.desk(cfg)
        row = contracts.read_json(again.home / "安全.json")["rows"][-1]
        self.assertEqual((row["outcome"], row["step"], row["output_tokens"]), ("unknown", "t", 32000))
        self.assertGreater(row["input_tokens"]+row["output_tokens"], 32000)
        with mock.patch.object(drivers.urllib.request.OpenerDirector, "open", side_effect=TimeoutError) as retry:
            self.stops(again, "unsettled")
            self.assertEqual(retry.call_count, 1)
            self.stops(self.desk(cfg), "paid_cap")
            self.assertEqual(retry.call_count, 1)


class Guard(Base):
    def fresh(self):
        for name in ("calls.jsonl", "book/ledger.jsonl", "运行资料/安全.json"):
            (self.tmp / name).unlink(missing_ok=True)
        shutil.rmtree(self.tmp / quota.FOLDER, ignore_errors=True)

    def test_触线停车_成果无损_重启仍停(self):
        for name, kw in {"5 小时": {"five": 0.85}, "7 天": {"week": 0.9}, "超额": {"overage": True, "five": 1.0}}.items():
            with self.subTest(name):
                self.fresh()
                self.play(claude(GOOD, **kw), claude(GOOD))
                desk = self.desk()
                saved = desk.path("done.json")
                contracts.write_json(saved, desk.ask("t", "b", "fast", BOOK, SCHEMA))
                self.stops(desk, "guard")
                self.stops(self.desk(), "guard")
                self.assertEqual((contracts.read_json(saved), len(self.calls())), (GOOD, 1))
                with mock.patch.object(contracts.time, "time", return_value=time.time() + 10**6):
                    self.assertEqual(self.desk().ask("t", "b", "fast", BOOK, SCHEMA), GOOD)

    def test_重派只有一次_且先过闸(self):
        self.play(claude({"n": "x"}), claude({"n": "x"}), claude(GOOD))
        with self.assertRaises(contracts.BadDelivery):
            self.desk().ask("t", "b", "fast", BOOK, SCHEMA)
        self.assertEqual(len(self.calls()), 2)
        (self.tmp / "calls.jsonl").unlink()
        self.play(claude({"n": "x"}, five=0.9), claude(GOOD))
        self.stops(self.desk(), "guard")
        self.assertEqual(len(self.calls()), 1)

    def test_确认不了订阅就一笔不发_开了按量也一样(self):
        for name, status in {"环境或设置里的密钥": auth("api_key", plan=""), "密钥脚本": auth("api_key_helper", plan=""), "第三方云": auth("third_party", "bedrock", ""),
                             "长期令牌": auth("oauth_token", plan=""), "看不出套餐": auth(plan=""), "没说登没登录": ("{" + auth()[0].split(", ", 1)[1], 0), "登录写成文字": (auth()[0].replace("true", '"true"'), 0), "答了却报错退出": (auth()[0], 1), "免费账号": auth(plan="free"), "答非所问": (KEY, 0), "怪形状": ("[1]", 0)}.items():
            for cfg in (self.cfg(), self.cfg(allow_paid_api=True, allow_unknown_limits=True)):
                with self.subTest(name, paid=cfg["allow_paid_api"]):
                    self.play(claude(GOOD), status=status)
                    self.assertEqual(self.fail_code(cfg), "paid_api_blocked")
                    self.stops(self.desk(cfg), "paid_api_blocked")
        self.play(claude(GOOD), status=auth(on=False))
        self.stops(self.desk(), "not_logged_in")
        self.assertEqual(self.calls(), [])

    def test_回执说是按量_重启和新书都零派发(self):
        """登录状态说是订阅、回执却说走了密钥，两边打架时信回执。"""
        self.play(*[claude(GOOD, key="ANTHROPIC_API_KEY", limits=False)] * 4)
        desk = self.desk()
        desk.ask("t", "b", "fast", BOOK, SCHEMA)
        self.stops(desk, "paid_api_blocked")
        self.stops(self.desk(), "paid_api_blocked")
        other = contracts.Desk(self.tmp / "另一本", self.cfg(allow_paid_api=True, allow_unknown_limits=True))
        self.stops(other, "paid_api_blocked")
        self.assertEqual(len(self.calls()), 1)
        file = desk.home / "安全.json"
        state = contracts.read_json(file)
        state["rows"].append({"at": time.time(), "clear": time.time(), "signals": ["paid"]})
        contracts.write_json(file, state)
        self.stops(self.desk(), "guard")  # 按量解除了，额度仍然读不到
        state["rows"].append({**desk.rows[-1], "at": time.time(), "paid": False, "util_5h": 0.1, "util_7d": 0.1})
        contracts.write_json(file, state)
        self.assertEqual(self.desk().ask("t", "b", "fast", BOOK, SCHEMA), GOOD)

    def test_只有旧账本也认按量回执(self):
        self.play(claude(GOOD, key="ANTHROPIC_API_KEY"), claude(GOOD))
        self.desk().ask("t", "b", "fast", BOOK, SCHEMA)
        import safety
        (self.tmp / "书档").mkdir()
        shutil.copytree(self.tmp / "book", self.tmp / "书档/旧书")
        (self.tmp / "运行资料/安全.json").unlink()
        safety.initialize(self.tmp / "运行资料", self.tmp)
        self.stops(self.desk(), "paid_api_blocked")
        self.assertEqual(len(self.calls()), 1)

    def test_别的书撞过的护栏新书也认(self):
        self.play(claude(GOOD, five=0.95), claude(GOOD))
        self.desk().ask("t", "b", "fast", BOOK, SCHEMA)
        self.stops(contracts.Desk(self.tmp / "另一本", self.cfg()), "guard")
        self.assertEqual(len(self.calls()), 1)

    def test_交件不合格时护栏不能失明(self):
        """不合格的那笔曾被 guard 跳过，重派就一路放行。"""
        for name, kw in {"密钥计费": {"key": "ANTHROPIC_API_KEY"}, "读不到额度": {}}.items():
            with self.subTest(name):
                self.fresh()
                self.play(*[claude({"n": "x"}, limits=False, **kw)] * 6)
                desk = self.desk()
                for _ in range(3):
                    with self.assertRaises((contracts.SafeStop, contracts.BadDelivery)):
                        desk.ask("t", "b", "fast", BOOK, SCHEMA)
                self.assertEqual(len(self.calls()), 1)

    def test_限办次数(self):
        self.play(*[claude(GOOD)] * 3)
        desk = self.desk(limit=2)
        desk.ask("t", "b", "fast", BOOK, SCHEMA), desk.ask("t", "b", "fast", BOOK, SCHEMA)
        self.stops(desk, "limit")
        self.assertEqual(len(self.calls()), 2)

    def test_报的恢复时间要对(self):
        soon = int(time.time()) + 3600
        info = {"status": "rejected", "rateLimitType": "seven_day", "resetsAt": soon + 200000,
                "unifiedWindows": {"five_hour": {"utilization": 0.3, "resetsAt": soon}, "seven_day": {"utilization": 1.0, "resetsAt": soon + 200000}}}
        self.play(claude(None, info=info, is_error=True, code=1, api_error="usage_limit_reached", api_error_status=429))
        self.assertIn(contracts.clock(soon + 200000), self.stops(self.desk(), "usage_limit"))

    def test_账本与报错不含书稿和密钥(self):
        self.play(claude({BOOK: 1}), claude(None, is_error=True, code=1, api_error_status=500, result=BOOK))
        desk = self.desk()
        self.stops(desk, "cli_failed")
        text = desk.ledger.read_text(encoding="utf-8")
        self.assertNotIn(BOOK, text)
        self.assertNotIn(KEY, text)
        self.assertEqual([json.loads(s)["error_code"] for s in text.splitlines()], ["rejected", "cli_failed"])

    def test_账本末行写残仍能续办(self):
        desk = self.desk()
        desk.log("t", "b", {}, "")
        with open(desk.ledger, "a", encoding="utf-8") as f:
            f.write('{"ts": "2026-')
        self.assertEqual(len(self.desk().rows), 1)


class Config(Base):
    def load(self, data):
        contracts.write_json(self.tmp / "config.json", data)
        return contracts.load_config(self.tmp)

    def test_缺省与写错名字(self):
        self.assertEqual(self.load({"slots": {"vision": {"model": "m"}}})["slots"]["heavy"], contracts.DEFAULTS["slots"]["heavy"])
        for bad in ({"max_utilisation": 0.5}, {"api": {"baseurl": "x"}}, {"provider": "other"}):
            with self.assertRaises(contracts.SafeStop):
                self.load(bad)

    def test_护栏填了不成立的值要报错(self):
        for bad in ({"max_utilization": 85}, {"max_utilization": "0.85"}, {"max_cost_usd": "2"}, {"api": {"max_output_tokens": 0}}, {"api": {"usd_per_mtok_in": -1}}):
            with self.subTest(bad), self.assertRaises(contracts.SafeStop):
                self.load(bad)


if __name__ == "__main__":
    unittest.main()
