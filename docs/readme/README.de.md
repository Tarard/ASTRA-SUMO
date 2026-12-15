<p align="center">
  <img src="../assets/banner.png" alt="ASTRA for SUMO" width="100%">
</p>

# ASTRA

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.22899011.svg)](https://doi.org/10.5281/zenodo.22899011)

<p align="center">
  <strong>Automated Simulation of TRAnsportation networks for SUMO</strong><br>
  Automatisierte Simulation von Verkehrsnetzen für SUMO
</p>

<p align="center">
  ASTRA verwandelt reale Verkehrsdaten und natürlichsprachliche Aufgaben in SUMO-Simulationen.
</p>

<p align="center">
  <a href="../codex-plugin-install.md">Installation</a> ·
  <a href="../README.md">Dokumentation</a> ·
  <a href="../../examples/01_signal_control_audit/task.md">Beispiele</a> ·
  <a href="../../LICENSE">MIT-Lizenz</a>
</p>

<p align="center">
  <a href="../../README.md">English</a> ·
  <a href="README.zh-CN.md">简体中文</a> ·
  <a href="README.de.md">Deutsch</a>
</p>

<p align="center">
  <img src="../assets/astra-framework.png" alt="Agent-gesteuerter ASTRA-Workflow zur Konstruktion von Verkehrsszenarien" width="100%">
</p>

## Was ASTRA macht

<table>
<tr>
<td width="33%" valign="top">
<h3>Erstellen</h3>
Erstellt SUMO-Netze aus OpenStreetMap, Fahrzeugtrajektorien und Straßenbauplänen.
</td>
<td width="33%" valign="top">
<h3>Kalibrieren</h3>
Rekonstruiert Verkehrsnachfrage und kalibriert Simulationen mit realen Sensormessungen.
</td>
<td width="33%" valign="top">
<h3>Simulieren</h3>
Führt weitere SUMO-Experimente anhand natürlichsprachlicher Anweisungen aus.
</td>
</tr>
</table>

## So funktioniert ASTRA in Codex

<p align="center">
  <img src="../assets/astra-codex-workflow.png" alt="Beispiel einer Interaktion mit ASTRA zum Erstellen und Prüfen einer SUMO-Simulation in Codex" width="100%">
</p>

## Schnellstart

```powershell
codex plugin marketplace add Tarard/ASTRA-SUMO --ref main
codex plugin add astra-sumo@astra-sumo
```

Danach kann Codex zum Beispiel so angewiesen werden:

```text
Use ASTRA to build a SUMO network from this OSM area.
Check connectivity, traffic signals, and routeability.
```

ASTRA benötigt Python 3.11+ und Eclipse SUMO.

## Hamburg Digital Twin

Ein ganzer Tag auf einem Netz, das ASTRA aus OpenStreetMap gebaut hat, verglichen mit den offenen Zählstellen der Stadt (1. Dezember 2026, 15-Minuten-Zählungen, 15 Zählquerschnitte, 207.845 gezählte Fahrzeuge):

<p align="center">
  <img src="../assets/hamburg-digital-twin/astra-day-counts-2026-12-01.png" alt="Gezählter und simulierter Verkehr über 24 Stunden an 15 Zählquerschnitten in der Hamburger Innenstadt" width="100%">
</p>

| | 15-Minuten-Intervalle |
|---|---|
| Gezählte Fahrzeuge, die ihren Querschnitt verlassen haben (Zählung der Calibrators) | 89,7 % |
| Mittlerer absoluter Fehler an den Detektoren | 13,0 Fahrzeuge (Mittel 144) |
| Eingesetzte Fahrzeuge, die die Calibrators aus Staus wieder entfernt haben | 15 % |
| Querschnitte mit weniger als 90 % ihrer Zählung | 5 von 15 (der niedrigste 61 %) |

`astra twin build` mit `fit_method: calibrators` setzt auf jeden Zählquerschnitt einen SUMO-Calibrator: Er setzt dort den gezählten Fluss ein und entfernt, was zu viel ist. Jedes Fahrzeug dieses Laufs stammt von einem Calibrator und fährt etwa einen Kilometer. Die Abbildung zeigt also, wo das Netz den gezählten Fluss aufnimmt und wo nicht; sie ist keine Vorhersage und keine Validierung. Zählstellen, die nicht kalibriert wurden, werden nicht reproduziert, und es gibt noch kein Ergebnis außerhalb der Stichprobe. Ein von Hand bereinigtes Netz lässt im größeren Gebiet um dieses herum 96,6 % derselben Art von Zählung durch; der Abstand liegt vor allem an den Fahrstreifen der Knoten. Zähldaten: Freie und Hansestadt Hamburg, dl-de/by-2-0.

ASTRA wird verwendet, um einen realen Verkehrskorridor in der Hamburger Innenstadt zu rekonstruieren und zu validieren.

<p align="center">
  <img src="../assets/hamburg-digital-twin/torii-v1-corridor-aerial-sensors.png" alt="Mit ASTRA V1 rekonstruierter Hamburger Korridor auf Luftbilddaten mit Fahrspurverbindungen und virtuellen Sensoren" width="100%">
</p>

<p align="center"><sub>ASTRA-V1-Korridor auf Luftbilddaten mit Fahrspurverbindungen und virtuellen Sensoren.</sub></p>

ASTRA kombiniert offizielle Verkehrsdaten, Luftbilder und die Rekonstruktion von SUMO-Netzen in einem einzigen Workflow.

<p align="center">
  <img src="../assets/hamburg-digital-twin/torii-v1-four-stage-comparison.png" alt="LSA118-Rekonstruktion in vier Stufen: offizielle MAP-Endpunkte und Fahrtrichtungen, rekonstruierte Kurven sowie SUMO-Fahrspurverbindungen vor und nach der Bereinigung" width="100%">
</p>

<p align="center"><sub>LSA118-Rekonstruktion: offizielle MAP-Endpunkte und Fahrtrichtungen, rekonstruierte Kurven sowie Fahrspurverbindungen vor und nach der Bereinigung.</sub></p>

Die Abbildungen zeigen den Fall Binnenalster / Ring1 um LSA118. Sie stammen aus dem Rekonstruktionsablauf von V1, der im Git-Tag `research-archive-2026-12` erhalten bleibt und nicht zum aktuellen Produktpfad gehört. Die Kalibrierung der Verkehrszählungen wurde bei der Archivierung noch geprüft; hier wird kein verifizierter Fehlerwert veröffentlicht. Siehe [Herkunft der Abbildungen](../hamburg-readme-case.md) und [Ergebnisse der Forschung](../research-archive.md).

## Dokumentation

[Architektur](../architecture.md) ·
[Installation](../codex-plugin-install.md) ·
[Dokumentation](../README.md) ·
[Beispiele](../../examples/01_signal_control_audit/task.md)

## Lizenz

ASTRA-SUMO steht unter der [MIT-Lizenz](../../LICENSE).

ASTRA 1.3.1 ist auf [Zenodo](https://doi.org/10.5281/zenodo.22899012) archiviert.
Der [Projekt-DOI](https://doi.org/10.5281/zenodo.22899011) umfasst alle ASTRA-Versionen.

Frühere Torii-Releases bleiben im [ursprünglichen Zenodo-Archiv](https://doi.org/10.5281/zenodo.20627975) verfügbar.
