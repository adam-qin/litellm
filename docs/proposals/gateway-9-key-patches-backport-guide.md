# XHub v1.96.2 网关关键补丁回迁说明

## 1. 文档目的

本文整理 LiteLLM `v1.108.0`–`v1.108.33` 区间内，对 XHub 网关安全、租户隔离、透传和稳定性影响最大的 9 个关键补丁，说明其上游行为、XHub 当前状态、风险、回迁方式和验收要求。

本文是**回迁设计说明**，不是“已完成发布说明”。当前仅完成源码级差异核对和回迁方案整理，尚未将下述业务补丁移植到 XHub 源码。

## 2. 分析基线

| 项目 | 基线 |
|---|---|
| XHub 分支 | `xhub-qiniu` |
| XHub 版本 | `v1.96.2` |
| XHub 提交 | `07e82ed788271726421de66390d1e1f06681faaa` |
| 上游范围 | LiteLLM `v1.108.0` → `v1.108.33` |
| 上游起点 | `b48077ff9ef6b14dd3f188d020ee7f40e2c5ebca` |
| 上游终点 | `669f44005e52b6d6b863c638a96bf55140ff63bd` |
| 回迁策略 | 语义等价移植，不整体覆盖上游 |
| XHub 权限约束 | Organization → Team → User → Virtual Key；管理权限与推理权限分离 |

上游区间共包含约 2,634 个提交。网关 Python 文件中有 236 个文件发生变化，其中 XHub 与上游存在较大结构差异，不能直接批量 cherry-pick；必须按行为逐项移植并保留 XHub 定制逻辑。

## 3. 总体优先级

```text
P0：跨租户数据/凭据/账单泄露风险
  ├─ 普通响应缓存按调用方身份分区
  ├─ 透传按实际 serving route 鉴权
  └─ Team-owned deployment 不参与 proxy-wide credential 选择

P1：资源消耗、计费准确性和稳定性
  ├─ 认证失败不写 Spend Logs
  ├─ 超限/封禁 Key 在读取 body 前拒绝
  ├─ 凭证字段脱敏
  └─ 异步客户端按 event loop 生命周期隔离

P2：安全增强与运维治理
  └─ 客户端 credential 文档必须显式 opt-in
```

## 4. 九个关键补丁

### 4.1 `534b7159` / #57168：普通响应缓存按调用方身份分区

**上游主题：** `fix(proxy): partition exact response cache by caller identity`

#### 上游解决的问题

普通 exact response cache 如果只按模型、消息和请求参数生成 key，则不同 Team 使用同名模型、发送相同 prompt 时可能命中同一缓存。缓存响应可能携带错误 Team 的模型结果、工具输出或租户上下文，形成跨租户数据泄露。

上游引入“服务端预先写入 cache partition，再由缓存层统一加分区”的机制：

1. Proxy 根据已验证的调用身份生成分区标识；
2. 分区标识写入服务端控制的 metadata；
3. exact cache 读写统一读取该分区；
4. 语义缓存继续走其自身的租户范围逻辑；
5. 没有可信分区的请求可以不缓存或保持旧兼容行为，避免客户端伪造分区。

#### XHub 当前状态

XHub `caching.py` 中只有 semantic cache 使用：

```text
user_api_key
user_api_key_team_id
user_api_key_org_id
```

普通 exact cache 仍主要由 model、messages 和其他请求参数组成，没有统一的 Team/Key 分区。当前生产配置中的 `cache: true` 属于该风险路径。

#### XHub 风险

同名 Team-owned 模型在相同 prompt 下可能出现：

```text
Team A → deployment A → 写入缓存
Team B → 同名模型 → 命中缓存 A
```

这不仅影响返回内容，也可能影响 provider、工具调用、费用显示和调试结果。

#### 回迁建议

采用 XHub 可信上下文，不直接复制上游所有 metadata 逻辑：

- 只使用服务端认证产生的 `litellm_metadata.user_api_key_auth`、`user_api_key_team_id` 和可信 Key hash；
- 不信任客户端 `metadata.user_api_key_team_id`；
- 对 Team-owned deployment 至少按 `team_id` 分区；
- 对无 Team context 的 Proxy Admin 请求，按明确的 global/admin 分区处理，禁止与 Team 分区混用；
- 对无法确定可信身份的请求，建议禁用 exact cache，而不是进入公共分区；
- 预设 `cache_key` 也必须经过分区包装，不能绕过隔离。

#### 验收

- Team A 和 Team B 使用同名模型、相同 prompt，缓存 key 不同；
- 同一 Team 的不同 Key 是否共享缓存，必须按产品策略明确并测试；
- 客户端伪造 `metadata.user_api_key_team_id` 不影响分区；
- cache hit、cache miss、流式缓存和 embeddings 缓存均通过；
- 缓存清理、TTL 和 Redis namespace 仍正常。

**优先级：P0，建议第一批实施。**

---

### 4.2 `78f53a1a`：proxy-wide 透传凭证选择时跳过 Team deployment

**上游主题：** `fix(passthrough): skip team deployments when picking proxy-wide pass-through credentials`

#### 上游解决的问题

Proxy 级透传凭证选择逻辑遍历 Router deployment 时，如果不排除带 `model_info.team_id` 的 Team deployment，可能把 Team 专属凭证当成全局透传凭证使用。

#### XHub 当前状态

XHub 的 `PassthroughEndpointRouter` 与上游 v1.108.x 结构不同，当前文件主要维护 provider 级凭证和 Vertex 配置，没有上游同样的 deployment 遍历选择函数。因此不能直接 cherry-pick 上游补丁。

#### XHub 风险

在未来或现有扩展路径中，若 proxy-wide passthrough 通过 Router deployment 自动解析 credential，可能发生：

```text
Team A credential → 被全局透传路由选中 → 非 Team A 请求使用
```

#### 回迁建议

- 新增统一的 `is_team_owned_deployment(model_info)` 判断；
- proxy-wide credential resolver 默认跳过 `model_info.team_id` 非空的 deployment；
- 只有请求上下文携带真实 Team context，且 ownership 校验通过时，才允许选择 Team credential；
- global deployment 仍可进入全局 credential 选择；
- scope 与 team_id 不一致时 fail-closed。

#### 验收

- 全局请求不能选择 Team A credential；
- Team A 请求只能选择 Team A 可见且 ownership 校验通过的 credential；
- 同名模型跨 Team 时必须按 deployment/team context 消歧；
- credential 选择日志只输出 provider、deployment ID hash 和 Team ID，不输出密钥。

**优先级：P0/P1，建议与透传鉴权补丁同批实施。**

---

### 4.3 `9208163d`：透传鉴权改为基于实际 serving route

**上游主题：** `fix(proxy): use the serving route for pass-through authentication`

#### 上游解决的问题

透传 endpoint 的注册配置、HTTP method、HEAD fallback、子路径和动态 registry 可能不完全一致。如果鉴权只读取静态配置或注册时状态，实际被 FastAPI handler 服务的路由可能与鉴权判断不一致。

上游新增 serving-route 辅助逻辑，按以下条件确定实际服务条目：

- path 必须匹配；
- method 必须匹配；
- HEAD 在没有独立 handler 时按 GET fallback；
- 对实际 serving entries 判断 auth 是否开启；
- 只有真实命中的路由才进入 allowed passthrough routes 检查。

#### XHub 当前状态

XHub 当前自定义透传路由由 registry 和动态 route 注册共同决定；Gateway/Backend 还存在路径白名单裁剪。当前没有与上游等价的 `pass_through_serving_entries` / `pass_through_request_is_open` 辅助函数。

#### XHub 风险

- 配置上存在的 route 与实际可达 route 不一致；
- `include_subpath`、HEAD fallback 或 method 列表导致错误放行/错误拒绝；
- Gateway 已裁剪路由，但 Backend 鉴权仍按旧 registry 判断；
- `auth=true` 的自定义透传被错误地按普通 OpenAI route 授权。

#### 回迁建议

- 抽取统一的 serving route resolver；
- 鉴权、动态 handler 和团队 allowed routes 都使用同一个 resolver；
- 保留 XHub 的 `allowed_passthrough_routes` 显式授权规则；
- 不能因为 Proxy Admin 管理权限而自动开放 Team-owned provider route；
- 对 path、method、include_subpath、HEAD fallback 写组合测试；
- Gateway/Backend 的路由白名单只作为可达性边界，不能替代业务鉴权。

#### 验收

- exact path、子路径、method mismatch、HEAD fallback 均符合预期；
- Team Key 只能访问 allowed route；
- 未授权 route 返回 403，不回退到普通模型 ACL；
- Gateway 和 Backend 对同一路径的 auth 结论一致；
- 动态 CRUD 更新后，旧 registry 不会继续放行。

**优先级：P0/P1，建议第一批实施。**

---

### 4.4 `e2bb7d37` / #54608：认证失败请求不写 Spend Log

**上游主题：** `fix(proxy): stop writing spend-log rows for requests that fail authentication`

#### 上游解决的问题

请求在 API Key、JWT、Team 或模型权限检查阶段失败时，不应产生正常推理消费记录。否则会造成：

- 预算被错误扣减；
- 失败请求被统计为推理调用；
- 审计和 Spend Logs 混淆；
- 攻击者可以用非法请求制造噪声或影响预算。

#### XHub 当前状态

当前 XHub 已独立实现审计日志，但未确认所有认证失败路径都在 Spend writer 前被阻断。需要对 auth exception、JWT failure、ownership failure、route failure 和 pre-body rejection 做统一核对。

#### 回迁建议

- 给请求上下文增加明确的 `auth_succeeded` / `billing_eligible` 状态；
- 认证失败不得进入正常 Spend writer；
- 管理审计事件与失败安全事件可单独记录，但不能伪装为推理 Spend；
- 对已开始上游调用后失败的请求，按真实 upstream usage/cost 规则处理，不要简单把所有失败置零；
- 继续保留 XHub 的 audit log 脱敏和权限控制。

#### 验收

- 无效 Key、过期 Key、Team ownership 拒绝、route 拒绝不产生 Spend Log；
- 预算不变化；
- 审计日志如记录拒绝事件，事件类型与推理日志明确区分；
- 上游已执行但响应失败的请求按实际计费契约核对。

**优先级：P1，建议与鉴权批次一起实施。**

---

### 4.5 `ca715cc8`：客户端 credential 文档需要运维显式 opt-in

**上游主题：** `fix(proxy): require operator opt-in for client credential documents`

#### 上游解决的问题

客户端请求可能携带 credential document、认证文档或类似敏感配置。如果网关默认接受或处理这些字段，可能导致：

- 客户端越权提交 provider credential；
- 敏感文档进入日志、Spend 或缓存；
- 业务请求字段被误当成网关管理配置。

上游要求运营方显式开启相关能力，默认拒绝或不处理该类文档。

#### XHub 当前状态

XHub 未确认存在与上游同名的 opt-in 开关。需梳理 prompt/test、文件上传、provider-native body 和管理端配置路径，区分“模型请求内容”与“网关 credential document”。

#### 回迁建议

- 引入明确的服务端配置开关，默认关闭；
- 只有 Proxy Admin/受控管理流程可以开启；
- Team Key、普通 User Key 和透传调用不能自行开启；
- credential document 不进入普通响应缓存、Spend body 或 debug 日志；
- 开启时增加审计事件、大小限制、类型限制和脱敏。

#### 验收

- 默认配置下客户端提交 credential document 被拒绝或忽略；
- 开关只接受服务端配置，不接受请求 metadata；
- 开启后仅授权角色可用；
- 日志、缓存、错误响应中不出现文档明文。

**优先级：P1/P2，建议单独加 feature flag。**

---

### 4.6 `fe0fe00d`：凭证类错误字段脱敏

**上游主题：** `fix(proxy): redact credential-named error fields and keep provider fields on mid-stream errors`

#### 上游解决的问题

Provider 或中间层错误响应可能包含 `api_key`、`token`、`password`、`secret`、`credential` 等字段。直接把错误 body 写入日志或返回客户端，会泄露敏感信息。

#### XHub 当前状态

XHub 透传 success/error handler 已有部分安全读取和脱敏逻辑，但未确认所有 provider-specific、streaming mid-error、guardrail failure 和 exception path 均使用同一套字段脱敏。

#### 回迁建议

建立统一的错误脱敏函数：

- 递归处理 dict/list/json 字符串；
- 识别 credential 字段名和常见大小写变体；
- 保留 provider、status、request ID、错误类型等诊断字段；
- 日志和客户端响应使用不同脱敏策略；
- streaming 已发送部分响应后，追加错误事件时仍执行脱敏；
- 禁止通过 debug 日志打印完整 URL、headers 和 body。

#### 验收

- OpenAI、Anthropic、Gemini、Vertex、Bedrock、Azure、Cohere 等 provider error 均脱敏；
- SSE 中途错误不泄露 credential；
- `x-litellm-response-cost` 等非敏感诊断头可按策略保留；
- 错误日志不能通过换行、嵌套 JSON 或异常 repr 绕过脱敏。

**优先级：P1，建议在透传/流式批次中实施。**

---

### 4.7 `d089d524` / #48877：异步客户端缓存按 per-loop token 隔离

**上游主题：** `fix(caching): key cached async clients by a per-loop token instead of id(loop)`

#### 上游解决的问题

异步 HTTP client 或 provider client 以 `id(loop)` 作为缓存 key 时，事件循环对象被回收并复用 ID 后，可能取到属于旧 loop 的 client，导致连接失效、跨 loop 使用或资源不能正确关闭。

#### XHub 当前状态

XHub 没有上游新增的 `evicted_client_closer.py` 文件，说明该修复未直接回迁。

#### 回迁建议

- 使用 per-loop token 或 weak-key 结构关联 client 与 event loop；
- loop 结束时主动关闭 client；
- 连接池关闭逻辑必须幂等；
- 不要仅依赖 Python object id 作为生命周期标识；
- 对 FastAPI worker、后台任务和测试 loop 分别验证。

#### 验收

- 多次创建/销毁 event loop 后不复用旧 client；
- client 关闭无未回收连接；
- streaming、WebSocket 和 multipart 上传均不出现跨 loop 错误；
- Redis/HTTP provider client 的连接池指标稳定。

**优先级：P1，按部署并发模型决定是否第一批回迁。**

---

### 4.8 `0e5854f2` / #51428：被封或超限 Key 在读取 body 前拒绝

**上游主题：** `fix(proxy): refuse blocked and over-limit keys before reading the request body`

#### 上游解决的问题

如果 API Key 已被禁用、封禁、预算耗尽或并发额度超限，网关仍先读取大 request body，再执行鉴权/限流，会浪费网络、内存、CPU 和连接时间，甚至给攻击者提供资源消耗入口。

#### XHub 当前状态

需要核对 XHub 的 FastAPI body 读取顺序、pre-call rate limit、parallel request limiter、budget check 和 pass-through multipart 路径。当前分类结果未发现明确等价实现。

#### 回迁建议

将可提前执行的检查放到 body 读取之前：

1. Key 基础认证；
2. blocked/disabled/expired 状态；
3. Team/Org 基础权限；
4. 预算、RPM/TPM 和并发 slot；
5. route/model 粗粒度准入；
6. 通过后再读取完整 body。

注意：需要保留必须依赖 body 才能完成的模型、工具或内容检查，不能为了提前拒绝而改变安全策略。

#### 验收

- 被禁用 Key 上传大 body 时立即返回拒绝；
- 预算耗尽和并发超限不读取完整 body；
- 合法请求仍能完成 body 解析和模型 ownership 校验；
- 拒绝路径不写 Spend Log，不占用长期连接。

**优先级：P1，建议与限流/预算批次实施。**

---

### 4.9 `4a2e6082` / #58756：启动时轮换 `LITELLM_SALT_KEY`

**上游主题：** `feat(proxy): rotate LITELLM_SALT_KEY at boot with LITELLM_MIGRATE_FROM_SALT_KEY`

#### 上游解决的问题

支持在启动阶段使用旧 Salt 解密/迁移历史密文，同时切换到新 Salt，改善密钥轮换和密钥生命周期治理。

#### XHub 当前状态

XHub 未确认具备同等的启动迁移能力。该功能涉及所有加密字段、数据库密文、Vault/secret manager、回滚和多实例一致性，不是普通网关代码补丁。

#### 回迁建议

**不与本批普通代码回迁混合。** 应单独创建安全迁移 Proposal，至少明确：

- 影响的加密字段和数据表；
- Vault/数据库/环境变量的迁移顺序；
- 多 worker、多副本同时启动时的锁和幂等；
- 旧 Salt 保留窗口；
- 失败恢复和备份恢复；
- 迁移后旧密文是否还能读取；
- 生产灰度和应急联系人。

#### 验收

- 测试环境完整迁移并恢复 Key、Provider credential、callback secret；
- 新旧版本在迁移窗口内兼容读取；
- 迁移重复执行不破坏数据；
- 旧 Salt 泄露/撤销策略明确；
- 生产执行前完成备份和回滚演练。

**优先级：独立高风险安全项目，不建议直接回迁。**

## 5. 推荐回迁顺序

### 第一批：租户与凭据边界（P0）

1. `534b7159`：exact cache caller partition；
2. `9208163d`：serving-route passthrough auth；
3. `78f53a1a`：proxy-wide credential 排除 Team deployment。

这三项直接决定 Team-owned 模型、透传路由和缓存是否形成跨租户边界，建议单独一个可回滚 PR 或拆成三个提交。

### 第二批：认证、计费与请求资源治理（P1）

4. `e2bb7d37`：认证失败不写 Spend Log；
5. `0e5854f2`：封禁/超限 Key 在读 body 前拒绝；
6. `fe0fe00d`：凭证字段统一脱敏。

### 第三批：客户端与敏感文档（P1/P2）

7. `d089d524`：per-loop client cache；
8. `ca715cc8`：credential document opt-in。

### 独立安全迁移

9. `4a2e6082`：Salt Key 轮换，单独 Proposal、迁移脚本和恢复演练。

## 6. 统一验收矩阵

| 场景 | Team A | Team B | Proxy Admin 无 Team context | 预期 |
|---|---|---|---|---|
| 同名模型推理 | 仅 A deployment | 仅 B deployment | 仅 global deployment | 不跨 Team |
| 相同 prompt exact cache | A 分区 | B 分区 | admin/global 分区 | 不串缓存 |
| Team-owned passthrough | A allowed route | B allowed route | 默认拒绝 | 不越权 |
| Team credential | A credential | B credential | 不可自动选择 | 不串凭据 |
| 非法/超限 Key | 早期拒绝 | 早期拒绝 | 早期拒绝 | 不读大 body、不计费 |
| Auth failure | 无 Spend row | 无 Spend row | 无 Spend row | 审计与 Spend 分离 |
| Provider error | 脱敏 | 脱敏 | 脱敏 | 不泄露 credential |

## 7. 代码实施约束

- 不直接 cherry-pick 上游提交；按 XHub 当前函数和数据结构做语义等价移植。
- 不覆盖 `xhub-tob`，不修改生产配置。
- 所有 Team context 只信任服务端 `litellm_metadata` 和 `UserAPIKeyAuth`，不信任客户端 metadata。
- 每个补丁先补回归测试，再修改实现；测试必须覆盖 Team A/B、global、Proxy Admin、无 Key 和伪造 metadata。
- 缓存、凭据、Spend 和日志变更必须检查敏感字段，不写入明文 Key、Token、Vault secret。
- 每项改动单独记录上游提交、XHub 冲突、测试命令、结果和回滚点。

## 8. 当前状态

- 已完成：上游提交筛选、XHub 源码核对、9 个关键补丁说明。
- 已完成：本文档生成。
- 未完成：业务源码移植。
- 未完成：专项回归、集成测试、性能对比和生产灰度。
- 已有 Draft PR：`#3`。
- 回滚基线：XHub `v1.96.2` / `07e82ed788`。
