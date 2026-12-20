# 回迁 LiteLLM v1.108.0–v1.108.33 网关优化和安全更新至 XHub v1.96.2

## 背景与范围
目标分支 `xhub-qiniu`，基线 `v1.96.2` (`07e82ed788`)；逐项核对 LiteLLM `v1.108.0`–`v1.108.33` 最终有效的网关优化、安全更新及其依赖，保留 XHub 多租户权限模型和 Gateway/Backend 分离部署。不整体覆盖上游、不改冻结分支及无关 UI/模型目录。

## 分批实施
1. Auth/RBAC、Credential、Cache、Pass Through 与安全隔离。
2. Router、HTTP 客户端、Streaming、断连、重试、冷却。
3. Spend、PostgreSQL、Redis、限流、预算与费用归属。
4. 运行时依赖、MCP 网关、可观测性及性能验证。

每个候选改动记录上游提交、最终行为、XHub 冲突、取舍、测试和回滚点。

## 验收标准
- 同名模型、凭据、缓存及费用归属不跨 Team；Master 管理权限不自动成为 Team 推理权限。
- 透传鉴权、Router 故障转移、流式断连、限流预算和账单对账通过。
- 单测/集成/安全检查和基线对照压测通过；未处理项不得标完成。

## 风险、依赖与回滚
P0/高风险；关联已获用户 `accepted` 的提案 `docs/proposals/xhub-gateway-backport-1.108.33.md`。创建关联 PR 后才开始源码开发；生产变更、数据库迁移另行审批。保留 `v1.96.2` 镜像与配置作为回滚基线。禁止将密钥或敏感生产数据放入 Issue/PR。
