# XHub 网关回迁方案 A · v1.108.33 → v1.108.35

状态：accepted（2026-12-28）。决策人：老 Qin。决策原文："ACCEPT A，继续"。按方案 A 进入工件发布、实现 PR 建立和分批开发阶段。[本地 ISSUE](xhub-v10833-to-v10835-gateway-backport-issue.md)

## 依据与取舍

上游 BerriAI/litellm：669f44005e → 39b29fdb4c → dd0360afcf。[比较页](https://github.com/BerriAI/litellm/compare/v1.108.33...v1.108.35) 返回 ahead，53 条提交，其中 17 条合并记录不重复移植。70 个文件逐路径比对 XHub 4f0471a92d：37 个同路径内容不同，33 个同路径不存在（含 25 个测试路径）；无同路径同内容。路径差异不等于缺少行为。按最终净差异组合移植，避免引入后续已修正的中间行为。历史 1.108.0–33 清单不作本次来源。

A（推荐）：按行为适配旧路径，成本中等，保留 XHub 约束，可独立回滚。B：整体合并 LTS，牵涉无关历史与权限定制，冲突成本高。C：只补身份与日志，成本低但遗漏模型、构建与性能目标。

## 非合并提交清单（短 SHA，含配套测试）

1. **身份，优先适配** `6f119de754`。auth_checks.py:1595 仍以邮箱不区分大小写查询；上游 grants.py 同路径缺失。沿 JWT/SSO → auth_checks → user_repository/内部用户管理适配验证状态、精确匹配和条件绑定。保留 ID 优先与角色边界。先在测试库检查重复邮箱及 IdP 声明兼容性；禁止自动合并账号。风险是历史邮箱登录行为改变。
2. **日志与错误，整体适配** `3eaeb65f32 5bcbb0f5b4 9f03431c17 776b43eb96 61239ce470 2dcc00d9ae 4fb54a8798 6491f50881 c0d71ab18c 61a8f38fb8 f2d39c685c 03234e6f1d 8c4fea01c3`。Provider 错误 → 共享过滤 → 回调、Spend 请求体/错误、OTel v1/v2 → 已授权 UI。新 helper 与 openai_error_payload 同路径缺失；UI 实际为 view_logs/LogDetailsDrawer/LogDetailContent.tsx。不单独引入错误透传；限制字段、过滤嵌套 JSON/列表，保留未知模型失败行，不放宽 #12。用合成标记核验所有出口与计费条数，比较序列化耗时、载荷大小。
3. **Claude Code，适配最终规则** `c8d81ec866 d60cf34fb9 567cc1e554 40b48c9a26 44a7def421 8302f03dc8 1a721c711e d060e7e7ae 7ecb08f674 c5a8588436 0b37ea436b`。/v1/messages → Anthropic common_utils、guardrail_translation → 现有转换路径。按 .35 最终规则识别计费头，正文继续检查，保持块顺序与缓存属性。验证字符串、数组、多块和异常输入；不引入整个缺失的 pass_through/adapters 模块，不开启新权限。
4. **模型能力，适配** `95ea251968`。Gemini/Vertex、Google GenAI、prompt_templates/factory 按目录标志判断工具调用 ID、惩罚参数、thinking level、思考签名、v1alpha、JSON Schema。XHub 模型 JSON 未检出 gemini_uses_thinking_level；须验证显式 false、别名、无标志旧逻辑和两种 Provider 的请求快照。区间未更新模型价格目录，不虚构新模型或扩展团队白名单。
5. **性能，条件项** `7906652313 9938a4a3ea`：上游在汇总事务首句用 SET LOCAL，目标是减少 RDS Proxy 连接固定。当前缺 model_usage_rollup、rollup_lock_timeout，spend_log_tool_index 未检出相应锁设置。`cd00c7b377`：Shadow Eval 快照排除上传文件，当前无同名模块。默认不移植；若发现等效调用点，再验证事务结束重置、连接复用、上传 RSS 与文件生命周期。无对应路径则记录 N/A，不新增汇总或评估服务。
6. **构建与依赖，分开验证** `fb0d519e5f` Wolfi 基础镜像刷新（glibc 2.44-r39）；`3c766fa6cf` sqlparse 目标 0.6.1，XHub uv.lock 为 0.5.5，不是上游 0.6.0，先解析依赖并回归 SQL 解析，不整份替换锁。`1b5bc8fd28 f306a4003b` PgBouncer 最终 1.26.2，现有 Dockerfile 未检出，默认不新增。`e423004034` 独立 UI nginx 1.31.11 / busybox 1.37.0-r35，现为 1.27-alpine；Compose 使用根 Dockerfile，独立 UI 如实际交付则另测构建与静态路由。检查镜像摘要、组件清单和扫描差异，不将版本更新直接认定为已修复特定 CVE。
7. **排除版本提交** `e801445657 4ca804976c`，不覆盖 XHub 发布源。

## 实施、观察和恢复

审批后从核验过的远端基线建立工件分支及关联 PR，先补回归，再按身份、日志、Claude、Gemini、构建独立提交。性能条件项先复核。无计划 DB schema 变更；遇到新配置默认值、额外数据迁移或依赖冲突先停审。运行 compileall、diff --check、定向 pytest、相关前端测试、构建和扫描；同规格、同并发、同输入比较三轮基线与候选，记录 p95/p99、RSS、错误率和账单完整性。不得用静态对比替代运行验收。

单独获批后测试环境 → 5% → 25% → 全量，每阶段至少 30 分钟并覆盖关键业务样本。建议连续 10 分钟 p95 高于基线 10%、5xx 增加 0.5 个百分点或登录失败率增加 1 个百分点即暂停。误绑、敏感字段外泄、越权或丢账立即停止放量。值班 SRE 切回上一批准镜像，按批逆序回退；身份负责人复核新增绑定，日志负责人隔离异常记录并按策略处置，账务按请求 ID 对账。镜像回滚不能撤销已写入的数据。

决策请求：是否接受 A 及条件项边界？实施前确认独立 UI 是否发版、IdP 声明覆盖率及灰度负责人。未审批不创建远端工件、不修改实现。
