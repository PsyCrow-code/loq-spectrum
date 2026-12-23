"""Pure editor model; no HID, GUI or privilege requirements."""
from dataclasses import dataclass, field
import colorsys
from loq_spectrum import ZONE_IDS, rgb_value, validate_partition, COMPOSE_PRESETS, SpectrumError, validate_speed, validate_palette

# LampArray coordinates in millimetres, captured on the 83TN. The user
# visually verified the horizontal order at Spectrum zones 1, 6, 12, 13, 19, 24.
# Unchecked zones are inferred to follow the same +1 ID correspondence.
KEYBOARD_WIDTH_MM = 333.0
ZONE_X_MM = (9.0, 20.6, 31.6, 44.9, 57.1, 69.6, 85.2, 94.2, 109.2,
             121.7, 134.2, 150.2, 161.2, 178.2, 194.0, 214.9, 225.9,
             240.8, 253.3, 263.4, 272.1, 294.5, 317.3, 324.4)
ZONE_REFERENCES = {1: "extremo izquierdo", 6: "alineada con C", 12: "alineada con J",
                   13: "alineada con M", 19: "antes del teclado numérico", 24: "extremo derecho"}


def horizontal_segments(width):
    """Approximate zone boundaries by adjacent centre midpoints, in pixels.

    LampArray gives centre coordinates, not the actual physical LED footprint.
    Return 24 contiguous (offset, width) pairs in Spectrum order.
    """
    if type(width) is not int or width < 72:
        raise ValueError("Ancho insuficiente para dibujar 24 zonas.")
    edges_mm = (0.0,) + tuple((a + b) / 2 for a, b in zip(ZONE_X_MM, ZONE_X_MM[1:])) + (KEYBOARD_WIDTH_MM,)
    edges_px = [round(x / KEYBOARD_WIDTH_MM * width) for x in edges_mm]
    return tuple((left, right - left) for left, right in zip(edges_px, edges_px[1:]))


@dataclass
class Draft:
    kinds: list
    colors: list
    groups: list
    second_colors: list = field(default_factory=list)
    third_colors: list = field(default_factory=list)
    fourth_colors: list = field(default_factory=list)
    speeds: list = field(default_factory=list)
    counts: list = field(default_factory=list)

    def __post_init__(self):
        for name, default in (("second_colors", "#0000FF"), ("third_colors", "#00FF00"),
                              ("fourth_colors", "#FFFF00"), ("speeds", None), ("counts", None)):
            if not getattr(self, name):
                setattr(self, name, [default] * len(self.kinds))

    @classmethod
    def new(cls):
        return cls(["fijo"], ["#8000FF"], [set(ZONE_IDS)])

    @classmethod
    def from_snapshot(cls, snapshot):
        effects = snapshot["effects"]
        if not 1 <= len(effects) <= 2:
            return None
        kinds, groups, speeds, counts, palettes = [], [], [], [], []
        for i, effect in enumerate(effects, 1):
            kind = next((name for name, preset in COMPOSE_PRESETS.items()
                         if preset.kind == effect["kind"] and preset.mode == effect["mode"]
                         and effect["speed"] in preset.speeds
                         and len(effect["colors"]) in preset.palette_counts), None)
            if (kind is None or effect["direction"] != 4 or effect["clockwise"] != 0
                    or effect["number"] != i or len(set(effect["zones"])) != len(effect["zones"])):
                return None
            kinds.append(kind)
            groups.append(set(effect["zones"]))
            speeds.append(effect["speed"])
            counts.append(len(effect["colors"]))
            palette = list(effect["colors"])
            palette.extend(["#FF0000", "#0000FF", "#00FF00", "#FFFF00"][len(palette):])
            palettes.append(palette)
        try:
            validate_partition(groups)
        except SpectrumError:
            return None
        if "apagado" in kinds and (len(kinds) != 1 or groups[0] != ZONE_IDS):
            return None
        return cls(kinds, [p[0] for p in palettes], groups,
                   [p[1] for p in palettes], [p[2] for p in palettes], [p[3] for p in palettes],
                   speeds, counts)

    def set_count(self, count):
        if count == len(self.kinds):
            return
        if count == 2:
            self.kinds.append("pulso")
            self.colors.append("#08FF00")
            self.second_colors.append("#0000FF")
            self.third_colors.append("#00FF00")
            self.fourth_colors.append("#FFFF00")
            self.speeds.append(None)
            self.counts.append(None)
            self.groups = [set(range(1, 13)), set(range(13, 25))]
        elif count == 1:
            for name in ("kinds", "colors", "second_colors", "third_colors", "fourth_colors", "speeds", "counts"):
                setattr(self, name, getattr(self, name)[:1])
            self.groups = [set(ZONE_IDS)]
        else:
            raise ValueError("Numero de efectos invalido.")

    def assign(self, zone, group):
        if zone not in ZONE_IDS or not -1 <= group < len(self.groups):
            raise ValueError("Zona o grupo invalido.")
        current = next((i for i, g in enumerate(self.groups) if zone in g), -1)
        if current == group:
            return False
        if current >= 0:
            if len(self.groups[current]) == 1:
                return False
            self.groups[current].remove(zone)
        if group >= 0:
            self.groups[group].add(zone)
        return True

    def reset_half(self):
        if len(self.groups) == 2:
            self.groups = [set(range(1, 13)), set(range(13, 25))]

    def set_kind(self, index, kind):
        if self.kinds[index] != kind:
            self.kinds[index] = kind
            self.speeds[index] = None
            self.counts[index] = None

    def speed(self, index):
        preset = COMPOSE_PRESETS[self.kinds[index]]
        return self.speeds[index] if self.speeds[index] in preset.speeds else preset.speed

    def palette_count(self, index):
        preset = COMPOSE_PRESETS[self.kinds[index]]
        return self.counts[index] if self.counts[index] in preset.palette_counts else preset.palette_count

    def all_colors(self, index):
        return [self.colors[index], self.second_colors[index], self.third_colors[index], self.fourth_colors[index]]

    def set_color(self, index, position, color):
        [self.colors, self.second_colors, self.third_colors, self.fourth_colors][position][index] = color

    def palette(self, index):
        return self.all_colors(index)[:self.palette_count(index)]

    def preview_color(self, index, zone):
        if index < 0 or self.kinds[index] == "apagado":
            return "#171717" if index < 0 else "#000000"
        kind = self.kinds[index]
        palette = self.palette(index)
        if len(palette) == 1:
            return palette[0]
        group = sorted(self.groups[index])
        pos = group.index(zone) / max(1, len(group)-1)
        if len(palette) >= 2:
            segment = pos * (len(palette) - 1)
            left = min(int(segment), len(palette) - 2)
            ratio = segment - left
            a, b = map(rgb_value, palette[left:left+2])
            return "#{:02X}{:02X}{:02X}".format(*(round(x + (y-x)*ratio) for x, y in zip(a,b)))
        if kind == "arcoiris":
            return "#{:02X}{:02X}{:02X}".format(*(round(c*255) for c in colorsys.hsv_to_rgb(pos * 0.86, .95, .95)))
        return "#67748A"

    def specs(self):
        validate_partition(self.groups)
        if "apagado" in self.kinds and (len(self.kinds) != 1 or self.groups[0] != ZONE_IDS):
            raise SpectrumError("Apagado requiere un único efecto con 24 zonas.")
        result = []
        for i, (kind, group) in enumerate(zip(self.kinds, self.groups)):
            palette = self.palette(i)
            validate_palette(kind, [rgb_value(color) for color in palette])
            speed = validate_speed(kind, self.speed(i))
            result.append({"type": kind, "colors": palette, "zones": sorted(group), "speed": speed})
        return result
