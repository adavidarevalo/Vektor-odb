# Plan SEO y GEO de Vektor OBD

Auditoría del 21 de diciembre de 2026 sobre <https://adavidarevalo.github.io/Vektor-odb/>.

- `[VERIFICAR]`: dato que debes comprobar antes de publicarlo.
- `[TU_NOMBRE]` y `https://TU-DOMINIO`: valores que debes reemplazar.

## Lo que haría primero

1. **Corregir el nombre de la URL.** El repositorio se llama `Vektor-odb`, no `Vektor-obd`. Es el momento más barato para cambiarlo: la web acaba de salir y mi búsqueda no la encontró indexada.
2. **Usar un dominio propio.** En la dirección actual no puedes publicar un `robots.txt` válido y la marca depende de `github.io`.
3. **Crear cuatro páginas que atraen descargas:** inicio, descargar, vLinker FS y P0171/P0174.
4. **Corregir la confianza:** falta el archivo `LICENSE`, el manual dice que solo funciona en Ubuntu y los instaladores no tienen firma.
5. **Medir descargas.** Hoy no hay analítica en la web ni una línea base registrada.

## Contexto usado

La plantilla llegó sin completar. Usé lo que consta en el proyecto:

| Campo | Valor usado | Estado |
|---|---|---|
| URL | `adavidarevalo.github.io/Vektor-odb/` | Comprobado |
| Nicho | Software de diagnóstico automotriz OBD-II | Comprobado |
| Oferta | App de escritorio gratuita para vLinker FS USB, con copiloto de IA opcional | Comprobado |
| Mercado | Global en español, inglés y portugués; prioridad: español y luego inglés | Supuesto `[VERIFICAR]` |
| Cliente ideal | Dueño técnico o taller pequeño que quiere encontrar la causa sin cambiar piezas a ciegas | Supuesto `[VERIFICAR]` |
| Prueba de autoridad | Código público, 183 pruebas automáticas y evidencia con un Hyundai Elantra 2016 | El caso real necesita documentarse `[VERIFICAR]` |
| Tráfico | Sin datos | Falta Search Console |

**Sobre ingresos y leads:** la app es gratuita y no hay ninguna oferta de pago. La conversión de este plan es la **descarga del instalador**. Si quieres ingresos, define antes qué se vende (por ejemplo, soporte para talleres). Dos condiciones a revisar: OBDb pide que le escribas antes de un producto comercial con sus datos, y GitHub Pages limita el uso para negocios en línea `[VERIFICAR]`.

## Auditoría: estado actual

| Área | Hallazgo | Impacto | Prioridad |
|---|---|---|---|
| Indexación | La búsqueda de la web no devolvió ninguna página propia. Confírmalo en Search Console | Sin índice no hay clics ni citas en la IA de Google | P0 |
| URL | `Vektor-odb` está mal escrito | Debilita la marca y los enlaces futuros | P0 |
| `robots.txt` | Da 404 en la raíz. Google exige que esté en la raíz del host, y tu proyecto vive en una subcarpeta | No hay control sobre rastreadores | P0 |
| Sitemap y canonical | No existen. `/` e `/index.html` responden 200 con el mismo contenido | Descubrimiento lento y duplicados | P0 |
| Contenido | Dos páginas por idioma. La documentación reúne más de 8.000 palabras y 18 temas en una sola URL | No puede competir por búsquedas concretas | P0 |
| Contradicción | El manual dice que necesitas **Ubuntu**; la portada ofrece Windows, Mac y Linux | Un buscador o una IA puede citar el dato equivocado | P0 |
| Licencia | La web dice MIT, pero no hay `LICENSE` y GitHub no detecta licencia | La afirmación no se puede verificar | P0 |
| Meta de inicio | 170 caracteres en español y 169 en portugués | Puede cortarse | P1 |
| Title de inicio | 49 caracteres, sin «gratis», «PC» ni sistema operativo | Pierde la intención de descarga | P1 |
| Datos estructurados y Open Graph | No existen | Entidad ambigua y enlaces compartidos sin imagen | P1 |
| Autoría | No hay página del autor ni contacto | E-E-A-T débil | P1 |
| Ejemplo de la portada | El trim mejora con carga (+16,1 → +11,9 %), pero el MAF aparece como primera causa y la fuga de vacío como segunda | Un mecánico puede cuestionarlo, y contradice la guía P0171/P0174 | P1 |
| Hreflang | Correcto en las seis páginas, con `x-default` | Ninguno; mantener | Bien |
| HTML | Contenido completo sin JavaScript, imágenes WebP con medidas e idioma declarado | Ninguno; mantener | Bien |
| Velocidad | LCP de 0,4 s en **una** prueba de escritorio; la portada pesa unos 140 KB transferidos | No es el cuello de botella | P2 |

No pude obtener Lighthouse ni PageSpeed porque la API agotó su cuota. La medición de velocidad es de laboratorio, desde un solo equipo, y no sirve para afirmar que apruebas Core Web Vitals.

---

## 1. Arquitectura y clusters de intención

### Mapa de URLs

| URL | Rol | Intención | Búsqueda objetivo `[VERIFICAR volumen]` | Prioridad |
|---|---|---|---|---|
| `/` | Pilar | Transaccional | programa diagnóstico OBD2 gratis para PC | P0 |
| `/descargar/` | Conversión | Transaccional | descargar Vektor OBD | P0 |
| `/vlinker-fs/` | Pilar de adaptador | Transaccional | software vLinker FS USB | P0 |
| `/linux/` | Satélite | Transaccional | programa OBD2 Linux, OBD2 Ubuntu | P1 |
| `/mac/` | Satélite | Transaccional | programa OBD2 para Mac | P1 |
| `/comparar/forscan-alternativa/` | Satélite | Comparativa | alternativa a FORScan Mac / Linux | P1 |
| `/comparar/programas-obd2-pc/` | Pilar | Comparativa | mejor programa OBD2 para PC | P2 |
| `/guias/` | Índice | Informacional | Navegación | P1 |
| `/guias/p0171-p0174-mezcla-pobre/` | Satélite | Informacional | P0171 y P0174 juntos | P0 |
| `/guias/luz-airbag-abs-sin-codigo/` | Satélite | Informacional | luz airbag y escáner sin códigos | P1 |
| `/guias/mode-06/` | Satélite | Informacional | qué es Mode 06 | P2 |
| `/casos/elantra-2016-airbag/` | Prueba | Informacional | Caso real y autoridad `[VERIFICAR datos y permiso]` | P1 |
| `/docs/<tema>/` | Soporte | Uso | Una página por capítulo del manual | P1 |
| `/acerca/` | Confianza | Marca | quién hace Vektor OBD | P1 |
| `/privacidad/` | Confianza | Marca | qué datos salen a internet | P1 |

Inglés usa `/en/…` y portugués `/pt/…`. Publica una traducción solo cuando esté completa.

**Por dónde es más viable competir:** empieza por **vLinker FS**, **Linux** y **Mac**. FORScan solo tiene versión para Windows `[VERIFICAR]`, y la página de descargas de OBD Auto Doctor lista Windows y macOS, no Linux. En códigos sueltos ya compiten Kelley Blue Book, O'Reilly y RepairPal; ahí solo entra con datos propios.

**No generes una página por cada uno de los 9.533 códigos.** Serían textos casi iguales a los de OBDex, sin experiencia propia, y Google puede tratarlos como contenido masivo de poco valor.

### Canibalizaciones

| Conflicto | Decisión |
|---|---|
| `/` y `/index.html` | Canonical a `/` y todos los enlaces internos a `/` |
| `/` y `/descargar/` | Inicio: categoría. Descargar: marca + instalación |
| `/vlinker-fs/` y `/linux/`, `/mac/` | La primera responde por el adaptador; las otras, por el sistema |
| Las dos comparativas | FORScan solo en su página; la general la resume y enlaza |
| `docs.html` y `/docs/<tema>/` | Convierte `docs.html` en índice y mueve cada capítulo a su URL |
| Docs de módulos y guía del airbag | Docs: cómo usar la pantalla. Guía: por qué ocurre el problema |
| Web y manual en GitHub | Enlaza siempre a la web desde el README. No puedes poner canonical en GitHub |

---

## 2. On-page y E-E-A-T

### Titles y metas en español

| URL | Title | Car. | Meta descripción | Car. |
|---|---|---|---|---|
| `/` | Vektor OBD: diagnóstico OBD2 gratis para PC con IA | 50 | App gratuita de diagnóstico OBD2 para Windows, Mac y Linux con vLinker FS: datos en vivo, códigos de airbag y ABS, y un copiloto de IA opcional. | 144 |
| `/descargar/` | Descargar Vektor OBD para Windows, Mac y Linux | 46 | Descarga gratis Vektor OBD: instalador para Windows 10/11, macOS con chip M y Ubuntu 24.04. Incluye simulador para probarlo sin auto. | 133 |
| `/vlinker-fs/` | Software para vLinker FS USB en Windows, Mac y Linux | 52 | Usa tu vLinker FS USB para ver datos en vivo y leer códigos de motor, airbag y ABS. Conexión paso a paso en Windows, Mac y Ubuntu. | 130 |
| `/linux/` | Programa OBD2 para Linux y Ubuntu, gratis \| Vektor OBD | 54 | Diagnóstico OBD2 nativo en Ubuntu 24.04 con vLinker FS USB: paquete .deb, datos en vivo, códigos de módulos y línea de comandos. | 128 |
| `/mac/` | Programa OBD2 para Mac con chip M, gratis \| Vektor OBD | 54 | Lee códigos y datos en vivo de tu auto desde un Mac con chip M y un vLinker FS USB. App nativa y gratuita; la IA es opcional. | 125 |
| `/comparar/forscan-alternativa/` | Alternativa a FORScan para Mac y Linux: qué cambia | 50 | FORScan o Vektor OBD: sistemas, marcas, lectura de módulos, codificación e IA. Cuál te conviene según tu auto y tu computadora. | 127 |
| `/comparar/programas-obd2-pc/` | Programas OBD2 para PC: comparativa y cuál elegir | 49 | Comparamos programas OBD2 para computadora por sistema, adaptador, funciones gratuitas, módulos e IA. Incluye los límites de Vektor OBD. | 136 |
| `/guias/p0171-p0174-mezcla-pobre/` | P0171 y P0174: fuga de vacío, MAF o combustible | 47 | Cómo distinguir una fuga de vacío, un MAF sucio o baja presión de combustible con los fuel trims en ralentí y con carga. | 120 |
| `/guias/luz-airbag-abs-sin-codigo/` | Luz de airbag o ABS y el escáner no muestra códigos | 51 | Por qué un lector OBD2 básico no ve los códigos de airbag, ABS o llantas, y cómo leer el módulo correcto sin borrar nada. | 121 |
| `/guias/mode-06/` | Mode 06 OBD2: detecta fallas antes del check engine | 51 | Qué es Mode 06, cómo leer el valor, el límite y el margen de cada prueba, y cómo usarlo para ver fallas incipientes. | 116 |

### Titles y metas en inglés

| URL | Title | Car. | Meta descripción | Car. | H1 |
|---|---|---|---|---|---|
| `/en/` | Vektor OBD: free OBD2 software for PC with an AI copilot | 56 | Free OBD2 diagnostics for Windows, Mac and Linux with the vLinker FS: live data, airbag and ABS codes, and an optional AI copilot. | 130 | OBD2 diagnostics on your computer, backed by measured evidence |
| `/en/download/` | Download Vektor OBD for Windows, Mac and Linux | 46 | Free installers for Windows 10/11, Apple silicon Macs and Ubuntu 24.04. A built-in simulator lets you try it without a car. | 123 | Download Vektor OBD |
| `/en/vlinker-fs/` | vLinker FS USB software for Windows, Mac and Linux | 50 | Read live data plus engine, airbag and ABS codes with your vLinker FS USB. Step-by-step setup for Windows, Mac and Ubuntu. | 122 | Free software for the vLinker FS USB |
| `/en/linux/` | OBD2 software for Linux and Ubuntu, free \| Vektor OBD | 53 | Native OBD2 diagnostics on Ubuntu 24.04 with a vLinker FS USB: .deb package, live data, module codes and a command line. | 120 | Native OBD2 diagnostics on Linux |
| `/en/mac/` | OBD2 software for Apple silicon Macs \| Vektor OBD | 49 | Read codes and live data from an Apple silicon Mac with a vLinker FS USB. Free native app; the AI copilot is optional. | 118 | OBD2 diagnostics on an Apple silicon Mac |
| `/en/compare/forscan-alternative/` | FORScan alternative for Mac and Linux: what changes | 51 | FORScan or Vektor OBD: systems, makes, module reading, coding and AI. Which one fits your car and your computer. | 112 | FORScan alternative on Mac and Linux |
| `/en/guides/p0171-p0174-lean/` | P0171 and P0174: vacuum leak, MAF or fuel pressure? | 51 | Tell a vacuum leak from a dirty MAF or low fuel pressure by comparing fuel trims at idle and under load. | 104 | P0171 and P0174: find the cause with fuel trims |

### Encabezados y respuestas directas

Coloca cada respuesta justo debajo de su H2, visible y sin acordeón. Todas tienen entre 40 y 65 palabras.

#### `/`

```text
H1 Diagnóstico OBD2 en tu computadora, con evidencia medida
  H2 ¿Qué es Vektor OBD?
  H2 Del testigo encendido a la prueba que lo confirma
    H3 Datos en vivo
    H3 Códigos de todos los módulos
    H3 Copiloto de IA
    H3 Antes y después
  H2 Qué necesitas
  H2 Descargar
  H2 Preguntas frecuentes
```

```html
<h2>¿Qué es Vektor OBD?</h2>
<p>Vektor OBD es una aplicación gratuita de diagnóstico automotriz para Windows, macOS con chip M y Ubuntu. Funciona con el adaptador vLinker FS USB: muestra sensores en vivo, lee códigos del motor y de módulos como airbag o ABS, y graba sesiones. Un copiloto de IA opcional propone causas probables a partir de los valores medidos, usando tu propia API key.</p>
```

#### `/descargar/`

```text
H1 Descargar Vektor OBD
  H2 Elige tu sistema
    H3 Windows 10 y 11
    H3 macOS con chip M
    H3 Ubuntu 24.04 o posterior
  H2 Por qué aparece un aviso al instalar
  H2 Verificar la descarga con SHA-256
  H2 Probar sin auto
```

```html
<h2>¿Cómo se instala Vektor OBD?</h2>
<p>Descarga el instalador de tu sistema: .exe para Windows 10 u 11, .dmg para Mac con chip M o .deb para Ubuntu 24.04. Ya incluye todo lo necesario. Como los instaladores no tienen firma digital, Windows y macOS muestran un aviso la primera vez. Después puedes abrir el simulador y recorrer la aplicación sin conectar un auto.</p>
```

#### `/vlinker-fs/`

```text
H1 Software gratuito para el vLinker FS USB
  H2 ¿Qué puedes hacer con un vLinker FS USB?
  H2 Conectarlo en Windows (puerto COM)
  H2 Conectarlo en Mac
  H2 Conectarlo en Ubuntu (dialout y brltty)
  H2 HS-CAN y MS-CAN
  H2 Si no aparece el puerto
```

```html
<h2>¿Qué puedes hacer con un vLinker FS USB?</h2>
<p>Con un vLinker FS USB y Vektor OBD puedes ver sensores en vivo, leer códigos del motor y consultar otros módulos, como airbag, ABS o presión de llantas. También puedes grabar mientras manejas y comparar una reparación antes y después. El adaptador aparece como puerto COM en Windows, cu.usbserial en Mac y ttyUSB en Ubuntu.</p>
```

#### `/linux/`

```text
H1 Diagnóstico OBD2 nativo en Linux
  H2 ¿Se puede hacer diagnóstico OBD2 en Linux?
  H2 Instalar el paquete .deb
  H2 Permisos del puerto USB
  H2 El conflicto con brltty
  H2 Usarlo desde la terminal
  H2 Monitor CAN y exportación candump
```

```html
<h2>¿Se puede hacer diagnóstico OBD2 en Linux?</h2>
<p>Sí. Vektor OBD se instala en Ubuntu 24.04 o posterior con un paquete .deb y se comunica directamente con el adaptador vLinker FS USB, sin máquina virtual ni Wine. Tu usuario debe pertenecer al grupo dialout para abrir el puerto. Incluye interfaz gráfica, comandos de terminal y un simulador para probarlo sin auto.</p>
```

#### `/mac/`

```text
H1 Diagnóstico OBD2 en Mac con chip M
  H2 ¿Qué necesitas para usar OBD2 en un Mac?
  H2 Instalar y permitir la app
  H2 Conectar el vLinker FS
  H2 Qué puedes leer
  H2 Límites: Mac con Intel
```

```html
<h2>¿Qué necesitas para usar OBD2 en un Mac?</h2>
<p>Necesitas un Mac con chip M, un adaptador vLinker FS USB y la aplicación Vektor OBD. Instálala desde el archivo .dmg y autorízala la primera vez en Privacidad y seguridad, porque no tiene firma de Apple. Conecta el adaptador al puerto OBD-II, pon el contacto en ON y abre la app. No hay versión para Mac con Intel.</p>
```

#### `/comparar/forscan-alternativa/`

```text
H1 Alternativa a FORScan en Mac y Linux
  H2 ¿Vektor OBD reemplaza a FORScan?
  H2 Tabla comparativa
  H2 Cuándo elegir FORScan
  H2 Cuándo elegir Vektor OBD
  H2 Usar los dos con el mismo adaptador
```

```html
<h2>¿Vektor OBD reemplaza a FORScan?</h2>
<p>No para codificar ni programar módulos: Vektor OBD no hace esas funciones. Sí puede servirte si buscas leer códigos y sensores en vivo desde un Mac con chip M o Ubuntu, comparar una reparación o consultar un copiloto de IA. Si tienes un Ford y necesitas configuración, pruebas activas o programación, FORScan es la herramienta adecuada.</p>
```

#### `/comparar/programas-obd2-pc/`

```text
H1 Programas OBD2 para PC: cómo elegir
  H2 ¿Qué programa OBD2 para PC conviene?
  H2 Tabla comparativa
  H2 Para tu garaje
  H2 Para un taller
  H2 Cómo hicimos la comparación
```

```html
<h2>¿Qué programa OBD2 para PC conviene?</h2>
<p>Depende de tu adaptador, tu sistema y lo que necesitas hacer. Para codificar un Ford, FORScan es la opción especializada. Para leer datos y códigos con un vLinker FS USB en Windows, Mac con chip M o Ubuntu, Vektor OBD es gratuito. Antes de elegir, comprueba si tu adaptador es compatible y qué funciones exigen pago.</p>
```

#### `/guias/p0171-p0174-mezcla-pobre/`

```text
H1 P0171 y P0174: cómo encontrar la causa con los fuel trims
  H2 ¿Qué significan P0171 y P0174 juntos?
  H2 Lee los trims en ralentí y con carga
    H3 Mejora con carga
    H3 Empeora con carga
    H3 Igual en todo el rango
  H2 La prueba que confirma cada causa
  H2 Comprobar la reparación
```

```html
<h2>¿Qué significan P0171 y P0174 juntos?</h2>
<p>P0171 y P0174 indican mezcla pobre en los bancos 1 y 2. Cuando aparecen juntos, conviene buscar primero una causa común: fuga de vacío, sensor MAF contaminado o baja presión de combustible. Compara los fuel trims en ralentí y con carga: si mejoran al cargar el motor, sospecha una fuga; si empeoran, revisa combustible y MAF.</p>
```

#### `/guias/luz-airbag-abs-sin-codigo/`

```text
H1 Luz de airbag o ABS encendida y sin códigos: por qué pasa
  H2 ¿Por qué mi escáner no muestra el código?
  H2 Qué módulo guarda cada testigo
  H2 Cómo leer todos los módulos
  H2 Qué significa «NO LEÍDO»
  H2 Seguridad con el airbag
```

```html
<h2>¿Por qué mi escáner no muestra el código de airbag?</h2>
<p>Porque el OBD-II genérico cubre motor y transmisión, mientras que el código del airbag está guardado en su propio módulo, el SRS. Para leerlo necesitas un programa que consulte ese módulo con protocolos como UDS o KWP2000. Que la lista del motor esté vacía no significa que el airbag funcione bien. No borres el código antes de reparar.</p>
```

#### `/guias/mode-06/`

```text
H1 Mode 06: las pruebas internas de tu auto, explicadas
  H2 ¿Qué es Mode 06?
  H2 Cómo leer valor, mínimo y máximo
  H2 Catalizador, sensores O2, EVAP y encendido
  H2 «Sin completar» no es una falla
  H2 Seguir la tendencia
```

```html
<h2>¿Qué es Mode 06?</h2>
<p>Mode 06 es el servicio OBD-II que muestra los resultados de las pruebas internas del auto, como catalizador, sensores de oxígeno, EVAP y fallas de encendido. Cada resultado incluye el valor medido y sus límites. Un valor dentro del límite, pero muy cerca de él, puede señalar una falla incipiente antes de que se encienda la luz check engine.</p>
```

### Señales de E-E-A-T

| Señal | Acción | Dónde |
|---|---|---|
| Experiencia | Documenta el Elantra 2016: síntoma, lectura, qué no se pudo leer, reparación y lectura posterior `[VERIFICAR]` | `/casos/` |
| Pericia | Si puedes, pide a un mecánico que revise las guías y publica su nombre con permiso | Guías |
| Autoridad | Enlaza a SAE, NHTSA, OBDex y boletines originales | Guías |
| Confianza | Autor, contacto, licencia, privacidad, fecha de revisión y límites | Pie y `/acerca/` |
| Transparencia | Mantén «Ejemplo del simulador» junto a toda captura simulada | Todas |
| Coherencia | Cambia el ejemplo de la portada por uno cuyo patrón apoye con claridad la primera causa | Inicio |

---

## 3. Optimización para IA (GEO)

### Qué exige cada motor

| Motor | Hecho comprobado en su documentación | Consecuencia |
|---|---|---|
| Google (AI Overviews, AI Mode) | La página debe estar indexada y poder mostrar snippet, y el sitio debe estar incluido en las funciones de IA en Search Console. No usa `llms.txt` ni exige schema | Indexación y contenido primero |
| ChatGPT | `OAI-SearchBot` controla la aparición en su búsqueda | Permitirlo |
| Claude | `Claude-SearchBot` mejora resultados y `Claude-User` visita a pedido del usuario | Permitir ambos |
| Perplexity | `PerplexityBot` alimenta la búsqueda y no entrena modelos. `Perplexity-User` suele ignorar `robots.txt` | Permitirlo |

`llms.txt` es barato y puede servir a otros agentes, pero **no mejora tu posición en Google**. Por eso es P2.

### Entidades y definiciones en texto plano

| Entidad | Definición canónica: usa siempre la misma |
|---|---|
| Vektor OBD | Aplicación de escritorio gratuita de diagnóstico OBD-II para el adaptador vLinker FS USB |
| vLinker FS USB | Adaptador OBD-II de Vgate que conecta el auto a la computadora por USB |
| Fuel trim | Corrección porcentual que aplica la computadora del motor a la cantidad de combustible |
| P0171 / P0174 | Mezcla pobre en el banco 1 / banco 2 |
| Mode 06 | Servicio OBD-II con los resultados y límites de las pruebas internas |
| UDS / KWP2000 | Protocolos para hablar con módulos concretos, como airbag o ABS |
| HS-CAN / MS-CAN | Redes CAN de alta y media velocidad del auto |
| Freeze frame | Condiciones guardadas cuando se registró un código |

### Tabla para la guía P0171/P0174

| Fuel trim total | Sospecha inicial | Prueba que ayuda a confirmarla |
|---|---|---|
| Alto en ralentí y mejora con carga | Fuga de vacío | Prueba de humo en la admisión |
| Empeora con carga | Combustible insuficiente o MAF que mide de menos | Presión de combustible y lectura del MAF |
| Alto en todo el rango | MAF, presión de combustible o fuga grande | Medir ambos antes de cambiar piezas |

Es una orientación, no un diagnóstico definitivo. Mide con el motor caliente.

### Tabla para las comparativas

| Criterio | Vektor OBD | FORScan | OBD Auto Doctor |
|---|---|---|---|
| Windows | Sí, 10/11 | Sí | Sí |
| macOS | Sí, chip M | No nativo `[VERIFICAR]` | Sí |
| Linux | Sí, Ubuntu 24.04+ | No nativo `[VERIFICAR]` | No aparece en su página de descargas |
| Precio | Gratis; la IA se paga al proveedor | `[VERIFICAR]` | Versión gratuita limitada y Premium |
| Adaptador | vLinker FS USB | `[VERIFICAR]` | `[VERIFICAR]` |
| Codificación o programación | No | Sí, según vehículo `[VERIFICAR]` | `[VERIFICAR]` |
| Copiloto de IA | Sí, opcional | `[VERIFICAR]` | No se menciona en las páginas revisadas |
| Firma digital | No | `[VERIFICAR]` | `[VERIFICAR]` |

Añade la fecha de revisión y un enlace a la fuente de cada celda.

### Preguntas frecuentes

```html
<section id="faq">
  <h2>Preguntas frecuentes</h2>
  <h3>¿Qué es Vektor OBD?</h3>
  <p>Vektor OBD es una aplicación gratuita de diagnóstico automotriz para Windows, macOS con chip M y Ubuntu. Funciona con el adaptador vLinker FS USB: muestra sensores en vivo, lee códigos del motor y de módulos como airbag o ABS, y graba sesiones. Un copiloto de IA opcional propone causas probables a partir de los valores medidos, usando tu propia API key.</p>
  <h3>¿Vektor OBD funciona sin internet?</h3>
  <p>Sí. La lectura del auto, las grabaciones, los códigos y los datos guardados funcionan sin conexión. Solo necesitan internet las consultas nuevas a NHTSA, la descarga de perfiles comunitarios, la comprobación de una API key y el copiloto de IA.</p>
  <h3>¿Qué adaptador necesito?</h3>
  <p>Vektor OBD está hecho para el vLinker FS USB. La compatibilidad con otros adaptadores ELM327 no está confirmada.</p>
  <h3>¿Cuánto cuesta la IA?</h3>
  <p>La aplicación es gratuita. El copiloto es opcional y usa tu propia API key de Claude, DeepSeek o Kimi; el proveedor te cobra el consumo según sus tarifas.</p>
  <h3>¿Se envía el VIN a la IA?</h3>
  <p>No completo: el VIN se anonimiza antes de enviarlo al proveedor de IA. Para identificar un auto nuevo, la app sí consulta el VIN completo en el servicio público vPIC de NHTSA, salvo que trabajes en modo sin conexión.</p>
  <h3>¿Puede codificar o programar módulos?</h3>
  <p>No. Vektor OBD lee datos y códigos, y puede borrar códigos con tu confirmación. No codifica, no programa módulos ni ejecuta pruebas activas.</p>
</section>
```

### `llms.txt`

Esta versión solo usa páginas que ya existen. Cambia la base cuando tengas dominio y añade las páginas nuevas al publicarlas.

```markdown
# Vektor OBD

> Free desktop app for OBD-II car diagnostics with the vLinker FS USB adapter. Runs on Windows 10/11, macOS (Apple silicon) and Ubuntu 24.04+. The AI copilot is optional and uses the user's own Claude, DeepSeek or Kimi API key.

Key facts:
- Reads live data, engine codes, Mode 06 results and codes from modules such as airbag, ABS and TPMS.
- Can clear codes after user confirmation. It does not code or program modules, or run active tests.
- Works offline, except for AI requests, new NHTSA lookups, community profile downloads and API key checks.
- The VIN is anonymized before it is sent to an AI provider.
- Includes a simulator. Screenshots and examples on the home page come from the simulator, not a real car.
- Compatibility with adapters other than the vLinker FS USB is not confirmed.

## Main pages
- [Home](https://adavidarevalo.github.io/Vektor-odb/en/): features, specifications and download
- [Manual](https://adavidarevalo.github.io/Vektor-odb/en/docs.html): full user manual
- [Releases](https://github.com/adavidarevalo/Vektor-odb/releases): installers and SHA-256 checksums

## Key topics
- [Codes from every module](https://adavidarevalo.github.io/Vektor-odb/en/docs.html#81-codes-from-every-module-airbag-abs-tire-lights)
- [Mode 06 self-tests](https://adavidarevalo.github.io/Vektor-odb/en/docs.html#11-self-tests-mode-06)
- [AI copilot](https://adavidarevalo.github.io/Vektor-odb/en/docs.html#14-ai-copilot)
- [Privacy](https://adavidarevalo.github.io/Vektor-odb/en/docs.html#17-privacy-what-goes-to-the-internet)

## Optional
- [Español](https://adavidarevalo.github.io/Vektor-odb/): sitio en español
- [Português](https://adavidarevalo.github.io/Vektor-odb/pt/): site em português
```

### `robots.txt`: visibilidad o control de entrenamiento

| Política | Ganas | Pierdes | Para Vektor OBD |
|---|---|---|---|
| **A. Permitir todo** | Búsqueda, citas y posible presencia en modelos futuros | Control sobre el entrenamiento | **Recomendada:** la marca es nueva y el código ya es público |
| B. Permitir búsqueda y bloquear entrenamiento | Citas en vivo y más control | Posible conocimiento de la marca en modelos futuros | Úsala si publicas datos propios que quieras proteger |
| C. Bloquear toda la IA | Máximo control | Visibilidad en ChatGPT, Claude y Perplexity | No conviene |

`Google-Extended` no afecta a la inclusión ni a la posición en Google Search. Para AI Overviews y AI Mode, Google remite al control de IA generativa de Search Console.

**Política A, recomendada:**

```text
User-agent: *
Allow: /

Sitemap: https://TU-DOMINIO/sitemap.xml
```

**Política B, alternativa:**

```text
# Buscadores tradicionales, búsqueda con IA y visitas a pedido del usuario
User-agent: *
User-agent: OAI-SearchBot
User-agent: ChatGPT-User
User-agent: Claude-SearchBot
User-agent: Claude-User
User-agent: PerplexityBot
Allow: /

# Entrenamiento de modelos
User-agent: GPTBot
User-agent: ClaudeBot
User-agent: Google-Extended
User-agent: CCBot
Disallow: /

Sitemap: https://TU-DOMINIO/sitemap.xml
```

- `robots.txt` es una petición, no una barrera, y no afecta a lo que ya está en GitHub.
- **Sin dominio propio**, la única opción es crear otro repositorio llamado `adavidarevalo.github.io` y poner ahí el `robots.txt`. Afectaría a todas tus páginas de GitHub.

---

## 4. Schema markup (JSON-LD)

| Esquema | Dónde | Qué esperar |
|---|---|---|
| `Organization`, `WebSite`, `SoftwareApplication` | Inicio | Aclara la entidad. **No dará estrellas**: Google exige una valoración o reseña real |
| `FAQPage` | Solo donde las preguntas sean visibles | Google retiró este resultado enriquecido el 7 de mayo de 2026. Es opcional |
| `BreadcrumbList` | Guías, comparativas y docs | Ruta en resultados |
| `TechArticle` | Guías y casos | Autor y fechas claras |

Uso `SoftwareApplication` en lugar de `Product` o `Service`, porque describe mejor una app gratuita. No añadas `aggregateRating` hasta tener reseñas reales y visibles.

### Inicio

```html
<script type="application/ld+json">
{
  "@context": "https://schema.org",
  "@graph": [
    {
      "@type": "Organization",
      "@id": "https://TU-DOMINIO/#org",
      "name": "Vektor OBD",
      "url": "https://TU-DOMINIO/",
      "logo": "https://TU-DOMINIO/img/logo-512.png",
      "founder": {
        "@id": "https://TU-DOMINIO/#autor"
      },
      "sameAs": [
        "https://github.com/adavidarevalo/Vektor-odb"
      ]
    },
    {
      "@type": "Person",
      "@id": "https://TU-DOMINIO/#autor",
      "name": "[TU_NOMBRE]",
      "url": "https://TU-DOMINIO/acerca/",
      "sameAs": [
        "https://github.com/adavidarevalo"
      ]
    },
    {
      "@type": "WebSite",
      "@id": "https://TU-DOMINIO/#web",
      "url": "https://TU-DOMINIO/",
      "name": "Vektor OBD",
      "inLanguage": "es",
      "publisher": {
        "@id": "https://TU-DOMINIO/#org"
      }
    },
    {
      "@type": "SoftwareApplication",
      "@id": "https://TU-DOMINIO/#app",
      "name": "Vektor OBD",
      "url": "https://TU-DOMINIO/",
      "description": "App gratuita de diagnóstico OBD2 para Windows, Mac y Linux con vLinker FS: datos en vivo, códigos de airbag y ABS, y un copiloto de IA opcional.",
      "applicationCategory": "UtilitiesApplication",
      "operatingSystem": "Windows 10, Windows 11, macOS (Apple silicon), Ubuntu 24.04",
      "softwareVersion": "0.1.0",
      "downloadUrl": "https://TU-DOMINIO/descargar/",
      "releaseNotes": "https://github.com/adavidarevalo/Vektor-odb/releases/tag/v0.1.0",
      "image": "https://TU-DOMINIO/img/hero.webp",
      "inLanguage": [
        "es",
        "en",
        "pt"
      ],
      "isAccessibleForFree": true,
      "offers": {
        "@type": "Offer",
        "price": 0,
        "priceCurrency": "USD"
      },
      "publisher": {
        "@id": "https://TU-DOMINIO/#org"
      }
    }
  ]
}
</script>
```

### Preguntas frecuentes

```html
<script type="application/ld+json">
{
  "@context": "https://schema.org",
  "@type": "FAQPage",
  "mainEntity": [
    {
      "@type": "Question",
      "name": "¿Qué es Vektor OBD?",
      "acceptedAnswer": {
        "@type": "Answer",
        "text": "Vektor OBD es una aplicación gratuita de diagnóstico automotriz para Windows, macOS con chip M y Ubuntu. Funciona con el adaptador vLinker FS USB: muestra sensores en vivo, lee códigos del motor y de módulos como airbag o ABS, y graba sesiones. Un copiloto de IA opcional propone causas probables a partir de los valores medidos, usando tu propia API key."
      }
    },
    {
      "@type": "Question",
      "name": "¿Vektor OBD funciona sin internet?",
      "acceptedAnswer": {
        "@type": "Answer",
        "text": "Sí. La lectura del auto, las grabaciones, los códigos y los datos guardados funcionan sin conexión. Solo necesitan internet las consultas nuevas a NHTSA, la descarga de perfiles comunitarios, la comprobación de una API key y el copiloto de IA."
      }
    },
    {
      "@type": "Question",
      "name": "¿Qué adaptador necesito?",
      "acceptedAnswer": {
        "@type": "Answer",
        "text": "Vektor OBD está hecho para el vLinker FS USB. La compatibilidad con otros adaptadores ELM327 no está confirmada."
      }
    },
    {
      "@type": "Question",
      "name": "¿Cuánto cuesta la IA?",
      "acceptedAnswer": {
        "@type": "Answer",
        "text": "La aplicación es gratuita. El copiloto es opcional y usa tu propia API key de Claude, DeepSeek o Kimi; el proveedor te cobra el consumo según sus tarifas."
      }
    },
    {
      "@type": "Question",
      "name": "¿Se envía el VIN a la IA?",
      "acceptedAnswer": {
        "@type": "Answer",
        "text": "No completo: el VIN se anonimiza antes de enviarlo al proveedor de IA. Para identificar un auto nuevo, la app sí consulta el VIN completo en el servicio público vPIC de NHTSA, salvo que trabajes en modo sin conexión."
      }
    },
    {
      "@type": "Question",
      "name": "¿Puede codificar o programar módulos?",
      "acceptedAnswer": {
        "@type": "Answer",
        "text": "No. Vektor OBD lee datos y códigos, y puede borrar códigos con tu confirmación. No codifica, no programa módulos ni ejecuta pruebas activas."
      }
    }
  ]
}
</script>
```

### Ruta de navegación

```html
<script type="application/ld+json">
{
  "@context": "https://schema.org",
  "@type": "BreadcrumbList",
  "itemListElement": [
    {
      "@type": "ListItem",
      "position": 1,
      "name": "Inicio",
      "item": "https://TU-DOMINIO/"
    },
    {
      "@type": "ListItem",
      "position": 2,
      "name": "Guías",
      "item": "https://TU-DOMINIO/guias/"
    },
    {
      "@type": "ListItem",
      "position": 3,
      "name": "P0171 y P0174"
    }
  ]
}
</script>
```

### Artículo

```html
<script type="application/ld+json">
{
  "@context": "https://schema.org",
  "@type": "TechArticle",
  "headline": "P0171 y P0174: cómo encontrar la causa con los fuel trims",
  "description": "Cómo distinguir una fuga de vacío, un MAF sucio o baja presión de combustible con los fuel trims en ralentí y con carga.",
  "inLanguage": "es",
  "mainEntityOfPage": "https://TU-DOMINIO/guias/p0171-p0174-mezcla-pobre/",
  "image": "https://TU-DOMINIO/img/01-parked.webp",
  "datePublished": "[AAAA-MM-DD]",
  "dateModified": "[AAAA-MM-DD]",
  "author": {
    "@type": "Person",
    "@id": "https://TU-DOMINIO/#autor",
    "name": "[TU_NOMBRE]",
    "url": "https://TU-DOMINIO/acerca/"
  },
  "publisher": {
    "@type": "Organization",
    "@id": "https://TU-DOMINIO/#org",
    "name": "Vektor OBD",
    "logo": {
      "@type": "ImageObject",
      "url": "https://TU-DOMINIO/img/logo-512.png"
    }
  },
  "about": [
    {
      "@type": "Thing",
      "name": "P0171"
    },
    {
      "@type": "Thing",
      "name": "P0174"
    },
    {
      "@type": "Thing",
      "name": "Fuel trim"
    }
  ]
}
</script>
```

Antes de publicar: reemplaza `[TU_NOMBRE]` y las fechas, crea `/acerca/`, `/descargar/` e `img/logo-512.png`, y valida en [Schema.org](https://validator.schema.org/) y en la [prueba de Google](https://search.google.com/test/rich-results).

---

## 5. SEO técnico y rendimiento

| # | Arreglo | Impacto | Esfuerzo | Listo cuando… |
|---|---|---|---|---|
| 1 | Renombrar el repositorio a `Vektor-obd` y actualizar `web/build.py` y `web/site.js` | Alto | Bajo | La web, las descargas y el selector de idioma funcionan en la URL nueva |
| 2 | Configurar dominio propio con HTTPS | Alto | Bajo + coste del dominio | Todas las páginas responden 200 en el dominio |
| 3 | Search Console y Bing Webmaster Tools | Alto | Bajo | Propiedad verificada y sitemap aceptado |
| 4 | `robots.txt`, `sitemap.xml` y canonical por página | Alto | Bajo | Una URL canónica por página |
| 5 | Corregir «Ubuntu» en el manual y añadir `LICENSE` | Alto | Bajo | Web, manual y GitHub dicen lo mismo |
| 6 | Dividir la documentación por temas | Alto | Medio | Cada capítulo tiene URL, title y H1 propios |
| 7 | Open Graph, imagen social y JSON-LD | Medio | Bajo | Los validadores no dan errores |
| 8 | Firma digital de los instaladores | Alto en conversión | Alto | Windows y macOS no bloquean la instalación |
| 9 | Alojar las fuentes en la propia web | Bajo | Bajo | No hay peticiones a Google Fonts |
| 10 | `fetchpriority="high"` y versión móvil de la imagen principal | Bajo | Bajo | El móvil descarga una imagen menor de 1.724 px |
| 11 | Página 404 propia | Bajo | Bajo | Enlaza a inicio, descargar y guías |

**Orden importante:** haz 1 y 2 juntos y antes que 3. Renombrar el repositorio cambia la URL de Pages y no debes contar con una redirección desde la anterior. GitHub sí redirige las URLs del repositorio `[VERIFICAR]`.

### Cabecera para cada página

```html
<link rel="canonical" href="https://TU-DOMINIO/vlinker-fs/">
<link rel="alternate" hreflang="es" href="https://TU-DOMINIO/vlinker-fs/">
<link rel="alternate" hreflang="en" href="https://TU-DOMINIO/en/vlinker-fs/">
<link rel="alternate" hreflang="x-default" href="https://TU-DOMINIO/vlinker-fs/">
<meta property="og:type" content="website">
<meta property="og:site_name" content="Vektor OBD">
<meta property="og:title" content="Software para vLinker FS USB en Windows, Mac y Linux">
<meta property="og:description" content="Datos en vivo y códigos de motor, airbag y ABS con tu vLinker FS USB.">
<meta property="og:url" content="https://TU-DOMINIO/vlinker-fs/">
<meta property="og:image" content="https://TU-DOMINIO/img/social-1200x630.png">
<meta name="twitter:card" content="summary_large_image">
```

El canonical apunta a la propia página en cada idioma. No pongas hreflang hacia una traducción que no exista.

### Enlaces internos

| Desde | Texto del enlace | Hacia |
|---|---|---|
| Inicio | software para vLinker FS USB | `/vlinker-fs/` |
| Inicio | leer códigos de airbag y ABS | `/guias/luz-airbag-abs-sin-codigo/` |
| vLinker FS | instalar Vektor OBD en Ubuntu | `/linux/` |
| Linux y Mac | descargar el instalador gratuito | `/descargar/` |
| P0171/P0174 | comparar los fuel trims antes y después | `/docs/comparar-sesiones/` |
| Luz de airbag | conectar el vLinker FS para leer módulos | `/vlinker-fs/` |
| Comparativa FORScan | diagnóstico OBD2 en Mac con chip M | `/mac/` |
| Todas las guías | probar con el simulador, sin auto | `/descargar/#simulador` |

---

## 6. Plan de autoridad

| Canal | Acción concreta | Condición | Prioridad |
|---|---|---|---|
| GitHub | Añadir descripción, temas (`obd2`, `elm327`, `can-bus`, `uds`, `automotive`) y licencia | Hoy están vacíos | P0 |
| AlternativeTo | Crear la ficha y proponerla como alternativa a FORScan, con sus límites | Debe aprobarse | P1 |
| Vgate | Pedir que incluyan Vektor OBD entre los programas compatibles | Demostración con un auto real | P1 |
| OBDex y OBDb | Contarles cómo usas sus datos y preguntar si listan proyectos | Escribir antes a `obdb@clutch.engineering` | P1 |
| Comunidad Linux | Tutorial de vLinker FS en Ubuntu, incluidos `dialout` y `brltty` | Que sea útil sin instalar la app | P1 |
| Foros y Reddit | Responder preguntas con lecturas reales y declarar que eres el autor | Respetar las normas de autopromoción | P1 |
| Show HN / Product Hunt | Lanzar con una demo del simulador | Después de corregir licencia y URL | P2 |
| YouTube | Pedir a mecánicos que lo prueben, sin pagar por una opinión positiva | Instalador estable | P2 |
| winget, Homebrew o Flathub | Publicar donde se admita | Revisar requisitos de firma `[VERIFICAR]` | P2 |

**Digital PR con datos propios:** analiza los recalls, quejas y boletines públicos de NHTSA. Un tema posible es «qué sistemas concentran más boletines por marca». Publica el método, la fecha, el código y los límites. Las quejas no equivalen a tasas de falla, porque dependen de cuántos autos hay en circulación.

**Reseñas:** pídelas después de una reparación confirmada y a todos por igual. No ofrezcas incentivos ni escribas reseñas propias.

### Mensaje para Vgate

```text
Subject: Free desktop software for the vLinker FS USB (Windows, Mac, Linux)

Hello,

I develop Vektor OBD, a free desktop app built for the vLinker FS USB. It reads
live data, engine codes and module codes, and runs natively on Windows, Apple
silicon Macs and Ubuntu.

Would you consider listing it among the software compatible with the adapter?
I can send a short demo recorded on a real car.

Website: https://TU-DOMINIO/en/
Source code: https://github.com/adavidarevalo/Vektor-odb

[TU_NOMBRE]
```

---

## 7. Roadmap de 90 días

| Plazo | Acción | Impacto | Esfuerzo | KPI |
|---|---|---|---|---|
| **Días 1–30** | Nombre de la URL, dominio, licencia y corrección del manual | Alto | Bajo | 0 contradicciones entre web, manual y GitHub |
| | Search Console, sitemap, canonical y `robots.txt` | Alto | Bajo | Páginas enviadas e indexadas |
| | Publicar inicio, descargar, vLinker FS y P0171/P0174 en español | Alto | Medio | 4 páginas indexadas |
| | Registrar línea base de descargas y prompts | Alto | Bajo | Línea base con fecha |
| **Días 31–60** | Linux, Mac, FORScan y guía de airbag | Alto | Medio | Impresiones sin marca y clics a descargar |
| | Dividir la documentación | Alto | Medio | Capítulos indexados |
| | Versión inglesa de las páginas P0 | Alto | Medio | Impresiones en inglés |
| | Caso del Elantra 2016 y página del autor | Medio | Medio | Caso con datos verificables |
| | AlternativeTo, Vgate y tutorial de Linux | Medio | Bajo | Menciones reales conseguidas |
| **Días 61–90** | Comparativa general y Mode 06 | Medio | Medio | Clics informacionales a descargar |
| | Estudio con datos de NHTSA | Medio | Alto | Dominios que lo citan |
| | Decidir la firma digital según descargas y abandonos | Alto | Alto | Instalaciones completadas `[VERIFICAR forma de medir]` |
| | Reescribir páginas con impresiones y pocos clics | Alto | Bajo | CTR antes y después |

### KPIs

| KPI | Fuente | Frecuencia | Línea base |
|---|---|---|---|
| Descargas por sistema | API de GitHub Releases | Semanal | Registrar hoy |
| Clics en «Descargar» | Analítica sin cookies `[elegir herramienta]` | Semanal | Sin medir |
| Clics e impresiones sin marca | Search Console | Semanal | Sin medir |
| Páginas indexadas | Search Console | Semanal | Sin medir |
| Visitas desde ChatGPT, Claude y Perplexity | Analítica por referente | Mensual | Sin medir |
| Prompts que mencionan o citan Vektor OBD | Panel manual | Mensual | Sin medir |
| Dominios que enlazan | Search Console | Mensual | Sin medir |

No fijo metas de tráfico porque no hay línea base. Ponlas el día 30 con tus primeros datos.

**Contar descargas:**

```bash
curl -s https://api.github.com/repos/adavidarevalo/Vektor-odb/releases | python3 -c "import json,sys; [print(r['tag_name'], a['name'], a['download_count']) for r in json.load(sys.stdin) for a in r['assets']]"
```

El contador de GitHub no distingue personas de descargas automáticas ni confirma instalaciones.

### Panel de prompts

Haz cada pregunta una vez al mes en ChatGPT, Claude, Perplexity y Google AI Mode, en una sesión nueva. Repite tres veces, porque las respuestas varían.

```csv
fecha,motor,idioma,prompt,intento,menciona_vektor,cita_web,url_citada,posicion,dato_incorrecto
,,es,"programa OBD2 gratis para PC con vLinker FS USB",1,,,,,
,,es,"alternativa a FORScan para Mac",1,,,,,
,,es,"cómo leer códigos OBD2 en Ubuntu",1,,,,,
,,es,"P0171 y P0174 juntos: fuga de vacío o MAF",1,,,,,
,,es,"luz de airbag encendida pero el escáner no muestra códigos",1,,,,,
,,es,"qué es Mode 06 en OBD2",1,,,,,
,,en,"best software for vLinker FS USB on Mac",1,,,,,
,,en,"OBD2 software for Linux with a GUI",1,,,,,
,,en,"open source OBD2 app with AI diagnosis",1,,,,,
,,en,"what is Vektor OBD",1,,,,,
```

---

## Fuentes

**Documentación oficial:** [rastreadores de OpenAI](https://developers.openai.com/api/docs/bots) · [rastreadores de Anthropic](https://support.claude.com/en/articles/8896518-does-anthropic-crawl-data-from-the-web-and-how-can-site-owners-block-the-crawler) · [rastreadores de Perplexity](https://docs.perplexity.ai/guides/bots) · [Google-Extended](https://developers.google.com/crawling/docs/google-extended) · [guía de Google para IA](https://developers.google.com/search/docs/fundamentals/ai-optimization-guide) · [SoftwareApplication](https://developers.google.com/search/docs/appearance/structured-data/software-app) · [cambios en Google Search](https://developers.google.com/search/updates) · [ubicación de robots.txt](https://developers.google.com/search/docs/crawling-indexing/robots/create-robots-txt)

**Mercado y técnica:** [OBD Auto Doctor, descargas](https://www.obdautodoctor.com/download/) · [OBD Auto Doctor, precios](https://www.obdautodoctor.com/pricing/) · [alternativas a FORScan](https://alternativeto.net/software/forscan/) · [MOTOR: fuel trims (PDF)](https://www.motor.com/wp-content/uploads/6_Fuel_0716.pdf) · [P0171/P0174 en RepairPal](https://repairpal.com/OBD-Code-P0171-and-P0174)
