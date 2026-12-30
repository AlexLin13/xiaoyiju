"""运行资料独立保存逐笔安全回执。上次中断时只认已经原子落盘的收件。"""
import hashlib
import json
import math
import time
import uuid
from pathlib import Path

import drivers
import quota
from contracts import SafeStop, read_json, write_json


def limits(cfg, args):
    for key, attr in (("limit", "limit"), ("max_total_tokens", "max_tokens"), ("max_cost_usd", "max_usd")):
        values = [v for v in (cfg.get(key), getattr(args, attr, None)) if v is not None]
        for v in values:
            if type(v) not in (int, float) or not math.isfinite(v) or v < 0 or key != "max_cost_usd" and type(v) != int:
                raise SafeStop("bad_config", f"{key} 上限无效")
        cfg[key] = min(values, default=None)
    return cfg


def initialize(home, legacy):
    path = home / "安全.json"
    if path.exists():
        raise SafeStop("guard", "已经交接，不能重置安全账")
    rows = []
    if legacy is not None:
        shelf = Path(legacy) / "书档"
        if not shelf.is_dir():
            raise SafeStop("bad_source", "请指定含书档的第一代根目录")
        previous = quota.gather(shelf)
        if any(shelf.glob("*/在途请求.json")) or any(
                r.get("paid") and r.get("error_code") in {"lost", "interrupted", "timeout", "network", "http_error", "http_429", "not_logged_in", "usage_limit"}
                for r in previous):
            raise SafeStop("unsettled", "旧目录有未清支出，先在原地核账")
        rows = [r for r in previous if quota.tells(r) or "clear" in r]
    write_json(path, {"rows": rows, "pending": None})


UNSETTLED = "按量请求计费不明，已按最坏估值挂账计入本书预算。请先核账，再在剩余预算内续办。"


def close_pending(file, state, row=None, reason="lost"):
    """有收件按回执结算，无收件按发前占额记账。只对本次补结的未知费用停报。"""
    hold = state["pending"]
    if row is None:
        row = {**hold["reserve"], "request": hold["id"], "key": hold["key"],
               "owner": hold["owner"], "at": time.time(), "error_code": reason}
        if row["paid"]:
            row["outcome"] = "unknown"
    state["rows"].append(row)
    state["pending"] = None
    write_json(file, state)
    return row


def recover(home):
    file = home / "安全.json"
    if not file.exists():
        raise SafeStop("guard", "请先 init --legacy 旧目录，首次使用可 init --first")
    state = read_json(file)
    hold = state["pending"]
    if hold:
        inbox = home / "收件" / (hold["id"] + ".json")
        if not inbox.exists():
            row = close_pending(file, state)
        else:
            received = read_json(inbox)
            if received["id"] != hold["id"] or received["row"]["key"] != hold["key"] or received["row"]["owner"] != hold["owner"]:
                raise SafeStop("unsettled", "收件编号不符")
            row = close_pending(file, state, received["row"])
        if row.get("outcome") == "unknown":
            raise SafeStop("unsettled", UNSETTLED)
    return state


def admit(desk, state, step):
    cfg = desk.cfg
    if cfg["limit"] is not None and desk.sent >= cfg["limit"]:
        raise SafeStop("limit", "本次允许的请求次数已用完")
    if cfg["max_cost_usd"] == 0 or cfg["max_total_tokens"] == 0:
        raise SafeStop("paid_cap", "上限为零，禁止发送")
    if cfg["provider"] != "https-api" and any(cfg[k] is not None for k in ("max_total_tokens", "max_cost_usd")):
        raise SafeStop("paid_cap", "订阅通道无法保证 Token 或美元硬上限，请只用 --limit")
    stops = quota.judge(state["rows"], cfg)
    if stops and (step != "doctor" or cfg["provider"] not in quota.PROVIDERS or any(s[2] for s in stops)):
        raise SafeStop(stops[0][0], "；".join(s[1] for s in stops))
    if cfg["provider"] != "https-api":
        return
    for row in reversed(state["rows"]):
        if row.get("over") and (row["over"] == "输出" or cfg["api"]["max_tokens_per_image"] <= row["per_image"]):
            raise SafeStop("paid_cap", "服务端用量越过预估上限，已停车")


def post(desk, step, batch, slot, text, images, schema):
    home, cfg = desk.home, desk.cfg
    state = recover(home)
    owner = desk.book.parent.name if desk.book.name == "办理" else desk.book.name
    identity = [owner, cfg["provider"], step, batch, text, schema, cfg.get("revision"),
                [(label, hashlib.sha256(Path(p).read_bytes()).hexdigest()) for label, p in images]]
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    for row in reversed(state["rows"]):
        if row.get("owner") != owner:
            continue
        if row.get("key") == key and not row.get("error_code") and row.get("request") not in {r.get("request") for r in desk.rows}:
            saved = home / "收件" / (row["request"] + ".json")
            if saved.exists():
                return read_json(saved)["data"], row
        break
    admit(desk, state, step)
    ticket = uuid.uuid4().hex
    file = home / "安全.json"

    def hold(rc):
        state["pending"] = {"id": ticket, "owner": owner, "key": key, "reserve": dict(rc)}
        write_json(file, state)

    paid = [r for r in state["rows"] if r.get("owner") == owner and r.get("paid")]
    spent = {"tokens": sum(r["input_tokens"] + r["output_tokens"] for r in paid),
             "usd": sum(r["est_cost_usd"] for r in paid)}
    data, error = None, None
    try:
        data, receipt = drivers.call({**cfg, "spent": spent, "hold": hold}, slot, text, images, schema)
    except KeyboardInterrupt:
        if state["pending"]:
            row = close_pending(file, state, reason="interrupted")
            if row["paid"]:
                raise SafeStop("unsettled", UNSETTLED) from None
        raise
    except drivers.DriverError as exc:
        error, receipt = exc, exc.receipt
    if state["pending"] or not error or receipt.get("input_tokens"):
        desk.sent += 1
        row = {**receipt, "at": time.time(), "key": key, "owner": owner, "request": ticket,
               "step": step, "batch_id": batch, "error_code": error.code if error else ""}
        write_json(home / "收件" / (ticket + ".json"), {"id": ticket, "row": row, "data": data})
        close_pending(file, state, row)
        if row.get("outcome") == "unknown":
            raise drivers.DriverError("unsettled", UNSETTLED, row)
    if error:
        raise error
    return data, row
