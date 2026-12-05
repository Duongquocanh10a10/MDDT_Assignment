#!/usr/bin/env python3
"""
Clean Engineering Change Order (ECO) from Golden Rev 1.1 PCB (commit 0e72a2c, In1.Cu=0 & In2.Cu=0) -> Rev 1.2:
  1. Remove R2 footprint (100k EN pull-up that violated U1.EN 7.0V AbsMax) and all tracks/vias on Net-(U1-EN)
  2. Set U1.5 (EN) to unconnected (No-Connect, float to enable per TI TPS54202 SLVSDF5)
  3. Prune any dangling VIN_PROT track stubs that previously terminated solely at R2.1
  4. Sync F1 (MF-MSMF250/16X-2, C210838), D3 (19-217/G7C-AN1P2/3T, C72042), and all footprint schematic UUID paths from YoloUNO.net
  5. Update back silkscreen version text to 'YOLO UNO v1.2' & refill all 4-layer copper zones natively
"""

import os
import re
import math
import ctypes
import subprocess
import pcbnew

WORKSPACE = r"c:\Users\QUOC ANH PC\Downloads\MDDT_Assignment"
HW_DIR = os.path.join(WORKSPACE, "YoloUNO_Project", "hardware")
NET_FILE = os.path.join(HW_DIR, "YoloUNO.net")
PCB_FILE = os.path.join(HW_DIR, "YoloUNO.kicad_pcb")

# 1. Restore golden Rev 1.1 PCB (commit 0e72a2c: 0 tracks on In1.Cu, 0 tracks on In2.Cu, 0 DRC!)
subprocess.run(
    ["git", "-C", WORKSPACE, "checkout", "0e72a2c", "--", "YoloUNO_Project/hardware/YoloUNO.kicad_pcb"],
    check=True,
)
print("[ECO] Restored golden Rev 1.1 routed PCB from commit 0e72a2c.")

# 2. Parse current Rev 1.2 netlist (YoloUNO.net)
with open(NET_FILE, "r", encoding="utf-8") as f:
    net_txt = f.read()

comp_section = net_txt[net_txt.find("(components") : net_txt.find("(libparts")]
components = {}
for m in re.finditer(r'\(comp\s+\(ref\s+"([^"]+)"\)([\s\S]*?)(?=\n\s*\(comp\s+|\Z)', comp_section):
    ref = m.group(1)
    blk = m.group(2)
    val_m = re.search(r'\(value\s+"([^"]*)"\)', blk)
    mpn_m = re.search(r'\(field\s+\(name\s+"MPN"\)\s+"([^"]*)"\)', blk)
    lcsc_m = re.search(r'\(field\s+\(name\s+"LCSC"\)\s+"([^"]*)"\)', blk)
    ts_m = re.search(r'\(tstamps\s+"([^"]*)"\)', blk)
    sp_m = re.search(r'\(sheetpath\s+\(names\s+"([^"]*)"\)\s+\(tstamps\s+"([^"]*)"\)\)', blk)
    sheet_ts = sp_m.group(2) if sp_m else "/"
    comp_ts = ts_m.group(1) if ts_m else ""
    full_path = (sheet_ts.rstrip("/") + "/" + comp_ts) if comp_ts else "/"
    components[ref] = {
        "value": val_m.group(1) if val_m else "",
        "mpn": mpn_m.group(1) if mpn_m else "",
        "lcsc": lcsc_m.group(1) if lcsc_m else "",
        "path": full_path,
    }

nets_section = net_txt[net_txt.find("(nets") :]
pad_net_name = {}
for m in re.finditer(r'\(net\s+\(code\s+"[^"]+"\)\s+\(name\s+"([^"]+)"\)([\s\S]*?)(?=\n\s*\(net\s+|\n\s*\)\s*$)', nets_section):
    nname = m.group(1)
    for ref, pnum in re.findall(r'\(node\s+\(ref\s+"([^"]+)"\)\s+\(pin\s+"([^"]+)"\)', m.group(2)):
        pad_net_name[(ref, str(pnum))] = nname

print(f"[ECO] Loaded Rev 1.2 netlist: {len(components)} footprints (R2 present={('R2' in components)}).")

# 3. Load PCB & apply ECO
board = pcbnew.LoadBoard(PCB_FILE)

# Remove R2 footprint
r2_fp = board.FindFootprintByReference("R2")
assert r2_fp is not None, "Expected R2 in Rev 1.1 base board"
board.RemoveNative(r2_fp)
print("[ECO] Removed footprint R2.")

# Remove all tracks and vias belonging to Net-(U1-EN) / Net-(R2-*)
removed_en = 0
for item in list(board.GetTracks()):
    nname = item.GetNetname()
    if "U1-EN" in nname or "R2-" in nname:
        board.RemoveNative(item)
        removed_en += 1
print(f"[ECO] Removed {removed_en} track/via items on old U1-EN net.")

# Sync all footprint metadata, schematic UUID paths, and pad nets from Rev 1.2 netlist
netinfo_by_name = {}
for _, ni in board.GetNetsByNetcode().items():
    if ni.GetNetname():
        netinfo_by_name[ni.GetNetname()] = ni

for nname in set(pad_net_name.values()):
    if nname not in netinfo_by_name:
        ni = pcbnew.NETINFO_ITEM(board, nname)
        board.Add(ni)
        netinfo_by_name[nname] = ni

for fp in board.GetFootprints():
    ref = fp.GetReference()
    assert ref in components, f"Unexpected footprint {ref} not in Rev 1.2 netlist!"
    c = components[ref]
    fp.SetValue(c["value"])
    fp.SetPath(pcbnew.KIID_PATH(c["path"]))
    for fname, fval in [("MPN", c["mpn"]), ("LCSC", c["lcsc"])]:
        fp.SetField(fname, fval)
    for fld in fp.GetFields():
        if fld.GetName() in ("MPN", "LCSC"):
            fld.SetVisible(False)
    for pad in fp.Pads():
        key = (ref, pad.GetNumber())
        if key in pad_net_name:
            pad.SetNet(netinfo_by_name[pad_net_name[key]])
        else:
            pad.SetNetCode(0)

# Iteratively prune any dangling track segments or single-layer dangling vias left on VIN_PROT after deleting R2!
def pt_mm(v):
    return (pcbnew.ToMM(v.x), pcbnew.ToMM(v.y))

def dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])

def dist_pt_box(p, x1, y1, x2, y2):
    dx = max(x1 - p[0], 0.0, p[0] - x2)
    dy = max(y1 - p[1], 0.0, p[1] - y2)
    return math.hypot(dx, dy)

vin_pads = []
for fp in board.GetFootprints():
    for pad in fp.Pads():
        if pad.GetNetname() == "VIN_PROT":
            bb = pad.GetBoundingBox()
            lset = pad.GetLayerSet()
            layers = set()
            if pad.GetAttribute() == pcbnew.PAD_ATTRIB_PTH:
                layers = {pcbnew.F_Cu, pcbnew.B_Cu}
            else:
                if lset.Contains(pcbnew.F_Cu):
                    layers.add(pcbnew.F_Cu)
                if lset.Contains(pcbnew.B_Cu):
                    layers.add(pcbnew.B_Cu)
            vin_pads.append((pcbnew.ToMM(bb.GetLeft()), pcbnew.ToMM(bb.GetTop()),
                             pcbnew.ToMM(bb.GetRight()), pcbnew.ToMM(bb.GetBottom()), layers))

pruned_trks, pruned_vias = 0, 0
for _ in range(25):
    changed = False
    vin_trks = [t for t in board.GetTracks() if isinstance(t, pcbnew.PCB_TRACK) and not isinstance(t, pcbnew.PCB_VIA) and t.GetNetname() == "VIN_PROT"]
    vin_vias = [v for v in board.GetTracks() if isinstance(v, pcbnew.PCB_VIA) and v.GetNetname() == "VIN_PROT"]

    # Prune 1-layer dangling vias on VIN_PROT
    for v in vin_vias:
        vp = pt_mm(v.GetPosition())
        touched = set()
        for t in vin_trks:
            if dist(vp, pt_mm(t.GetStart())) < 0.02 or dist(vp, pt_mm(t.GetEnd())) < 0.02:
                touched.add(t.GetLayer())
        for x1, y1, x2, y2, ls in vin_pads:
            if dist_pt_box(vp, x1, y1, x2, y2) < 0.02:
                touched |= ls
        if len(touched) < 2:
            board.RemoveNative(v)
            pruned_vias += 1
            changed = True
    if changed:
        continue

    # Prune track segments with an unanchored endpoint on VIN_PROT
    for idx_t, t in enumerate(vin_trks):
        s_pt, e_pt, tl = pt_mm(t.GetStart()), pt_mm(t.GetEnd()), t.GetLayer()
        def anchored(ep):
            for x1, y1, x2, y2, ls in vin_pads:
                if tl in ls and dist_pt_box(ep, x1, y1, x2, y2) < 0.01:
                    return True
            for v in vin_vias:
                if dist(ep, pt_mm(v.GetPosition())) < 0.02:
                    return True
            for j, ot in enumerate(vin_trks):
                if j == idx_t or ot.GetLayer() != tl:
                    continue
                if dist(ep, pt_mm(ot.GetStart())) < 0.015 or dist(ep, pt_mm(ot.GetEnd())) < 0.015:
                    return True
            return False
        if (not anchored(s_pt)) or (not anchored(e_pt)):
            board.RemoveNative(t)
            pruned_trks += 1
            changed = True
            break
    if not changed:
        break

print(f"[ECO] Pruned {pruned_trks} dangling VIN_PROT track segments & {pruned_vias} dangling vias from removed R2.")

# Update back silkscreen version string to YOLO UNO v1.2
for drw in board.GetDrawings():
    if isinstance(drw, pcbnew.PCB_TEXT) and drw.GetText() == "YOLO UNO v1.1":
        drw.SetText("YOLO UNO v1.2")
        print("[ECO] Updated silkscreen text: YOLO UNO v1.1 -> YOLO UNO v1.2")

# Refill all 4-layer copper zones cleanly
filler = pcbnew.ZONE_FILLER(board)
filler.Fill(board.Zones())

board.Save(PCB_FILE)
trks = [t for t in board.GetTracks() if isinstance(t, pcbnew.PCB_TRACK) and not isinstance(t, pcbnew.PCB_VIA)]
vias = [t for t in board.GetTracks() if isinstance(t, pcbnew.PCB_VIA)]
by_l = {}
tot_len = 0.0
for t in trks:
    ln = board.GetLayerName(t.GetLayer())
    by_l[ln] = by_l.get(ln, 0) + 1
    tot_len += pcbnew.ToMM(t.GetLength())
print(f"[ECO DONE] footprints={len(board.GetFootprints())}, tracks={len(trks)}, vias={len(vias)}, len_mm={tot_len:.1f}, by_layer={by_l}")
for z in board.Zones():
    print(f"  ZONE: layer={board.GetLayerName(z.GetLayer()):6s} net={z.GetNetname():5s} area={z.GetFilledArea()*1e-12:.1f} mm2")

ctypes.windll.kernel32.ExitProcess(0)
