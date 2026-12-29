"""主控与体检的离线测试。工序用替身，派活台、账本和护栏用真的，模型一律是假的。"""
import contextlib, json, os, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

HOME = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HOME / "tools"))
import contracts, doctor, drivers, run_book  # noqa: E402
from contracts import SafeStop, digest  # noqa: E402

class Bench(unittest.TestCase):
    def setUp(self):
        base = HOME / "work" / "d"
        base.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=base))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.book = self.root / "运行资料"


class Lock(Bench):
    def test_second_window_is_refused(self):
        home = self.root / "运行资料"
        home.mkdir()
        with run_book.only_one(home), mock.patch.object(drivers, "call") as model:
            self.assertEqual(run_book.main(["doctor", "--real"], self.root), 3)
            model.assert_not_called()
        self.assertEqual(run_book.main(["doctor"], self.root), 0)

    def test_killed_process_leaves_no_lock(self):
        self.book.mkdir(parents=True)
        code = "import sys, time, pathlib, run_book\nwith run_book.only_one(pathlib.Path(sys.argv[1])):\n    print('in', flush=True)\n    time.sleep(60)"
        other = subprocess.Popen([sys.executable, "-c", code, str(self.book)], stdout=subprocess.PIPE, env={**os.environ, "PYTHONPATH": str(HOME / "tools")})
        try:
            self.assertEqual(other.stdout.readline().strip(), b"in")
            with self.assertRaises(SafeStop), run_book.only_one(self.book):
                pass
        finally:
            other.kill()
            other.wait()
            other.stdout.close()
        for _ in range(50):  # 虚拟环境的 python 是一层转手，真进程晚一点点才退
            with contextlib.suppress(SafeStop), run_book.only_one(self.book):
                return
            time.sleep(0.1)
        self.fail("进程已死，锁还没有松开")


    def test_smoke_page_matches_answers(self):
        from PIL import Image
        with Image.open(doctor.SMOKE) as im:
            self.assertEqual(im.text["answer"], digest(json.dumps(doctor.ANSWER)), "改了 ANSWER 就要用 draw_smoke 重画")


class Papers(Bench):
    def test_example_config_is_the_defaults(self):
        shutil.copy(HOME / "config.example.json", self.root / "config.json")
        self.assertEqual(contracts.load_config(self.root), contracts.DEFAULTS)

    def test_skill_stays_short(self):
        self.assertLessEqual(len((HOME / "SKILL.md").read_text(encoding="utf-8").splitlines()), 40)


if __name__ == "__main__":
    unittest.main()
