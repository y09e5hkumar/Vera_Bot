"""Locate the challenge dataset whether it sits in ./dataset or in the official package folder."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATASET = next((p for p in [ROOT / "magicpin-ai-challenge" / "dataset", ROOT / "dataset"] if p.exists()), ROOT / "dataset")
EXPANDED = ROOT / "expanded"
