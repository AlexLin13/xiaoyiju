"""仅通过主入口显式 --real 体检。"""
import json, time
import quota
from contracts import ROOT, STEP_DEFAULTS, STR, SafeStop, digest, model_slot, obj, read_json, write_json

SMOKE = ROOT / "assets" / "smoke_page.png"
# 都是编出来的，看不到图的模型猜不中
ANSWER = {"number": "7316", "broken_word": "marvanthine", "note_mark": "6", "figure_letters": "KRZ"}
ITEMS = {"number": "四位数", "broken_word": "行末断开的单词", "note_mark": "上标注号", "figure_letters": "插图里的字母"}
CARD = obj(**{k: STR for k in ANSWER})
LOOK = """请看附图，把看到的四项填进答卷，照图逐字母填写，不要换成你认识的词。
- number：正文里的四位数。
- broken_word：正文里在行末断开的那个单词，接回完整，不带连字符。
- note_mark：正文里的上标注号，只填记号。
- figure_letters：插图框里的三个大写字母，从左到右连写。
看不到图片就全部填空串。"""
COPY = "请把下面四项原样填进答卷：" + json.dumps(ANSWER)


def draw_smoke(path=SMOKE):
    """重画读图小样。图里记下答案的指纹，测试据此核对图和 ANSWER 没有脱节。"""
    from PIL import Image, ImageDraw, ImageFont, PngImagePlugin
    im, font, tiny = Image.new("L", (980, 640), 250), ImageFont.load_default(23), ImageFont.load_default(15)
    pen, word = ImageDraw.Draw(im), ANSWER["broken_word"]
    lines = ["The keeper of the old light at Ostrevant counted some", f"{ANSWER['number']} herons in the first week of March, and he wrote the",
             f"figure down in a ledger bound in faded {word[:6]}-", f"{word[6:]} cloth.", "Nobody has since explained why the birds came so early,", "or where they went when the ice broke."]
    for n, line in enumerate(lines):
        pen.text((90, 50 + 36 * n), line, 30, font)
    after = 90 + pen.textlength(lines[3], font)
    pen.text((after + 2, 50 + 36 * 3 - 3), ANSWER["note_mark"], 30, tiny)
    pen.rectangle((330, 300, 650, 480), outline=60, width=2)
    pen.arc((350, 330, 630, 560), 180, 360, 90, 2)
    for n, letter in enumerate(ANSWER["figure_letters"]):
        pen.text((385 + 95 * n, 385), letter, 30, font)
    pen.text((390, 492), "Fig. 1. Marks on the ledger.", 30, tiny)
    pen.line((90, 555, 260, 555), 90)
    pen.text((90, 568), f"{ANSWER['note_mark']}  Harbour Book, vol. ii.", 30, tiny)
    note = PngImagePlugin.PngInfo()
    note.add_text("answer", digest(json.dumps(ANSWER)))
    im.save(path, optimize=True, pnginfo=note)


def slots_to_try(cfg):
    """同一套模型设置只试一次；其中任一环节读图，就用带图小样。"""
    groups = {}
    optional = {"review": "review", "notes": "ai_notes", "notes_review": "ai_notes"}
    for name in (*STEP_DEFAULTS, "heavy"):
        if name not in optional or cfg.get(optional[name]) or cfg.get("step_slots", {}).get(name):
            groups.setdefault(json.dumps(model_slot(cfg, name), sort_keys=True), []).append(name)
    return [(names, any(n in ("transcribe", "audit") for n in names)) for names in groups.values()]


def run(desk, tell=lambda level, text: print(level, text)):
    begun = time.time()
    receipts = []
    for names, sees in slots_to_try(desk.cfg):
        data = desk.ask("doctor", names[0], names[0], LOOK if sees else COPY, CARD,
                        images=[("p1", SMOKE)] if sees else [], retry=False)
        if data != ANSWER:
            raise SafeStop("bad_reply", "体检样张答案不符")
        receipts.append(desk.rows[-1])
        if desk.cfg["provider"] in quota.PROVIDERS:
            hot = quota.judge(receipts[-1:], desk.cfg)
            if hot:
                raise SafeStop(hot[0][0], hot[0][1] + "。还差这些证据：" + "、".join(k for k,v in quota.lacking(receipts, desk.cfg).items() if v))
    file = desk.home / "安全.json"
    state = read_json(file)
    begun = min([begun] + [r["at"] for r in receipts])
    gaps = quota.lacking(receipts, desk.cfg)
    state["rows"].append({"at": time.time(), "clear": begun, "provider": desk.cfg["provider"], "signals": [k for k,v in gaps.items() if not v]})
    write_json(file, state)
    stops = quota.judge(state["rows"], desk.cfg)
    if stops:
        raise SafeStop("guard", stops[0][1] + "。还差这些证据：" + "、".join(k for k,v in gaps.items() if v))
    if desk.cfg["provider"] in quota.PROVIDERS:
        state = quota.fold(receipts, desk.cfg["max_utilization"], time.time(), desk.cfg["provider"])
        missing = [v+"额度" for k,v in quota.NAMES.items() if gaps[k]]
        info = "，".join(f"{v}已用 {state[k]['used']:.0%}" for k,v in quota.NAMES.items() if k in state)
        tell("提醒" if missing else "通过", "额度读数：" + info + ("，没有读到" + "、".join(missing) if missing else ""))
    else:
        tell("通过", "体检通过")
