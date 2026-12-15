"""Write verified manufacturing-voxel data with explicit engineering units."""
from pathlib import Path

import numpy as np

from .voxel_map import VoxelBackend


MANUFACTURING_CSV = "manufacturing_{}.csv"


def write_voxel_distribution(path: Path, backend: VoxelBackend, vd: np.ndarray, *, precision: int = 12) -> None:
    material_volume, diamond_mass = backend.voxel_material_amounts(vd)
    rows = np.column_stack((np.arange(backend.n_vox), backend.voxel_centre * 1e3,
                            backend.V_design * 1e9, material_volume * 1e9, vd, diamond_mass * 1e3))
    formats = ["%d"] + [f"%.{precision}g"] * 7
    formats[6] = "%.17g"  # a rounded composite must never be read back as pure diamond
    np.savetxt(path, rows, delimiter=",", comments="", fmt=formats,
               header="voxel_id,x_mm,y_mm,z_mm,volume_mm3,material_volume_mm3,"
                      "diamond_volume_fraction,diamond_mass_g")
