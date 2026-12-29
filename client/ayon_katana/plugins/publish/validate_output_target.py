"""Check output availability before any extraction or workfile save."""

from pathlib import Path

import pyblish.api
import pyblish.logic
from ayon_core.pipeline.publish import PublishValidationError

from ayon_katana.api import plugin


class ValidateOutputTarget(plugin.KatanaInstancePlugin):
    """Require usable existing frames or a matching farm submitter."""

    label = "Validate Katana Output Target"
    order = pyblish.api.ValidatorOrder
    families = ["katana.render", "katana.image"]

    def process(self, instance):
        """Validate the collected target without launching a batch."""
        if instance.data["farm"]:
            self._validate_farm(instance)
            return
        attributes = instance.data.get("creator_attributes") or {}
        if attributes.get("render_target") != "local_no_render":
            return

        problems = []
        for aov, files in instance.data["expectedFiles"][0].items():
            missing = []
            for filename in files:
                path = Path(filename)
                try:
                    if path.is_file() and path.stat().st_size:
                        continue
                except OSError:
                    pass
                missing.append(filename)
            if missing:
                problems.append(
                    f"{aov or 'Output'} ({len(missing)} invalid)\n"
                    + "\n".join(missing[:5])
                )
        if problems:
            raise PublishValidationError(
                "Existing Katana frames are missing, empty or inaccessible.",
                detail="\n\n".join(problems),
            )

    @staticmethod
    def _validate_farm(instance):
        """Use the publisher's discovered plugins, including studio submitters."""
        create_context = instance.context.data.get("create_context")
        if create_context is None:
            from ayon_core.pipeline.publish.lib import publish_plugins_discover

            plugins = publish_plugins_discover().plugins
        else:
            plugins = create_context.publish_plugins

        targets = [*pyblish.logic.registered_targets(), "default"]
        candidates = pyblish.logic.plugins_by_targets(plugins, targets)
        for submitter in pyblish.logic.plugins_by_instance(candidates, instance):
            if (
                getattr(submitter, "katana_farm_submitter", False)
                and submitter.active
                and getattr(submitter, "enabled", True)
            ):
                return
        raise PublishValidationError(
            "No enabled Katana farm submitter matches this output. "
            "Enable a farm submitter or choose a local render target."
        )
