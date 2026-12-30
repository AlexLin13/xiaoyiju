"""唯一的外部通道薄皮。call() 发一次无状态请求，返回 (数据, 回执)，不写任何业务文件。"""
import base64, json, mimetypes, os, re, shutil, socket, subprocess, sys, tempfile, time, urllib.error, urllib.request
from datetime import datetime
from pathlib import Path


class DriverError(RuntimeError):
    """code 是稳定的错误名；text 只放可公开的说明，绝不含书稿、提示词或密钥。"""
    def __init__(self, code, text, receipt=None):
        super().__init__(f"{code}：{text}")
        self.code, self.text, self.receipt = code, text, receipt or {}


def store_codex():
    """商店版目录普通用户列不出来，只能问系统包管理器要安装位置。"""
    if os.name != "nt":
        return None
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", "(Get-AppxPackage OpenAI.Codex | Sort-Object {[version]$_.Version} | Select-Object -Last 1).InstallLocation"],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    base = r.stdout.decode("utf-8", "replace").strip()
    return os.path.join(base, "app", "resources", "codex.exe") if base else None


def find_exe(cfg):
    name = {"claude-cli": "claude", "codex-cli": "codex", "agy-cli": "agy"}[cfg["provider"]]
    if cfg.get("exe"):
        if Path(cfg["exe"]).is_file():
            return cfg["exe"]
        raise DriverError("exe_not_found", "config.json 里 exe 指向的文件不存在")
    exe = shutil.which(name)
    if name == "claude":
        home = Path.home() / ".local/bin" / ("claude.exe" if os.name == "nt" else "claude")
        exe = str(home) if home.is_file() else exe
    elif name == "agy":
        local = (Path(os.environ["LOCALAPPDATA"]) / "agy/bin/agy.exe") if os.name == "nt" and os.environ.get("LOCALAPPDATA") else (Path.home() / ".local/bin/agy")
        exe = str(local) if local.is_file() else exe
    elif not exe:
        exe = store_codex()
    if exe and Path(exe).is_file():
        return exe
    raise DriverError("exe_not_found", f"找不到 {name} 程序，请安装官方独立版，或在 config.json 的 exe 里写明完整路径")


def confirm_subscription(cfg):
    """命令行通道只认订阅。它们没法给单笔输出设硬上限，走了按量就守不住预算，所以发请求前先问登录状态，确认不了就不发。
    登录状态的原文含邮箱和密钥片段，不外传。"""
    exe, provider = find_exe(cfg), cfg["provider"]
    cmd = {"claude-cli": [exe, "auth", "status"], "codex-cli": [exe, "login", "status"], "agy-cli": [exe, "login", "--status"]}[provider]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as cwd:
        r = run_cli(cmd, "", clean_env(cfg), cwd, 30)
    if provider == "codex-cli":
        if r.returncode == 0 and b"Logged in using ChatGPT" in r.stdout + r.stderr:
            return
        raise DriverError("paid_api_blocked", "Codex 没有用 ChatGPT 账号登录，会按量扣钱，或者根本没有登录，已拒发")
    if provider == "agy-cli":
        blob = r.stdout + r.stderr
        if r.returncode == 0 and b"Signed in as " in blob and b"(Google OAuth)" in blob:
            return
        if r.returncode != 0:
            raise DriverError("not_logged_in", "Antigravity (agy) 程序还没有登录")
        raise DriverError("paid_api_blocked", "确认不了 Antigravity (agy) 走的是 Google OAuth 订阅登录，已拒发")
    try:
        state = dict(json.loads(r.stdout))
    except (ValueError, TypeError):
        state = {}
    if state.get("loggedIn") is False:  # 没登录时退出码本来就不是零，先给对的提示
        raise DriverError("not_logged_in", "Claude 程序还没有登录")
    if r.returncode or state.get("loggedIn") is not True or (state.get("authMethod"), state.get("apiProvider")) != ("claude.ai", "firstParty") or state.get("subscriptionType") not in ("pro", "max", "team"):
        raise DriverError("paid_api_blocked", "确认不了 Claude 程序走的是订阅，可能会按量扣钱，已拒发")


def clean_env(cfg):
    """会改变计费来源、服务地址或混进会话设置的变量一律不给子进程。各家密钥也互不相见。"""
    keep = "CODEX_HOME" if cfg["provider"] == "codex-cli" else ""
    blocked = ("CLAUDE", "ANTHROPIC", "OPENAI", "CODEX", "GEMINI", "GOOGLE_API", "AGY")
    return {k: v for k, v in os.environ.items() if k.upper() == keep or not (k.upper().startswith(blocked) or k == cfg["api"]["api_key_env"])}


def run_cli(cmd, stdin, env, cwd, timeout):
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=cwd)
        try:
            out, err = p.communicate(stdin.encode("utf-8"), timeout=timeout)
        except BaseException:  # 超时或 Ctrl+C：连同它带起的子进程一起收掉，别留在后台继续花钱
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
            p.kill()
            raise
        return subprocess.CompletedProcess(cmd, p.returncode, out, err)
    except subprocess.TimeoutExpired:
        raise DriverError("timeout", f"等了 {timeout} 秒没有交稿") from None
    except OSError as exc:
        if getattr(exc, "winerror", None) == 206 or exc.errno == 7:
            raise DriverError("cmd_too_long", "命令行过长，多半是 Schema 太大") from None
        raise DriverError("exe_not_found" if isinstance(exc, FileNotFoundError) else "cli_failed", f"程序启动失败（{type(exc).__name__}）") from None


def b64(path):
    kind = mimetypes.guess_type(str(path))[0] or {".webp": "image/webp"}.get(Path(path).suffix.lower())
    if kind not in ("image/png", "image/jpeg", "image/webp"):
        raise DriverError("bad_image", f"不认识的图片格式 {Path(path).suffix}")
    return kind, base64.b64encode(Path(path).read_bytes()).decode()


def anthropic_content(prompt, images):
    parts = []
    for label, path in images:
        kind, data = b64(path)
        parts += [{"type": "text", "text": label}, {"type": "image", "source": {"type": "base64", "media_type": kind, "data": data}}]
    return parts + [{"type": "text", "text": prompt}]


def claude_cli(cfg, slot, prompt, images, schema, rc):
    cmd = [find_exe(cfg), "-p", "--model", slot["model"], "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
           "--json-schema", json.dumps(schema, ensure_ascii=False, separators=(",", ":")), "--tools", "", "--safe-mode", "--strict-mcp-config", "--no-session-persistence"]
    cmd += ["--effort", slot["effort"]] if slot.get("effort") else []
    env = {**clean_env(cfg), "CLAUDE_CODE_MAX_RETRIES": "2"}
    line = json.dumps({"type": "user", "message": {"role": "user", "content": anthropic_content(prompt, images)}})
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as cwd:
        r = run_cli(cmd, line + "\n", env, cwd, cfg["timeout_s"])
    events = json_lines(r.stdout)
    pick = lambda kind: next((e for e in reversed(events) if e.get("type") == kind), {})
    res, limit = pick("result"), pick("rate_limit_event").get("rate_limit_info") or {}
    used, usage = res.get("modelUsage") or {}, res.get("usage") or {}
    over, source = limit.get("isUsingOverage"), {e["apiKeySource"] for e in events if e.get("apiKeySource")}
    rc.update(actual_model=max(used, key=lambda m: used[m].get("outputTokens") or 0, default=""), est_cost_usd=res.get("total_cost_usd") or 0,
              input_tokens=sum(usage.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")),
              output_tokens=usage.get("output_tokens") or 0, overage=over if isinstance(over, bool) else None,
              paid=bool(source - {"none"}) if source else None, **read_limits(limit))  # None 是没说，不等于没有
    if r.returncode or res.get("is_error") or res.get("structured_output") is None:
        why, status = str(res.get("api_error") or ""), res.get("api_error_status")
        why = why if re.fullmatch(r"[a-z_]{0,40}", why) else "其他"  # 只放行短代码，别的可能夹带书稿
        status = status if isinstance(status, int) else None
        code = ("usage_limit" if why == "usage_limit_reached" else "http_429" if status == 429 else "not_logged_in" if why == "no_credential"
                else "truncated" if res.get("stop_reason") == "max_tokens" else "cli_failed" if r.returncode or res.get("is_error") or not res else "no_output")
        raise DriverError(code, f"退出码 {r.returncode}，状态 {status}，错误 {why or '未说明'}")
    return res["structured_output"]


def json_lines(raw):
    out = []
    for s in raw.decode("utf-8", "replace").split("\n"):
        try:
            out.append(json.loads(s))
        except ValueError:
            pass
    return [e for e in out if isinstance(e, dict)]


def read_limits(info):
    """额度事件里的 5 小时与 7 天窗口，利用率是 0 到 1 的小数。读不到就是 None，由护栏按未知处理。"""
    win = dict(info.get("unifiedWindows") or {})
    if info.get("utilization") is not None and info.get("rateLimitType"):
        win.setdefault(info["rateLimitType"], info)
    five, week = win.get("five_hour") or {}, win.get("seven_day") or {}
    return {"util_5h": five.get("utilization"), "util_7d": week.get("utilization"), "resets_at": five.get("resetsAt"), "resets_7d": week.get("resetsAt")}


def codex_cli(cfg, slot, prompt, images, schema, rc):
    order = "附图依次为：" + "、".join(label for label, _ in images) + "。\n\n" if images else ""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as cwd:
        ask, out = Path(cwd, "schema.json"), Path(cwd, "answer.json")
        ask.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
        cmd = [find_exe(cfg), "exec", "--json", "--ephemeral", "--ignore-user-config", "-c", "model_provider=openai", "--skip-git-repo-check", "-s", "read-only", "--output-schema", str(ask), "-o", str(out)]
        cmd += (["-m", slot["model"]] if slot.get("model") else []) + (["--effort", slot["effort"]] if slot.get("effort") else [])
        for _, path in images:
            cmd += ["-i", str(Path(path).resolve())]
        r = run_cli(cmd + ["-"], order + prompt, clean_env(cfg), cwd, cfg["timeout_s"])
        usage = next((e["usage"] for e in reversed(json_lines(r.stdout)) if isinstance(e.get("usage"), dict)), {})
        rc.update(input_tokens=usage.get("input_tokens") or 0, output_tokens=usage.get("output_tokens") or 0, actual_model=slot.get("model") or "Codex 默认模型")
        if r.returncode:
            raise DriverError("cli_failed", f"退出码 {r.returncode}")
        if not out.is_file() or not out.stat().st_size:
            raise DriverError("no_output", "程序报告成功，却没有交出答卷")
        return parse(out.read_text(encoding="utf-8"))


def iso_ts(text):
    if not isinstance(text, str) or not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def agy_usage(exe, env, cwd, model):
    """通过 agy usage --json（0 推理消耗）读 5 小时与每周剩余比例，按所选模型匹配对应额度池。"""
    try:
        r = run_cli([exe, "usage", "--json"], "", env, cwd, 30)
        if r.returncode:
            return {}
        data = json.loads(r.stdout.decode("utf-8", "replace"))
    except (DriverError, ValueError, TypeError):
        return {}
    groups = (((data.get("command") or {}).get("data") or {}).get("groups") or []) if isinstance(data, dict) else []
    groups = [g for g in groups if isinstance(g, dict) and isinstance(g.get("buckets"), list)]
    if not groups:
        return {}
    low = (model or "").lower()
    if low.startswith(("claude", "gpt")):
        picked = [g for g in groups if "claude" in str(g.get("name", "")).lower() or "gpt" in str(g.get("name", "")).lower()]
    elif low.startswith("gemini"):
        picked = [g for g in groups if "gemini" in str(g.get("name", "")).lower()]
    else:
        picked = []
    chosen = picked or groups
    out = {}
    for win, ukey, rkey in (("5h", "util_5h", "resets_at"), ("weekly", "util_7d", "resets_7d")):
        best = None
        for g in chosen:
            for b in g["buckets"]:
                if not isinstance(b, dict) or b.get("window") != win:
                    continue
                rem = b.get("remaining_fraction")
                if not isinstance(rem, (int, float)) or isinstance(rem, bool) or rem != rem or not 0 <= rem <= 1:
                    continue
                used, reset = max(0.0, min(1.0, 1.0 - float(rem))), iso_ts(b.get("reset_time"))
                if best is None or used > best[0] or (used == best[0] and (reset or 0) > (best[1] or 0)):
                    best = (used, reset)
        if best is not None:
            out[ukey], out[rkey] = best
    return out


def agy_clean(exe, env, cwd, cids):
    cids = list(dict.fromkeys(c for c in cids if isinstance(c, str) and c))
    if not cids:
        return
    try:
        r = run_cli([exe, "conversations", "clean", "--yes", *cids], "", env, cwd, 20)
        failed = r.returncode != 0
    except Exception:
        failed = True
    if failed:
        print("提醒：Antigravity 临时会话清理未成功，本地可能留有临时记录，可稍后用 agy conversations list 查看", file=sys.stderr)


def agy_cli(cfg, slot, prompt, images, schema, rc):
    exe, env = find_exe(cfg), clean_env(cfg)
    deny = ["command(*)", "write_file(*)", "read_url(*)", "execute_url(*)", "download_url(*)", "mcp(*)"]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as cwd:
        base = Path(cwd)
        ask, conf = base / "schema.json", base / "settings.json"
        ask.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
        lines = []
        for idx, (label, path) in enumerate(images, 1):
            kind = mimetypes.guess_type(str(path))[0] or {".webp": "image/webp"}.get(Path(path).suffix.lower())
            if kind not in ("image/png", "image/jpeg", "image/webp"):
                raise DriverError("bad_image", f"不认识的图片格式 {Path(path).suffix}")
            ext = Path(path).suffix.lower() or {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}[kind]
            staged = base / f"img_{idx}{ext}"
            shutil.copy2(path, staged)
            lines.append(f"- {label}：{staged}")
        perms = {"allow": ["read_file(*)"], "deny": deny} if images else {"allow": [], "deny": ["read_file(*)", *deny]}
        conf.write_text(json.dumps({"useG1Credits": False, "agentMode": "auto", "permissions": perms}, ensure_ascii=False), encoding="utf-8")
        prefix = ("请先用 read_file 依次查看以下附图，再严格按 JSON Schema 交件：\n" + "\n".join(lines) + "\n\n") if lines else ""
        cmd = [exe, "--input-format", "stream-json", "--output-format", "stream-json", "--json-schema", str(ask),
               "--settings", str(conf), "--disable-slash-commands", "--print-timeout", f"{max(1, int(cfg['timeout_s']))}s"]
        cmd += (["--model", slot["model"]] if slot.get("model") else []) + (["--effort", slot["effort"]] if slot.get("effort") else [])
        stdin = json.dumps({"event": "user", "message": {"content": prefix + prompt}}, ensure_ascii=False) + "\n"
        cids = []
        try:
            r = run_cli(cmd, stdin, env, cwd, cfg["timeout_s"])
            events = json_lines(r.stdout)
            for ev in events:
                if ev.get("conversation_id"):
                    cids.append(ev["conversation_id"])
                if isinstance(ev.get("result"), dict) and ev["result"].get("conversation_id"):
                    cids.append(ev["result"]["conversation_id"])
            init = next((e.get("init") or {} for e in events if e.get("event") == "init" and isinstance(e.get("init"), dict)), {})
            res = next((e.get("result") or {} for e in reversed(events) if e.get("event") == "result" and isinstance(e.get("result"), dict)), {})
            usage = res.get("usage") or {}
            model = init.get("model") or slot.get("model") or "Antigravity 默认模型"
            replied = bool(res) and (res.get("status") == "SUCCESS" or res.get("structured_output") is not None or bool((res.get("response") or "").strip()))
            rc.update(actual_model=model, input_tokens=usage.get("input_tokens") or 0, output_tokens=usage.get("output_tokens") or 0,
                      overage=False, paid=False, replied=replied, **agy_usage(exe, env, cwd, model))
            denied = res.get("denied_actions") or []
            if r.returncode or res.get("status") != "SUCCESS" or denied:
                raw_err = (str(res.get("error") or "") + " " + r.stderr.decode("utf-8", "replace")).lower()
                code = ("usage_limit" if any(w in raw_err for w in ("usage limit", "quota", "exhausted", "capacity"))
                        else "http_429" if ("429" in raw_err or "rate limit" in raw_err or "too many" in raw_err)
                        else "not_logged_in" if any(w in raw_err for w in ("not logged in", "unauthenticated", "sign in", "401"))
                        else "truncated" if any(w in raw_err for w in ("max_tokens", "truncated"))
                        else "cli_failed")
                detail = "工具权限被拦截" if denied else f"退出码 {r.returncode}，状态 {res.get('status') or '未知'}"
                raise DriverError(code, detail)
            if res.get("structured_output") is not None:
                return res["structured_output"]
            if (res.get("response") or "").strip():
                return parse(res["response"])
            raise DriverError("no_output", "程序报告成功，却没有交出答卷")
        finally:
            agy_clean(exe, env, cwd, cids)


def ration(cfg, text, pictures):
    """按剩余预算算出这一笔的 (输入上限, 输出上限)。保证不了就拒发。
    输入按字节数算，哪种分词法都不会切得比字节还碎；一张图值多少各家不同，只能由读者照服务商的说明填。"""
    api, spent = cfg["api"], cfg.get("spent") or {"tokens": 0, "usd": 0}
    price_in, price_out = api["usd_per_mtok_in"], api["usd_per_mtok_out"]
    priced = (cfg["max_cost_usd"] or 0) > 0 and price_in > 0 and price_out > 0
    if cfg["max_cost_usd"] is not None and not priced:
        raise DriverError("paid_cap", "美元上限需要同时填入有效的输入和输出单价")
    if not priced and not cfg["max_total_tokens"]:
        raise DriverError("paid_cap", "按量通道要先设好上限：填 api 单价配合 max_cost_usd，或填 max_total_tokens")
    if pictures and not api["max_tokens_per_image"]:
        raise DriverError("paid_cap", "按量通道要发页图，得先照服务商的说明在 api.max_tokens_per_image 填一张图最多算多少 Token")
    most_in = len(text.encode("utf-8", "replace")) + 1000 + pictures * api["max_tokens_per_image"]
    room = [api["max_output_tokens"]]
    room += [cfg["max_total_tokens"] - spent["tokens"] - most_in] if cfg["max_total_tokens"] else []
    room += [((cfg["max_cost_usd"] - spent["usd"]) * 1e6 - most_in * price_in) / price_out] if priced else []
    if min(room) < min(4000, api["max_output_tokens"]):  # 余量太小时写不完，发了也是白花
        raise DriverError("paid_cap", f"这本书累计约 {spent['usd']:.2f} 美元、{spent['tokens']} Token，剩下的不够再办一笔，已停车")
    return most_in, int(min(room))


def settle(cfg, rc, tin, tout):
    rc.update(input_tokens=tin, output_tokens=tout, est_cost_usd=(tin * cfg["api"]["usd_per_mtok_in"] + tout * cfg["api"]["usd_per_mtok_out"]) / 1e6)


def parse(text):
    text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text)
    try:
        return json.loads(text)
    except ValueError:
        raise DriverError("bad_json", "交回的不是合法 JSON") from None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None  # 跟着跳转会把密钥和书稿带去别的地址


def https_api(cfg, slot, prompt, images, schema, rc):
    """按量通道。发出前按剩余预算算好这一笔最多写多少，写进请求。"""
    api, claude_style = cfg["api"], cfg["api"]["wire_format"] == "anthropic"
    key, base = os.environ.get(api["api_key_env"] or " "), api["base_url"].rstrip("/")
    if not key:
        raise DriverError("api_key_missing", "没有找到 api_key_env 指定的环境变量")
    if not re.match(r"https://|http://(127\.0\.0\.1|localhost)[:/]", base + "/"):
        raise DriverError("bad_config", "api.base_url 必须以 https:// 开头")
    rule = "只返回一个 JSON 对象，不加任何说明或代码围栏。它必须符合这份 JSON Schema：\n" + json.dumps(schema, ensure_ascii=False)
    most_in, most_out = ration(cfg, rule + prompt + "".join(label for label, _ in images), len(images))
    settle(cfg, rc, most_in, most_out)  # 先按最坏情形记，收到回执再改成实数
    content, body = anthropic_content(prompt, images), {"model": slot["model"], "max_tokens": most_out, "stream": False}
    if claude_style:
        url = base + "/v1/messages"
        body.update(system=rule, thinking={"type": "disabled"}, messages=[{"role": "user", "content": content}])
    else:
        url = base + "/chat/completions"
        content = [c if c["type"] == "text" else {"type": "image_url", "image_url": {"url": f"data:{c['source']['media_type']};base64,{c['source']['data']}"}} for c in content]
        body.update(response_format={"type": "json_object"}, messages=[{"role": "system", "content": rule}, {"role": "user", "content": content}])
    head = {"Content-Type": "application/json", "Authorization": f"Bearer {key}", **({"x-api-key": key, "anthropic-version": "2023-06-01"} if claude_style else {})}
    rc["outcome"] = "unknown"
    if cfg.get("hold"):
        cfg["hold"](rc)  # 先挂账再发，中途断电也不会漏记
    response = None
    try:
        response = urllib.request.build_opener(NoRedirect).open(urllib.request.Request(url, json.dumps(body).encode(), head), timeout=cfg["timeout_s"])
        with response as r:
            got = json.loads(r.read())
    except urllib.error.HTTPError as exc:
        raise DriverError({401: "not_logged_in", 402: "usage_limit", 403: "not_logged_in", 429: "http_429"}.get(exc.code, "http_error"), f"HTTP {exc.code}") from None
    except TimeoutError:
        raise DriverError("timeout", f"等了 {cfg['timeout_s']} 秒没有交稿") from None
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        if response is None and isinstance(reason, (ConnectionRefusedError, socket.gaierror)):
            rc.update(outcome="not_sent", input_tokens=0, output_tokens=0, est_cost_usd=0)
        late = isinstance(reason, TimeoutError)
        raise DriverError("timeout" if late else "network", f"网络不通（{type(exc).__name__}）") from None
    except ValueError:
        raise DriverError("bad_json", "服务端返回的不是 JSON") from None
    use = got.get("usage") or {}
    tin = sum(use.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")) if "input_tokens" in use else use.get("prompt_tokens")
    tout = use.get("output_tokens", use.get("completion_tokens"))
    if any(type(v) is not int or v < 0 for v in (tin, tout)):
        raise DriverError("bad_reply", "缺少用量回执")
    rc["outcome"] = "received"
    # 实际用量越过了事先算好的上限，就不能再信这套算法，由护栏停车
    rc.update(over="输出" if (tout or 0) > most_out else "输入" if (tin or 0) > most_in else "", per_image=api["max_tokens_per_image"])
    settle(cfg, rc, most_in if tin is None else tin, most_out if tout is None else tout)
    rc["actual_model"] = got.get("model") or slot["model"]
    choice = {} if claude_style else (got.get("choices") or [{}])[0]
    reason = got.get("stop_reason") if claude_style else choice.get("finish_reason")
    if reason not in ("end_turn", "stop_sequence", "stop"):
        raise DriverError("truncated" if reason in ("max_tokens", "length") else "no_output", f"没有正常写完（{reason}）")
    text = "".join(c.get("text", "") for c in got.get("content") or [] if c.get("type") == "text") if claude_style else (choice.get("message") or {}).get("content")
    if not (text or "").strip():
        raise DriverError("no_output", "服务端返回了空白答卷")
    return parse(text)


def call(cfg, slot_name, prompt, images, schema):
    """images 是 [(标签, 路径)]。会不会扣钱、扣不扣得起，都在发出之前判定。cfg 里可带 spent（已花的）与 hold（挂账）。"""
    from contracts import model_slot
    slot = model_slot(cfg, slot_name)
    rc = {"provider": cfg["provider"], "slot": slot_name, "requested_model": slot.get("model", ""), "actual_model": "", "input_tokens": 0, "output_tokens": 0, "est_cost_usd": 0,
          "util_5h": None, "util_7d": None, "resets_at": None, "resets_7d": None, "overage": False, "paid": False}
    start = time.time()
    try:
        rc["paid"] = cfg["provider"] == "https-api"
        if not rc["paid"]:
            confirm_subscription(cfg)
            if cfg.get("hold"):
                cfg["hold"](rc)
        elif cfg["allow_paid_api"] is not True:
            raise DriverError("paid_api_blocked", "这条通道按量扣钱，config.json 没有打开 allow_paid_api，已拒发")
        return {"claude-cli": claude_cli, "codex-cli": codex_cli, "agy-cli": agy_cli, "https-api": https_api}[cfg["provider"]](cfg, slot, prompt, images, schema, rc), rc
    except (DriverError, KeyboardInterrupt) as exc:
        exc.receipt = rc  # 中途打断的请求可能已经计费，也要入账
        raise
    except Exception as exc:
        raise DriverError("bad_reply", f"答复的形状不对（{type(exc).__name__}）", rc) from None
    finally:
        rc["duration_s"] = round(time.time() - start, 1)
