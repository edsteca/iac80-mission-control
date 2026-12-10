# IAC80 · CAMELOT2 Mission Control — Real-Time Observatory Dashboard

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Astropy](https://img.shields.io/badge/Astropy-6.0%2B-F97316)
![License: MIT](https://img.shields.io/badge/License-MIT-22C55E)
![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-64748B)

Monitor web local en tiempo real (`http://127.0.0.1:8765`) diseñado como tablero de control y proyección en vivo durante campañas de observación astronómica remota en el **Telescopio IAC80 (0.82 m) + cámara CAMELOT2** del **Observatorio del Teide (OT, Tenerife, 2390 m)**.

> **Proyecto público de referencia** creado por **Edward Steven Camelo Castillo (Edward Camelo)** bajo licencia **MIT** para su reutilización y adaptación en prácticas observacionales, docencia y operación remota de telescopios.

---

## Capacidades Principales

- **Relojes sincronizados en 5 escalas:** Tiempo Universal (`UT`), Tiempo Sidéreo Local Aparente (`LST OT`), `COT (UT-5)`, `CLST (UT-3)` y `CET (UT+1)` con compensación de reloj servidor-cliente cada `1 s`.
- **Semáforo operativo de cúpula (IAC80):** evaluación continua de humedad relativa (`> 80 %` cierre), viento medio (`35–45 km/h` restricción acimutal `±40°`, `> 45 km/h` cierre), rachas (`> 55 km/h`), nubosidad por capas (`baja / media / alta`) y polvo sahariano (`CAMS`).
- **Efemérides exactas en vivo (`Astropy`):** altura, acimut, masa de aire $X$, ángulo horario `HA`, tiempo restante hasta el límite mecánico Oeste (`+5h 13m`), separación lunar, conflicto acimutal con el viento y generación de comandos `POINT = HH MM SS.ss +DD MM SS.s` listos para copiar en **CCD-Cap**.
- **Gráficos SVG nocturnos sin dependencias externas:** curvas de altura (`18:00–07:00 UT`) con referencias en `30°` ($X=2.0$) y `41.8°` ($X=1.5$), trayectoria lunar y meteograma horario (`17:00–08:00 UT`), con marcador dinámico `AHORA`.
- **Cabina local + Calculadora fotométrica `MODE 0`:** registro persistente en `localStorage` (*seeing* DIMMA, humedad de cúpula, filtro Pos. 6), exportador directo de filas Markdown para *Night Log*, reescalado lineal de exposición a `35 000 ADU` y conversión `FWHM (px → ")` (`0.322"/px`).

---

## Arquitectura de la Solución

### 1. Vista de Componentes y Capas

```mermaid
flowchart TB
    subgraph EXT["Fuentes Externas y Catálogo"]
        OpenMeteo["Open-Meteo Dual Forecast (ECMWF IFS 9km + ICON DWD)"]
        CAMS["Open-Meteo Air Quality API (Copernicus CAMS Calima)"]
        Catalog["Catálogo J2000 y Límites IAC80"]
    end

    subgraph BACK["Backend Local Python (live_dashboard_ot.py)"]
        HTTPServer["ThreadingHTTPServer (127.0.0.1:8765)"]
        Cache["Caché Thread-Safe (TTL 300 s + Degradación Offline)"]
        AstropyEngine["Motor Astropy (ICRS a AltAz, LST, HA, Masa de Aire, POINT)"]
        SafetyEngine["Motor de Reglas IAC80 (Semáforo Humedad, Viento, Acimut, Operador)"]
    end

    subgraph FRONT["Frontend de Proyección Zero-CDN (index.html)"]
        Clocks["5 Relojes Sincronizados (UT, LST, COT, CLST, CET)"]
        Charts["Gráficos SVG Dinámicos (Curvas de Altura y Meteograma)"]
        Cabin["Telemetría Cabina (localStorage + Exportador Night Log)"]
        Calc["Calculadora Fotométrica CAMELOT2 (MODE 0, 0.322 arcsec/px)"]
    end

    OpenMeteo -->|"JSON HTTPS cada 300 s"| Cache
    CAMS -->|"JSON HTTPS cada 300 s"| Cache
    Catalog --> AstropyEngine
    Catalog --> SafetyEngine
    Cache --> SafetyEngine
    HTTPServer -->|"/api/state"| AstropyEngine
    HTTPServer -->|"/api/state"| SafetyEngine
    AstropyEngine --> HTTPServer
    SafetyEngine --> HTTPServer
    HTTPServer -->|"GET / y JSON cada 20 s"| Clocks
    HTTPServer -->|"Curvas y Meteograma"| Charts
    HTTPServer -->|"Estado + Bloques"| Cabin
    Cabin -.->|"Persistencia local"| Cabin
    Calc -.->|"Cálculo en navegador"| Calc
```

### 2. Secuencia de Actualización en Tiempo Real

```mermaid
sequenceDiagram
    participant U as Navegador (index.html)
    participant S as Servidor Local (ThreadingHTTPServer)
    participant C as Caché Meteo (Lock + TTL 300 s)
    participant A as Motor Astropy (TEIDE_OT)
    participant O as APIs Open-Meteo (ECMWF / CAMS)

    U->>S: GET / (carga HTML + CSS + JS autocontenido)
    S-->>U: HTTP 200 (Zero-CDN)
    loop Cada 1 s en navegador
        U->>U: Actualiza relojes UT, COT, CLST, CET con serverOffsetMs
    end
    loop Cada 20 s (o botón Actualizar ahora)
        U->>S: GET /api/state
        S->>A: Calcula Sol, Luna, LST y 10 objetos en instante UTC actual
        S->>C: Solicita bundle meteorológico
        alt Caché expirada (> 300 s) o refresh=1
            C->>O: HTTPS GET Forecast + Air Quality (timeout 8 s)
            O-->>C: JSON horario y actual
        else Caché vigente
            C-->>S: Retorna última instantánea en memoria
        end
        S-->>U: JSON completo (clocks, dome_status, weather, targets, curves)
        U->>U: Renderiza semáforo, tabla y gráficos SVG
    end
```

### 3. Decisiones Técnicas y Atributos Operativos

- **Capas y Flujos:** separación estricta entre cálculo científico/astrométrico (`Astropy` en el backend), agregación meteorológica con caché, reglas operativas del observatorio y una capa de presentación en navegador totalmente estática sin frameworks ni CDNs externos.
- **Seguridad y Privacidad:**
  - Enlace por defecto exclusivo a loopback (`127.0.0.1`), sin exposición pública ni apertura de puertos externos.
  - Cero credenciales, llaves API o secretos (solo consultas HTTPS públicas sin token a Open-Meteo y cálculo astronómico local).
  - Ningún dato privado de observadores terceros ni rutas locales en el código fuente.
- **Deployment Multiplataforma:** sin compilación ni servidores externos; corre sobre Python 3.11+ estándar (`http.server.ThreadingHTTPServer`) con dos únicas dependencias científicas (`astropy` y `numpy`) y scripts de arranque automático para Windows (`iniciar_dashboard.bat`) y macOS/Linux (`iniciar_dashboard.sh`).
- **Observabilidad y Resiliencia:**
  - Endpoint `/health` (`{"ok": true}`) para monitoreo de disponibilidad.
  - Indicador en UI de antigüedad de caché (`Cache meteo: N s`) y degradación elegante: si falla la red o Open-Meteo responde con error, el servidor conserva el último estado válido en caché o marca la telemetría externa como no disponible sin interrumpir los relojes ni las efemérides `Astropy`.
  - Curvas nocturnas cacheadas por fecha de noche (`_CURVE_CACHE`) para evitar recalcular mallas temporales de 53 puntos cada 20 segundos.
- **Trade-offs de Diseño:**
  - **Modelo numérico dual (`ECMWF IFS 9 km` vs `ICON DWD`) vs. sensor físico de cúpula:** el dashboard consulta ambos modelos en paralelo porque suelen divergir en nubosidad alta/media sobre Canarias (`ICON` tiende a ser más conservador con cirros altos que `ECMWF IFS`). Además, los modelos numéricos suavizan la orografía y **pueden subestimar rachas reales de viento en la cresta de Izaña**. Por ello, el dashboard muestra un aviso explícito en el pie de página e incluye campos de cabina para registrar los valores locales del panel **Meteo-OT / DIMMA** del observatorio.
  - **SVG nativo vs. librerías JS de gráficas:** renderizar los gráficos en SVG puro elimina dependencias externas (funciona incluso en redes VPN restringidas sin acceso a CDNs) y mantiene todo el frontend en un único archivo `index.html`.

---

## Estructura del Repositorio

```text
iac80-mission-control/
├── live_dashboard_ot.py   # Servidor HTTP, cálculo Astropy, caché meteo y reglas IAC80
├── index.html             # Frontend de proyección en pantalla completa (SVG + JS nativo)
├── requirements.txt       # Dependencias mínimas (astropy, numpy)
├── iniciar_dashboard.bat  # Lanzador automático en Windows (.venv + arranque)
├── iniciar_dashboard.sh   # Lanzador automático en macOS / Linux (.venv + arranque)
├── CITATION.cff           # Metadatos de citación académica/técnica
├── LICENSE                # Licencia MIT (Copyright 2026 Edward Camelo)
└── README.md              # Documentación técnica y de arquitectura
```

---

## Inicio Rápido

### Requisitos
- **Python 3.11+** (probado en Python 3.12).
- Conexión a internet para consultar Open-Meteo (opcional: el reloj, el cronograma y las efemérides `Astropy` funcionan también sin conexión).

### Opción 1 — Windows (1 clic)
Ejecuta **`iniciar_dashboard.bat`** (o desde terminal):
```bat
iniciar_dashboard.bat
```
Si no existe `.venv`, lo crea automáticamente, instala `requirements.txt` y abre `http://127.0.0.1:8765`.

### Opción 2 — macOS / Linux
```bash
chmod +x iniciar_dashboard.sh
./iniciar_dashboard.sh
```

### Opción 3 — Instalación manual estándar (`venv`)
```bash
git clone https://github.com/edsteca/iac80-mission-control.git
cd iac80-mission-control
python -m venv .venv

# Windows:
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python live_dashboard_ot.py --port 8765

# macOS / Linux:
.venv/bin/pip install -r requirements.txt
.venv/bin/python live_dashboard_ot.py --port 8765
```

### Opciones CLI disponibles
- `--host 127.0.0.1` — dirección de escucha (por defecto `127.0.0.1`).
- `--port 8765` — puerto HTTP local (por defecto `8765`).
- `--no-browser` — inicia el servidor sin abrir el navegador automáticamente.

---

## Adaptación a Otros Telescopios u Observatorios

Para reutilizar esta solución en otro telescopio, campaña o latitud, edita las constantes iniciales en `live_dashboard_ot.py`:

1. **Coordenadas y límites mecánicos del telescopio:** `TEIDE_OT`, `DEC_MIN_DEG`, `DEC_MAX_DEG`, `HA_MIN_HR`, `HA_MAX_HR`.
2. **Umbrales meteorológicos de cierre:** `HUMIDITY_CLOSE_PCT`, `WIND_AZ_RESTRICT_MIN_KMH`, `WIND_CLOSE_KMH`, `GUST_CLOSE_KMH`.
3. **Catálogo de blancos (`TARGET_SPECS`):** objetos principales (`group="main"`) y secundarios (`group="annex"`) con coordenadas ICRS/J2000, ventana y macro.
4. **Cronograma nocturno (`SCHEDULE_BLOCKS`):** bloques horarios relativos a `00:00 UT` de la noche de observación.

---

## Autoría y Derechos (License & Copyright)

- **Autor:** **Edward Steven Camelo Castillo (Edward Camelo)** — [@edsteca](https://github.com/edsteca)
- **Licencia:** Distribuido bajo la licencia **[MIT](./LICENSE)** (`Copyright (c) 2026 Edward Steven Camelo Castillo (Edward Camelo)`).
- Si usas este proyecto como referencia en un curso, memoria observacional o instalación de observatorio, puedes citarlo mediante el archivo [`CITATION.cff`](./CITATION.cff) o el botón **Cite this repository** en GitHub.
