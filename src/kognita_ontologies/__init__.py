"""Ontology packs for Kognos. The packs are data; nothing here needs a dependency."""
import json
from importlib.resources import files


def load(name):
    return json.loads((files(__package__) / "packs" / f"{name}.json").read_text(encoding="utf-8"))


def agov():
    return load("kognita-agov-ontology")


def pwm_full():
    return load("kognita-pwm-full-ontology")
