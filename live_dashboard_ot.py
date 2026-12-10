"""Servidor web local en tiempo real para el monitor de guardia IAC80 / CAMELOT2.

Copyright (c) 2026 Edward Steven Camelo Castillo (Edward Camelo).
Licensed under the MIT License (see LICENSE file).

Provee el estado meteorologico (Open-Meteo ECMWF + CAMS calima), efemerides en vivo
(Astropy para el Observatorio del Teide a 2390 m), semaforo operativo de cupula,
cronograma observacional y curvas nocturnas para proyeccion en pantalla o videollamada.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import threading
import time
from typing import Any
import urllib.request
import webbrowser

from astropy.coordinates import AltAz, EarthLocation, SkyCoord, get_body, get_sun
from astropy.time import Time
import astropy.units as u
import numpy as np

# Ubicacion oficial del Observatorio del Teide (IAC80)
TEIDE_OT: EarthLocation = EarthLocation(
    lat=28.30111 * u.deg,
    lon=-16.51056 * u.deg,
    height=2390.0 * u.m,
)

# Limites mecanicos del telescopio IAC80
DEC_MIN_DEG: float = -40.0
DEC_MAX_DEG: float = 84.0
HA_MIN_HR: float = -(5.0 + 11.0 / 60.0)
HA_MAX_HR: float = 5.0 + 13.0 / 60.0

# Limites meteorologicos de cierre y precaucion en el IAC80
HUMIDITY_WARN_PCT: float = 70.0
HUMIDITY_CLOSE_PCT: float = 80.0
WIND_AZ_RESTRICT_MIN_KMH: float = 35.0
WIND_CLOSE_KMH: float = 45.0
GUST_WARN_KMH: float = 45.0
GUST_CLOSE_KMH: float = 55.0
WIND_AZ_EXCLUDE_HALF_DEG: float = 40.0
DUST_MODERATE_UG_M3: float = 40.0
DUST_HIGH_UG_M3: float = 100.0

# Intervalo de cache para consultas HTTP externas (segundos)
METEO_CACHE_TTL_SEC: float = 300.0
HTTP_TIMEOUT_SEC: float = 8.0
USER_AGENT: str = "Mozilla/5.0"

OPEN_METEO_WEATHER_URL: str = (
    "https://api.open-meteo.com/v1/forecast"
    "?latitude=28.30111&longitude=-16.51056&elevation=2390"
    "&models=icon_seamless,ecmwf_ifs"
    "&current=temperature_2m,relative_humidity_2m,dew_point_2m,precipitation,"
    "cloud_cover,cloud_cover_low,cloud_cover_mid,cloud_cover_high,"
    "wind_speed_10m,wind_direction_10m,wind_gusts_10m,surface_pressure"
    "&hourly=temperature_2m,relative_humidity_2m,cloud_cover,cloud_cover_low,"
    "cloud_cover_mid,cloud_cover_high,wind_speed_10m,wind_gusts_10m,wind_direction_10m"
    "&forecast_days=2&timezone=UTC"
)

OPEN_METEO_AQ_URL: str = (
    "https://air-quality-api.open-meteo.com/v1/air-quality"
    "?latitude=28.30111&longitude=-16.51056"
    "&current=pm10,pm2_5,dust,aerosol_optical_depth"
    "&hourly=dust,aerosol_optical_depth"
    "&forecast_days=2&timezone=UTC"
)

BASE_DIR: Path = Path(__file__).resolve().parent
INDEX_HTML_PATH: Path = BASE_DIR / "index.html"


@dataclass(frozen=True)
class TargetSpec:
    """Especificacion de un objeto del programa observacional G8."""

    target_id: str
    name: str
    group: str
    ra: str
    dec: str
    owner: str
    block_ut: str
    macro: str
    filters_note: str
    color: str


@dataclass(frozen=True)
class ScheduleBlock:
    """Bloque horario del cronograma nocturno G8 en tiempo universal."""

    block_id: str
    title: str
    owner: str
    macro: str
    start_offset_min: int
    end_offset_min: int
    target_id: str | None


# Catalogo integrado G8: 5 principales + 5 objetos de anexo madrugada
TARGET_SPECS: tuple[TargetSpec, ...] = (
    TargetSpec(
        target_id="m31",
        name="M31 (Bulbo)",
        group="main",
        ra="00h42m44.3s",
        dec="+41d16m09.4s",
        owner="Turno Bloque A",
        block_ut="19:30-21:00 UT",
        macro="01_M31_BV.txt",
        filters_note="V, B + Sky SE",
        color="#38bdf8",
    ),
    TargetSpec(
        target_id="ngc772",
        name="NGC 772 / 770",
        group="main",
        ra="01h59m19.56s",
        dec="+19d00m27.5s",
        owner="Turno Bloque B",
        block_ut="21:00-22:30 UT",
        macro="02_NGC772_RVB.txt",
        filters_note="R -> V -> B (4x300s)",
        color="#a78bfa",
    ),
    TargetSpec(
        target_id="m45",
        name="M45 (Subcampo)",
        group="main",
        ra="03h47m45.0s",
        dec="+23d42m00.0s",
        owner="Turno Bloque C",
        block_ut="22:30-00:00 UT",
        macro="03_M45_BV.txt",
        filters_note="V, B (10s+60s)",
        color="#34d399",
    ),
    TargetSpec(
        target_id="m42",
        name="M42 (Trapecio)",
        group="main",
        ra="05h35m16.8s",
        dec="-05d23m15.0s",
        owner="Turno Bloque D",
        block_ut="00:00-01:30 UT",
        macro="04_M42_HDR.txt",
        filters_note="R, I + Ha + Pos.6",
        color="#fbbf24",
    ),
    TargetSpec(
        target_id="ngc2264",
        name="NGC 2264-D",
        group="main",
        ra="06h41m00.50s",
        dec="+09d33m30.0s",
        owner="Edward Camelo",
        block_ut="01:30-03:00 UT",
        macro="05_NGC2264_BVI.txt",
        filters_note="I -> V -> B (dither 10\")",
        color="#f472b6",
    ),
    TargetSpec(
        target_id="ngc520",
        name="NGC 520 (Arp 157)",
        group="annex",
        ra="01h24m35.0s",
        dec="+03d47m33.0s",
        owner="Anexo",
        block_ut="20:00-23:00 UT",
        macro="06_Anexo_Madrugada.txt",
        filters_note="B, V, R (3x300s)",
        color="#94a3b8",
    ),
    TargetSpec(
        target_id="a0620",
        name="A0620-00 (V616 Mon)",
        group="annex",
        ra="06h22m44.5s",
        dec="-00d20m45.0s",
        owner="Anexo",
        block_ut="03:00-04:30 UT",
        macro="06_Anexo_Madrugada.txt",
        filters_note="R / I (6x300s)",
        color="#94a3b8",
    ),
    TargetSpec(
        target_id="ngc2623",
        name="NGC 2623 (Arp 243)",
        group="annex",
        ra="08h38m24.0s",
        dec="+25d45m17.0s",
        owner="Anexo",
        block_ut="03:00-06:00 UT",
        macro="06_Anexo_Madrugada.txt",
        filters_note="R, V, B (4x300s)",
        color="#94a3b8",
    ),
    TargetSpec(
        target_id="mrk421",
        name="Mrk 421 (Blazar)",
        group="annex",
        ra="11h04m27.3s",
        dec="+38d12m32.0s",
        owner="Anexo",
        block_ut="03:30-06:20 UT",
        macro="06_Anexo_Madrugada.txt",
        filters_note="R, V (5x60s)",
        color="#94a3b8",
    ),
    TargetSpec(
        target_id="3c273",
        name="3C 273 (Cuasar)",
        group="annex",
        ra="12h29m06.7s",
        dec="+02d03m09.0s",
        owner="Anexo",
        block_ut="04:45-06:20 UT",
        macro="06_Anexo_Madrugada.txt",
        filters_note="R, V (30s + 300s)",
        color="#94a3b8",
    ),
)

TARGET_COORDS: dict[str, SkyCoord] = {
    spec.target_id: SkyCoord(spec.ra, spec.dec, frame="icrs")
    for spec in TARGET_SPECS
}

# Offsets en minutos desde las 00:00 UT del dia civil en que inicia la noche
SCHEDULE_BLOCKS: tuple[ScheduleBlock, ...] = (
    ScheduleBlock(
        block_id="induccion",
        title="Induccion / Conexion VPN-VNC",
        owner="Equipo Observador + Soporte OT",
        macro="Verificacion previa",
        start_offset_min=17 * 60,
        end_offset_min=18 * 60 + 10,
        target_id=None,
    ),
    ScheduleBlock(
        block_id="calibraciones",
        title="Calibraciones: 20 Bias + Sky Flats",
        owner="Equipo de Guardia",
        macro="00a_calib_bias.txt / 00b_calib_skyflats.txt",
        start_offset_min=18 * 60 + 10,
        end_offset_min=19 * 60 + 30,
        target_id=None,
    ),
    ScheduleBlock(
        block_id="bloque_a",
        title="Bloque A · M31 (Bulbo central)",
        owner="Turno Bloque A",
        macro="01_M31_BV.txt",
        start_offset_min=19 * 60 + 30,
        end_offset_min=21 * 60,
        target_id="m31",
    ),
    ScheduleBlock(
        block_id="bloque_b",
        title="Bloque B · NGC 772 / 770",
        owner="Turno Bloque B",
        macro="02_NGC772_RVB.txt",
        start_offset_min=21 * 60,
        end_offset_min=22 * 60 + 30,
        target_id="ngc772",
    ),
    ScheduleBlock(
        block_id="bloque_c",
        title="Bloque C · M45 (Subcampo seguro)",
        owner="Turno Bloque C",
        macro="03_M45_BV.txt",
        start_offset_min=22 * 60 + 30,
        end_offset_min=24 * 60,
        target_id="m45",
    ),
    ScheduleBlock(
        block_id="bloque_d",
        title="Bloque D · M42 (Orion HDR)",
        owner="Turno Bloque D",
        macro="04_M42_HDR.txt",
        start_offset_min=24 * 60,
        end_offset_min=25 * 60 + 30,
        target_id="m42",
    ),
    ScheduleBlock(
        block_id="bloque_e",
        title="Bloque E · NGC 2264-D (Spokes-Cono)",
        owner="Edward Camelo",
        macro="05_NGC2264_BVI.txt",
        start_offset_min=25 * 60 + 30,
        end_offset_min=27 * 60,
        target_id="ngc2264",
    ),
    ScheduleBlock(
        block_id="anexo",
        title="Profundizacion / Contingencia / Anexo",
        owner="Guardia madrugada",
        macro="06_Anexo_Madrugada.txt",
        start_offset_min=27 * 60,
        end_offset_min=30 * 60 + 25,
        target_id=None,
    ),
)

_METEO_LOCK: threading.Lock = threading.Lock()
_METEO_CACHE: dict[str, Any] = {
    "weather": None,
    "weather_ts": 0.0,
    "weather_error": None,
    "air_quality": None,
    "air_quality_ts": 0.0,
    "air_quality_error": None,
}

_CURVE_LOCK: threading.Lock = threading.Lock()
_CURVE_CACHE: dict[str, dict[str, Any]] = {}


def fetch_json_url(url: str) -> dict[str, Any]:
    """Descarga y decodifica un endpoint JSON externo con timeout controlado."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SEC) as response:
        payload = response.read().decode("utf-8")
    return dict(json.loads(payload))


def get_cached_meteo_bundle(force_refresh: bool = False) -> dict[str, Any]:
    """Obtiene datos de clima y calima desde Open-Meteo usando cache thread-safe."""
    now_mono = time.monotonic()
    with _METEO_LOCK:
        weather_age = now_mono - float(_METEO_CACHE["weather_ts"])
        if force_refresh or _METEO_CACHE["weather"] is None or weather_age >= METEO_CACHE_TTL_SEC:
            try:
                _METEO_CACHE["weather"] = fetch_json_url(OPEN_METEO_WEATHER_URL)
                _METEO_CACHE["weather_ts"] = now_mono
                _METEO_CACHE["weather_error"] = None
            except Exception as exc:
                _METEO_CACHE["weather_error"] = str(exc)

        aq_age = now_mono - float(_METEO_CACHE["air_quality_ts"])
        if force_refresh or _METEO_CACHE["air_quality"] is None or aq_age >= METEO_CACHE_TTL_SEC:
            try:
                _METEO_CACHE["air_quality"] = fetch_json_url(OPEN_METEO_AQ_URL)
                _METEO_CACHE["air_quality_ts"] = now_mono
                _METEO_CACHE["air_quality_error"] = None
            except Exception as exc:
                _METEO_CACHE["air_quality_error"] = str(exc)

        weather_data = _METEO_CACHE["weather"]
        aq_data = _METEO_CACHE["air_quality"]
        cache_age_sec = max(
            0,
            int(now_mono - min(float(_METEO_CACHE["weather_ts"]), float(_METEO_CACHE["air_quality_ts"])))
            if _METEO_CACHE["weather_ts"] > 0 and _METEO_CACHE["air_quality_ts"] > 0
            else 0,
        )
        return {
            "weather": weather_data,
            "weather_error": _METEO_CACHE["weather_error"],
            "air_quality": aq_data,
            "air_quality_error": _METEO_CACHE["air_quality_error"],
            "cache_age_sec": cache_age_sec,
        }


def get_observing_night_date(dt_ut: datetime) -> datetime:
    """Determina la fecha civil de inicio de la noche de observacion (corte 12:00 UT)."""
    base = dt_ut.replace(hour=0, minute=0, second=0, microsecond=0)
    if dt_ut.hour < 12:
        base = base - timedelta(days=1)
    return base


def format_offset_hhmm(offset_min: int) -> str:
    """Formatea minutos desde las 00:00 UT a reloj HH:MM UT."""
    total = offset_min % (24 * 60)
    return f"{total // 60:02d}:{total % 60:02d}"


def compass_label(deg: float | None) -> str:
    """Convierte azimut meteorologico en rosa de 8 rumbos."""
    if deg is None:
        return "--"
    dirs = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
    idx = int(((deg % 360.0) + 22.5) // 45.0) % 8
    return dirs[idx]


def angular_diff_deg(a_deg: float, b_deg: float) -> float:
    """Distancia angular minima en grados sobre el circulo [0, 180]."""
    diff = abs((a_deg - b_deg) % 360.0)
    return min(diff, 360.0 - diff)


def compute_campaign_state(dt_ut: datetime) -> dict[str, Any]:
    """Calcula bloque activo del G8, progreso y recordatorio de aviso al operador."""
    night_start = get_observing_night_date(dt_ut)
    night_label = night_start.strftime("%Y-%m-%d")
    minutes_since_night_00 = (dt_ut - night_start).total_seconds() / 60.0

    # Identificar numero de noche oficial G8 (10, 11 y 13 dic 2026)
    night_map = {
        "2026-12-10": "Noche 1 (10 -> 11 dic)",
        "2026-12-11": "Noche 2 (11 -> 12 dic)",
        "2026-12-13": "Noche 3 (13 -> 14 dic)",
    }
    campaign_night = night_map.get(night_label, f"Sesion {night_label}")

    current_block: ScheduleBlock | None = None
    next_block: ScheduleBlock | None = None
    for idx, blk in enumerate(SCHEDULE_BLOCKS):
        if blk.start_offset_min <= minutes_since_night_00 < blk.end_offset_min:
            current_block = blk
            if idx + 1 < len(SCHEDULE_BLOCKS):
                next_block = SCHEDULE_BLOCKS[idx + 1]
            break

    if current_block is not None:
        duration = float(current_block.end_offset_min - current_block.start_offset_min)
        elapsed = minutes_since_night_00 - float(current_block.start_offset_min)
        remaining = float(current_block.end_offset_min) - minutes_since_night_00
        progress_pct = max(0.0, min(100.0, (elapsed / duration) * 100.0))
        minutes_remaining = max(0, int(round(remaining)))
        operator_notice_due = 0 < minutes_remaining <= 30 and next_block is not None
        active_payload: dict[str, Any] = {
            "block_id": current_block.block_id,
            "title": current_block.title,
            "owner": current_block.owner,
            "macro": current_block.macro,
            "target_id": current_block.target_id,
            "window_ut": f"{format_offset_hhmm(current_block.start_offset_min)}-{format_offset_hhmm(current_block.end_offset_min)} UT",
            "progress_pct": round(progress_pct, 1),
            "minutes_remaining": minutes_remaining,
            "operator_notice_due": operator_notice_due,
            "next_title": next_block.title if next_block else "Cierre / Amanecer",
            "next_owner": next_block.owner if next_block else "Equipo de Guardia",
        }
    else:
        # Antes de las 17:00 UT o despues de las 06:25 UT
        if minutes_since_night_00 < SCHEDULE_BLOCKS[0].start_offset_min:
            first = SCHEDULE_BLOCKS[0]
            mins_to_start = int(round(first.start_offset_min - minutes_since_night_00))
            status_title = f"Pre-guardia · Inicio en {mins_to_start} min"
            next_title = first.title
            next_owner = first.owner
        else:
            status_title = "Cierre de noche / Post-crepusculo matutino"
            next_title = "Respaldo de datos y Night Log"
            next_owner = "Equipo de Guardia"
        active_payload = {
            "block_id": "standby",
            "title": status_title,
            "owner": "Equipo de Guardia",
            "macro": "--",
            "target_id": None,
            "window_ut": "Fuera de ventana 17:00-06:25 UT",
            "progress_pct": 0.0,
            "minutes_remaining": 0,
            "operator_notice_due": False,
            "next_title": next_title,
            "next_owner": next_owner,
        }

    return {
        "night_date": night_label,
        "campaign_night": campaign_night,
        "active_block": active_payload,
    }


def get_visibility_curves(night_date_str: str) -> dict[str, Any]:
    """Calcula y cachea curvas de altura nocturna cada 15 min (18:00 a 07:00 UT)."""
    with _CURVE_LOCK:
        cached = _CURVE_CACHE.get(night_date_str)
        if cached is not None:
            return cached

    t0 = Time(f"{night_date_str}T18:00:00", scale="utc")
    offsets_min = np.arange(0, 13 * 60 + 1, 15, dtype=float)
    grid = t0 + offsets_min * u.min
    altaz_frame = AltAz(obstime=grid, location=TEIDE_OT)

    labels_ut = [t.iso[11:16] for t in grid]
    moon_grid = get_body("moon", grid, TEIDE_OT).transform_to(altaz_frame)
    sun_grid = get_sun(grid).transform_to(altaz_frame)

    series: list[dict[str, Any]] = []
    for spec in TARGET_SPECS:
        if spec.group != "main":
            continue
        aa = TARGET_COORDS[spec.target_id].transform_to(altaz_frame)
        series.append(
            {
                "target_id": spec.target_id,
                "name": spec.name,
                "color": spec.color,
                "alt_deg": [round(float(val), 1) for val in aa.alt.deg],
            }
        )

    result = {
        "night_date": night_date_str,
        "times_ut": labels_ut,
        "offsets_hr": [round(float(m / 60.0), 3) for m in offsets_min],
        "moon_alt_deg": [round(float(val), 1) for val in moon_grid.alt.deg],
        "sun_alt_deg": [round(float(val), 1) for val in sun_grid.alt.deg],
        "targets": series,
    }
    with _CURVE_LOCK:
        # Limitar tamano del cache por fecha
        if len(_CURVE_CACHE) > 4:
            _CURVE_CACHE.clear()
        _CURVE_CACHE[night_date_str] = result
    return result


def _series_at(hourly: dict[str, Any], key: str, idx: int) -> Any:
    """Extrae de forma segura un valor horario por indice sin lanzar errores."""
    arr = hourly.get(key)
    if isinstance(arr, list) and 0 <= idx < len(arr):
        return arr[idx]
    return None


def parse_weather_summary(
    meteo_bundle: dict[str, Any],
    night_date_str: str,
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """Extrae condiciones actuales y serie horaria nocturna dual (ICON + ECMWF)."""
    w_raw = meteo_bundle.get("weather") or {}
    aq_raw = meteo_bundle.get("air_quality") or {}

    w_cur = w_raw.get("current") or {}
    aq_cur = aq_raw.get("current") or {}
    w_hourly = w_raw.get("hourly") or {}
    w_times: list[str] = w_hourly.get("time") or []

    # Localizar indice horario actual para leer capas de ECMWF IFS (9 km)
    cur_time_str = str(w_cur.get("time") or "")
    cur_hour_iso = f"{cur_time_str[:13]}:00" if len(cur_time_str) >= 13 else ""
    if cur_hour_iso and cur_hour_iso in w_times:
        cur_hour_idx = w_times.index(cur_hour_iso)
    elif w_times:
        cur_hour_idx = 0
    else:
        cur_hour_idx = -1

    weather = {
        "time_ut": w_cur.get("time"),
        "temperature_c": w_cur.get("temperature_2m"),
        "humidity_pct": w_cur.get("relative_humidity_2m"),
        "dew_point_c": w_cur.get("dew_point_2m"),
        "precipitation_mm": w_cur.get("precipitation"),
        "cloud_total_pct": w_cur.get("cloud_cover"),
        "cloud_low_pct": w_cur.get("cloud_cover_low"),
        "cloud_mid_pct": w_cur.get("cloud_cover_mid"),
        "cloud_high_pct": w_cur.get("cloud_cover_high"),
        "cloud_ecmwf_total_pct": _series_at(w_hourly, "cloud_cover_ecmwf_ifs", cur_hour_idx),
        "cloud_ecmwf_low_pct": _series_at(w_hourly, "cloud_cover_low_ecmwf_ifs", cur_hour_idx),
        "cloud_ecmwf_mid_pct": _series_at(w_hourly, "cloud_cover_mid_ecmwf_ifs", cur_hour_idx),
        "cloud_ecmwf_high_pct": _series_at(w_hourly, "cloud_cover_high_ecmwf_ifs", cur_hour_idx),
        "wind_speed_kmh": w_cur.get("wind_speed_10m"),
        "wind_gusts_kmh": w_cur.get("wind_gusts_10m"),
        "wind_dir_deg": w_cur.get("wind_direction_10m"),
        "wind_cardinal": compass_label(w_cur.get("wind_direction_10m")),
        "pressure_hpa": w_cur.get("surface_pressure"),
        "error": meteo_bundle.get("weather_error"),
    }

    air_quality = {
        "time_ut": aq_cur.get("time"),
        "pm10": aq_cur.get("pm10"),
        "pm2_5": aq_cur.get("pm2_5"),
        "dust_ug_m3": aq_cur.get("dust"),
        "aod": aq_cur.get("aerosol_optical_depth"),
        "error": meteo_bundle.get("air_quality_error"),
    }

    # Construir ventana nocturna horaria desde night_date 17:00 hasta next_day 08:00 UT
    night_start_dt = datetime.strptime(night_date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    start_iso = (night_start_dt + timedelta(hours=17)).strftime("%Y-%m-%dT%H:00")
    end_iso = (night_start_dt + timedelta(hours=32)).strftime("%Y-%m-%dT%H:00")

    aq_hourly = aq_raw.get("hourly") or {}
    aq_times: list[str] = aq_hourly.get("time") or []
    aq_by_time: dict[str, tuple[float | None, float | None]] = {}
    dust_list = aq_hourly.get("dust") or []
    aod_list = aq_hourly.get("aerosol_optical_depth") or []
    for idx, t_str in enumerate(aq_times):
        d_val = dust_list[idx] if idx < len(dust_list) else None
        a_val = aod_list[idx] if idx < len(aod_list) else None
        aq_by_time[t_str] = (d_val, a_val)

    hourly_points: list[dict[str, Any]] = []
    for idx, t_str in enumerate(w_times):
        if start_iso <= t_str <= end_iso:
            d_val, a_val = aq_by_time.get(t_str, (None, None))
            hourly_points.append(
                {
                    "time_ut": t_str[11:16],
                    "iso_ut": t_str,
                    "temp_c": _series_at(w_hourly, "temperature_2m_icon_seamless", idx),
                    "humidity_pct": _series_at(w_hourly, "relative_humidity_2m_icon_seamless", idx),
                    "cloud_total_pct": _series_at(w_hourly, "cloud_cover_icon_seamless", idx),
                    "cloud_low_pct": _series_at(w_hourly, "cloud_cover_low_icon_seamless", idx),
                    "cloud_mid_pct": _series_at(w_hourly, "cloud_cover_mid_icon_seamless", idx),
                    "cloud_high_pct": _series_at(w_hourly, "cloud_cover_high_icon_seamless", idx),
                    "cloud_ecmwf_total_pct": _series_at(w_hourly, "cloud_cover_ecmwf_ifs", idx),
                    "cloud_ecmwf_high_pct": _series_at(w_hourly, "cloud_cover_high_ecmwf_ifs", idx),
                    "wind_speed_kmh": _series_at(w_hourly, "wind_speed_10m_icon_seamless", idx),
                    "wind_gusts_kmh": _series_at(w_hourly, "wind_gusts_10m_icon_seamless", idx),
                    "dust_ug_m3": d_val,
                    "aod": a_val,
                }
            )

    return weather, air_quality, hourly_points


def evaluate_dome_status(
    weather: dict[str, Any],
    air_quality: dict[str, Any],
) -> dict[str, Any]:
    """Evalua semaforo operativo del IAC80 segun los limites documentados del OT."""
    rh = weather.get("humidity_pct")
    wind = weather.get("wind_speed_kmh")
    gust = weather.get("wind_gusts_kmh")
    precip = weather.get("precipitation_mm")
    cloud_low = weather.get("cloud_low_pct")
    cloud_mid = weather.get("cloud_mid_pct")
    cloud_high = weather.get("cloud_high_pct")
    dust = air_quality.get("dust_ug_m3")

    if rh is None and wind is None:
        return {
            "level": "AMARILLO",
            "label": "SIN TELEMETRIA EXTERNA",
            "reasons": ["No hay respuesta reciente de Open-Meteo; revisar Meteo-OT local."],
        }

    red_reasons: list[str] = []
    yellow_reasons: list[str] = []

    if precip is not None and precip > 0.0:
        red_reasons.append(f"Precipitacion detectada ({precip:.1f} mm).")
    if rh is not None:
        if rh > HUMIDITY_CLOSE_PCT:
            red_reasons.append(f"Humedad {rh:.0f}% > {HUMIDITY_CLOSE_PCT:.0f}% (cierre obligatorio).")
        elif rh >= HUMIDITY_WARN_PCT:
            yellow_reasons.append(f"Humedad elevada ({rh:.0f}%, umbral cierre {HUMIDITY_CLOSE_PCT:.0f}%).")

    if wind is not None:
        if wind > WIND_CLOSE_KMH:
            red_reasons.append(f"Viento medio {wind:.1f} km/h > {WIND_CLOSE_KMH:.0f} km/h (cierre).")
        elif wind >= WIND_AZ_RESTRICT_MIN_KMH:
            yellow_reasons.append(
                f"Viento medio {wind:.1f} km/h en rango 35-45 km/h: evitar +/-40 deg respecto al viento."
            )

    if gust is not None:
        if gust > GUST_CLOSE_KMH:
            red_reasons.append(f"Rachas {gust:.1f} km/h > {GUST_CLOSE_KMH:.0f} km/h (cierre).")
        elif gust >= GUST_WARN_KMH:
            yellow_reasons.append(f"Rachas fuertes ({gust:.1f} km/h, cierre > {GUST_CLOSE_KMH:.0f} km/h).")

    if cloud_low is not None and cloud_low >= 50.0:
        yellow_reasons.append(f"Nube baja significativa ICON ({cloud_low:.0f}%).")
    elif cloud_mid is not None and cloud_mid >= 50.0:
        yellow_reasons.append(f"Nubosidad media ICON ({cloud_mid:.0f}%).")

    cloud_icon_tot = weather.get("cloud_total_pct")
    cloud_ecmwf_tot = weather.get("cloud_ecmwf_total_pct")
    cloud_ecmwf_hi = weather.get("cloud_ecmwf_high_pct")
    if (
        (cloud_icon_tot is not None and cloud_icon_tot >= 40.0)
        or (cloud_ecmwf_tot is not None and cloud_ecmwf_tot >= 40.0)
        or (cloud_high is not None and cloud_high >= 50.0)
    ):
        ec_t = f"{cloud_ecmwf_tot:.0f}%" if cloud_ecmwf_tot is not None else "--"
        ec_h = f"{cloud_ecmwf_hi:.0f}%" if cloud_ecmwf_hi is not None else "--"
        ic_t = f"{cloud_icon_tot:.0f}%" if cloud_icon_tot is not None else "--"
        ic_h = f"{cloud_high:.0f}%" if cloud_high is not None else "--"
        yellow_reasons.append(
            f"Nubosidad — ECMWF 9km: {ec_t} (A:{ec_h}) vs ICON: {ic_t} (A:{ic_h})."
        )

    if dust is not None:
        if dust > DUST_HIGH_UG_M3:
            yellow_reasons.append(f"Calima densa CAMS ({dust:.0f} ug/m3): criterio de cierre con operador.")
        elif dust >= DUST_MODERATE_UG_M3:
            yellow_reasons.append(f"Polvo sahariano moderado ({dust:.0f} ug/m3); vigilar extincion/panel OT.")

    if red_reasons:
        return {
            "level": "ROJO",
            "label": "CIERRE POR LIMITE METEO",
            "reasons": red_reasons + yellow_reasons,
        }
    if yellow_reasons:
        return {
            "level": "AMARILLO",
            "label": "APTO CON PRECAUCION",
            "reasons": yellow_reasons,
        }
    return {
        "level": "VERDE",
        "label": "CUPULA APTA PARA OBSERVAR",
        "reasons": ["Humedad, viento y nubosidad baja dentro de limites nominales del IAC80."],
    }


def build_state_payload(force_meteo_refresh: bool = False) -> dict[str, Any]:
    """Construye el estado completo en vivo del monitor IAC80 / CAMELOT2."""
    now_utc = datetime.now(timezone.utc)
    obs_time = Time(now_utc)
    altaz_frame = AltAz(obstime=obs_time, location=TEIDE_OT)

    # Relojes en 4 husos + tiempo sidereo local aparente
    dt_cot = now_utc - timedelta(hours=5)
    dt_clst = now_utc - timedelta(hours=3)
    dt_cet = now_utc + timedelta(hours=1)
    lst = obs_time.sidereal_time("apparent", longitude=TEIDE_OT.lon)
    lst_str = lst.to_string(unit=u.hour, sep=":", pad=True, precision=0)

    # Sol y Luna en ICRS para evitar warnings al calcular separaciones
    sun_icrs = get_sun(obs_time).icrs
    moon_icrs = get_body("moon", obs_time, TEIDE_OT).icrs
    sun_aa = sun_icrs.transform_to(altaz_frame)
    moon_aa = moon_icrs.transform_to(altaz_frame)

    sun_alt_deg = float(sun_aa.alt.deg)
    moon_alt_deg = float(moon_aa.alt.deg)
    elong_rad = float(sun_icrs.separation(moon_icrs).rad)
    moon_illum_pct = 0.5 * (1.0 - math.cos(elong_rad)) * 100.0

    if sun_alt_deg <= -18.0:
        twilight_phase = "NOCHE ASTRONOMICA"
    elif sun_alt_deg <= -12.0:
        twilight_phase = "CREPUSCULO ASTRONOMICO"
    elif sun_alt_deg <= -6.0:
        twilight_phase = "CREPUSCULO NAUTICO"
    elif sun_alt_deg <= 0.0:
        twilight_phase = "CREPUSCULO CIVIL"
    else:
        twilight_phase = "DIA SOLAR"

    campaign = compute_campaign_state(now_utc)
    night_date_str = str(campaign["night_date"])
    meteo_bundle = get_cached_meteo_bundle(force_refresh=force_meteo_refresh)
    weather, air_quality, hourly_forecast = parse_weather_summary(meteo_bundle, night_date_str)
    dome_status = evaluate_dome_status(weather, air_quality)

    wind_speed = weather.get("wind_speed_kmh")
    wind_dir = weather.get("wind_dir_deg")
    wind_restricted = (
        wind_speed is not None
        and WIND_AZ_RESTRICT_MIN_KMH <= wind_speed <= WIND_CLOSE_KMH
        and wind_dir is not None
    )

    targets_payload: list[dict[str, Any]] = []
    active_target_id = campaign["active_block"].get("target_id")
    for spec in TARGET_SPECS:
        coord = TARGET_COORDS[spec.target_id]
        aa = coord.transform_to(altaz_frame)
        alt_deg = float(aa.alt.deg)
        az_deg = float(aa.az.deg)
        airmass = round(1.0 / math.sin(math.radians(alt_deg)), 2) if alt_deg > 5.0 else None

        ha_hr = float((lst - coord.ra).wrap_at(180.0 * u.deg).hour)
        hours_to_west = HA_MAX_HR - ha_hr
        dec_ok = DEC_MIN_DEG <= float(coord.dec.deg) <= DEC_MAX_DEG
        ha_ok = HA_MIN_HR <= ha_hr <= HA_MAX_HR
        moon_sep_deg = float(coord.separation(moon_icrs).deg)

        ra_pt = coord.ra.to_string(unit=u.hour, sep=" ", pad=True, precision=2)
        dec_pt = coord.dec.to_string(unit=u.deg, sep=" ", pad=True, alwayssign=True, precision=1)
        point_cmd = f"POINT = {ra_pt} {dec_pt}"

        if not (dec_ok and ha_ok):
            obs_status = "LIMITE_HA"
        elif alt_deg >= 41.8:
            obs_status = "OPTIMO"
        elif alt_deg >= 30.0:
            obs_status = "OBSERVABLE"
        else:
            obs_status = "BAJO"

        wind_az_conflict = bool(
            wind_restricted
            and wind_dir is not None
            and angular_diff_deg(az_deg, float(wind_dir)) <= WIND_AZ_EXCLUDE_HALF_DEG
        )

        targets_payload.append(
            {
                "target_id": spec.target_id,
                "name": spec.name,
                "group": spec.group,
                "owner": spec.owner,
                "block_ut": spec.block_ut,
                "macro": spec.macro,
                "filters_note": spec.filters_note,
                "color": spec.color,
                "is_active": spec.target_id == active_target_id,
                "alt_deg": round(alt_deg, 1),
                "az_deg": round(az_deg, 1),
                "airmass": airmass,
                "ha_hr": round(ha_hr, 2),
                "hours_to_west_limit": round(hours_to_west, 2),
                "moon_sep_deg": round(moon_sep_deg, 0),
                "point_ccdcap": point_cmd,
                "observability": obs_status,
                "wind_azimuth_conflict": wind_az_conflict,
            }
        )

    visibility_curves = get_visibility_curves(night_date_str)

    return {
        "generated_at_epoch_ms": int(now_utc.timestamp() * 1000),
        "clocks": {
            "ut": now_utc.strftime("%H:%M:%S"),
            "ut_date": now_utc.strftime("%Y-%m-%d"),
            "lst": lst_str,
            "cot": dt_cot.strftime("%H:%M:%S"),
            "clst": dt_clst.strftime("%H:%M:%S"),
            "cet": dt_cet.strftime("%H:%M:%S"),
        },
        "astronomy": {
            "sun_alt_deg": round(sun_alt_deg, 1),
            "twilight_phase": twilight_phase,
            "moon_alt_deg": round(moon_alt_deg, 1),
            "moon_illum_pct": round(moon_illum_pct, 1),
        },
        "campaign": campaign,
        "dome_status": dome_status,
        "weather": weather,
        "air_quality": air_quality,
        "hourly_forecast": hourly_forecast,
        "meteo_cache_age_sec": meteo_bundle.get("cache_age_sec", 0),
        "targets": targets_payload,
        "visibility_curves": visibility_curves,
    }


class DashboardRequestHandler(BaseHTTPRequestHandler):
    """Manejador HTTP para la interfaz web y la API JSON en vivo."""

    def log_message(self, format: str, *args: Any) -> None:
        """Silencia logs rutinarios de peticiones GET exitosas."""
        return

    def _send_bytes(self, content: bytes, content_type: str, status: HTTPStatus = HTTPStatus.OK) -> None:
        """Envia una respuesta HTTP con cabeceras de no-cache para telemetria en vivo."""
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self) -> None:
        """Atiende rutas /, /api/state y /health."""
        path = self.path.split("?", 1)[0]
        query = self.path.split("?", 1)[1] if "?" in self.path else ""

        if path == "/health":
            body = json.dumps({"ok": True}).encode("utf-8")
            self._send_bytes(body, "application/json; charset=utf-8")
            return

        if path == "/api/state":
            force_refresh = "refresh=1" in query
            try:
                payload = build_state_payload(force_meteo_refresh=force_refresh)
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self._send_bytes(body, "application/json; charset=utf-8")
            except Exception as exc:
                err_body = json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8")
                self._send_bytes(err_body, "application/json; charset=utf-8", HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if path in ("/", "/index.html"):
            if not INDEX_HTML_PATH.exists():
                self._send_bytes(b"index.html not found", "text/plain; charset=utf-8", HTTPStatus.NOT_FOUND)
                return
            html_bytes = INDEX_HTML_PATH.read_bytes()
            self._send_bytes(html_bytes, "text/html; charset=utf-8")
            return

        self._send_bytes(b"Not found", "text/plain; charset=utf-8", HTTPStatus.NOT_FOUND)


def main() -> None:
    """Inicia el servidor local del dashboard IAC80 / CAMELOT2."""
    parser = argparse.ArgumentParser(description="Dashboard en vivo del IAC80 / OT para el Grupo G8.")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="Direccion de escucha (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Puerto HTTP local (default 8765)")
    parser.add_argument("--no-browser", action="store_true", help="No abrir el navegador automaticamente")
    args = parser.parse_args()

    url = f"http://{args.host}:{args.port}"
    server = ThreadingHTTPServer((args.host, args.port), DashboardRequestHandler)
    print(f"IAC80 Mission Control activo en {url}", flush=True)

    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
