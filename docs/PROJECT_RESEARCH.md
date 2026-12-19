# PROJECT_RESEARCH（研究与顾问结论）

## 接棒摘要
- 当前为 Step 0 初始建仓阶段，暂无未闭环研究争议。
- 本机 Antigravity `ConversationService` 经官方文档确认为 `POST http://$ANTIGRAVITY_LS_ADDRESS/product.v1.ConversationService/CreateConversation`（需 `ANTIGRAVITY_LS_ADDRESS` 与 `ANTIGRAVITY_CSRF_TOKEN`），缺省或受沙箱拦截时统一无感降级为单行复制提示词。

<!-- loki:pin-end -->

### 2026-12-15 | R01 | ConversationService 接入与降级边界
- **结论**：仅在环境变量显式提供 `ANTIGRAVITY_LS_ADDRESS` 和 `ANTIGRAVITY_CSRF_TOKEN` 时尝试调用，绝不扫描或探测本机端口；任何异常直接回退到零换行单行复制提示词，确保离线与沙箱环境 100% 可用。
