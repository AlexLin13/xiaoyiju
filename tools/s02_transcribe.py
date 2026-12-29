"""02 滑窗底本（仅 PDF）：1-2-1 骑缝抄录、盲看核漏、合卷、裁插图。"""
import re, unicodedata, uuid
from collections import Counter
from difflib import SequenceMatcher
from itertools import islice

from PIL import Image

from contracts import AUDIT, LOOK_PAGE, MARK, WIN, BadDelivery, digest, pair_notes, read_json, schema_errors, words, write_json

LOOK_BATCH = 8
LOOK_BYTES = 7_300_000
BOUNDARY = """- 统一忽略页眉、页码、书帖记号、明显读者手写铅笔批注、模糊钢印及每页重复的平台下载声明或水印行（如 JSTOR/HathiTrust 页脚下载行）；整页独立声明仍是内容，抄录归 pub_meta。
- 插图只指书中供读者观看的插画、地图、图表、照片或示意图，同一图说下的一组小图算一幅；出版社或平台徽标、图书馆印章、条码、藏书票、广告页图、尾花、装饰线及花饰首字母不算插图，除非书里将其印成所讨论的图例。"""

COPY = """你在为一本外文旧书建立可供翻译的底本。每张附图前都标了页号 pN，这是文件里的第几页，与书上印的页码无关；start_page 和 end_page 一律填这个页号的数字。

本次主责 {main}。{refs}

归属：一块内容在哪一页起头，就归哪一页。凡在主责页起头的正文段、标题、脚注、插图、图说，全部抄录，一块不漏；不在主责页起头的不抄。{tail}
{claimed}
抄录要求：
- 照原文逐字抄，不改拼写，不译，不概括，不补写。
{boundary}
- 同一段被换行、换页或插图隔开的，拼成一段连续文字，中间不留断行。行末为排版而断的单词接回原样；本来就带连字符的复合词保留连字符。旧式引文每行行首重复的引号只留首尾一对。
- 按阅读顺序排列各块，local_id 从 1 递增。插图紧跟它打断的那一段，图说紧跟插图；一幅图的全部说明文字合成一个 caption。脚注排在它所在页的正文之后。
- kind：heading 标题；body 正文段；footnote 脚注；figure 插图；caption 图说；front_matter 书名、献词、题词、序言署名这类卷首文字；pub_meta 版权页、广告、原书目录、索引，以及图书馆条码、索书号、编目标签贴纸、借书卡。
- 段首用斜体或小型大写排出、后接正文的行内小标题，单独成一个 heading，其后的文字另起一个 body。
- level：标题层级，1 为最高，行内小标题取比所在章节更低的层级；其他块填 0。
- 原注记号在正文里写成方括号加核心数字或符号，括号内不留印刷右括号与空格，紧贴原位；脚注块的 note_id 填同一个记号，不带括号，text 里不再重复记号。图中标号、数学或字母上标不是注号，照原样写成普通字符。非脚注块 note_id 填空串。
- bbox 只有 figure 填，为 [左, 上, 右, 下]，相对整张页图的千分比整数，框住图画和图内标号，不含图说与正文；其他块填 [0,0,0,0]。figure 的 text 填空串。
- 看不清的字按最可能的读法抄，并把该处原文片段列入 illegible；没有就填空数组。
- carry_over 只在本块是续抄上一窗未完内容时为 true。still_open 只在本块到所给最后一页的页尾仍未结束时为 true。"""

LOOK = """请独立查看附图，按附图顺序逐页交件。附图前标的 pN 是文件页号，page 填这个数字。
- has_content：有可见字或图画就填 true，包括标签、条码、印章、声明、极少的字或小图。只有纸纹、扫描污点的真空白页填 false。
- anchors：依从上到下的阅读顺序，先交页顶内容第一行的前 4–6 词，即使是接续上页的半段；再交本页每个新起独立区域的前 4–6 词，如段落、标题、表题、表头、图说、引文、诗节、脚注、卷首、声明与贴纸。不足 4 词照实交全，页顶区域只交一次。空页或无可抄文字的图页交 []。只交头词，不交段尾。
- footnote_ids：在本页起头的脚注记号，照印刷原样，不带括号。从上一页延续来的脚注没有记号，不算。
- figure_count：本页插图数。
""" + BOUNDARY

def norm(text):
    return [w.lower() for w in words(text)]

def mark(text):
    """注号的各种印法归成一种，¹ 作 1，∗ 作 *，去掉括号和句点。"""
    return unicodedata.normalize("NFKC", text).replace("∗", "*").strip("[]() .").replace(" ", "")

def total(win):
    return sum(len(words(b["text"])) for b in win["blocks"])

def window_name(kind, main):
    return f"{kind}_{main[0]:04d}_{main[-1]:04d}.json"

def claimed_before(prev, first):
    """上一窗已经收走、落在本窗首页上的内容：[(kind, note_id, 末尾十二词, still_open)]"""
    return [(b["kind"], b["note_id"], " ".join(b["text"].split()[-12:]), b["still_open"])
            for b in (prev or {"blocks": []})["blocks"] if (b["end_page"] >= first or b["still_open"]) and b["kind"] != "figure"]

def copy_prompt(main, last, claimed, visible=None, window=None):
    first, final = (window or main)[0], (window or main)[-1]
    p = first
    refs = f"p{p - 1} 只供看清上文。" if p > 1 and (visible is None or p - 1 in visible) else ""
    after = final + 1
    has_tail = after <= last and (visible is None or after in visible)
    refs += f"p{after} 只供把跨页的内容接完。" if has_tail else ""
    tail = f"在主责页起头、延伸到 p{after} 的内容，看着 p{after} 当场接完，不留半截。" if has_tail else ""
    if p == 1 or visible is not None and p - 1 not in visible:
        tail += f"p{main[0]} 开头若是从半句起的正文，也照抄成一块。"
    note = ""
    if claimed:
        rows = []
        for kind, nid, end, still in claimed:
            what = f"脚注 {nid}" if kind == "footnote" else "正文" if kind == "body" else kind
            rows.append(f"- 上一窗的{what}，已抄到「{end}」" + ("，还没有完（上窗标记）。若页图证实已完整收尾，不强行续抄或重抄；否则请从这几个词之后接着抄到结束，标 carry_over。" if still else "为止，这几个词及之前的都不要再抄。"))
        note = f"\np{p} 上有一部分已由上一窗抄走：\n" + "\n".join(rows) + "\n"
    elif p > 1 and (visible is None or p - 1 in visible):
        note = f"\n若 p{p} 开头是上一页某段的延续，那属于上一页起头的内容，已由上一窗负责，不抄。\n"
    return COPY.format(main="、".join(f"p{x}" for x in main), refs=refs, tail=tail, claimed=note, boundary=BOUNDARY)

def check_window(data, main, last, claimed):
    bad, blocks = [], data["blocks"]
    opened = {(k, n) for k, n, _, still in claimed if still}
    for b in blocks:
        at = f"第 {b['local_id']} 块"
        if b["start_page"] not in main:
            bad.append(f"{at} 起头页 {b['start_page']} 不在主责页内")
        elif not b["start_page"] <= b["end_page"] <= min(main[-1] + 1, last):
            bad.append(f"{at} 的 end_page 越界")
        if b["kind"] == "figure":
            x = b["bbox"]
            if len(x) != 4 or not (0 <= x[0] < x[2] <= 1000 and 0 <= x[1] < x[3] <= 1000):
                bad.append(f"{at} 的插图 bbox 不合法")
        elif not b["text"].strip():
            bad.append(f"{at} 没有文字")
        if b["kind"] == "footnote" and not b["note_id"].strip():
            bad.append(f"{at} 是脚注却没有 note_id")
        if b["carry_over"] and not any(b["kind"] == k for k, _ in opened):
            bad.append(f"{at} 标了 carry_over，但上一窗没有未完的同类内容")
        got = " ".join(norm(b["text"]))
        for _, _, end, _ in claimed:
            tail = norm(end)
            if len(tail) >= 6 and any(" ".join(tail[i:i + 6]) in got for i in range(len(tail) - 5)):
                bad.append(f"{at} 重抄了上一窗已收的文字")
    return bad

def missing(win, prev, raw, main):
    """原文字层在主责页上的词，有多少在这一窗和上一窗的抄录里找不到。返回 (净缺词数, 总词数)。
    文字层认错的字会同时表现为缺一个、多一个，两相抵消；页眉页码每页只有几个词，不会逐窗累积。"""
    bag = lambda pages: Counter(w for p in pages for w in norm(re.sub(r"[-\u00ad]\s*\n\s*", "", raw.get(p, ""))))
    mine = Counter(w for b in win["blocks"] for w in norm(b["text"]))
    def noisy(text):
        parts = text.split()
        chars = "".join(parts)
        return (len(parts) >= 60 and sum(len(w) <= 2 for w in parts) > .72 * len(parts)
                or len(chars) >= 120 and sum(not c.isalnum() for c in chars) > .42 * len(chars))

    clean = [p for p in main if not noisy(raw.get(p, ""))]
    page = bag(clean)
    gone = page - (mine + Counter(w for b in (prev or {"blocks": []})["blocks"] for w in norm(b["text"])))
    odd = mine - bag([*main, main[-1] + 1]) if clean == main else Counter()
    return sum(gone.values()) - sum(odd.values()), sum(page.values())

def anchor_words(text):
    text = re.sub(r"[⁰¹²³⁴-⁹∗]+", "", text)
    text = MARK.sub("", unicodedata.normalize("NFKC", text))
    return ["".join(c for c in word if c.isalnum()) for word in norm(text)]

def has_anchor(anchor, tokens):
    head = anchor_words(anchor)
    if not head:
        return True  # 纯标点没有可比对的词
    needle = "".join(head)
    for size in range(max(1, len(head) - 1), len(head) + 2):
        for i in range(len(tokens) - size + 1):
            got = "".join(tokens[i:i + size])
            if got == needle:
                return True
            if len(needle) > 6 and 2 * min(len(got), len(needle)) >= 0.8 * (len(got) + len(needle)):
                if SequenceMatcher(None, needle, got, autojunk=False).ratio() >= 0.80:
                    return True
    return False

def collide(win, audit, raw, claimed, prev=None):
    """核对覆盖主责页的底本，返回 [(页, 卷末说明, 内部重读线索)]。"""
    out, carried = [], {(b["kind"], mark(b["note_id"])) for b in win["blocks"] if b["carry_over"]}
    out += [(audit[0]["page"], f"上一窗未完的 {k} {n} 没有接着抄", "") for k, n, _, still in claimed if still and (k, mark(n)) not in carried]
    blocks = [*(prev["blocks"] if prev else []), *win["blocks"]]
    for a in audit:
        page, mine = a["page"], [b for b in win["blocks"] if b["start_page"] == a["page"] and not b["carry_over"]]
        tokens = [w for b in blocks if b["start_page"] <= page <= b["end_page"] for w in anchor_words(b["text"])]
        for i, anchor in enumerate(a["anchors"], 1):
            if not has_anchor(anchor, tokens):
                out.append((page, f"盲看第 {i} 处内容的起头在底本中未找到，可能漏抄", anchor))
        notes = {mark(b["note_id"]) for b in mine if b["kind"] == "footnote"}
        seen = {mark(n) for n in a["footnote_ids"]}
        if seen - notes:
            out.append((page, f"盲看见到的脚注记号 {sorted(seen - notes)} 未在底本本页找到", ""))
        figs = sum(b["kind"] == "figure" for b in mine)
        if figs < a["figure_count"]:
            out.append((page, f"插图可能漏抄，底本 {figs} 幅，盲看 {a['figure_count']} 幅", ""))
    lost, whole = missing(win, prev, raw, [a["page"] for a in audit])
    if lost > max(30, whole * 0.1):
        out.append((audit[0]["page"], f"原文字层共 {whole} 词，约有 {lost} 词在抄录里找不到", ""))
    return out

def look_path(desk, page):
    return desk.path("02_source", "02_look", f"p{page:04d}.json")

def look_problems(row):
    if row["figure_count"] < 0 or (not row["has_content"] and any(row[k] for k in ("anchors", "footnote_ids", "figure_count"))):
        return [f"第 {row['page']} 页的内容、脚注或插图交件矛盾"]
    return []

def cached_look(desk, n):
    file = look_path(desk, n)
    old = read_json(file) if file.exists() else {}
    if not schema_errors(old, LOOK_PAGE) and old["page"] == n and not look_problems(old):
        return old
    return None

def look_batch(desk, pages, numbers):
    """只派发尚未落盘的页，兼容旧版已切出的较大页图。"""
    def receive(shots):
        expected = [int(label[1:]) for label, _ in shots]

        def check(data):
            if [row["page"] for row in data["pages"]] != expected:
                return [f"应当按顺序交 {expected} 各页"]
            return [problem for row in data["pages"] for problem in look_problems(row)]

        data = desk.ask("02_look", f"p{expected[0]}-{expected[-1]}", "audit", LOOK, AUDIT, check, shots)
        for row in data["pages"]:
            saved[row["page"]] = write_json(look_path(desk, row["page"]), row)

    saved, shots, size = {}, [], 0
    for n in numbers:
        old = cached_look(desk, n)
        if old is not None:
            saved[n] = old
            continue
        image = desk.path(pages[n]["img"])
        length = image.stat().st_size
        if length > LOOK_BYTES:
            raise BadDelivery("盲看", ["单页压缩后仍超过 7.3 MB，停止办理"])
        if shots and (size + length > LOOK_BYTES or len(shots) >= LOOK_BATCH):
            receive(shots)
            shots, size = [], 0
        shots.append((f"p{n}", image))
        size += length
    if shots:
        receive(shots)
    return saved

def one_window(desk, pages, last, main, prev, visible, looked):
    raw = {n: pages[n].get("raw_text", "") for n in range(main[0], min(main[-1] + 1, last) + 1) if n in pages}
    win_file = desk.path("02_source", window_name("win", main))
    claimed = claimed_before(prev, main[0])
    saved = read_json(win_file) if win_file.exists() else {}
    active = [n for n in main if n in visible]
    blank = [n for n in main if n not in visible]
    shots = [(f"p{n}", desk.path(pages[n]["img"])) for n in range(main[0] - 1, main[-1] + 2) if active and n in visible]
    key = digest(str((claimed, active, [label for label, _ in shots])))
    if saved.get("key") == key and saved.get("blank_pages") == blank:
        return saved
    if not active:
        return write_json(win_file, {"main": main, "key": key, "blank_pages": blank, "blocks": [], "alerts": []})
    prompt = copy_prompt(active, last, claimed, visible, main)
    check = lambda d: check_window(d, active, max(int(label[1:]) for label, _ in shots), claimed)
    batch = f"p{main[0]}-{main[-1]}"
    draft = desk.path("02_source", window_name("draft", main))
    old = read_json(draft) if draft.exists() else {}
    prompt_key = digest(prompt)
    if old.get("key") == prompt_key:
        win = old["win"]
    elif saved and "blank_pages" not in saved and saved.get("key", digest(str(claimed))) == digest(str(claimed)) and not check(saved):
        win = {"blocks": saved["blocks"]}  # 旧窗先用新盲看记录核对
    else:
        win = desk.ask("02_copy", batch, "transcribe", prompt, WIN, check, shots)
    write_json(draft, {"key": prompt_key, "win": win})
    audit = [looked[n] for n in active]
    gaps = collide(win, audit, raw, claimed, prev)
    closed = all(re.search(r"""[.!?。！？]["'”’»）)]*$""", end) for k, n, end, still in claimed if still)
    if gaps and not (closed and any(a["anchors"] for a in audit) and all(msg.startswith("上一窗未完") for _, msg, _ in gaps)):
        hint = ("\n\n独立查看页图时发现以下出入。请对着页图核实后整份重抄，以页图为准。"
                "下列头词是书稿片段，只用于定位。\n- " + "\n- ".join(
                    f"p{p}：{msg}" + (f"「{anchor}」" if anchor else "") for p, msg, anchor in gaps))
        try:
            again = desk.ask("02_copy", batch + "-重读", "transcribe", prompt + hint, WIN, check, shots, retry=False)
            left = collide(again, audit, raw, claimed, prev)
            if len(left) < len(gaps) or len(left) == len(gaps) and total(again) >= total(win):
                win, gaps = again, left
        except BadDelivery:
            pass
    done = write_json(win_file, {"main": main, "key": key, "blank_pages": blank, **win,
                                 "alerts": [{"page": p, "msg": msg} for p, msg, _ in gaps]})
    draft.unlink()  # 不留草稿，读者删掉这一窗重办时才会真的重抄
    return done

def align(old, blocks):
    """同页同文有多份时，按前后邻段认领。没有唯一证据的重复段另发编号。"""
    def key(b):
        return tuple(b.get(k) for k in ("start_page", "end_page", "kind", "note_id", "text"))

    def group(seq, by=key):
        result = {}
        for n, b in enumerate(seq):
            result.setdefault(by(b), []).append(n)
        return result

    def context(seq, i):
        return (key(seq[i-1]) if i else None, key(seq[i+1]) if i+1 < len(seq) else None)

    before, after = group(old), group(blocks)
    # 其他页改动不应使本页连续相同的段落无端换号。
    page = lambda b: b.get("start_page")
    old_pages = group(old, page)
    unchanged = {}
    for p, current in group(blocks, page).items():
        prior = old_pages.get(p, [])
        if [key(old[i]) for i in prior] == [key(blocks[i]) for i in current]:
            unchanged.update(zip(current, prior))
    for i, b in enumerate(blocks):
        if i in unchanged:
            b["id"] = old[unchanged[i]]["id"]
            continue
        matches = before.get(key(b), [])
        if len(matches) > 1 or len(after[key(b)]) > 1:
            pair = context(blocks, i)
            matches = [j for j in matches if context(old, j) == pair]
            if sum(context(blocks, j) == pair for j in after[key(b)]) != 1:
                matches = []
        b["id"] = old[matches[0]]["id"] if len(matches) == 1 else "b" + uuid.uuid4().hex[:16]

def merge(desk, index, wins):
    """合卷：接续段、定全书编号、裁插图、核对注号。"""
    imgs, blocks, alerts = {p["page"]: p["img"] for p in index["pages"]}, [], []
    for w in wins:
        alerts += [{"page": a["page"], "id": "", "msg": a["msg"]} for a in w["alerts"]]
        for b in w["blocks"]:
            if b["carry_over"]:
                head = next((x for x in reversed(blocks) if x["still_open"] and x["kind"] == b["kind"] and mark(x["note_id"]) == mark(b["note_id"])), None)
                if head:
                    a, c = head["text"].rstrip(), b["text"].lstrip()
                    head["text"] = a[:-1] + c if re.search(r"[a-z]-$", a) and c[:1].islower() else f"{a} {c}"
                    head.update(end_page=b["end_page"], still_open=b["still_open"], illegible=head["illegible"] + b["illegible"])
                    continue
            blocks.append({k: b[k] for k in ("kind", "level", "start_page", "end_page", "note_id", "bbox", "text", "illegible", "still_open")})
    for n, b in enumerate(blocks, 1):
        b["id"], b["src_ref"], b["fig_webp"] = f"b{n:04d}", "", ""
        b["text"] = MARK.sub(lambda m: f"[{mark(m[1])}]", b["text"])
        b["note_id"] = mark(b["note_id"])
        b["text"] = re.sub(r"\[([⁰¹²³⁴-⁹∗]{1,3})\]", lambda m: f"[{mark(m[1])}]", b["text"])
    target = desk.path("02_source", "02_blocks.json")
    if target.exists():
        align(read_json(target)["blocks"], blocks)
    for b in blocks:
        if b["kind"] == "figure":
            b["fig_webp"] = f"02_source/figures/{b['id']}.webp"
            crop(desk.path(imgs[b["start_page"]]), b["bbox"], desk.path(b["fig_webp"]))
    return write_json(desk.path("02_source", "02_blocks.json"), {
        "mode": "pdf_pages", "blocks": blocks, "pages_done": [n for w in wins for n in w["main"]],
        "blank_pages": [n for w in wins for n in w["blank_pages"]],
        "source_alerts": alerts + unpaired(blocks, wins[-1]["main"][-1] if wins else 0)})

def crop(page_img, bbox, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(page_img) as im:
        w, h = im.size
        tmp = target.with_suffix(".tmp")
        im.convert("RGB").crop((bbox[0] * w // 1000, bbox[1] * h // 1000, -(-bbox[2] * w // 1000), -(-bbox[3] * h // 1000))).save(tmp, "WEBP", quality=82)
        tmp.replace(target)

def unpaired(blocks, last):
    """注号对不上的如实列出。末窗借页看到的注号，原注归下一窗，不算缺。"""
    page = {b["id"]: b for b in blocks}
    _, lost, idle = pair_notes(blocks)
    return ([{"page": page[i]["start_page"], "id": i, "msg": f"正文注号 [{m}] 没有找到对应的原注"} for i, m in lost if page[i]["end_page"] <= last]
            + [{"page": page[i]["start_page"], "id": i, "msg": f"原注 [{page[i]['note_id']}] 没有在正文里找到注号"} for i in idle])

def run(desk, index, upto=0, *, start=1, body_windows=0, render=None):
    """先分批看图，再按固定两页窗抄录。跨窗借图也须先看。"""
    total = index.get("total", len(index["pages"]))
    starts = range(start, min(upto or total, total) + 1, 2)
    limit = min(upto if body_windows and upto else total, total, starts[-1] + 2) if starts else total
    pages = {p["page"]: p for p in index["pages"]}
    numbers = range(max(1, start - 1), limit + 1)
    looked = {n: row for n in numbers if n in pages and desk.path(pages[n]["img"]).is_file()
              and (row := cached_look(desk, n)) is not None}

    def with_content(rows):
        return {n for n, row in rows.items() if row["has_content"] or pages[n].get("raw_text", "").strip()}

    visible = with_content(looked)
    pending = (n for n in numbers if n not in looked)
    batch = list(islice(pending, LOOK_BATCH))
    wins, prev, bodies = [], None, 0

    def look_through(last):
        nonlocal batch, index, pages
        while batch and batch[0] <= last:
            if render:
                index = render(batch)
                pages = {p["page"]: p for p in index["pages"]}
            rows = look_batch(desk, pages, batch)
            looked.update(rows)
            visible.update(with_content(rows))
            batch = list(islice(pending, LOOK_BATCH))

    reused = 0
    for p in starts:
        main = [n for n in (p, p + 1) if n <= total]
        look_through(main[-1])
        if any(n in visible for n in main):
            look_through(min(total, main[-1] + 1))
        path = desk.path("02_source", window_name("win", main))
        before = path.stat().st_mtime_ns if path.exists() else None
        win = one_window(desk, pages, total, main, prev, visible, looked)
        wins.append(win)
        if len(win["blank_pages"]) < len(main):
            prev = win
        bodies += any(b["kind"] == "body" for b in win["blocks"])
        if before == path.stat().st_mtime_ns:
            reused += 1
        else:
            if reused:
                desk.say(f"02 底本：复用 {reused} 窗")
                reused = 0
            desk.say(f"02 底本：已落盘到第 {main[-1]}/{total} 页")
        if body_windows and bodies >= body_windows:
            break
    if reused:
        desk.say(f"02 底本：复用 {reused} 窗")
    return merge(desk, index, wins)
