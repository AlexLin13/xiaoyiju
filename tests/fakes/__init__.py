"""离线桩：假 CLI 真的作为子进程运行，假 HTTP 只听本机回环。数据全为自造。"""
import contextlib, http.server, json, os, shutil, sys, tempfile, threading, time, unittest, warnings
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import contracts  # noqa: E402
from desk import Desk  # noqa: E402

BOOK, KEY = "ZEBRAQUILL manuscript line", "sk-FAKEKEY-0000"  # 泄露哨兵：不得出现在任何报错与账本里
SCHEMA = contracts.obj(n=contracts.INT)


def auth(method="claude.ai", provider="firstParty", plan="max", on=True):
    """假 claude auth status 的回答，字段照真机输出，邮箱处放泄露哨兵。"""
    return json.dumps({"loggedIn": on, "authMethod": method, "apiProvider": provider, "email": KEY, **({"subscriptionType": plan} if plan else {})}), 0 if on else 1


def lines(events):
    return "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events)


def claude(out=None, five=0.2, week=0.3, key="none", overage=False, limits=True, code=0, info=None, **result):
    """一次假 claude 作答，事件字段照 V1 账本与探针的真实形状。"""
    soon = int(time.time()) + 3600
    info = info or {"status": "allowed", "resetsAt": soon, "rateLimitType": "five_hour", "isUsingOverage": overage,
                    "unifiedWindows": {"five_hour": {"utilization": five, "resetsAt": soon}, "seven_day": {"utilization": week, "resetsAt": soon + 90000}}}
    events = [{"type": "system", "subtype": "init", "apiKeySource": key}] + ([{"type": "rate_limit_event", "rate_limit_info": info}] if limits else [])
    events.append({"type": "result", "subtype": "success", "is_error": False, "structured_output": out, "stop_reason": "end_turn", "total_cost_usd": 0.5,
                   "usage": {"input_tokens": 3, "cache_creation_input_tokens": 90, "cache_read_input_tokens": 7, "output_tokens": 11}, "modelUsage": {"claude-fake-9": {"outputTokens": 11}}, **result})
    return {"stdout": lines(events), "exit": code}


def codex(answer=None, usage=True, code=0, **play):
    events = [{"type": "thread.started"}] + ([{"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 10}}] if usage else [])
    return {"answer": answer, "stdout": lines(events), "stderr": f"user\n{BOOK}\n429 quota\n", "exit": code, **play}


def agy_usage_json(gem_5h=0.8, gem_7d=0.7, claude_5h=0.9, claude_7d=0.6, code=0):
    """假 agy usage --json 输出，结构照实测 1.6.5 原样。"""
    from datetime import datetime, timezone
    now = int(time.time())
    iso = lambda dt: datetime.fromtimestamp(now + dt, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    groups = [
        {"name": "Gemini Models", "buckets": [
            {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": gem_7d, "reset_time": iso(90000)},
            {"id": "gemini-5h", "window": "5h", "remaining_fraction": gem_5h, "reset_time": iso(3600)},
        ]},
        {"name": "Claude and GPT models", "buckets": [
            {"id": "3p-weekly", "window": "weekly", "remaining_fraction": claude_7d, "reset_time": iso(80000)},
            {"id": "3p-5h", "window": "5h", "remaining_fraction": claude_5h, **({} if claude_5h == 1 else {"reset_time": iso(3000)})},
        ]},
    ]
    return json.dumps({"conversation_id": "", "status": "SUCCESS", "command": {"name": "usage", "data": {"groups": groups}}}), code


def agy(out=None, model="gemini-4-hydrogen-low", cid="conv-fake-001", status="SUCCESS", code=0, response=None, denied=None, error=None, usage=True, **play):
    """一次假 agy stream-json 作答，字段照 1.6.5 实测形状。"""
    events = [{"event": "init", "conversation_id": cid, "init": {"model": model}}]
    res = {"conversation_id": cid, "status": status, "response": json.dumps(out, ensure_ascii=False) if response is None and out is not None else (response or "")}
    if usage is True:
        res["usage"] = {"input_tokens": 120, "output_tokens": 15, "thinking_tokens": 8, "cache_read_tokens": 40, "total_tokens": 135}
    elif isinstance(usage, dict):
        res["usage"] = usage
    if out is not None:
        res["structured_output"] = out
    if denied is not None:
        res["denied_actions"] = denied
    if error is not None:
        res["error"] = error
    events.append({"event": "result", "result": res})
    return {"stdout": lines(events), "exit": code, **play}


class Case(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)  # HTTPError 随异常留着已关的套接字，与被测行为无关
        work = ROOT / "work" / "e"
        work.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=work))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        env = {"FAKE_DIR": str(self.tmp), "FAKE_PYTHON": sys.executable, "no_proxy": "127.0.0.1", "FAKE_HTTP_KEY": KEY, "ANTHROPIC_API_KEY": KEY,
               "CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDE_CODE_RETRY_WATCHDOG": "1", "CLAUDE_CODE_OAUTH_TOKEN": KEY, "OPENAI_API_KEY": KEY, "OPENAI_BASE_URL": "http://127.0.0.1:9", "CODEX_HOME": str(self.tmp), "CODEX_API_KEY": KEY,
               "GEMINI_API_KEY": KEY, "GOOGLE_API_KEY": KEY, "AGY_TEST_FLAG": KEY}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)

    def exe(self, name):
        if os.name == "nt":
            return str(HERE / f"{name}.cmd")  # Windows 不带 shell 起不了 .py，经 .cmd 转一手，与 npm 装的 CLI 同形
        sh = self.tmp / name
        sh.write_text(f'#!/bin/sh\nexec "$FAKE_PYTHON" "{HERE / "cli.py"}" {name} "$@"\n', encoding="utf-8")
        sh.chmod(0o755)
        return str(sh)

    def cfg(self, provider="claude-cli", **over):
        cfg = json.loads(json.dumps(contracts.DEFAULTS))
        api = {**cfg["api"], "api_key_env": "FAKE_HTTP_KEY", **over.pop("api", {})}
        return {**cfg, "provider": provider, "exe": "" if provider == "https-api" else self.exe(provider[:-4]), "timeout_s": 20, "api": api, **over}

    def play(self, *plays, login=("Logged in using ChatGPT", 0), status=auth(), agy_login=(f"Signed in as {KEY}@example.test (Google OAuth).", 0), agy_usage=None, agy_clean=0):
        for name, data in (("plays.json", plays), ("login.json", login), ("auth.json", status), ("agy_login.json", agy_login), ("agy_usage.json", agy_usage or agy_usage_json()), ("agy_clean.json", agy_clean)):
            (self.tmp / name).write_text(json.dumps(data), encoding="utf-8")

    def cleaned(self):
        log = self.tmp / "cleaned.jsonl"
        return [json.loads(s) for s in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    def calls(self):
        log = self.tmp / "calls.jsonl"
        return [json.loads(s) for s in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    def desk(self, cfg=None, limit=None):
        desk = Desk(self.tmp / "book", cfg or self.cfg(), limit)
        import safety
        if not (desk.home / "安全.json").exists():
            safety.initialize(desk.home, None)
        desk.say = lambda text: None
        return desk

    def png(self, name="p.png", size=(40, 60), color="white"):
        from PIL import Image
        path = self.tmp / "book" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", size, color).save(path)
        return path


@contextlib.contextmanager
def web(*replies):
    """假服务端。每条回复是 {status, head, body, claim}；claim 是谎报的正文长度，用来模拟半途断线。回复也可以是函数，看着已收到的请求现答。"""
    got, queue = [], list(replies)

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            got.append({"path": self.path, "head": {k.lower(): v for k, v in self.headers.items()}, "body": json.loads(self.rfile.read(int(self.headers["Content-Length"])))})
            r = queue.pop(0)
            r = r(got) if callable(r) else r
            body = r["body"] if isinstance(r["body"], bytes) else json.dumps(r["body"]).encode()
            self.send_response(r.get("status", 200))
            for k, v in {**r.get("head", {}), "Content-Length": r.get("claim", len(body))}.items():
                self.send_header(k, str(v))
            self.end_headers()
            self.wfile.write(body)
        do_GET = lambda self: (got.append({"path": self.path, "head": dict(self.headers)}), self.send_error(404))
        log_message = lambda *a: None

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", got
    finally:
        server.shutdown()
        server.server_close()
