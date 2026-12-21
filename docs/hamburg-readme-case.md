# Hamburg README Case

Until December 2026 the top-level README showed two figures of the Binnenalster / Ring 1 corridor around signal node
LSA118 as ASTRA V1 reconstructed it from Hamburg's official MAP/KML data and aerial images. They are kept here:

![ASTRA V1 corridor over aerial imagery, with lane connections and virtual sensors](assets/hamburg-digital-twin/torii-v1-corridor-aerial-sensors.png)

![LSA118 reconstruction: official MAP endpoints and headings, reconstructed curves, and lane connections before and after cleaning](assets/hamburg-digital-twin/torii-v1-four-stage-comparison.png)

That reconstruction workflow, its count-calibration experiments and their frozen benchmark packages are no longer on
the main branch. They are kept unchanged in the git tag `research-archive-2026-12`; the
[research archive](research-archive.md) summarises what each experiment found and where its files are in the tag
(sections 7 and 8 cover Hamburg).

What the figures do and do not show:

- They are construction and review evidence for one corridor: lane connections over aerial imagery, virtual sensors,
  and four stages of the LSA118 reconstruction.
- Its count-calibration results were being revalidated when the workflow was archived. No verified error value is
  published.
- The figures do not come from the current product path. Today ASTRA builds a network of any area from
  OpenStreetMap and fits demand to detector counts on it; Hamburg is planned as the first data adapter of that
  path.

Hamburg open data is used under the Datenlizenz Deutschland Namensnennung 2.0 (dl-de/by-2-0), source: Freie und
Hansestadt Hamburg.
