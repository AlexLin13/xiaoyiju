"""额度闸的离线测试：四种停车信号分开记，体检与办书同一判定。不发任何请求。"""
import itertools, shutil, sys, time, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes import Case, contracts
from desk import Desk
import doctor, drivers, quota, safety
from quota import FOLDER, append, tells

HOUR = 3600


def R(five=0.2, week=0.2, five_in=2, week_in=90, ago=0, **more):
    """一张成功回执。five_in 与 week_in 是几小时后恢复，None 表示没说。"""
    now = time.time()
    return {"at": now - ago * HOUR, "provider": "claude-cli", "input_tokens": 1, "output_tokens": 1, "est_cost_usd": 0, "paid": False, "overage": False, "util_5h": five, "util_7d": week,
            "resets_at": five_in and now + five_in * HOUR, "resets_7d": week_in and now + week_in * HOUR, **more}


CALM = R()
BAD = {"5 小时": R(five=0.9), "7 天": R(week=0.9), "超额": R(overage=True), "按量": R(paid=True), "复验原例": R(1, five_in=None, week_in=None, overage=True),
       "只有 7 天且没说恢复": R(week=0.9, five_in=None, week_in=None)}


def note(shelf, writer, row):
    if tells(row):
        append(Path(shelf) / FOLDER / f"{writer}.jsonl", {k: row.get(k) for k in ("at", "provider", "input_tokens", "paid", "overage", "util_5h", "util_7d", "resets_at", "resets_7d")})


def release(shelf, writer, begun, signals):
    """解除体检开始以前留下的、没有恢复时间的信号，只限 signals 里已经证明恢复的那几种。"""
    if signals:
        append(Path(shelf) / FOLDER / f"{writer}.jsonl", {"at": time.time(), "clear": begun, "signals": list(signals)})


class Imported(Desk):
    """用第一代格式造旧账，再通过现行派活入口实测。"""
    def log(self, step, batch_id, receipt, code):
        super().log(step, batch_id, receipt, code)
        note(self.book.parent, self.book.name, self.rows[-1])

    def sync(self):
        file = self.home / "安全.json"
        if not file.exists():
            safety.initialize(self.home, None)
        state = contracts.read_json(file)
        state["rows"] += quota.gather(self.book.parent)
        contracts.write_json(file, state)
        return state

    def guard(self):
        safety.admit(self, self.sync(), "run")


class Shelf(Case):
    def fresh(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir()

    def book(self, name="书", **cfg):
        return Imported(self.tmp / name, self.cfg(**cfg))

    def blocked(self, name="另一本"):
        """新起一个进程、新开一本书，第一笔就该停。"""
        try:
            self.book(name).guard()
        except contracts.SafeStop as exc:
            return str(exc)
        return ""

    def checkup(self, *receipts, cfg=None):
        """体检依次拿到这些回执。返回 (请求数, 说的话)。"""
        said, queue = [], [r if r is None else {k:v for k,v in r.items() if k != "at"} for r in receipts]
        jobs = [([f"槽{n}"], True) for n in range(len(queue))]
        desk = self.book("体检")
        desk.sync()
        def answer(*args):
            rc = queue.pop(0)
            if rc is None:
                raise drivers.DriverError("network", "没办成")
            return doctor.ANSWER, rc
        with mock.patch.object(doctor, "slots_to_try", lambda cfg: jobs), mock.patch.object(drivers, "call", side_effect=answer) as tried:
            try:
                doctor.run(desk, lambda level, text: said.append((level, text)))
            except contracts.SafeStop as exc:
                said.append(("出错" if tried.call_count else "没测", str(exc) + "。现在办书会停车"))
        return tried.call_count, said


class Order(Shelf):
    def test_体检回执分歧_换序_重启_换书都零派发(self):
        for name, bad in BAD.items():
            for order in itertools.permutations((CALM, bad, R(five=0.84))):
                with self.subTest(name, at=order.index(bad)):
                    self.fresh()
                    _, said = self.checkup(*order)
                    told = [t for _, t in said if t.endswith("现在办书会停车")]
                    self.assertTrue(told and self.blocked() and self.blocked("第三本"))
                    self.assertTrue(all(t.split("。")[0] in self.blocked() for t in told), "体检说的和办书做的要是同一回事")

    def test_体检说可以就真的可以(self):
        _, said = self.checkup(CALM, R(five=0.84))
        self.assertEqual({level for level, _ in said}, {"通过"})
        self.assertIn("5 小时已用 84%", said[-1][1])
        self.assertEqual(self.blocked(), "")

    def test_两本书并行_低读数后到(self):
        for name, bad in BAD.items():
            for first, second in ((bad, R(five=0.84)), (R(five=0.84), bad)):
                with self.subTest(name, bad_first=first is bad):
                    self.fresh()
                    a, b = self.book("甲"), self.book("乙")
                    a.log("t", "1", first, "")
                    b.log("t", "1", second, "")
                    for desk in ("甲", "乙", "丙"):
                        self.assertTrue(self.blocked(desk))
                    with self.assertRaises(contracts.SafeStop):
                        b.guard()

    def test_同时往同一书架写不丢(self):
        from concurrent.futures import ThreadPoolExecutor
        desks = [self.book(f"书{n}") for n in range(8)]
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda n: desks[n % 8].log("t", str(n), R(five=0.9) if n == 77 else CALM, ""), range(200)))
        self.assertEqual(len([r for f in (self.tmp / quota.FOLDER).glob("*") for r in quota.read(f)]), 200)
        self.assertTrue(self.blocked())


class Gaps(Shelf):
    def test_后一张缺项不抹掉先前的触线(self):
        for bad, gap in ((R(week=0.95), R(week=None, week_in=None)), (R(five=0.95), R(five=None, five_in=None)), (R(overage=True), CALM), (R(paid=True), CALM), (R(five=0.95), R(None, None, None, None))):
            with self.subTest(gap):
                self.fresh()
                desk = self.book()
                desk.log("t", "1", bad, "")
                desk.log("t", "2", gap, "")
                self.assertTrue(self.blocked())
                self.assertTrue(self.blocked("书"))

    def test_删掉书档也不忘_只剩旧账本也认(self):
        self.book().log("t", "1", R(overage=True), "")
        shutil.rmtree(self.tmp / "书")
        self.assertTrue(self.blocked())
        self.fresh()
        desk = self.book()
        desk.log("t", "1", {k: v for k, v in R(week=0.9).items() if k != "at"}, "")
        shutil.rmtree(self.tmp / quota.FOLDER)
        self.assertTrue(self.blocked())

    def test_上一行写残不连累下一行(self):
        for path in (self.tmp / quota.FOLDER / "书.jsonl", self.tmp / "书" / "ledger.jsonl"):
            with self.subTest(path.name):
                self.fresh()
                path.parent.mkdir(parents=True)
                path.write_bytes(b'{"at": 17, "prov')
                self.book().log("t", "1", R(week=0.9), "")
                self.assertEqual([r["util_7d"] for r in quota.read(path)], [0.9])


FIELDS = {"5h": ("util_5h", "resets_at"), "7d": ("util_7d", "resets_7d"), "overage": ("overage",), "paid": ("paid",)}
NEEDS = {"5h": {"5h"}, "7d": {"7d"}, "overage": {"5h", "7d", "overage"}, "paid": {"paid"}}  # 解除每种信号要看到哪几项


def without(receipt, gone):
    return {**receipt, **{f: None for k in gone for f in FIELDS[k]}}


class Evidence(Shelf):
    """没说不等于没有：解除停车要有正面证据，缺哪项就继续停哪项。"""
    STOPS = {"5h": R(five=0.9, five_in=None), "7d": R(week=0.9, week_in=None), "overage": R(overage=True), "paid": R(paid=True)}

    def dispatched(self):
        """新起一本书真的派一次活，数实际发出几笔。"""
        sent = []
        with mock.patch.object(drivers, "call", lambda *a: (sent.append(1), ({"n": 1}, dict(CALM)))[1]):
            try:
                self.book("新书").sync()
                self.book("新书").ask("t", "b", "fast", "x", contracts.obj(n=contracts.INT))
            except contracts.SafeStop:
                pass
        return len(sent)

    def test_穷举每种信号缺每种证据(self):
        kinds = list(FIELDS)
        for signal, bad in self.STOPS.items():
            for n in range(len(kinds) + 1):
                for gone in itertools.combinations(kinds, n):
                    for slots in ((0,), (1,), (0, 1)):
                        with self.subTest(signal, 缺=gone, 槽=slots):
                            self.fresh()
                            self.book("旧书").log("t", "1", bad, "")
                            self.checkup(*(without(CALM, gone) if i in slots else CALM for i in range(2)))
                            blind = {"5h", "7d"} <= set(gone)
                            self.assertEqual(self.dispatched(), int(not NEEDS[signal] & set(gone) and not blind))

    def test_复验原例与对调(self):
        for full, gone in ((R(0.2, 1.0, 1, None, overage=True), "7d"), (R(1.0, 0.2, None, 90, overage=True), "5h")):
            for receipts, sends, say in (([without(CALM, [gone])] * 2, 0, "还差这些证据"), ([CALM, without(CALM, [gone])], 0, "还差这些证据"), ([without(CALM, ["5h", "7d"])] * 2, 0, "还差这些证据"),
                                         ([full, CALM], 0, "超额"), ([CALM, CALM], 1, "额度读数")):
                with self.subTest(gone, sends=sends):
                    self.fresh()
                    self.book("旧书").log("t", "1", full, "")
                    _, said = self.checkup(*receipts)
                    self.assertTrue(any(say in text for _, text in said))
                    self.assertEqual("出错" in {level for level, _ in said}, not sends)
                    self.assertEqual(self.dispatched(), sends)

    def test_分两次体检不能拼凑证据(self):
        self.book("旧书").log("t", "1", R(overage=True), "")
        for gone in ("5h", "7d", "overage"):
            self.checkup(*[without(CALM, [gone])] * 2)
            self.assertTrue(self.blocked())
        self.checkup(CALM, CALM)
        self.assertEqual(self.blocked(), "")

    def test_超额回执少说一个窗口_到点也不自动放(self):
        for one in (R(1.0, None, 2, None, overage=True), R(None, 1.0, None, 90, overage=True)):
            self.fresh()
            self.book("旧书").log("t", "1", one, "")
            with mock.patch.object(quota.time, "time", return_value=time.time() + 1000 * HOUR):
                self.assertIn("超额", self.blocked())

    def test_读不懂的数当作没说(self):
        self.book("旧书").log("t", "1", R(week=0.9, week_in=None), "")
        for odd in ("20%", True, float("nan"), [0.2]):
            self.checkup(*[{**CALM, "util_7d": odd}] * 2)
            self.assertTrue(self.blocked())

    def test_只读到一半额度时体检要讲明(self):
        _, said = self.checkup(*[without(CALM, ["7d"])] * 2)
        self.assertEqual(said[-1][0], "提醒")
        self.assertIn("没有读到7 天额度", said[-1][1])

    def test_解除后留下这次的读数(self):
        self.book("旧书").log("t", "1", R(five=0.9, five_in=None), "")
        _, said = self.checkup(CALM, R(0.3, 0.4))
        self.assertIn("5 小时已用 30%，7 天已用 40%", said[-1][1])


class Release(Shelf):
    def at(self, hours):
        return mock.patch.object(quota.time, "time", return_value=time.time() + hours * HOUR)

    def test_各按各的恢复时间解除(self):
        cases = {"5 小时": (R(five=0.9, five_in=2, week_in=90), 1.9, 2.1), "7 天": (R(week=0.9, five_in=2, week_in=90), 89, 91), "两样都到": (R(0.9, 0.9, 2, 90), 89, 91),
                 "超额因 5 小时用满": (R(1.0, overage=True), 1.9, 2.1), "超额因 7 天用满": (R(0.2, 1.0, overage=True), 89, 91), "超额因两样都满": (R(1.0, 1.0, overage=True), 89, 91)}
        for name, (bad, before, after) in cases.items():
            with self.subTest(name):
                self.fresh()
                self.book().log("t", "1", bad, "")
                with self.at(before):
                    self.assertTrue(self.blocked())
                with self.at(after):
                    self.assertEqual(self.blocked(), "")

    def test_同一窗口两次触线取较晚的恢复时间(self):
        for order in ((R(0.95, five_in=1), R(0.9, five_in=3)), (R(0.9, five_in=3), R(0.95, five_in=1))):
            self.fresh()
            for r in order:
                self.book().log("t", "1", r, "")
            with self.at(2):
                self.assertTrue(self.blocked())
            with self.at(3.1):
                self.assertEqual(self.blocked(), "")

    def test_到点之后旧触线不拖累新窗口(self):
        desk = self.book()
        desk.log("t", "1", R(0.95, five_in=-1, ago=3), "")
        desk.log("t", "2", R(0.1), "")
        self.assertEqual(self.blocked(), "")

    def test_没到恢复时间_体检也不发不放(self):
        self.book().log("t", "1", R(week=0.9), "")
        sent, said = self.checkup(CALM, CALM)
        self.assertEqual((sent, said[0][0]), (0, "没测"))
        self.assertTrue(self.blocked())

    def test_时间不明的要体检全部正常才放(self):
        for name, bad in {"按量": R(paid=True), "超额": R(overage=True), "触线": R(five=0.9, five_in=None), "读不到": R(None, None, None, None)}.items():
            for second in (R(paid=True), R(overage=True), R(week=0.9), R(None, None, None, None), None):
                if name == "读不到" and second is None:
                    continue  # 这一种只要读数恢复就算解除，不必等别的槽
                with self.subTest(name, second=second and second["util_5h"]):
                    self.fresh()
                    self.book().log("t", "1", bad, "")
                    self.checkup(CALM, second)
                    self.assertTrue(self.blocked(), "有一个槽不正常或没有回执，就不能放行")
                    key = {"按量": "paid", "超额": "overage", "触线": "5h"}.get(name)
                    if key:  # 不光还停着，原先那种信号也得还在，不然新信号一到点就全放了
                        self.assertIsNone(quota.fold(quota.gather(self.tmp), 0.85, time.time())[key]["reset"])
            self.fresh()
            self.book().log("t", "1", bad, "")
            self.assertTrue(self.blocked())
            sent, said = self.checkup(CALM, CALM)
            self.assertEqual((sent, {level for level, _ in said}, self.blocked()), (2, {"通过"}, ""), name)

    def test_停着车时体检见坏就收手(self):
        self.book().log("t", "1", R(paid=True), "")
        self.assertEqual(self.checkup(R(paid=True), CALM, CALM)[0], 1)

    def test_体检期间别处新来的信号不被一并解除(self):
        self.book().log("t", "1", R(paid=True), "")
        begun = time.time()
        time.sleep(0.02)
        self.book("乙").log("t", "1", R(overage=True), "")
        release(self.tmp, "体检", begun, ["paid", "overage", "5h", "7d"])
        self.assertIn("超额", self.blocked())
        self.assertNotIn("按量密钥", self.blocked())

    def test_允许读不到额度时别的信号照样管用(self):
        open_cfg = {"allow_unknown_limits": True}
        self.book().log("t", "1", R(None, None, None, None), "")
        self.book(**open_cfg).guard()
        self.book().log("t", "2", R(None, None, None, None, overage=True), "")
        with self.assertRaises(contracts.SafeStop):
            self.book(**open_cfg).guard()


if __name__ == "__main__":
    unittest.main()
