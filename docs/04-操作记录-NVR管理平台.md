# 操作记录 — NVR 管理平台

| 项 | 内容 |
|---|---|
| 文档版本 | v2.7（2026-11-28） |
| 服务器 | <SERVER_HOST>（<SERVER_MODEL>），SSH：`ssh -p <SSH_PORT> <SSH_USER>@<FRP_SERVER_IP>` |

## 1. 实施时间线（2026-11-15）

| 时间 | 操作 | 结果 |
|---|---|---|
| 上午 | 调研：确认 17 台 IPC 分布/厂商/子码流/码率（60s×4 路实测）、/SSD vs /data 写入寿命评估 | 输出调研结论与容量模型 |
| ~07:10 | 定稿部署方案：/data/nvr 统一落盘、1.2T loopback 严格配额、mkv 分段、双层循环覆盖 | 方案确认 |
| ~07:20 | 编写全套部署物：record/cleanup/health/repair/store-mount 脚本、17 个 systemd 单元、Flask 回放应用 | — |
| ~07:35 | 上传并执行 install.sh：创建 store.img、装单元、enable 全部服务 | 安装完成 |
| 07:30~07:55 | 修复 BUG-01/02/03/04（详见缺陷清单），逐项回归 | 17 路全部 active，Web 可用 |
| 07:55 | **NVR 系统上线**：17/17 路录制中，40 分段/1.8G（起步 12 分钟） | 实测聚合 ≈1.24 Mbps/台 |
| 08:00 | 用户报告点播"没反应"→ 排查：定位转封装阻塞 + WiFi 断流 + 本机代理干扰三层原因 | — |
| 08:10~08:30 | 重构点播链路：同步转封装缓存化、Range 分块 + 重试前端；全量校验 97MB 0 缺失 | 修复验证通过 |
| 08:29 | 用户新需求：回放页升级 NVR 管理平台（全局/单路启停）+ 4 份正式文档 | — |
| ~08:40 | 新增 `/api/rec/<cam|all>/<start|stop|restart>` 接口与总览控制 UI；修复 BUG-07（停止状态显示） | — |
| ~08:45 | **管理平台验证通过**：单路 stop→inactive、start→active；全部停止 17/17、全部启动 17/17；总览实时显示"录制中 x/17" | 功能交付 |
| ~08:45 | 按用户要求将 Web 登录密码改为现场约定值（经 venv 解释器直写 web.json，API 的 6 位下限不适用此操作）；登录页/回放页文案统一为"NVR 管理平台"；`WEB_PASSWORD.txt` 同步更新 | 验证：<ADMIN_USER>/<ADMIN_PASSWORD> 登录 302、旧密码拒绝 |

## 2. 日常运维速查

### 录制控制

```bash
# Web 平台（推荐）：总览页顶部"全部开始/全部停止"，每路卡片"开始/停止/重启"
# 命令行等价操作：
systemctl start nvr-rec@<CAM_ID>        # 启动单路
systemctl stop  nvr-rec@<CAM_ID>        # 停止单路
systemctl start 'nvr-rec@*'        # 全部启动
systemctl stop  'nvr-rec@*'        # 全部停止
systemctl is-active 'nvr-rec@*'    # 批量查状态
```

### 状态与日志

```bash
/data/nvr/bin/health.sh                      # 手动巡检，输出 health.json
python3 -m json.tool /data/nvr/.logs/health.json
cat /data/nvr/.logs/disk.json                # 配额占用
journalctl -u nvr-rec@<CAM_ID> -n 50              # 单路录制日志
journalctl -u nvr-web -n 50                  # Web 平台日志
df -h /data/nvr/recordings                   # 配额使用
```

### 存储与缓存

```bash
# 转封装缓存（自动 LRU ≤20G，一般无需手动清理）
rm -f /data/nvr/webcache/*.part             # 仅清理残留半成品
# 查看某天某路分段
ls -lh /data/nvr/recordings/cam-<CAM_ID>/ | grep 20261115
```

### 扩展与维护

```bash
# 纳管新摄像头（如 .<CAM_ID> 上线后）
echo "<CAM_ID> rtsp://admin:<密码>@<CAM_IP_PREFIX>.<CAM_ID>:554/Streaming/Channels/102" >> /data/nvr/etc/cameras.list
systemctl enable --now nvr-rec@<CAM_ID>
# 修改 Web 密码：登录后用页面改密接口，或改 etc/web.json 后重启 nvr-web
# 配置摄像头/流地址（推荐）：总览页「⚙ 设置」→ 编辑 → 保存并应用（自动备份+启停/重启）
#   等价手工方式：编辑 /data/nvr/etc/cameras.list（0600）后
systemctl restart 'nvr-rec@*'      # 或只重启改动的那一路
# 回滚配置：cp /data/nvr/etc/cameras.list.bak-<时间戳> /data/nvr/etc/cameras.list
# 同步单元文件主副本：改 /etc/systemd/system/nvr-rec@.service 后
cp /etc/systemd/system/nvr-rec@.service /data/nvr/etc/systemd/ && systemctl daemon-reload
```

## 3. 验证记录

| 日期 | 项目 | 结果 |
|---|---|---|
| 11-15 07:55 | 17 路录制产出 + 巡检 JSON | ✅ 17/17 ok |
| 11-15 08:10 | 点播端到端（转封装 + fMP4 头校验） | ✅ 200 / ftyp isom5 |
| 11-15 08:30 | 分块 Range 下载全量校验（47 块，含重试） | ✅ 97,016,850 字节 0 缺失 |
| 11-15 08:45 | 录制控制（单路 + 全局启停 + 状态回读） | ✅ 17/17 inactive ↔ active |
| 11-15 08:50 | 停止后录制恢复产出 | ✅ 3 分钟内 35 个活跃分段 |
| 11-15 09:05 | 实时预览双方案资源实测（图片/视频流，17 路并发进程级采样） | ✅ 0.10 / 0.13 核，GPU 零占用 |
| 11-15 09:15 | 快照接口（首次 1.7s/198KB、TTL 命中 0.002s、同路并发去重） | ✅ 全部 200 |
| 11-15 09:15 | 直播接口（5s 拉 590KB 有效 fMP4）+ 断开清理 | ✅ 200 / pipe 残留 0 |
| 11-15 09:16 | 3 路并发快照 + 应用日志检查 | ✅ 0 错误 |
| 11-15 10:08 | 时间口径核查：`timedatectl` + 文件名/mtime 比对 | ✅ 时区 Asia/Shanghai，文件名 = mtime（如 20261115-100357 ↔ 10:03:57） |
| 11-15 10:12 | 回放页时间显示修复后回归（分组/标签/口径说明） | ✅ 07 时 › 07:39、08 时 › 08:09… |
| 11-15 10:13 | 残件清理 + 17 路录制复检 | ✅ 17/17 active，近 2 分钟 17 个新分段 |
| 11-15 18:19 | 外网访问上线：frpc 热重载新增 nvr-web-8081（公网 :<FRP_PUBLIC_PORT>）+ Flask 访问令牌验证 | ✅ 公网无 token→401、带 token→200；内网直连免验 |
| 11-16 07:30 | 重启恢复验证：公网 token URL→302+cookie→200、X-Access-Token→302、机房段 .204 直连免验→302、store-ready active、17/17 录制 | ✅ 全部通过 |
| 11-16 07:08 | **服务器重启**，nvr-web 依赖失败未自启（BUG-12）：nvr-store-ready 203/EXEC → 依赖环丢排序，/data 未挂载即执行脚本 | 排查定位 |
| 11-16 07:30 | 修复：单元改 `WantedBy=multi-user.target` + `RequiresMountsFor`；机房段 <CAM_SUBNET>/24 加令牌豁免（BUG-13）；nvr-web 拉起 | ✅ 公网 token 流程 302→200、header 302；.204 直连免验 302；17/17 录制、双 timer 正常 |
| 11-16 21:12 | **单路全屏放大上线（FR-14）**：卡片右上角 ⛶ 按钮 → 全屏层（快照走主码流 1080P 轮询 / 实时走 fMP4），右上角 × 或 Esc 返回 | ✅ 主码流帧 1920×1080/490KB/1.9s，轮询≈1.1Mbps；子码流 228KB；全屏层几何全屏、模式联动正常 |
| 11-16 21:22 | **内网 IP 访问异常修复（BUG-14）**：排查确认应用侧 8/8 接口正常（302→登录→200），定位为令牌按"来源 IP 白名单"豁免不可靠；改为按入口判定（仅 127.0.0.1/frp 强制令牌） | ✅ 公网无令牌 401、带令牌 200；内网 .204 登录 302→200，API/快照/全屏大图/实时全 200 |
| 11-16 21:35 | **实时全屏黑屏修复（BUG-15/16）**：全屏改为复用格子同一条流（`.pv-fs` CSS 铺满，不新增解码）；`/live` 改 `os.read`+`direct_passthrough`+`call_on_close`，加流看门狗回收残留 ffmpeg | ✅ 内网 /live 5s=592KB 可解 101 帧、big 快照 200/458KB、断开后 32s 残留 0、17/17 录制、内存 20/125G |
| 11-25 16:00 | **配置管理界面上线（FR-15，v2.6）**：总览页加「⚙ 设置」，新 `/settings` 页可人工增删改/停用摄像头及子码流、主码流地址；`record.sh` 与快照/直播/全屏抓帧全部改为配置驱动，URL 支持 `{cam}`/`{pw}`；保存原子写 + 0600 + 备份 + 差异启停重启 | ✅ 本机隔离环境 21 项断言通过（含旧两列兼容、18 行解析、改 URL→restart、停用→disable、新增→enable、非法/重复拒绝）；目标服务器需去掉 NVR_DRYRUN 真实执行 systemctl |
| 11-28 10:00 | **回放五档倍速上线（FR-16，v2.7）**：回放页播放器下方加 1x/2x/4x/8x/16x 倍速条，使用原生 `playbackRate`；切换分段后重新应用档位，浏览器限速时提示实际倍率 | ✅ 本地 Flask 隔离渲染：五档按钮齐全、无 32x、切段重应用、限速提示、JS `node --check` 通过；仅前端改动，服务端回放链路不变 |
| 11-28 10:30 | **8x 概率性卡死排查（BUG-17，v2.7.1）**：无头 Edge 复现 + 服务端日志核对，确认与下载/转封装无关，根因是原生 `playbackRate>4` 解码器持续掉帧；1x/2x/4x 保留原生，8x/16x 改为 1x 轻量解码 + 每 500ms 跳帧快进 | ✅ 实测原生 8x 12s 仅推进 89s/19 次 waiting、16x 65.8s/80 次 waiting；跳帧方案 8x 80.1s/10s、16x 168.3s/10s，时钟稳定；修复已在本地完成，**待用户确认后部署** |

## 4. 版本历史

| 版本 | 时间 | 内容 |
|---|---|---|
| v2.1 | 11-15 08:45 | 管理平台（录制启停控制）上线 |
| v2.2 | 11-15 08:52 | 硬件资源占用实测评估（§10） |
| v2.3 | 11-15 09:18 | **实时预览上线**：默认快照 2s 轮询 + 顶部按钮切换实时直播（§11.4） |
| v2.4 | 11-15 18:19 | **外网访问上线**：frp 隧道（公网 :<FRP_PUBLIC_PORT>）+ 访问令牌验证，内网免验（技术方案 §13） |
| v2.5 | 11-16 21:12 | **单路全屏放大**：每路卡片 ⛶ 按钮，快照=主码流 1080P 全屏轮询 / 实时=fMP4 全屏直播，× 或 Esc 返回（§11.5） |
| v2.5.1 | 11-16 21:22 | **令牌改为按入口判定**：仅 frp 入口（127.0.0.1）强制令牌，内网直连走密码登录（修 BUG-14 内网访问异常） |
| v2.5.2 | 11-16 21:35 | **实时全屏修复**：全屏复用格子同一条流（不新增解码器）+ `/live` 流式健壮化与 ffmpeg 残留回收（修 BUG-15/16） |
| v2.6 | 11-25 16:00 | **配置管理界面**：`/settings` + `/api/cameras`，人工增删改/停用摄像头与流地址；record.sh、快照、直播、全屏抓帧全部配置驱动（FR-15） |
| v2.7 | 11-28 10:00 | **回放五档倍速**：1x/2x/4x/8x/16x，原生 `playbackRate`，切段保持、限速提示（FR-16） |
| v2.7.1 | 11-28 10:30 | **高倍速卡死修复**：8x/16x 改跳帧快进（1x 解码 + 500ms 定时前移），修 BUG-17；1x/2x/4x 保持原生 |
