"""Narrow privileged bridge: one explicitly requested Spectrum action, then exit."""
from __future__ import annotations
import hashlib
import json
import os
import re
import stat
import sys

import power_button

from loq_spectrum import (
    BACKUP_DIR, EFFECT_NAMES, HIDTransport, Profile, REPORT_SIZE, Spectrum,
    SpectrumError, rgb_hex, rgb_value, save_backup, validate_partition, validate_palette,
    COMPOSE_PRESETS, validate_speed, SLOT_DEFAULTS,
)


def digest(profile):
    return hashlib.sha256(profile.raw).hexdigest()


def snapshot(s, profile=None):
    profile = profile or s.read_profile()
    return {
        "profile": profile.number, "brightness": s.brightness(),
        "digest": digest(profile), "device": str(s.transport.path),
        "is_default": profile.is_native_default,
        "power_button": power_button.optional_status(),
        "effects": [
            {"number": e.number, "kind": e.kind, "name": EFFECT_NAMES.get(e.kind, "Desconocido"),
             "speed": e.speed, "clockwise": e.clockwise, "direction": e.direction,
             "mode": e.mode, "colors": [rgb_hex(c) for c in e.colors], "zones": list(e.zones)}
            for e in profile.effects
        ],
    }


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise SpectrumError("Valor numerico fuera de rango.")
    return value


def expected_profile(s, req):
    original = s.read_profile(integer(req.get("profile"), 1, 6))
    if req.get("digest") != digest(original):
        raise SpectrumError("El perfil cambio desde la lectura. Actualiza antes de editar.")
    return original


def compose_specs(effects):
    if not isinstance(effects, list) or not 1 <= len(effects) <= 2:
        raise SpectrumError("Se requieren uno o dos efectos.")
    specs = []
    for effect in effects:
        if not isinstance(effect, dict) or not isinstance(effect.get("type"), str) or effect["type"] not in COMPOSE_PRESETS:
            raise SpectrumError("Efecto no admitido.")
        colors = effect.get("colors", [effect.get("color")])
        if not isinstance(colors, list) or len(colors) > 4 or any(not isinstance(c, str) for c in colors):
            raise SpectrumError("Paleta invalida.")
        zones = effect.get("zones")
        if not isinstance(zones, list) or len(zones) > 24:
            raise SpectrumError("Lista de zonas invalida.")
        palette = validate_palette(effect["type"], tuple(rgb_value(c) for c in colors))
        speed = validate_speed(effect["type"], effect.get("speed"))
        specs.append((effect["type"], palette, tuple(integer(z, 1, 24) for z in zones), speed))
    validate_partition(z for _, _, z, _ in specs)
    return specs


def read_backup(name):
    if not isinstance(name, str) or not re.fullmatch(r"perfil-[1-6]-\d{8}-\d{6}-\d{6}\.bin", name):
        raise SpectrumError("Nombre de respaldo no valido.")
    path = BACKUP_DIR / name
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size != REPORT_SIZE:
            raise SpectrumError("El respaldo no es un reporte valido.")
        data = os.read(fd, REPORT_SIZE + 1)
    finally:
        os.close(fd)
    return Profile.parse(data)


def execute(s, req):
    if not isinstance(req, dict):
        raise SpectrumError("Solicitud invalida.")
    action = req.get("action")
    s.require_compatible()
    if action == "refresh":
        return {"snapshot": snapshot(s)}
    if action == "select":
        s.select_profile(integer(req.get("profile"), 1, 6))
        return {"snapshot": snapshot(s)}
    if action == "brightness":
        integer(req.get("profile"), 1, 6)
        if s.active_profile() != req["profile"]:
            raise SpectrumError("El perfil activo cambio. Actualiza primero.")
        s.set_brightness(integer(req.get("value"), 0, 9))
        return {"snapshot": snapshot(s)}
    if action == "power-button":
        level = integer(req.get("value"), 1, 4)
        try:
            state, actual = power_button.set_level(level)
        except (power_button.PowerButtonError, OSError) as exc:
            return {"snapshot": snapshot(s), "message": str(exc)}
        result = snapshot(s)
        return {"snapshot": result, "message": f"Brillo del botón: {actual}/4; estado {state} conservado."}
    if action not in ("compose", "restore", "reset"):
        raise SpectrumError("Accion no admitida.")
    original = expected_profile(s, req)
    if action == "compose":
        replacement = original.composed(compose_specs(req.get("effects")))
    elif action == "reset":
        replacement = original.defaulted()
    else:
        replacement = read_backup(req.get("backup"))
    if replacement.number != original.number:
        raise SpectrumError("El respaldo pertenece a otro perfil.")
    if replacement.raw == original.raw:
        return {"snapshot": snapshot(s, original), "message": "Sin cambios."}
    previous = save_backup(original)
    try:
        profile = s.apply_profile(replacement, original)
    except Exception as exc:
        raise SpectrumError(f"{exc}\nRespaldo previo: {previous}") from exc
    return {"snapshot": snapshot(s, profile), "backup": previous.name,
            "message": ("Perfil predeterminado restaurado y verificado por relectura."
                        if action == "reset" else "Perfil escrito y verificado por relectura.")}


def main():
    try:
        line = sys.stdin.buffer.read(16385)
        if not line or len(line) > 16384:
            raise SpectrumError("Solicitud vacia o demasiado grande.")
        req = json.loads(line)
        with HIDTransport() as transport:
            result = execute(Spectrum(transport), req)
        print(json.dumps({"ok": True, **result}))
        return 0
    except (Exception, KeyboardInterrupt) as exc:
        print(json.dumps({"ok": False, "error": str(exc) or "Operacion interrumpida."}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
