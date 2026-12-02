# Apache ECharts (bundled distribution)

Local distribution of [Apache ECharts](https://echarts.apache.org) used by the
Analytics workspace. The file is the official complete production build; it is
loaded as a plain local script so the application never depends on a CDN or any
remote resource at runtime.

- Version: **6.1.0** (official stable release, Apache ECharts)
- Distribution file: `echarts.min.js` — complete UMD build, no source maps
- Source: official npm package `echarts@6.1.0` (registry.npmjs.org), `dist/echarts.min.js`
- Runtime dependencies: none (the bundle is self-contained)

## Licensing

ECharts is licensed under the Apache License, Version 2.0 (see `LICENSE` and
`NOTICE`, Copyright 2017-2026 The Apache Software Foundation). The complete
distribution embeds third-party code from d3 (Copyright 2010-2016 Mike
Bostock); its license is preserved verbatim in `LICENSE-d3`.

No modifications have been made to the distributed files.
