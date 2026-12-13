# TVBox 接口自动同步方案

## 它做什么

定时拉取你指定的公开 TVBox 接口 → 自动识别格式（纯 JSON / `随机串**Base64` / 纯 Base64）→ 解码校验 → 更新到你自己的 GitHub 仓库 `tvbox.json`。这样你就有一个自动保鲜的专属接口地址，上游更新会自动同步过来。

## 文件清单

| 文件 | 作用 |
|---|---|
| `tvbox_sync.py` | 核心同步脚本（拉取+解码+校验+推送） |
| `sync_config.json` | 配置：上游源地址、仓库信息 |
| `.github/workflows/sync-tvbox.yml` | GitHub Actions 定时配置（云端自动运行） |
| `synced_tvbox.json` | 测试时拉取下来的样例配置 |

## 方案 A：GitHub Actions 自动同步（推荐，无需本地开机、无需 PAT）

原理：GitHub 给每个仓库内置一个 `GITHUB_TOKEN`，开启写权限后可自动提交文件。**不需要你提供任何 token。**

### 部署步骤

1. **把 3 个文件传到仓库**（用 GitHub 网页上传，或 git push）：
   - `tvbox_sync.py` → 仓库根目录
   - `sync_config.json` → 仓库根目录
   - `.github/workflows/sync-tvbox.yml` → 仓库的 `.github/workflows/` 目录（网页上传时路径写 `.github/workflows/sync-tvbox.yml`）

2. **确认 Actions 写权限**：仓库 → Settings → Actions → General → Workflow permissions → 选 **Read and write permissions**，保存。

3. **启用 Actions**：如果没自动跑，进 Actions 标签页点 "I understand, enable workflows"。

4. **测试**：Actions 页面找到「自动同步 TVBox 接口」→ 点 "Run workflow" 手动触发一次，看是否成功生成 tvbox.json 提交。

5. **自动运行**：配置里已设每天北京时间 10:00 / 22:00 各同步一次（cron `0 2,14 * * *` 是 UTC）。想改时间就编辑 workflow 里的 cron。

### 你的接口地址（同步成功后填到 TVBox/OK影视）

```
https://gh-proxy.org/https://raw.githubusercontent.com/tz1120/omnibox-spider-sources/main/tvbox.json
```

## 方案 B：本地手动运行

```bash
# 只看效果，不推送
python tvbox_sync.py --dry-run

# 拉取并保存到本地
python tvbox_sync.py --out mytv.json

# 拉取并推送到 GitHub（需 PAT）
python tvbox_sync.py --token 你的PAT --user tz1120 --repo omnibox-spider-sources --path tvbox.json

# 换上游源
python tvbox_sync.py --source "https://你的接口地址" --dry-run
```

PAT 获取：https://github.com/settings/tokens → Generate new token (classic) → 勾选 `repo` 权限。

## 配置说明（sync_config.json）

```json
{
  "sources": ["接口地址1", "接口地址2"],
  "ua": "okhttp/3.15",
  "user": "tz1120",
  "repo": "omnibox-spider-sources",
  "path": "tvbox.json"
}
```

- **sources**：可填多个，脚本从第一个开始尝试，**自动回退**到能成功拉取的那个。建议第一个填直连地址、第二个填 gh-proxy 加速地址（国内直连 raw 常不通，会自动回退到代理）。

### 当前配置的优质公开源（2026-12 实测可用，按优先级）

| 顺序 | 源 | 格式 | 说明 |
|---|---|---|---|
| 1 | Lightconer/tvbox-ysc-config `多仓订阅.json` | 多仓 urls（9 子仓） | GitHub Actions 每天自动更新，聚合肥猫/王二小/老刘备/小马等，最保鲜，首选 |
| 2 | TVboxorg/TVbox `dist/tvbox.json` | 多仓 urls | 自动探测可用线路 |
| 3 | tushen6/Tomorrow `tvbox.json` | `Base64**` 单仓 | 经典老牌源 |

每个源都配了「直连 + gh-proxy」两条：GitHub Actions 在海外直连优先（快），国内本机直连超时会自动回退到 gh-proxy。想换源可直接改 `sources`，或运行时用 `--source` 临时覆盖。

> 说明：这些是社区免费维护的第三方接口，内容版权归原作者，仅供个人学习研究；任何源都可能失效，故保留多个自动回退。
- **ua**：默认 `okhttp/3.15`（TVBox 的 UA）。有些接口对浏览器 UA 返回网页，对 okhttp 才返回 JSON。
- **path**：仓库内保存路径。

## 支持的接口格式（已实测）

| 格式 | 示例 | 支持 |
|---|---|---|
| 纯 JSON | `{"sites":[...]}` | ✅ |
| 随机串 + Base64 | `a1b2c3d4**eyJzaXRlcyI...` | ✅ |
| 纯 Base64 | `eyJzaXRlcyI...` | ✅ |
| 多仓 | `{"urls":[...]}` | ✅ |
| HTML 失效页 | `<html>404</html>` | ❌ 自动跳过换下一个源 |

## 实测结果

用公开源 `tushen6/Tomorrow/tvbox.json` 端到端测试：
- 直连源不通 → 自动回退到 gh-proxy 源
- 识别为「随机串**Base64」格式 → 解码成功
- 校验通过：单仓配置，31 个站点
- 多源回退、自动解码、校验全部正常

## 注意事项

1. **合规**：只同步你自己有权使用的合法内容源；公开接口里若含成人站，导入后按遥控器菜单键切到常规站点。
2. **上游失效**：所有源都拉不到时脚本退出码 1，不会覆盖已有 tvbox.json（保留上一次的可用配置）。
3. **频率**：别设太高（每小时一次足够），避免给上游接口压力、也避免 GitHub Actions 额度浪费。
4. **Actions 额度**：公开仓库免费无限，私有仓库每月 2000 分钟，每天两次完全够用。
