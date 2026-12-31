# 小译局（XiaoYiJu）

**把一本外文 PDF 或 EPUB 书籍，制作成单文件、可离线阅读的中文 HTML 电子书。**

保留原书插图与可往返跳转的原书脚注，支持桌面与手机端自适应排版、目录导航、一键收起注释栏切换居中浮窗阅读与直接打印；可选生成全书导读与随文短注。程序是本地运行的 Python 脚本，**无需数据库、无需后台服务、无需前端构建环境**，直接调用读者自己登录的 AI 命令行工具或自有 HTTPS API 干活。

---

## 最简单的用法：交给你的 AI 助手

你不用敲命令。需要一台 Windows 电脑，和一个能在电脑上读文件、运行命令的 AI 助手，比如 Claude Code 或 Codex；只能在网页里聊天的助手做不了。

1. 在 [Releases](https://github.com/AlexLin13/xiaoyiju/releases/latest) 下载名字以 `xiaoyiju-v` 开头的 `.zip` 文件并解压，把书放进 `待办区`。
2. 用 AI 助手打开解压后的文件夹，就是放着“先看这里.txt”的那一层。
3. 把下面这段话发给它：

```text
请先读 程序区/SKILL.md，照里面的步骤带我用小译局。我是第一次用。
请先检查运行环境，再看看“待办区”里的书大约要发多少次请求，
用大白话告诉我。等我同意了，再开始试读。
```

缺 Python 或依赖，助手会先问你再装；模型账号须由你自己登录。做好的书在 `成品区`，双击就能看。译书会用掉你的订阅额度，或按 API 用量收费。

想自己敲命令，从下面的[环境要求](#环境要求)看起。

---

## 为什么做小译局

市面上的文档翻译工具通常面向零散论文或短文，拿来啃几百页的整本外文书（尤其是带扫描图、旧式脚注和专名体系的社科/历史/学术专著）时，常见四个痛点：前后译名打架、扫描页漏段无察觉、断网或跑一半扣费失控、成书版式杂乱不便长读。

小译局围绕「**一次专心办好一本书**」设计：

- **轻量绿色五区目录**：解压后装好依赖即可使用，直接依赖只有 `PyMuPDF` 和 `Pillow` 两个 Python 包（安装时会连带装上它们自己的依赖）。升级时只替换 `程序区`，原书、书档、配置和已成书成品全部原样保留。
- **双格式差异化处理**：
  - **EPUB**：纯本地零请求直接提取正文、章节、插图与脚注；
  - **PDF**：先视觉盲看探页、再按滑窗抄录，配合锚点、脚注、插图与逐词核漏（高噪旧 OCR 自动改用盲看核漏，减少假警报），把扫描版与数字版收成统一底本。这些核对能减少漏抄误读，不能保证没有。
- **先试读，再全书，统一译名**：
  - 正式开跑前先用 `look` **离线零请求估算**各工序请求次数与 Token 区间；
  - 支持 `--trial` 先出试读版看译风和排版，满意后再续办全书（已译试读段自动复用）；
  - 全书通读建立统一术语表并汇总分歧译名；按需开启逐段译校（`--review`）、默认折叠的卷首导读（`--guide`）与经一道独立终审、尽量避免剧透的随文短注（`--ai-notes`）。
- **预算与额度护栏**：设定的上限决定程序是否继续发送，实际费用以服务商账单为准。
  - 支持 `claude-cli`、`agy-cli`、`codex-cli`（走官方订阅；`claude-cli` 与 `agy-cli` 读到用量达 85% 时默认按各自通道停车，分开判定 5 小时/7 天窗口，`agy-cli` 同时锁死不扣超额 AI Credits 并清理单次临时会话；`codex-cli` 读不到额度，不会这样停，请用 `--limit` 控制次数）及 `https-api`（须显式开启 `allow_paid_api` 并设定 Token 或美元硬上限，计费不明时立即停报并按最坏估值保全预算，不自动重试）；
  - 中断、断电或达到次数上限后，用原命令续办；按量接口遇到计费不明会先停一次，待你核账后再续。
- **成书后可精准局部修订**：哪页抄错用 `fix-page` 回炉、哪段不顺用 `retranslate` 按段号或摘录重译、想改某个专名译法用 `term` 自动只重译命中段落、调完用 `render` 本地零请求重排。每次修订前自动留存旧稿。
- **附带 Agent Skill**：程序区内置 `SKILL.md`，可直接配合支持 Skill 的 AI 助手协助探书、办书与局部修订（严守先离线探书、经人工授权才发请求的边界）。

---

## 环境要求

- **操作系统**：Windows（目前只在 Windows 11 本地短路径下验证过）
- **Python**：3.11 或更高版本（目前只在 3.13 上测试过）
- **Python 直接依赖**：2 个（见 `程序区/requirements.txt`），连同它们自带的依赖，约需数百 MB 磁盘空间
  - `pymupdf`
  - `pillow`
- **模型通道（四选一）**：
  - `claude-cli`（默认）：本地已安装官方独立版 Claude CLI 并登录订阅
  - `agy-cli`：本地已安装官方 Antigravity CLI（`agy`）并用 Google OAuth 订阅登录
  - `codex-cli`：本地已安装官方独立版 Codex CLI 并登录订阅
  - `https-api`：兼容 OpenAI 或 Anthropic 协议的自有 HTTPS API（通过环境变量读取密钥，不写入配置文件）

**实际验证范围**：已于 Windows 11、Python 3.13 实测验证：① `claude-cli` 完整办完过一本 368 页带旧 OCR 文字层的德文扫描 PDF（改版前），以及改版后一本 80 页带高噪旧 OCR 与 168 条原注的法文扫描 PDF（含逐段译校、导读与 42 条终审通过的随文短注）；② `agy-cli` 已完整办通 8 页带旧 OCR 与插图的英文扫描 PDF（含导读；随文短注已开启，但该书未选出注点，该通道短注仍未真实验证）以及一本 7 章节英文 EPUB；③ `https-api`（OpenAI 兼容接口）已完整办通同一本英文 EPUB，并完成带图体检；④ 新版收起注释栏与居中浮窗交互已在 Chrome / Edge 无头浏览器（桌面 1280px、手机 375px 与打印 PDF）通过验证。`codex-cli`、真实撞上订阅额度线停车、真手机和纸张打印仍待真实验证。第一次使用请先试读，并把 `--limit` 设小。

---

## 目录结构（绿色五区）

下载发行包并解压到本地可写的短目录（例如在磁盘根目录下建 `XiaoYiJu`，避免同步盘与超长路径）后，顶层为一份说明和五个目录：

```text
XiaoYiJu/
├── 先看这里.txt  # 给第一次使用的人
├── 程序区/     # 程序脚本、HTML 排版模板、依赖清单与说明（升级时仅替换此目录）
├── 待办区/     # 放入待翻译的 PDF 或 EPUB 原书
├── 办书区/     # 每本书的工作档（原件副本、办理进度、旧稿备份、页图缓存）
├── 成品区/     # 输出的单文件中文 HTML 书（试读版与正式版）
└── 运行资料/   # 本地配置 config.json、单实例锁、收件记录与共享安全账（仅本机保管）
```

> **支持格式说明**：小译局只接受 **PDF** 与 **EPUB**。Word、扫描照片或纯文本请先在本地转为 PDF / EPUB 并核对页序与插图后再放入 `待办区`。小译局不会自动转换或上传不支持的文件。

---

## 快速上手

### 1. 安装依赖

在五区根目录打开 PowerShell，执行：

```powershell
python -m pip install -r 程序区/requirements.txt
```

### 2. 放入原书并离线探书

把一本 `.epub` 或 `.pdf` 放进 `待办区/`，先做离线探书与本地配置体检（**两步均 0 模型请求、0 费用**）：

```powershell
python -B 程序区/tools/run_book.py look "example.epub"
python -B 程序区/tools/run_book.py doctor
```

`look` 会只读本地文件，估算各工序请求次数与输入/输出 Token 区间（仅供参考，非账单）。

### 3. 首次初始化与配置通道

首次发模型请求前，初始化本机运行资料：

```powershell
python -B 程序区/tools/run_book.py init --first
```

初始化后打开 `运行资料/config.json`，按你的实际通道填写：

- **订阅 CLI（`claude-cli` / `agy-cli` / `codex-cli`）**：`exe` 留空自动查找（或填可执行文件绝对路径），按实际服务填写 `slots` 下的 `model` 与 `effort`（`vision` 留空时沿用 `heavy`，也可用 `step_slots` 单独指定工序档位）。其中 `agy-cli` 须填写 `agy models` 列出的模型名（如 `gemini-4-neon-high`、`gemini-4-hydrogen-low`）。
- **按量接口（`https-api`）**：须显式设置 `"allow_paid_api": true`，填写 `api.base_url`、`api.wire_format`（`openai` 或 `anthropic`）、环境变量名 `api.api_key_env`、输入输出单价（`usd_per_mtok_in` / `usd_per_mtok_out`），以及至少一种硬上限（`max_total_tokens` 或 `max_cost_usd`）。办 PDF 要发页图，还须按服务商说明填写 `api.max_tokens_per_image`。**切勿将密钥直接写入配置文件。**

### 4. 先试读，再办全书

```powershell
# 1) 试读（EPUB 试译首批正文段；PDF 至多探索前 24 页取得前两个正文窗）
python -B 程序区/tools/run_book.py run "example.epub" --trial --limit 5

# 2) 满意后直接去掉 --trial 续办全书（已译试读段自动复用）
python -B 程序区/tools/run_book.py run "example.epub" --limit 20
```

常用可选开关（默认均关闭，按需添加）：

| 参数 | 作用 |
|---|---|
| `--review` | 开启译校（仅对新译段生效） |
| `--guide` | 生成卷首 AI 导读（成书默认折叠并提示可能含剧透） |
| `--ai-notes` | 生成随文短注（经独立终审，尽量避免剧透） |
| `--gaps` | 允许标注缺译并保留外文先成书；去掉该参数续办可补缺 |
| `--limit N` | 本次运行最多发送 N 次模型请求 |
| `--max-tokens N` / `--max-usd X` | 按量接口单书累计上限（与配置文件取更严者；订阅通道填了会拒发） |

达到 `--limit`、遇到额度停车或意外中断后，待条件恢复，**保留原命令与参数再运行一次**即可断点续办。若原书已移出 `待办区`，可将文件名替换为 `办书区/` 内的完整书目录名。

---

## 局部修订与本地维护

成书后若对个别页面、段落或译名不满意，可精准局部修改而无需整本重跑：

```powershell
# 按原文或译文摘录（至少 4 个字）整段重译
python -B 程序区/tools/run_book.py retranslate "example.epub" --text "港口的灯塔"

# 或按 办理/底本.json 中的段号精准重译
python -B 程序区/tools/run_book.py retranslate "example.epub" --at b0002

# 改定专名译法（仅重译命中的标题与段落）
python -B 程序区/tools/run_book.py term "example.epub" --set "keeper=守灯人"

# PDF 指定页所在两页窗重新抄录核对
python -B 程序区/tools/run_book.py fix-page "scan.pdf" 3

# 纯本地零请求重排 HTML（不发模型请求；保留读者手动改过的成品，新排另取名）
python -B 程序区/tools/run_book.py render "scan.pdf"

# 清理指定书的再生页图缓存，释放磁盘空间
python -B 程序区/tools/run_book.py clean-cache "scan.pdf"
```

### 退出码约定

- `0`：正常完成
- `2`：命令行用法、文件或配置异常（含缺少依赖包提示）
- `3`：安全护栏停车（达到上限、订阅额度预警、通道变更或计费不明等）
- `4`：模型交件未通过格式/完整性校验

---

## 费用保护与中断恢复原则

- **不发模型请求的命令**：`look`、`doctor`（不带 `--real`）、`init`、`render`、`clean-cache` 均不发出任何模型请求；`doctor --real` 会实际发送样张请求，仅在确需核实真实通道与额度时手动调用。
- **订阅与按量严格隔离**：切换通道会自动停车；按量通道遇到连接前拒连/DNS 失败不扣预算，若请求已发出但计费不明（超时、断线、缺用量回执等），按本笔最坏估值计入该书预算并立即停车，由读者向服务商核账后手动决定是否继续，不自动重试。
- **升级与备份**：升级时退出程序、备份数据，仅整目录替换 `程序区/`，不要删除 `运行资料/` 下的安全账。

---

## 已知边界与使用前提

使用前请一并阅读 [docs/已知问题.md](docs/已知问题.md)。主要边界包括：

1. **版权与隐私**：办书过程中模型会收到所需页图、文字与上下文，请仅处理你有权外发的书籍；`办书区/`、`运行资料/` 与日志按个人私有资料本地保管，不要上传至公开仓库。
2. **语言与版面**：目前以西文书验证较多；扫描件、复杂多栏排版、跨页注、无空格语言及图中极小字号仍可能误读，请核对成书卷末的核查摘要与提醒。
3. **无自动撤销**：每次修订前会自动备份整份办理资料与旧版成品至 `旧稿/`，不满意可手动按备份恢复；较大书籍请预留足够磁盘空间。
4. **单实例运行**：请勿同时打开两个窗口操作同一安装目录。

---

## 开发与离线测试（供开发者）

源码仓库里没有五区外壳，日常使用请下载发行包。

仓库自带离线测试，全程使用假驱动，不发真实请求、不产生费用。少数测试要用作者本机的样书，没有样书时会显示跳过：

```powershell
# 运行全套单元测试
python -B -m unittest discover -s tests -v

# 端到端测试（可在末尾加一份五区目录的路径，省略时用当前源码临时搭一份）
python -B tests/e2e.py
```

---

## 许可

小译局按 GNU Affero General Public License 第 3 版发布，**仅第 3 版**（`AGPL-3.0-only`），全文见 [LICENSE](LICENSE)。可以使用、研究、修改、再分发，也可以用于商业；分发改过的版本，或者让别人通过网络使用改过的版本，要照许可同时给出对应的源码。**本程序不附带任何担保。**

版权人另给了一条[附加许可](docs/附加许可.txt)：做出来的网页书里带有小译局的样式、脚本、版式和说明文字，随书分享这些部分不受 AGPL 限制。分享前，请确认你有权分享书中的原文、译文和插图。

版权 © 2026 AlexLin13

---

## English Summary

**Easiest way to start**: unzip the release, put a book in `待办区`, open the folder with a local AI agent such as Claude Code or Codex, and ask it to read `程序区/SKILL.md` and guide you.

**XiaoYiJu** is a lightweight, local-first Python CLI tool that turns foreign-language **PDF** and **EPUB** books into single-file, offline-readable **Chinese HTML** editions—preserving illustrations, interactive footnotes, responsive desktop/mobile layout, and print styling.

- **Small footprint**: Python 3.11+ with two direct dependencies, `PyMuPDF` and `Pillow`—no database, no background server, no Node runtime.
- **Bring your own AI**: Works with your own `claude-cli` / `agy-cli` / `codex-cli` subscription or an OpenAI/Anthropic-compatible `https-api` endpoint. Page images and text are sent to the service you choose.
- **Book-length workflow**: Offline cost estimation (`look`), trial chapters before full run (`--trial`), book-wide glossary resolution, optional review (`--review`), collapsible reading guide (`--guide`), reviewed inline notes (`--ai-notes`), toggleable side-notes / centered floating-popover reading mode, and surgical post-editing (`fix-page`, `retranslate`, `term`, `render`).
- **Safety & budget guards**: Subscription utilization cutoff for `claude-cli` and `agy-cli` (default 85%, isolated per provider; not available for `codex-cli`), explicit paid-API opt-in with hard token/USD caps, fail-closed billing accounting, and resumable progress.
- **Tested so far**: Windows 11 and Python 3.13. Verified end-to-end on real books with `claude-cli` (368-page scanned German PDF, pre-revision; and post-revision 80-page scanned French PDF with noisy OCR, 168 footnotes, review, reading guide, and 42 approved inline notes), `agy-cli` (8-page scanned English PDF with OCR layer, figures, footnotes & guide; inline notes were enabled but none were selected for this book, so `agy-cli` inline notes remain unverified, plus a 7-section English EPUB), and OpenAI-compatible `https-api` (the same English EPUB plus image smoke check). `codex-cli`, real utilization cutoff trips, physical phones, and paper printing have not yet been verified on real hardware/services.
- **License**: AGPL-3.0-only, with an additional permission for the HTML books you produce.
