<p align="center"><img src="docs/logo-icon.svg" width="104" alt="Vigil"></p>

# Vigil · eMMC 监控看板

Track eMMC write volume and health over time, and locate abnormal storage usage.
只读的 NAS 系统盘监控看板：把 eMMC 的寿命读数、写入量、分区占比长期记录下来，一屏看懂，手机上也清爽。为绿联 UGOS Pro 这类「系统装在 eMMC 上」的机型设计。

## 功能

- **总览**：寿命档位、备用块状态、本次开机写入、实时写入速率、芯片档案、分区写入占比、每日写入
- **趋势**：10 分钟 / 24 小时 / 30 天 / 365 天写入曲线，按分区堆叠，跨重启累计，90 天磨损日历，健康事件流
- **分区**：分区地图、明细表、分区角色修正（系统区 / 日志区 / swap）、swap 与换页、刷盘参数
- **设置**：采样间隔、阈值提醒、情景估算参数（P/E 与写放大）、壁纸、数据保留、诊断导出

## 一分钟部署

```bash
mkdir -p /volume1/docker/vigil/data
# 把 docker-compose.yml 放到 /volume1/docker/vigil/ 下，然后：
cd /volume1/docker/vigil && docker compose up -d
```

浏览器访问 `http://NAS地址:8686`。

**注意：`/data` 必须放在存储池上，不能落在 eMMC 上**，否则面板自己在磨系统盘。

## 它读什么、写什么

- 只读 `/proc` 与 `/sys`（diskstats、boot_id、swaps、vmstat、eMMC 寄存器）
- 自身只写容器数据目录（SQLite 与设置），不碰系统配置
- 序列号默认打码展示，诊断导出默认同样打码
- 无任何对外连接，全部数据留在本机

## 读数怎么理解

- **磨损档位**：eMMC 内置寿命寄存器（life_time），10% 一档，0x01 表示 0~10%。它是开机快照，运行中不变，所以界面写「开机读数」。
- **备用块**：pre_eol_info，三级（正常 / 警告 / 紧急），反映预留块的消耗程度。
- **情景估算**：预算 = 标称容量 × 0.96 × P/E ÷ 写放大，再除以日写入得年数。这是社区口径的参考，不是寿命预测。
- **累计写入**：面板部署起、各次开机增量之和，面板离线期间不计入。

## 常见问题

**档位为什么一直不变？** 寄存器是开机快照，重启后才会刷新；它本身也是 10% 一档，短期看不出变化是正常的。

**没有检测到 eMMC？** 本面板只支持 eMMC 直通机型；桥接或 SD 方案没有寿命寄存器可读。

**数据在哪里？** 全部在数据目录的 `vigil.db`，备份这个文件即可。

## 版本

见 [CHANGELOG.md](CHANGELOG.md)。镜像：`sinailurus/vigil`（amd64 / arm64）。

寄存器读数为主控估算，不作为保修凭证。
