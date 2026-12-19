# data/obdex

Archivos crudos de [OBDex](https://github.com/foerbsnavi/OBDex) (datos CC0):
- `all.min.json` (32 MB): 9,533 DTCs genéricos y 132 PIDs.
- `meta.json`: versión (`generated_at` 2026-11-07) y conteos.

Se descargaron el 2026-12-16 de https://foerbsnavi.github.io/OBDex/. Para importarlos:

```bash
.venv/bin/vektor obdex import              # usa data/obdex/all.min.json si existe; si no, lo descarga aquí
.venv/bin/vektor obdex import --download   # descargar de nuevo la última versión
```

Formatos aceptados:
- el bundle `all.json` / `all.min.json` de GitHub Pages;
- un clon del repositorio (`data/generic/*.yaml`, `data/pids/*.yaml`);
- un CSV propio de DTCs.

Git ignora los archivos de esta carpeta, salvo este README y `sample_seed.json`.

`sample_seed.json` es un enlace a la semilla incluida en el paquete (`src/services/obdex_seed.json`): 60 DTCs frecuentes y 132 PIDs tomados de OBDex. Los rangos normales, los nombres cortos y los vínculos de causa raíz son curación de Vektor OBD. La app la carga sola la primera vez, sin red.
