"""Draws every documentation diagram as an SVG file in docs/images.

Edit the diagram in system.py, workflows.py or schema.py, then run from the repository root:

    python3 docs/images/source/build.py

It needs Python 3 only, no packages.
"""

import pathlib

import schema
import system
import workflows

OUT = pathlib.Path(__file__).resolve().parent.parent


def main():
    diagrams = {**system.DIAGRAMS, **workflows.DIAGRAMS, **schema.DIAGRAMS}
    for name, drawing in diagrams.items():
        (OUT / f"{name}.svg").write_text(drawing(), encoding="utf-8")
    print(f"wrote {len(diagrams)} diagrams to {OUT}")


if __name__ == "__main__":
    main()
