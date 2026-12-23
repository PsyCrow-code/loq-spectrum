"""GTK 3 editor for the native LOQ Spectrum controller."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gtk, Gdk, GLib

from gui_model import Draft, ZONE_X_MM, ZONE_REFERENCES, horizontal_segments
from loq_spectrum import COMPOSE_PRESETS, SpectrumError, SLOT_DEFAULTS, default_description

HERE = Path(__file__).resolve().parent
CSS = b"""
.spectrum-sidebar { padding: 18px; border-right: 1px solid alpha(currentColor,.20); }
.spectrum-section { font-size: 15px; font-weight: bold; }
.spectrum-muted { opacity: .75; }
.spectrum-zone { min-height: 44px; min-width: 0; padding: 0; margin: 0; border-radius: 3px; border-width: 1px; font-size: 10px; font-weight: bold; }
.spectrum-profile { min-height: 35px; }
.spectrum-panel { padding: 14px; }
"""


def helper_request(request):
    result = subprocess.run(
        ["sudo", "-n", "--", "/usr/bin/python3", str(HERE / "gui_helper.py")],
        input=json.dumps(request), text=True, capture_output=True,
    )
    try:
        response = json.loads(result.stdout)
    except (ValueError, TypeError):
        raise RuntimeError((result.stderr.strip() or "No se recibio respuesta del controlador.")
                           + "\nSi caducó la autorización, cierra la ventana y ejecuta sudo -v antes de abrirla.")
    if not response.get("ok"):
        raise RuntimeError(response.get("error", "Error del controlador."))
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "El controlador terminó con un error.")
    return response


def heading(text):
    label = Gtk.Label(label=text, xalign=0)
    label.get_style_context().add_class("spectrum-section")
    return label


def muted(text):
    label = Gtk.Label(label=text, xalign=0)
    label.set_line_wrap(True)
    label.get_style_context().add_class("spectrum-muted")
    return label


def button(text, callback):
    btn = Gtk.Button(label=text)
    btn.connect("clicked", callback)
    return btn


class Window(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="LOQ Spectrum")
        self.set_default_size(940, 710)
        self.set_size_request(720, 540)
        self.busy = False
        self.snapshot = None
        self.draft = None
        self.dirty = False
        self.syncing = False
        self.undo = {}
        self.zone_buttons = []
        self.zone_providers = []
        self.zone_map_width = None
        self.editor_group = 0
        self.connect("delete-event", self.on_close)

        header = Gtk.HeaderBar(title="LOQ Spectrum", subtitle="Iluminación nativa · Lenovo LOQ", show_close_button=True)
        self.set_titlebar(header)
        self.refresh_button = button("Actualizar", self.refresh)
        header.pack_start(self.refresh_button)
        self.save_button = button("Guardar perfil", self.apply)
        self.save_button.get_style_context().add_class("suggested-action")
        header.pack_end(self.save_button)

        root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.add(root)
        self.sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.sidebar.set_size_request(195, -1)
        self.sidebar.get_style_context().add_class("spectrum-sidebar")
        root.pack_start(self.sidebar, False, False, 0)
        self.sidebar.pack_start(heading("Perfiles del teclado"), False, False, 0)
        self.profile_buttons = []
        for number in range(1, 7):
            b = button(f"Perfil {number}", lambda _, n=number: self.select(n))
            b.get_style_context().add_class("spectrum-profile")
            self.sidebar.pack_start(b, False, False, 0)
            self.profile_buttons.append(b)
        self.device_label = muted("Buscando controlador…")
        self.device_label.set_max_width_chars(23)
        self.sidebar.pack_end(self.device_label, False, False, 0)
        sidebar_note = muted("Los perfiles se almacenan en el controlador del teclado.")
        sidebar_note.set_max_width_chars(23)
        self.sidebar.pack_end(sidebar_note, False, False, 0)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        root.pack_start(content, True, True, 0)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        content.pack_start(scroll, True, True, 0)
        self.main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=13)
        self.main.set_border_width(20)
        scroll.add(self.main)

        status_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.main.pack_start(status_row, False, False, 0)
        self.current_heading = heading("Perfil activo")
        status_row.pack_start(self.current_heading, True, True, 0)
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.main.pack_start(actions, False, False, 0)
        self.reset_button = button("Restablecer predeterminado…", self.reset_default)
        self.reset_button.set_tooltip_text("Restaura solo el perfil activo y guarda un respaldo de su configuración anterior.")
        actions.pack_start(self.reset_button, False, False, 0)
        self.undo_button = button("Deshacer último cambio", self.restore)
        actions.pack_end(self.undo_button, False, False, 0)
        self.current_details = Gtk.Label(xalign=0)
        self.current_details.set_line_wrap(True)
        self.current_details.set_selectable(True)
        self.main.pack_start(self.current_details, False, False, 0)
        self.main.pack_start(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), False, False, 0)

        self.main.pack_start(heading("Brillo del teclado"), False, False, 0)
        light = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.main.pack_start(light, False, False, 0)
        self.brightness = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 9, 1)
        self.brightness.set_digits(0)
        self.brightness.set_draw_value(True)
        for n in range(0, 10, 3):
            self.brightness.add_mark(n, Gtk.PositionType.BOTTOM, str(n))
        self.brightness.set_hexpand(True)
        light.pack_start(self.brightness, True, True, 0)
        self.brightness_button = button("Aplicar brillo", self.set_brightness)
        light.pack_end(self.brightness_button, False, False, 0)
        self.main.pack_start(heading("Brillo del botón de encendido"), False, False, 0)
        power_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.main.pack_start(power_row, False, False, 0)
        self.power_level = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, 4, 1)
        self.power_level.set_digits(0)
        self.power_level.set_draw_value(True)
        for n in range(1, 5):
            self.power_level.add_mark(n, Gtk.PositionType.BOTTOM, str(n))
        power_row.pack_start(self.power_level, True, True, 0)
        self.power_apply = button("Aplicar brillo", self.set_power_button)
        power_row.pack_end(self.power_apply, False, False, 0)
        self.power_info = muted("Consultando disponibilidad…")
        self.main.pack_start(self.power_info, False, False, 0)
        self.main.pack_start(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), False, False, 0)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        top.pack_start(heading("Editor de efectos"), True, True, 0)
        self.new_button = button("Nuevo diseño", self.new_draft)
        top.pack_end(self.new_button, False, False, 0)
        self.main.pack_start(top, False, False, 0)
        self.editor_info = muted("Lee el perfil para comenzar.")
        self.main.pack_start(self.editor_info, False, False, 0)
        self.editor = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.main.pack_start(self.editor, False, False, 0)
        count_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        count_row.pack_start(Gtk.Label(label="Número de efectos"), False, False, 0)
        self.count = Gtk.ComboBoxText()
        self.count.append("1", "1 efecto")
        self.count.append("2", "2 efectos")
        self.count.connect("changed", self.count_changed)
        count_row.pack_start(self.count, False, False, 0)
        self.half_button = button("Dividir 12 / 12", self.half)
        count_row.pack_end(self.half_button, False, False, 0)
        self.editor.pack_start(count_row, False, False, 0)
        self.effect_rows = []
        first_radio = None
        for i in range(2):
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.pack_start(top_row, False, False, 0)
            radio = Gtk.RadioButton.new_with_label_from_widget(first_radio, f"Efecto {i+1}")
            first_radio = first_radio or radio
            radio.connect("toggled", self.group_selected, i)
            top_row.pack_start(radio, False, False, 0)
            kind = Gtk.ComboBoxText()
            for key, preset in COMPOSE_PRESETS.items():
                kind.append(key, preset.label)
            kind.connect("changed", self.kind_changed, i)
            top_row.pack_start(kind, True, True, 0)
            zones_label = Gtk.Label(xalign=1)
            zones_label.set_width_chars(9)
            top_row.pack_end(zones_label, False, False, 0)
            options = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.pack_start(options, False, False, 0)
            speed_label = Gtk.Label(label="Velocidad")
            speed = Gtk.ComboBoxText()
            for n in (1, 2, 3):
                speed.append(str(n), str(n))
            speed.connect("changed", self.speed_changed, i)
            options.pack_start(speed_label, False, False, 0)
            options.pack_start(speed, False, False, 0)
            count_label = Gtk.Label(label="Colores")
            palette_count = Gtk.ComboBoxText()
            for n in (1, 2, 3, 4):
                palette_count.append(str(n), str(n))
            palette_count.connect("changed", self.palette_changed, i)
            options.pack_start(count_label, False, False, 0)
            options.pack_start(palette_count, False, False, 0)
            pickers = []
            for pos in range(4):
                picker = Gtk.ColorButton()
                picker.set_use_alpha(False)
                picker.set_tooltip_text(f"Color {pos+1}")
                picker.connect("color-set", self.color_changed, i, pos)
                options.pack_start(picker, False, False, 0)
                pickers.append(picker)
            self.editor.pack_start(row, False, False, 0)
            self.effect_rows.append((row, radio, kind, speed_label, speed, count_label, palette_count, pickers, zones_label))

        self.unassigned_radio = Gtk.RadioButton.new_with_label_from_widget(first_radio, "Sin asignar")
        self.unassigned_radio.connect("toggled", self.group_selected, -1)
        self.editor.pack_start(self.unassigned_radio, False, False, 0)
        self.editor.pack_start(muted("Selecciona un efecto o Sin asignar y pulsa las zonas. Cada zona puede pertenecer a un solo efecto."), False, False, 0)
        self.zone_map = Gtk.Layout()
        self.zone_map.set_size_request(360, 62)
        self.zone_map.set_size(360, 62)
        for z in range(1, 25):
            btn = button(str(z), lambda _, zone=z: self.assign(zone))
            btn.get_style_context().add_class("spectrum-zone")
            btn.get_accessible().set_name(f"Zona {z}")
            provider = Gtk.CssProvider()
            btn.get_style_context().add_provider(provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
            self.zone_map.put(btn, 0, 5)
            self.zone_buttons.append(btn)
            self.zone_providers.append(provider)
        self.zone_map.connect("size-allocate", self.resize_zone_map)
        self.editor.pack_start(self.zone_map, False, False, 0)
        ends = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        ends.pack_start(muted("Izquierda"), False, False, 0)
        ends.pack_end(muted("Derecha"), False, False, 0)
        self.editor.pack_start(ends, False, False, 0)
        self.editor.pack_start(muted("24 zonas de izquierda a derecha. Posiciones aproximadas según los centros LampArray; seis zonas comprobadas físicamente."), False, False, 0)
        self.editor.pack_start(muted("Vista esquemática, no animada. Gris: aleatorio. Oscuro: sin asignar o apagado."), False, False, 0)
        self.main.pack_start(muted("Guardar sustituye los efectos del perfil activo y crea un respaldo. No se envían comandos mientras editas."), False, False, 0)

        content.pack_start(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), False, False, 0)
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        footer.set_border_width(12)
        self.spinner = Gtk.Spinner()
        footer.pack_start(self.spinner, False, False, 0)
        self.status = muted("Listo.")
        footer.pack_start(self.status, True, True, 0)
        content.pack_end(footer, False, False, 0)
        self.show_all()
        self.update_controls()
        GLib.idle_add(self.initial_read)

    def initial_read(self):
        self.request({"action": "refresh"})
        return False

    def on_close(self, *_):
        if self.busy:
            self.status.set_text("Espera a que termine la operación.")
            return True
        return not self.discard_ok()

    def ask(self, text, secondary=""):
        dialog = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                   buttons=Gtk.ButtonsType.OK_CANCEL, text=text)
        if secondary:
            dialog.format_secondary_text(secondary)
        answer = dialog.run()
        dialog.destroy()
        return answer == Gtk.ResponseType.OK

    def discard_ok(self):
        return not self.dirty or self.ask("¿Descartar el diseño sin guardar?")

    def update_controls(self):
        connected = self.snapshot is not None
        valid = connected and self.draft is not None and not self.busy
        self.refresh_button.set_sensitive(not self.busy)
        self.sidebar.set_sensitive(not self.busy)
        for b in self.profile_buttons:
            b.set_sensitive(connected and not self.busy)
        self.brightness.set_sensitive(connected and not self.busy)
        self.brightness_button.set_sensitive(connected and not self.busy)
        power_available = connected and self.snapshot.get("power_button", {}).get("available", False)
        self.power_level.set_sensitive(power_available and not self.busy)
        self.power_apply.set_sensitive(power_available and not self.busy)
        self.new_button.set_sensitive(connected and not self.busy)
        self.editor.set_sensitive(valid)
        self.half_button.set_sensitive(valid and len(self.draft.kinds) == 2)
        can_save = valid and self.dirty
        if can_save:
            try:
                self.draft.specs()
            except (SpectrumError, ValueError) as exc:
                can_save = False
                self.editor_info.set_text(str(exc))
        self.save_button.set_sensitive(can_save)
        self.undo_button.set_sensitive(connected and not self.busy and self.snapshot["profile"] in self.undo)
        self.reset_button.set_sensitive(connected and not self.busy
                                        and self.snapshot["profile"] in SLOT_DEFAULTS
                                        and (self.dirty or not self.snapshot.get("is_default", False)))

    def request(self, req, preserve_draft=False):
        if self.busy:
            return
        self.busy = True
        self.spinner.start()
        self.status.set_text("Comunicando con el controlador…")
        self.update_controls()

        def worker():
            try:
                reply = helper_request(req)
                GLib.idle_add(self.completed, req, reply, None, preserve_draft)
            except Exception as exc:
                GLib.idle_add(self.completed, req, None, str(exc), preserve_draft)

        threading.Thread(target=worker, daemon=True).start()

    def completed(self, req, reply, error, preserve_draft):
        self.busy = False
        self.spinner.stop()
        if error:
            self.status.set_text(error)
            # No further writes against a potentially stale state. Keep a draft visible
            # but require an explicit refresh before using the controller again.
            self.snapshot = None
            self.current_heading.set_text("Estado sin confirmar")
            self.update_controls()
            return False
        previous = self.snapshot
        self.snapshot = reply["snapshot"]
        number = self.snapshot["profile"]
        if req["action"] in ("compose", "reset") and reply.get("backup"):
            self.undo[number] = reply["backup"]
        elif req["action"] == "restore":
            self.undo.pop(number, None)
        if not preserve_draft or not previous or previous["digest"] != self.snapshot["digest"]:
            self.draft = Draft.from_snapshot(self.snapshot)
            self.dirty = False
        self.render_snapshot()
        self.status.set_text(reply.get("message", "Perfil y brillo consultados."))
        self.update_controls()
        return False

    def render_snapshot(self):
        s = self.snapshot
        self.current_heading.set_text(f"Perfil {s['profile']} activo" + (" · Predeterminado" if s.get("is_default") else ""))
        self.current_details.set_text("\n".join(
            f"{e['number']}. {e['name']} · {', '.join(e['colors']) or 'Sin paleta personalizada'} · {len(e['zones'])} zonas · Vel. {e['speed']}"
            for e in s["effects"]) or "Sin efectos.")
        self.device_label.set_text(f"ITE 8258 · 048d:c914\n{s['device']}")
        for i, b in enumerate(self.profile_buttons, 1):
            b.set_label(f"Perfil {i}" + (" · activo" if i == s["profile"] else ""))
            style = b.get_style_context()
            if i == s["profile"]:
                style.add_class("suggested-action")
            else:
                style.remove_class("suggested-action")
        self.brightness.set_value(s["brightness"])
        power = s.get("power_button", {})
        if power.get("available"):
            self.power_level.set_value(power["level"])
            self.power_info.set_text(f"Estado del botón: {power['state']} · El color no se modifica.")
        else:
            self.power_info.set_text(power.get("reason", "Control del botón no disponible."))
        self.render_draft()

    def render_draft(self):
        self.syncing = True
        try:
            if self.draft is None:
                self.editor_info.set_text(
                    "Predeterminado nativo: incluye 26 identificadores. Puedes crear un diseño nuevo de 24 zonas sin modificarlo hasta guardar."
                    if self.snapshot and self.snapshot.get("is_default") else
                    "Este perfil no se puede reconstruir con los efectos verificados. Puedes crear un diseño nuevo sin modificarlo hasta guardar.")
                self.editor.hide()
                return
            d = self.draft
            self.editor.show()
            self.editor_info.set_text("Diseño sin guardar" if self.dirty else "Diseño del perfil activo")
            self.count.set_active_id(str(len(d.kinds)))
            if self.editor_group >= len(d.kinds):
                self.editor_group = 0
            self.unassigned_radio.set_active(self.editor_group == -1)
            for i, (row, radio, kind, speed_label, speed, count_label, palette_count, pickers, zones_label) in enumerate(self.effect_rows):
                row.set_visible(i < len(d.kinds))
                if i < len(d.kinds):
                    radio.set_active(i == self.editor_group)
                    kind.set_active_id(d.kinds[i])
                    preset = COMPOSE_PRESETS[d.kinds[i]]
                    speed_label.set_visible(preset.variable_speed)
                    speed.set_visible(preset.variable_speed)
                    speed.set_active_id(str(d.speed(i)))
                    variable_palette = len(preset.palette_counts) > 1
                    count_label.set_visible(variable_palette)
                    palette_count.set_visible(variable_palette)
                    palette_count.set_active_id(str(d.palette_count(i)))
                    for pos, picker in enumerate(pickers):
                        rgba = Gdk.RGBA()
                        rgba.parse(d.all_colors(i)[pos])
                        picker.set_rgba(rgba)
                        picker.set_visible(pos < d.palette_count(i))
                    zones_label.set_text(f"{len(d.groups[i])} zonas")
            self.paint_zones()
        finally:
            self.syncing = False

    def paint_zones(self):
        if self.draft is None:
            return
        for zone, (btn, provider) in enumerate(zip(self.zone_buttons, self.zone_providers), 1):
            group = next((i for i, g in enumerate(self.draft.groups) if zone in g), -1)
            color = self.draft.preview_color(group, zone)
            r, g, b = (int(color[i:i+2], 16) for i in (1, 3, 5))
            foreground = "#111111" if (.299*r + .587*g + .114*b) > 145 else "#ffffff"
            provider.load_from_data(f"button {{background-image:none; background-color:{color}; color:{foreground}; text-shadow:none;}}".encode())
            reference = ZONE_REFERENCES.get(zone)
            desc = f"Zona {zone} · X ≈ {ZONE_X_MM[zone-1]:g} mm\n"
            desc += "Sin asignar" if group < 0 else f"Efecto {group+1} · {COMPOSE_PRESETS[self.draft.kinds[group]].label}"
            if reference:
                desc += f"\nReferencia comprobada: {reference}"
            else:
                desc += "\nCorrespondencia estimada"
            btn.set_tooltip_text(desc)
            btn.get_accessible().set_description(desc)

    def resize_zone_map(self, widget, allocation):
        # Gtk.Layout has a virtual surface so child width requests do not
        # lock the minimum window size after widening it.
        width = max(360, allocation.width)
        if width == self.zone_map_width:
            return
        self.zone_map_width = width
        widget.set_size(width, 62)
        for z, (btn, (left, span)) in enumerate(zip(self.zone_buttons, horizontal_segments(width)), 1):
            size = max(1, span - 2)
            btn.set_size_request(size, 50)
            # At a very narrow allocation the number is available in the
            # tooltip / accessible label rather than overflowing its strip.
            btn.set_label(str(z) if size >= 16 else "")
            widget.move(btn, left + 1, 5)

    def changed(self):
        self.dirty = True
        self.render_draft()
        self.update_controls()

    def refresh(self, *_):
        if self.discard_ok():
            self.request({"action": "refresh"})

    def select(self, number):
        if self.discard_ok():
            self.request({"action": "select", "profile": number})

    def new_draft(self, *_):
        if self.discard_ok():
            self.draft = Draft.new()
            self.editor_group = 0
            self.changed()

    def count_changed(self, combo):
        if self.syncing or self.draft is None or combo.get_active_id() is None:
            return
        self.draft.set_count(int(combo.get_active_id()))
        self.changed()

    def group_selected(self, radio, index):
        if not self.syncing and radio.get_active():
            self.editor_group = index

    def editing_effect(self, index):
        return not self.syncing and self.draft is not None and index < len(self.draft.kinds)

    def kind_changed(self, widget, index):
        if self.editing_effect(index) and widget.get_active_id() in COMPOSE_PRESETS:
            self.draft.set_kind(index, widget.get_active_id())
            self.changed()

    def speed_changed(self, widget, index):
        if self.editing_effect(index) and widget.get_active_id() is not None:
            self.draft.speeds[index] = int(widget.get_active_id())
            self.changed()

    def palette_changed(self, widget, index):
        if self.editing_effect(index) and widget.get_active_id() is not None:
            self.draft.counts[index] = int(widget.get_active_id())
            self.changed()

    def color_changed(self, widget, index, pos):
        if self.editing_effect(index):
            c = widget.get_rgba()
            self.draft.set_color(index, pos, "#{:02X}{:02X}{:02X}".format(*(round(x*255) for x in (c.red, c.green, c.blue))))
            self.changed()

    def assign(self, zone):
        if self.draft and self.draft.assign(zone, self.editor_group):
            self.changed()

    def half(self, *_):
        self.draft.reset_half()
        self.changed()

    def set_brightness(self, *_):
        self.request({"action": "brightness", "profile": self.snapshot["profile"], "value": int(self.brightness.get_value())}, preserve_draft=True)

    def set_power_button(self, *_):
        self.request({"action": "power-button", "value": int(self.power_level.get_value())}, preserve_draft=True)

    def apply(self, *_):
        if self.draft is None or self.snapshot is None:
            return
        try:
            specs = self.draft.specs()
        except (SpectrumError, ValueError) as exc:
            self.editor_info.set_text(str(exc))
            return
        detail = "Se reemplazarán los efectos actuales. Se conservará un respaldo previo."
        if sum(len(e["zones"]) for e in specs) < 24:
            detail += "\nHay zonas sin asignar; su comportamiento físico se debe comprobar."
        if len(specs) == 2 and any(e["type"] not in ("fijo", "pulso") for e in specs):
            detail += "\nLa mezcla de otros efectos por zonas requiere validación física."
        if self.ask(f"¿Guardar el diseño en el perfil {self.snapshot['profile']}?",
                    detail):
            self.request({"action": "compose", "profile": self.snapshot["profile"],
                          "digest": self.snapshot["digest"], "effects": specs})

    def reset_default(self, *_):
        if self.busy or not self.snapshot:
            return
        number = self.snapshot["profile"]
        if number not in SLOT_DEFAULTS:
            return
        detail = (default_description(number) +
                  "\n\nSe reemplazará solo este perfil. El brillo y los otros perfiles no cambiarán. "
                  "Se conservará un respaldo y podrás deshacer el cambio.")
        if self.dirty:
            detail += "\nEl diseño no guardado de este perfil se descartará."
        detail += "\nSe solicitará al firmware el predeterminado nativo (C9)."
        if number == 3:
            detail += "\nEl efecto de audio nativo todavía no funciona de manera comprobada en Linux."
        elif number == 5:
            detail += "\nEl predeterminado de fábrica comprobado es violeta #5805FF."
        if self.ask(f"¿Restablecer el perfil {number}?", detail):
            self.request({"action": "reset", "profile": number,
                          "digest": self.snapshot["digest"]})

    def restore(self, *_):
        if self.discard_ok() and self.ask("¿Restaurar el perfil anterior?"):
            number = self.snapshot["profile"]
            self.request({"action": "restore", "profile": number, "digest": self.snapshot["digest"], "backup": self.undo[number]})


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="org.loq.Spectrum")

    def do_activate(self):
        window = self.get_active_window()
        if window is None:
            provider = Gtk.CssProvider()
            provider.load_from_data(CSS)
            Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider,
                                                     Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            window = Window(self)
        window.present()


def main():
    if os.geteuid() == 0:
        print("No ejecutes la interfaz como root. Ejecuta sudo -v y luego ./bin/loq-spectrum-gui.", file=sys.stderr)
        return 1
    return App().run(sys.argv[:1])


if __name__ == "__main__":
    raise SystemExit(main())
