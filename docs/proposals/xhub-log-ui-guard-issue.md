# XHUB-LOG-UI-001｜统一服务端日志能力与页面访问范围

- 类型：bug / UX / 权限边界
- 目标分支：`xhub-qiniu`
- 关联 Proposal：`xhub-log-ui-guard-proposal.md`（XHUB-LOG-UI-A v1，accepted）
- 关联后端：Proposal #4 / Issue #5 / PR #6
- 关联前端：PR #9（扩展为前后端协作变更）
- 状态：accepted，方案 A v2 实现中
- 决策日期：2026-12-25

## 背景与证据

v1.96.5 后端已统一请求日志读取 scope，但 Dashboard 仍存在：

- 左侧菜单不显示 logs 时，手工访问 `/ui/logs/` 仍会渲染日志页面；
- `log_filter_logic.tsx` 可能无条件调用 `fetchAllTeams(accessToken)`；
- 普通用户因此收到 `/team/list`、`/v2/team/list` 401，并产生重复控制台错误。

## 目标

1. 新增 `GET /spend/logs/access`，由服务端返回当前认证主体的日志访问能力；
2. `/ui/logs/` 使用服务端能力判断页面准入；
2. 无权限时 fail-closed，不渲染 `SpendLogsTable`，不发起日志和全量团队请求；
3. 普通用户日志页不调用全量团队列表；
4. 管理员/具备团队筛选能力的用户保留团队筛选；
5. 前端不把客户端 user/team 参数当授权依据；
6. 保持 v1.96.5 后端 API 授权不变。

## 非目标

- 不修改现有 `/spend/logs/*` 数据查询授权范围；
- 不将前端能力响应当作后端日志查询授权；
- 不改健康、License、Plugin 全局请求策略；
- 不改 Proxy Admin 的全局能力；
- 不改数据库、日志写入或版本源。

## 实现范围

候选文件：

```text
ui/litellm-dashboard/src/app/(dashboard)/logs/page.tsx
ui/litellm-dashboard/src/components/view_logs/log_filter_logic.tsx
ui/litellm-dashboard/src/components/leftnav.tsx（仅在必须复用权限判断时）
```

实现要求：

- 路由页复用现有角色/页面可见性判断，不能另造一套宽松规则；
- 权限信息缺失或解析异常时显示无权限状态；
- 日志 Query 的 `enabled` 依赖权限状态；
- 普通用户不执行 `allTeamsQueryOptions`；
- 管理员团队筛选行为不变；
- 不删除后端返回的 scope 约束，也不使用客户端筛选扩大权限。

## 验收标准

- [ ] 无权限用户手工访问 `/ui/logs/` 显示无权限状态；
- [ ] 无权限用户不发起 `/spend/logs/ui`、`/spend/logs/v2`、`/team/list`、`/v2/team/list`；
- [ ] Internal User / Viewer 有页面权限时可加载本人日志；
- [ ] Team Admin / `/spend/logs` 成员可加载本人及授权团队日志；
- [ ] Proxy Admin / Viewer 行为保持不变；
- [ ] 普通用户不再因日志页面请求全量团队接口；
- [x] 前端日志定向测试通过：43 passed；
- [ ] 全量 TypeScript 检查和构建通过（当前仓库既有类型错误，`tsc --noEmit` 仍失败）；
- [ ] 手工网络面板验证关键接口状态和请求数量；
- [ ] `git diff --check` 通过；
- [ ] 不包含 token、Cookie、临时抓取数据、构建产物或 unrelated leftover。

## 风险与回滚

风险：页面权限配置与服务端角色不一致，可能导致合法用户看不到入口。处理：复用现有菜单权限源，后端继续作为最终边界。

回滚：回退本 Issue 对应的前端提交；无需数据库恢复，不回滚 v1.96.5 后端日志隔离。

## PR #9 实现记录

- PR：`#9`，`fix/xhub-log-ui-guard` → `xhub-qiniu`
- 实现提交：`742e039120d27159c79a91f5c23253093db8477a`，已推送到 `fix/xhub-log-ui-guard`
- 已修改：`logs/page.tsx`、`view_logs/log_filter_logic.tsx`
- 路由守卫：Proxy Admin / Proxy Admin Viewer 直接允许；Internal User / Internal Viewer 仅当 `enabled_ui_pages_internal_users` 包含 `logs` 时允许；缺失权限信息默认拒绝。
- 团队查询：仅 Proxy Admin / Proxy Admin Viewer 调用 `fetchAllTeams`；普通用户不再请求全量团队。
- 后端授权：保持 v1.96.5 的服务端 scope，不以客户端参数扩权。

## 完成定义

Proposal accepted、实现 PR 创建并关联本 Issue 后，才开始修改代码。代码完成后必须通过定向前端测试、类型检查/构建检查和三类角色手工验收；提交、推送、合并和发布均需另行确认。
