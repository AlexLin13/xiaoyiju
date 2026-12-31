"""一本书的派活、交件校验与逐笔记账。"""
import time
from pathlib import Path
from types import SimpleNamespace

import drivers
import quota
from contracts import BadDelivery, SafeStop, schema_errors
from safety import limits, post


def clock(ts):
    return time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "未知"


class Desk:
    """一本书的派活台。各工序只通过 ask() 用模型，护栏、记账、验收、重派一次都在这里。"""
    def __init__(self, book, cfg, limit=None):
        self.book = Path(book)
        self.cfg = limits(dict(cfg), SimpleNamespace(limit=limit))
        self.home = self.book.parents[2] / "运行资料" if self.book.name == "办理" else self.book.parent / "运行资料"
        self.sent = 0
        self.ledger = self.book / "ledger.jsonl"
        self.rows = quota.read(self.ledger) if self.ledger.exists() else []

    def path(self, *parts):
        path = Path(*parts)
        if self.book.name == "办理":
            if path.as_posix() == "02_source/02_blocks.json":
                return self.book / "底本.json"
            if path.parts[:1] == ("01_pages",) and path.suffix in (".png", ".webp"):
                return self.book.parent / "缓存" / path.name
        return self.book / path

    def say(self, text):
        print(text, flush=True)

    def ask(self, step, batch_id, slot, prompt, schema, check=None, images=(), retry=True):
        """派一批。check(data) 返回问题清单（空为合格）。不合格带着问题重派一次，再不合格抛 BadDelivery。
        超时或截断不原样重派，直接抛 oversize 的 BadDelivery，由工序决定拆小。"""
        problems, data = [], None
        for _ in range(2 if retry else 1):
            text = prompt if not problems else prompt + "\n\n上一次交件没有通过机器检查，请整份重交，并改正：\n- " + "\n- ".join(problems[:20])
            code, receipt = "interrupted", {}
            try:
                data, receipt = post(self, step, batch_id, slot, text, list(images), schema)
                problems = schema_errors(data, schema) or (check(data) if check else [])
                code = "rejected" if problems else ""
            except drivers.DriverError as exc:
                receipt, code = exc.receipt, exc.code
                if code in ("timeout", "truncated"):
                    raise BadDelivery(batch_id, [exc.text], oversize=True) from exc
                if code not in ("no_output", "bad_json"):
                    week = (receipt.get("util_7d") or 0) >= 1
                    back = f"，{clock(receipt.get('resets_7d' if week else 'resets_at'))} 恢复" if code == "usage_limit" else ""
                    raise SafeStop(code, exc.text + back) from exc
                problems, data = [exc.text], None
            except KeyboardInterrupt as exc:
                receipt = getattr(exc, "receipt", {})
                raise
            finally:
                if receipt:
                    self.log(step, batch_id, receipt, code)
            if not problems:
                return data
        raise BadDelivery(batch_id, problems, data)

    def log(self, step, batch_id, receipt, code):
        row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "at": time.time(), "step": step, "batch_id": batch_id, **receipt, "ok": not code, "error_code": code}
        quota.append(self.ledger, row)
        self.rows.append(row)
