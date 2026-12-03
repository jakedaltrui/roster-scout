#!/usr/bin/env python3
"""Build dropdown sprites from the provisioned NCAA baseball logo archive."""

import argparse
import csv
import io
import json
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

from PIL import Image


def build_sheets(archive_path: Path, output_dir: Path) -> None:
    tile_size = 36
    columns = 16
    output_dir.mkdir(parents=True, exist_ok=True)
    sheets = {}
    with ZipFile(archive_path) as archive:
        manifest = list(csv.DictReader(archive.read("manifest.csv").decode("utf-8").splitlines()))
        for division in ("d1", "d2", "d3"):
            teams = [row for row in manifest if row["division"] == division]
            rows = (len(teams) + columns - 1) // columns
            sheet = Image.new("RGBA", (columns * tile_size, rows * tile_size))
            ids = []
            for slot, team in enumerate(teams):
                with Image.open(io.BytesIO(archive.read(team["file"]))) as source:
                    logo = source.convert("RGBA")
                    logo.thumbnail((tile_size, tile_size), Image.Resampling.LANCZOS)
                x = slot % columns * tile_size + (tile_size - logo.width) // 2
                y = slot // columns * tile_size + (tile_size - logo.height) // 2
                sheet.alpha_composite(logo, (x, y))
                ids.append(Path(team["file"]).stem)
            output = io.BytesIO()
            sheet.save(output, "WEBP", quality=72, method=6)
            payload = output.getvalue()
            version = sha256(payload).hexdigest()[:16]
            (output_dir / f"{division}-{version}.webp").write_bytes(payload)
            sheets[division] = {"version": version, "ids": ids}
    (output_dir / "manifest.json").write_text(
        json.dumps({"columns": columns, "sheets": sheets}, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    build_sheets(args.archive, Path(__file__).resolve().parents[1] / "static" / "logos" / "picker")
