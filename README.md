# 卫星星座每日追踪（sat-tracker）

> 技术评审请先读 [REVIEW.md](REVIEW.md)（架构、口径、验证证据、已知问题、评审关注点）。
> 不想每天开电脑？见 [云端部署](docs/04-云端部署.md)（GitHub Actions + Pages 零成本方案，含本地同步与离线查看）。

每天自动抓取公开编目与轨道根数，统计 Starlink、星网、千帆、OneWeb、Kuiper 等星座的发射与在轨情况，沉淀历史数据，并生成本地可视化仪表盘（支持多星座勾选对比、轨道面分析）。

- 数据源：CelesTrak SATCAT / OMM GP，可选 Space-Track（编目 + 再入预报），GCAT（运营状态）
- 存储：SQLite（`data/db/sat.db`）+ 每日快照，历史可回填、可重算
- 展示：纯静态页面 + ECharts（离线可用，无需联网 CDN）
- 限流：持久化令牌桶，按主机限速 + 每日配额 + 403 冷却，详见 [数据源与限流](docs/02-数据源与限流.md)
- 当前数据：截至 2026-11-30，追踪 5 个星座、14,686 颗载荷；在轨 12,814，其中 GCAT 认定运营中 12,062；GP 覆盖 12,054 颗

## 快速开始

```powershell
# 1. 采集 + 计算 + 导出（约 5-10 秒）
& $PythonExe -m sat_tracker run

# 2. 启动仪表盘
& $PythonExe -m sat_tracker serve --port 8787
# 浏览器打开 http://127.0.0.1:8787/
```

`$PythonExe` 换成你的 Python 解释器路径（本机没有把 python 加进 PATH，可直接用 DSH 自带的
`C:\Users\Dell\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe`）。

依赖：Python 3.10+，仅需 `pandas`（本机已内置），无需 pip 安装。

## 命令

| 命令 | 作用 |
|---|---|
| `python -m sat_tracker ingest [--force]` | 只抓取入库（当天已有缓存则复用，`--force` 强制重下） |
| `python -m sat_tracker export` | 只从数据库重算指标并导出 JSON |
| `python -m sat_tracker run [--force]` | 完整流水线：抓取 → 入库 → 导出 |
| `python -m sat_tracker status` | 查看各星座当前计数 |
| `python -m sat_tracker probe` | 探测数据源与 Space-Track 凭据（消耗 2 次请求） |
| `python -m sat_tracker serve --port 8787` | 启动本地仪表盘 |
| `python -m unittest discover -s tests -v` | 运行单元测试 |

## 数据源与账号

默认只用 CelesTrak（免账号）。注册 Space-Track 后会额外获得（本项目当前已配置）：

- 更权威的编目（衰减日期、状态码）；
- **再入预报**（未来 30 天，页面自动出现"近期再入预报"面板）；
- CelesTrak GP 不可用时的轨道根数备源。

配置方式（两种都行）：

```powershell
# A. 交互式登录（推荐，密码不回显、不写入命令历史）
& $py -m sat_tracker login

# B. 直接写配置文件
Set-Content config\credentials.json '{"spacetrack":{"username":"you@example.com","password":"***"}}'
# 也支持环境变量 SPACETRACK_USER / SPACETRACK_PASS（优先级最高）

& $py -m sat_tracker probe        # 验证登录 + 限流状态
& $py -m sat_tracker login --remove   # 删除已保存凭据
```

`config/credentials.json` 已加入 `.gitignore`，并设置了仅当前用户可读写的 ACL。

选择编目来源：

```powershell
& $py -m sat_tracker run --source auto        # 默认：Space-Track 优先，失败回退 CelesTrak
& $py -m sat_tracker run --source celestrak   # 强制 CelesTrak
& $py -m sat_tracker run --source spacetrack  # 强制 Space-Track（未配置时回退）
```

限流参数在 `config/sources.json`：CelesTrak 6 秒/次、每日 10 次；Space-Track 2.5 秒/次、每日 300 次；当天有缓存时不再请求。详见 [数据源与限流](docs/02-数据源与限流.md)。

## 仪表盘

顶部有一条**数据源状态条**，实时显示：编目来自哪个源、GP 是否可用、再入预报是否启用、快照日期。

| Tab | 内容 |
|---|---|
| 总览 | KPI、星座卡片、关注卫星、在轨堆叠面积、份额环图、月度发射/再入、近期再入预报（有 Space-Track 时） |
| 星座对比 | 勾选任意星座、在轨趋势（可切对数刻度）、月度发射、累计发射、指标对照表 |
| 单星座分析 | 7+1 项指标、壳层散点、年龄分布、**RAAN 轨道面分布**、批次明细 |
| 卫星检索 | 14k 颗索引，按名称/NORAD/COSPAR 搜索，查看生命周期、轨道面 |

> 截图/离线演示可在 URL 加 `?snap=1`，页面会同步加载 `data/all.json` 单文件快照（约 1.9 MB），避免异步渲染造成的空白。

## 每天自动更新

```powershell
# 注册计划任务：每天 08:00 采集并刷新数据
.\scripts\install_task.ps1 -PythonExe "<python.exe 路径>" -Time 08:00
```

- 运行日志：`data/logs/run-YYYYMMDD.log`（保留 90 天）
- 删除任务：`Unregister-ScheduledTask -TaskName SatTrackerDaily -Confirm:$false`

也可以手动跑：`.\scripts\run_daily.ps1 -PythonExe "<python.exe 路径>"`

## 目录结构

```
sat-tracker/
├─ config/
│  ├─ constellations.json   # 星座注册表：名称正则、目标数、壳层定义、颜色
│  └─ watchlist.json        # 关注卫星（ISS、中国空间站、各星座首星）
├─ sat_tracker/             # Python 包
│  ├─ config.py             # 路径与配置加载（含凭据读取）
│  ├─ net.py                # 持久化限流 + HTTP 客户端
│  ├─ orbit.py              # TLE 解析、高度/周期、RAAN 轨道面聚类
│  ├─ sources/celestrak.py  # SATCAT / GP 下载（缓存、ETag、降级）
│  ├─ sources/spacetrack.py # Space-Track 登录、编目、GP、再入预报
│  ├─ normalize.py          # 解析、名称规范化、星座归属、壳层判定
│  ├─ store.py              # SQLite schema、入库、事件、幂等快照、轨道表
│  ├─ metrics.py            # 日序列、月度、壳层、批次、轨道面、汇总
│  ├─ quality.py            # 9 项数据质量检查
│  ├─ export.py             # 导出前端 JSON
│  ├─ pipeline.py           # 多源编排与降级
│  └─ __main__.py           # CLI
├─ web/
│  ├─ index.html            # 单页仪表盘（4 个 Tab + 源状态条）
│  ├─ assets/app.js         # 渲染逻辑
│  ├─ assets/echarts.min.js # 本地 ECharts
│  └─ data/*.json           # 导出的数据（每次 run 覆盖）
├─ data/
│  ├─ raw/satcat/           # 原始编目 CSV，按日期保存
│  ├─ raw/gp/               # 原始 TLE，按日期保存
│  ├─ state/rate_limit.json # 限流状态
│  ├─ db/sat.db             # SQLite 主库
│  └─ logs/                 # 运行日志
├─ scripts/                 # Windows 计划任务脚本
└─ tests/                   # 单元测试
```

## 数据口径

| 指标 | 定义 |
|---|---|
| 累计发射 | SATCAT 中 `OBJECT_TYPE=PAY`、按星座正则归属的载荷数；不含火箭末级、碎片 |
| 在轨 | 累计发射中 `DECAY_DATE` 为空的 |
| 已再入 | `DECAY_DATE` 非空的 |
| 在壳层 | 高度（近/远地点均值）与倾角落在星座定义的壳层容差内 |
| 近 30 天净增 | 30 天内发射入轨 − 30 天内再入 |
| 组网进度 | 在轨 / 规划目标（目标值可在 `config/constellations.json` 调整） |

注意：

- 全部日期按 **UTC** 存储；
- "在轨"不等于"可用"，页面同时给出"在壳层"比例；
- 中国星座编目名是拼音：星网 = `HULIANWANG DIGUI-xx`，千帆 = `QIANFAN-N`；
- 历史曲线由发射/衰减日期重建，改口径后可一键重算（`export`）。

## 扩展星座

在 `config/constellations.json` 的 `constellations` 里加一项即可，例如：

```json
{
  "id": "telesat",
  "name_cn": "Telesat",
  "name_en": "Telesat Lightspeed",
  "color": "#14b8a6",
  "patterns": ["^TELESAT"],
  "target": 198,
  "shells": [{"name": "1015km/50.1°", "alt": 1015, "inc": 50.1, "tol_alt": 80, "tol_inc": 3}]
}
```

保存后依次执行 `ingest` 与 `export`（或直接 `run`），前端会自动出现新星座与勾选项。

## 已知限制 / 下一步

- 轨道面（RAAN）分析依赖 GP 数据；GP 缺失时页面会明确提示，不影响其他功能；
- 状态目前只有"在轨/已再入"，尚未融合 GCAT 的 operational/failed 分类；
- 编目延迟（尤其中国星座）会导致最近几天数量偏低，`quality.json` 里有相关提示。

v1.2 计划：融合 GCAT 状态 → Launch Library 2 发射预告与编目缺口跟踪 → 星下点地图。
