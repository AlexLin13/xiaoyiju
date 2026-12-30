"""订阅停车信号的逐项判定，兼读旧版停车记录。"""
import json, os, time
from datetime import datetime
from pathlib import Path

FOLDER = "额度记录"
PROVIDERS = ("claude-cli", "agy-cli")
NAMES = {"5h": "5 小时", "7d": "7 天"}
ASK_DOCTOR = "额度恢复后运行一次 python 程序区/tools/run_book.py doctor --real，它查到确已恢复才会放行"


def append(path, row):
    """添一行。上一行若因断电写残，先另起一行，免得连累这一行。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "ab+") as f:
        if f.seek(0, 2):
            f.seek(-1, 2)
            torn = f.read(1) != b"\n"
            f.seek(0, 2)
            f.write(b"\n" if torn else b"")
        f.write(json.dumps(row, ensure_ascii=False).encode("utf-8") + b"\n")


def read(path):
    out = []
    for s in Path(path).read_bytes().decode("utf-8", "replace").split("\n"):
        try:
            out.append(json.loads(s))
        except ValueError:
            pass
    return [r for r in out if isinstance(r, dict)]


def windows(row):
    number = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else None  # 读不懂的一律算没说
    return {"5h": (number(row.get("util_5h")), number(row.get("resets_at"))), "7d": (number(row.get("util_7d")), number(row.get("resets_7d")))}


def tells(row, provider=None):
    """这张回执说没说得出额度或计费的事。没有发到服务端的不算。"""
    p = row.get("provider")
    ok = p == provider if provider else p in PROVIDERS
    return ok and p in PROVIDERS and bool(row.get("input_tokens") or row.get("output_tokens") or row.get("replied") or row.get("paid") or row.get("overage") or any(u is not None for u, _ in windows(row).values()))


def when(row):
    if isinstance(row.get("at"), (int, float)):
        return row["at"]
    try:
        return datetime.strptime(row["ts"], "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except (KeyError, TypeError, ValueError):
        return 0


def lacking(receipts, cfg):
    """体检的回执还差什么证据。返回 {信号: [差的证据]}，空清单才算证明已经恢复。没说不等于没有，少一个槽说清楚都不行。"""
    gaps = {k: [] if all(windows(r)[k][0] is not None for r in receipts) else [f"{name}额度"] for k, name in NAMES.items()}
    said = lambda key: all(r.get(key) is False for r in receipts)
    gaps["overage"] = [*gaps["5h"], *gaps["7d"], *([] if said("overage") else ["有没有在用超额"])]  # 分不清是哪个窗口用满引起的，两个都要看到
    gaps["paid"] = [] if said("paid") else ["走的是不是订阅"]
    if not receipts or not all(tells(r, cfg["provider"]) and not judge([r], cfg) for r in receipts):
        gaps = {k: gap or ["每个模型槽都正常的回执"] for k, gap in gaps.items()}
    return gaps


def later(*signals):
    """合并两个信号的恢复时间，有一个说不清就算说不清。"""
    return None if any(not s["reset"] for s in signals) else max(s["reset"] for s in signals)


def fold(rows, top, now, provider=None):
    """按时间合成当前状态 {信号: {used, reset, since}}。没到恢复时间，后来的低读数压不掉先前的触线。"""
    state = {}
    alive = lambda t: {k: s for k, s in state.items() if not s["reset"] or s["reset"] > t}
    keep = lambda r: ("clear" in r and (provider is None or r.get("provider", "claude-cli") == provider)) or tells(r, provider)
    for row in sorted((r for r in rows if keep(r)), key=when):
        at = when(row)
        state = alive(at)
        if "clear" in row:
            state = {k: s for k, s in state.items() if s["reset"] or s["since"] > row["clear"] or k not in row.get("signals", ())}
            continue
        for k, (used, reset) in windows(row).items():
            if used is None:
                continue
            new, old = {"used": used, "reset": reset, "since": at}, state.get(k)
            if old:
                hot = [s for s in (old, new) if s["used"] >= top] or [max(old, new, key=lambda s: s["used"])]
                new = {"used": max(old["used"], used), "reset": later(*hot), "since": hot[-1]["since"]}
            state[k] = new
        if row.get("overage"):
            # 超额要到已用满的那个窗口恢复才算完；看不出是哪个窗口，或有一个窗口没说，就等体检
            both = all(used is not None for used, _ in windows(row).values())
            full = [{"reset": reset} for used, reset in windows(row).values() if both and used >= 1]
            new = {"reset": later(*full) if full else None, "since": at}
            state["overage"] = {**new, "reset": later(new, state["overage"])} if "overage" in state else new
        if row.get("paid"):
            state["paid"] = {"reset": None, "since": at}
        if all(used is None for used, _ in windows(row).values()):
            state["blind"] = {"reset": None, "since": at}
        else:
            state.pop("blind", None)
    return alive(now)


def gather(shelf):
    """书架上全部记录。账本也一并看，重复无妨；记录另存一份，删掉书档也不会忘。"""
    shelf = Path(shelf)
    return [r for pattern in (f"{FOLDER}/*.jsonl", "*/ledger.jsonl") for f in shelf.glob(pattern) for r in read(f)]


def judge(rows, cfg):
    """返回 [(错误名, 说明, 恢复时间)]，空就是可以办。恢复时间为 None 的要等体检解除。"""
    provider = cfg["provider"]
    if provider not in PROVIDERS:
        return []
    top, state, out = cfg["max_utilization"], fold(rows, cfg["max_utilization"], time.time(), provider), []

    def stop(code, text, signal):
        back = time.strftime("%m-%d %H:%M 恢复", time.localtime(signal["reset"])) if signal["reset"] else "恢复时间不明，" + ASK_DOCTOR
        out.append((code, f"{text}，{back}", signal["reset"]))
    if "paid" in state:
        who = "Claude 程序" if provider == "claude-cli" else "Antigravity (agy) 程序"
        out.append(("paid_api_blocked", f"有回执说 {who}走了按量密钥，不是订阅，已停车。查明并改回订阅登录后，运行一次 python 程序区/tools/run_book.py doctor --real，它查到确是订阅才会放行", None))
    if "overage" in state:
        stop("guard", "账号正在使用超额付费用量", state["overage"])
    for k, name in NAMES.items():
        if k in state and state[k]["used"] >= top:
            stop("guard", f"{name}额度已用 {state[k]['used']:.0%}，到了 {top:.0%} 的护栏", state[k])
    if "blind" in state and not cfg["allow_unknown_limits"]:
        out.append(("guard", "读不到订阅额度，护栏失明，已停车。运行一次 python 程序区/tools/run_book.py doctor --real，读数恢复了就会放行；一直读不到又确认无妨，可在 config.json 打开 allow_unknown_limits", None))
    return out
