"""Native scene ownership checks for the disposable acceptance process."""

from pathlib import Path
from unittest.mock import patch

import pyblish.api
from ayon_core.pipeline.create import (
    CreateContext,
    CreatorsCollectionFailed,
    CreatorsRemoveFailed,
)
from ayon_core.pipeline.publish import PublishError
from Katana import KatanaFile, NodegraphAPI, Utils

from ayon_katana.api import compat, containers, instances, render, workio
from ayon_katana.plugins.publish.collect_nodegraph import CollectNodegraph
from ayon_katana.plugins.publish.extract_nodegraph import ExtractNodegraph
from ayon_katana.plugins.publish.validate_nodegraph import ValidateNodegraph


def _check_render_step(context, output: Path, renderer: str) -> None:
    """Exercise both normal creation and rollback after graph configuration."""
    step = NodegraphAPI.GetRootNode().getParameter("timeIncrement")
    step.setValue(2, 0.0)
    options = {
        "use_selection": False,
        "renderer": renderer,
        "render_target": "local_no_render",
        "output_path": (output / "safety.####.exr").as_posix(),
    }
    identifier = "io.ayon.creators.katana.render"
    created = context.create(identifier, "Safety", pre_create_data=options)
    group = created.transient_data["node"]
    primitive = NodegraphAPI.CreateNode("PrimitiveCreate", NodegraphAPI.GetRootNode())
    primitive.getOutputPort("out").connect(group.getInputPort("in"))
    node = render.get_render_node(group)
    assert render.get_render_frame_range(node).step == 2

    def fail_after_setup(failed_group, _path):
        """Let deferred Render callbacks see valid inputs before rollback."""
        primitive.getOutputPort("out").connect(failed_group.getInputPort("in"))
        Utils.EventModule.ProcessAllEvents()
        raise RuntimeError("injected")

    step.setValue(3, 0.0)
    with patch.object(render, "set_output_path", fail_after_setup):
        try:
            context.create(identifier, "Failure", pre_create_data=options)
        except RuntimeError as exc:
            assert str(exc) == "injected"
        else:
            raise AssertionError("Expected render creation to fail")
    assert render.get_render_frame_range(node).step == 3
    context.remove_instances([created])
    primitive.delete()


def exercise_scene_safety(host, output: Path, result: dict) -> None:
    """Check graph ownership, round-trip identity and locked-node removal."""
    workio.new_workfile()
    context = CreateContext(host, headless=True)
    renderers = render.get_registered_renderers()
    if renderers:
        _check_render_step(context, output, renderers[0])
        result["checks"].append("render creation and rollback preserve frame step")
    else:
        result["coverage_gaps"].append("No renderer for the timeline safety check.")

    root = NodegraphAPI.GetRootNode()
    source = NodegraphAPI.CreateNode("Group", root)
    source.addOutputPort("out")
    original_name = source.getName()
    compat.set_selected_nodes([source])
    entry = context.create("io.ayon.creators.katana.nodegraph", "Safety")
    source.setName("RenamedSafetyGroup")
    replacement = NodegraphAPI.CreateNode("Group", root)
    replacement.setName(original_name)
    replacement.addOutputPort("out")
    assert replacement.getName() == original_name

    marker = entry.transient_data["node"]
    exported = (output / "marker.katana").as_posix()
    KatanaFile.Export(exported, [marker])
    (duplicate,) = compat.import_katana_file(exported, parent_node=root)
    try:
        CreateContext(host, headless=True)
    except CreatorsCollectionFailed as exc:
        details = str(exc.failed_info)
        assert "Duplicate AYON instance IDs" in details
        assert marker.getName() in details and duplicate.getName() in details
    else:
        raise AssertionError("Core silently accepted a duplicate instance ID")
    assert duplicate.delete()
    result["checks"].append("duplicate instance ID reports both native nodes")

    container = containers.containerise(
        "Safety", "live", {"representation": {"id": "live-safety"}}
    )
    managed = containers.get_managed_group(container)
    (copy,) = compat.import_katana_file(exported, parent_node=managed)
    assert instances.read(copy)["instance_id"] == entry.id
    marker.setParent(containers.get_user_group(container))
    owners = [
        node
        for node, data in instances.iter_instances()
        if data["instance_id"] == entry.id
    ]
    assert owners == [marker]
    result["checks"].append("USER instance visible, imported managed copy excluded")

    path = str(output / "scene-safety.katana")
    workio.save_workfile(path)
    workio.new_workfile()
    workio.open_workfile(path)
    fresh = CreateContext(host, headless=True)
    restored = fresh.get_instance_by_id(entry.id)
    item = pyblish.api.Context().create_instance("Safety")
    item.data.update(restored.data_to_store())
    CollectNodegraph().process(item)
    ValidateNodegraph().process(item)
    assert item.data["nodegraph_node"] == "RenamedSafetyGroup"
    result["checks"].append("renamed source survives name reuse and native reload")

    # A graph change between validation and extraction must fail closed.
    original = compat.get_node("RenamedSafetyGroup")
    assert original.delete()
    replacement = NodegraphAPI.CreateNode("Group", NodegraphAPI.GetRootNode())
    replacement.setName("RenamedSafetyGroup")
    replacement.addOutputPort("out")
    extractor = ExtractNodegraph()
    extractor.staging_dir = lambda _instance: str(output)
    try:
        extractor.process(item)
    except PublishError as exc:
        assert "no longer exists" in str(exc)
    else:
        raise AssertionError("Extractor published a same-name replacement")
    result["checks"].append("extraction rejects a replaced source after validation")

    marker = restored.transient_data["node"]
    marker.setLocked(True)
    try:
        fresh.remove_instances([restored])
    except CreatorsRemoveFailed:
        assert fresh.get_instance_by_id(restored.id) is restored
        assert compat.get_node(marker.getName()) is marker
    else:
        raise AssertionError("Locked instance disappeared from Publisher")
    marker.setLocked(False)
    fresh.remove_instances([restored])
    assert fresh.get_instance_by_id(restored.id) is None
    result["checks"].append("locked instance retained until successful removal")
