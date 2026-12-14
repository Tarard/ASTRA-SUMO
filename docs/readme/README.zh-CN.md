<p align="center">
  <img src="../assets/banner.png" alt="ASTRA for SUMO" width="100%">
</p>

# ASTRA

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.22899011.svg)](https://doi.org/10.5281/zenodo.22899011)

<p align="center">
  <strong>Automated Simulation of TRAnsportation networks for SUMO</strong><br>
  面向 SUMO 的交通网络自动化仿真
</p>

<p align="center">
  ASTRA 将真实交通数据和自然语言任务转换为 SUMO 仿真。
</p>

<p align="center">
  <a href="../codex-plugin-install.md">安装</a> ·
  <a href="../README.md">文档</a> ·
  <a href="../../examples/01_signal_control_audit/task.md">示例</a> ·
  <a href="../../LICENSE">MIT 许可证</a>
</p>

<p align="center">
  <a href="../../README.md">English</a> ·
  <a href="README.zh-CN.md">简体中文</a> ·
  <a href="README.de.md">Deutsch</a>
</p>

<p align="center">
  <img src="../assets/astra-framework.png" alt="ASTRA agent 驱动的交通场景构建工作流" width="100%">
</p>

## ASTRA 能做什么

<table>
<tr>
<td width="33%" valign="top">
<h3>构建</h3>
从 OpenStreetMap、车辆轨迹数据和道路施工图构建 SUMO 路网。
</td>
<td width="33%" valign="top">
<h3>校准</h3>
使用真实传感器观测重建交通需求并校准仿真。
</td>
<td width="33%" valign="top">
<h3>仿真</h3>
根据自然语言指令继续运行 SUMO 实验。
</td>
</tr>
</table>

## ASTRA 如何在 Codex 中工作

<p align="center">
  <img src="../assets/astra-codex-workflow.png" alt="ASTRA 在 Codex 中构建与检查 SUMO 仿真的交互示意图" width="100%">
</p>

## 快速开始

```powershell
codex plugin marketplace add Tarard/ASTRA-SUMO --ref main
codex plugin add astra-sumo@astra-sumo
```

然后可以向 Codex 这样提问：

```text
Use ASTRA to build a SUMO network from this OSM area.
Check connectivity, traffic signals, and routeability.
```

ASTRA 需要 Python 3.11+ 和 Eclipse SUMO。

ASTRA 在此仓库中延续 Torii 项目。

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

[架构](../architecture.md) ·
[安装](../codex-plugin-install.md) ·
[文档](../README.md) ·
[示例](../../examples/01_signal_control_audit/task.md)

## 许可证

ASTRA-SUMO 使用 [MIT License](../../LICENSE) 许可。

ASTRA 1.3.1 已归档至 [Zenodo](https://doi.org/10.5281/zenodo.22899012)。
[项目总 DOI](https://doi.org/10.5281/zenodo.22899011) 涵盖 ASTRA 的所有版本。

早期 Torii 版本保留在[原 Zenodo 归档](https://doi.org/10.5281/zenodo.20627975)中。
