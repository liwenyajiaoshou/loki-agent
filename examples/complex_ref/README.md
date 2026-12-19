# `complex_ref`：复杂业务项目 20% 插槽接入范例

本目录是一个**完全独立、零外部依赖**的参考范例，展示复杂业务仓库如何仅通过 Loki 的 **20% 项目插槽**（`.loki/project.json` + 只读 `.loki/checks.py`）接入多 Agent 协作、时间线隔离与只读核验体系，而无需修改 Loki 80% 通用内核。

## 80/20 接入方式

1. **80% 通用内核（零改代码）**：写锁防撞车、150 行热账本冷热归档、`DECISIONS_PENDING` 批量拍板、`git worktree` 时间线 `dispatch / weave / prune`、两轮熔断与交接新鲜度检测全部由 `loki` 统一提供。
2. **20% 项目插槽（仅 2 个文件）**：
   - `.loki/project.json`：声明项目名、主分支、账本路径、测试命令与 `"checks_module": ".loki/checks.py"`。
   - `.loki/checks.py`：提供业务侧**纯只读**检查函数（零写盘、零外网、零读密钥明文），按 `tier="fast"`（<200ms 规则核验）与 `tier="full"`（运行态与受限边界核验）分层执行。

## 强制三层状态与诚实披露口径

每条核验结果与最终汇总均严格区分三个维度，严禁把“没权限看”或“缺本地忽略文件”伪装成“已就绪”：

| `evidence_state` | `exists` | `valid` | `business_success` | 业务含义（范例对应检查） |
|---|---|---|---|---|
| `OK` | `true` | `true` | `true` | 规则基线与证据完备且校验通过（`rule_files_baseline`） |
| `MISSING_EVIDENCE` | `false` | `false` | `false` | 缺本机 `.gitignore` 忽略的运行数据，诚实报缺口（`local_runtime_evidence`） |
| `SANDBOX_OUT_OF_SCOPE` | `"UNKNOWN"` | `"UNKNOWN"` | `"UNKNOWN"` | 外部源/受限目录在当前沙箱不可达，诚实报 `UNKNOWN`（`external_restricted_source`） |
| `STALE` | `true` | `true` | `false` | 交接基线落后于主分支 `HEAD` 或写锁超时过期 |
| `FAILED` | `true` | `false` | `false` | 证据存在但格式损坏或业务断言失败 |

## 本地快速演练

将本目录复制到任意临时 Git 仓库并补齐标准文档后即可演练：

```bash
loki init --name complex_ref
loki verify --fast --json   # 仅跑内核 + fast 规则文件核验 → OK
loki verify --full --json   # 同时演示 OK + MISSING_EVIDENCE + SANDBOX_OUT_OF_SCOPE
```

环境变量调参（全部只读，离线可用）：
- `COMPLEX_REF_RUNTIME_DIR`：自定义本地运行证据目录（默认 `<repo>/.local_state` 下查找 `daily_evidence.json`）。
- `COMPLEX_REF_RESTRICTED_DIR`：指定受限/外部目录路径（默认未挂载，直接报 `SANDBOX_OUT_OF_SCOPE`；指向仓库外路径同样报 `SANDBOX_OUT_OF_SCOPE`）。
