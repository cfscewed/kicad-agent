"""KiCad board -> Altium PcbDoc and PcbLib.

Nothing is routed, placed or poured again: tracks, vias, pads and the copper of every filled zone are taken over as they are.
KiCad: mm, y down. Altium: mils, y up; the lower left corner of the board gets the coordinates 1000, 1000 and the origin."""
import copy
import json
import math
import re
import uuid
from collections import Counter
from dataclasses import replace
from pathlib import Path

import altium_monkey as am
from altium_monkey import AltiumBoardOutline, BoardOutlineVertex, PadShape, PcbBodyProjection, PcbLayer
from altium_monkey.altium_layer_stack_document import AltiumLayerPair, AltiumLayerStackDocument, AltiumRigidStackRowSpec
from altium_monkey.altium_pcb_component_body_authoring import build_authored_component_body
from altium_monkey.altium_pcb_enums import MechanicalLayerKind, PcbRegionKind
from altium_monkey.altium_pcb_rule import AltiumConnectStyleSettings
from altium_monkey.altium_pcbdoc_builder import PcbDocBuilder
from altium_monkey.altium_record_pcb__polygon import PcbPolygonVertex
from shapely import affinity
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.ops import unary_union
from shapely.validation import make_valid

from . import models
from .sch_out import circle3, clean
from .sexpr import all_, flag, load, num, nums, one, pts, val

MIL = 1 / 0.0254
M = PcbLayer
SIDE = {"F.SilkS": M.TOP_OVERLAY, "B.SilkS": M.BOTTOM_OVERLAY, "F.Mask": M.TOP_SOLDER, "B.Mask": M.BOTTOM_SOLDER, "F.Paste": M.TOP_PASTE,
        "B.Paste": M.BOTTOM_PASTE, "F.Fab": M.MECHANICAL_13, "B.Fab": M.MECHANICAL_14, "F.CrtYd": M.MECHANICAL_15, "B.CrtYd": M.MECHANICAL_16,
        "Dwgs.User": M.MECHANICAL_2, "Cmts.User": M.MECHANICAL_3, "Eco1.User": M.MECHANICAL_4, "Eco2.User": M.MECHANICAL_5, "Margin": M.MECHANICAL_6,
        "F.Adhes": M.MECHANICAL_7, "B.Adhes": M.MECHANICAL_8, "User.1": M.MECHANICAL_10, "User.2": M.MECHANICAL_11, "User.3": M.MECHANICAL_12}
MECH = {13: ("Top Assembly", "ASSEMBLY_TOP"), 14: ("Bottom Assembly", "ASSEMBLY_BOTTOM"), 15: ("Top Courtyard", "COURTYARD_TOP"), 16: ("Bottom Courtyard", "COURTYARD_BOTTOM"),
        1: ("Top 3D Body", "BODY_3D_TOP"), 9: ("Bottom 3D Body", "BODY_3D_BOTTOM"), 2: ("Drawings", None), 3: ("Comments", None), 4: ("Eco1", None), 5: ("Eco2", None), 6: ("Margin", None), 7: ("Top Glue", "GLUE_POINTS_TOP"),
        8: ("Bottom Glue", "GLUE_POINTS_BOTTOM")}
TENT = -1000.0      # mask pulled in by more than any pad is wide: no opening


def mm(v):
    return f"{round(v * MIL, 4):g}mil"


class Board:
    def __init__(self, folder, name, sch, log=print):
        self.folder, self.name, self.sch, self.log = Path(folder), name, sch, log
        self.t = load((self.folder / f"{name}.kicad_pcb").read_text(encoding="utf-8"))
        pro = self.folder / f"{name}.kicad_pro"
        self.pro = json.loads(pro.read_text(encoding="utf-8")) if pro.exists() else {}
        self.nets = {str(n[1]): str(n[2]) for n in all_(self.t, "net") if len(n) > 2}
        self.left, self.count = Counter(), Counter()
        rows = [r for r in one(self.t, "layers")[1:] if str(r[1]).endswith(".Cu")]
        order = sorted(rows, key=lambda r: (0 if r[1] == "F.Cu" else 999 if r[1] == "B.Cu" else int(re.search(r"\d+", r[1])[0])))
        self.copper = [str(r[1]) for r in order]
        self.cu = {n: M.TOP if i == 0 else M.BOTTOM if n == "B.Cu" else M(int(M.MID1) + i - 1) for i, n in enumerate(self.copper)}
        self.edge()
        x0, _, _, y1 = self.shape.bounds
        self.ox, self.oy = x0, y1
        self.b = None

    # ---- units
    def X(self, x, y):
        return round((x - self.ox) * MIL + 1000, 4), round((self.oy - y) * MIL + 1000, 4)

    def net(self, node):
        n = one(node, "net")
        if not n:
            return None
        return (str(n[2]) if len(n) > 2 else self.nets.get(str(n[1]), "" if str(n[1]).isdigit() else str(n[1]))) or None

    def layers(self, node, key="layers"):
        """The layers of a node by their KiCad names, with *.Cu and F&B.Cu written out."""
        out = []
        for n in (one(node, key) or [key])[1:]:
            n = str(n)
            if n.startswith("*.") or n.startswith("F&B."):
                end = n.split(".", 1)[1]
                out += self.copper if end == "Cu" and n[0] == "*" else [f"F.{end}", f"B.{end}"]
            else:
                out.append(n)
        return out

    def lay(self, name):
        return self.cu.get(name) or SIDE.get(name)

    # ---- board shape
    def edge(self):
        """Joins the lines and arcs of Edge.Cuts to closed contours. The largest is the board, the others are cut-outs."""
        segs, loops = [], []
        found = [(g, (0, 0, 0)) for g in all_(self.t, "gr_line", "gr_arc", "gr_rect", "gr_circle", "gr_poly")]
        for f in all_(self.t, "footprint"):
            found += [(g, (nums(f, "at") + [0])[:3]) for g in all_(f, "fp_line", "fp_arc", "fp_rect", "fp_circle", "fp_poly")]
        for g, at in found:
            if val(g, "layer") != "Edge.Cuts":
                continue
            kind, go = g[0][3:], lambda p: place(at, p)                          # noqa: E731, B023
            if kind == "line":
                segs.append([go(nums(g, "start")[:2]), go(nums(g, "end")[:2]), None])
            elif kind == "arc":
                segs.append([go(nums(g, "start")[:2]), go(nums(g, "end")[:2]), go(nums(g, "mid")[:2])])
            elif kind == "rect":
                (a, b), (c, d) = nums(g, "start")[:2], nums(g, "end")[:2]
                q = [go(p) for p in ((a, b), (c, b), (c, d), (a, d))]
                loops.append([[q[i], q[(i + 1) % 4], None] for i in range(4)])
            elif kind == "poly":
                q = [go(p) for p in pts(g)]
                loops.append([[q[i], q[(i + 1) % len(q)], None] for i in range(len(q))])
            else:
                (x, y), (ex, ey) = go(nums(g, "center")[:2]), go(nums(g, "end")[:2])
                r = math.hypot(ex - x, ey - y)
                q = [(x + r * math.cos(k * math.pi / 2), y + r * math.sin(k * math.pi / 2)) for k in range(4)]
                h = [(x + r * math.cos((k + .5) * math.pi / 2), y + r * math.sin((k + .5) * math.pi / 2)) for k in range(4)]
                loops.append([[q[i], q[(i + 1) % 4], h[i]] for i in range(4)])
        near = lambda a, b: math.hypot(a[0] - b[0], a[1] - b[1]) < 0.02          # noqa: E731
        while segs:
            loop = [segs.pop(0)]
            while not near(loop[-1][1], loop[0][0]):
                for i, s in enumerate(segs):
                    if near(s[0], loop[-1][1]):
                        loop.append(segs.pop(i))
                        break
                    if near(s[1], loop[-1][1]):
                        s = segs.pop(i)
                        loop.append([s[1], s[0], s[2]])
                        break
                else:
                    raise ValueError("the board outline (Edge.Cuts) is not closed")
            loops.append(loop)
        if not loops:
            raise ValueError("the board has no outline (Edge.Cuts)")
        poly = lambda loop: Polygon([p for s in loop for p in ([s[0]] if not s[2] else arc_points(s[0], s[2], s[1])[:-1])])      # noqa: E731
        loops.sort(key=lambda q: -poly(q).area)
        self.outline, self.cuts = loops[0], loops[1:]
        self.shape = poly(self.outline)
        self.cut_shapes = [poly(c) for c in self.cuts]

    def corners(self, loop):
        out = []
        for a, b, m in loop:
            (x, y), c = self.X(*a), circle3(self.X(*a), self.X(*m), self.X(*b)) if m else None
            out.append(BoardOutlineVertex.arc(x, y, center_mils=(c[0], c[1]), radius_mils=c[2], start_angle_degrees=c[3], end_angle_degrees=c[4]) if c else BoardOutlineVertex.line(x, y))
        return out

    # ---- the whole board
    def start(self, name):
        b = self.b = PcbDocBuilder()
        b.set_board_outline(AltiumBoardOutline(vertices=self.corners(self.outline)))
        b.set_origin_mils(1000, 1000)
        rows = b.board_data
        b.set_layer_stack_document(self.stack())
        b.board_data = all_rows(b.board_data, rows)
        for n, (title, kind) in MECH.items():
            b.set_mechanical_layer(M[f"MECHANICAL_{n}"], name=title)
            if kind:
                b.set_mechanical_layer_kind(M[f"MECHANICAL_{n}"], MechanicalLayerKind[kind])
        for a, c in ((13, 14), (15, 16), (7, 8), (1, 9)):
            b.set_mechanical_layer_pair(M[f"MECHANICAL_{a}"], M[f"MECHANICAL_{c}"])
        return b

    def stack(self):
        setup = one(one(self.t, "setup") or [], "stackup")
        total = num(one(self.t, "general") or [], "thickness", 1.6)
        R, rows = AltiumRigidStackRowSpec, []
        rows += [R("Top Overlay", "overlay"), R("Top Solder", "solder_mask", dielectric_height_mils=0.4, dielectric_constant=3.5, dielectric_material="Solder Resist")]
        title = lambda n: {"F.Cu": "Top Layer", "B.Cu": "Bottom Layer"}.get(n, n.replace(".Cu", ""))                                             # noqa: E731
        if setup:
            for r in all_(setup, "layer"):
                n, t = str(r[1]), num(r, "thickness")
                if n in self.copper:
                    rows.append(R(title(n), "copper", copper_thickness_mils=round(t * MIL, 4)))
                elif n.startswith("dielectric"):
                    rows.append(R(n.replace(" ", "_"), "dielectric", dielectric_height_mils=round(t * MIL, 4), dielectric_constant=num(r, "epsilon_r", 4.5),
                                  dielectric_material=str(val(r, "material", "FR-4")), dielectric_type=0 if val(r, "type") == "core" else 2))
        else:
            out_cu, in_cu, n = 0.035, 0.0152 if len(self.copper) > 2 else 0.035, len(self.copper)
            s = self.given_stack()
            out_cu, in_cu = (s.get("outer_um") or out_cu * 1000) / 1000, (s.get("inner_um") or in_cu * 1000) / 1000 if n > 2 else in_cu
            rest = total - 2 * out_cu - (n - 2) * in_cu
            thin, er = s.get("h") or {2: rest, 4: 0.2}.get(n, 0.1), s.get("er") or {2: 4.5, 4: 4.6}.get(n, 4.05)          # the KiCad agent's own assumption (JLCPCB)
            gaps = [rest] if n == 2 else [thin if i % 2 == 0 else None for i in range(n - 1)]
            cores = gaps.count(None)
            gaps = [g if g else max((rest - thin * (n - 1 - cores)) / cores, 0.1) for g in gaps] if cores else gaps
            self.left[f"The KiCad board doesn't say how thick its layers are. I used {'the stack-up of the design' if s.get('from') == 'the brief' else f'the usual JLCPCB stack-up for {n} layers'} ({total:g} mm board). "
                      "Check it in the Layer Stack Manager if you use impedance profiles"] += 1
            for i, c in enumerate(self.copper):
                rows.append(R(title(c), "copper", copper_thickness_mils=round((out_cu if i in (0, n - 1) else in_cu) * MIL, 4)))
                if i < n - 1:
                    rows.append(R(f"Dielectric {i + 1}", "dielectric", dielectric_height_mils=round(gaps[i] * MIL, 4), dielectric_constant=er,
                                  dielectric_material="FR-4", dielectric_type=0 if i % 2 or n == 2 else 2))
        rows += [R("Bottom Solder", "solder_mask", dielectric_height_mils=0.4, dielectric_constant=3.5, dielectric_material="Solder Resist"), R("Bottom Overlay", "overlay")]
        return AltiumLayerStackDocument.from_rigid_layer_rows(name="Board Layer Stack", rows=rows, layer_pairs=(AltiumLayerPair(0, "TOP", "BOTTOM"),))

    def spec(self):
        f = self.folder / "spec.json"
        try:
            return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        except ValueError:
            return {}

    def given_stack(self):
        return (((self.spec().get("board") or {}).get("layout") or {}).get("copper") or {}).get("stack") or {}

    def build(self, models=None):
        b = self.start(self.name)
        for n in self.nets.values():
            if n:
                b.add_net(n)
        for c in self.cut_shapes:
            b.add_region(outline_points_mils=[self.X(*p) for p in list(c.exterior.coords)[:-1]], layer=M.MULTI_LAYER, region_kind=PcbRegionKind.BOARD_CUTOUT, is_board_cutout=True)
        self.models = models or {}
        for f in all_(self.t, "footprint"):
            self.footprint(f)
        for s in all_(self.t, "segment"):
            b.add_track(self.X(*nums(s, "start")), self.X(*nums(s, "end")), width_mils=num(s, "width") * MIL, layer=self.cu[val(s, "layer")], net=self.net(s))
            self.count["tracks"] += 1
        for s in all_(self.t, "arc"):
            self.arc([self.X(*nums(s, k)) for k in ("start", "mid", "end")], num(s, "width"), self.cu[val(s, "layer")], net=self.net(s))
            self.count["tracks"] += 1
        for v in all_(self.t, "via"):
            self.via(v)
        for g in all_(self.t, "gr_line", "gr_arc", "gr_circle", "gr_rect", "gr_poly", "gr_text", "gr_curve"):
            if val(g, "layer") != "Edge.Cuts":
                self.graphic(g, (0, 0, 0), None, None)
        for g in all_(self.t, "dimension", "image", "target", "table", "gr_text_box", "group"):
            if g[0] != "group":
                self.left[f"{g[0].replace('_', ' ')} on the board left out"] += 1
        self.zones()
        self.rules()
        return b

    def library(self):
        """One footprint per name, taken from the part that lies best: top side, not turned."""
        best = {}
        for f in all_(self.t, "footprint"):
            n = str(f[1]).split(":")[-1]
            a = (nums(f, "at") + [0])[2]
            rank = (val(f, "layer") != "F.Cu", a % 360 != 0, a % 90 != 0)
            if n not in best or rank < best[n][0]:
                best[n] = (rank, f)
        keep = self.b, Counter(self.count), Counter(self.left)
        b = self.start("library")
        for _, f in best.values():
            self.footprint(f, lib=True)
        self.b, self.count, self.left = keep
        return b

    # ---- parts
    def footprint(self, f, lib=False):
        b = self.b
        at = (nums(f, "at") + [0])[:3]
        props = {str(p[1]): p for p in all_(f, "property")}
        ref = str(props["Reference"][2]) if "Reference" in props else ""
        value = str(props["Value"][2]) if "Value" in props else ""
        name = str(f[1]).split(":")[-1]
        top = val(f, "layer") == "F.Cu"
        s = self.sch["parts"].get(ref) or {}
        extra = {}
        if s and not lib:
            extra = dict(source_designator=ref, source_unique_id=s["path"], source_hierarchical_path=s["where"], source_component_library=f"{self.name}.SchLib", source_lib_reference=s["symbol"])
        shown = "Reference" in props and not flag(props["Reference"], "hide")
        i = b.add_component(designator=ref, footprint=name, position_mils=self.X(*at[:2]), layer="TOP" if top else "BOTTOM", rotation_degrees=at[2] % 360,
                            source_footprint_library=f"{self.name}.PcbLib", name_on=shown, comment_on=False, footprint_description=str(val(f, "descr", ""))[:250],
                            parameters=s.get("params") or None, locked=flag(f, "locked"), **extra)
        self.count["parts"] += 1
        for key, is_ref in (("Reference", True), ("Value", False)):
            p = props.get(key)
            if p:
                layer = self.lay(str(val(p, "layer"))) or M.TOP_OVERLAY
                self.text(p, ref if is_ref else value, at, layer, i, own=True, is_designator=is_ref, is_comment=not is_ref)
        for p in all_(f, "pad"):
            self.pad(p, at, i, ref)
        for g in all_(f, "fp_line", "fp_arc", "fp_circle", "fp_rect", "fp_poly", "fp_text", "fp_curve"):
            if val(g, "layer") != "Edge.Cuts":
                self.graphic(g, at, i, ref)
        if not lib:
            for z in all_(f, "zone"):
                self.keepout(z)
        self.body(f, at, top, i)

    def pad(self, p, at, comp, ref):
        b, number, form, kind = self.b, str(p[1]), p[3], p[2]
        px, py, *pa = nums(p, "at")
        angle = pa[0] if pa else 0
        w, h = nums(p, "size")
        drill = one(p, "drill")
        x, y = place(at, (px, py))
        off = one(drill or [], "offset")
        ox, oy = (float(off[1]), float(off[2])) if off else (0, 0)
        layers = self.layers(p)
        cu = [n for n in layers if n in self.cu]
        masks, pastes = [n for n in layers if n.endswith(".Mask")], [n for n in layers if n.endswith(".Paste")]
        net = self.net(p)
        margin = num(p, "solder_mask_margin", num(one(self.t, "setup") or [], "pad_to_mask_clearance"))
        ratio, pm = num(p, "solder_paste_margin_ratio"), num(p, "solder_paste_margin")
        shape = pad_shape(p, form, w, h)
        put = lambda s: affinity.translate(affinity.rotate(affinity.translate(s, ox, oy), -angle, origin=(0, 0)), x, y)                          # noqa: E731
        if not cu and kind != "np_thru_hole":             # an opening in the paste or the mask without copper
            for n in layers:
                if n.endswith((".Mask", ".Paste")):
                    grow = margin if n.endswith(".Mask") else pm + ratio * min(w, h)
                    for q in polygons(put(shape.buffer(grow, join_style="mitre") if grow else shape)):
                        self.area(q, self.lay(n), comp=comp)
            return
        side = "F" if "F.Cu" in cu or not cu else "B"
        hole = {}
        if drill and kind != "smd":
            d = [float(v) for v in drill[1:] if not isinstance(v, list) and v != "oval"]
            if "oval" in drill and len(d) > 1 and d[0] != d[1]:
                hole = dict(hole_size_mils=min(d) * MIL, hole_shape="slot", slot_length_mils=max(d) * MIL, slot_rotation_degrees=0 if d[0] > d[1] else 90)
            else:
                hole = dict(hole_size_mils=d[0] * MIL)
        through = kind in ("thru_hole", "np_thru_hole")
        common = dict(designator=number, net=net, component_index=comp, rotation_degrees=angle % 360)
        common["solder_mask_expansion_mode"], common["solder_mask_expansion_mils"] = "manual", margin * MIL if masks else TENT
        if not through:
            common["paste_mask_expansion_mode"], common["paste_mask_expansion_mils"] = "manual", (pm + ratio * min(w, h)) * MIL if pastes else TENT
        self.count["pads"] += 1
        X = self.X(x, y)
        if kind == "np_thru_hole" and min(w, h) <= max(hole["hole_size_mils"] / MIL, 0) + 1e-6:
            common["solder_mask_expansion_mils"] = margin * MIL
        layer = M.MULTI_LAYER if through else self.cu[f"{side}.Cu"]
        plain = {"circle": PadShape.CIRCLE, "oval": PadShape.CIRCLE, "rect": PadShape.RECTANGLE, "roundrect": PadShape.ROUNDED_RECTANGLE}.get(form)
        if form == "roundrect" and one(p, "chamfer_ratio") and num(p, "chamfer_ratio"):
            plain = None
        if off:
            if through:
                self.left[f"pad {ref}.{number}: the hole is not in the middle of the pad, it was put there"] += 1
            else:
                plain = None
        if plain is None and through:
            self.left[f"pad {ref}.{number}: a through-hole pad with a shape of its own became a rectangle"] += 1
            plain = PadShape.RECTANGLE
        if plain is not None:
            rr = {"corner_radius_percent": min(100.0, round(num(p, "roundrect_rratio", 0.25) * 200, 3))} if form == "roundrect" else {}
            if through and rr:
                rr["corner_radius_percent"] = round(rr["corner_radius_percent"])
            for n in pastes if through and kind != "np_thru_hole" else ():          # Altium puts no paste on a pad with a hole, KiCad does when told to
                for q in polygons(put(shape)):
                    self.area(q, self.lay(n), comp=comp)
            b.add_pad(position_mils=X, width_mils=w * MIL, height_mils=h * MIL, layer=layer, shape=plain, plated=(kind != "np_thru_hole") if through else None, **hole, **common, **rr)
            return
        q = max(polygons(shape), key=lambda s: s.area)
        if len(polygons(shape)) > 1:
            self.left[f"pad {ref}.{number}: made of pieces that don't touch, only the largest was taken over"] += 1
        q = put(q)
        r = Point(x, y).distance(q.exterior) if q.contains(Point(x, y)) else 0.05
        common.pop("rotation_degrees")
        b.add_custom_pad(position_mils=X, outline_points_mils=[self.X(*c) for c in list(q.exterior.coords)[:-1]], outline_points_are_local=False, layer=layer,
                         anchor_diameter_mils=max(r * 2 * 0.95 * MIL, 1), hole_points_mils=[[self.X(*c) for c in list(i.coords)[:-1]] for i in q.interiors] or None, **common)

    def via(self, v):
        tent = one(v, "tenting") or one(one(self.t, "setup") or [], "tenting") or ["tenting", "front", "back"]
        sides = dict(front=True if "front" in tent else False, back=True if "back" in tent else False)
        for s in sides:
            c = one(tent, s)
            if c:
                sides[s] = c[1] != "no"
        ends = [self.cu[n] for n in self.layers(v)]
        self.b.add_via(position_mils=self.X(*nums(v, "at")[:2]), diameter_mils=num(v, "size") * MIL, hole_size_mils=num(v, "drill") * MIL, layer_start=ends[0], layer_end=ends[-1],
                       net=self.net(v), is_tent_top=sides["front"], is_tent_bottom=sides["back"], tents_by_rule=False)
        self.count["vias"] += 1

    # ---- drawing
    def arc(self, three, width, layer, comp=None, net=None):
        c = circle3(*three)
        if c and c[2] < 400000:
            self.b.add_arc(center_mils=(c[0], c[1]), radius_mils=c[2], start_angle=c[3], end_angle=c[4], width_mils=width * MIL, layer=layer, component_index=comp, net=net)
        else:
            self.b.add_track(three[0], three[2], width_mils=width * MIL, layer=layer, component_index=comp, net=net)

    def area(self, q, layer, comp=None, net=None, **more):
        ring = lambda r: [self.X(*c) for c in list(r.coords)[:-1]]                                                                            # noqa: E731
        self.b.add_region(outline_points_mils=ring(q.exterior), hole_points_mils=[ring(i) for i in q.interiors] or None, layer=layer, component_index=comp, net=net, **more)

    def graphic(self, g, at, comp, ref):
        b, kind, layer = self.b, g[0][3:], self.lay(str(val(g, "layer")))
        if layer is None:
            self.left[f"drawing on the layer {val(g, 'layer')} left out"] += 1
            return
        if kind == "text":
            if flag(g, "hide"):
                return
            words = str(g[2] if g[1] in ("user", "reference", "value") else g[1])
            if words == "${REFERENCE}":
                words = ".Designator"
            elif words == "${VALUE}":
                words = ".Comment"
            self.text(g, words, at, layer, comp, own=comp is not None)
            return
        go = lambda p: place(at, p)                                                                                                            # noqa: E731
        width = num(one(g, "stroke") or [], "width", num(g, "width"))
        full = val(g, "fill", "no") not in ("no", "none")
        net = self.net(g) if layer in self.cu.values() else None
        line = lambda q, r: b.add_track(self.X(*q), self.X(*r), width_mils=max(width, 0.01) * MIL, layer=layer, component_index=comp, net=net)   # noqa: E731
        if kind == "line":
            line(go(nums(g, "start")[:2]), go(nums(g, "end")[:2]))
        elif kind == "arc":
            self.arc([self.X(*go(nums(g, k)[:2])) for k in ("start", "mid", "end")], max(width, 0.01), layer, comp, net)
        elif kind == "circle":
            c, e = nums(g, "center")[:2], nums(g, "end")[:2]
            r = math.hypot(e[0] - c[0], e[1] - c[1])
            if full:
                self.area(Point(*go(c)).buffer(r + width / 2, 24), layer, comp, net)
            else:
                b.add_arc(center_mils=self.X(*go(c)), radius_mils=r * MIL, start_angle=0, end_angle=360, width_mils=max(width, 0.01) * MIL, layer=layer, component_index=comp, net=net)
        elif kind in ("rect", "poly"):
            if kind == "rect":
                (x1, y1), (x2, y2) = nums(g, "start")[:2], nums(g, "end")[:2]
                q = [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
            else:
                q = pts(g)
            q = [go(p) for p in q]
            if full:
                for s in polygons(make_valid(Polygon(q)).buffer(width / 2) if width else make_valid(Polygon(q))):
                    self.area(s, layer, comp, net)
            else:
                for i in range(len(q)):
                    line(q[i], q[(i + 1) % len(q)])
        else:
            self.left[f"{kind} on {val(g, 'layer')} left out"] += 1

    def text(self, g, words, at, layer, comp, own=False, **more):
        x, y, *a = nums(g, "at")
        x, y = place(at, (x, y))
        angle = a[0] if a else 0
        e = one(g, "effects") or []
        f = one(e, "font") or []
        high, wide = nums(f, "size") or (1, 1)
        just = one(e, "justify") or []
        mirror = "mirror" in just
        if not flag(g, "unlocked") and own:
            angle = (angle + 90) % 180 - 90 if (angle % 180) != 90 else 90                 # KiCad keeps the text of a part readable
        words = clean(words)
        shown = {".Designator": "U100", ".Comment": "100nF"}.get(words, words)
        long = len(shown) * high * 0.85 - high * 0.2
        dx = 0 if "left" in just else -long if "right" in just else -long / 2
        dy = 0 if "bottom" in just else -high if "top" in just else -high / 2                # of the lower left corner, y up
        if mirror:
            dx = -dx
        r = math.radians(angle)
        cx, cy = self.X(x, y)
        self.b.add_text(text=words or " ", position_mils=(round(cx + (dx * math.cos(r) - dy * math.sin(r)) * MIL, 3), round(cy + (dx * math.sin(r) + dy * math.cos(r)) * MIL, 3)),
                        height_mils=high * MIL, stroke_width_mils=num(f, "thickness", high * 0.15) * MIL, layer=layer, rotation_degrees=angle % 360, is_mirrored=mirror, component_index=comp, **more)

    def body(self, f, at, top, comp):
        for m in all_(f, "model"):
            if flag(m, "hide"):
                continue
            got = self.models.get(str(m[1]))
            if not got:
                self.left["3D model not found: " + str(m[1]).split("/")[-1]] += 1
                continue
            xyz = lambda k, d: [float(v) for v in one(one(m, k) or [k, ["xyz", d, d, d]], "xyz")[1:]]                                            # noqa: E731
            off, rot, scale = xyz("offset", 0), xyz("rotate", 0), xyz("scale", 1)
            if scale != [1, 1, 1]:
                self.left["3D model with a scale other than 1 taken at full size: " + got["name"]] += 1
            self.step(f, got, off, rot, at, top, comp)

    def step(self, f, got, off, rot, at, top, comp):
        """Places a STEP model. The board and the library keep one copy of each file, however many parts use it."""
        b = self.b
        known = self.__dict__.setdefault("put", {}).setdefault(id(b), {})
        if got["name"] not in known:
            known[got["name"]] = b.add_embedded_model(name=got["name"], model_data=got["data"], model_id=uuid.uuid5(uuid.NAMESPACE_URL, got["name"]))
        side = 1 if top else -1
        x, y = place(at, (off[0], -off[1] * side))                    # the offset of a model has y up, seen from the part's own side
        xs, ys = zip(*[place(at, p) for p in self.extent(f)])
        q = [self.X(a, c) for a, c in ((min(xs), min(ys)), (max(xs), min(ys)), (max(xs), max(ys)), (min(xs), max(ys)))]
        body = build_authored_component_body(
            outline_points_mils=q, layer=M.MECHANICAL_1 if top else M.MECHANICAL_9, overall_height_mils=max(got["top"] + off[2], 0.05) * MIL, standoff_height_mils=0, cavity_height_mils=0,
            body_projection=PcbBodyProjection.TOP if top else PcbBodyProjection.BOTTOM, model=known[got["name"]], model_2d_mils=self.X(x, y), model_2d_rotation_degrees=0,
            model_3d_rotx_degrees=-rot[0] % 360, model_3d_roty_degrees=-rot[1] % 360, model_3d_rotz_degrees=(-rot[2] + at[2] * side) % 360, model_3d_dz_mils=off[2] * MIL,
            model_checksum=None, identifier=got["name"].rsplit(".", 1)[0], name="", body_color_3d=0x808080, body_opacity_3d=1.0, model_type=1, model_source=None, model_free_model_type=None)
        b.add_component_body(body, component_index=comp)
        self.count["3D models"] += 1

    def extent(self, f):
        """The corners of a part: its drawing on the Fab layer, or its pads."""
        p = [q for g in all_(f, "fp_line", "fp_rect", "fp_poly") if str(val(g, "layer")).endswith(".Fab") for q in (pts(g) if g[0] == "fp_poly" else [nums(g, "start")[:2], nums(g, "end")[:2]])]
        if not p:
            p = [(nums(d, "at")[0] + sx * nums(d, "size")[0] / 2, nums(d, "at")[1] + sy * nums(d, "size")[1] / 2) for d in all_(f, "pad") for sx in (-1, 1) for sy in (-1, 1)] or [(-.5, -.5), (.5, .5)]
        xs, ys = zip(*p)
        return [(min(xs), min(ys)), (max(xs), min(ys)), (max(xs), max(ys)), (min(xs), max(ys))]

    # ---- copper areas
    def zones(self):
        b = self.b
        zones = all_(self.t, "zone")
        order = sorted((z for z in zones if not one(z, "keepout")), key=lambda z: -num(z, "priority"))
        self.zone_rules = {}
        nr = 0
        for z in order:
            layers = self.layers(z) or self.layers(z, "layer")
            net = self.net(z)
            tear = one(one(z, "attr") or [], "teardrop")
            fills = {}
            for p in all_(z, "filled_polygon"):
                fills.setdefault(str(val(p, "layer")), []).append(p)
            for n in layers:
                if n not in self.cu:
                    self.left[f"filled area on {n} left out"] += 1
                    continue
                shapes = [s for p in fills.get(n, []) for s in polygons(make_valid(Polygon(pts(p))))]
                shapes = [s for s in shapes if s.area > 1e-5]
                if tear:                                                          # a teardrop is a small solid area in Altium, no polygon to pour
                    for s in shapes:
                        self.area(s, self.cu[n], net=net)
                    self.count["teardrops"] += 1
                    continue
                nr += 1
                title = re.sub(r"[^\w.-]", "_", str(val(z, "name") or f"{net or 'NONET'}_{n.split('.')[0]}_{nr}"))
                outline = [PcbPolygonVertex(*self.X(*q)) for q in pts(one(z, "polygon"))]
                fill = one(z, "fill") or []
                islands = int(num(fill, "island_removal_mode"))
                b.add_polygon(outline_vertices=outline, layer=self.cu[n], net=net, name=title, track_width_mils=num(z, "min_thickness", 0.25) * MIL, remove_dead=islands != 1,
                              pour_over_style=1, pour_index=nr)
                for s in shapes:
                    self.area(s, self.cu[n], net=net, polygon_index=len(b.polygons) - 1)
                self.count["poured areas"] += 1
                c = one(z, "connect_pads") or ["connect_pads"]
                how = "solid" if "yes" in c else "none" if "no" in c else "holes" if "thru_hole_only" in c else "relief"
                self.zone_rules[title] = (how, num(fill, "thermal_gap", 0.5), num(fill, "thermal_bridge_width", 0.5), num(c, "clearance", 0))
                if not shapes:
                    self.left[f"the area {title} had no copper in KiCad either"] += 1
        for z in zones:
            if one(z, "keepout"):
                self.keepout(z)

    def keepout(self, z):
        k = one(z, "keepout")
        if not k:
            return
        no = {w: val(k, w) == "not_allowed" for w in ("tracks", "vias", "pads", "copperpour", "footprints")}
        mask = (1 if no["vias"] else 0) | (2 if no["tracks"] else 0) | (4 if no["copperpour"] else 0) | (24 if no["pads"] else 0)
        if not mask:
            return
        q = make_valid(Polygon(pts(one(z, "polygon"))))
        layers = [n for n in (self.layers(z) or self.layers(z, "layer")) if n in self.cu]
        for s in polygons(q):
            for n in ([None] if len(layers) == len(self.copper) else layers):
                self.area(s, M.KEEPOUT if n is None else self.cu[n], is_keepout=True, keepout_restrictions=mask)
        self.count["keep-out areas"] += 1

    # ---- rules
    def rules(self):
        """KiCad's limits and net classes as Altium rules, so that Altium's own check means the same."""
        b, ds = self.b, ((self.pro.get("board") or {}).get("design_settings") or {})
        lim = ds.get("rules") or {}
        classes = ((self.pro.get("net_settings") or {}).get("classes") or []) or [{"name": "Default"}]
        base = next((c for c in classes if c.get("name") == "Default"), classes[0])
        gap = base.get("clearance", 0.2) or 0.2
        widths = [num(s, "width") for s in all_(self.t, "segment")] or [base.get("track_width", 0.2)]
        vias = [(num(v, "size"), num(v, "drill")) for v in all_(self.t, "via")] or [(base.get("via_diameter", 0.6), base.get("via_drill", 0.3))]
        recs = list(b.rules_data.records)
        own = lambda kind: [r for r in recs if type(r).__name__ == f"Altium{kind}Rule"]                                                         # noqa: E731
        low = min([lim.get("min_track_width") or 9] + widths)
        for r in own("Width"):
            r.minimum_width, r.preferred_width, r.maximum_width = mm(low), mm(base.get("track_width", 0.2)), mm(max(widths + [base.get("track_width", 0.2)]) * 1.0)
            for m in r.layer_metrics.values():
                m.minimum, m.preferred, m.maximum = r.minimum_width, r.preferred_width, r.maximum_width
        for r in own("Clearance"):
            r.gap = r.generic_clearance = mm(gap)
            for q in r.object_clearance_pairs:
                q.clearance = mm(gap)
        for r in own("RoutingVias"):
            r.minimum_width, r.preferred_width, r.maximum_width = (mm(v) for v in (min(v[0] for v in vias), base.get("via_diameter", vias[0][0]), max(v[0] for v in vias)))
            r.minimum_hole_width, r.preferred_hole_width, r.maximum_hole_width = (mm(v) for v in (min(v[1] for v in vias), base.get("via_drill", vias[0][1]), max(v[1] for v in vias)))
        for r in own("HoleSize"):
            r.minimum, r.maximum = mm(min([lim.get("min_through_hole_diameter") or 9] + [v[1] for v in vias])), mm(6.5)
        for r in own("HoleToHoleClearance"):
            r.gap = mm(lim.get("min_hole_to_hole", 0.25))
        for r in own("SolderMaskExpansion"):
            r.top_expansion = r.bottom_expansion = mm(num(one(self.t, "setup") or [], "pad_to_mask_clearance"))
        for r in own("PasteMaskExpansion"):
            r.expansion = mm(0)
        new = []

        def extra(src, name, scope, **fields):
            r = copy.deepcopy(src)
            r.name, r.comment, r.scope1_expression, r.raw_record, r.raw_record_payload, r._raw_record_signature = name, "", scope, {}, b"", ()
            r.scope1 = type(r.scope1).from_expression(scope)
            r.unique_id = uid(name)
            for k, v in fields.items():
                setattr(r, k, v)
            new.append(r)
            return r
        members = self.class_members(classes)
        for c in classes:
            n = c.get("name")
            if c is base or not members.get(n):
                continue
            base_class = next(k for k in b.classes_data.records if k.name == "All Nets")
            k = copy.deepcopy(base_class)
            k.name, k.members, k.member_count, k.super_class, k.unique_id, k._source_payload = n, members[n], len(members[n]), False, uid("class" + n), None
            k._raw_record["SUPERCLASS"] = "FALSE"
            b.classes_data = type(b.classes_data)(records=(k,) + tuple(b.classes_data.records))
            r = extra(own("Clearance")[0], f"Clearance_{n}", f"InNetClass('{n}')")
            r.gap = r.generic_clearance = mm(c.get("clearance", gap) or gap)
            for q in r.object_clearance_pairs:
                q.clearance = r.gap
        by = {}
        for title, how in self.zone_rules.items():
            by.setdefault(how[:3], []).append(title)
        main = max(by, key=lambda k: len(by[k])) if by else None

        def connect(r, how):
            style, g, w = how
            r.connect_settings = {p: AltiumConnectStyleSettings(connect_style={"solid": "Direct", "none": "NoConnect", "relief": "Relief", "holes": "Relief" if p == "THPAD" else "Direct"}[style],
                                                               air_gap_width=mm(g), relief_angle="90 Angle", relief_conductor_width=mm(w), relief_entries="4") for p in (r.connect_settings or {"DEFAULT": 0})}
            if "VIA" in r.connect_settings:
                r.connect_settings["VIA"].connect_style = "Direct"
        for r in own("PolygonConnect"):
            if main:
                connect(r, main)
        for k, names in by.items():
            if k != main:
                r = extra(own("PolygonConnect")[0], f"PolygonConnect_{k[0]}_{len(new)}", " Or ".join(f"InNamedPolygon('{t}')" for t in names))
                connect(r, k)
        pour = {}
        for title, how in self.zone_rules.items():
            if how[3] and abs(how[3] - gap) > 1e-6:
                pour.setdefault(how[3], []).append(title)
        for g, names in pour.items():
            r = extra(own("Clearance")[0], f"Clearance_pour_{g:g}mm", " Or ".join(f"InNamedPolygon('{t}')" for t in names))
            r.gap = r.generic_clearance = mm(g)
            for q in r.object_clearance_pairs:
                q.clearance = r.gap
        special = []
        for name, net, layer, mm_ in self.spacing_rules():              # KiCad leaves pad to pad out of these, so they take two rules
            here = "" if not layer else " And (OnLayer('Top Layer') Or OnLayer('Bottom Layer'))" if layer == "outer" else " And OnMid"
            for k, (one_, two) in enumerate((("Not IsPad", "All"), ("IsPad", "Not IsPad"))):
                r = extra(own("Clearance")[0], f"{re.sub(r'[^A-Za-z0-9_]+', '_', name).strip('_')}_{k + 1}", f"InNet('{net}') And {one_}{here}")
                r.scope2_expression, r.scope2 = two, type(r.scope2).from_expression(two)
                r.gap = r.generic_clearance = mm(mm_)
                for q in r.object_clearance_pairs:
                    q.clearance = r.gap
                special.append((mm_, new.pop()))
        new = [r for _, r in sorted(special, key=lambda s: -s[0])] + new
        recs += new
        rank = Counter()
        for r in new + [r for r in recs if r not in new]:                            # the special rules come before the general one of their kind
            rank[r.rule_kind] += 1
            r.priority = rank[r.rule_kind]
        for i, r in enumerate(recs):
            r.index = i
        b.rules_data = type(b.rules_data)(records=tuple(recs))
        b._rules_dirty = True
        for p, n in self.pairs():
            b.add_differential_pair(name=re.sub(r"[_+-]*[PN+-]$", "", p) or p, positive_net_name=p, negative_net_name=n)
            self.count["differential pairs"] += 1

    def spacing_rules(self):
        """The spacing rules by voltage in the .kicad_dru: [(name, net, layer, mm)]. Any other rule in the file is reported."""
        f, out = self.folder / f"{self.name}.kicad_dru", []
        if not f.exists():
            return out
        for r in all_(load("(rules " + re.sub(r"(?m)^\s*#.*$", "", f.read_text(encoding="utf-8")) + ")"), "rule"):
            cond, c, layer = str(val(r, "condition", "")), all_(r, "constraint"), str(val(r, "layer", ""))
            m = re.fullmatch(r"A\.NetName == '([^']+)' && !\(A\.Type == 'Pad' && B\.Type == 'Pad'\)", cond)
            gap = re.fullmatch(r"([\d.]+)mm", str(val(c[0], "min", ""))) if len(c) == 1 and c[0][1] == "clearance" else None
            if m and gap and m[1] in self.nets.values() and layer in ("", "outer", "inner"):
                out.append((str(r[1]), m[1], layer, float(gap[1])))
            else:
                self.left[f"KiCad's own rule \"{r[1]}\" has no Altium rule, add it by hand if you need it"] += 1
        self.count["spacing rules by voltage"] += len(out)
        return out

    def class_members(self, classes):
        ns, out = self.pro.get("net_settings") or {}, {}
        for net, cls in (ns.get("netclass_assignments") or {}).items():
            for c in cls if isinstance(cls, list) else [cls]:
                out.setdefault(c, []).append(net)
        for q in ns.get("netclass_patterns") or []:
            rx = re.compile(re.escape(q["pattern"]).replace(r"\*", ".*").replace(r"\?", "."))
            out.setdefault(q["netclass"], []).extend(n for n in self.nets.values() if n and rx.fullmatch(n))
        return {c: sorted(set(v) & set(self.nets.values())) for c, v in out.items()}

    def pairs(self):
        have = set(self.nets.values())
        imp = ((self.spec().get("board") or {}).get("layout") or {}).get("impedance") or {}
        out = [(c["p"], c["n"]) for c in imp.get("pairs") or [] if c.get("p") in have and c.get("n") in have]
        for n in sorted(have):
            for a, z in (("+", "-"), ("_P", "_N"), ("_DP", "_DM"), ("DP", "DM"), ("CAN_H", "CAN_L")):
                if n.endswith(a) and n[:-len(a)] + z in have and not any(n in q for q in out):
                    out.append((n, n[:-len(a)] + z))
        return out


def all_rows(data, full):
    """A new layer stack drops the rows of the layers it doesn't use. Altium and KiCad expect all 82."""
    rx = re.compile(r"LAYER(\d+)([A-Z]+)")
    row = lambda e: int(rx.fullmatch(e.key)[1]) if e.key and rx.fullmatch(e.key) else None                                                     # noqa: E731
    have = {row(e) for s in data.segments for e in s.entries}
    add = [e for s in full.segments for e in s.entries if row(e) and row(e) not in have]
    for i, s in enumerate(data.segments):
        last = [k for k, e in enumerate(s.entries) if row(e)]
        if last:
            new = replace(s, entries=s.entries[:last[-1] + 1] + tuple(add) + s.entries[last[-1] + 1:])
            return replace(data, segments=data.segments[:i] + (new,) + data.segments[i + 1:])
    return data


def uid(text):
    import hashlib
    return "".join(chr(65 + c % 26) for c in hashlib.sha1(text.encode()).digest()[:8])


def place(at, p):
    """A point of a part on the board. KiCad turns counter-clockwise as seen, with y down."""
    r = math.radians(at[2])
    return at[0] + p[0] * math.cos(r) + p[1] * math.sin(r), at[1] - p[0] * math.sin(r) + p[1] * math.cos(r)


def arc_points(a, m, b, step=5):
    c = circle3((a[0], -a[1]), (m[0], -m[1]), (b[0], -b[1]))
    if not c:
        return [a, b]
    x, y, r, s, e = c
    n = max(2, math.ceil(((e - s) % 360) / step))
    q = [(x + r * math.cos(math.radians(s + (e - s) % 360 * i / n)), -(y + r * math.sin(math.radians(s + (e - s) % 360 * i / n)))) for i in range(n + 1)]
    return q if math.hypot(q[0][0] - a[0], q[0][1] - a[1]) < 0.01 else q[::-1]


def polygons(s):
    if isinstance(s, Polygon):
        return [s] if not s.is_empty else []
    return [q for g in getattr(s, "geoms", []) for q in polygons(g)]


def pad_shape(p, form, w, h):
    """The copper of a pad around its own centre, y down as in KiCad's file, before it is turned."""
    if form == "custom":
        form = val(one(p, "options") or [], "anchor", "rect")
        base = [pad_shape(p, form, w, h)]
        for g in one(p, "primitives")[1:]:
            wd = num(g, "width", num(one(g, "stroke") or [], "width"))
            full = val(g, "fill", "no") not in ("no", "none")
            if g[0] == "gr_poly":
                s = make_valid(Polygon(pts(g)))
                base.append(s.buffer(wd / 2) if wd else s)
            elif g[0] == "gr_line":
                base.append(LineString([nums(g, "start"), nums(g, "end")]).buffer(wd / 2))
            elif g[0] == "gr_arc":
                base.append(LineString(arc_points(nums(g, "start"), nums(g, "mid"), nums(g, "end"))).buffer(wd / 2))
            elif g[0] == "gr_circle":
                c, e = nums(g, "center"), nums(g, "end")
                r = math.hypot(c[0] - e[0], c[1] - e[1])
                base.append(Point(c).buffer(r + wd / 2) if full else Point(c).buffer(r + wd / 2).difference(Point(c).buffer(r - wd / 2)))
            elif g[0] == "gr_rect":
                s = box(*sorted((nums(g, "start")[0], nums(g, "end")[0]))[:1], min(nums(g, "start")[1], nums(g, "end")[1]), max(nums(g, "start")[0], nums(g, "end")[0]), max(nums(g, "start")[1], nums(g, "end")[1]))
                base.append(s.buffer(wd / 2) if full else s.exterior.buffer(wd / 2))
        return unary_union([s.buffer(1e-5) for s in base]).simplify(1e-5)
    if form in ("circle", "oval"):
        r = min(w, h) / 2
        return LineString([(-(w / 2 - r), -(h / 2 - r)), (w / 2 - r, h / 2 - r)]).buffer(r) if w != h else Point(0, 0).buffer(r)
    if form == "trapezoid":
        dy, dx = nums(p, "rect_delta") or (0, 0)
        return Polygon([(-w / 2 - dy / 2, h / 2 + dx / 2), (-w / 2 + dy / 2, -h / 2 - dx / 2), (w / 2 - dy / 2, -h / 2 + dx / 2), (w / 2 + dy / 2, h / 2 - dx / 2)])
    s = box(-w / 2, -h / 2, w / 2, h / 2)
    if form == "roundrect":
        r = min(w, h) * num(p, "roundrect_rratio", 0.25)
        t = s.buffer(-r).buffer(r) if r < min(w, h) / 2 - 1e-6 else s.buffer(-r * 0.999).buffer(r * 0.999)
        cut = min(w, h) * num(p, "chamfer_ratio")
        which = (one(p, "chamfer") or [])[1:]
        for n, sx, sy in (("top_left", -1, -1), ("top_right", 1, -1), ("bottom_left", -1, 1), ("bottom_right", 1, 1)):
            if n in which and cut:
                x, y = sx * w / 2, sy * h / 2
                t = t.union(box(*sorted((x, x - sx * r))[:1], min(y, y - sy * r), max(x, x - sx * r), max(y, y - sy * r))).difference(Polygon([(x, y), (x - sx * cut, y), (x, y - sy * cut)]))
        s = t
    return s


def convert(folder, name, out, sch, log=print):
    brd = Board(folder, name, sch, log)
    log("fetching the 3D models")
    b = brd.build(models.get(sorted({str(m[1]) for f in all_(brd.t, "footprint") for m in all_(f, "model") if not flag(m, "hide")}), folder, brd.t))
    b.save(Path(out) / f"{name}.PcbDoc")
    log("board: " + ", ".join(f"{v} {k}" for k, v in brd.count.items()))
    lib = Path(out) / "_lib.PcbDoc"
    brd.library().save(lib)
    am.AltiumPcbDoc.from_file(lib).extract_pcblib(Path(out) / f"{name}.PcbLib")
    lib.unlink()
    return brd
