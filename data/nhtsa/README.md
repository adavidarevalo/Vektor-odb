# data/nhtsa

Archivos masivos públicos de NHTSA con las comunicaciones de los fabricantes (TSBs y Manufacturer Communications). NHTSA no tiene API por vehículo para los TSBs.

| Archivo | Comprimido | Boletines × vehículo | Origen |
|---|---|---|---|
| `TSBS_RECEIVED_1995-1999.zip` | 1.1 MB | 51,830 | https://static.nhtsa.gov/odi/ffdd/tsbs/ |
| `TSBS_RECEIVED_2000-2004.zip` | 2.7 MB | 112,144 | ídem |
| `TSBS_RECEIVED_2005-2009.zip` | 1.6 MB | 67,523 | ídem |
| `TSBS_RECEIVED_2010-2014.zip` | 4.5 MB | 207,713 | ídem |
| `TSBS_RECEIVED_2015-2019.zip` | 33 MB | 1,469,843 | ídem |
| `TSBS_RECEIVED_2020-2024.zip` | 32 MB | 1,682,148 | ídem |
| `TSBS.txt` | — | — | Descripción de las 14 columnas |

Son todos los que publica NHTSA: antes de 1995 no hay archivos y `2025-2029` todavía no existe. Se descargaron el 2026-12-18. En total son 187,051 boletines distintos de 582 marcas.

Para importarlos a la base (no hace falta descomprimirlos):

```bash
.venv/bin/vektor nhtsa import-tsbs --all-makes                      # todas las marcas, 1995-2024 (~3 min, ~300 MB en la base)
.venv/bin/vektor nhtsa import-tsbs --all-makes --download           # volver a descargar todo antes
.venv/bin/vektor nhtsa import-tsbs --make HYUNDAI                    # sólo una marca, de los .zip de esta carpeta
.venv/bin/vektor nhtsa import-tsbs --year 2016 --make HYUNDAI --model ELANTRA
.venv/bin/vektor nhtsa import-tsbs --year 2016 --make HYUNDAI --download   # volver a descargarlos aquí
```

Sólo se descarga lo que falta en esta carpeta. El texto de cada boletín se guarda una sola vez en la base, aunque aplique a muchos vehículos. Con todas las marcas importadas, la precarga ya no importa nada al conectar un auto de otra marca. Git ignora los `.zip` y `.txt`.
