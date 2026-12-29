"""Exercise the local publish chain with AYON Core and Pyblish, outside Katana.

Run from the addon root with a prepared sibling ayon-core checkout in PowerShell.

    $env:PYTHONPATH = "$PWD/client;$PWD/../ayon-core/client"
    $test = "tests/core/local_outputs.py"
    uv --system-certs run --project ../ayon-core --no-sync `
        --with opencolorio==2.5.2 python $test

CI runs this separately from pytest so the offline suite needs no Core SDK.
"""

import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import pyblish.api
import PyOpenColorIO as ocio
from ayon_core.pipeline import PublishError
from ayon_core.pipeline.publish import PublishValidationError

# ruff: noqa: E402 -- Katana must be present before importing the host addon.
sys.modules["Katana"] = SimpleNamespace(
    NodegraphAPI=None, RenderingAPI=None, KatanaFile=None, Callbacks=None
)

from ayon_katana.api import compat, render
from ayon_katana.plugins.publish.collect_image import CollectImage
from ayon_katana.plugins.publish.collect_local_render_instances import (
    CollectLocalRenderInstances,
)
from ayon_katana.plugins.publish.collect_render import CollectRender
from ayon_katana.plugins.publish.collect_render_frame_range import (
    CollectRenderFrameRange,
)
from ayon_katana.plugins.publish.collect_render_settings import CollectRenderSettings
from ayon_katana.plugins.publish.collect_render_task_handles import CollectAssetHandles
from ayon_katana.plugins.publish.validate_output_target import ValidateOutputTarget


class Anatomy:
    """Map the test work root without accessing an AYON server."""

    @staticmethod
    def find_root_template_from_path(path):
        return True, path.replace(os.sep, "/").replace("/work", "{root[work]}")

    @staticmethod
    def fill_root(path):
        return path.replace("{root[work]}", "/work")


class LocalOutputs(unittest.TestCase):
    """Run source collectors and AOV splitting in publish order."""

    def setUp(self):
        environment = patch.dict(os.environ, OCIO="", AYON_HOST_NAME="katana")
        environment.start()
        self.addCleanup(environment.stop)
        self.context = pyblish.api.Context()
        self.creator = {
            "use_legacy_product_names_for_renders": False,
            "product_name_profiles": [{"template": "{product[type]}{Variant}<_{aov}>"}],
        }
        self.context.data.update(
            frameStart=1001,
            frameEnd=1100,
            handleStart=8,
            handleEnd=8,
            fps=24,
            anatomy=Anatomy(),
            currentFile="/work/test.katana",
            projectName="Test",
            projectEntity={"name": "Test", "code": "T"},
            hostName="katana",
            project_settings={"core": {"tools": {"creator": self.creator}}},
        )

    def source(self, kind, product_type=None):
        instance = self.context.create_instance(kind + "Main")
        instance.data.update(
            instance_node="Output",
            render_node="Render",
            productBaseType=kind,
            productType=product_type or kind,
            productName=instance.name,
            variant="Main",
            task="lighting",
            folderPath="/shot",
            folderEntity={"name": "shot", "folderType": "Shot"},
            taskEntity={
                "name": "lighting",
                "taskType": "Lighting",
                "attrib": {"handleStart": 2, "handleEnd": 3},
            },
            families=[kind, "katana." + kind],
            creator_attributes={"render_target": "local", "review": True},
        )
        return instance

    def collect(self, source, *collectors):
        self.assertLess(
            CollectLocalRenderInstances.order, pyblish.api.CollectorOrder + 0.49
        )
        for cls in sorted(
            (*collectors, CollectLocalRenderInstances), key=lambda c: c.order
        ):
            cls().process(source)
        self.assertFalse(source.data["integrate"])
        return list(self.context)[1:]

    def image(self, color="", product_type=None, single=True):
        node = SimpleNamespace(getName=lambda: "Output")
        settings = dict(
            output_path="/work/image.####.exr",
            file_format="exr",
            single_frame=single,
            frame=1050,
            colorspace=color,
        )
        with (
            patch.object(compat, "get_node", return_value=node),
            patch(
                "ayon_katana.plugins.publish.collect_image.read_image_write_settings",
                return_value=settings,
            ),
            patch.object(render, "get_project_frame_range", return_value=(1010, 1014)),
            patch.object(render, "get_project_frame_step", return_value=2),
        ):
            (child,) = self.collect(self.source("image", product_type), CollectImage)
        return child.data

    def test_still_timing(self):
        data = self.image()
        rep = data["representations"][0]
        for record in (data, rep):
            self.assertEqual((record["frameStart"], record["frameEnd"]), (1050, 1050))
        self.assertEqual((data["handleStart"], data["handleEnd"]), (0, 0))

    def test_image_identity(self):
        data = self.image()
        self.assertEqual(data["productBaseType"], "image")
        self.assertEqual(data["productType"], "image")
        self.assertEqual(data["productName"], "imageMain")
        self.assertEqual(data["families"], ["image.local.katana", "review"])

    def test_custom_image_type_and_sequence(self):
        data = self.image(product_type="plate", single=False)
        self.assertEqual(data["productBaseType"], "image")
        self.assertEqual(data["productType"], "plate")
        self.assertEqual(data["productName"], "plateMain")
        rep = data["representations"][0]
        self.assertEqual(
            rep["files"], ["image.1010.exr", "image.1012.exr", "image.1014.exr"]
        )
        self.assertEqual((rep["frameStart"], rep["frameEnd"]), (1010, 1014))
        self.assertIn("review", rep["tags"])

    def test_legacy_naming(self):
        self.creator["use_legacy_product_names_for_renders"] = True
        self.assertEqual(self.image()["productName"], "imageMain")

    def test_explicit_color_without_config(self):
        with self.assertRaisesRegex(PublishError, "ACEScg.*OCIO"):
            self.image("ACEScg")

    def test_explicit_color_with_config(self):
        """An explicit space works without a scene_linear role."""
        with TemporaryDirectory() as directory:
            config = Path(directory) / "valid.ocio"
            profile = ocio.Config.CreateRaw()
            profile.addColorSpace(ocio.ColorSpace(name="ACEScg"))
            profile.validate()
            self.assertFalse(profile.hasRole("scene_linear"))
            config.write_text(profile.serialize(), encoding="utf-8")
            os.environ["OCIO"] = str(config)
            data = self.image("ACEScg")
            color = data["representations"][0]["colorspaceData"]
            self.assertEqual(color["colorspace"], "ACEScg")
            self.assertEqual(color["config"]["path"], str(config))

    def test_explicit_color_rejects_invalid_config(self):
        with TemporaryDirectory() as directory:
            for name, content in (("empty", ""), ("malformed", "invalid ocio")):
                with self.subTest(name=name):
                    config = Path(directory) / f"{name}.ocio"
                    config.write_text(content, encoding="utf-8")
                    os.environ["OCIO"] = str(config)
                    with self.assertRaisesRegex(PublishError, "Output.*OCIO") as error:
                        self.image("ACEScg")
                    self.assertIn(str(config), str(error.exception))

    def test_render_handles(self):
        self.check_render(True)

    def test_render_without_handles(self):
        self.check_render(False)

    def test_disabled_handle_collector(self):
        self.check_render(False, collect_handles=False)

    def check_render(self, handles, collect_handles=True):
        source = self.source("render")
        source.data["publish_attributes"] = {
            "CollectAssetHandles": {"use_handles": handles}
        }
        settings = render.RenderSettingsValues("dl", "/root/camera", "HD")
        resolution = render.RenderResolution("HD", 1920, 1080, 1.0)
        outputs = [
            render.RenderOutputDefinition(
                name, name, f"/work/{name}.####.exr", "exr", name, True
            )
            for name in ("beauty", "Z")
        ]
        end = 1040 if handles else 1031
        bounds = SimpleNamespace(start=1030, end=end, step=1, source="render")
        collectors = [CollectRenderFrameRange, CollectRender, CollectRenderSettings]
        if collect_handles:
            collectors.append(CollectAssetHandles)
        with (
            patch.object(compat, "get_node", return_value=object()),
            patch.object(render, "get_render_frame_range", return_value=bounds),
            patch.object(render, "get_output_definitions", return_value=outputs),
            patch.object(
                render, "get_effective_render_settings", return_value=settings
            ),
            patch.object(render, "get_resolution", return_value=resolution),
        ):
            beauty, depth = self.collect(source, *collectors)
        for child in (beauty, depth):
            data = child.data
            rep = data["representations"][0]
            self.assertEqual((rep["frameStart"], rep["frameEnd"]), (1030, end))
            self.assertEqual(
                (data["frameStart"], data["frameEnd"]),
                (1032, 1037) if handles else (1030, end),
            )
            self.assertEqual(
                (data["handleStart"], data["handleEnd"]), (2, 3) if handles else (0, 0)
            )
            self.assertEqual(
                os.path.normpath(rep["stagingDir"]), os.path.normpath("/work")
            )
            self.assertEqual("review" in rep["tags"], child is beauty)
            self.assertIn("render.local.katana", data["families"])
            self.assertEqual(
                data["publish_attributes"], source.data["publish_attributes"]
            )

    def test_existing_frames_preflight(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "image.exr"
            path.touch()
            for kind in ("image", "render"):
                source = self.source(kind)
                source.data["farm"] = False
                source.data["expectedFiles"] = [
                    {"beauty": [str(path)], "depth": [str(path) + ".missing"]}
                ]
                validator = ValidateOutputTarget()
                validator.process(source)
                source.data["creator_attributes"]["render_target"] = "local_no_render"
                with self.assertRaises(PublishValidationError) as caught:
                    validator.process(source)
                self.assertIn("beauty", caught.exception.detail)
                self.assertIn("depth", caught.exception.detail)
            path.write_bytes(b"decode is checked during extraction")
            source.data["expectedFiles"] = [{"": [str(path)]}]
            validator.process(source)

    def test_farm_requires_active_matching_submitter(self):
        class Submitter(pyblish.api.InstancePlugin):
            katana_farm_submitter = True
            families = ["katana.render"]
            targets = ["default"]

        source = self.source("render")
        source.data["farm"] = True
        plugins = []
        self.context.data["create_context"] = SimpleNamespace(publish_plugins=plugins)
        validator = ValidateOutputTarget()
        with self.assertRaises(PublishValidationError):
            validator.process(source)
        plugins.append(Submitter)
        validator.process(source)
        for attr, value in (
            ("active", False),
            ("enabled", False),
            ("families", ["katana.image"]),
            ("targets", ["other_target"]),
        ):
            with (
                patch.object(Submitter, attr, value, create=True),
                self.assertRaises(PublishValidationError),
            ):
                validator.process(source)

    def test_farm_skips_local_split(self):
        source = self.source("render")
        source.data["farm"] = True
        CollectLocalRenderInstances().process(source)
        self.assertEqual(len(self.context), 1)
        self.assertNotIn("integrate", source.data)


if __name__ == "__main__":
    unittest.main()
