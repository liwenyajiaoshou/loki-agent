# AGENTS.md

本项目已接入 **Loki（洛基）** 多 Agent 协作与时间线内核，配置见 `.loki/project.json`。

## 接棒与协作最小入口

1. **首步只读自检**：任何新线程接棒或开始施工前，先在仓库根目录运行：
   - `loki status`（查看分支/写锁/时间线/待拍板红灯/熔断/交接新鲜度）
   - `loki verify --fast`（核验三层诚实状态；缺本机忽略数据报 `MISSING_EVIDENCE`，越界报 `SANDBOX_OUT_OF_SCOPE`，严禁猜测就绪）
2. **四张热账本 + 待拍板收件箱**（均由 `loki archive` 保持 ≤150 行）：
   - `docs/PROJECT_CURRENT.md`（当前阶段与 `handoff_head` 锚点）
   - `docs/DECISIONS_PENDING.md`（待 Owner 拍板事项）
   - `docs/PROJECT_RESEARCH.md`（顶部「接棒摘要」与顾问结论）
   - `docs/PROJECT_COLLABORATION.md` & `docs/PROJECT_DECISIONS.md`（协作边界与已拍板决策）
3. **单写隔离纪律**：写操作通过 `loki dispatch` 开启隔离 worktree 与物理写锁，验收通过后由 `loki weave` 织回主分支，失败 2 轮或架构分歧执行 `loki fail` 触发熔断交由顾问只读裁决。
