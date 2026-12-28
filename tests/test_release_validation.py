import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

SPEC = importlib.util.spec_from_file_location(
    "validate_release", Path(__file__).resolve().parents[1] / "validate_release.py"
)
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


class ReleaseValidationTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        component = self.root / "custom_components/ecoflow_ocean2"
        component.mkdir(parents=True)
        manifest = {"domain": "ecoflow_ocean2", "name": "Test", "version": "1.0.0a1",
                    "config_flow": True, "iot_class": "local_polling",
                    "codeowners": ["@test"], "documentation": "https://example.com"}
        (component / "manifest.json").write_text(json.dumps(manifest))
        (component / "__init__.py").write_text("# test\n")
        (self.root / "hacs.json").write_text('{"name": "Test"}')
        (self.root / "LICENSE").write_text("Test license")
        self.archive = self.root / "ecoflow_ocean2-1.0.0a1.zip"
        with ZipFile(self.archive, "w") as archive:
            archive.write(self.root / "LICENSE", "LICENSE")
            for path in component.iterdir():
                archive.write(path, path.relative_to(self.root).as_posix())
        self.component = component

    def test_valid(self):
        self.assertEqual(release.validate(self.root)["files"], 3)

    def test_changed_source_rejected(self):
        (self.component / "__init__.py").write_text("# changed\n")
        with self.assertRaises(ValueError):
            release.validate(self.root)

    def test_extra_archive_member_rejected(self):
        with ZipFile(self.archive, "a") as archive:
            archive.writestr("../outside", "bad")
        with self.assertRaises(ValueError):
            release.validate(self.root)
