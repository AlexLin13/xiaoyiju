"""全局契约：Schema、校验、原子落盘、账本，以及所有工序共用的派活台 Desk。"""
import hashlib, json, os, re, sys, time
from pathlib import Path

import drivers, quota

ROOT = Path(__file__).resolve().parents[1]
STEP_DEFAULTS = {"transcribe": "vision", "audit": "fast", "glossary": "fast", "translate": "fast",
                 "review": "fast", "notes": "fast", "notes_review": "heavy"}
DEFAULTS = {"provider": "claude-cli", "exe": "", "timeout_s": 600, "max_utilization": 0.85, "allow_paid_api": False, "guide": False, "limit": None, "max_cost_usd": None, "max_total_tokens": None, "allow_unknown_limits": False,
            "slots": {"heavy": {"model": "opus", "effort": "high"}, "fast": {"model": "sonnet", "effort": "medium"}, "vision": None},
            "step_slots": dict.fromkeys(STEP_DEFAULTS), "review": False, "ai_notes": False,
            "api": {"wire_format": "openai", "base_url": "", "api_key_env": "", "usd_per_mtok_in": 0, "usd_per_mtok_out": 0, "max_output_tokens": 32000, "max_tokens_per_image": 0}}
KINDS = ["heading", "body", "footnote", "figure", "caption", "front_matter", "pub_meta"]
MARK = re.compile(r"\[(\d{1,3}[a-z]?|[*†‡§‖¶](?: *[*†‡§‖¶]){0,2}) *\)?\]")


def obj(**props):
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def arr(items):
    return {"type": "array", "items": items}


STR, INT, BOOL = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}
WIN = obj(blocks=arr(obj(local_id=INT, kind={"type": "string", "enum": KINDS}, level=INT, start_page=INT, end_page=INT, note_id=STR,
                         bbox=arr(INT), text=STR, illegible=arr(STR), carry_over=BOOL, still_open=BOOL)))
LOOK_PAGE = obj(page=INT, has_content=BOOL, anchors=arr(STR), footnote_ids=arr(STR), figure_count=INT)
AUDIT = obj(pages=arr(LOOK_PAGE))
GLOSSARY = obj(book_title_zh=STR, author_zh=STR, headings=arr(obj(id=STR, zh=STR)), terms=arr(obj(src=STR, zh=STR, note_en_once=BOOL, context=STR)))
TRANS = obj(items=arr(obj(id=STR, zh=STR)))
REVIEW = obj(fixes=arr(obj(id=STR, fixed_zh=STR)),
             doubts=arr(obj(id=STR, kind={"type": "string", "enum": ["meaning", "missing", "term", "illegible"]}, quote_zh=STR, reason=STR)))
NOTES_OFF = {"enabled": False, "guide": None, "ai_notes": []}


class SafeStop(RuntimeError):
    """安全停车：已落盘的都有效，原命令重跑即可接续。code 见 drivers 的错误名，另有 limit、guard、paid_cap。"""
    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


class BadDelivery(RuntimeError):
    """重派后仍不合格。problems 是逐条客观原因，data 是最后一次交件（可能为 None），oversize 表示超时或截断，适合拆小再派。"""
    def __init__(self, batch_id, problems, data=None, oversize=False):
        super().__init__(f"{batch_id} 交件不合格：" + "；".join(problems[:6]))
        self.batch_id, self.problems, self.data, self.oversize = batch_id, problems, data, oversize


def schema_errors(data, schema, at="$"):
    want = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool}[schema["type"]]
    if not isinstance(data, want) or (want is int and isinstance(data, bool)):
        return [f"{at} 应为 {schema['type']}"]
    if "enum" in schema and data not in schema["enum"]:
        return [f"{at} 取值不在允许范围"]
    if want is str and re.search("[\ud800-\udfff]", data):
        return [f"{at} 含有残缺的字符编码"]
    if want is list:
        return [e for i, x in enumerate(data) for e in schema_errors(x, schema["items"], f"{at}[{i}]")]
    if want is dict:
        gap = [f"{at} 缺 {k}" for k in schema["required"] if k not in data]
        extra = data.keys() - schema["properties"].keys()
        if extra:
            gap.append(f"{at} 多出 {len(extra)} 个未定义字段")
        return gap or [e for k, s in schema["properties"].items() for e in schema_errors(data[k], s, f"{at}.{k}")]
    return []


def note_marks(text):
    return MARK.findall(text)


def words(text):
    return re.findall(r"[^\W_]+(?:['’\-][^\W_]+)*", text)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    return data


def load_config(root):
    """读 config.json 并补齐缺省。写错名字的设置直接报错，免得护栏悄悄失效。"""
    file = Path(root) / "config.json"
    def blend(base, mine, at=""):
        if not isinstance(mine, dict):
            raise SafeStop("bad_config", f"config.json 的 {at.rstrip('.') or '顶层'} 要填对象")
        for k in mine:
            if k not in base:
                raise SafeStop("bad_config", f"config.json 里有不认识的设置 {at}{k}")
        return {k: blend(v, mine[k], f"{at}{k}.") if isinstance(v, dict) and k in mine and k not in ("heavy", "fast") and isinstance(mine[k], dict) else mine.get(k, v) for k, v in base.items()}
    try:
        mine = read_json(file) if file.exists() else {}
        cfg = blend(json.loads(json.dumps(DEFAULTS)), mine)
    except ValueError:
        raise SafeStop("bad_config", "config.json 不是合法 JSON") from None
    import math
    num = lambda v: type(v) in (int, float) and math.isfinite(v)
    if not num(cfg["max_utilization"]) or not 0 < cfg["max_utilization"] <= 1:
        raise SafeStop("bad_config", "config.json 的上限要填数字，max_utilization 在 0 到 1 之间")
    if not isinstance(cfg["api"], dict) or any(not num(v) or v < 0 for k, v in cfg["api"].items() if k.startswith(("usd_", "max_"))) or cfg["api"]["max_output_tokens"] < 1000:
        raise SafeStop("bad_config", "config.json 的单价与上限要填不小于 0 的数字，api.max_output_tokens 不能低于 1000")
    if (cfg["provider"] not in ("claude-cli", "codex-cli", "agy-cli", "https-api") or not isinstance(cfg["slots"], dict)
            or not cfg["slots"].get("heavy") or not cfg["slots"].get("fast")):
        raise SafeStop("bad_config", "config.json 的 provider 或 slots 填写有误")
    if not isinstance(cfg["step_slots"], dict) or any(type(cfg[k]) is not bool for k in ("review", "ai_notes", "guide", "allow_paid_api", "allow_unknown_limits")):
        raise SafeStop("bad_config", "config.json 的 step_slots 须是对象，review 和 ai_notes 须是布尔值")
    for group in ("slots", "step_slots"):
        for name, slot in cfg[group].items():
            if slot is None:
                continue
            if (not isinstance(slot, dict) or set(slot) - {"model", "effort"}
                    or not isinstance(slot.get("model"), str) or not isinstance(slot.get("effort", ""), str)):
                raise SafeStop("bad_config", f"config.json 的 {group}.{name} 须填写 model，可选填 effort")
    from safety import limits
    return limits(cfg, None)


def model_slot(cfg, name):
    override = cfg.get("step_slots", {}).get(name)
    return override if override is not None else cfg["slots"].get(STEP_DEFAULTS.get(name, name)) or cfg["slots"]["heavy"]


def pair_notes(blocks):
    """给正文注号找原注，返回 ({(块 id, 注号): 原注块 id}, [(块 id, 没配上的注号)], [没有注号指向的原注块 id])。
    先找同页或下一页的，再找章末书末的；同号有多条又无法按次序一一对应时宁可不配。"""
    notes, paired, far, hit = [(i, b) for i, b in enumerate(blocks) if b["kind"] == "footnote"], {}, {}, set()
    for i, b in enumerate(blocks):
        for m in note_marks(b["text"]) if b["kind"] != "footnote" else ():
            near = [n["id"] for j, n in notes if j > i and n["note_id"] == m and b["start_page"] <= n["start_page"] <= b["end_page"] + 1]
            if near:
                pick = next((n for n in near if n not in hit), near[0])  # 没用过的优先；都用过说明同一条注被引了多次
                paired.setdefault((b["id"], m), pick)
                hit.add(pick)
            elif (b["id"], m) not in paired and b["id"] not in far.get(m, []):
                far.setdefault(m, []).append(b["id"])
    lost, epub, page = [], any(b.get("src_ref") for b in blocks), {b["id"]: b for b in blocks}
    for m, ids in far.items():
        same = [n for _, n in notes if n["note_id"] == m]
        rest = [n["id"] for n in same if n["id"] not in hit]
        # 全书只有这一条同号注时，可以是一条注被引多次。EPUB 的注号由 s01 统一编过，尽可放心；扫描书重号常见，只认同页的
        shared = [i for i in ids if len(same) == 1 and (epub or page[i]["start_page"] <= same[0]["start_page"] <= page[i]["end_page"] + 1)]
        if len(rest) == len(ids):
            paired.update({(i, m): n for i, n in zip(ids, rest)})
            hit.update(rest)
        else:
            paired.update({(i, m): same[0]["id"] for i in shared})
            hit.update(same[0]["id"] for _ in shared)
            lost += [(i, m) for i in ids if i not in shared]
    return paired, lost, [n["id"] for _, n in notes if n["id"] not in hit]


def needs_zh(block):
    return block["kind"] not in ("figure", "pub_meta")


def load_trans(desk, blocks):
    """只认身份和原文都相符的段，绝不跨段按相同原文认领。"""
    now = {b["id"]: digest(b["text"]) for b in blocks}
    file = desk.path("译文.json")
    if not file.exists():
        return {}, []
    batch = read_json(file)
    items = {it["id"]: it for it in batch["items"] if now.get(it["id"]) == it["en_sha"]}
    return items, [d for d in batch["doubts"] if d["id"] in items]


def clock(ts):
    return time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "未知"


class Desk:
    """一本书的派活台。各工序只通过 ask() 用模型，护栏、记账、验收、重派一次都在这里。"""
    def __init__(self, book, cfg, limit=None):
        from safety import limits
        from types import SimpleNamespace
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
            from safety import post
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



def utf8_console():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
