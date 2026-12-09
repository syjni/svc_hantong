from importlib.resources import files

import yaml


def load_rules(resource: str) -> object:
    return yaml.safe_load(files("rules").joinpath(resource).read_text(encoding="utf-8"))


def compact(text: str) -> str:
    return "".join(text.casefold().split())
