# XHUB-LOG-UI-A v2｜服务端日志能力与页面权限统一（已接受）

- 类型：UX + 权限边界
- 目标分支：`xhub-qiniu`
- 关联后端：Proposal #4 / Issue #5 / PR #6
- 关联实现：PR #9（扩展为前后端协作变更）
- 状态：`accepted`
- 决策日期：2026-12-25
- 决策人：老 Qin
- 决策记录：用户选择方案 A，原文为 `A`，同意新增服务端 `GET /spend/logs/access`，由服务端统一返回日志访问能力，前端据此统一菜单、路由和团队筛选。

## 1. 背景

v1.96.5 已完成后端请求日志读取隔离，但 Dashboard 仍存在两个前端问题：

1. 菜单隐藏不等于路由禁止，普通用户可以手工输入 `/ui/logs/` 进入日志页面；
2. 日志筛选逻辑可能无条件请求全量团队接口，普通用户收到 `/team/list` 或 `/v2/team/list` 的 401，并产生重复控制台错误。

后端 API 仍是最终安全边界。本 Proposal v2 增加只读能力接口，但不放宽任何日志数据 API 的权限；能力接口与日志查询均在服务端重新解析认证身份。

## 2. 目标

- 无日志页面权限时，访问 `/ui/logs/` 进入无权限状态，不加载日志表格和日志 API；
- 有本人日志权限的 Internal User / Internal User Viewer 可以进入页面，后端继续只返回本人日志；
- Team Admin 或具备 `/spend/logs` 权限的成员可以进入页面，团队范围由后端授权决定；
- 日志页面不再向普通用户请求全量团队列表；
- 管理员仍可使用团队筛选；
- 前端权限失败 fail-closed，不以客户端 `user_id` 或 `team_id` 扩大范围。

## 3. 非目标

- 不修改现有日志数据接口的授权范围和查询契约；
- 不接受客户端提交的 `permitted_team_ids` 作为授权依据；
- 不改变 Proxy Admin / Proxy Admin Viewer 的全局读取能力；
- 不处理 `/health/readiness/details`、`/health/license`、`/api/plugins` 的全局初始化问题；
- 不改日志写入、计费、推理、数据库结构或迁移。

## 4. 服务端能力接口契约

新增只读接口：

```http
GET /spend/logs/access
```

响应：

```json
{
  "can_view_logs": true,
  "can_view_own_logs": true,
  "can_view_team_logs": false,
  "is_global_admin": false,
  "permitted_team_ids": []
}
```

规则：

- `Proxy Admin` / `Proxy Admin Viewer`：`is_global_admin=true`，`permitted_team_ids=null`；
- `Internal User` / `Internal User Viewer`：至少允许本人日志；团队权限由 Team Admin 或 `/spend/logs` 权限解析；
- `Org Admin` 不因组织角色自动获得团队日志权限；
- 缺失身份、缺失角色、未知角色、权限解析异常：返回 `403`；
- `[]` 表示没有额外团队授权，`null` 仅表示平台管理员全局范围；
- 前端仅消费能力结果，后端日志查询仍独立重新计算授权范围。

## 5. 方案对比

### A（推荐）：页面守卫 + 日志页条件化团队查询

- `/ui/logs` 页面根据已解析角色/页面权限决定渲染；
- 无权限显示无权限页并阻止日志 Query；
- 普通用户不调用全量团队 Query；
- 管理员保留团队筛选。

优点：范围小、可独立回滚、直接解决 URL 绕过体验和日志页 401 噪声。

### B：仅隐藏菜单

优点：改动最小。

缺点：不能阻止手工访问 URL，也不能解决全量团队请求。弃用。

### C：前端完全不做守卫，只依赖后端

优点：实现最简单。

缺点：无权限页面仍加载，用户体验差，持续产生无效请求。后端安全仍在，但不满足本次问题目标。弃用。

## 6. 交互与数据流

```text
用户访问 /ui/logs/
        |
        v
解析全局角色 / 页面权限
        |
  +-----+------+
  |            |
无权限       有权限
  |            |
403/无权限页  渲染 SpendLogsTable
               |
               +--> 管理员：可加载团队筛选
               |
               +--> 普通用户：不加载全量团队
               |
               +--> /spend/logs/ui 仍由后端做最终 scope
```

## 7. 影响范围

预计修改：

- `ui/litellm-dashboard/src/app/(dashboard)/logs/page.tsx`
- `ui/litellm-dashboard/src/components/view_logs/log_filter_logic.tsx`
- 必要时最小修改 `ui/litellm-dashboard/src/components/leftnav.tsx` 的复用权限判断
- 对应前端测试文件（若现有测试结构覆盖这些组件）

不预期修改后端 Python、API、数据库和发布版本源。

## 8. 验收标准

### Given/When/Then

- Given 普通用户没有 logs 页面权限，When 访问 `/ui/logs/`，Then 显示无权限状态，且不发起 `/spend/logs/ui`、`/spend/logs/v2` 或全量团队请求。
- Given Internal User 有本人日志页面权限，When 访问 `/ui/logs/`，Then 页面正常加载，日志请求不携带可扩大范围的客户端筛选，后端返回本人范围。
- Given Team Admin 或日志权限成员，When 访问 `/ui/logs/`，Then 页面正常加载，团队筛选按允许范围工作，后端返回本人及授权团队范围。
- Given Proxy Admin，When 访问 `/ui/logs/`，Then 保持现有全局日志能力和团队筛选。
- Given 普通用户打开其他 Dashboard 页面，When 日志页未打开，Then 不因日志筛选逻辑触发全量团队请求。

## 9. 风险与回滚

- 角色字段与页面配置不一致可能误挡合法用户：保留后端作为最终边界，优先采用已有 `getVisibleMenuGroups` 同源权限判断；发生误挡时回滚页面守卫提交。
- 复用团队 Query 可能影响其他页面：只在日志筛选逻辑内条件化，不改全局团队 Hook 行为。
- 前端守卫失效不构成后端越权：所有日志 API 继续依赖 v1.96.5 后端 scope。

回滚：回退本 PR 的前端提交，不需要数据库恢复或 API 回滚。

## 10. PR #9 实现记录

- PR：`#9`，`fix/xhub-log-ui-guard` → `xhub-qiniu`
- 实现文件：`ui/litellm-dashboard/src/app/(dashboard)/logs/page.tsx`、`ui/litellm-dashboard/src/app/(dashboard)/logs/page.test.tsx`、`ui/litellm-dashboard/src/components/view_logs/log_filter_logic.tsx`、`ui/litellm-dashboard/src/components/view_logs/log_filter_logic.test.tsx`
- 路由守卫：Proxy Admin / Proxy Admin Viewer 直接允许；Internal User / Internal Viewer 只有在 UI 配置包含 `logs` 时允许；权限信息缺失时拒绝并不渲染日志表格。
- 团队查询：只有 Proxy Admin / Proxy Admin Viewer 执行 `fetchAllTeams`；普通用户不请求全量团队。
- 后端授权：保持 v1.96.5 的服务端 scope，前端不以 `user_id` 或 `team_id` 扩大范围。

## 11. 发布与验证

- [x] 新建独立前端 PR #9，关联 Issue #8 和 Proposal #7；
- [x] 运行日志筛选、能力接口和页面守卫定向测试：前端 43 passed；后端测试因当前 Python 环境缺少 pytest 未执行；
- [ ] 运行完整前端类型检查（当前仓库既有测试类型错误和缺失静态资源错误；本次 `tsc --noEmit` 仍失败）；
- [ ] 使用普通用户、Team Admin、Proxy Admin 三类账号手工验证 URL、菜单和网络请求；
- [ ] 发布后观察 401 数量、日志 API 403/200 比例和页面错误；
- 不在此 PR 中提交、推送、合并或打 Tag，除非另行确认。
