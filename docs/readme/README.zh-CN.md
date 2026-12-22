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

<p align="center"><sub>汉堡市中心（横向 4.4 公里，不是整座城市）和一组路口（横向 320 米）：ASTRA 从 OpenStreetMap 构建的路网，由 sumo-gui 画出，叠在城市的航拍影像上；第一张图里航拍被压暗，路网显示为白色。车流是一个时刻（08:30，一个随机种子，2026 年 12 月 1 日的计数）：只说明相似程度，不是精度的度量。<a href="https://tarard.github.io/ASTRA-SUMO/">更多图片</a>，以及与直接导入 OSM 和人工路网的对照。<br>航拍影像：Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung, Datenlizenz Deutschland Namensnennung 2.0。路网：© OpenStreetMap contributors。计数数据：Freie und Hansestadt Hamburg，dl-de/by-2-0。</sub></p>

## 四项贡献，以及你今天就能核对的内容

**1. 用固定的命令，从真实数据建出城市模型。** agent 以 `astra` 命令依次执行四步：构建、审阅、校准、孪生。从 OpenStreetMap 建出任意区域的路网，读入城市自己的交通计数，仿真一天，并报告它有多接近。[已有命令读取](../mcp-tool-catalog.md)汉堡、巴黎和苏黎世公开的计数，以及汉堡的道路流量、车道表和记录的信号。其他城市可以用一份[指南](../../plugins/astra-sumo/skills/astra-calibrate/references/find-open-data.md)：一个只拿到这一页的 agent 找到并列出了巴塞尔的开放数据。[复现汉堡的这一天](../hamburg-twin.md#reproduce-these-numbers)。省下多少工作量，还没有测过。

**2. 本地优先。** 原始数据和计算留在你的机器上；语言模型只看到命令打印的内容，可选的输出遮盖会进一步减少它（[这不是匿名化](../hamburg-twin.md#output-masking)）。对于航拍影像，ASTRA 把路口画在航拍图上，模型提出修改，由人决定，`astra network verify-edit` 检查每一处修改（[测试及其限制](../hamburg-twin.md#photo-readings)）。本地小模型在计划中，还没有展示。

**3. 证据分级。** 每一类数据只允许做某些检查：

| 级别 | 数据 | 能检查什么 | 汉堡的结果 |
|---|---|---|---|
| 0 | OpenStreetMap | 路网能否建成、连通、运行 | 建成并运行了 183 公里汽车道路；没有把握的地方列出来给人看 |
| 1 | + 计数站 | 路网能否承载实测的车流 | 97.2 % 的计数车辆驶上了它的断面 |
| 2 | + 城市的车道表；单条车道的计数，不参与拟合 | 哪条车道通向哪里；计数站之间孪生有多接近 | 99.7 % 驶上了它的断面；在计数站之间还没有明确的改善。更多的计数断面改善的是道路流量表，而不是计数点之间的仿真流量 |
| 3 | + 记录的信号 | 车流能否在真实的信号配时下运行 | 可以作为选项运行；没有显示出改善（92.0 %，用构建的配时是 96.0 %），记录只覆盖 281 个信号控制器中的 33 个 |

**4. 在多个城市里可重复的测试。**
- *用人工路网当考题：* ASTRA 从 OpenStreetMap 重建了 16 个已发表的路网，并让同样的行程在上面行驶，各十个随机种子。其中 12 个至少有 99.9 % 的行程到达；最弱的是不伦瑞克（87 %）和卢森堡（84 %）。[全部案例和限制](../hamburg-twin.md#the-exam-on-hand-made-networks)。
- *汉堡：* 测量结果见下文。
- *巴黎：* 目前结果不好。在轮流留出的计数站上，交通量孪生的误差是 80.2 %，不做仿真的猜测是 39.8 %，而且仿真会堵死。注意：这是在软件有一处错误时测得的：为巴黎抽取的 28,148 条路径中，有 10,281 条正常路径被丢掉（汉堡是 29,561 条中的 100 条）。该错误已在 [PR #92](https://github.com/Tarard/ASTRA-SUMO/pull/92) 中修正。这些运行还没有用修正后的版本重做。在一对带校准器的运行中，修正没有带来帮助：拥堵来得更早（07:00，而不是 08:00）。巴黎会用最终版本重新运行。计数数据：Ville de Paris, Direction de la Voirie et des Déplacements，ODbL。
- *苏黎世：* ASTRA 能读入计数；还没有结果。

## 汉堡数字孪生

汉堡市中心，约 4.0 x 3.0 公里，不是整座城市：183 公里汽车道路（按方向计），281 个信号控制器，其中包括人行横道的信号灯。一天，2026 年 12 月 1 日，以 39 个计数站作为输入。下表比较 56 个**没有**告诉过孪生的道路断面上的每小时流量；五个种子的平均值：

| | 交通量孪生（`whole_trips`） | 带校准器的孪生（`calibrators`） | 不做仿真的猜测 | 另外 12 个真实的星期二 |
|---|---|---|---|---|
| 每小时误差（WAPE） | 39.0 % | 63.0 % | 55.6 % | 16.2 %（单个日子 8.7 到 25.3 %；一周之后 9.7 %） |
| 总交通量 | -4.2 % | -57.6 % | +32.6 % | -0.5 % |
| 落在真实日子范围带内的小时 | 48.9 % | 32.8 % | 未计算 | 94.5 %（最低的一天 89.8 %） |
| GEH 小于 5 的小时 | 50.3 % | 28.3 % | 35.5 % | 84.7 % |
| 自己开到计数站的车辆 | 未知：没有校准器，无从比较 | 50.7 % | - | - |
| 锁死 | 5 次运行中没有 | 5 次运行中没有 | - | - |

**更多的计数断面目前还帮不到这个孪生。** 用 76 或 77 个计数断面代替 39 个作为输入时，按道路等级的猜测从 55.6 % 改善到 38.3 %，而交通量孪生没有显示出改善：之前 39.0 %，之后 44.0 %，三种划分中两种变差、一种变好。15 次运行中有 7 次锁死（[实验记录](../experiment-log.md)）。如果一个城市统计了很多道路，请使用道路流量表（`road-volumes.csv`）：它对每条道路采用计数、你提供的表格中的流量，或上述猜测，而不是仿真结果。

- **每小时误差：** 孪生与计数逐小时的差，占计数车流的比例。**总交通量：** 总体上多了还是少了。
- **范围带：** 再来一个真实的日子，95 % 的小时会落在其中。它很宽，向两侧各为平均值的 39.7 %，所以容易落进去；要和总交通量一起看。**GEH 小于 5：** 工程上对每小时计数常用的界限。
- **自己开到：** 其余的车是由校准器放上去或移除的。**锁死：** 一小时内大多数车辆停着不动。

**交通量孪生在这里比猜测更接近，但并非处处如此，而且离真实的一天仍然很远。** 它给出的是交通量，不是排队或行程时间。在汉堡轮流留出的计数站上它没有领先（45.7 % 对 46.9 %），在巴黎则比猜测差得多（见上文关于巴黎的注意事项）。所以在每个新城市都要检查：`holdout_rotation` 就是做这个的。带校准器的孪生比猜测偏得更远，加上城市的车道表也是如此：61.0 % 对 51.9 %（56 个断面的组成略有不同）。

### 在计数站上：按构造就会满足

每个计数站上都有校准器保持计数：它放入车辆，也移除车辆。所以这些数字不是预测，它们说明的是路网能承载多少。

| 2026 年 12 月 1 日，五个种子 | 驶上其计数断面的计数车辆占比 | 每 15 分钟的平均绝对误差 |
|---|---|---|
| 39 个计数站，只用 OpenStreetMap | 97.2 %（96.7 到 97.6 %） | 4.2 辆（平均计数 118） |
| 39 个计数站，加上城市的车道表 | 99.7 %（99.6 到 99.7 %） | 1.3 辆 |
| 15 个计数站，较小的范围，只用 OpenStreetMap | 98.5 %（98.0 到 99.0 %） | 3.4 辆（平均计数 144） |

39 个计数站上约 47 % 的车辆是由校准器放上去的。这些路网建于 2026 年 12 月 21 日；今天的版本建出的会略有不同。[细节、限制和复现命令](../hamburg-twin.md)（英文）。

<p align="center">
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="../site/img/ne-conn-r1-1200.webp" alt="NetEdit 连接模式下点选计数站 0296911 进口道的中间车道，只用 OpenStreetMap 建出的路网：没有任何车道亮起绿色" width="49%"></a>
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="../site/img/ne-conn-r3-1200.webp" alt="同样的操作，ASTRA 用上城市车道表之后的路网：前方车道亮起绿色" width="49%"></a>
</p>

<p align="center"><sub>车道表为什么重要：计数站 0296911 的进口道，在 NetEdit 里点选中间车道（青色；亮绿色是它连到的车道）。左：只用 OpenStreetMap，它不说明每条车道通向哪里，中间车道没有任何去向，仿真传感器与计数的吻合度是 46.5 %。右：加上汉堡市的车道表，以及 ASTRA 的诊断在下游找到的一处连接，是 89.5 %。2026 年 12 月 16 日用当时的构建测得。用 12 月 21 日的构建，只用 OpenStreetMap 是 67.8 %（64.7 到 70.9 %），加上车道表、没有手工连接是 94.9 %（94.5 到 95.3 %）。吻合度 = 100 % 减去逐个 15 分钟误差之和占计数的比例。<a href="https://tarard.github.io/ASTRA-SUMO/">全天曲线和更多图片</a>。<br>计数和车道表：Freie und Hansestadt Hamburg，dl-de/by-2-0。路网：© OpenStreetMap contributors。NetEdit 1.27.1 未经修饰的截图。</sub></p>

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

<p align="center"><sub>三个路口，NetEdit 叠加在航拍影像上，显示连接，挑的是差别明显的例子。左：netconvert 直接导入；右：ASTRA 对同一批道路的构建。第三个路口是用城市开放数据修改之后的状态；这些修改让车道和转向更接近实际，并没有让交通变好。<a href="../hamburg-twin.md#the-three-junctions">做了哪些修改、哪些仍是猜测</a>（英文）。<br>航拍影像：Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung, Datenlizenz Deutschland Namensnennung 2.0。路网：© OpenStreetMap contributors。车道表：Freie und Hansestadt Hamburg，dl-de/by-2-0。NetEdit 1.27.1 未经修饰的截图。</sub></p>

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

**不用 Codex，直接使用代码仓库**（Linux；Windows 上的程序是 `.venv/Scripts/astra.exe`）

```bash
git clone https://github.com/Tarard/ASTRA-SUMO && cd ASTRA-SUMO
uv sync --frozen --extra native
.venv/bin/astra preflight --json
```

ASTRA 需要 [uv](https://docs.astral.sh/uv/)、Python 3.11+ 和 Eclipse SUMO。`--extra native` 会把测试过的 SUMO 装进 `.venv`；使用插件时，需要在机器上另外安装 SUMO。

细节和其他宿主：[Codex 插件安装](../codex-plugin-install.md) · [MCP 宿主配置](../mcp-host-config.md) · [Ingolstadt 示例](../../examples/02_one_prompt_osm_network/README.md)

## ASTRA 如何工作

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../assets/theme/astra-framework-dark.png">
    <img src="../assets/theme/astra-framework-light.png" alt="ASTRA agent 驱动的交通场景构建工作流" width="100%">
  </picture>
</p>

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
