<p align="center">
  <img src="../assets/banner.png" alt="ASTRA for SUMO" width="100%">
</p>

<h1 align="center">ASTRA</h1>

<p align="center">
  <strong>Automated Simulation of TRAnsportation networks for SUMO</strong><br>
  Automatisierte Simulation von Verkehrsnetzen für SUMO
</p>

<p align="center">
  ASTRA verwandelt reale Verkehrsdaten und natürlichsprachliche Aufgaben in SUMO-Simulationen.
</p>

<p align="center">
  <a href="https://github.com/Tarard/ASTRA-SUMO/actions/workflows/full-suite.yml"><img src="https://github.com/Tarard/ASTRA-SUMO/actions/workflows/full-suite.yml/badge.svg?branch=main" alt="Full Python Suite"></a>
  <a href="../../LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="MIT License"></a>
  <a href="https://doi.org/10.5281/zenodo.22899011"><img src="https://zenodo.org/badge/DOI/10.5281/zenodo.22899011.svg" alt="DOI"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-blue.svg" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/CI-SUMO%201.27.1-blue.svg" alt="CI uses SUMO 1.27.1">
</p>

<p align="center">
  <a href="#schnellstart">Schnellstart</a> ·
  <a href="#hamburg-digital-twin">Hamburg Digital Twin</a> ·
  <a href="../codex-plugin-install.md">Installation</a> ·
  <a href="../README.md">Dokumentation</a> ·
  <a href="../../examples/01_signal_control_audit/task.md">Beispiele</a>
</p>

<p align="center">
  <a href="../../README.md">English</a> ·
  <a href="README.zh-CN.md">简体中文</a> ·
  <a href="README.de.md">Deutsch</a>
</p>

<p align="center">
  <img src="../assets/hamburg-digital-twin/compare-site-0296-aerial.jpg" alt="Amtliches Luftbild eines Knotens in der Hamburger Innenstadt" width="32%">
  <img src="../assets/hamburg-digital-twin/compare-site-0296-hand-built.png" alt="Derselbe Knoten in einem von Hand bereinigten SUMO-Netz, mit simuliertem Verkehr" width="32%">
  <img src="../assets/hamburg-digital-twin/compare-site-0296-astra.png" alt="Derselbe Knoten im SUMO-Netz, das ASTRA aus OpenStreetMap gebaut hat, mit simuliertem Verkehr" width="32%">
</p>

<p align="center"><sub>Eine Knotengruppe in der Hamburger Innenstadt (53,5511° N, 9,9688° O), von links nach rechts: amtliches Luftbild, ein von Hand bereinigtes Netz (TAVF-Hamburg, DLR, 2020) und das Netz, das ASTRA aus OpenStreetMap gebaut hat. Beide Netze zeigen einen Augenblick (08:30 Uhr, ein Seed) eines Laufs mit <code>fit_method: calibrators</code> auf den Zählungen vom 1. Dezember 2026: eine Ähnlichkeit, kein Maß für Genauigkeit.<br>Luftbild: Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung, Datenlizenz Deutschland Namensnennung 2.0. Von Hand bereinigtes Netz: TAVF-Hamburg scenario, DLR sumo-scenarios, EPL-2.0. Beide Netze: © OpenStreetMap contributors. Zähldaten: Freie und Hansestadt Hamburg, dl-de/by-2-0.</sub></p>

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

## Was Sie bekommen

- Vier Skills, die dem Agenten die Reihenfolge der Arbeit vorgeben: `astra-build`, `astra-calibrate`, `astra-simulate` und `astra-report`.
- Die Kommandozeile `astra` und den lokalen MCP-Server `astra-sumo`; der [Katalog der Befehle und MCP-Tools](../mcp-tool-catalog.md) beschreibt jeden Befehl und jedes Tool.
- Einen Build, der das Netz zusammen mit seinen Audits, einer Review-Seite und einem Projektprotokoll schreibt; Ablauf und bekannte Grenzen stehen in der [Architektur](../architecture.md).
- 64-Bit-Windows und Linux (auf Ubuntu getestet); die NetEdit-Steuerung läuft nur unter Windows.

## Schnellstart

**1. Plugin in Codex installieren**

```powershell
codex plugin marketplace add Tarard/ASTRA-SUMO --ref main
codex plugin add astra-sumo@astra-sumo
```

**2. Codex anweisen, zum Beispiel**

```text
Use ASTRA to build a SUMO network from this OSM area.
Check connectivity, traffic signals, and routeability.
```

ASTRA benötigt Python 3.11+ und Eclipse SUMO.

Details und andere Hosts: [Installation des Codex-Plugins](../codex-plugin-install.md) · [MCP-Host-Konfiguration](../mcp-host-config.md) · [Beispiel Ingolstadt](../../examples/02_one_prompt_osm_network/README.md)

## So funktioniert ASTRA

<p align="center">
  <img src="../assets/astra-framework.png" alt="Agent-gesteuerter ASTRA-Workflow zur Konstruktion von Verkehrsszenarien" width="100%">
</p>

### In Codex

<p align="center">
  <img src="../assets/astra-codex-workflow.png" alt="Beispiel einer Interaktion mit ASTRA zum Erstellen und Prüfen einer SUMO-Simulation in Codex" width="100%">
</p>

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

| Ziel | Hier beginnen |
|---|---|
| ASTRA installieren | [Installation des Codex-Plugins](../codex-plugin-install.md), [MCP-Host-Konfiguration](../mcp-host-config.md) |
| Das System und die Grenze seiner Aussagen verstehen | [Architektur](../architecture.md) |
| Einen Befehl oder ein MCP-Tool finden | [Katalog der Befehle und MCP-Tools](../mcp-tool-catalog.md) |
| Ein Beispiel ausprobieren | [Audit der Signalsteuerung](../../examples/01_signal_control_audit/task.md), [Netz von Ingolstadt aus einem Prompt](../../examples/02_one_prompt_osm_network/README.md) |
| Herkunft der Hamburger Abbildungen | [Hamburg-README-Fall](../hamburg-readme-case.md) |
| Alles Weitere | [Dokumentationsindex](../README.md) |

## Zitieren

Zum Zitieren von ASTRA die Metadaten in [`CITATION.cff`](../../CITATION.cff) verwenden.

ASTRA 1.3.1 ist auf [Zenodo](https://doi.org/10.5281/zenodo.22899012) archiviert.
Der [Projekt-DOI](https://doi.org/10.5281/zenodo.22899011) umfasst alle ASTRA-Versionen.

Frühere Torii-Releases bleiben im [ursprünglichen Zenodo-Archiv](https://doi.org/10.5281/zenodo.20627975) verfügbar.

ASTRA führt das Torii-Projekt in diesem Repository fort.

## Lizenz

ASTRA-SUMO steht unter der [MIT-Lizenz](../../LICENSE).
