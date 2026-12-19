"""Generate a structural C3D4 deck. Units are N, mm, MPa, K."""

from dataclasses import dataclass

import numpy as np

from ..cht.shared_mesh import require
from ..engineering_ccx import structural_snapshot
from .model import faces, mesh_id, restraints


@dataclass
class Assembly:
    points: np.ndarray
    cells: np.ndarray
    temperature: np.ndarray
    entity: np.ndarray
    fraction: np.ndarray
    fixed: dict
    lid: np.ndarray
    triangles: np.ndarray
    tags: np.ndarray


def separate(grid, contact, cells, tri, tags):
    """Release one complete two-body interface, preserving original thermal node IDs."""
    slave = grid.entity == contact.slave
    master = grid.entity == contact.master
    require(slave.any() and master.any() and contact.slave != contact.master, "Select two connected solids.")
    seam = np.intersect1d(cells[slave], cells[master])
    require(
        len(seam) >= 3 and not np.intersect1d(seam, cells[~(slave | master)]).size,
        "Contact requires a complete two-body interface without triple junctions.",
    )
    lines = []
    # C3D4 face numbers opposite corners 1, 2, 3, 4
    surface = []
    for name, mask in (("S_SLAVE", slave), ("S_MASTER", master)):
        lines.append("*SURFACE,NAME=" + name + ",TYPE=ELEMENT")
        boundary = np.isin(cells, seam)
        adjacent = np.flatnonzero(mask & (boundary.sum(axis=1) == 3))
        require(len(adjacent), "Empty contact patch.")
        surface.append({tuple(sorted(cells[i, boundary[i]])) for i in adjacent})
        for i in adjacent:
            lines.append(f"{i + 1},S{[3, 4, 2, 1][np.argmin(boundary[i])]}")
    require(surface[0] == surface[1], "Contact faces are not paired.")
    original = np.arange(len(grid.points_mm))
    duplicate = original.copy()
    duplicate[seam] = len(original) + np.arange(len(seam))
    cells[slave] = duplicate[cells[slave]]
    tri[tags == contact.slave] = duplicate[tri[tags == contact.slave]]
    lines.extend(
        [
            "*SURFACE INTERACTION,NAME=PAIR",
            "*SURFACE BEHAVIOR,PRESSURE-OVERCLOSURE=LINEAR",
            f"{contact.stiffness:.10e}",
        ]
    )
    if contact.friction:
        lines.extend(["*FRICTION", f"{contact.friction:.10e},{contact.stick:.10e}"])
    lines.extend(["*CONTACT PAIR,INTERACTION=PAIR,TYPE=SURFACE TO SURFACE", "S_SLAVE,S_MASTER"])
    return np.r_[original, seam], lines


def check_contact_modes(grid, cells, points, fixed, contact, tri, tags):
    """A closed frictionless interface must not leave free sliding or spinning modes."""
    slave = grid.entity == contact.slave
    slave_nodes = np.unique(cells[slave])
    if np.intersect1d(slave_nodes, cells[~slave]).size:
        return  # The slave also shares bonded nodes with the rest of the assembly.
    rows = []

    def motion(p, n):
        return np.r_[n, np.cross(p, n)]

    group = set(slave_nodes)
    for node, axis in fixed:
        row = motion(points[node], np.eye(3)[axis - 1])
        rows.append(np.r_[row, np.zeros(6)] if node in group else np.r_[np.zeros(6), row])
    for ids in tri[(tags == contact.slave) & (tri >= len(grid.points_mm)).all(axis=1)]:
        a, b, c = points[ids]
        normal = np.cross(b - a, c - a)
        for point in (a, b, c):
            row = motion(point, normal / np.linalg.norm(normal))
            rows.append(np.r_[row, -row])
    require(np.linalg.matrix_rank(rows) == 12, "Restrain rigid sliding and rotation of both contact bodies.")


def prepare(design, settings):
    backend = design.backend
    grid = backend.mesh
    require(settings.mesh == mesh_id(grid), "Mesh changed. Reselect faces.")
    snapshot = structural_snapshot(backend, design)
    cells = snapshot.cells
    tri, patches = faces(grid)
    tags = np.zeros(len(tri), dtype=int)
    for face, idx in patches.items():
        tags[idx] = int(face.split(":")[0])
    require(settings.lid_face in patches, "Select an existing face for warpage.")
    lid = np.unique(tri[patches[settings.lid_face]])
    require(len(lid) >= 4, "Warpage requires four or more measurement nodes.")
    original = np.arange(len(snapshot.points))
    interfaces = []
    if settings.contact:
        original, interfaces = separate(grid, settings.contact, cells, tri, tags)
        lid = np.unique(tri[patches[settings.lid_face]])
    points = snapshot.points[original]
    temp = snapshot.temperature[original]
    fixed, force = restraints(points, tri, patches, settings.supports, settings.basis == "demo")
    if settings.contact:
        check_contact_modes(grid, cells, points, fixed, settings.contact, tri, tags)
    require(set(settings.materials) == set(grid.entity), "Assign mechanical properties to every solid.")
    mesh = Assembly(points, cells, temp, grid.entity, snapshot.fraction, fixed, lid, tri, tags)
    return mesh, force, interfaces


def grades(mesh, settings):
    ref = settings.reference_K
    for tag, material in settings.materials.items():
        require(material.converted_reference_K is None or material.converted_reference_K==ref,
                f"Solid {tag}: reload STEP properties for the new stress-free reference.")
        idx = np.flatnonzero(mesh.entity == tag)
        fractions, inverse = np.unique(mesh.fraction[idx], return_inverse=True)
        require(len(fractions) <= 1000, "Choose a discrete design with at most 1000 material grades per solid.")
        temps, tables = material.curves(fractions, np.r_[ref, mesh.temperature[np.unique(mesh.cells[idx])]])
        if material.hardening_T:
            # CalculiX evaluates hardening on the elastic temperature grid.
            # Retain every hardening knot in the common domain, even for constant E.
            low, high = material.hardening_T[0][2], material.hardening_T[-1][2]
            if len(temps) > 1:
                low, high = max(low, temps[0]), min(high, temps[-1])
            merged = sorted({low, high, *[t for t in temps if low <= t <= high],
                             *[t for _,_,t in material.hardening_T if low <= t <= high]})
            tables = np.array([[np.interp(merged, temps, col) for col in table.T]
                               for table in tables]).transpose(0,2,1)
            temps = merged
        yield tag, material, idx, inverse, temps, tables


def preflight(design, settings):
    """Check the exact restraints, contact and property ranges without writing files."""
    mesh, _, _ = prepare(design, settings)
    missing = []
    for tag, material, idx, *_ in grades(mesh, settings):
        nodes = mesh.temperature[mesh.cells[idx]]
        if not material.allowables or any(not limit.covers(nodes.min(),nodes.max())
                                          for limit in material.allowables.values()):
            missing.append(tag)
    return missing


def write(path, design, settings):
    mesh, force, interfaces = prepare(design, settings)
    points, cells, temp = mesh.points, mesh.cells, mesh.temperature
    fixed, ref = mesh.fixed, settings.reference_K
    lines = ["*HEADING", "Thego " + settings.basis + " | N mm MPa K", "*NODE,NSET=ALL_NODES"]
    lines.extend(f"{i},{x:.12e},{y:.12e},{z:.12e}" for i, (x, y, z) in enumerate(points, 1))
    lines.append("*ELEMENT,TYPE=C3D4,ELSET=ALL_ELEMENTS")
    lines.extend(f"{i},{a},{b},{c},{d}" for i, (a, b, c, d) in enumerate(cells + 1, 1))
    for tag, material, idx, inverse, temps, tables in grades(mesh, settings):
        for i, table in enumerate(tables):
            name = f"M{tag}_{i}"
            ids = idx[inverse == i] + 1
            lines.append("*ELSET,ELSET=E" + name)
            lines.extend(",".join(map(str, ids[k : k + 12])) for k in range(0, len(ids), 12))
            lines.append("*MATERIAL,NAME="+name)
            axes = material.orthotropic_T or [material.orthotropic] * len(temps)
            if material.orthotropic:
                lines.append("*ELASTIC,TYPE=ENGINEERING CONSTANTS")
                for t,(E,nu,_),a in zip(temps,table,axes,strict=True):
                    values=(E,a.E2_GPa*1000,a.E3_GPa*1000,nu,a.nu13,a.nu23,a.G12_GPa*1000,a.G13_GPa*1000)
                    lines.append(",".join(f"{v:.11e}" for v in values))
                    lines.append(f"{a.G23_GPa*1000:.11e},{t:.11e}")
            else:
                lines.append("*ELASTIC")
                lines.extend(f"{E:.11e},{nu:.11e},{t:.11e}" for t, (E, nu, _) in zip(temps, table))
            if material.norton:
                lines.extend(["*CREEP,LAW=NORTON",f"{material.norton.A:.11e},{material.norton.n:.11e},0."])
            if material.orthotropic and axes[0].cte2_ppm is not None:
                lines.append(f"*EXPANSION,TYPE=ORTHO,ZERO={ref:.11e}")
                lines.extend(f"{cte:.11e},{a.cte2_ppm*1e-6:.11e},{a.cte3_ppm*1e-6:.11e},{t:.11e}"
                             for t, (_, _, cte),a in zip(temps,table,axes,strict=True))
            else:
                lines.append(f"*EXPANSION,ZERO={ref:.11e}")
                lines.extend(f"{cte:.11e},{t:.11e}" for t, (_, _, cte) in zip(temps, table))
            if material.hardening_T:
                lines.append("*PLASTIC")
                lines.extend(f"{stress:.11e},{strain:.11e},{t:.11e}" for stress,strain,t in material.hardening_T)
            if material.plastic:
                lines.append("*PLASTIC")
                lines.extend(f"{stress:.11e},{strain:.11e}" for stress, strain in material.plastic)
            section = f"*SOLID SECTION,ELSET=E{name},MATERIAL={name}"
            if material.orientation:
                dirs = material.orientation.matrix()[:2].ravel()
                lines.extend([f"*ORIENTATION,NAME=O{name}", ",".join(f"{d:.11e}" for d in dirs)])
                section += f",ORIENTATION=O{name}"
            lines.append(section)
    lines.extend(interfaces)
    lines.extend(["*INITIAL CONDITIONS,TYPE=TEMPERATURE", f"ALL_NODES,{ref:.11e}"])
    nonlinear = bool(interfaces) or any(m.plastic or m.hardening_T for m in settings.materials.values())
    creep=any(m.norton for m in settings.materials.values())
    static = "*STATIC,SOLVER=ITERATIVE CHOLESKY" if settings.linear_solver == "iterative_cholesky" else "*STATIC"
    global_axes = ",GLOBAL=YES" if any(m.orientation for m in settings.materials.values()) else ""
    for factor in settings.steps:
        lines.extend(["*STEP,INC=200", "*VISCO,CETOL=1.E-6" if creep else static])
        if creep:
            lines.append("0.02,1.,1.e-8,0.05")
        elif nonlinear:
            lines.append("0.2,1.,1.e-7,0.25")
        lines.append("*BOUNDARY")
        lines.extend(f"{node + 1},{axis},{axis},{value * factor:.11e}" for (node, axis), value in fixed.items())
        if force.any():
            lines.append("*CLOAD")
            lines.extend(f"{i + 1},{k + 1},{factor * force[i, k]:.11e}" for i, k in zip(*force.nonzero()))
        lines.append("*TEMPERATURE")
        lines.extend(f"{i},{v:.12e}" for i, v in enumerate(ref + (temp - ref) * factor, 1))
        lines.extend(
            [
                "*NODE FILE,FREQUENCY=999999",
                "U,NT",
                "*EL FILE,FREQUENCY=999999",
                "S,E",
                "*EL PRINT,ELSET=ALL_ELEMENTS,FREQUENCY=999999" + global_axes,
                "S,E",
                "*END STEP",
            ]
        )
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return mesh
