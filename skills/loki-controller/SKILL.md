---
name: loki-controller
description: Multi-Agent collaboration, git worktree timeline orchestration, and handoff SOP for Loki-enabled repositories. Anti-conflict rule: ONLY activate on 「主控交接」, 「顾问接棒」, 「顾问记录」, 「同步主控」, or loki dispatch/poll/weave/prune/verify when the current workspace contains `.loki/project.json`; if `.loki/project.json` is absent, immediately yield to the repository's own dedicated Skill.
---

# Loki Controller Skill（多 Agent 主控与交接运行手册）

> **防冲突铁律（跨仓让位边界，最高优先级）**：
> 1. **仅当当前工作区存在 `.loki/project.json` 时**，本 Skill 才接管「主控交接」「顾问接棒」「顾问记录」「同步主控」及相关调度口令；
> 2. **若当前工作区不存在 `.loki/project.json`**，必须**立即让位**给目标仓库自带的专属 Skill（例如未接入 Loki 的独立仓库自带的专属主控 Skill），严禁全局安装后跨仓抢触发。

本 Skill 面向任意已接入 `.loki/project.json` 的仓库，遵循 **80% 通用内核 + 20% 项目插槽**、**单写 worktree 隔离** 与 **只读诚实核验** 三条核心原则。

> **状态披露铁律**：凡读取 `loki verify` 结果，必须尊重三层状态（`exists` / `valid` / `business_success`）与证据枚举（`OK` / `MISSING_EVIDENCE` / `SANDBOX_OUT_OF_SCOPE` / `STALE` / `FAILED`）。缺本机忽略数据报 `MISSING_EVIDENCE`，沙箱/外部不可达诚实报 `SANDBOX_OUT_OF_SCOPE`（`UNKNOWN`），**严禁猜测就绪**。

---

## 一、口令分流总览

| 口令 | 角色与场景 | 核心目标 |
|---|---|---|
| **「主控交接」** | 新线程接棒 / 在任主控写单交接 | 30 秒无损切换主控上下文，保证交接基线新鲜且净室 |
| **「顾问接棒」** | 2 轮熔断或架构分歧时的独立顾问 | 只读核查 worktree diff 与失败摘要，给出收敛裁决，不碰主分支 |
| **「顾问记录」** | 顾问线程多轮讨论收敛后一键落盘 | 仅将当前结论写入 `docs/PROJECT_RESEARCH.md` 并输出 `[已记录]` 回执，不改代码与写锁 |
| **「同步主控」** | 主控回收顾问裁决与 Owner 拍板 | 账本同步落盘并决策原时间线 `weave` 或 `prune` 重开 |

---

## 二、口令 1：「主控交接」（双向分流 SOP）

先判断当前会话上下文：若为**新会话首轮**收到「主控交接」，走 **A. 新线程 30 秒接棒**；若为**已有施工上下文的在任主控**收到「主控交接」，走 **B. 在任主控写单交接**。

### A. 新线程 30 秒接棒 SOP
1. **一屏战情**：在仓库根目录运行 `loki status`，快速获取分支/HEAD、写锁状态、活跃 worktree 时间线、待拍板红灯数、熔断告警与交接新鲜度。
2. **极速只读核验**：运行 `loki verify --fast`（必要时补跑 `loki verify --full`）；若 `handoff_freshness` 报 `STALE`，必须结合落后 commit 摘要补齐事实，严禁盲信旧文档。
3. **速读四张热账本与收件箱**：依次只读（均 ≤150 行且 ≤20KB，支持按 `hot_ledger_sections` 仅卡热区如 `## 接棒摘要`）：
   - `docs/PROJECT_CURRENT.md`（当前阶段与 `handoff_head`）
   - `docs/DECISIONS_PENDING.md`（存在待拍板红灯时优先向 Owner 播报四要素：`问题 / 推荐 / 不做后果 / 最晚时点`）
   - `docs/PROJECT_RESEARCH.md` 顶部「接棒摘要」
   - `docs/PROJECT_COLLABORATION.md` 与 `docs/PROJECT_DECISIONS.md`
4. **大白话确认接棒**：用简洁直白的中文播报：① 当前分支/提交与 `verify` 结果（如实披露 `MISSING_EVIDENCE` / `SANDBOX_OUT_OF_SCOPE`）；② 写锁、时间线与熔断现场；③ 待拍板红灯；④ 建议的下一步动作，等待或继续执行已授权工作。

### B. 在任主控写单交接 SOP
1. **冷热瘦身**：执行 `loki archive`，确保四张热账本全部 ≤150 行且 ≤20KB（防少行长段落隐藏膨胀；超限条目自动追加至 `docs/archive/YYYY-MM/`，配置了 `hot_ledger_sections` 的账本仅裁热区不动下文）。
2. **锚定 `handoff_head`**：取主分支最新 commit（`git rev-parse --short HEAD`），更新 `docs/PROJECT_CURRENT.md` 置顶区的 `- \`handoff_head\`: \`<SHA>\``、当前阶段、已完成事项与下一步入口。
3. **净室自检**：
   - 执行 `loki verify --fast`，确认交接状态为 `OK` 且四张热账本未超限；
   - 执行 `git status -s`，确认无临时垃圾文件；
   - 检查 `loki lock status` 与活跃 worktree，确认非必要写锁已释放（若有意保留熔断现场，须在 `PROJECT_CURRENT.md` 明示）。
4. **交付单行交接提示**：确认一切净室后，给 Owner 一行可直接发往新线程的提示词：
   - 示例：`主控交接`（或附带简短锚点说明）。

---

## 三、口令 2：「顾问接棒」（熔断 / 分歧只读裁决 SOP）

### 触发机制（由主控或工兵失败触发）
- 同一任务连续 **2 轮失败** 或出现**架构分歧**时，主控执行：
  `loki fail <task_id> --reason "<失败/分歧原因>" [--conflict]`
- 触发熔断后，Loki 自动暂停任务、**释放物理写锁**、保留隔离 worktree 现场，并生成**零换行单行「顾问接棒」提示词**供 Owner 复制给独立顾问线程。

### 顾问接棒执行流程（严格只读）
1. **红线声明**：不修改主分支、不抢写锁、不执行 `loki weave` / `loki prune`，不越界访问外部仓库。
2. **只读取证**：
   - 运行 `loki status` 与 `loki verify --fast` 核对全局现场；
   - 读取 `.loki/runtime/fuse.json`（失败轮次与原因摘要）与 `.loki/runtime/capsules/<task_id>.json`（目标、白名单与断言）；
   - 只读查看分支差异：`git log --oneline <base>..loki/<task_id>` 与 `git diff <base>..loki/<task_id>`；
   - 查阅 `docs/PROJECT_RESEARCH.md`「接棒摘要」与 `docs/PROJECT_DECISIONS.md` 历史约束。
3. **输出收敛裁决**：给出明确且可验证的单一收敛路径（三选一：① 原分支最小补丁修复后继续验收；② 放弃当前路径 `prune` 剪枝重开；③ 提炼为 `DECISIONS_PENDING.md` 四要素请 Owner 拍板）。
4. **登记研究账本与明确回执**：将收敛结论登记到 `docs/PROJECT_RESEARCH.md`（同步更新「接棒摘要」并在 `<!-- loki:pin-end -->` 下方追加条目）。**只有实际完成文件写入后**，才在回复末尾输出固定回执：`[已记录] docs/PROJECT_RESEARCH.md（接棒摘要已更新，未改代码与写锁）` 并附一行「同步主控」提示词；若仍在讨论发散或证据不足尚未写入文件，必须明确输出 `[未记录] 当前仍在讨论中，未改动项目文件`。

### 随时落盘口令：「顾问记录」
- **适用场景**：在顾问线程中经过多轮追问才收敛出结论时，无需重走「顾问接棒」开场取证，Owner 只需发送「顾问记录」。
- **执行动作（严格不动代码与写锁）**：
  1. 提炼当前讨论已确认的结论（含三选一去向、关键证据或待拍板四要素），不抄写聊天原文；
  2. 写入 `docs/PROJECT_RESEARCH.md`（同步更新「接棒摘要」并在 `<!-- loki:pin-end -->` 下方追加条目）；若当前尚无明确结论、无法落盘，须直接说明缺口并输出 `[未记录] 尚无收敛结论，未改动项目文件`；
  3. 完成写入后，固定回复 `[已记录] docs/PROJECT_RESEARCH.md（接棒摘要已更新，未改代码与写锁）`，并给出一行可直接发往主控线程的「同步主控」提示词。

---

## 四、口令 3：「同步主控」（结论回流与时间线收口 SOP）

1. **回读裁决与拍板**：读取 `docs/PROJECT_RESEARCH.md` 最新顾问结论、Owner 的拍板意见与 `docs/DECISIONS_PENDING.md`。
2. **落盘决策账本**：
   - 若对应待拍板收件箱条目，执行 `loki decide <ID>=<结论> --note "<原因>"`（或 `loki decide --all-recommended`），自动追加至 `docs/PROJECT_DECISIONS.md` 并移出待拍板列表；
   - 若为顾问裁决或新增共识，同步补记 `docs/PROJECT_DECISIONS.md` 与 `docs/PROJECT_RESEARCH.md`「接棒摘要」，并刷新 `docs/PROJECT_CURRENT.md`。
3. **裁定分支时间线去向**：
   - **可继续收口**：核对或补完隔离 worktree 改动与离线测试后，执行 `loki weave <task_id>`（先验后织，自动清理 worktree/分支、清零熔断计数并释放写锁）；
   - **路线废弃/需重开**：执行 `loki prune <task_id>` 一键零痕迹剪枝，随后按新方案重新 `loki dispatch` 开启新时间线。
4. **收口验证**：运行 `loki status` 与 `loki verify --fast`，确认主分支净室且战情无残留告警。

---

## 五、常用命令速查

| 命令 | 作用 |
|---|---|
| `loki status [--json]` | 2 秒一屏战情（分支、写锁、时间线、待拍板红灯、熔断、交接新鲜度） |
| `loki verify --fast \| --full [--json]` | 只读核验（`--fast` <200ms 极速检查；`--full` 并发跑全部项目插件） |
| `loki init [--name <proj>]` | 在新仓库生成 `.loki/project.json`、5 张标准文档、极简 `AGENTS.md`（不覆盖已有）并安全追加 `.gitignore` |
| `loki dispatch <id> --goal "..." --files a.py:1-60 --test-cmd "..." --assert "..."` | 加写锁 + 建隔离 worktree + 打包最小施工胶囊 + 自动派单或单行降级 |
| `loki poll <conversation_id> [--timeout 5] [--json]` | 轮询本机 ConversationService `GetConversation`，查看子会话 `run_state` 与 `summary` |
| `loki fail <id> --reason "..." [--conflict]` | 记录失败轮次；满 2 轮或 `--conflict` 立即熔断释放写锁并输出顾问提示词 |
| `loki weave <id> [--verify-mode fast\|full] [--skip-verify]` | 验收通过后将 `loki/<id>` 织回主分支，清理现场并释放写锁 |
| `loki prune <id>` | 强制删除 worktree、分支与回滚标并释放写锁，主分支零痕迹 |
| `loki archive [--dry-run] [--limit 150] [--max-bytes 20480]` | 超限热账本（行数或字节双阈值，支持区块范围）条目追加至 `docs/archive/YYYY-MM/` |
| `loki decide [--list \| P01=采纳 \| --all-recommended]` | 查看或批量拍板 `DECISIONS_PENDING.md` 并追加入 `PROJECT_DECISIONS.md` |
| `loki lock status \| acquire \| release [--force]` | 查看或手动管理 `.loki/write_lock.json` 物理写锁 |

---

## 六、自动派单（ConversationService）与单行降级说明

- **自动派单触发条件**：仅当同时满足以下条件时，`loki dispatch` 才会调用本机服务：
  1. 未传 `--no-auto` 且 `.loki/project.json` 中 `dispatch.auto_conversation_service` 为 `true`；
  2. 环境变量 `ANTIGRAVITY_LS_ADDRESS`、`ANTIGRAVITY_CSRF_TOKEN` 与 `ANTIGRAVITY_PROJECT_ID` **三者齐全且均非空**（缺少 `ANTIGRAVITY_PROJECT_ID` 或另两项任一，即干净降级为 `fallback_prompt`，不发起请求）。
- **调用与轮询方式**：使用 Python 标准库 `urllib.request` 直连（禁用代理）发送 `POST http://$ANTIGRAVITY_LS_ADDRESS/product.v1.ConversationService/CreateConversation` 派单，并以 `loki poll <conversation_id>` 调用 `GetConversation` 轮询 `run_state` 与 `summary`，**绝不扫描或探测未授权端口**。
- **零换行单行降级**：环境变量缺失、显式 `--no-auto` 或任意网络/沙箱异常时，立即无感降级为 `mode="fallback_prompt"`，输出**零换行单行可复制提示词**（含 `task_id`、分支、worktree 路径、白名单、胶囊路径、离线测试命令与沙箱护栏），Owner 或主控一键粘贴即可派单。
