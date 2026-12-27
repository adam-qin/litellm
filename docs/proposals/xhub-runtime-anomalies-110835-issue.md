# 修复 XHub v1.108.35 路由元数据、延迟统计及 Vault 与分组重复告警

状态：open；P1；关联 xhub-runtime-anomalies-110835-proposal.md（Review A v2，accepted）。基线 v1.108.35-xhub，d56f2b6c2b。

2026-12-27，老 Qin：“ACCEPT A，按 Review 意见修复”。仅确认 Review A，不是旧版默认开启 Vault 的方案。已有本地草稿未通过评审，等待关联 PR 后修订。

## 证据与影响

12:48 的 /v1/responses 记录中可见 HTTP 200，同时 custom_openai/gpt-6.2-sol 查表失败（router.py:8870、10284），可能漏检部署上下文上限。redis_cache.py:749 两次记录 latency 含 timedelta，导致统计未写入。10:46 的 Vault DB 重载重复打印授权拒绝和堆栈（proxy_server.py:6476、6481），另有 5 组共 8 个模型名重复告警。尚未确认各 Pod 环境及同步后模型清单，不能认定全部为误报。

## 验收

1. 自定义模型明确缺失映射时使用部署元数据，超限仍拒绝；其他 Provider、内部解析故障和缺失部署不被当作映射缺失。已知模型无跨部署元数据污染。
2. 同步与异步、Chat 与 Responses 同口径；覆盖对象和字典、流式、零或缺失用量、TPM/RPM、混合部署选择。缓存为数值，单写和 pipeline 可序列化，未知对象不得字符串化。
3. Vault 仍要求原授权或明确启用；未设置、空、误拼均不放开。保存拒绝返回 403、不落库、状态恢复；重载连续拒绝只告警一次，恢复后再次拒绝重新告警。无原始异常、凭据或营销文案；真实故障可诊断。
4. 延迟加载的分组正常生效；同步后持续缺失、恢复再缺失和静态配置均有告警，重复轮询不刷屏；无效策略和重复分组仍拒绝。
5. 先补失败测试，再跑相关 pytest、compileall、git diff --check；对照基线单独记录 moderation 测试失败。排除 tokenizer 产物。

## 边界与恢复

只涉及 Proxy、Router、延迟统计及相关测试。无数据库迁移，不修改生产配置、密钥交付、计费或团队隔离。阻塞：工件提交与推送确认、关联 Issue 和 PR。异常时停止灰度并恢复原镜像，核验 Vault 和路由；详见提案。
