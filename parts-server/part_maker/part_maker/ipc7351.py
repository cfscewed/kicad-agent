"""IPC-7351B land patterns for flat no-lead packages (QFN, DFN/SON), written as KiCad 9 footprints.

Inputs are package dimensions as (min, nom, max) in mm:
  D, E   body (D along y = the left/right rows' length, E along x)      e   pitch
  b      terminal width       L   terminal length       D2, E2   exposed pad (None = no EP)
  n_lr / n_tb  terminals on each left/right side and each top/bottom side (DFN: n_tb = 0)

Lands (IPC-7351B, root-sum-square tolerances):
  Zmax = Lmin + 2*JT + sqrt(CL^2 + F^2 + P^2)          outer span (toe)
  Gmin = Smax_rms - 2*JH - sqrt(CS_rms^2 + F^2 + P^2)  inner span (heel), S = L_span - 2*terminal length
  Xmax = Wmin + 2*JS + sqrt(CW^2 + F^2 + P^2)          land width (side)
Goals for flat no-lead (IPC-7351B table 3-15): A toe 0.4 / B 0.3 / C 0.2, heel 0, side -0.04;
courtyard excess A 0.5 / B 0.25 / C 0.1. F (fabrication) 0.1, P (placement) 0.05 - KiCad generator defaults.
Then: land heel kept >= 0.2 mm from the exposed pad, land-to-land gap >= 0.15 mm (shortened/narrowed, noted).
Exposed pad land = EP nominal; paste split into a 2x2 (EP > 3.5 mm: 3x3) grid at ~65% coverage.
"""
import math

GOALS = {"A": (0.4, 0.0, -0.04, 0.5), "B": (0.3, 0.0, -0.04, 0.25), "C": (0.2, 0.0, -0.04, 0.1)}
# IPC-7351B gull-wing (QFP, SOIC, TSSOP, SOT): toe, heel, side, courtyard; pitch <= 0.625 mm and > 0.625 mm
GULL_FINE = {"A": (0.55, 0.45, 0.01, 0.5), "B": (0.35, 0.35, -0.02, 0.25), "C": (0.15, 0.25, -0.04, 0.1)}
GULL = {"A": (0.55, 0.45, 0.05, 0.5), "B": (0.35, 0.35, 0.03, 0.25), "C": (0.15, 0.25, 0.01, 0.1)}


def goals_for(kind, pitch, density="B"):
    if kind == "gull":
        return (GULL_FINE if pitch <= 0.625 else GULL)[density]
    return GOALS[density]
F_FAB, P_PLACE = 0.1, 0.05
EP_CLEAR, PAD_GAP = 0.2, 0.15


def _up(v, g=0.01):
    return round(math.ceil(round(v / g, 6)) * g, 4)


def _down(v, g=0.01):
    return round(math.floor(round(v / g, 6)) * g, 4)


def lands(span, term_len, term_w, density="B", goals=None):
    """span = terminal outer span (min, nom, max) (= body for QFN); term_len, term_w = (min, nom, max).
    Returns dict(Z, G, X, pad_len, pad_center) in mm."""
    jt, jh, js, _cy = goals or GOALS[density]
    lmin, _ln, lmax = span
    tmin, _tn, tmax = term_len
    wmin, _wn, wmax = term_w
    ltol, ttol, wtol = lmax - lmin, tmax - tmin, wmax - wmin
    smin, smax = lmin - 2 * tmax, lmax - 2 * tmin
    stol = smax - smin
    stol_rms = math.sqrt(ltol ** 2 + 2 * ttol ** 2)
    smax_rms = smax - (stol - stol_rms) / 2
    z = _up(lmin + 2 * jt + math.sqrt(ltol ** 2 + F_FAB ** 2 + P_PLACE ** 2))
    g = _down(smax_rms - 2 * jh - math.sqrt(stol_rms ** 2 + F_FAB ** 2 + P_PLACE ** 2))
    x = _up(wmin + 2 * js + math.sqrt(wtol ** 2 + F_FAB ** 2 + P_PLACE ** 2))
    return {"Z": z, "G": g, "X": x}


def footprint(name, dims, density="B", descr="", model="", kind="nolead"):
    """Returns (kicad_mod text, info). dims keys: D, E, e, b, L, D2, E2 (tuples), n_lr, n_tb.
    kind 'gull': D/E are the lead spans (toe to toe) and D1/E1 the body (QFP); SO packages: E span, E1 body
    width, D body length."""
    notes = []
    e = dims["e"][1]
    goals = goals_for(kind, e, density)
    n_lr, n_tb = dims["n_lr"], dims.get("n_tb", 0)
    ep = (dims["E2"][1], dims["D2"][1]) if dims.get("D2") and dims.get("E2") else None
    # left/right rows: outer span across the body width E (x); top/bottom rows: across D (y)
    lr = lands(dims["E"], dims["L"], dims["b"], density, goals)
    tb = lands(dims["D"], dims["L"], dims["b"], density, goals) if n_tb else None

    def fix(ld, ep_half, axis):
        z, g, x = ld["Z"], ld["G"], ld["X"]
        if ep_half is not None and g / 2 < ep_half + EP_CLEAR:
            g2 = _up(2 * (ep_half + EP_CLEAR))
            notes.append(f"{axis} lands shortened at the heel: G {g:.2f} -> {g2:.2f} mm ({EP_CLEAR} mm to the EP)")
            g = g2
        if e - x < PAD_GAP:
            x2 = _down(e - PAD_GAP)
            notes.append(f"{axis} lands narrowed: X {x:.2f} -> {x2:.2f} mm ({PAD_GAP} mm between lands)")
            x = x2
        ln = _up((z - g) / 2)                       # land length on the 0.01 grid, outer edge kept at Z/2
        return {"Z": z, "G": round(z - 2 * ln, 4), "X": x, "len": ln, "c": round(z / 2 - ln / 2, 4)}

    lr = fix(lr, ep[0] / 2 if ep else None, "left/right")
    if tb:
        tb = fix(tb, ep[1] / 2 if ep else None, "top/bottom")
        # corner: the end of a top-row land must stay clear of the side of a left-row land
        dx = (lr["c"] - lr["len"] / 2) - ((n_tb - 1) * e / 2 + tb["X"] / 2)     # left-row heel vs last top land
        dy = (tb["c"] - tb["len"] / 2) - ((n_lr - 1) * e / 2 + lr["X"] / 2)     # top-row heel vs last left land
        corner_gap = math.hypot(dx, dy) if dx > 0 and dy > 0 else max(dx, dy)
        if corner_gap < PAD_GAP:
            notes.append(f"corner land gap {corner_gap:.2f} mm < {PAD_GAP} mm - check the corners")
    pads = []
    k = 1
    y0 = (n_lr - 1) * e / 2
    for i in range(n_lr):                                    # left side, top -> bottom
        pads.append((str(k), -lr["c"], -y0 + i * e, lr["len"], lr["X"])); k += 1
    if n_tb:
        x0 = (n_tb - 1) * e / 2
        for i in range(n_tb):                                # bottom side, left -> right
            pads.append((str(k), -x0 + i * e, tb["c"], tb["X"], tb["len"])); k += 1
    for i in range(n_lr):                                    # right side, bottom -> top
        pads.append((str(k), lr["c"], y0 - i * e, lr["len"], lr["X"])); k += 1
    if n_tb:
        for i in range(n_tb):                                # top side, right -> left
            pads.append((str(k), x0 - i * e, -tb["c"], tb["X"], tb["len"])); k += 1
    ep_num = str(k) if ep else None

    bw = dims.get("E1", dims["E"])[1]
    bh = dims.get("D1", dims["D"])[1] if n_tb else dims["D"][1]
    ext_x = max(bw / 2, lr["Z"] / 2)
    ext_y = max(bh / 2, (tb["Z"] / 2) if tb else 0, y0 + lr["X"] / 2)
    cy = goals[3]
    crt_x, crt_y = _up(ext_x + cy), _up(ext_y + cy)
    f = lambda v: f"{round(v, 4):g}"  # noqa: E731
    L = [f'(footprint "{name}"', "\t(version 20241229)", '\t(generator "part_maker_ipc7351")',
         '\t(generator_version "1.3")', '\t(layer "F.Cu")',
         f'\t(descr "{descr} IPC-7351B density {density} (part_maker, auto-generated, unverified)")',
         f'\t(tags "{"QFP SOIC TSSOP gull-wing" if kind == "gull" else "QFN DFN NoLead"} IPC7351 {name}")', "\t(attr smd)"]
    L += [f'\t(property "Reference" "REF**" (at 0 {f(-crt_y - 1)} 0) (layer "F.SilkS") (effects (font (size 1 1) (thickness 0.15))))',
          f'\t(property "Value" "{name}" (at 0 {f(crt_y + 1)} 0) (layer "F.Fab") (effects (font (size 1 1) (thickness 0.15))))',
          '\t(property "Footprint" "" (at 0 0 0) (layer "F.Fab") (hide yes) (effects (font (size 1.27 1.27))))',
          '\t(property "Datasheet" "" (at 0 0 0) (layer "F.Fab") (hide yes) (effects (font (size 1.27 1.27))))',
          '\t(property "Description" "" (at 0 0 0) (layer "F.Fab") (hide yes) (effects (font (size 1.27 1.27))))',
          f'\t(fp_text user "${{REFERENCE}}" (at 0 0 0) (layer "F.Fab") (effects (font (size {f(min(1, bw / 4))} {f(min(1, bw / 4))}) (thickness 0.15))))']

    def line(x1, y1, x2, y2, layer, w):
        L.append(f'\t(fp_line (start {f(x1)} {f(y1)}) (end {f(x2)} {f(y2)}) (stroke (width {w}) (type solid)) (layer "{layer}"))')

    # fab body with pin-1 chamfer
    c = min(1.0, bw / 4)
    hx, hy = bw / 2, bh / 2
    for a in ((-hx + c, -hy, hx, -hy), (hx, -hy, hx, hy), (hx, hy, -hx, hy), (-hx, hy, -hx, -hy + c), (-hx, -hy + c, -hx + c, -hy)):
        line(*a, "F.Fab", 0.1)
    # silk: L-shaped corner marks just outside the body, kept 0.2 mm clear of the lands; pin-1 triangle top-left
    s = 0.11 + 0.06
    sx, sy = hx + s, hy + s
    land_x = ((n_tb - 1) * e / 2 + tb["X"] / 2) if n_tb else 0.0       # top/bottom lands reach this far in x
    land_y = y0 + lr["X"] / 2                                         # left/right lands reach this far in y
    lx = land_x + 0.2 + 0.06 if n_tb else 0.0
    ly = land_y + 0.2 + 0.06
    for sgx in (-1, 1):
        for sgy in (-1, 1):
            if lx < sx - 0.1:
                line(sgx * lx, sgy * sy, sgx * sx, sgy * sy, "F.SilkS", 0.12)
            if ly < sy - 0.1:
                line(sgx * sx, sgy * ly, sgx * sx, sgy * sy, "F.SilkS", 0.12)
    L.append(f'\t(fp_poly (pts (xy {f(-sx - 0.1)} {f(-sy)}) (xy {f(-sx - 0.4)} {f(-sy - 0.3)}) (xy {f(-sx + 0.2)} {f(-sy - 0.3)})) '
             '(stroke (width 0.12) (type solid)) (fill yes) (layer "F.SilkS"))')
    for a in ((-crt_x, -crt_y, crt_x, -crt_y), (crt_x, -crt_y, crt_x, crt_y), (crt_x, crt_y, -crt_x, crt_y), (-crt_x, crt_y, -crt_x, -crt_y)):
        line(*a, "F.CrtYd", 0.05)
    for num, x, y, w, h in pads:
        L.append(f'\t(pad "{num}" smd roundrect (at {f(x)} {f(y)}) (size {f(w)} {f(h)}) (layers "F.Cu" "F.Mask" "F.Paste") '
                 '(roundrect_rratio 0.25))')
    if ep:
        L.append(f'\t(pad "{ep_num}" smd rect (at 0 0) (size {f(ep[0])} {f(ep[1])}) (layers "F.Cu" "F.Mask"))')
        n = 3 if max(ep) > 3.5 else 2
        side = math.sqrt(0.65) / n
        pw, ph = _down(ep[0] * side), _down(ep[1] * side)
        for i in range(n):
            for j in range(n):
                px = -ep[0] / 2 + ep[0] * (i + 0.5) / n
                py = -ep[1] / 2 + ep[1] * (j + 0.5) / n
                L.append(f'\t(pad "" smd roundrect (at {f(px)} {f(py)}) (size {f(pw)} {f(ph)}) (layers "F.Paste") '
                         '(roundrect_rratio 0.25))')
    if model:
        L.append(f'\t(model "{model}" (offset (xyz 0 0 0)) (scale (xyz 1 1 1)) (rotate (xyz 0 0 0)))')
    L.append(")")
    info = {"lands_lr": lr, "lands_tb": tb, "ep": ep, "ep_number": ep_num, "courtyard": (crt_x * 2, crt_y * 2),
            "notes": notes, "pads": [{"number": p[0], "x": round(p[1], 4), "y": round(p[2], 4), "w": p[3], "h": p[4]}
                                     for p in pads] + ([{"number": ep_num, "x": 0, "y": 0, "w": ep[0], "h": ep[1]}] if ep else [])}
    return "\n".join(L) + "\n", info


def kicad_name_gull(fam, n, dims):
    """KiCad naming: LQFP-64_10x10mm_P0.5mm, TSSOP-20_4.4x6.5mm_P0.65mm, SOIC-8_3.9x4.9mm_P1.27mm."""
    g = lambda v: f"{v:g}"  # noqa: E731
    if dims.get("n_tb"):
        return f"{fam}-{n}_{g(dims['E1'][1])}x{g(dims['D1'][1])}mm_P{g(dims['e'][1])}mm"
    return f"{fam}-{n}_{g(dims['E1'][1])}x{g(dims['D'][1])}mm_P{g(dims['e'][1])}mm"


def kicad_name(fam, n, dims):
    """KiCad library naming: QFN-24-1EP_4x4mm_P0.5mm_EP2.6x2.6mm."""
    g = lambda v: f"{v:g}"  # noqa: E731
    s = f"{fam}-{n}" + ("-1EP" if dims.get("D2") else "") + f"_{g(dims['E'][1])}x{g(dims['D'][1])}mm_P{g(dims['e'][1])}mm"
    if dims.get("D2"):
        s += f"_EP{g(dims['E2'][1])}x{g(dims['D2'][1])}mm"
    return s
