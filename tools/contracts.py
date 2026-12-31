"""全局契约：Schema、校验、原子落盘及工序共用的基础函数。"""
import hashlib, json, math, os, re, sys
from pathlib import Path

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


def bad_source(text):
    return SafeStop("bad_source", text)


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


def weight(text):
    """词数。不用空格分词的文字按字符折算，免得整本书被当成几个词。"""
    return max(len(words(text)), len(text) // 8)


def first_batch(rest):
    """从头取一批，返回块数。只看剩下的块，所以办到一半重排，后面的分法不变。"""
    low, high = 800, 1200  # 一批的词数下限、上限
    sums, head = [0], [b["kind"] == "heading" for b in rest]
    for b in rest:
        sums.append(sums[-1] + weight(b["text"]))
    if sums[-1] <= high + low // 4:
        return len(rest)
    # 快到末尾时匀着分，免得最后只剩几十个词单派一批
    cap = high if sums[-1] >= high + low else sums[-1] * 0.6
    n = next(i for i in range(1, len(rest) + 1) if i == len(rest) or sums[i + 1] > cap)
    while n < len(rest) and (sums[n] < low // 2 or all(head[:n])):
        n += 1
    # 级别越高的标题越是自然的断处；同级取靠后的，少派几批
    cuts = [i for i in range(1, min(n + 1, len(rest))) if sums[i] >= low // 2 and head[i] and not head[i - 1]]
    if cuts:
        return min(cuts, key=lambda i: (rest[i]["level"], -i))
    while n < len(rest) and head[n - 1] and not all(head[:n - 1]):
        n -= 1  # 标题不落在批尾，和它管的正文放在一起
    return n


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
    for key in BUDGET_KEYS:
        validate_budget(key, cfg[key])
    return cfg


BUDGET_KEYS = ("limit", "max_total_tokens", "max_cost_usd")


def validate_budget(key, v):
    if v is None:
        return
    if type(v) not in (int, float) or not math.isfinite(v) or v < 0 or key != "max_cost_usd" and type(v) != int:
        raise SafeStop("bad_config", f"{key} 上限无效")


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


def unpaired(blocks, last):
    """注号对不上的如实列出。末窗借页看到的注号，原注归下一窗，不算缺。"""
    page = {b["id"]: b for b in blocks}
    _, lost, idle = pair_notes(blocks)
    return ([{"page": page[i]["start_page"], "id": i, "msg": f"正文注号 [{m}] 没有找到对应的原注"} for i, m in lost if page[i]["end_page"] <= last]
            + [{"page": page[i]["start_page"], "id": i, "msg": f"原注 [{page[i]['note_id']}] 没有在正文里找到注号"} for i in idle])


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


def utf8_console():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
