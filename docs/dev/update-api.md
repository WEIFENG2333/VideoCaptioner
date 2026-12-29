# VideoCaptioner 更新与公告后端 API 规范

> 桌面客户端启动时调用本接口，一次拿到三件事：**当前版本能不能继续用、有没有新版、要不要弹公告**。
>
> 后端实现在私有仓库 `WEIFENG2333/vc-backend`（部署在 Cloudflare Workers，域名 `https://backend.videocaptioner.cn`）。
> 版本清单、灰度比例、封禁列表与公告直接维护在 Worker 代码的 `src/config/releases.ts` 中，不依赖飞书多维表格或其他外部存储；**二进制仍放 GitHub Release**，后端只下发直链与 SHA-256 校验信息。

---

## 一、客户端请求

```http
GET https://backend.videocaptioner.cn/api/update/check
```

- 客户端**每次启动**异步调一次（`desktop` / `dev` / `pip` 都调）。
- 失败（超时 / 非 200 / 非法 JSON）客户端静默忽略，不打扰、不阻断启动。
- 端点 URL 写死在 `videocaptioner/config.py`（`UPDATE_CHECK_URL`）。

### 请求头

| Header | 示例 | 说明 |
|---|---|---|
| `X-App-Version` | `2.0.0` | 客户端版本（开发版可为 `0.0.0-dev`） |
| `X-Prev-Version` | `1.4.2` | 可选：升级后首次启动上报的升级前版本号，供 Analytics Engine 统计升级转化 |
| `X-App-Platform` | `macos-arm64` | `windows-x64` / `macos-x64` / `macos-arm64` |
| `X-App-Channel` | `desktop` | `desktop`=打包版 / `dev`=源码 / `pip`=pip 安装 |
| `X-Client-Id` | `<uuid>` | 匿名设备 ID，本地持久化，与反馈接口复用，同时用于灰度稳定分桶与 DAU 统计 |
| `User-Agent` | `VideoCaptioner/2.0.0 (macos-arm64)` | 客户端标识 |

`X-App-Channel` 行为：

| channel | 含义 | 后端对 `update` 的处理 |
|---|---|---|
| `desktop` | 打包版（支持自更新） | 正常下发 |
| `dev` | 源码运行（开发调试） | 正常下发（方便调试更新与公告） |
| `pip` | pip 安装（用 `pip install -U` 升级） | `update` 一律返回 `null` |

---

## 二、响应（HTTP 200，`Cache-Control: no-store`）

```json
{
  "block": null,
  "update": {
    "version": "2.0.0",
    "notes": "修复若干问题；新增…",
    "url": "https://github.com/WEIFENG2333/VideoCaptioner/releases/download/v2.0.0/VideoCaptioner-2.0.0-macos-arm64-app.zip",
    "sha256": "…",
    "size": 185000000
  },
  "announcement": {
    "id": "2026-summer",
    "title": "重要通知",
    "content": "公告正文，支持多行纯文本。",
    "url": "https://docs.videocaptioner.cn/release",
    "action_label": "查看详情"
  },
  "config": {
    "gh_mirrors": ["https://ghfast.top/"]
  }
}
```

三个核心字段均可为 `null`，另有可选 `config`（远端热更新配置，旧客户端自动忽略）：

| 字段 | 含义 |
|---|---|
| `block` | `null`=当前版本正常；非空字符串=当前版本已被封禁，直接展示给用户 |
| `update` | `null`=无新版或 `channel=pip`；否则是当前平台的可用新版 |
| `announcement` | `null`=无公告；否则是要弹的公告（客户端按 `id` 去重只弹一次） |

---

## 三、客户端行为

| 响应 | 客户端行为 |
|---|---|
| `block` 非空 | 打包版禁用主界面并弹不可关闭的强制更新弹窗；`dev`/`pip` 不锁死，按钮变为「前往下载」 |
| `update` 非空（支持自更新） | 后台静默下载（镜像优先 + 直连兜底 + SHA-256 强校验），侧栏亮起更新入口，点击重启并安装 |
| `update` 非空（不可自更新） | 按钮变为「前往下载」打开 Release 页 |
| `announcement` 非空 | 按 `id` 弹一次（本地去重） |

---

## 四、发版、灰度、封禁与公告维护流程

1. **构建与上传 GitHub Release**：在 `VideoCaptioner` 打 tag（`git tag v2.0.0 && git push --tags`），`build-desktop.yml` 自动打包上传并运行 `scripts/register_release.py` 在构建摘要输出 TypeScript 配置片段。
2. **上线新版本 / 灰度**：把片段粘贴到 `WEIFENG2333/vc-backend` 的 `src/config/releases.ts` `RELEASES` 数组（可设 `rolloutPercent: 10` 灰度放量，观察无问题后改 `100`），运行 `npm test && cf deploy` 即刻全球生效。
3. **紧急下线 / 封禁旧版 / 发公告**：直接编辑 `src/config/releases.ts` 的 `enabled`、`BLOCKED_VERSIONS` 或 `ANNOUNCEMENTS`，`npm test` 会自动校验所有 URL / SHA-256 / semver / UTC+8 时间窗，通过后 `cf deploy` 发布。
4. **观测统计**：Worker 每次 `/api/update/check` 与 `/api/feedback` 同步写入 Cloudflare Workers Analytics Engine（数据集 `vc_events`，90 天 SQL 留存），运行 `vc-backend/scripts/query_stats.sh` 即可查看 DAU、版本占比、升级转化率与反馈量。
