"""Build the manual installation archive from the integration alone."""
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

root = Path("custom_components/ecoflow_ocean2")
manifest = json.loads((root / "manifest.json").read_text())
assert manifest["domain"] == root.name
assert json.loads(Path("hacs.json").read_text())["name"] == manifest["name"]
files = ["__init__.py", "energy.py", "migration.py", "production_migration.py", "production_plan.py", "legacy_entities.py", "binary_sensor.py", "client.py", "config_flow.py", "const.py", "coordinator.py",
         "sensor.py", "manifest.json", "strings.json", "translations/de.json", "translations/en.json",
         "brand/icon.png"]
with ZipFile(f"ecoflow_ocean2-{manifest['version']}.zip", "w", ZIP_DEFLATED) as archive:
    archive.write("LICENSE")
    for name in files:
        path = root / name
        if path.suffix == ".png":
            archive.write(path)
            continue
        data = path.read_text()
        if path.suffix == ".json":
            json.loads(data)
        else:
            compile(data, str(path), "exec")
        archive.write(path)
