# PROJECT_DECISIONS（决策台账）

<!-- loki:pin-end -->

### 2026-12-15 | D01 | 纯标准库 + ~900 行内核 + 80/20 分层
- **结论**：通用内核全部使用 Python 3 标准库实现并控制在 ~900 行以内；项目差异仅通过 `.loki/project.json` 与可选只读 `.loki/checks.py` 注入。
- **原因**：保证任意项目零安装成本即插即用，避免工具本身演化成重型框架。

### 2026-12-15 | D02 | 物理写锁与运行时文件全入 `.gitignore`
- **结论**：`.loki/write_lock.json`、`.loki/worktrees/`、`.loki/runtime/` 默认忽略；仅 `.loki/project.json` 与 `.loki/checks.py` 入库。
- **原因**：防止锁文件、临时工作树和胶囊状态污染目标项目 Git 历史。
