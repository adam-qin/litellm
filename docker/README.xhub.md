# XHub Docker 构建方案

本方案基于 LiteLLM `v1.108.35` 的源码工作树构建 XHub 单体 Proxy 镜像。镜像在构建阶段重新编译 dashboard，因此不会复用工作区中可能存在的旧静态 UI bundle。

## 方案选择

| 场景 | Dockerfile | 说明 |
| --- | --- | --- |
| 开发、联调 | `Dockerfile` | 构建 XHub Proxy、Admin UI 和 `/get_image` Logo 端点 |
| 生产安全基线 | `docker/Dockerfile.non_root` | 非 root、只读根文件系统、预置静态 UI 和 Logo |
| 仅静态前端 | `ui/Dockerfile` | 只提供 nginx UI，不包含 Proxy API，不作为完整 XHub 部署 |

默认推荐根 `Dockerfile`；上线前建议使用 `docker/Dockerfile.non_root` 完成安全验收。

## 构建单体 XHub 镜像

在仓库根目录执行：

```bash
docker build \
  --file Dockerfile \
  --target runtime \
  --tag xhub/litellm:1.108.35 \
  .
```

生产安全镜像：

```bash
docker build \
  --file docker/Dockerfile.non_root \
  --target runtime \
  --build-arg PROXY_EXTRAS_SOURCE=local \
  --tag xhub/litellm:1.108.35-nonroot \
  .
```

构建阶段会执行：

1. 使用 Node 20 和 `ui/litellm-dashboard/package-lock.json` 安装前端依赖。
2. 执行 `npm run build` 生成静态 dashboard。
3. 用本次源码构建的 `out` 覆盖 `litellm/proxy/_experimental/out`。
4. 将 `litellm/proxy/logo.jpg` 打入镜像，由 `/get_image` 提供 XHub Logo。
5. 安装 Python Proxy extras 和 Prisma 运行依赖。

不要把 `.env`、API key 或数据库密码写入 Dockerfile、镜像层或 Git。

## 使用 Compose 启动

先在仓库根目录创建 `.env`，至少设置：

```dotenv
LITELLM_MASTER_KEY=请替换为随机强密钥
XHUB_POSTGRES_PASSWORD=请替换为与数据库中 llmproxy 用户一致的密码
```

`XHUB_POSTGRES_PASSWORD` 同时提供给数据库容器和 Proxy 连接字符串；密码若包含 `@`、`:`、`/`、`#`、`?` 等 URL 保留字符，连接字符串中的密码需 URL 编码，不能直接填原值。对于已有 PostgreSQL 数据卷，设置此变量**不会**修改现有数据库用户密码；必须确保与实际密码一致，轮换请另行安排。

启动 XHub 单体服务和 PostgreSQL：

```bash
docker compose -f docker-compose.xhub.yml up -d --build
```

查看状态和日志：

```bash
docker compose -f docker-compose.xhub.yml ps
docker compose -f docker-compose.xhub.yml logs -f litellm
```

验证：

```bash
curl http://127.0.0.1:4000/health/liveliness
curl -I http://127.0.0.1:4000/get_image
curl -I http://127.0.0.1:4000/ui/
```

停止服务：

```bash
docker compose -f docker-compose.xhub.yml down
```

### 启用 HashiCorp Vault（无 Enterprise License 时）

LiteLLM 上游把 Vault secret manager 作为 Enterprise 付费特性：没有有效
`LITELLM_LICENSE` 时，管理后台保存 Vault 配置会报
`Hashicorp secret manager is only available for premium users`。

LiteLLM 上游将 HashiCorp Vault 作为 premium secret manager。XHub 自托管默认保持该门禁。
确认具备自托管使用授权后，可显式开启：

```dotenv
XHUB_ALLOW_COMMUNITY_SECRET_MANAGERS=true
```

开启后：

- 启动时 `general_settings.key_management_system: hashicorp_vault` 可以正常初始化；
- `POST /config_overrides/hashicorp_vault` 可以正常保存并跨 Pod 同步；
- 每次绕过都会打印一条 WARNING，便于审计。

未设置或设置为 `false` 时，无有效 `LITELLM_LICENSE` 会保持 premium 门禁；DB 轮询中的预期拒绝只记录一次 WARNING，不会每 10 秒重复输出 traceback。

如果已购买 Enterprise 授权，直接设置 `LITELLM_LICENSE` 即可。

### 允许门户跳过 XHub 虚拟密钥存储

员工 Key 由门户自己写 `{VAULT_KEY_PREFIX}/{ldap_user}`。如果 XHub 同时开启了 Vault-only 交付（`store_virtual_keys=true`），`/key/generate` 会对 Proxy Admin 返回 `key=null`，门户就拿不到明文去覆盖自己的记录。

需要门户自行覆盖时，在 XHub 显式开启：

```dotenv
XHUB_ALLOW_SKIP_VAULT_STORAGE=true
```

然后由 Proxy Admin 在 `/key/generate` 或 `/key/regenerate` 请求体里传 `xhub_skip_vault_storage: true`。效果：

- 跳过 Vault-only 交付，响应直接返回明文 `key`；
- `/key/generate` 的 `async_key_generated_hook` 不再把该 Key 写入 `{prefix_for_stored_virtual_keys}/{key_alias}`；
- `/key/regenerate` 不再同步轮换 XHub Vault 里的虚拟密钥，`async_key_rotated_hook` 也不会补写第二份；
- 非 Proxy Admin 传该字段返回 403；实例未开启该开关时返回 400。

开关默认关闭。走这条路径的员工 Key **不要** 开 `auto_rotate`，否则 XHub 自动轮换仍会按别名写入 `application/{alias}`，与门户路径分叉。

改动后重启服务：

```bash
docker compose -f docker-compose.xhub.yml up -d
docker compose -f docker-compose.xhub.yml logs -f litellm | grep -i vault
```

如果需要删除 PostgreSQL 数据卷，必须明确确认后执行：

```bash
docker compose -f docker-compose.xhub.yml down -v
```

## Hardened 验收

生产安全镜像可以叠加仓库已有的 hardened Compose：

```bash
docker compose \
  -f docker-compose.yml \
  -f docker-compose.hardened.yml \
  build --no-cache

docker compose \
  -f docker-compose.yml \
  -f docker-compose.hardened.yml \
  up -d
```

该路径要求配置 `proxy_server_config.yaml` 中引用的外部环境变量，并依赖 Squid、PostgreSQL 等服务。它适合 CI/安全验收，不建议在没有补齐密钥和数据库配置的情况下直接用于生产。

## E2E 使用本地 XHub 镜像

```bash
docker build --file Dockerfile --target runtime --tag xhub/litellm:1.108.35 .
LITELLM_E2E_IMAGE=xhub/litellm:1.108.35 \
  docker compose -f tests/e2e/docker-compose.yml up -d
```

## 发布标识建议

正式发布时不要只使用 `latest`。建议使用：

```text
xhub/litellm:1.108.35-<git-commit>
xhub/litellm:1.108.35-nonroot-<git-commit>
```

并额外记录镜像 digest、Dockerfile、构建参数、`uv.lock` 和 `package-lock.json` 哈希，以及 UI 测试、镜像扫描和容器健康检查结果。
