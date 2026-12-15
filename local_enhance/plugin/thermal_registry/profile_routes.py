"""Persistence and STEP review for reusable local thermal profiles."""
import logging
from pathlib import Path
from typing import Annotated, Callable

from fastapi import APIRouter, HTTPException
from fastapi import Path as RoutePath
from fastapi.responses import JSONResponse

from gui.cases import CASE_LOCK
from optimizer.cad_setup import CadSetup, material_defaults, required_material_fields
from optimizer.config import load_config
from optimizer.material_laws import Law, UNITS as LAW_UNITS

from .assignment import Review, review
from .mapping import LABELS, UNITS, material_keys
from .catalogue import add_catalogue
from .profile_store import PROFILE_ID, ProfileStore
from .profiles import Draft, EXTRAS, FILLER, Profile
from .step_target import PartRequest, Selection, current_part, current_parts

log = logging.getLogger(__name__)
ProfileID = Annotated[str, RoutePath(pattern=PROFILE_ID)]


def add_profile_routes(router: APIRouter, root: Callable[[], Path], supplier_for, viewer, invoke):
    def get(profile_id: str) -> Profile:
        try:
            return ProfileStore(root()).get(profile_id)
        except FileNotFoundError as exc:
            raise HTTPException(404, "Local thermal profile not found.") from exc
        except (OSError, ValueError) as exc:
            raise HTTPException(422, "The local thermal profile could not be read.") from exc

    add_catalogue(router, root, viewer, invoke, get)

    @router.get("/properties")
    def property_units():
        return LAW_UNITS

    @router.post("/derive-mu")
    def derive_mu(rho: Law, nu_kin: Law):
        from optimizer.material_laws import dynamic_viscosity
        try:
            law, error = dynamic_viscosity(rho, nu_kin)
            return {"law": law, "max_relative": error}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/fit/{key}")
    def fit(key: str, law: Law, degree: int=2):
        from optimizer.correlations import fit_points
        try:
            law.check(key)
            if not law.points:
                raise ValueError("Choose a measured table to fit.")
            fitted,report=fit_points(law.points,degree)
            candidate=Law.model_validate(fitted)
            candidate.check(key)
            return {"law":fitted,"report":report}
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from exc

    @router.post("/properties/{key}")
    def evaluate(key: str, law: Law, temperature: float | None = None, fraction: float | None = None):
        try:
            law.check(key)
            bounds = law.bounds()
            points = []
            if bounds:
                lo, hi = bounds
                for i in range(81):
                    t = hi if i == 80 else lo+(hi-lo)*i/80
                    points.append([t, law.at(t, fraction)])
            return {"points": points, "value": law.at(temperature, fraction) if temperature is not None else law.value}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/assignments")
    def assignments(body: Review):
        with CASE_LOCK:
            return review(root(), body, get)

    @router.post("/check")
    def check(config: dict):
        try:
            cfg = load_config(None, config)
            parts = CadSetup.model_validate(cfg.raw["cad"]).parts
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(422, str(exc)) from exc
        try:
            links = config.get("plugins", {}).get("thermal_registry", {}).get("profiles", {})
            if not isinstance(links, dict) or any(not isinstance(v, dict) or
                    not isinstance(v.get("values", {}), dict) for v in links.values()):
                raise ValueError
        except (AttributeError, ValueError) as exc:
            raise HTTPException(422, "Review saved material links.") from exc
        issues = []
        for tag, part in parts.items():
            needed = required_material_fields(part, cfg)
            if cfg.transient and part.role and part.role != "fluid":
                needed |= {material_keys(part.role)[k] for k in ("rho", "cp")}
            if part.material.get("R_contact"):
                needed.add("thickness_mm")
            if part.role == "fluid" and part.material:
                needed |= {"k", "rho", "cp", "viscosity_Pa_s"}
            missing = sorted(k for k in needed if k not in part.material or
                             (part.material[k] <= 0 and k != "R_dc"))
            reasons = [] if part.role else ["Unassigned"]
            if missing:
                reasons.append("Missing or invalid " + ", ".join(missing))
            if part.composite_model == "lfa_table" and not part.lfa_table:
                reasons.append("Missing LFA points")
            if any(not 0 <= part.material.get(k, 0) <= 1 for k in ("emissivity", "porosity_max")):
                reasons.append("Invalid emissivity or porosity")
            if any(part.material.get(k, 1) <= 0 for k in ("kx", "ky", "kz", "rho", "cp", "rho_Cu", "cp_Cu")):
                reasons.append("Nonpositive property")
            link = links.get(str(tag), {})
            if any(part.material.get(k) != v for k, v in link.get("values", {}).items()):
                reasons.append("Edited after assignment")
            if link.get("varies_with_temperature") and link.get("T_ref_K") != cfg.T_ref:
                reasons.append("Review reference temperature")
            if reasons:
                issues.append({"id": tag, "reason": " · ".join(reasons)})
        return {"total": len(parts), "ready": len(parts)-len(issues),
                "linked": sum(str(i) in links for i in parts), "issues": issues}

    @router.get("/profiles")
    def list_profiles() -> dict:
        store = ProfileStore(root())
        profiles = []
        for profile_id in store.ids() - store.archived():
            try:
                profile = store.get(profile_id)
            except (OSError, ValueError):
                log.warning("Could not read local thermal profile %s", profile_id)
                continue
            profiles.append({"id": profile.id, "name": profile.name, "description": profile.description,
                             "kind": profile.kind, "individual": profile.schema_version == 3, "created_at": profile.created_at, "supplier": profile.supplier,
                             "varies_with_temperature": profile.varies_with_temperature})
        return {"profiles": sorted(profiles, key=lambda p: p["created_at"], reverse=True)}

    @router.post("/profiles", status_code=201)
    def create_profile(draft: Draft) -> Profile:
        parent = get(draft.based_on) if draft.based_on else None
        if parent and parent.kind != draft.kind:
            raise HTTPException(422, "Duplicate the card to change its phase.")
        if draft.kind == "fluid" and (draft.source_revision or draft.card_ref):
            raise HTTPException(422, "Use the library to import liquid properties from Thereg.")
        source = parent.supplier if parent else None
        if draft.source_revision:
            selected = draft.source_revision
            source = supplier_for(selected.ref)
            if source.registry != selected.registry or source.hash != selected.hash:
                raise HTTPException(409, "This Thereg revision has changed. Select the source card again.")
        elif draft.card_ref:
            source = supplier_for(draft.card_ref)
        profile = Profile.create(draft.model_copy(update={"origin": "Local"}), source)
        try:
            with CASE_LOCK:
                ProfileStore(root()).save(profile)
        except OSError as exc:
            raise HTTPException(500, "The local thermal profile could not be saved.") from exc
        return profile

    @router.get("/profiles/{profile_id}")
    def read_profile(profile_id: ProfileID) -> Profile:
        return get(profile_id)

    @router.get("/profiles/{profile_id}/export")
    def export_profile(profile_id: ProfileID):
        return JSONResponse(get(profile_id).model_dump(mode="json"),
                            headers={"Content-Disposition": f'attachment; filename="thermal-profile-{profile_id}.json"'})

    @router.post("/profiles/{profile_id}/review")
    def review_profile(profile_id: ProfileID, body: PartRequest) -> dict:
        cfg, part = current_part(root(), body)
        return review_values(get(profile_id), cfg, part, body.part)

    @router.post("/profiles/{profile_id}/selection")
    def review_selection(profile_id: ProfileID, body: Selection) -> list[dict]:
        cfg, parts = current_parts(root(), body)
        profile = get(profile_id)
        results = []
        for tag, part in parts.items():
            try:
                results.append(review_values(profile, cfg, part, tag))
            except HTTPException as exc:
                raise HTTPException(exc.status_code, f"Solid {tag} · {exc.detail}") from exc
        return results

    def review_values(profile, cfg, part, tag):
        if profile.schema_version == 3 or part.bindings:
            raise HTTPException(422, "Use Browse library to review individual properties.")
        try:
            keys = material_keys(part.role)
            sampled = {keys[key]: value for key, value in profile.values_at(cfg.T_ref).items()}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if (profile.kind == "fluid") != (part.role == "fluid"):
            raise HTTPException(422, "Choose a card matching the part phase.")
        allowed = {"emissivity"}
        if part.role == "heatsink":
            allowed |= FILLER
            if part.composite_model in ("sample", "lfa_table"):
                allowed -= {"d_um", "R_dc"}
            if part.composite_model != "sample":
                allowed -= {"k_sample", "v_sample"}
        elif part.role == "fluid":
            allowed = {"viscosity_Pa_s"}
        else:
            allowed |= {"kx", "ky", "kz"}
            if part.role == "tim1":
                allowed |= {"R_contact", "thickness_mm"}
        unsupported = profile.extra.keys() - allowed
        if unsupported:
            raise HTTPException(422, "Incompatible with this role or model: " + ", ".join(sorted(unsupported)))
        sampled.update(profile.extra)
        values = {**part.material, **sampled}
        removed = []
        if "k" in sampled:
            for axis in ("kx", "ky", "kz"):
                if axis in values and axis not in sampled:
                    removed.append(axis)
                    del values[axis]
        if values.get("R_contact") and not values.get("thickness_mm"):
            raise HTTPException(422, "Enter the TIM thickness first.")
        if part.role == "fluid" and profile.varies_with_temperature:
            raise HTTPException(422, "Liquid CHT requires constant coolant properties.")
        if keys["k"] not in values:
            raise HTTPException(422, "Supply thermal conductivity in the profile or the STEP part before applying it.")
        defaults = material_defaults(cfg)[part.role]
        missing_heat = {keys["rho"], keys["cp"]} - values.keys()
        if cfg.transient and missing_heat:
            raise HTTPException(422, "Enter density and specific heat before applying this profile to a transient STEP case.")
        return {
            "removed": removed, "retained": sorted(values.keys() - sampled.keys()),
            "missing": sorted(missing_heat),
            "part": tag, "T_ref_K": cfg.T_ref, "values": values,
            "assignment": {"profile_id": profile.id, "name": profile.name, "T_ref_K": cfg.T_ref,
                           "role": part.role, "values": sampled,
                           "varies_with_temperature": profile.varies_with_temperature},
            "changes": [{"field": LABELS.get(key, key), "unit": UNITS.get(key, EXTRAS.get(key)), "before": part.material.get(key, defaults.get(key)),
                         "after": value, "source": "Local material card"}
                        for key, value in sampled.items()],
        }
