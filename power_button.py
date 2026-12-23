"""Optional, model-specific power-button brightness via the verified ACPI method.

Only the two captured WMAF operations are issued. No general ACPI-call interface,
mode/color changes, EC register writes, or persistent service are provided.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
from pathlib import Path
import re
import stat
import time

DMI_PRODUCT = Path("/sys/class/dmi/id/product_name")
WMI_DEVICE = Path("/sys/bus/wmi/devices/8C5B9127-ECD4-4657-980F-851019F99CA5")
ACPI_DEVICES = Path("/sys/bus/acpi/devices")
CALL_PATH = Path("/proc/acpi/call")
LOCK_PATH = Path("/run/loq-spectrum-power-button.lock")
METHOD = r"\_SB_.GZFD.WMAF"


class PowerButtonError(RuntimeError):
    pass


def check_hardware():
    try:
        if DMI_PRODUCT.read_text().strip() != "83TN":
            raise PowerButtonError("El boton de encendido solo se ha verificado en el modelo 83TN.")
        if ((WMI_DEVICE / "object_id").read_text().strip() != "AF"
                or (WMI_DEVICE / "instance_count").read_text().strip() != "1"):
            raise PowerButtonError("Interfaz WMI de iluminacion no reconocida.")
        node = WMI_DEVICE.resolve(strict=True)
        ancestor = next((p.name for p in node.parents if p.name.startswith("PNP0C14:")), None)
        if ancestor is None or (ACPI_DEVICES / ancestor / "path").read_text().strip() not in (
                r"\_SB_.GZFD", r"\_SB.GZFD"):
            raise PowerButtonError("Ruta ACPI de iluminacion no reconocida.")
    except OSError as exc:
        raise PowerButtonError("No se encontro la interfaz ACPI de iluminacion del 83TN.") from exc
    if not CALL_PATH.is_file():
        raise PowerButtonError("Modulo acpi_call no disponible. Ejecuta sudo modprobe acpi_call.")


@contextlib.contextmanager
def locked():
    check_hardware()
    fd = os.open(LOCK_PATH, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_nlink != 1 or st.st_mode & 0o077:
            raise PowerButtonError("Archivo de bloqueo ACPI no valido.")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _call(method_id, data):
    # Private narrow function: even internal callers cannot invoke other methods.
    if method_id == 1 and data == bytes([4]):
        pass
    elif (method_id == 2 and len(data) == 3 and data[0] == 4
          and data[1] in range(4) and data[2] in range(1, 5)):
        pass
    else:
        raise PowerButtonError("Comando ACPI de iluminacion no permitido.")
    with CALL_PATH.open("w") as output:
        output.write(f"{METHOD} 0 {method_id} b{data.hex()}\n")
    with CALL_PATH.open("r") as result:
        return result.read(128).strip("\x00 \t\r\n")


def _read():
    response = _call(1, bytes([4]))
    match = re.fullmatch(r"\{\s*(0x[0-9a-fA-F]+),\s*(0x[0-9a-fA-F]+)\s*\}", response)
    if not match:
        raise PowerButtonError("Respuesta ACPI de iluminacion inesperada.")
    state, level = (int(v, 16) for v in match.groups())
    if state not in range(4) or level not in range(1, 5):
        raise PowerButtonError("Estado o brillo del boton no documentado; no se escribira.")
    return state, level


def _write(state, level):
    response = _call(2, bytes([4, state, level]))
    if not re.fullmatch(r"0x0+", response):
        raise PowerButtonError("El metodo ACPI no confirmo la escritura.")
    time.sleep(0.5)


def read_status():
    with locked():
        return _read()


def set_level(level):
    if type(level) is not int or level not in range(1, 5):
        raise PowerButtonError("El brillo del boton debe estar entre 1 y 4.")
    with locked():
        state, old_level = _read()
        if level == old_level:
            return state, old_level
        try:
            _write(state, level)
            actual = _read()
            if actual != (state, level):
                raise PowerButtonError(f"El firmware devolvio estado {actual[0]}, brillo {actual[1]}.")
            return actual
        except (Exception, KeyboardInterrupt) as exc:
            # Don't write a stale state back if Fn or firmware changed it.
            try:
                current = _read()
                if current[0] != state:
                    raise PowerButtonError("El estado cambio externamente; no se sobrescribira.")
                if current[1] != old_level:
                    _write(state, old_level)
                    if _read() != (state, old_level):
                        raise PowerButtonError("La recuperacion del brillo no coincide.")
            except (Exception, KeyboardInterrupt) as recovery:
                raise PowerButtonError(f"Error de ajuste: {exc}. No se pudo confirmar la recuperacion: {recovery}.") from recovery
            raise PowerButtonError(f"Error de ajuste: {exc}. Brillo original verificado.") from exc


def optional_status():
    try:
        state, level = read_status()
        return {"available": True, "state": state, "level": level}
    except (PowerButtonError, OSError) as exc:
        return {"available": False, "reason": str(exc)}
