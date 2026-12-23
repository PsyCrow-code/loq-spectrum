"""Native Spectrum profile access for Lenovo LOQ 15AHP11 (USB 048d:c914)."""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import os
import re
import struct
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import power_button

VERSION = "0.6.0"
REPORT_SIZE = 960
REPORT_ID = 0x07
HID_ID = "HID_ID=0003:0000048D:0000C914"
SIGNATURE = bytes.fromhex("06 89 ff 09 07 a1 01 85 07")
OP_COMPAT = 0xD1
OP_GEOMETRY = 0xC4
OP_GET_PROFILE = 0xCA
OP_SET_PROFILE = 0xC8
OP_RESET_PROFILE = 0xC9
OP_GET_EFFECT = 0xCC
OP_SET_EFFECT = 0xCB
OP_GET_BRIGHTNESS = 0xCD
OP_SET_BRIGHTNESS = 0xCE
SET_FEATURE = 0xC0004806 | (REPORT_SIZE << 16)
GET_FEATURE = 0xC0004807 | (REPORT_SIZE << 16)
EFFECT_NAMES = {
    1: "Espira arcoiris", 2: "Onda arcoiris", 3: "Cambio de color",
    4: "Soplo (pulso)", 5: "Onda de color", 6: "Parpadeante (suave)",
    7: "Lluvia", 8: "Ondas", 9: "Ondas de audio", 10: "Rebote de audio",
    11: "Fijo", 12: "Iluminacion", 13: "Aurora Sync",
    20: "Carrera", 21: "Respiracion", 22: "Onda", 0xFF: "Apagado",
}
MARKERS = bytes([6, 1, 2, 3, 4, 5, 6, 0])
ZONE_IDS = frozenset(range(1, 25))
# Effect parameters obtained from the 83TN readbacks and visual tests.
# The Windows configuration exposes speeds 1..3 for its animated effects.
# The captured native theme confirms 0x06 with four colors and speed 3,
# 0x04 with one color and speed 1, plus partial zone coverage.
# Intermediate values exposed by Windows still need physical tests in Linux.
# Direction/rotation remain fixed; 0xFF is full-profile off.
@dataclass(frozen=True)
class EffectPreset:
    label: str
    kind: int
    speed: int
    mode: int
    palette_count: int
    max_colors: int | None = None
    variable_speed: bool = False

    @property
    def palette_counts(self):
        return range(self.palette_count, (self.max_colors if self.max_colors is not None else self.palette_count) + 1)

    @property
    def speeds(self):
        return (1, 2, 3) if self.variable_speed else (self.speed,)

    @property
    def header(self):
        return bytes([6, 1, self.kind, 2, self.speed, 3, 0, 4, 4, 5, self.mode, 6, 0])


COMPOSE_PRESETS = {
    "fijo": EffectPreset("Fijo", 0x0B, 0, 2, 1),
    "apagado": EffectPreset("Apagado", 0xFF, 0, 0, 0),
    "arcoiris": EffectPreset("Onda arcoíris", 0x02, 2, 0, 0, variable_speed=True),
    "cambio": EffectPreset("Cambio de color", 0x03, 2, 2, 2),
    "pulso": EffectPreset("Soplo (personalizado)", 0x04, 2, 2, 1, variable_speed=True),
    "pulso-aleatorio": EffectPreset("Soplo (aleatorio)", 0x04, 2, 1, 0, variable_speed=True),
    "onda": EffectPreset("Onda de color", 0x05, 2, 2, 2),
    "suave": EffectPreset("Parpadeante (aleatorio)", 0x06, 2, 1, 0, variable_speed=True),
    "suave-personalizado": EffectPreset("Parpadeante (personalizado)", 0x06, 2, 2, 1, 4, True),
}
COMPOSE_HEADERS = {name: preset.header for name, preset in COMPOSE_PRESETS.items()}
# Exact C9 readbacks for all six slots on the 83TN (2026-12-23).
# Native defaults enumerate IDs 1–26; only IDs 1–24 are verified keyboard zones.
# This special full-report CC format is accepted only for the captured defaults.
@dataclass(frozen=True)
class SlotDefault:
    label: str
    kind: int
    speed: int
    mode: int
    colors: tuple[tuple[int, int, int], ...] = ()
    direction: int = 0

    def record(self):
        header = bytes([1, 6, 1, self.kind, 2, self.speed, 3, 0,
                        4, self.direction, 5, self.mode, 6, 0])
        return (header + bytes([len(self.colors)])
                + b"".join(bytes(color) for color in self.colors)
                + bytes([26]) + struct.pack("<26H", *range(1, 27)))


SLOT_DEFAULTS = {
    1: SlotDefault("Onda arcoíris", 0x02, 2, 0, direction=4),
    2: SlotDefault("Soplo aleatorio", 0x04, 2, 1),
    3: SlotDefault("Rebote de audio (perfil nativo)", 0x09, 0, 0),
    4: SlotDefault("Parpadeante aleatorio", 0x06, 2, 1),
    5: SlotDefault("Sólido", 0x0B, 0, 2, ((0x58, 0x05, 0xFF),)),
    6: SlotDefault("Desactivado", 0xFF, 0, 0),
}

def native_default_raw(number):
    if type(number) is not int or number not in SLOT_DEFAULTS:
        raise SpectrumError("Solo existen predeterminados para los perfiles 1 a 6.")
    return (bytes([REPORT_ID, OP_GET_EFFECT, 0xC0, 0x03, number, 1, 1])
            + SLOT_DEFAULTS[number].record()).ljust(REPORT_SIZE, b"\x00")


def default_description(number):
    if type(number) is not int or number not in SLOT_DEFAULTS:
        raise SpectrumError("Solo existen predeterminados para los perfiles 1 a 6.")
    preset = SLOT_DEFAULTS[number]
    detail = f"{preset.label} · 26 identificadores (24 zonas comprobadas)"
    if preset.speed:
        detail += f" · Velocidad {preset.speed}"
    if preset.colors:
        detail += " · " + ", ".join(rgb_hex(c) for c in preset.colors)
    return detail


BACKUP_DIR = Path(__file__).resolve().parent / "backups"


class SpectrumError(Exception):
    pass


def find_device(sys_root=Path("/sys/class/hidraw"), dev_root=Path("/dev")):
    matches = []
    for node in sorted(sys_root.glob("hidraw*")):
        try:
            info = (node / "device/uevent").read_text()
            desc = (node / "device/report_descriptor").read_bytes()
        except OSError:
            continue
        if HID_ID in info.splitlines() and SIGNATURE in desc:
            matches.append(dev_root / node.name)
    if len(matches) != 1:
        if not matches:
            raise SpectrumError("No se encontro la interfaz propietaria 048d:c914.")
        raise SpectrumError("Se encontraron varias interfaces compatibles; se cancela por seguridad.")
    return matches[0]


def make_request(op: int, payload=b"") -> bytes:
    if len(payload) > REPORT_SIZE - 4:
        raise SpectrumError("Solicitud demasiado larga.")
    return (bytes([REPORT_ID, op, 0xC0, 0x03]) + payload).ljust(REPORT_SIZE, b"\x00")


def payload_end(data: bytes) -> int:
    if len(data) < 4 or data[0] != REPORT_ID:
        raise SpectrumError("Cabecera HID invalida.")
    declared = int.from_bytes(data[2:4], "little")
    # C9 factory defaults use 960 as the full-report length, not payload length.
    if (declared == REPORT_SIZE and len(data) == REPORT_SIZE
            and data[1] == OP_GET_EFFECT and data[4] in SLOT_DEFAULTS
            and data == native_default_raw(data[4])):
        return REPORT_SIZE
    end = 4 + declared
    if end > len(data) or end > REPORT_SIZE:
        raise SpectrumError("Longitud declarada invalida.")
    return end


def pad_report(data: bytes) -> bytes:
    end = payload_end(data)
    return data[:end].ljust(REPORT_SIZE, b"\x00")


class HIDTransport:
    def __init__(self):
        self.path = find_device()
        self.fd = None

    def __enter__(self):
        try:
            self.fd = os.open(self.path, os.O_RDWR | os.O_CLOEXEC)
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None
            raise
        return self

    def __exit__(self, *exc):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def send(self, report: bytes):
        if len(report) != REPORT_SIZE or report[0] != REPORT_ID:
            raise SpectrumError("Reporte de salida invalido.")
        fcntl.ioctl(self.fd, SET_FEATURE, bytearray(report), True)

    def query(self, op: int, payload=b"") -> bytes:
        self.send(make_request(op, payload))
        time.sleep(0.10)
        response = bytearray(REPORT_SIZE)
        response[0] = REPORT_ID
        received = fcntl.ioctl(self.fd, GET_FEATURE, response, True)
        if not 4 <= received <= REPORT_SIZE:
            raise SpectrumError(f"Lectura HID incompleta: {received} bytes.")
        data = bytes(response[:received])
        if data[:2] != bytes([REPORT_ID, op]):
            raise SpectrumError(f"Respuesta inesperada al comando 0x{op:02X}: {data[:4].hex(' ')}")
        return pad_report(data)


@dataclass(frozen=True)
class Effect:
    number: int
    kind: int
    speed: int
    clockwise: int
    direction: int
    mode: int
    colors: tuple[tuple[int, int, int], ...]
    zones: tuple[int, ...]
    color_offset: int


@dataclass(frozen=True)
class Profile:
    number: int
    effects: tuple[Effect, ...]
    raw: bytes

    @classmethod
    def parse(cls, data: bytes) -> "Profile":
        data = pad_report(data)
        end = payload_end(data)
        if data[:2] != bytes([REPORT_ID, OP_GET_EFFECT]) or end < 7:
            raise SpectrumError("No es una respuesta de lectura de perfil Spectrum.")
        number = data[4]
        if not 0 <= number <= 6 or data[5:7] != b"\x01\x01":
            raise SpectrumError("Numero o cabecera de perfil desconocidos.")
        pos = 7
        effects = []
        seen = set()
        while pos < end and any(data[pos:end]):
            if pos + 15 > end:
                raise SpectrumError("Efecto truncado.")
            index = data[pos]
            header = data[pos + 1:pos + 14]
            marker = bytes(header[i] for i in (0, 1, 3, 5, 7, 9, 11, 12))
            if not index or index in seen or marker != MARKERS:
                raise SpectrumError("Formato de efecto desconocido; no se modificara el perfil.")
            seen.add(index)
            count = data[pos + 14]
            color_offset = pos + 15
            pos = color_offset + 3 * count
            if pos >= end:
                raise SpectrumError("Paleta truncada.")
            colors = tuple(tuple(data[i:i + 3]) for i in range(color_offset, pos, 3))
            count_zones = data[pos]
            pos += 1
            zone_end = pos + count_zones * 2
            if zone_end > end:
                raise SpectrumError("Lista de zonas truncada.")
            zones = tuple(struct.unpack_from("<" + "H" * count_zones, data, pos)) if count_zones else ()
            effects.append(Effect(index, header[2], header[4], header[6], header[8], header[10],
                                  colors, zones, color_offset))
            pos = zone_end
        return cls(number, tuple(effects), data)

    @property
    def is_native_default(self):
        return self.number in SLOT_DEFAULTS and self.raw == native_default_raw(self.number)

    def with_color(self, effect: int, color_index: int, rgb: tuple[int, int, int]) -> "Profile":
        if self.is_native_default:
            raise SpectrumError("Predeterminado nativo de 26 identificadores: usa compose para crear un diseño de 24 zonas.")
        match = next((item for item in self.effects if item.number == effect), None)
        if match is None:
            raise SpectrumError(f"No existe el efecto {effect}.")
        if not 1 <= color_index <= len(match.colors):
            raise SpectrumError("El efecto no tiene ese color en su paleta.")
        if len(rgb) != 3 or any(not 0 <= channel <= 255 for channel in rgb):
            raise SpectrumError("Color RGB invalido.")
        buf = bytearray(self.raw)
        offset = match.color_offset + 3 * (color_index - 1)
        buf[offset:offset + 3] = bytes(rgb)
        return Profile.parse(bytes(buf))

    def write_report(self) -> bytes:
        if self.is_native_default:
            raise SpectrumError("El predeterminado nativo se restaura con C9, no con CB.")
        return bytes([REPORT_ID, OP_SET_EFFECT]) + self.raw[2:]

    def _with_records(self, records, suffix=b""):
        payload = self.raw[4:7] + b"".join(records) + suffix
        if len(payload) > REPORT_SIZE - 4:
            raise SpectrumError("El perfil supera el tamano maximo del reporte.")
        data = bytes([REPORT_ID, OP_GET_EFFECT]) + struct.pack("<H", len(payload)) + payload
        return Profile.parse(data)

    def with_layout(self, groups):
        """Reassign zones atomically, preserving each existing effect header and palette."""
        if self.is_native_default:
            raise SpectrumError("Predeterminado nativo de 26 identificadores: usa compose para crear un diseño de 24 zonas.")
        old_ids = {effect.number for effect in self.effects}
        if not old_ids or set(groups) != old_ids:
            raise SpectrumError("Indica una distribucion para cada efecto existente (sin crear ni eliminar efectos).")
        validate_partition(groups.values())
        for effect in self.effects:
            if effect.kind == 0xFF and (len(self.effects) != 1 or set(groups[effect.number]) != ZONE_IDS):
                raise SpectrumError("Apagado nativo requiere un unico efecto de 24 zonas.")
        records = []
        end = 7
        for effect in self.effects:
            start = effect.color_offset - 15
            zone_count_offset = effect.color_offset + 3 * len(effect.colors)
            end = zone_count_offset + 1 + 2 * len(effect.zones)
            records.append(self.raw[start:zone_count_offset] + encode_zones(groups[effect.number]))
        suffix = self.raw[end:payload_end(self.raw)]
        if any(suffix):
            raise SpectrumError("Sufijo de perfil desconocido; se cancela.")
        return self._with_records(records, suffix)

    def defaulted(self):
        """Expected native C9 response, captured on the 83TN."""
        return Profile.parse(native_default_raw(self.number))

    def composed(self, specifications):
        """Build one or two effects with the verified parameter combinations."""
        if not 1 <= len(specifications) <= 2:
            raise SpectrumError("Esta version admite uno o dos efectos.")
        if any(not isinstance(spec, (tuple, list)) or len(spec) not in (3, 4) for spec in specifications):
            raise SpectrumError("Especificacion de efecto invalida.")
        specs = [(spec[0], spec[1], spec[2], spec[3] if len(spec) == 4 else None)
                 for spec in specifications]
        validate_partition(zones for _, _, zones, _ in specs)
        if any(k == "apagado" for k, _, _, _ in specs) and (len(specs) != 1 or set(specs[0][2]) != ZONE_IDS):
            raise SpectrumError("Apagado nativo requiere un unico efecto de 24 zonas.")
        records = []
        for number, (kind, palette, zones, speed) in enumerate(specs, 1):
            colors = validate_palette(kind, palette)
            speed = validate_speed(kind, speed)
            header = bytearray(COMPOSE_HEADERS[kind])
            header[4] = speed
            records.append(bytes([number]) + bytes(header) + bytes([len(colors)])
                           + b"".join(bytes(color) for color in colors) + encode_zones(zones))
        return self._with_records(records)


def validate_palette(kind, palette):
    if not isinstance(kind, str) or kind not in COMPOSE_PRESETS:
        raise SpectrumError("Efecto no admitido en el 83TN.")
    if not isinstance(palette, (tuple, list)):
        raise SpectrumError("Paleta invalida.")
    # Preserve the v0.3 CLI/Python single RGB triplet syntax.
    if len(palette) == 3 and all(type(c) is int for c in palette):
        palette = (palette,)
    preset = COMPOSE_PRESETS[kind]
    if len(palette) not in preset.palette_counts:
        raise SpectrumError(f"{preset.label} admite {list(preset.palette_counts)} colores.")
    for rgb in palette:
        if not isinstance(rgb, (tuple, list)) or len(rgb) != 3 or any(type(x) is not int or not 0 <= x <= 255 for x in rgb):
            raise SpectrumError("Color RGB invalido.")
    return tuple(tuple(rgb) for rgb in palette)


def validate_speed(kind, speed=None):
    if not isinstance(kind, str) or kind not in COMPOSE_PRESETS:
        raise SpectrumError("Efecto no admitido.")
    preset = COMPOSE_PRESETS[kind]
    if speed is None:
        return preset.speed
    if type(speed) is not int or speed not in preset.speeds:
        raise SpectrumError(f"{preset.label}: velocidades admitidas {preset.speeds}.")
    return speed


def validate_partition(groups):
    """Disjoint, nonempty groups; unassigned zones are permitted."""
    seen = set()
    for zones in groups:
        if not zones or any(type(zone) is not int or zone not in ZONE_IDS for zone in zones):
            raise SpectrumError("Cada efecto debe tener zonas validas (1..24).")
        if len(set(zones)) != len(zones) or seen.intersection(zones):
            raise SpectrumError("Una zona no puede aparecer mas de una vez.")
        seen.update(zones)
    if not seen:
        raise SpectrumError("Se requiere al menos una zona.")


def encode_zones(zones):
    return bytes([len(zones)]) + struct.pack("<" + "H" * len(zones), *zones)


def zone_list(value):
    zones = []
    for item in value.split(","):
        match = re.fullmatch(r"(\d{1,2})(?:-(\d{1,2}))?", item.strip())
        if not match:
            raise argparse.ArgumentTypeError("Usa zonas como 1-12,15,18-24.")
        first = int(match[1])
        last = int(match[2] or match[1])
        if not 1 <= first <= last <= 24:
            raise argparse.ArgumentTypeError("Las zonas deben estar entre 1 y 24.")
        zones.extend(range(first, last + 1))
    if len(set(zones)) != len(zones):
        raise argparse.ArgumentTypeError("Hay zonas repetidas.")
    return tuple(sorted(zones))


def group_value(value):
    number, sep, zones = value.partition(":")
    if not sep or not number.isdecimal() or not 1 <= int(number) <= 255:
        raise argparse.ArgumentTypeError("Usa EFECTO:ZONAS, por ejemplo 1:1-12.")
    return int(number), zone_list(zones)


def composition_value(value):
    fields = value.split(":")
    if len(fields) not in (3, 4) or fields[0] not in COMPOSE_PRESETS:
        raise argparse.ArgumentTypeError("Usa EFECTO:PALETA:ZONAS[:VELOCIDAD]. Efectos: " + ", ".join(COMPOSE_PRESETS))
    kind, palette, zones = fields[:3]
    values = () if palette == "-" else tuple(rgb_value(c) for c in palette.split(","))
    try:
        colors = validate_palette(kind, values)
        speed = validate_speed(kind, int(fields[3]) if len(fields) == 4 else None)
    except (SpectrumError, ValueError) as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return kind, colors, zone_list(zones), speed


def profile_id(value):
    if isinstance(value, str):
        try:
            value = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError("El perfil debe ser un numero.")
    if not 0 <= value <= 6:
        raise argparse.ArgumentTypeError("Perfil fuera del intervalo documentado 0..6.")
    return value


def brightness_value(value):
    try:
        result = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Especifica un brillo entero.")
    if not 0 <= result <= 9:
        raise argparse.ArgumentTypeError("El brillo debe estar entre 0 y 9.")
    return result


def rgb_value(value):
    if not re.fullmatch(r"#?[0-9a-fA-F]{6}", value):
        raise argparse.ArgumentTypeError("Usa un color RGB como #FF0000.")
    return tuple(bytes.fromhex(value.lstrip("#")))


def rgb_hex(rgb):
    return "#" + bytes(rgb).hex().upper()


class Spectrum:
    def __init__(self, transport):
        self.transport = transport

    def scalar(self, op):
        data = self.transport.query(op)
        if payload_end(data) < 5:
            raise SpectrumError(f"Respuesta escalar vacia para 0x{op:02X}.")
        return data[4]

    def compatible(self):
        return self.scalar(OP_COMPAT) == 0

    def require_compatible(self):
        if not self.compatible():
            raise SpectrumError("El dispositivo no declara compatibilidad Spectrum RGB.")

    def brightness(self):
        value = self.scalar(OP_GET_BRIGHTNESS)
        if not 0 <= value <= 9:
            raise SpectrumError(f"Brillo desconocido: {value}.")
        return value

    def active_profile(self):
        value = self.scalar(OP_GET_PROFILE)
        if not 0 <= value <= 6:
            raise SpectrumError(f"El firmware devolvio un perfil no documentado: {value}.")
        return value

    def geometry(self):
        data = self.transport.query(OP_GEOMETRY, b"\x07")
        if payload_end(data) < 7 or data[4] != 7:
            raise SpectrumError("Respuesta de geometria no valida.")
        return data[5], data[6]

    def read_profile(self, number=None):
        active = self.active_profile()
        number = active if number is None else profile_id(number)
        # On the 83TN, requesting CC for an inactive slot may alter the index
        # returned by CA without loading the requested effect. Never do that.
        if number != active:
            raise SpectrumError(
                f"El perfil {number} no esta activo (actual {active}). "
                f"Selecciona primero el perfil {number} con 'select {number}'."
            )
        result = Profile.parse(self.transport.query(OP_GET_EFFECT, bytes([number])))
        if result.number != number:
            raise SpectrumError(
                f"Se solicito el perfil {number}, pero llego el {result.number}. "
                f"Usa 'select {number}' para cargarlo expresamente."
            )
        if self.active_profile() != number:
            raise SpectrumError("El perfil activo cambio durante la consulta.")
        return result

    def set_brightness(self, level):
        self.require_compatible()
        if not 0 <= level <= 9:
            raise SpectrumError("Brillo fuera de rango.")
        old = self.brightness()
        self.transport.send(make_request(OP_SET_BRIGHTNESS, bytes([level])))
        time.sleep(0.20)
        actual = self.brightness()
        if actual != level:
            raise SpectrumError(f"El firmware devuelve brillo {actual}; se solicito {level} (anterior {old}).")
        return actual

    def _select_and_read(self, number):
        """Select with C8 before reading CC, including when CA already matches."""
        self.transport.send(make_request(OP_SET_PROFILE, bytes([number])))
        time.sleep(0.50)
        actual = self.active_profile()
        if actual != number:
            raise SpectrumError(f"El firmware devuelve perfil {actual}; se solicito {number}.")
        return self.read_profile(number)

    def select_profile(self, number):
        self.require_compatible()
        number = profile_id(number)
        original = self.active_profile()
        try:
            return self._select_and_read(number).number
        except (Exception, KeyboardInterrupt) as exc:
            try:
                self._select_and_read(original)
            except (Exception, KeyboardInterrupt) as rollback:
                raise SpectrumError(
                    f"No se pudo seleccionar {number}: {exc}. "
                    f"No se pudo verificar el retorno al perfil {original}: {rollback}."
                ) from rollback
            raise SpectrumError(
                f"No se pudo seleccionar {number}: {exc}. Perfil {original} restaurado."
            ) from exc

    def scan_profiles(self, numbers=range(1, 7)):
        """An explicit scan visibly selects each candidate and restores the start."""
        self.require_compatible()
        original = self.active_profile()
        results = []
        try:
            for number in numbers:
                number = profile_id(number)
                try:
                    results.append((number, self._select_and_read(number), None))
                except (SpectrumError, OSError) as exc:
                    results.append((number, None, str(exc)))
                    # Return to the known starting slot before trying another.
                    self._select_and_read(original)
        finally:
            try:
                self._select_and_read(original)
            except (Exception, KeyboardInterrupt) as exc:
                raise SpectrumError(
                    f"No se pudo verificar la restauracion del perfil inicial {original}: {exc}."
                ) from exc
        return original, results

    def apply_profile(self, replacement: Profile, original: Profile):
        self.require_compatible()
        if replacement.number != original.number:
            raise SpectrumError("La copia original pertenece a otro perfil.")
        current = self.read_profile(original.number)
        if current.raw != original.raw:
            raise SpectrumError("El perfil cambio desde su lectura; se cancela para evitar sobrescritura.")
        if replacement.raw == original.raw:
            return original

        def write_and_verify(profile):
            if self.active_profile() != profile.number:
                raise SpectrumError("El perfil activo cambio; no se enviara la escritura.")
            if profile.is_native_default:
                self.transport.send(make_request(OP_RESET_PROFILE, bytes([profile.number])))
                time.sleep(1)
            else:
                self.transport.send(profile.write_report())
                time.sleep(0.25)
            actual = self.read_profile(profile.number)
            if actual.raw != profile.raw:
                raise SpectrumError("El contenido devuelto no coincide con el perfil enviado.")
            return actual

        try:
            return write_and_verify(replacement)
        except (Exception, KeyboardInterrupt) as exc:
            try:
                write_and_verify(original)
            except (Exception, KeyboardInterrupt) as rollback:
                raise SpectrumError(
                    f"Error de escritura: {exc}. No se pudo verificar la restauracion: {rollback}. "
                    "Usa el respaldo indicado antes de realizar otra modificacion."
                ) from rollback
            raise SpectrumError(f"Escritura cancelada: {exc}. Perfil original restaurado y verificado.") from exc


def save_backup(profile, path=None):
    target = Path(path).expanduser() if path else BACKUP_DIR / (
        f"perfil-{profile.number}-{dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.bin")
    uid = int(os.environ.get("SUDO_UID", os.getuid()))
    gid = int(os.environ.get("SUDO_GID", os.getgid()))
    if path is None and not target.parent.exists():
        target.parent.mkdir(mode=0o700)
        if os.geteuid() == 0:
            os.chown(target.parent, uid, gid)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, "wb") as output:
        output.write(profile.raw)
        output.flush()
        os.fsync(output.fileno())
        if os.geteuid() == 0:
            os.fchown(output.fileno(), uid, gid)
    return target.resolve()


def print_profile(profile):
    print(f"Perfil: {profile.number}")
    if not profile.effects:
        print("Sin efectos descritos por el firmware.")
    for e in profile.effects:
        print(f"  Efecto {e.number}: {EFFECT_NAMES.get(e.kind, 'Tipo desconocido')} (0x{e.kind:02X})")
        print(f"    Velocidad: {e.speed} | Direccion: {e.direction} | Modo de color: {e.mode}")
        print(f"    Colores: {', '.join(rgb_hex(c) for c in e.colors) or 'Sin paleta personalizada'}")
        print(f"    Zonas ({len(e.zones)}): {', '.join(str(x) for x in e.zones) or 'Sin zonas enumeradas'}")


def make_parser():
    parser = argparse.ArgumentParser(prog="loq-spectrum", description="Control nativo Spectrum para Lenovo LOQ 15AHP11.")
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="Consultar compatibilidad, brillo y perfil.")
    p = sub.add_parser("list", help="Mostrar el perfil activo; --scan selecciona temporalmente otros.")
    p.add_argument("--scan", action="store_true",
                   help="Seleccionar los perfiles candidatos 1 a 6 y volver al inicial.")
    p = sub.add_parser("show", help="Mostrar los efectos del perfil activo (o su ID).")
    p.add_argument("profile", nargs="?", type=profile_id)
    p = sub.add_parser("brightness", help="Consultar o ajustar brillo nativo.")
    p.add_argument("level", nargs="?", type=brightness_value)
    p = sub.add_parser("power-button", help="Consultar o ajustar el brillo del boton de encendido (1–4, acpi_call).")
    p.add_argument("level", nargs="?", type=int, choices=range(1, 5))
    p = sub.add_parser("select", help="Seleccionar un perfil mediante C8 y verificar sus efectos.")
    p.add_argument("profile", type=profile_id)
    p = sub.add_parser("color", help="Cambiar un color existente, dejando intactos efecto y zonas.")
    p.add_argument("effect", type=int)
    p.add_argument("rgb", type=rgb_value)
    p.add_argument("--index", type=int, default=1, help="Indice del color en la paleta, desde 1.")
    p.add_argument("--profile", type=profile_id)
    p = sub.add_parser("layout", help="Redistribuir zonas de efectos existentes (experimental).")
    p.add_argument("groups", nargs="+", type=group_value, metavar="EFECTO:ZONAS")
    p.add_argument("--profile", type=profile_id)
    p.add_argument("--apply", action="store_true", help="Escribir en firmware; sin esta opcion solo se muestra.")
    p = sub.add_parser("compose", help="Construir un perfil con efectos verificados del 83TN.")
    p.add_argument("--effect", action="append", type=composition_value, required=True, metavar="TIPO:PALETA:ZONAS[:VELOCIDAD]",
                   help="Paleta: colores separados por coma o '-'; velocidad opcional segun efecto.")
    p.add_argument("--profile", type=profile_id)
    p.add_argument("--apply", action="store_true", help="Reemplazar los efectos; sin esta opcion solo se muestra.")
    p = sub.add_parser("reset", help="Restablecer la configuracion predeterminada del perfil activo.")
    p.add_argument("--profile", type=profile_id, help="Debe coincidir con el perfil activo.")
    p.add_argument("--apply", action="store_true", help="Escribir; sin esta opcion solo se muestra.")
    p = sub.add_parser("backup", help="Guardar un respaldo binario de 960 bytes sin modificar el perfil.")
    p.add_argument("profile", nargs="?", type=profile_id)
    p.add_argument("--output", type=Path)
    p = sub.add_parser("restore", help="Restaurar un respaldo al perfil del que proviene.")
    p.add_argument("file", type=Path)
    return parser


def main(argv=None):
    args = make_parser().parse_args(argv)
    try:
        if args.cmd == "power-button":
            state, level = (power_button.read_status() if args.level is None
                            else power_button.set_level(args.level))
            print(f"Estado del boton: {state}")
            print(f"Brillo del boton: {level}/4")
            return 0
        with HIDTransport() as transport:
            s = Spectrum(transport)
            if args.cmd == "status":
                print(f"Dispositivo: {transport.path} (048d:c914)")
                compatible = s.compatible()
                print(f"Compatible: {'Si' if compatible else 'No'}")
                if not compatible:
                    raise SpectrumError("Se cancela la consulta de funciones RGB.")
                print(f"Brillo: {s.brightness()}/9")
                print(f"Perfil activo: {s.active_profile()}")
                rows, cols = s.geometry()
                print(f"Geometria logica Spectrum: {rows} filas x {cols} columnas (no implica zonas fisicas)")
                return 0
            s.require_compatible()
            if args.cmd == "list":
                if args.scan:
                    print("Exploracion activa: la iluminacion cambiara temporalmente.", flush=True)
                    original, results = s.scan_profiles()
                    for number, profile, error in results:
                        if profile is None:
                            print(f"Perfil {number}: no verificado ({error})")
                        else:
                            print(f"Perfil {number}: {len(profile.effects)} efectos"
                                  f"{' (activo original)' if number == original else ''}")
                    print(f"Perfil original restaurado: {original}")
                else:
                    profile = s.read_profile()
                    print(f"Perfil {profile.number}: {len(profile.effects)} efectos (activo)")
                    print("Otros perfiles no consultados; usa 'list --scan' para explorarlos temporalmente.")
            elif args.cmd == "show":
                print_profile(s.read_profile(args.profile))
            elif args.cmd == "brightness":
                level = s.brightness() if args.level is None else s.set_brightness(args.level)
                print(f"Brillo: {level}/9")
            elif args.cmd == "select":
                print(f"Perfil activo: {s.select_profile(args.profile)}")
            elif args.cmd == "backup":
                print(f"Respaldo: {save_backup(s.read_profile(args.profile), args.output)}")
            elif args.cmd == "color":
                original = s.read_profile(args.profile)
                modified = original.with_color(args.effect, args.index, args.rgb)
                if modified.raw == original.raw:
                    print("El color ya coincide; sin escritura.")
                    return 0
                backup = save_backup(original)
                print(f"Respaldo previo: {backup}", flush=True)
                print_profile(s.apply_profile(modified, original))
                print("Perfil escrito y verificado.")
            elif args.cmd in ("layout", "compose", "reset"):
                original = s.read_profile(args.profile)
                if args.cmd == "layout":
                    groups = dict(args.groups)
                    if len(groups) != len(args.groups):
                        raise SpectrumError("Un efecto se ha indicado mas de una vez.")
                    modified = original.with_layout(groups)
                elif args.cmd == "compose":
                    modified = original.composed(args.effect)
                else:
                    modified = original.defaulted()
                    print(f"Predeterminado nativo (C9): {default_description(original.number)}")
                    if original.number == 3:
                        print("Aviso: el efecto de audio no esta validado como funcional en Linux.")
                if not args.apply:
                    print("Vista previa textual del perfil propuesto (sin escritura):")
                    print_profile(modified)
                    print("Usa --apply para guardar el perfil en el firmware.")
                elif modified.raw == original.raw:
                    print("El perfil ya coincide; sin escritura.")
                else:
                    backup = save_backup(original)
                    print(f"Respaldo previo: {backup}", flush=True)
                    print_profile(s.apply_profile(modified, original))
                    print("Perfil escrito y verificado.")
            elif args.cmd == "restore":
                data = args.file.expanduser().read_bytes()
                if len(data) != REPORT_SIZE:
                    raise SpectrumError("El respaldo tiene que medir exactamente 960 bytes.")
                replacement = Profile.parse(data)
                original = s.read_profile(replacement.number)
                if replacement.raw == original.raw:
                    print("El perfil ya coincide; sin escritura.")
                    return 0
                backup = save_backup(original)
                print(f"Respaldo previo: {backup}", flush=True)
                print_profile(s.apply_profile(replacement, original))
                print("Perfil restaurado y verificado.")
        return 0
    except PermissionError as exc:
        print(f"Error de permisos: {exc}. Ejecuta con sudo; no amplies permisos del teclado.", file=sys.stderr)
    except (SpectrumError, power_button.PowerButtonError, OSError, argparse.ArgumentTypeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
    except KeyboardInterrupt:
        print("Interrumpido.", file=sys.stderr)
        return 130
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
