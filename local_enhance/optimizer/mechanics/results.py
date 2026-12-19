"""Check completion, topology and fields before deriving stresses and warpage."""

import numpy as np

from ..cht.shared_mesh import require


def numeric(block, width):
    lines = block.strip("\n").splitlines()
    require(
        all(row.startswith(" -1") and len(row.rstrip()) == 13 + width * 12 for row in lines),
        "Unexpected FRD record width or missing node.",
    )
    array = np.fromstring(
        " ".join(
            row[3:13] + " " + " ".join(row[i : i + 12] for i in range(13, 13 + 12 * width, 12)) for row in lines
        ),
        sep=" ",
    ).reshape(len(lines), width + 1)
    require(
        np.isfinite(array).all() and np.array_equal(array[:, 0], np.arange(1, len(lines) + 1)),
        "Incomplete or non-finite nodal results.",
    )
    return array[:, 1:]


def read(folder, mesh, steps):
    sta = (folder / "solve.sta").read_text().splitlines()[-1].split()
    require(len(sta) == 7 and int(sta[0]) == steps and abs(float(sta[5]) - 1) < 1e-6, "Incomplete load step.")
    text = (folder / "solve.frd").read_text()
    require(text.rstrip().endswith("9999"), "Truncated FRD.")
    nodes = numeric(text.split("    2C", 1)[1].split("\n", 1)[1].split(" -3\n", 1)[0], 3)
    require(
        nodes.shape == mesh.points.shape and np.allclose(nodes, mesh.points, rtol=6e-6, atol=1e-9),
        "Returned node coordinates changed.",
    )
    raw = text.split("    3C", 1)[1].split("\n", 1)[1].split(" -3\n", 1)[0]
    conn = np.fromstring(raw, sep=" ").reshape(-1, 10)
    require(
        len(conn) == len(mesh.cells)
        and np.array_equal(conn[:, 1], np.arange(1, len(conn) + 1))
        and (conn[:, 2] == 3).all()
        and np.array_equal(conn[:, 6:] - 1, mesh.cells),
        "Wrong C3D4 connectivity.",
    )
    fields = {}
    for name, width in (("DISP", 3), ("NDTEMP", 1), ("STRESS", 6), ("TOSTRAIN", 6)):
        block = text.rsplit(" -4  " + name + " ", 1)
        require(len(block) == 2, "Missing FRD field " + name)
        stamp = block[0].rsplit("  100CL", 1)[1].splitlines()[0].split()
        require(abs(float(stamp[1]) - steps) < 1e-5, "Stale FRD field " + name)
        body = block[1].split("\n -3\n", 1)[0]
        values = numeric(body[body.index("\n -1") + 1 :], width)
        require(len(values) == len(nodes), "Missing " + name + " values.")
        fields[name] = values
    require(
        np.allclose(fields["NDTEMP"][:, 0], mesh.temperature, atol=0.001, rtol=6e-6),
        "Returned load temperatures differ from the input.",
    )
    dat = (folder / "solve.dat").read_text()
    tensors = []
    for kind in ("stresses", "strains"):
        part = dat.rsplit(" " + kind + " (elem,", 1)
        require(len(part) == 2, "Missing DAT " + kind)
        head, data = part[1].split("\n", 1)
        require("ALL_ELEMENTS" in head and abs(float(head.split()[-1]) - steps) < 1e-5, "Unexpected DAT step.")
        values = np.fromstring(data.strip().split("\n\n")[0], sep=" ").reshape(-1, 8)
        require(
            len(values) == len(mesh.cells)
            and np.isfinite(values).all()
            and (values[:, 1] == 1).all()
            and np.array_equal(values[:, 0], np.arange(1, len(values) + 1)),
            "Incomplete element " + kind,
        )
        tensors.append(values[:, [2, 3, 4, 5, 7, 6]])
    return fields["DISP"], *tensors


def invariants(tensor):
    xx, yy, zz, xy, yz, zx = tensor.T
    vm = np.sqrt(((xx - yy) ** 2 + (xx - zz) ** 2 + (yy - zz) ** 2) / 2 + 3 * (xy**2 + yz**2 + zx**2))
    eig = np.linalg.eigvalsh(tensor[:, [0, 3, 5, 3, 1, 4, 5, 4, 2]].reshape(-1, 3, 3))
    return vm, eig[:, 2], eig[:, 0]


def warp(points, displacement):
    def normal(x):
        _, s, v = np.linalg.svd(x - x.mean(axis=0), full_matrices=False)
        require(s[1] > 1e-9, "Degenerate measurement surface.")
        return v[-1]

    n = normal(points)
    require(np.ptp(points @ n) < 1e-5, "Select a planar measurement face.")
    target = points + displacement
    axis = normal(target)
    if axis[n.argmax() if n.max() > -n.min() else n.argmin()] < 0:
        axis = -axis
    return (target - target.mean(axis=0)) @ axis * 1000


def resolved_stress(kind, stress, ids, axes):
    """Resolve the global Cauchy tensor on a material plane without allocating Nx3x3."""
    i = int(kind[-1])-1
    j = int(kind[-2])-1 if kind.startswith("shear") else i
    x,y = axes[i],axes[j]
    coeff = np.r_[x*y, x*np.roll(y,-1) + y*np.roll(x,-1)]
    component = stress[ids] @ coeff
    if i != j:
        return np.abs(component)
    return -component if kind.startswith("compression") else component


def strength_checks(mesh, materials, vm, tensile, compressive, stress=None):
    """Final-load maxima, normalized per element. A ratio is not a qualification."""
    from .review import estimated

    checks = {}
    for tag, material in materials.items():
        if not material.allowables:
            continue
        ids = np.flatnonzero(mesh.entity == tag)
        nodal = mesh.temperature[mesh.cells[ids]]
        temp = nodal.mean(axis=1)
        checks[str(tag)] = row = {}
        axes = material.orientation.matrix() if material.orientation else np.eye(3)
        for kind, limit in material.allowables.items():
            if not limit.covers(nodal.min(), nodal.max()):
                row[kind] = {"ratio": None, "reason": "outside temperature range",
                             "bounds_K":list(limit.bounds)}
                continue
            x, y = np.array(limit.points).T
            if kind[-1].isdigit():
                require(stress is not None, "Directional checks require global stresses.")
                demand = resolved_stress(kind,stress,ids,axes)
            else:
                demand = vm[ids] if kind == "yield" else (tensile[ids] if kind == "tension" else -compressive[ids])
            value = np.maximum(demand,0)
            capacity = np.interp(temp,x,y)
            ratio = value/capacity
            require(np.isfinite(ratio).all(), "Invalid utilization.")
            i = ratio.argmax()
            point = mesh.points[mesh.cells[ids[i]]].mean(axis=0).tolist() if hasattr(mesh,"points") else None
            row[kind] = dict(ratio=float(ratio[i]),element=int(ids[i]+1),temperature_K=float(temp[i]),
                             xyz_mm=point, demand_MPa=float(value[i]),limit_MPa=float(capacity[i]),
                             factor=float(1/ratio[i]) if ratio[i]>0 else None,
                             estimated=estimated(material),source=limit.source)
    return checks


def evaluate(folder, mesh, backend, settings):
    u, stress, strain = read(folder, mesh, len(settings.steps))
    vm, tensile, compressive = invariants(stress)
    eq = invariants(strain)[0] * 2 / 3
    lid = mesh.lid
    warp_um = warp(mesh.points[lid], u[lid])
    supports = np.unique([key[0] for key in mesh.fixed])
    near = np.isin(mesh.cells, supports).any(axis=1)
    mask = ~near if (~near).any() else np.ones_like(near)
    chip = np.zeros_like(mask)
    chip[backend.chip] = True
    require(chip.any(), "Missing chip cells.")
    temperatures = [
        float(mesh.temperature[np.unique(mesh.cells[chip & (mesh.entity == tag)])].max())
        for tag in np.unique(mesh.entity[chip])
    ]

    def peak(a, m):
        ids = np.flatnonzero(m)
        i = ids[a[ids].argmax()]
        return float(a[i]), int(i + 1)

    limits = {
        str(t): float(vm[mesh.entity == t].max() / m.strength_MPa)
        for t, m in settings.materials.items()
        if m.strength_MPa
    }
    metrics = {
        "peak_K": max(temperatures),
        "chip_delta_K": float(np.ptp(temperatures)),
        "diamond_mm3": float(backend.V @ mesh.fraction * 1e9),
        "max_um": float(np.linalg.norm(u, axis=1).max() * 1000),
        "warpage_um": float(np.ptp(warp_um)),
        "warp_nodes": [int(lid[f(warp_um)] + 1) for f in (np.argmin, np.argmax)],
        "principal_MPa": peak(tensile, chip)[0],
        "principal_element": peak(tensile, chip)[1],
        "vm_MPa": peak(vm, backend.heatsink)[0],
        "vm_element": peak(vm, backend.heatsink)[1],
        "max_vm_MPa": float(vm.max()),
        "near_support_elements": int(near.sum()),
        "p99_MPa": float(np.percentile(vm[mask], 99)),
        "strength_ratios": limits,
        "strength_checks": strength_checks(mesh, settings.materials, vm, tensile, compressive, stress),
        "base_p99_MPa": float(np.percentile(vm[backend.heatsink], 99)),
    }
    np.savez_compressed(
        folder / "fields.npz",
        points=mesh.points,
        cells=mesh.cells,
        entity=mesh.entity,
        T=mesh.temperature,
        vd=mesh.fraction,
        U=u,
        S=stress,
        E=strain,
        vm=vm,
        principal=tensile,
        minimum=compressive,
        strain=eq,
        lid=lid,
        warp=warp_um,
        triangles=mesh.triangles,
        tags=mesh.tags,
        fixed=np.array([[n, k, v] for (n, k), v in mesh.fixed.items()]),
    )
    return metrics
