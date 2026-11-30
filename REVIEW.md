# 技术评审说明（Review Guide）

> **版本说明**：本文件描述 v1.1 送审版本。2026-11-30 外部技术审查（E01–E10）后的整改，
> 见 [docs/03-审查整改说明.md](docs/03-审查整改说明.md)。

> 项目：卫星星座每日追踪与可视化工具 `sat-tracker`
> 版本：v1.1 ｜ 打包日期：2026-11-30 ｜ 代码量：Python ≈ 2,400 行、前端 ≈ 770 行
> 本文件面向评审专家，说明「做了什么、为什么这样做、证据在哪、还有哪些问题」。

---

## 1. 项目目标

每天抓取公开卫星编目与轨道数据，统计 Starlink、星网（Guowang）、千帆（Qianfan）、OneWeb、Kuiper 等星座的发射与在轨情况，沉淀可回溯的历史数据，并提供可交互的本地仪表盘（多星座对比、壳层分布、轨道面、单星检索、再入预报）。

非目标：高精度轨道预报、碰撞预警、通信覆盖仿真。

---

## 2. 交付物与文件地图

| 路径 | 内容 |
|---|---|
| `README.md` | 使用说明：安装、命令、口径、扩展星座 |
| `docs/00-整体思路.md` | 最初的整体方案（问题拆解、选型、里程碑） |
| `docs/01-实施计划.md` | 架构、WBS、验收标准、v1.1 变更记录 |
| `docs/02-数据源与限流.md` | 数据源优先级、限流策略、403 事故记录、降级矩阵 |
| `sat_tracker/` | 后端全部代码（采集、解析、存储、指标、导出、CLI） |
| `web/` | 前端单页 + 本地 ECharts + 样例数据 |
| `config/` | 星座注册表、关注卫星、数据源参数、凭据示例 |
| `tests/` | 19 个单元测试 |
| `scripts/` | 每日运行、计划任务注册、离线 GP 仿真 |
| `shots/` | 4 张页面截图（总览/对比/单星座/单星详情） |
| `web/data/*.json` | 2026-11-30 的真实导出数据（可直接启动页面查看） |

**包内不含**：`config/credentials.json`（Space-Track 账号密码）、`data/`（原始编目缓存与 SQLite 库）、运行日志。

---

## 3. 系统架构

```
Windows 计划任务 / 手动
        │
        ▼
  pipeline.run() ── 1. 编目 ──► Space-Track satcat  ─┐
        │                     └► CelesTrak satcat   ─┤ 失败逐级回退
        │                     └► 本地按日缓存        ─┘
        │
        ├─ 2. GP 轨道 ──► CelesTrak gp?GROUP=active（1 次请求，1.5 万条 TLE）
        │                 └► Space-Track gp 分块（备源）
        │
        ├─ 3. 入库 ──► SQLite：satellite / snapshot / orbit / launch / event
        │
        ├─ 4. 再入预报 ──► Space-Track decay（按消息时间取最新，30 天窗口过滤）
        │
        └─ 5. 指标与导出 ──► pandas 计算 ──► web/data/*.json ──► 静态页面
```

设计原则：

1. **原始层不可变**：`data/raw/{satcat,gp,spacetrack}/` 按日保存，可回放；
2. **快照按日分区**：`satellite_snapshot(snapshot_date, sat_id)` 同日重跑覆盖，天然幂等；
3. **计算与展示分离**：前端只读 JSON，不连数据库；
4. **失败降级**：上游异常时使用最近缓存并在质量报告中标记。

---

## 4. 数据源与限流

| 用途 | 首选 | 备选 | 备注 |
|---|---|---|---|
| 卫星编目 | Space-Track `satcat` | CelesTrak `satcat.csv` → 本地缓存 | 已配置账号 |
| 轨道根数 | CelesTrak `gp.php?GROUP=active` | Space-Track `gp` 分块 | 一次请求覆盖全部在轨目标 |
| 再入预报 | Space-Track `decay` | — | 仅账号可用 |

**限流（`config/sources.json`）**

| 主机 | 最小间隔 | 每日上限 | 其它 |
|---|---|---|---|
| celestrak.org | 6 s | 10 次 | 当天有缓存则不请求；403/429 冷却 1 小时 |
| space-track.org | 2.5 s | 300 次 | 官方限制 30 次/分钟 |

限流器 `sat_tracker/net.py` 把状态持久化到 `data/state/rate_limit.json`，进程重启后仍生效。

**实际请求量（2026-11-30 全天）**：CelesTrak 2 次（编目 + GP），Space-Track 4 次（登录 + 编目 + 衰减 + 1 次探测）。

> ⚠️ 事故记录：开发调试阶段连续探测 `gp.php`，触发 CelesTrak 403（波及 SATCAT）。据此把限流从「请求前 sleep」升级为持久化配额 + 冷却 + 缓存优先。详见 `docs/02-数据源与限流.md`。

**多源一致性处理**

- Space-Track 字段名不同（`LAUNCH / DECAY / SITE`），已做映射；
- 中国星座在两家编目中名称不同，按 NORAD 用 CelesTrak 名称做别名，避免漏匹配（否则星网少 22 颗、千帆少 9 颗）；
- 编目主键用 **COSPAR ID**（`2026-104AB`），NORAD 编号可能被回收复用，只作辅助键。

---

## 5. 数据模型

```sql
satellite(            -- 全部载荷（含未纳入星座），便于检索
  sat_id PK,          -- COSPAR 优先，缺失用 N{NORAD}
  norad_id, intl_designator, name, norm_name, constellation_id,
  launch_date, decay_date, launch_site, launch_key, first_seen, last_seen)

satellite_snapshot(   -- 每日快照（星座内 + 关注清单）
  snapshot_date, sat_id, decay_date, ops_status,
  period, inclination, apogee, perigee, alt_mean, shell,
  raan, alt_gp, inc_gp, plane, gp_epoch,
  PK(snapshot_date, sat_id))

orbit(                -- 最新 GP（来自 TLE）
  sat_id PK, epoch, source, inclination, raan, eccentricity, mean_motion,
  semi_major_km, alt_km, perigee_km, apogee_km, period_min, plane)

launch(               -- 批次 = COSPAR 前 8 位
  launch_key, constellation_id, launch_date, launch_site,
  payload_count, in_orbit, decayed, PK(launch_key, constellation_id))

event(                -- cataloged / decay / rename / reassign
  event_date, sat_id, event_type, constellation_id, detail, PK(...))

source_run(           -- 每次运行的数据源审计
  run_date, source, kind, status, rows, fetched_at, message)

decay_prediction(     -- Space-Track 再入预报
  norad_id PK, sat_id, constellation_id, name, decay_epoch, window_days)
```

设计要点：

- 维度表保存全量载荷（约 2.9 万），快照只存星座内（约 1.47 万）+ 关注清单，控制体积；
- `first_seen` 与 `launch_date` 分离，分别表示「我们何时看到」与「实际发生」，可处理编目延迟；
- 批次无需人工维护：COSPAR 前 8 位即一次发射。

---

## 6. 指标口径（评审重点）

| 指标 | 定义 | 边界处理 |
|---|---|---|
| 累计发射 | `OBJECT_TYPE=PAY` 且属于该星座的条数 | 不含 R/B、碎片、UNK |
| 在轨 | 累计 − 有 `decay_date` 的 | 编目口径，非「可用」 |
| 在壳层 | 在轨中高度/倾角落在注册表定义容差内 | 高度容差 70–80 km、倾角 3° |
| 日序列 | `cum(launch) − cum(decay)` 逐日重建 | 2888 天，任意日期可重算 |
| 净增 30 天 | 近 30 天发射 − 近 30 天再入 | 以快照日为基准 |
| 中位在轨天数 | 在轨卫星 `today − launch_date` 中位数 | — |
| 组网进度 | 在轨 / 目标数 | 目标写在 `config/constellations.json` |
| RAAN 簇 | 按星座+倾角分组，对 RAAN 做圆周间隙聚类 | **仅供参考**，见 §7.4 |

口径约定：全部 UTC 存储；「在轨」不等于「可用」，页面同时给出「在壳层」比例。

---

## 7. 关键设计决策与已知权衡

### 7.1 为什么用 COSPAR 而不是 NORAD 做卫星主键
NORAD 编号存在回收复用与重新编目，COSPAR（国际编号）在卫星生命周期内稳定。缺失 COSPAR 时才退回 NORAD。

### 7.2 为什么历史用「发射/衰减日期重建」而不是每天存全量
`in_orbit(d) = count(launch ≤ d) − count(decay ≤ d)`，只需两列日期即可重建任意历史，避免每日快照成为唯一真相；日快照仅用于留存当时的编目状态。

### 7.3 编目延迟
中国星座从发射到进入编目可能延迟数天。当前用「编目缺口」质量检查提示，尚未实现基于发射记录的 pending 记录（v1.2 计划）。

### 7.4 RAAN 轨道面的可信度（重要）
`orbit.assign_planes()` 对同一星座、同一倾角的卫星按 RAAN 做环形聚类（间隙 >1.5° 切分，簇 ≥4 颗）。实测：

- OneWeb：12 个面，与公开资料一致；
- 千帆 10、星网 22、Kuiper 29，量级合理；
- **Starlink 88 个簇不可信**：53° 壳层 4,921 颗卫星的 RAAN 中位间隔仅 0.03°，长期漂移已使各轨道面在 RAAN 上连成一片，聚类只能得到模糊的簇。

页面已把指标标注为「RAAN 簇」并注明「大型星座长期漂移可能合并」。**如果评审认为该指标误导，建议直接移除或改为只展示 RAAN 直方图。**

### 7.5 状态只有「在轨/已再入」
SATCAT 的 `OPS_STATUS_CODE` 粒度不足，尚未融合 GCAT 的 operational/failed 分类。这是当前口径最大的空白。

### 7.6 GP 覆盖率 94.6%
12,054 / 12,814 在轨卫星能匹配到 GP。缺口主要来自：CelesTrak `active` 组不含部分刚发射/已失效目标、以及少部分中国卫星无公开根数。页面与质量报告都会显式提示覆盖率。

---

## 8. 验证与证据

| 验证项 | 方法 | 结果 |
|---|---|---|
| 单元测试 | `python -m unittest discover -s tests -v` | 19 个全部通过 |
| 指标自洽 | 日序列满足 `in_orbit = launched − decayed` | 测试覆盖 |
| TLE 解析 | 已知 ISS/Starlink TLE，含 Alpha-5 编号 | 测试覆盖 |
| 轨道几何 | ISS 高度 400–430 km、周期校验 | 测试覆盖 |
| 轨道面聚类 | 合成 72 个面 → 识别 72 | 测试 + 仿真脚本 |
| 全链路（无网络） | `scripts/simulate_gp.py` 合成 12,817 条 TLE 走通入库→导出 | 通过 |
| 真实数据 | 2026-11-30 拉取 15,811 条 TLE | 12,054 匹配 |
| 数据质量 | 9 项检查（新鲜度/数量突变/日期逻辑/重复/根数缺失/GP 覆盖/星座覆盖/批次完整性/事件流） | 9/9 通过 |
| 多源切换 | Space-Track 与 CelesTrak 分别跑通，计数一致（14,686） | 通过 |

**当日实测量级**（2026-11-30）：在轨 12,812；星链 11,185 / 星网 270 / 千帆 275 / 一网 654 / 柯伊伯 428；再入预报 194 条。

---

## 9. 复现步骤

```powershell
# 环境：Windows + Python 3.10+，仅依赖 pandas（本机自带）
python -m unittest discover -s tests -v     # 先跑测试
python -m sat_tracker export                # 用包内 web/data 无法重算时跳过
python -m sat_tracker serve --port 8787     # 打开 http://127.0.0.1:8787/
```

包内已含 2026-11-30 的导出数据，可直接 `serve` 查看页面；若要重新采集：

```powershell
python -m sat_tracker run --source celestrak       # 无需账号
python -m sat_tracker login                        # 配置 Space-Track 后
python -m sat_tracker run --source spacetrack
```

> 注意：重新 `run` 会覆盖 `web/data/`；包内数据仅用于展示。

---

## 10. 已知限制与风险

| 类别 | 问题 | 影响 | 计划 |
|---|---|---|---|
| 口径 | 无 operational/failed 状态 | 「在轨」被误读为「可用」 | v1.2 接 GCAT |
| 指标 | RAAN 簇在大星座不可靠 | 可能误导 | 考虑移除或仅保留直方图 |
| 数据 | 编目延迟（中国星座尤甚） | 近几天数量偏低 | 用发射记录补 pending |
| 数据 | Space-Track 分支仅短期实测 | 长期稳定性未知 | 观察 + 监控 `source_run` |
| 工程 | SQLite 单机、无并发控制 | 不适合多人同时跑 | 需要时迁 Postgres |
| 工程 | 前端 1.4 MB 卫星索引 | 首次加载略慢 | 可改分片/懒加载 |
| 合规 | 依赖 CelesTrak/Space-Track 条款 | 二次分发需遵守 | 只存派生统计，标注来源 |
| 安全 | 凭据以明文存本地文件 | 依赖主机安全 | 已设 ACL + gitignore，可改环境变量 |

---

## 11. 建议评审关注点

1. **指标口径**：`累计发射/在轨/在壳层` 的定义是否满足使用场景？「在壳层」容差是否合理？
2. **多源合并**：Space-Track 与 CelesTrak 的差异（28,595 vs 28,458）应如何取舍？别名合并是否有隐患？
3. **RAAN 聚类**：是否应保留？有无更稳健的轨道面识别方法（如结合升交点赤经+相位、或用 SpaceX 公开的 shell 参数）？
4. **限流策略**：6 秒 / 10 次/天是否过于保守或仍有风险？是否需要指数退避与多 IP 无关的退让？
5. **数据模型**：COSPAR 主键 + 日快照是否足够支撑未来 3–5 年的历史分析？事件表设计是否完整？
6. **可复现性**：原始文件按日保存 + 派生可重算，是否满足审计要求？
7. **前端可信度**：数字与图表的展示是否会让人误读（例如「在轨」与「在壳层」并列）？

---

## 12. 安全与合规说明

- 包内**不包含**任何账号、密码、Cookie、令牌；
- `config/credentials.json` 在本机单独存放，已加入 `.gitignore` 并设置仅当前用户 ACL；
- 采集遵守上游要求：CelesTrak 请求间隔 ≥6 秒且每日 ≤10 次；Space-Track ≤30 次/分钟；
- 只保存派生统计数据与按日原始快照，不整库转载；页面标注数据来源。
