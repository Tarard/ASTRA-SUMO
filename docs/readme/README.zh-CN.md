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
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="../site/img/ne-conn-r1-1200.webp" alt="NetEdit 连接模式下点选计数站 0296911 进口道的中间车道，四个路网之一" width="24%"></a>
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="../site/img/ne-conn-r2a-1200.webp" alt="NetEdit 连接模式下点选计数站 0296911 进口道的中间车道，四个路网之一" width="24%"></a>
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="../site/img/ne-conn-r2b-1200.webp" alt="NetEdit 连接模式下点选计数站 0296911 进口道的中间车道，四个路网之一" width="24%"></a>
  <a href="https://tarard.github.io/ASTRA-SUMO/"><img src="../site/img/ne-conn-r3-1200.webp" alt="NetEdit 连接模式下点选计数站 0296911 进口道的中间车道，四个路网之一" width="24%"></a>
</p>

<p align="center"><sub>一个计数站，开放数据一层层加上去。计数站 0296911 的进口道在四个路网里的样子：NetEdit 连接模式，点选它的中间车道（青色是这条车道，亮绿色是它连到的车道；第一个路网里没有），以及它的计数车辆中驶上其断面的比例（2026 年 12 月 1 日，区域内全部 39 个计数站一起运行，五个种子的平均值）：第 1 层（OpenStreetMap 和计数站计数）是 48.2 %；第 1 层加上按航拍图读出的五处车道连接（不用城市车道数据）是 82.1 %；第 3 层（改用城市的车道连接数据）是 89.6 %；第 3 层再加上孪生诊断找到的一处连接是 92.3 %。第二和第三种是修同一个缺陷（进口道的中间车道没有去向）的两种办法，二选一。每个计数站都由校准器强制，所以这不是验证：它说明的是路网在这里能不能承载实测流量。<a href="https://tarard.github.io/ASTRA-SUMO/">全天曲线和原尺寸图片</a>。<br>航拍影像、计数和车道表：Freie und Hansestadt Hamburg（航拍：Landesbetrieb Geoinformation und Vermessung），dl-de/by-2-0。路网：© OpenStreetMap contributors。NetEdit 1.27.1 未经修饰的截图。</sub></p>

## ASTRA 能做什么

<table>
<tr>
<td width="33%" valign="top">
<img src="../assets/theme/icon-build.svg" alt="" width="56">
<h3>构建</h3>
从 OpenStreetMap、车辆轨迹数据和道路施工图构建 SUMO 路网。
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

### 在 Codex 中

<p align="center">
  <img src="../assets/astra-codex-workflow.png" alt="ASTRA 在 Codex 中构建与检查 SUMO 仿真的交互示意图" width="100%">
</p>

## 汉堡数字孪生

在 ASTRA 从 OpenStreetMap 自动构建的路网上仿真一整天，并与汉堡市公开的计数站对比（2026 年 12 月 1 日，15 分钟计数，15 个计数断面，共 207,845 辆）：

<p align="center">
  <img src="../assets/hamburg-digital-twin/astra-day-counts-2026-12-01.png" alt="汉堡市中心 15 个计数断面 24 小时的实测与仿真流量" width="100%">
</p>

| | 15 分钟区间 |
|---|---|
| 从计数断面继续驶出的计数车辆占比（校准器自己的计数） | 89.7 % |
| 检测器处的平均绝对误差 | 13.0 辆（平均计数 144） |
| 校准器放入后又因拥堵清除的车辆 | 15 % |
| 通过量低于计数 90 % 的断面 | 15 个中的 5 个（最低 61 %） |

`astra twin build` 的 `fit_method: calibrators` 在每个计数断面放一个 SUMO 校准器：在那里放入实测流量，并移除多余的车。这次运行里每一辆车都来自校准器，平均行驶约一公里。所以这张图显示的是路网在哪里能承载实测流量、在哪里不能；它不是预测，也不是验证。未参与校准的计数站不能被复现，目前还没有样本外结果。在包含这里的更大范围上，人工清洗的路网能通过同类计数的 96.6 %；差距主要在路口处的车道。计数数据：Freie und Hansestadt Hamburg，dl-de/by-2-0。

ASTRA 正被用于重建和验证汉堡市中心的一段真实交通走廊。

<p align="center">
  <img src="../assets/hamburg-digital-twin/torii-v1-corridor-aerial-sensors.png" alt="ASTRA V1 在航拍影像上重建的汉堡走廊，包含车道连接和虚拟传感器" width="100%">
</p>

<p align="center"><sub>ASTRA V1 走廊叠加在航拍影像上，包含车道连接和虚拟传感器。</sub></p>

ASTRA 在同一工作流中结合官方交通数据、航拍影像和 SUMO 路网重建。

<p align="center">
  <img src="../assets/hamburg-digital-twin/torii-v1-four-stage-comparison.png" alt="LSA118 四阶段重建：官方 MAP 端点与朝向、重建曲线，以及清洗前后的 SUMO 车道连接" width="100%">
</p>

<p align="center"><sub>LSA118 重建：官方 MAP 端点与朝向、重建曲线，以及清洗前后的车道连接。</sub></p>

以上图片对应 LSA118 周边的 Binnenalster / Ring1 案例，来自 V1 的重建流程。该流程保存在 git 标签 `research-archive-2026-12` 中，不属于当前的产品路径。归档时其计数标定结果仍在重新验证，这里不公布已验证的误差数值。详见[图片来源](../hamburg-readme-case.md)和[研究结论](../research-archive.md)。

## 文档

| 目标 | 从这里开始 |
|---|---|
| 安装 ASTRA | [Codex 插件安装](../codex-plugin-install.md)、[MCP 宿主配置](../mcp-host-config.md) |
| 了解系统及其声明边界 | [架构](../architecture.md) |
| 查找命令或 MCP 工具 | [命令与 MCP 工具目录](../mcp-tool-catalog.md) |
| 试一个示例 | [信号控制审计](../../examples/01_signal_control_audit/task.md)、[一句提示构建 Ingolstadt 路网](../../examples/02_one_prompt_osm_network/README.md) |
| 查看汉堡图片的来源 | [汉堡 README 案例](../hamburg-readme-case.md) |
| 其他全部内容 | [文档索引](../README.md) |

## 引用

引用 ASTRA 时请使用 [`CITATION.cff`](../../CITATION.cff) 中的元数据。

ASTRA 1.3.1 已归档至 [Zenodo](https://doi.org/10.5281/zenodo.22899012)。
[项目总 DOI](https://doi.org/10.5281/zenodo.22899011) 涵盖 ASTRA 的所有版本。

早期 Torii 版本保留在[原 Zenodo 归档](https://doi.org/10.5281/zenodo.20627975)中。

ASTRA 在此仓库中延续 Torii 项目。

## 许可证

ASTRA-SUMO 使用 [MIT License](../../LICENSE) 许可。
