"""假 claude 与假 codex。照 FAKE_DIR 里的剧本作答，并记下收到的参数、stdin 与环境变量名。"""
import json, os, sys, time
from pathlib import Path

for s in (sys.stdin, sys.stdout, sys.stderr):
    s.reconfigure(encoding="utf-8", newline="\n")
home, name, argv = Path(os.environ["FAKE_DIR"]), sys.argv[1], sys.argv[2:]
if argv[:2] == ["login", "status"]:
    text, code = json.loads((home / "login.json").read_text(encoding="utf-8"))
    print(text, file=sys.stderr)
    sys.exit(code)
if argv[:2] == ["auth", "status"]:
    text, code = json.loads((home / "auth.json").read_text(encoding="utf-8"))
    print(text)
    sys.exit(code)
log = home / "calls.jsonl"
turn = len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0
vendor = ("CLAUDE", "ANTHROPIC", "OPENAI", "CODEX", "FAKE_HTTP")  # 只记这几家的变量名，不记值，免得把本机真实密钥写进测试产物
with open(log, "a", encoding="utf-8") as f:
    f.write(json.dumps({"name": name, "argv": argv, "stdin": sys.stdin.read(), "env": sorted(k.upper() for k in os.environ if k.upper().startswith(vendor)),
                        "retries": os.environ.get("CLAUDE_CODE_MAX_RETRIES"), "cwd": os.getcwd()}) + "\n")
play = json.loads((home / "plays.json").read_text(encoding="utf-8"))[turn]
time.sleep(play.get("sleep", 0))
if play.get("answer") is not None:
    Path(argv[argv.index("-o") + 1]).write_text(play["answer"], encoding="utf-8")
sys.stdout.write(play.get("stdout", ""))
sys.stderr.write(play.get("stderr", ""))
sys.exit(play.get("exit", 0))
