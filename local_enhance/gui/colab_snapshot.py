"""Filter local-only metadata out of Colab calculation inputs."""
from copy import deepcopy

from optimizer.cad_setup import CadPart
from optimizer.config import DEFAULTS

SNAPSHOTS = ("config-snapshot.json", "conditions.json", "materials-snapshot.json")


def freeze_config(raw: dict) -> dict:
    # Material supplements are already resolved into numeric fields. Do not send
    # profile IDs, connection details or other workbench-only extensions.
    config = {key: deepcopy(value) for key, value in raw.items() if key in DEFAULTS or key in ("name", "cad")}
    if config.get("cad"):
        for part in config["cad"]["parts"].values():
            for key in part.keys() - CadPart.model_fields.keys():
                del part[key]
    return config
