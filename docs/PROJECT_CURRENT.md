# PROJECT_CURRENT（当前状态）

- `handoff_head`: `BOOTSTRAP`
- `updated_at`: `2026-12-29`
- `phase`: `v0.1.2 公开版本基线（双阈值与区块级热归档，27/27 离线全绿）`

<!-- loki:pin-end -->

### 2026-12-29 v0.1.2 双阈值与区块级热归档升级
- **行数 + UTF-8 字节双阈值**：新增 `hot_ledger_max_bytes`（默认 `20480`，即 20KB）与 `loki archive --max-bytes`；`loki verify --fast` 同步按行/KB 双检，防止少行长段落隐藏膨胀。
- **区块级热账本范围**：新增 `hot_ledger_sections`（如 `{"research": "## 接棒摘要"}`），仅核验与归档指定二级标题热区，完整保留顶部索引与下方参考长表。
- **同步与验证**：同步更新 `.loki/project.json`、`templates/project.json`、`examples/complex_ref/.loki/project.json`、`skills/loki-controller/SKILL.md` 与 `README.md`，新增 `tests/test_v012_dual_budget.py` 并统一 `__version__` 为 `0.1.2`；内核总行数 **900 行（≤ 900）** 纯标准库，离线测试 **27/27 全绿**。

### 2026-12-19 v0.1.1 公开版本发布
- **通用内核（896 行纯 Python 3 标准库，零第三方依赖）**：`plugin_api.py`、`lock.py`、`memory.py`、`verify.py`、`timeline.py`、`dispatch.py`、`cli.py`。
- **接入与文档**：提供 `templates/`、`skills/loki-controller/SKILL.md`、`examples/complex_ref/`、`bin/loki`、`install.sh` 与 MIT `LICENSE`。
- **主要特性**：
  - `loki init` 安全追加 `.gitignore` 运行目录并在缺失时生成极简 `AGENTS.md`（不覆盖已有文件）；`loki weave` 合并前强制校验主仓洁净。
  - `dispatch.default_model` 默认设为 `"default"`，缺 `ANTIGRAVITY_LS_ADDRESS` / `ANTIGRAVITY_CSRF_TOKEN` / `ANTIGRAVITY_PROJECT_ID` 任一项即无感降级为单行复制提示词；支持 `loki poll <conversation_id>` 查询运行状态。
  - `skills/loki-controller/SKILL.md` 声明 `.loki/project.json` 跨仓防冲突让位规则。
  - `memory.py` 支持 `archive_order`（`oldest_first` / `newest_first`）冷热自动归档。
- **验证状态**：离线端到端测试 **24/24 全绿**；内核总行数 ≤ 900 行。
