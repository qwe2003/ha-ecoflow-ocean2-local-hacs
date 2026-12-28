"""Validate the local HACS layout and the generated installation archive."""
import argparse
import json
from pathlib import Path, PurePosixPath
import re
from zipfile import ZipFile


def validate(root):
    component = root / "custom_components" / "ecoflow_ocean2"
    manifest = json.loads((component / "manifest.json").read_text())
    hacs = json.loads((root / "hacs.json").read_text())
    if manifest["domain"] != component.name or hacs["name"] != manifest["name"]:
        raise ValueError("Integration and HACS metadata disagree")
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:a\d+|b\d+|rc\d+)?", manifest["version"]):
        raise ValueError("Invalid release version")
    for key in ("config_flow", "iot_class", "codeowners", "documentation"):
        if not manifest.get(key):
            raise ValueError(f"Missing manifest field {key}")
    archive_path = root / f"ecoflow_ocean2-{manifest['version']}.zip"
    files = {path.relative_to(root).as_posix(): path.read_bytes()
             for path in component.rglob("*")
             if path.is_file() and "__pycache__" not in path.parts and path.suffix in {".py", ".json", ".png"}}
    files["LICENSE"] = (root / "LICENSE").read_bytes()
    with ZipFile(archive_path) as archive:
        names = [entry.filename for entry in archive.infolist() if not entry.is_dir()]
        if len(names) != len(set(names)) or set(names) != set(files):
            raise ValueError("Archive inventory differs from component files")
        if any(PurePosixPath(name).is_absolute() or ".." in PurePosixPath(name).parts for name in names):
            raise ValueError("Unsafe archive path")
        for name in names:
            if archive.read(name) != files[name]:
                raise ValueError(f"Archive differs from source: {name}")
    return {"version": manifest["version"], "files": len(files)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    print(json.dumps(validate(args.root), indent=2))
