# PROJECT_COLLABORATION（协作约定）

> 本项目已接入 **Loki** 多 Agent 协作与时间线调度内核（80% 通用内核 + 20% 项目插槽）。
> 置顶规则保留在 `<!-- loki:pin-end -->` 之前，以下内容超 150 行时由 `loki archive` 自动冷归档。

<!-- loki:pin-end -->

## 角色分工

- **Owner**：拍板架构取舍与核心接口，审批对外/跨仓敏感动作。
- **主控（Controller）**：架构统筹、分批派单、独立验收、维护四张热账本与时间线 `weave` / `prune`。
- **执行工兵（Executor）**：在隔离 `git worktree` 中按施工胶囊单写实现并跑离线测试，不直接改动主分支。
- **独立顾问（Advisor）**：连续 2 轮失败或架构分歧触发熔断后，只读核查现场并输出收敛结论，不直接改主分支。

## 协作红线

1. **单写隔离**：写入改动必须通过 `loki dispatch` 在独立 worktree 分支进行，严禁越界修改外部目录。
2. **先验后织**：验收通过后再 `loki weave` 织回主分支；不可行即 `loki prune` 零痕迹剪枝。
3. **只读核验与诚实披露**：`loki verify` 零写盘、零外网；缺本地证据标 `MISSING_EVIDENCE`，越出沙箱标 `SANDBOX_OUT_OF_SCOPE`（`UNKNOWN`），严禁猜测就绪。
4. **账本瘦身**：四张热账本保持 ≤150 行，超限执行 `loki archive` 滚入 `docs/archive/YYYY-MM/`。
5. **净室纪律**：收口前运行 `git status -s` 确认无临时垃圾；`.loki/write_lock.json`、`.loki/worktrees/`、`.loki/runtime/` 保持在 `.gitignore` 中。
