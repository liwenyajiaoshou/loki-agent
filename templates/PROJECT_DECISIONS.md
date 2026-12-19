# PROJECT_DECISIONS（决策台账）

> 仅记录已拍板并生效的长期决策；待拍板条目请先登记在 `docs/DECISIONS_PENDING.md`，拍板后由 `loki decide` 自动追加入本表。

<!-- loki:pin-end -->

### 初始化 | D00 | 接入 Loki 轻量协作基线
- **结论**：采用 `.loki/project.json` + 四张热账本（≤150 行）+ `git worktree` 时间线单写隔离。
- **原因**：低摩擦维持跨线程交接一致性与主分支净室。
