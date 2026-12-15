"""STEP material-field names for applying a local profile."""

LABELS = {
    "k": "conductivity", "rho": "density", "cp": "specific heat",
    "k_Cu": "matrix conductivity", "rho_Cu": "matrix density", "cp_Cu": "matrix specific heat",
    "R_contact": "contact resistance", "thickness_mm": "TIM thickness",
}
UNITS = {
    "k": "W/mK", "rho": "kg/m³", "cp": "J/(kg K)",
    "k_Cu": "W/mK", "rho_Cu": "kg/m³", "cp_Cu": "J/(kg K)",
}


def material_keys(role: str) -> dict[str, str]:
    if role == "heatsink":
        return {"k": "k_Cu", "rho": "rho_Cu", "cp": "cp_Cu"}
    return {"k": "k", "rho": "rho", "cp": "cp"}
