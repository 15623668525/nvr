# NVR — 多路 IPC 循环录制与回放管理平台（脱敏发布版）

基于 `ffmpeg + systemd + Flask` 的轻量级 NVR：对海康 IPC 子码流 7×24 循环录制、10 分钟 MKV 分段、回环镜像硬配额、Web 回放（含五档倍速）/ 快照 / 直播 / 单路全屏 / 录制启停，以及可视化摄像头与流地址配置管理。**不改动摄像头任何参数**（含音频），单路零转码直拷，17 路并发时 CPU 占用不足 0.2 核。

> 当前版本：**v2.8**（2026-11-28，回放改 MSE 边下边播）· 详细演进见 [`docs/04-操作记录-NVR管理平台.md`](docs/04-操作记录-NVR管理平台.md)

## 功能总览

| 模块 | 能力 |
|---|---|
| 循环录制 | 每路一个 `nvr-rec@<CAM_ID>.service` 实例，`ffmpeg -c copy` 直拷封装为 10 分钟 MKV；`Restart=always` + 15s I/O 超时自愈；手动停止不误报 failed |
| 存储配额 | 1200G ext4 回环镜像挂到 `recordings/`，写满 ENOSPC 硬顶，不侵占系统盘 |
| 循环覆盖 | 保留期 2 天 + 水位 85%→80% 从最旧删除，10 分钟一轮 |
| 断电自愈 | 开机先修复损坏末段（EBML 校验）再放行录制；5 分钟健康巡检输出 JSON |
| Web 管理平台 | 总览（配额条 / 各路状态 / 最新分段）、全局与单路启停、按日期回放在线播放（MSE 边下边播）、原始 MKV 下载；回放支持 1x/2x/4x/8x/16x 五档倍速 |
| 预览双模式 | 默认 2s 轮询快照（弱链路可靠）；可切 fMP4 直播（按需启停 ffmpeg、断流自动回收） |
| 单路全屏 | 快照模式走主码流 1080P 抓帧；实时模式复用格子同一条流，仅 CSS 铺满，不新增解码器 |
| 配置管理 | 「⚙ 设置」页人工新增 / 修改 / 删除 / 停用摄像头及子码流 / 主码流地址；保存原子写 + 备份 + 差异启停重启 |
| 外网访问 | frp 隧道 + 访问令牌 + 登录密码双门；令牌仅对 frp 回环入口强制 |

## 总体架构

```
  IPC 子码流(102) ──RTSP/TCP──> ffmpeg -c copy ──> recordings/cam-<CAM_ID>/*.mkv (10min)
                                      │                    │
                                      │              cleanup.timer (2天 / 85%→80%)
                                      │              health.timer   (修复 + 巡检)
                                      │                    │
                                      └──> Flask backend/app.py :8081
                                             · 总览 / 回放（边下边播 + 五档倍速）/ 下载 / 快照 / 直播
                                             · /settings + /api/cameras 配置管理
                                             · webcache/ ≤20G fMP4 LRU
                                                     │
                                        frpc 回环入口 ──> 公网入口（可选）
```

## 仓库结构

| 目录 | 内容 | 部署目标 |
|---|---|---|
| `backend/` | Flask 应用 `app.py` + 4 个页面模板 | `/data/nvr/web/` |
| `scripts/` | `install.sh` + 5 个运维脚本（录制 / 清理 / 巡检 / 修复 / 挂载） | `/data/nvr/bin/` |
| `systemd/` | 8 个 service / timer 单元主副本 | `/etc/systemd/system/` |
| `config/` | `cameras.list.example` 摄像头配置示例 | 复制为 `/data/nvr/etc/cameras.list`（0600） |
| `docs/` | 技术方案 / 需求 / 缺陷 / 操作记录（均已脱敏） | — |

## 快速部署

1. **准备目录**：在目标服务器建立 `/data/nvr/{bin,etc,web,webcache,recordings,.logs,.store}`，Python 3 + venv 安装 Flask。
2. **放置代码**：`backend/` → `/data/nvr/web/`，`scripts/*` → `/data/nvr/bin/`，`systemd/*` → `/etc/systemd/system/`。
3. **替换占位符**（本仓库全部敏感值已替换为 `<...>`，必须按现场填写）：

   | 占位符 | 含义 |
   |---|---|
   | `<CAM_IP_PREFIX>.<CAM_ID>` | 摄像头地址前缀与编号，按现场网段填写（也可用完整 URL 直接配置，不依赖模板） |
   | `<CAM_PASSWORD>` | 摄像头 RTSP 密码，写入 `cameras.list` 后 `chmod 600` |
   | `<NVR_HOST_IP>` / `<SERVER_HOST>` / `<SERVER_MODEL>` | 服务器地址 / 主机名 / 型号 |
   | `<FRP_SERVER_IP>` / `<FRP_SERVER_PORT>` / `<FRP_PUBLIC_PORT>` | frp 服务端与映射端口（不用公网入口可删去相关配置） |
   | `<SSH_PORT>` / `<SSH_USER>` / `<NIC>` | 管理 SSH 端口 / 用户 / 业务网卡名 |

   代码中两处默认 RTSP 模板位于 `backend/app.py` 的 `DEFAULT_SUB_URL` / `DEFAULT_MAIN_URL` 与 `scripts/recording/record.sh`；也可直接在「⚙ 设置」页为每路填写完整子码流 / 主码流 URL，完全绕开默认模板。

4. **摄像头清单**：`cp config/cameras.list.example /data/nvr/etc/cameras.list`，按现场修改并 `chmod 600`。格式见下节。
5. **安装服务**：`bash scripts/install.sh`（幂等：建配额镜像、装单元、启服务、ufw 放行 8081）。
6. **首次登录**：首次启动自动生成随机 Web 密码写入 `/data/nvr/etc/WEB_PASSWORD.txt`，登录后**立即改密**。

## 配置管理（v2.6）

- 入口：总览页右上角「⚙ 设置」→ `/settings`（需登录）；接口 `GET/POST /api/cameras`。
- `cameras.list` 每行：`<标识> <密码> <子码流URL> <主码流URL> <备注>`；`-` 表示留空，`#` 开头表示停用（仅停录制，不删录像）。
- URL 占位符：`{cam}` = 标识、`{pw}` = 密码；URL 留空时回落到默认海康 102/101 模板。
- 保存时原子替换 + 0600 + 时间戳备份，并按差异执行 `enable --now` / `restart` / `disable --now`，只重启配置变化的那一路。
- 标识允许非纯数字（自定义流地址场景），校验规则 `[A-Za-z0-9_-]{1,24}` 且唯一。

## 回放倍速（v2.7 / v2.7.1）

- 回放页播放器下方倍速条：**1x / 2x / 4x / 8x / 16x**，默认 1x，点击即时生效。
- 1x/2x/4x 用浏览器原生 `video.playbackRate`，倍速在客户端完成，不增加服务器转码与带宽。
- 8x/16x 改用**跳帧快进**（1x 轻量解码 + 每 500ms 按目标倍率前移播放位置）：实测原生高倍率下浏览器解码器跟不上，会反复进入 `waiting` 造成概率性卡顿甚至卡死（BUG-17）；跳帧方案倍速准确且时钟不停滞。
- 切换分段后自动保持当前档位；暂停或拖动进度条后自动重设快进基准。

## 回放流式播放（v2.8）

- **边下边播**：MSE + box 对齐累积器，2MB 分块（含弱网退避重试）到达即追加进 SourceBuffer，init 段就绪即起播——首帧实测 **0.7s**（旧整段 Blob 模式 20~60s），内存峰值从整段降至固定缓冲。
- **服务端零改动**：`/media` 本就输出 fMP4（`frag_keyframe+empty_moov`）且支持 Range 206，改造完全在前端。
- **编解码串动态生成**：从 init 段解析实际 codec 并探测是否含音频轨（部分分段无音频，硬编码 `mp4a.40.2` 会被浏览器拒绝 init 段）。
- **远距离 seek**：向前 seek 超前下载头时用"跳过追加"方式加速追赶；向后 seek 缓冲区原生支持。
- **降级兜底**：MSE 不可用 / `isTypeSupported` 不通过 / append 异常时自动回落整段 Blob 模式并提示原因；URL 加 `?blob=1` 可强制回落。
- 实测（104.3MB 真实分段）：起播 0.7s、远距离 seek 450s 恢复正常、8x 倍速推进准确、全程无回退无控制台错误。

## 安全说明

- **本仓库为脱敏发布版**：真实 IP、设备密码、登录口令、访问令牌、SSH 端口、主机名、网卡名、硬件资产标识均已替换为 `<...>` 占位符；真实 `cameras.list`、`web.json`、密码 / 令牌文件、录像、缓存与日志均不入库。
- 摄像头凭据只在现场 `cameras.list`（0600，仅 root）。Web 账号密码以 werkzeug 哈希存 `web.json`，首次启动随机生成。
- 公网入口采用 frp 隧道 + 访问令牌 + 登录密码双门。**frp 代理 `localIP` 必须写 `127.0.0.1`**，否则该通道会绕过令牌校验。
- 内网 8081 为 HTTP 明文，部署后应收敛来源并尽快改密；录像数据建议放在有冗余的存储上。

## 过程文档

| 文档 | 内容 |
|---|---|
| [`docs/01-技术方案-NVR管理平台.md`](docs/01-技术方案-NVR管理平台.md) | 架构、配额模型、实测资源、预览双方案、外网访问、配置管理、回放倍速、流式播放 |
| [`docs/02-需求文档-NVR管理平台.md`](docs/02-需求文档-NVR管理平台.md) | FR-01~16 需求台账与待确认项 |
| [`docs/03-缺陷清单-NVR管理平台.md`](docs/03-缺陷清单-NVR管理平台.md) | BUG-01~16 与环境项根因、修复、验证 |
| [`docs/04-操作记录-NVR管理平台.md`](docs/04-操作记录-NVR管理平台.md) | 时间线、运维速查、验证记录、版本历史 |
