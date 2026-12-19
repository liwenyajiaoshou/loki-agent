<p align="center">
  <img src="../assets/logo.jpg" alt="Loki Logo" width="160" />
</p>

# 洛基（loki）架构与接口设计稿（Step 0）

> 定位：所有开发项目通用的轻量多 Agent 线程协作、分支时间线调度与交接基础设施。  
> 原则：极轻实用、纯 Python 3 标准库零依赖、核心内核 ≤ ~900 行、绝不做重型官僚框架。

---

## 1. 仓库与 80/20 分层布局

```text
loki/
├── loki/                       # 【80% 通用内核，目标总计 ≤ ~900 行】
│   ├── __init__.py             # 版本与导出（~10 行）
│   ├── plugin_api.py           # .loki/project.json 加载 + checks.py 只读插件协议（~90 行）
│   ├── lock.py                 # .loki/write_lock.json 原子写锁 + TTL 防死锁（~100 行）
│   ├── memory.py               # 四张热账本 150 行冷热归档 + DECISIONS_PENDING 批量拍板（~150 行）
│   ├── verify.py               # --fast(<200ms) / --full 并发只读核验 + 三层状态 + 交接过期检测（~145 行）
│   ├── timeline.py             # git worktree 分支隔离 + 回滚标 + weave 织回 + prune 剪枝（~145 行）
│   ├── dispatch.py             # 最小施工上下文胶囊 + 2 轮熔断 + ConversationService/单行降级（~135 行）
│   └── cli.py                  # 统一 CLI 入口 + loki status 2 秒一屏战情（~125 行）
├── templates/                  # 接入脚手架（4 张热账本 + 待拍板 + project.json + checks.py 示例）
├── skills/loki-controller/     # 全局 Skill（主控交接 / 顾问接棒 / 同步主控 双向分流）
├── examples/complex_ref/       # 复杂项目 20% 插槽范例（.loki/project.json + checks.py）
├── tests/                      # 离线端到端测试（真实临时 Git 仓，零外网、零第三方依赖）
├── docs/                       # 自举文档（设计稿 + 4 张热账本 + 待拍板收件箱）
├── .loki/project.json          # 自举配置（loki 自己管理自己）
└── install.sh                  # 一键安装全局 loki 命令与 Skill 软链
```

**20% 项目插槽约定**：任意目标仓库接入只需：
1. `.loki/project.json`：声明分支名、文档路径、热账本上限（默认 150 行）、锁超时、默认测试命令与可选插件路径。
2. `.loki/checks.py`（可选）：只读核验函数列表，零写盘、零外网、零读密钥明文。

---

## 2. 八项核心能力与接口设计

### 能力 ① 四张热账本 + 150 行硬上限冷热自动归档（`memory.py`）
- **四张热账本**：`PROJECT_COLLABORATION.md` / `PROJECT_CURRENT.md` / `PROJECT_DECISIONS.md` / `PROJECT_RESEARCH.md`。
- **归档规则**：`loki archive [--dry-run] [--limit 150]`
  - 保留顶部置顶区（`<!-- loki:pin-end -->` 之前，若无标记则保留首个二级标题前的前言）。
  - 当单文件超过 `150` 行时，按条目块（`### ` 或 `- ` 记录块）从最旧条目起滚出，**追加写入**按月冷归档 `docs/archive/YYYY-MM/<账本名>.md`（只追加不覆写）。
  - 热账本底部保留 1 行冷归档索引指针，保证新会话接棒永远只读 ≤150 行热区。

### 能力 ② 极简决策收件箱与批量拍板（`memory.py`）
- 文件：`docs/DECISIONS_PENDING.md`，每条仅含 4 个核心字段：
  - `ID`（如 `P01`）+ **问题** / **推荐** / **不做后果** / **最晚时点**。
- 命令：
  - `loki decide --list`：列出所有待拍板条目。
  - `loki decide P01=采纳 P02=驳回 --note "原因"` 或 `loki decide --all-recommended`：
    批量将拍板结果带日期落盘追加到 `docs/PROJECT_DECISIONS.md`，同时从 `docs/DECISIONS_PENDING.md` 移除。

### 能力 ③ 防呆物理写锁（`lock.py`）
- 锁文件：`.loki/write_lock.json`（列入 `.gitignore`，不污染 Git）。
- 字段：`task_id`、`holder`、`branch`、`worktree`、`pid`、`acquired_at`、`expires_at`、`reason`。
- 机制：
  - 基于 `os.open(..., O_CREAT | O_EXCL | O_WRONLY)` 原子抢锁；
  - 撞锁且未过期 → **红灯拦截**（非零退出码 + 清晰打印当前持锁任务、分支与剩余时间）；
  - 超过 TTL（默认 90 分钟）→ 判定死锁过期，自动接管并记录警告；
  - 支持 `loki lock status` / `loki lock acquire` / `loki lock release [--force]`。

### 能力 ④ 插件化极速只读核验器（`verify.py` + `plugin_api.py`）
- 命令：`loki verify [--fast | --full] [--json]`
  - `--fast`（目标 `<200ms`）：仅跑内核极速核验（Git 分支/脏文件/HEAD、写锁、账本行数、待拍板数、交接过期检测）+ 标记 `tier="fast"` 的项目插件。
  - `--full`：通过 `concurrent.futures.ThreadPoolExecutor` 并发运行全部项目插件（带单插件超时保护）。
- **强制三层状态输出**（每条检查与汇总均包含）：
  - `exists`: `true | false | "UNKNOWN"`
  - `valid`: `true | false | "UNKNOWN"`
  - `business_success`: `true | false | "UNKNOWN"`
- **显式证据状态枚举**：`OK` / `MISSING_EVIDENCE` / `SANDBOX_OUT_OF_SCOPE` / `STALE` / `FAILED`。
- **交接过期自动检测**：比对 `PROJECT_CURRENT.md`（或 `.loki/runtime/handoff_meta.json`）中记录的 `handoff_head` 与当前 `git HEAD`；若有新提交落地，直接标黄/红 `HANDOFF_STALE` 并列出落后提交数与摘要。

### 能力 ⑤ Git Worktree 分支时间线引擎（`timeline.py`）
- `loki dispatch <task_id> ...`：
  1. 校验锁与主分支状态，原子加物理写锁；
  2. 在当前 `main` 的 `HEAD` 打回滚标记 `refs/loki/rollback/<task_id>`；
  3. 创建独立分支 `loki/<task_id>` 与隔离目录 `.loki/worktrees/<task_id>`；主工作区零扰动。
- `loki weave <task_id> [--skip-verify]`：
  1. 在 worktree 内校验干净提交并执行验收（除非 `--skip-verify`）；
  2. 将 `loki/<task_id>` 织回 `main`（优先 `--ff-only`，必要时干净 `--no-ff`）；
  3. 清理 worktree 与临时分支、记录 `.loki/runtime/history.jsonl`、清零失败计数、释放写锁。
- `loki prune <task_id> [--force]`：
  - 一键剪枝：强制删除 worktree、删除 `loki/<task_id>` 分支与未用回滚标、释放写锁，主分支零痕迹。

### 能力 ⑥ 最小施工上下文胶囊打包（`dispatch.py`）
- `loki dispatch <task_id> --goal "..." --files a.py:1-80,b.py --test-cmd "..." --assert "..."`：
  - 自动提取目标文件指定行段（未指定行段则截取前 60 行或结构摘要，避免盲搜）；
  - 打包：任务目标、隔离 worktree 路径、允许修改白名单、关键代码切片、已验测试命令、验收断言；
  - 自动注入 **default 沙箱防卡审护栏**（仅改白名单文件、仅在指定 worktree 操作、禁止外网与越权目录访问、只运行给定离线测试命令）；
  - 落盘 `.loki/runtime/capsules/<task_id>.json`。

### 能力 ⑦ 两轮失败自动熔断（`dispatch.py`）
- `loki fail <task_id> --reason "..." [--conflict]`（或验收失败自动计数）：
  - 状态持久化在 `.loki/runtime/fuse.json`。
  - 第 1 轮失败：记录原因并提示进入第 2 轮修复；
  - 连续 **2 轮失败** 或传入 `--conflict`（架构分歧）：立即触发熔断 → 自动暂停任务、**释放物理写锁**（保留现场分支供顾问只读排查）、输出**零换行单行「顾问接棒」提示词**（含任务 ID、分支、两轮失败摘要、涉及文件）。

### 能力 ⑧ 一键战情总览、自动派单降级与全局 Skill（`cli.py` + `skills/` + `install.sh`）
- `loki status`（<2s 一屏输出）：写锁状态、活跃时间线/worktree、待拍板红灯数、熔断告警、交接新鲜度、最近一次验收结果。
- **自动派单与优雅降级**：
  - 若环境变量 `ANTIGRAVITY_LS_ADDRESS` 与 `ANTIGRAVITY_CSRF_TOKEN` 均存在且未禁用自动派单，调用本机 `POST http://$ANTIGRAVITY_LS_ADDRESS/product.v1.ConversationService/CreateConversation`（标准库 `urllib.request`，不探测未授权端口）；
  - 任何情况下不可用或调用失败，立刻降级输出**无换行单行可复制提示词**。
- **全局 Skill（`skills/loki-controller/SKILL.md`）**：覆盖 `主控交接` / `顾问接棒` / `同步主控` 双向分流（新线程接棒 vs 在任线程写单交接）。
- **`install.sh`**：安装全局 `loki` 命令（默认 `~/.local/bin/loki`）与 Skill 软链（默认 `~/.gemini/antigravity/skills/loki-controller`），支持 `--prefix` / `--skill-dir` / `--dry-run`。

---

## 3. 分批施工与离线验收计划

| 批次 | 范围 | 验收标准（真实临时 Git 仓全离线 E2E） |
|---|---|---|
| **Step 0** | 仓库初始化 + 自举文档 + `docs/DESIGN.md` | `git status` 干净，接口与 80/20 边界经 Owner 确认 |
| **Batch 1** | `plugin_api.py` + `lock.py` + `verify.py` + `memory.py` | 原子抢锁/撞锁/超时过期、三层状态与 `SANDBOX_OUT_OF_SCOPE`/`MISSING_EVIDENCE`、交接过期检测、`--fast <200ms`、150 行冷热归档与批量拍板全绿 |
| **Batch 2** | `timeline.py` + `dispatch.py` + `cli.py` | 真实临时 Git 仓走通 `dispatch → worktree 隔离改码 → weave 织回`、`prune 零痕迹剪枝`、胶囊切片与防卡审护栏、2 轮熔断释放写锁+单行提示词、ConversationService Mock+降级、`loki status` 全绿，且内核总行数 ≤ ~900 行 |
| **Batch 3** | `templates/` + `skills/loki-controller/` + `examples/complex_ref/` + `install.sh` + 实景演练 | `loki init` 新项目接入演练、`complex_ref` 插件只读核验演练、`install.sh --dry-run` 与临时目录真实安装验收、`loki` 自举运行 `loki status / verify / archive` 全绿 |
