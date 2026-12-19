<p align="center">
  <img src="assets/hero-banner.jpg" alt="Loki — Multi-Agent & Git Worktree Timeline Kernel" width="100%" />
</p>

<h1 align="center">洛基（Loki / <code>loki-agent</code>）</h1>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/Dependencies-Zero%20(stdlib%20only)-2EA44F" alt="Zero Dependencies" />
  <img src="https://img.shields.io/badge/Kernel-896%20LOC-blue" alt="Kernel Size" />
  <img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT" />
</p>

<p align="center">
  极轻、零第三方依赖的多 Agent 线程协作、<code>git worktree</code> 分支时间线调度与交接基础设施（纯 Python 3 标准库，核心内核 <strong>896 行</strong>）。
</p>

> Lightweight, zero-dependency multi-agent collaboration & `git worktree` timeline kernel (<900 LOC, pure Python 3 stdlib) with atomic write locks, auto-archiving hot ledgers, 2-round failure fuse, and honest read-only verification.

---

## 为什么需要 Loki（解决什么痛点）

在多 Agent 并发开发或跨线程接棒场景下，常见问题与 Loki 的对应解法：

| 常见痛点 | Loki 的解法 |
|---|---|
| 多个 Agent 同时改同一工作区导致文件互踩 | **原子物理写锁**（`O_CREAT \| O_EXCL`）+ TTL 死锁自动接管 |
| 试验性改动直接污染 `main` 主分支 | **`git worktree` 时间线隔离** + 回滚标，验过再织回，失败零痕迹剪枝 |
| 交接文档越滚越大，新线程塞爆 Token | **四张热账本 150 行硬上限**，超限最旧条目自动按月追加至冷归档 |
| 失败循环反复空转烧额度 | **两轮失败 / 架构分歧自动熔断**，释放写锁并生成零换行单行「顾问接棒」提示词 |
| 检查脚本把“没权限看 / 缺本地文件”误报成“一切正常” | **强制三层诚实状态**（`exists / valid / business_success`）与 5 级证据枚举，绝不猜测就绪 |

---

## 核心架构与工作流

采用 **80% 通用内核 + 20% 项目插槽** 分层设计：任意 Git 仓库只需 `.loki/project.json`（及可选只读 `.loki/checks.py`）即可接入，无需修改 Loki 内核。

<p align="center">
  <img src="assets/timeline-loom.jpg" alt="Loki Timeline Loom — Branch, Weave, and Prune" width="94%" />
  <br />
  <em>时间线织布机意象：<code>dispatch</code> 分支隔离 · <code>weave</code> 验过织回主干 · <code>prune</code> 失败零痕迹剪枝</em>
</p>

```mermaid
flowchart LR
    A["loki dispatch"] --> B["原子写锁 + 回滚标\n独立 git worktree"]
    B --> C["Executor 隔离施工\n离线自测与提交"]
    C -->|验收通过| D["loki weave\n主仓洁净校验 + 织回 main\n清理 worktree + 释放锁"]
    C -->|失败 2 轮或 --conflict| E["loki fail 自动熔断\n释放写锁 + 保留分支\n输出单行顾问接棒提示词"]
    E --> F["同步主控\n裁决去向"]
    F -->|最小修复后继续| D
    F -->|路线废弃| G["loki prune\n一键零痕迹剪枝"]
```

---

## 快速上手（Quick Start）

```bash
# 1. 克隆仓库并安装全局 loki 命令（~/.local/bin/loki）与 Skill 软链
git clone https://github.com/liwenyajiaoshou/loki-agent.git
cd loki-agent
./install.sh --dry-run
./install.sh

# 2. 在任意新 Git 项目中初始化接入（不覆盖已有 AGENTS.md，安全追加 .gitignore）
cd /path/to/your-project
loki init

# 3. 2 秒一屏战情总览 & 只读核验
loki status
loki verify --fast
loki verify --full

# 4. 隔离时间线派单 → 验收织回 / 失败剪枝 / 两轮熔断
loki dispatch T01 --goal "修复解析边界" --files src/app.py:1-60 --test-cmd "python3 -m unittest"
loki poll <conversation_id>         # 可选：查询 ConversationService/GetConversation 状态
loki weave T01                      # 验收通过：洁净校验 + 织回 main + 清理现场 + 释放写锁
loki prune T01                      # 失败放弃：一键零痕迹剪枝 + 释放写锁
loki fail T01 --reason "回归未过"   # 连续 2 轮或 --conflict 自动熔断并输出单行顾问提示词

# 5. 热账本冷热归档 & 待拍板批量落盘
loki archive --dry-run
loki archive
loki decide --list
loki decide P01=采纳 --note "确认执行"
```

---

## CLI 命令速查表

| 命令 | 说明 |
|---|---|
| `loki init [--name <proj>]` | 在新仓库生成 `.loki/project.json`、5 张标准文档、极简 `AGENTS.md`（不覆盖已有）并安全追加 `.gitignore` |
| `loki status [--json]` | 一屏输出分支/HEAD、写锁、活跃 worktree 时间线、待拍板红灯数、熔断告警与交接新鲜度 |
| `loki verify --fast \| --full [--json]` | 只读核验（`--fast` 毫秒级核心 + 快速插件；`--full` 并发执行全部插件，带超时保护） |
| `loki dispatch <id> --goal ...` | 加物理写锁 + 打回滚标 + 建隔离 worktree + 打包最小施工胶囊 + 自动派单或单行降级 |
| `loki poll <conversation_id> [--timeout 5]` | 查询本机 `ConversationService/GetConversation` 子会话运行状态 |
| `loki weave <id> [--skip-verify]` | 校验主仓洁净与测试通过后织回主分支、清理 worktree/分支、清零熔断计数并释放写锁 |
| `loki prune <id> [--force]` | 强制删除 worktree、分支与回滚标并释放写锁，主分支零痕迹 |
| `loki fail <id> --reason ... [--conflict]` | 记录失败轮次；满 2 轮或 `--conflict` 立即熔断释放写锁并吐出单行「顾问接棒」提示词 |
| `loki archive [--dry-run] [--limit 150]` | 将超限热账本最旧条目按月追加至 `docs/archive/YYYY-MM/` |
| `loki decide [--list \| P01=采纳 \| --all-recommended]` | 查看或批量拍板 `DECISIONS_PENDING.md` 并追加落盘至 `PROJECT_DECISIONS.md` |
| `loki lock status \| acquire \| release [--force]` | 查看或手动管理 `.loki/write_lock.json` 物理写锁 |

---

## 核心机制一览

### 1. 强制三层诚实状态（只读核验）
每条检查项与总汇总均严格返回 `exists`、`valid`、`business_success`（`true | false | "UNKNOWN"`）以及显式证据枚举：
- `OK` · `MISSING_EVIDENCE`（缺本地忽略数据） · `SANDBOX_OUT_OF_SCOPE`（沙箱/外部不可达，诚实报 `UNKNOWN`） · `STALE`（交接基线落后于 `HEAD` 或写锁过期） · `FAILED`

### 2. 四张热账本 + 冷热自动归档 + 待拍板收件箱
- 四张热账本：`PROJECT_COLLABORATION.md` / `PROJECT_CURRENT.md` / `PROJECT_DECISIONS.md` / `PROJECT_RESEARCH.md`，默认硬上限 **150 行**，支持 `archive_order`（`"oldest_first"` / `"newest_first"`），超限条目只追加不覆写滚入 `docs/archive/YYYY-MM/`。
- `DECISIONS_PENDING.md` 采用极简四要素（`问题 / 推荐 / 不做后果 / 最晚时点`），通过 `loki decide` 批量拍板入账。

### 3. 跨仓防冲突全局 Skill
[skills/loki-controller/SKILL.md](skills/loki-controller/SKILL.md) 覆盖 `主控交接` / `顾问接棒` / `同步主控` 双向分流 SOP，并在顶部声明铁律：**仅当当前工作区存在 `.loki/project.json` 时才激活**；缺失时立即让位给目标仓库自身的专属 Skill，避免全局安装后跨仓抢触发。

### 4. 自动派单与零依赖单行降级
- `.loki/project.json` 中的 `dispatch.default_model` 默认设为 `"default"`，可按你的模型与运行环境自行配置。
- 仅当 `ANTIGRAVITY_LS_ADDRESS`、`ANTIGRAVITY_CSRF_TOKEN`、`ANTIGRAVITY_PROJECT_ID` 三项环境变量齐全时，才会直连本机 `ConversationService` 派单（绝不扫描未授权端口）。
- 缺少任一环境变量、传入 `--no-auto` 或处于任意其他 AI Agent 环境时，**无感降级为零换行单行可复制提示词**（含任务 ID、分支、worktree 路径、文件白名单、胶囊路径、测试命令与沙箱护栏），粘贴即用。

---

## 仓库结构、范例与离线测试

```text
loki-agent/
├── assets/                     # 品牌视觉素材（hero-banner.jpg / timeline-loom.jpg / logo.jpg）
├── loki/                       # 80% 通用内核（896 行，纯 Python 3 标准库）
│   ├── plugin_api.py           # 配置加载与只读插件协议
│   ├── lock.py                 # 原子物理写锁与 TTL 死锁接管
│   ├── memory.py               # 四张热账本冷热归档与批量拍板
│   ├── verify.py               # --fast / --full 并发只读核验与交接新鲜度
│   ├── timeline.py             # git worktree 隔离、回滚标、weave / prune
│   ├── dispatch.py             # 施工胶囊、两轮熔断、ConversationService / 降级
│   └── cli.py                  # 统一 CLI 与一屏战情 loki status
├── templates/                  # loki init 脚手架模板（热账本 / project.json / checks.py / AGENTS.md）
├── examples/complex_ref/       # 复杂业务项目 20% 插件插槽范例（演示三层诚实状态）
├── skills/loki-controller/     # 全局 Skill（支持主控交接 / 顾问接棒 / 同步主控）
├── docs/                       # 架构设计（DESIGN.md）与自举热账本
├── tests/                      # 24 项真实临时 Git 仓离线 E2E 测试
├── bin/loki                    # 软链安全 CLI 入口
└── install.sh                  # 一键安装 / 预览 / 卸载脚本
```

运行全部离线端到端测试（含 900 行内核预算与纯标准库导入断言）：

```bash
python3 -m unittest discover -s tests -p 'test_*.py' -v
```

更多设计与接入细节请参阅：[docs/DESIGN.md](docs/DESIGN.md) · [examples/complex_ref/README.md](examples/complex_ref/README.md) · [docs/PROJECT_CURRENT.md](docs/PROJECT_CURRENT.md)。

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
