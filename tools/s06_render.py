"""06 纯中成书：把译文、插图、原注、存疑和账本拼成一个离线 HTML。书稿文字一律当数据，转义后才进页面。"""
import base64, html, io, os, re
from collections import defaultdict
from difflib import SequenceMatcher
from pathlib import Path

import pymupdf
from PIL import Image

from contracts import MARK, NOTES_OFF, ROOT, SafeStop, load_trans, needs_zh, note_marks, pair_notes, read_json, words

MIB = 1 << 20
FIGURES_MAX, PROOFS_MAX = 24 * MIB, 8 * MIB  # 几百页的书也要让浏览器打得开；都按 base64 后的体积算
FIGURE_SIZES = ((0, 0), (1200, 65), (900, 50), (700, 40))  # 插图总量超限时逐档压小，0 为原样
STEPS = {"01": "进书", "02_copy": "抄录底本", "02_look": "盲看核漏", "03": "专名词表", "04_draft": "初译", "04_review": "译校", "05": "注与导读"}
DOUBTS = {"meaning": "意思存疑", "missing": "可能有漏", "term": "译名存疑", "illegible": "字迹模糊"}
GLUE = "&#8288;"  # 不许在注号前换行
LEDE = '<span class="flag">这一段没有译成，下面是原文</span>'

def esc(text):
    return html.escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\ufffe\uffff]", "", str(text)))

UPPER = "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻ⁿ"

def prose(text):
    """正文转义。上标字符改用标签排，华文宋体的 ¹²³ 带斜线，看着像分数。"""
    return re.sub(f"[{UPPER}]+", lambda m: f"<sup>{m[0].translate(str.maketrans(UPPER, '0123456789+−n'))}</sup>", esc(text))

def spans(numbers):
    """[1, 2, 3, 7] 写成 1–3、7。"""
    runs = []
    for n in sorted(set(numbers)):
        if runs and runs[-1][1] == n - 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return "、".join(str(a) if a == z else f"{a}–{z}" for a, z in runs)

def data_uri(raw):
    return "data:image/webp;base64," + base64.b64encode(raw).decode()

def shrink(im, side, quality, gray=False):
    im = im.convert("L" if gray else "RGB")
    if side:
        im.thumbnail((side, side))
    buf = io.BytesIO()
    im.save(buf, "WEBP", quality=quality, method=6)
    return buf.getvalue()

def uncopied(desk, index, blocks):
    """还没有抄进合卷底本的页。空白页没有块，所以看窗口文件，不能只看块的页号。"""
    if index["mode"] != "pdf_pages":
        return set()
    wins = [read_json(f) for f in desk.path("02_source").glob("win_*.json")]
    filled = {b["start_page"] for w in wins for b in w["blocks"] if not b["carry_over"]}
    total = index.get("total", len(index["pages"]))
    return set(range(1, total + 1)) - {n for w in wins for n in w["main"]} | filled - {b["start_page"] for b in blocks}

def in_scope(desk, index, blocks, items, trial):
    """试读只出到已译的最后一段。正式成书必须全书抄完、逐块译完，差一块都不出。"""
    if trial:
        done = [n for n, b in enumerate(blocks) if needs_zh(b) and b["id"] in items]
        if not done:
            return []
        stop = done[-1] + 1
        while stop < len(blocks) and not needs_zh(blocks[stop]):
            stop += 1
        return blocks[:stop]
    lack = uncopied(desk, index, blocks)
    if lack:
        raise SafeStop("incomplete", f"底本还没有抄全，缺第 {spans(lack)} 页，先不出书")
    left = [b["id"] for b in blocks if needs_zh(b) and b["id"] not in items]
    if left:
        raise SafeStop("incomplete", f"还有 {len(left)} 段没有译文（从 {left[0]} 起），先不出书；重跑原命令即可接着办")
    if not any(needs_zh(b) for b in blocks):
        raise SafeStop("incomplete", "底本里没有可读的正文，先不出书")
    return blocks

class Text:
    """把一块译文变成 HTML，并记下注号落在哪里，供注卡跳回。"""
    def __init__(self, shown, items, paired, ai_notes, edge):
        self.ids, self.items, self.paired, self.edge = {b["id"] for b in shown}, items, paired, edge
        self.refs, self.ai, self.marks = defaultdict(list), defaultdict(list), 0
        order = {b["id"]: (n, self.raw(b)) for n, b in enumerate(shown)}
        spot = lambda n: (order[n["block_id"]][0], order[n["block_id"]][1].find(n["anchor_zh"]) % (1 << 30))  # 按读到的先后编号，找不到触发词句的排在段末
        for k, note in enumerate(sorted((n for n in ai_notes if n["block_id"] in self.ids), key=spot), 1):
            self.ai[note["block_id"]].append((k, note))

    def gap(self, b):
        it = self.items.get(b["id"], {})
        return it.get("status") != "ok" or not it["zh"].strip()

    def raw(self, b):
        text = b["text"] if self.gap(b) else self.items[b["id"]]["zh"]
        return re.sub(r"[\s.。:：]*[—–―]+\s*$", "", text) or text if b["kind"] == "heading" else text  # 行内小标题尾上的破折号是接排用的，独立成行后不要

    def mark(self, b, m):
        note = self.paired.get((b["id"], m))
        if b["kind"] == "footnote" or (m.isalpha() and not note):
            return esc(f"[{m}]")
        if note not in self.ids:
            return f'{GLUE}<sup class="mark lost" title="{"这条注不在试读范围内" if note or b["end_page"] > self.edge else "没有找到这条注"}">[{esc(m)}]</sup>'
        self.marks += 1
        self.refs[note].append(f"ref{self.marks}")
        return f'{GLUE}<sup class="mark" id="ref{self.marks}"><a href="#{esc(note)}" aria-label="看原注 {esc(m)}">[{esc(m)}]</a></sup>'

    def html(self, b):
        text = self.raw(b)
        marks = {m.span(): m[1] for m in MARK.finditer(text)}
        pins = []
        for k, note in self.ai.get(b["id"], ()):
            a = text.find(note["anchor_zh"]) if note["anchor_zh"] else -1
            z = a + len(note["anchor_zh"]) if a >= 0 else len(text)
            a = z if a < 0 else a
            for s, e in marks:  # 触发词句若切进注号里，扩到注号外沿
                a, z = s if s < a < e else a, e if s < z < e else z
            pins.append((a, z, k))
        cuts = sorted({0, len(text), *(x for s in marks for x in s), *(x for a, z, _ in pins for x in (a, z))})
        corner = lambda at: "".join(f'{GLUE}<sup class="aimark" id="ain{k}"><a href="#ai{k}" aria-label="看 AI 注 {k}">[注{k}]</a></sup>' for _, z, k in pins if z == at)
        out = [corner(0)] if cuts == [0] else []
        for s, e in zip(cuts, cuts[1:]):
            piece = self.mark(b, marks[s, e]) if (s, e) in marks else prose(text[s:e])
            out.append((f'<span class="pin">{piece}</span>' if any(a <= s and e <= z for a, z, _ in pins) else piece) + corner(e))
        return (LEDE if self.gap(b) else "") + "".join(out)

class Proofs:
    """原页裁片。同一张图全书只嵌一次，再用到时指回第一次出现的地方；总量封顶。"""
    def __init__(self, desk, index, source):
        self.desk, self.epub, self.seen, self.size = desk, index["mode"] != "pdf_pages", {}, 0
        self.pages = {} if self.epub else {p["page"]: p for p in index["pages"]}
        self.doc = pymupdf.open(source) if not self.epub and Path(source).is_file() else None
        self.layer = {}

    def band(self, b, n):
        """这一块在第 n 页上的上下边，占页高的比例。逐词比对文字层，容得下识别错字。对不上几个词就不裁，免得裁错地方。"""
        if n not in self.layer:
            page = self.doc[n - 1]
            self.layer[n] = [(t.lower(), pymupdf.Rect(w[:4]) * page.rotation_matrix, page.rect.height) for w in page.get_text("words") for t in words(w[4])]
        mine, theirs = [w.lower() for w in words(b["text"])], self.layer[n]
        runs = [r for r in SequenceMatcher(None, mine, [t for t, _, _ in theirs], autojunk=False).get_matching_blocks() if r.size >= max(2, min(4, len(mine)))]
        if not runs:
            return None
        core = runs.index(max(runs, key=lambda r: r.size))
        stray = lambda far, gap: gap > 30 and far.size < 6  # 隔得远又只有几个词，多半是脚注里碰巧相同的字眼
        lo = hi = core
        while lo and not stray(runs[lo - 1], runs[lo].b - runs[lo - 1].b - runs[lo - 1].size):
            lo -= 1
        while hi + 1 < len(runs) and not stray(runs[hi + 1], runs[hi + 1].b - runs[hi].b - runs[hi].size):
            hi += 1
        if b["start_page"] == b["end_page"] and sum(r.size for r in runs[lo:hi + 1]) < len(mine) * 0.4:
            return None
        hit = theirs[runs[lo].b:runs[hi].b + runs[hi].size]
        pad = max(r.height for _, r, _ in hit)
        return max(0, min(r.y0 for _, r, _ in hit) - pad) / hit[0][2], min(1, (max(r.y1 for _, r, _ in hit) + pad) / hit[0][2])

    def shot(self, n, b=None):
        band = self.band(b, n) if b and self.doc and self.pages[n]["raw_word_count"] else None
        key = (n, b["id"] if band else "")
        if key in self.seen:
            return f'<p class="again"><a href="#{self.seen[key]}" data-shot="{self.seen[key]}">第 {n} 页的图前面已经放过，点这里看</a></p>'
        file = self.desk.path(self.pages[n]["img"])
        if not file.is_file():
            raise SafeStop("incomplete", f"第 {n} 页证据图缺失，请从原件重排")
        with Image.open(file) as im:
            part = im.crop((0, int(band[0] * im.height), im.width, int(band[1] * im.height))) if band else im
            for side, quality in ((1000, 45), (800, 35), (600, 30)):
                raw = shrink(part, side, quality, gray=True)
                if self.size + len(data_uri(raw)) <= PROOFS_MAX:
                    break
            else:
                return f'<p class="again">原页图已达全书容量上限，请翻看原书文件第 {n} 页。</p>'
        uri, self.seen[key] = data_uri(raw), f"shot{len(self.seen) + 1}"
        self.size += len(uri)
        return f'<figure class="shot" id="{self.seen[key]}"><img src="{uri}" alt="原书文件第 {n} 页{"的这一段" if band else ""}"><figcaption>原书文件第 {n} 页{"，本段所在的部分" if band else "，整页"}</figcaption></figure>'

    def drawer(self, b, page):
        """b 为空时是整页的提醒，没有单独的一段可引。"""
        body = f'<p class="orig">{esc(b["text"])}</p>' if b and b["text"].strip() else ""
        if self.epub:
            body += f'<p class="again">原书位置：第 {page} 个章节文件{"，" + esc(b["src_ref"]) if b and b["src_ref"] else ""}</p>'
        else:
            body += "".join(self.shot(n, b if b and b["kind"] != "figure" else None) for n in (range(b["start_page"], b["end_page"] + 1) if b else [page]) if n in self.pages)
        return f'<details><summary>{"看原文" if self.epub else "看原文与原页" if b else "看原页"}</summary>{body}</details>'

def figures(desk, shown):
    """{块 id: data URI}，缺图的不在其中。"""
    files = {b["id"]: desk.path(b["fig_webp"]) for b in shown if b["kind"] == "figure" and b["fig_webp"] and desk.path(b["fig_webp"]).is_file()}
    total = sum(f.stat().st_size for f in files.values()) * 4 // 3
    for side, quality in FIGURE_SIZES if total > FIGURES_MAX else FIGURE_SIZES[:1]:
        out = {}
        for i, f in files.items():
            raw = f.read_bytes()
            if side:
                with Image.open(io.BytesIO(raw)) as im:
                    raw = min(raw, shrink(im, side, quality), key=len)
            out[i] = data_uri(raw)
        if sum(map(len, out.values())) <= FIGURES_MAX:
            break
    return out

def ranks(shown):
    """标题层级折算成 1 至 4：最高一级总是 1；尾上带破折号的是行内小标题，总是 4。"""
    run_in = {b["id"] for b in shown if b["kind"] == "heading" and re.search(r"[—–―]\s*$", b["text"])}
    heads = {b["id"]: max(1, b["level"]) for b in shown if b["kind"] == "heading"}
    top = min((v for i, v in heads.items() if i not in run_in), default=1)
    return {i: 4 if i in run_in else min(3, v - top + 1) for i, v in heads.items()}

def units(blocks):
    """把插图和它的图说并成一件，其余一块一件。图说排在图前面的也认，只要那幅图后面没有自己的图说。"""
    out = []
    for n, b in enumerate(blocks):
        last, after = [x["kind"] for x in out[-1]] if out else [], blocks[n + 1]["kind"] if n + 1 < len(blocks) else ""
        joins = (b["kind"] == "caption" and last[:1] == ["figure"]) or (b["kind"] == "figure" and last == ["caption"] and after != "caption")
        out[-1].append(b) if joins else out.append([b])
    return out

def main_html(unit, text, pics, rank):
    b = unit[0]
    inner, i = {x["id"]: text.html(x) for x in unit if x["kind"] != "figure"}, esc(b["id"])
    if b["kind"] in ("figure", "caption"):
        parts = [(f'<img id="{esc(x["id"])}" src="{pics[x["id"]]}" alt="插图">' if x["id"] in pics else f'<p class="flag" id="{esc(x["id"])}">这里的插图没有取到，请翻看原书</p>')
                 if x["kind"] == "figure" else f'<figcaption id="{esc(x["id"])}">{inner[x["id"]]}</figcaption>' for x in unit]
        return f'<figure class="plate">{"".join(parts)}</figure>'
    if b["kind"] == "heading":
        r = rank[b["id"]]
        return f'<h{r + 1} class="h{r}" id="{i}">{inner[b["id"]]}</h{r + 1}>'
    return f'<p class="{b["kind"]}{" gap" if text.gap(b) else ""}" id="{i}">{inner[b["id"]]}</p>'

def note_card(b, text):
    refs = text.refs[b["id"]]
    back = "".join(f'<a href="#{r}" aria-label="回到正文第 {n} 处">↩{n if len(refs) > 1 else ""}</a>' for n, r in enumerate(refs, 1))
    return f'<div class="card note" id="{esc(b["id"])}"><p class="tag">原注 [{esc(b["note_id"])}]<span class="back">{back or "正文里没有找到注号"}</span></p><div class="says">{text.html(b)}</div></div>'

def ai_cards(b, text):
    return "".join(f'<div class="card ai" id="ai{k}"><p class="tag">AI 注 {k}<span class="back"><a href="#ain{k}" aria-label="回到正文">↩</a></span></p><div class="says">{esc(n["text"])}</div></div>' for k, n in text.ai.get(b["id"], ()))

def body_html(shown, text, pics, rank):
    """排成一行一行：带注的段落起一行，注卡排在右栏；其后没有注的段落并入同一行，让长注有地方往下伸；标题总是另起，免得和它的正文被注撑开。"""
    notes = {b["id"]: b for b in shown if b["kind"] == "footnote"}
    pieces = [(u, main_html(u, text, pics, rank)) for u in units([b for b in shown if b["kind"] not in ("footnote", "pub_meta")])]  # 先走完正文，注卡才知道有几处要跳回
    cited, used, order = {text.paired.get((b["id"], m)) for b in shown for m in note_marks(b["text"])}, set(), {b["id"]: n for n, b in enumerate(shown)}
    loose = [n for i, n in notes.items() if i not in cited]
    rows = []
    for at, (unit, main) in enumerate(pieces):
        cards, here = "", set()
        for b in unit:
            for m in dict.fromkeys(note_marks(b["text"])):
                i = text.paired.get((b["id"], m))
                if i not in notes or i in here:
                    continue
                here.add(i)
                cards += f'<p class="card note seen"><a href="#{esc(i)}">原注 [{esc(m)}] 见前文</a></p>' if i in used else note_card(notes[i], text) + ai_cards(notes[i], text)
                used.add(i)
            cards += ai_cards(b, text)
        until = order[pieces[at + 1][0][0]["id"]] if at + 1 < len(pieces) else len(order)
        while loose and order[loose[0]["id"]] < until:
            cards += note_card(loose[0], text) + ai_cards(loose.pop(0), text)
        if cards or not rows or unit[0]["kind"] == "heading":
            rows.append([main, cards, ""])
        else:
            rows[-1][2] += main
    if loose:
        rows.append(["", "".join(note_card(b, text) + ai_cards(b, text) for b in loose), ""])
    return "\n".join(f'<section class="row"><div class="main">{m}</div>{f"""<aside class="side">{c}</aside>""" if c else ""}{f"""<div class="rest">{r}</div>""" if r else ""}</section>' for m, c, r in rows)

def nav_html(shown, text, rank):
    """横条只放前几级标题，免得小标题淹没章名；目录里各级都全。"""
    heads = [(b, esc(" ".join(MARK.sub("", text.raw(b)).split()))) for b in shown if b["kind"] == "heading"]
    levels = sorted(rank.values())
    cut = next((r for r in (1, 2, 3) if sum(v <= r for v in levels) >= 2), 4)
    link = lambda b, name, cls="": f'<a href="#{esc(b["id"])}"{cls}>{name}</a>'
    toc = "".join(f'<li class="l{rank[b["id"]]}">{link(b, name)}</li>' for b, name in heads)
    return toc, "".join(link(b, name, f' title="{name}"') for b, name in heads if rank[b["id"]] <= cut)

def ledger_html(rows):
    """按工序和实际模型汇总。没通过的、重派的都算在内；请求断在半路的没有用量记录，单独说明。"""
    if not rows:
        return "<p>本卷暂无模型用量记录。</p>"
    groups = defaultdict(list)
    for r in rows:
        step = r.get("step", "")
        groups[STEPS.get(step) or STEPS.get(step[:2]) or step, r.get("actual_model") or "模型未详"].append(r)
    total = lambda rs, key: sum(r.get(key) or 0 for r in rs)
    batches = lambda rs: len({(r.get("step"), re.sub(r"-重读$", "", str(r.get("batch_id", "")))) for r in rs})
    line = lambda name, model, rs: (f'<tr><th scope="row">{esc(name)}</th><td>{esc(model)}</td><td>{batches(rs)}</td><td>{len(rs)}</td><td>{sum(not r.get("ok") for r in rs)}</td>'
                                    f'<td>{total(rs, "input_tokens"):,}</td><td>{total(rs, "output_tokens"):,}</td></tr>')
    out = ('<div class="wide"><table><thead><tr><th>工序</th><th>实际模型</th><th>批次</th><th>请求</th><th>未通过</th><th>输入 Token</th><th>输出 Token</th></tr></thead><tbody>'
           + "".join(line(*k, groups[k]) for k in groups) + f'</tbody><tfoot>{line("合计", "", rows)}</tfoot></table></div>'
           + f'<p>累计 {total(rows, "input_tokens") + total(rows, "output_tokens"):,} Token。含未通过及重派请求。')
    blind = sum(not r.get("input_tokens") and not r.get("output_tokens") for r in rows)
    out += f"另有 {blind} 次请求没有拿到用量，不在合计里。" if blind else ""
    paid, free = (total([r for r in rows if bool(r.get("paid")) == p], "est_cost_usd") for p in (True, False))
    out += f"</p><p>订阅用量按标价折算约合 {free:.2f} 美元。计入订阅额度，未另行付费。</p>" if free else "</p>"
    return out + (f"<p>按量计费估算为 {paid:.2f} 美元，以服务商账单为准。</p>" if paid else "")

def issues_html(shown, text, alerts, doubts, pics, proofs, trial):
    """三张清单：没译成的、底本提醒、译校存疑。每条能跳回正文，能点开看原文与原页。"""
    here, seen = {b["id"]: b for b in shown}, [b for b in shown if b["kind"] != "pub_meta"]
    unit = "个章节文件" if proofs.epub else "页"
    last = max((b["end_page"] for b in shown), default=0)

    def entry(what, b, page):
        spot = b if b in seen else next((x for x in seen if x["start_page"] <= page <= x["end_page"]), None) or next((x for x in reversed(seen) if x["start_page"] <= page), None)
        span = spans(range(page, b["end_page"] + 1)) if b and b["start_page"] == page else str(page)
        label = f"第 {span} {unit}"
        where = f'<a class="jump" href="#{esc(spot["id"])}">{label}</a>' if spot else label
        return f"<li><p>{where}{what}</p>{proofs.drawer(b, page)}</li>"

    clip = lambda s: esc(s if len(s) <= 40 else s[:40] + "……")
    gaps = [entry(f"没有译成：<q>{clip(b['text'])}</q>", b, b["start_page"]) for b in shown if needs_zh(b) and text.gap(b)]
    known = {a["id"] for a in alerts}
    warn = [entry("插图没有取到", b, b["start_page"]) for b in shown if b["kind"] == "figure" and b["id"] not in pics and b["id"] not in known]
    warn += [entry(esc(a["msg"]), here.get(a["id"]), a["page"]) for a in alerts if a["id"] in here or not trial or (not a["id"] and a["page"] <= last)]
    visible_ids = {b["id"] for b in seen}
    doubts = [d for d in doubts if d["id"] in visible_ids]
    told = {d["id"] for d in doubts if d["kind"] == "illegible"}
    doubts += [{"id": b["id"], "kind": "illegible", "quote_zh": "", "reason": "原书这里看不清：" + "；".join(b["illegible"])} for b in seen if b["illegible"] and b["id"] not in told]
    quote = lambda d: f"<q>{esc(d['quote_zh'])}</q>" if d["quote_zh"] else ""
    hazy = [entry(f"<b>{DOUBTS.get(d['kind'], '存疑')}</b>{quote(d)}{esc(d['reason'])}", here[d["id"]], here[d["id"]]["start_page"]) for d in doubts]
    groups = [("没有译成的段落", gaps), ("底本核对时的提醒", warn), ("译文存疑与字迹模糊处", hazy)]
    summary = f"<p>核查摘要 · 缺译 {len(gaps)} · 底本提醒 {len(warn)} · 译文存疑 {len(hazy)}</p>"
    return summary + "".join(f'<h3>{name}（{len(rows)}）</h3><ol class="issues">{"".join(rows)}</ol>'
                             for name, rows in groups if rows)

def run(desk, source, out, trial=False):
    index, book = read_json(desk.path("01_pages", "index.json")), read_json(desk.path("02_source", "02_blocks.json"))
    load = lambda *names, empty: next((read_json(desk.path(n)) for n in names if desk.path(n).is_file()), empty)
    names = load("03_glossary.json", "03_glossary.trial.json", empty={})
    manifest, extra = load("00_manifest.json", empty={}), load("05_notes/05_approved.json", empty=NOTES_OFF)
    extra = extra if extra["enabled"] and not trial else NOTES_OFF
    blocks = book["blocks"]
    items, doubts = load_trans(desk, blocks)
    page_range = book.get("pages_done", []) if trial and index["mode"] == "pdf_pages" else []
    shown = blocks if page_range else in_scope(desk, index, blocks, items, trial)
    edge = max(page_range or [b["end_page"] for b in shown], default=0)
    text, rank, pics = Text(shown, items, pair_notes(blocks)[0], extra["ai_notes"], edge), ranks(shown), figures(desk, shown)
    proofs = Proofs(desk, index, source)
    blank = book.get("blank_pages", [])
    try:
        body = body_html(shown, text, pics, rank)
        toc, strip = nav_html(shown, text, rank)
        issues = issues_html(shown, text, book["source_alerts"], doubts, pics, proofs, trial)
        blank_proofs = "".join(proofs.drawer(None, p) for p in blank)
    finally:
        if proofs.doc:
            proofs.doc.close()

    unit = "个章节文件" if proofs.epub else "页"
    total = index.get("total", len(index["pages"]))
    source_name = manifest.get("source_name") or Path(source).name
    title, author = esc(" ".join((names.get("book_title_zh") or Path(source_name).stem).split())), esc(names.get("author_zh") or "")
    more = trial and (len(shown) < len(blocks) or (len(page_range) if page_range else edge) < total)
    reach = f"已办理第 {spans(page_range) if page_range else edge} {unit}（全书共 {total} {unit}）"
    meta = [p for b in shown if b["kind"] == "pub_meta" for p in range(b["start_page"], b["end_page"] + 1)
            if not page_range or p in page_range]
    need = [b for b in shown if needs_zh(b)]
    missed = sum(map(text.gap, need))
    no_body = trial and not any(b["kind"] == "body" and not text.gap(b) for b in shown)
    trial_hint = "本次未译到实质正文。" if no_body else ""
    facts = {"原书文件": esc(source_name), "全书": f"{total} {unit}", "办理范围": f"试读，{reach}" if trial else f"全书，第 1–{total} {unit}" if total > 1 else "全书",
             "内容": f"译成 {len(need) - missed} 段（含标题、原注和图说）；插图 {sum(b['kind'] == 'figure' for b in shown)} 幅，原注 {sum(b['kind'] == 'footnote' for b in shown)} 条",
             "出版资料（未译）": f"第 {spans(meta)} {unit}（版权页、广告、原书目录、索引等）" if meta else "无"}
    if blank:
        if len(blank) > 1:
            blank_proofs = f"<details><summary>空白页原图（{len(blank)}）</summary>{blank_proofs}</details>"
        facts["跳过的空白页"] = f"第 {spans(blank)} 页。盲看未见图文，文字层亦空，略去。{blank_proofs}"
    done = set(book.get("pages_done", ())) or {p for b in shown for p in range(b["start_page"], b["end_page"] + 1)}
    thin = {p["page"] for p in index["pages"] if p.get("raw_word_count", 0) < 30 and p["page"] in done} - set(blank) if not proofs.epub else set()
    if thin:
        facts["核漏较弱的页"] = (f"第 {spans(thin)} 页的文字层很少或为空，主要靠核对每处内容的起头、脚注和插图查漏。"
                               "一段的起头对上后，段内后半漏句仍可能查不出来。")
    guide = extra["guide"]
    if extra["enabled"] and not guide:
        facts["AI 导读"] = "本卷未刊导读。"
    has_notes = bool(text.ai or any(b["kind"] == "footnote" for b in shown))
    classes = " ".join(c for c, on in (("has-ai", text.ai), ("has-notes", has_notes), ("single-column", not has_notes)) if on)
    side_btn = '<button type="button" id="toggle-side" aria-pressed="true">收起注释栏</button>'
    ai_btn = '<button type="button" id="toggle" aria-pressed="true">隐去 AI 注</button>'
    hint = '<span class="hint">本书由 AI 翻译，重要引用请核对原书</span>'
    side = f'<span class="actions">{side_btn}{ai_btn}</span>' if text.ai else (f'{hint}<span class="actions">{side_btn}</span>' if has_notes else hint)
    fill = {
        "title": title + ("（试读版）" if trial else ""), "name": title, "author": author, "classes": classes,
        "side": side,
        "toc": toc, "strip": strip, "body": body, "ledger": ledger_html(desk.rows), "issues": issues,
        "trial": f'<p class="trial"><b>这是试读版。</b>{reach}{"，全书尚未办完" if more else ""}。{trial_hint}</p>' if trial else "",
        "end": f'<p class="trial end">试读到这里为止。{reach}。</p>' if trial else "",
        "guide": f'<details class="guide"><summary>AI 导读<span>可能含剧透，按需展开</span></summary>{"".join(f"<p>{esc(p)}</p>" for p in guide["paragraphs"])}</details>' if guide else "",
        "facts": "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in facts.items()),
    }
    # 一趟换完，书稿里就算写着占位符也不会被二次替换
    page = re.sub(r"\{\{(\w+)\}\}", lambda m: fill[m[1]], (ROOT / "assets" / "template.html").read_text(encoding="utf-8"))
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f"{out.name}.{os.getpid()}.tmp")
    tmp.write_text(page, encoding="utf-8", newline="\n")
    if not page.rstrip().lower().endswith("</html>") or tmp.read_bytes() != page.encode():
        raise SafeStop("bad_source", "成品校验失败，保留原成品")
    os.replace(tmp, out)
    return out
