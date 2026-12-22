<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../assets/theme/astra-banner-dark.png">
    <img src="../assets/theme/astra-banner-light.png" alt="ASTRA for SUMO" width="100%">
  </picture>
</p>

<p align="center">
  面向 SUMO 的交通网络自动化仿真<br>
  ASTRA 将真实交通数据和自然语言任务转换为 SUMO 仿真。
</p>

<p align="center">
  <a href="https://github.com/Tarard/ASTRA-SUMO/actions/workflows/full-suite.yml"><img src="https://github.com/Tarard/ASTRA-SUMO/actions/workflows/full-suite.yml/badge.svg?branch=main" alt="Full Python Suite"></a>
  <a href="../../LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="MIT License"></a>
  <a href="https://doi.org/10.5281/zenodo.22899011"><img src="https://zenodo.org/badge/DOI/10.5281/zenodo.22899011.svg" alt="DOI"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-blue.svg" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/CI-SUMO%201.27.1-blue.svg" alt="CI uses SUMO 1.27.1">
</p>

<p align="center">
  <a href="#快速开始">快速开始</a> ·
  <a href="#汉堡数字孪生">汉堡数字孪生</a> ·
  <a href="../codex-plugin-install.md">安装</a> ·
  <a href="../README.md">文档</a> ·
  <a href="../../examples/01_signal_control_audit/task.md">示例</a>
</p>

<p align="center">
  <a href="../../README.md">English</a> ·
  <a href="README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="../site/img/city-1600.webp" alt="ASTRA 构建的汉堡市中心路网，以白色叠加在压暗的航拍影像上" width="100%"></a>
</p>

<p align="center">
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="../site/img/junction-1-1600.webp" alt="一组路口：sumo-gui 视图中的车道、车辆和校准器叠加在航拍影像上" width="100%"></a>
</p>

<p align="center"><sub>汉堡市中心（横向 4.4 公里）和一组路口（横向 320 米）：ASTRA 从 OpenStreetMap 构建的路网的 sumo-gui 截图，半透明地叠在官方航拍影像上。第一张图里航拍被压暗、截图以反色显示，所以黑色道路呈白色；第二张是 sumo-gui 的原始配色。车流是按 2026 年 12 月 1 日计数运行的一个时刻（08:30，一个随机种子）：只说明相似程度，不是精度的度量。<a href="https://tarard.github.io/ASTRA-SUMO/">更多图片和数字</a>，与直接导入 OSM 和人工路网并列。<br>航拍影像：Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung, Datenlizenz Deutschland Namensnennung 2.0。路网：© OpenStreetMap contributors。计数数据：Freie und Hansestadt Hamburg，dl-de/by-2-0。</sub></p>

<p align="center">
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="../site/img/build-1-before-1600.webp" alt="netconvert 直接从 OpenStreetMap 导入的路口 1，NetEdit 显示连接，叠加在航拍影像上" width="49%"></a>
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="../site/img/build-1-after-1600.webp" alt="ASTRA 构建的路口 1，NetEdit 显示连接，叠加在航拍影像上" width="49%"></a>
</p>

<p align="center">
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="../site/img/build-2-before-1600.webp" alt="netconvert 直接从 OpenStreetMap 导入的路口 2，NetEdit 显示连接，叠加在航拍影像上" width="49%"></a>
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="../site/img/build-2-after-1600.webp" alt="ASTRA 构建的路口 2，NetEdit 显示连接，叠加在航拍影像上" width="49%"></a>
</p>

<p align="center">
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="../site/img/build-3-before-1600.webp" alt="netconvert 直接从 OpenStreetMap 导入的路口 3，NetEdit 显示连接，叠加在航拍影像上" width="49%"></a>
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="../site/img/build-3-after-1600.webp" alt="ASTRA 构建并用城市开放数据修正后的路口 3，NetEdit 显示连接，叠加在航拍影像上" width="49%"></a>
</p>

<p align="center"><sub>之前和之后：三个路口，NetEdit 检查模式，显示连接，半透明地叠在同一范围的航拍影像上（横向 134 米，上北）。左：ASTRA 从 OpenStreetMap 选出的道路，由 netconvert 用 SUMO 文档推荐的选项直接导入（灰色是人行道）。右：ASTRA 对同一批道路的构建结果（机动车层）；前两行是构建直接给出的结果。各处 40 米范围内的信号节点数：7 和 1、5 和 1、7 和 4。这三处是挑出来的、差别明显的例子。第三处在城市的数据里是一个信控路口，在铁路两侧被分成几块建出；它右边的图是构建之后、用 ASTRA 自己的命令和城市开放数据修正过的状态：铁路西侧的小短路段合并，那块路口区域按航拍图上的路缘修形，东进口改为三条车道、北进口改为两条小汽车车道，车道连接按城市的车道表。仿真时它的信号节点按城市在 2026 年 12 月 8 日记录的配时运行（周期 90 秒，放在单独的文件里）；图上仍是几个信号节点，路口内部还有三处转向是 netconvert 猜的。这一对图说明的是车道和转向，不是交通变好：在孪生里，修正和记录的配时一起使用时，通过率不变，碰撞更多，两者都不能只归因于这些修正（<a href="../experiment-log.md#2026-12-21-intersection-937-edited-and-on-its-recorded-program">数字</a>）。NetEdit 1.27.1 未经修饰的截图，在路网的副本上截取，裁剪后叠到航拍图上；为了让 NetEdit 画出连接，在内存里计算了路口，没有保存任何东西。<br>航拍影像、车道表和信号状态：Freie und Hansestadt Hamburg（航拍：Landesbetrieb Geoinformation und Vermessung），Datenlizenz Deutschland Namensnennung 2.0。路网：© OpenStreetMap contributors。</sub></p>

<p align="center">
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="../site/img/ne-conn-r1-1200.webp" alt="NetEdit 连接模式下点选计数站 0296911 进口道的中间车道，只用 OpenStreetMap 建出的路网：没有任何车道亮起绿色" width="49%"></a>
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="../site/img/ne-conn-r3-1200.webp" alt="同样的操作，ASTRA 用上城市车道表之后的路网：前方车道亮起绿色" width="49%"></a>
</p>

<p align="center"><sub>一个计数站，用上城市开放数据之前和之后。计数站 0296911 的进口道：NetEdit 连接模式，点选它的中间车道（青色是这条车道，亮绿色是它连到的车道）。左：只用 OpenStreetMap。OpenStreetMap 不记录每条车道通向哪里，导入时中间车道没有任何去向，仿真传感器与真实计数逐个 15 分钟比较的吻合度只有 46.5 %（平均误差 80.9 辆，平均计数 151 辆）。右：ASTRA 用上汉堡市公开的车道表（每条停车线车道通向哪条路），加上诊断在下游找到的一处连接：三条车道全部直行，和街上一致，吻合度达到 89.5 %（平均误差 15.9 辆）。2026 年 12 月 1 日，区域内全部 39 个计数站一起运行，五个种子的平均值；每个计数站都由校准器强制，所以吻合度高说明的是路网在这里能承载实测流量，而不是模型能预测它。<a href="https://tarard.github.io/ASTRA-SUMO/">全天曲线和更多图片</a>。<br>计数和车道表：Freie und Hansestadt Hamburg，dl-de/by-2-0。路网：© OpenStreetMap contributors。NetEdit 1.27.1 未经修饰的截图。</sub></p>

## ASTRA 能做什么

<table>
<tr>
<td width="33%" valign="top">
<img src="../assets/theme/icon-build.svg" alt="" width="56">
<h3>构建</h3>
从 OpenStreetMap 构建任意区域的 SUMO 路网，并附带审计结果和供人审阅的页面。
</td>
<td width="33%" valign="top">
<img src="../assets/theme/icon-calibrate.svg" alt="" width="56">
<h3>校准</h3>
使用真实传感器观测重建交通需求并校准仿真。
</td>
<td width="33%" valign="top">
<img src="../assets/theme/icon-simulate.svg" alt="" width="56">
<h3>仿真</h3>
根据自然语言指令继续运行 SUMO 实验。
</td>
</tr>
</table>

## 你会得到什么

- 四个技能，告诉 agent 工作的先后顺序：`astra-build`、`astra-calibrate`、`astra-simulate` 和 `astra-report`。
- 命令行 `astra` 和本地 MCP 服务器 `astra-sumo`；[命令与 MCP 工具目录](../mcp-tool-catalog.md)说明每一个命令和工具。
- 一次构建同时写出路网及其审计结果、审阅页面和项目记录；流程和已知限制见[架构](../architecture.md)。
- 支持 64 位 Windows 和 Linux（在 Ubuntu 上测试）；NetEdit 控制仅在 Windows 上运行。

## 快速开始

**1. 在 Codex 中安装插件**

```powershell
codex plugin marketplace add Tarard/ASTRA-SUMO --ref main
codex plugin add astra-sumo@astra-sumo
```

**2. 向 Codex 提问，例如**

```text
Use ASTRA to build a SUMO network from this OSM area.
Check connectivity, traffic signals, and routeability.
```

ASTRA 需要 Python 3.11+ 和 Eclipse SUMO。

细节和其他宿主：[Codex 插件安装](../codex-plugin-install.md) · [MCP 宿主配置](../mcp-host-config.md) · [Ingolstadt 示例](../../examples/02_one_prompt_osm_network/README.md)

## ASTRA 如何工作

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../assets/theme/astra-framework-dark.png">
    <img src="../assets/theme/astra-framework-light.png" alt="ASTRA agent 驱动的交通场景构建工作流" width="100%">
  </picture>
</p>

## 汉堡数字孪生

在 ASTRA 从 OpenStreetMap 构建的路网上仿真一整天，并与汉堡市公开的计数站对比（2026 年 12 月 1 日，15 分钟计数，15 个计数断面，共 207,845 辆）：

<p align="center">
  <img src="../assets/hamburg-digital-twin/astra-day-counts-2026-12-01.png" alt="汉堡市中心 15 个计数断面 24 小时的实测与仿真流量" width="100%">
</p>

| | 15 分钟区间 |
|---|---|
| 驶上其计数断面的计数车辆占比（校准器自己的计数） | 98.5 %（五个种子为 98.0 到 99.0 %） |
| 检测器处的平均绝对误差 | 3.4 辆（平均计数 144） |
| 检测器处 GEH 小于 5 的小时 | 98 %（97 到 99 %） |
| 无法放上其断面的计数车辆 | 1.5 % |
| 由校准器自己放上去的计数车辆，以及被它移除的 | 60 % 和 0.8 % |
| 通过量低于计数 90 % 的断面 | 15 个中的 1 个（72 到 88 %） |
| 全天的瞬移和碰撞 | 18 次（13 到 32）和 6 次（3 到 11） |

`astra twin build` 的 `fit_method: calibrators` 在每个计数断面放一个 SUMO 校准器：在那里放入实测流量，并移除多余的车。这次运行里每一辆车都来自校准器，行驶约一公里；没有车辆被从排队中删除。所以这张表显示的是路网在哪里能承载实测流量、在哪里不能。计数站是强制的输入，所以它不是预测，也不是验证。信号配时是 netconvert 的，由孪生为这个机动车路网规划，不是实测的。上面的图是五个种子之一，用的是 12 月三条车道规则之前的构建。表格用的是带这些规则的构建，但早于另外两处改动：校准器拿到全部拟合路径，以及构建时理顺交叉的车道。

**在没有告诉它的地方，它有多接近？** 在包含这里的更大范围上，城市有 39 个计数断面，另外还统计信号路口的单条车道。这些车道没有参与拟合；其中 56 个完整的道路断面与任何计数站都没有共用的数据。那里的每小时流量，2026 年 12 月 1 日，五个种子：

| | 每小时误差（WAPE） | 总量 |
|---|---|---|
| 交通量孪生，`fit_method: whole_trips` | 39.0 %（37.9 到 40.2 %） | -4.2 % |
| 带校准器的孪生，`fit_method: calibrators` | 63.0 %（62.3 到 64.0 %） | -57.6 % |
| 不做仿真的猜测：按道路等级取计数站的每车道平均值 | 55.6 % | +32.6 % |
| 同样的断面，一周之后 | 9.7 % | +2.5 % |

**交通量孪生在这些断面上比猜测更接近，但并非处处如此，而且离真实的一天仍然很远。** 把汉堡的 39 个计数站轮流留出时，它的路径流量误差是 45.7 %，两种猜测分别是 46.9 %（按道路等级）和 44.5 %（所有道路合在一起）：没有领先。在巴黎，用同样的设置，它的误差是 80.2 %，猜测是 39.8 %，而且仿真从早晨起就锁死（一个随机种子；这些百分比是拟合路径的流量，尚未仿真）。所以在一个新城市里，没有做过这项检查就不要相信它：`holdout_rotation` 会把计数站轮流留出，报告会与猜测作比较。在那 56 个断面上，12 月 8 日，在什么都不改的情况下，它的误差是 38.9 %。它在 SUMO 的中观模型里让每辆车从行程起点开到终点，给出的是交通量，不是排队或行程时间：在那里路口几乎不会拦住任何车。误差主要来自车流走错了路，而且每个种子、两天里错的都是同样的路：如果每个断面的全天总量都正确，误差会剩下 12.9 %。带校准器的孪生能满足计数站（97.2 % 的计数车辆，五个种子都没有锁死），是因为每个站上都有校准器强制计数；站与站之间的车流则丢失了。让车辆走完整个行程的微观仿真会在早高峰锁死，所以整片区域的排队和行程时间目前还给不出。计数数据：Freie und Hansestadt Hamburg，dl-de/by-2-0；巴黎：Ville de Paris, Direction de la Voirie et des Déplacements，ODbL。

<details>
<summary>复现这些数字</summary>

三条命令，每条带一个 JSON 请求文件；`astra --help` 和[命令目录](../mcp-tool-catalog.md)有说明。

```text
astra source hamburg source.json --json   # {"output_dir": "outputs/hh/counts", "bbox": "9.975,53.545,10.015,53.565",
                                          #  "window_begin": "2026-12-01T00:00", "window_end": "2026-12-02T00:00"}
astra build build.json --json             # {"output_dir": "outputs/hh/net", "bbox": "9.975,53.545,10.015,53.565",
                                          #  "profile": "standard", "traffic_layers": "passenger", "timeout_seconds": 1800}
astra twin build twin.json --json         # {"net_file": "<networks.passenger.path in outputs/hh/net/network-handoff.json>",
                                          #  "detectors_csv": "outputs/hh/counts/detectors.csv", "counts_csv": "outputs/hh/counts/counts.csv",
                                          #  "output_dir": "outputs/hh/twin-s1", "fit_method": "calibrators", "seed": 1, "timeout_seconds": 7000}
```

- 表格是 `seed` 1 到 5 的平均值，用的是 source 命令为这个范围返回的所有计数站（15 个有计数），其余全部默认。`twin.manifest.json` 记录每次运行的种子和设置。
- 计数站之间的断面：对更大的范围和同一天运行 `astra source hamburg-lane-counts` 和 `astra source hamburg-lanes`，在建好的路网上运行 `astra calibrate lane-detectors`（`interval_s: 900`），然后把计数站的行和绑定好的车道的行合成一张检测器表，两个计数文件都写进 `counts_csv`，绑定好的车道编号写进 `holdout_detectors`。交通量孪生是同一个 `astra twin build` 请求，改用 `fit_method: whole_trips`。`astra twin report` 以五个输出文件夹作为 `run_dirs`、以 12 月 8 日的车道计数作为 `repeat_counts_csv`，会打印上面的表；它会去掉与计数站共用道路或测量数据的车道，并说明去掉了多少。这些数字是在“长时间连续为零按未知处理”之前得到的；那条规则会去掉 56 个断面中的一个，以及另一个断面的晚间。
- 在 `twin.manifest.json` 里，通过率是 `stages.run.calibrators.passed_share`，检测器误差是 `stages.comparison.scorecards.fit.per_interval.MAE`，GEH 是 `stages.comparison.scorecards.fit.per_hour.GEH_lt5_percent`；瞬移和碰撞在 `stages.run` 里。
- `astra build --json` 会打印完整报告，有几十兆：请输出到文件。它以退出码 1 和 `status: review_required` 结束，因为信号在等人审阅；应使用的路网写在 `network-handoff.json` 里。
- 更大的范围是 `9.951371,53.542665,10.011227,53.569989`（39 个有计数的站）：把它填到前两个请求的 `bbox` 里。
- 地图是 2026 年 12 月下载的 OpenStreetMap，构建以 `review_required` 结束；用更晚的地图构建，结果会不同。城市的计数服务只提供大约最近两周的数据，所以更晚的日期要改时间窗口：另一天的数字也会不同。

</details>

早期的工作，即根据城市的 MAP 数据和航拍影像重建汉堡一段走廊（ASTRA V1），不属于当前的产品路径；它保存在 git 标签 `research-archive-2026-12` 中，[研究归档](../research-archive.md)记录了它的结论。

## 文档

| 目标 | 从这里开始 |
|---|---|
| 安装 ASTRA | [Codex 插件安装](../codex-plugin-install.md)、[MCP 宿主配置](../mcp-host-config.md) |
| 了解系统及其声明边界 | [架构](../architecture.md) |
| 查找命令或 MCP 工具 | [命令与 MCP 工具目录](../mcp-tool-catalog.md) |
| 试一个示例 | [信号控制审计](../../examples/01_signal_control_audit/task.md)、[一句提示构建 Ingolstadt 路网](../../examples/02_one_prompt_osm_network/README.md) |
| 了解早期研究的结论 | [研究归档](../research-archive.md)、[已归档的汉堡 V1 图片](../hamburg-readme-case.md) |
| 其他全部内容 | [文档索引](../README.md) |

## 引用

引用 ASTRA 时请使用 [`CITATION.cff`](../../CITATION.cff) 中的元数据。

ASTRA 1.3.1 已归档至 [Zenodo](https://doi.org/10.5281/zenodo.22899012)。
[项目总 DOI](https://doi.org/10.5281/zenodo.22899011) 涵盖 ASTRA 的所有版本。

早期 Torii 版本保留在[原 Zenodo 归档](https://doi.org/10.5281/zenodo.20627975)中。

ASTRA 在此仓库中延续 Torii 项目。

## 许可证

ASTRA-SUMO 使用 [MIT License](../../LICENSE) 许可。
