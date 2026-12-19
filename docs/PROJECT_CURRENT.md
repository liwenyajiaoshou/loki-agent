# PROJECT_CURRENT（当前状态）

- `handoff_head`: `BOOTSTRAP`
- `updated_at`: `2026-12-19`
- `phase`: `v0.1.1 公开版本基线（可直接使用 ./install.sh 安装）`

<!-- loki:pin-end -->

### 2026-12-19 v0.1.1 公开版本发布
- **通用内核（896 行纯 Python 3 标准库，零第三方依赖）**：`plugin_api.py`、`lock.py`、`memory.py`、`verify.py`、`timeline.py`、`dispatch.py`、`cli.py`。
- **接入与文档**：提供 `templates/`、`skills/loki-controller/SKILL.md`、`examples/complex_ref/`、`bin/loki`、`install.sh` 与 MIT `LICENSE`。
- **主要特性**：
  - `loki init` 安全追加 `.gitignore` 运行目录并在缺失时生成极简 `AGENTS.md`（不覆盖已有文件）；`loki weave` 合并前强制校验主仓洁净。
  - `dispatch.default_model` 默认设为 `"default"`，缺 `ANTIGRAVITY_LS_ADDRESS` / `ANTIGRAVITY_CSRF_TOKEN` / `ANTIGRAVITY_PROJECT_ID` 任一项即无感降级为单行复制提示词；支持 `loki poll <conversation_id>` 查询运行状态。
  - `skills/loki-controller/SKILL.md` 声明 `.loki/project.json` 跨仓防冲突让位规则。
  - `memory.py` 支持 `archive_order`（`oldest_first` / `newest_first`）冷热自动归档。
- **验证状态**：离线端到端测试 **24/24 全绿**；内核总行数 ≤ 900 行。
