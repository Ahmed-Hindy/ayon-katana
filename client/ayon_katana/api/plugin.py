"""Katana specific AYON/Pyblish plugin definitions."""

import os
from collections import defaultdict
from contextlib import suppress

import pyblish.api
from ayon_core.pipeline import (
    CreatedInstance,
    Creator,
    CreatorError,
    load,
    publish,
)
from Katana import NodegraphAPI

from . import instances

SETTINGS_CATEGORY = "katana"


class KatanaCreatorBase:
    """Share node-backed instance behavior across Katana creators."""

    @staticmethod
    def cache_instance_data(shared_data):
        """Index persisted markers once per collection, across all creators."""
        key = "katana_cached_instances"
        if key not in shared_data:
            cache = defaultdict(list)
            owners = defaultdict(list)
            for node, data in instances.iter_instances():
                creator = data.get("creator_identifier")
                if not creator:
                    continue
                cache[creator].append((node, data))
                if instance_id := data.get("instance_id"):
                    owners[instance_id].append(node.getName())
            shared_data[key] = cache, owners
        return shared_data[key]

    @staticmethod
    def create_instance_node(node_type, node_name, parent=None):
        """Create node representing instance.

        Args:
            node_type (str): Type of the node.
            node_name (str): Name of the new node.
            parent (NodegraphAPI.Node | None): Optional parent node. Defaults to
                the root node.

        Returns:
            (NodegraphAPI.Node): Newly created Katana instance node.
        """
        parent = parent or NodegraphAPI.GetRootNode()
        instance_node = NodegraphAPI.CreateNode(node_type, parent)
        instance_node.setName(node_name)
        return instance_node


class KatanaCreator(Creator, KatanaCreatorBase):
    """Base class for most of the Katana creator plugins."""

    settings_category = SETTINGS_CATEGORY
    node_type = "Group"

    def check_existing_product(self, product_name):
        """Validate that the product name is unique in the scene.

        Args:
            product_name (str): Product name to validate.

        Raises:
            CreatorError: A node-backed instance already uses the name.
        """
        for _node, instance_data in instances.iter_instances():
            if instance_data.get("productName") == product_name:
                raise CreatorError(
                    f"A Katana publish instance for {product_name!r} already exists."
                )

    def create(self, product_name, instance_data, pre_create_data):
        """Create and persist a node-backed publish instance."""
        self.check_existing_product(product_name)

        product_type = instance_data.get("productType") or self.product_base_type
        node_type = instance_data.pop("node_type", None)
        parent_node = instance_data.pop("parent_node", None)
        instance_node = None
        created_instance = None
        try:
            instance_node = self.create_instance_node(
                node_type or self.node_type,
                product_name,
                parent=parent_node,
            )
            created_instance = CreatedInstance(
                product_base_type=self.product_base_type,
                product_type=product_type,
                product_name=product_name,
                data=instance_data,
                creator=self,
            )
            created_instance["instance_node"] = instance_node.getName()
            self.apply_staging_dir(created_instance)
            created_instance.transient_data["node"] = instance_node
            self._add_instance_to_context(created_instance)
            instances.imprint(instance_node, created_instance.data_to_store())
            return created_instance
        except Exception:
            if created_instance is not None:
                with suppress(Exception):
                    self._remove_instance_from_context(created_instance)
            if instance_node is not None:
                with suppress(Exception):
                    instance_node.delete()
            raise

    def collect_instances(self):
        """Collect persisted node-backed instances into the create context."""
        cached_instances, owners = self.cache_instance_data(self.collection_shared_data)
        conflicts = {}
        for node, data in cached_instances.get(self.identifier, []):
            instance_id = data.get("instance_id")
            if instance_id and len(owners[instance_id]) > 1:
                conflicts[instance_id] = owners[instance_id]
                continue
            instance_data = dict(self.prepare_collected_instance_data(data))
            instance_data["instance_node"] = node.getName()
            created_instance = CreatedInstance.from_existing(instance_data, self)
            self.apply_staging_dir(created_instance)
            created_instance.transient_data["node"] = node
            self._add_instance_to_context(created_instance)
        if conflicts:
            names = "; ".join(", ".join(nodes) for nodes in conflicts.values())
            raise CreatorError(
                f"Duplicate AYON instance IDs on Katana nodes: {names}. "
                "Undo the copy or remove the duplicate instance nodes and "
                "create new instances in Publisher."
            )

    def prepare_collected_instance_data(self, instance_data):
        """Prepare persisted data before wrapping it in ``CreatedInstance``.

        Args:
            instance_data (dict): Raw data read from the Katana node.

        Returns:
            (dict): Data used for the collected AYON instance.
        """
        return instance_data

    def update_instances(self, update_list):
        """Apply creator-instance changes to their Katana nodes."""
        for created_inst, changes in update_list:
            instance_node = created_inst.transient_data.get("node")
            if instance_node is None:
                self._remove_instance_from_context(created_inst)
                continue

            try:
                instance_node.getName()
            except Exception:
                self._remove_instance_from_context(created_inst)
                continue

            if "productName" in changes.changed_keys:
                instance_node.setName(changes["productName"].new_value)
            created_inst["instance_node"] = instance_node.getName()
            instances.imprint(instance_node, created_inst.data_to_store())

    def remove_instances(self, instances):
        """Delete Katana nodes owned by removed creator instances."""
        for created_inst in instances:
            instance_node = created_inst.transient_data.get("node")
            if instance_node is not None:
                name = instance_node.getName()
                if NodegraphAPI.GetNode(name) is instance_node:
                    try:
                        instance_node.delete()
                    except RuntimeError as exc:
                        raise CreatorError(
                            f"Could not delete Katana instance {name!r}: {exc}"
                        ) from exc
                    if NodegraphAPI.GetNode(name) is instance_node:
                        raise CreatorError(
                            f"Katana did not delete instance {name!r}. "
                            "Check the node lock and try again."
                        )
            self._remove_instance_from_context(created_inst)


class KatanaLoader(load.LoaderPlugin):
    """Base class for Katana load plugins."""

    hosts = ["katana"]
    settings_category = SETTINGS_CATEGORY
    use_ayon_entity_uri = False

    @classmethod
    def filepath_from_context(cls, context):
        """Resolve a representation to a path or optional AYON entity URI."""
        if cls.use_ayon_entity_uri:
            from .usd import get_ayon_entity_uri_from_representation_context

            return get_ayon_entity_uri_from_representation_context(context)
        path = super().filepath_from_context(context)
        return os.path.normpath(path).replace("\\", "/")


class KatanaInstancePlugin(pyblish.api.InstancePlugin):
    """Base class for Katana instance publish plugins."""

    hosts = ["katana"]
    settings_category = SETTINGS_CATEGORY


class KatanaContextPlugin(pyblish.api.ContextPlugin):
    """Base class for Katana context publish plugins."""

    hosts = ["katana"]
    settings_category = SETTINGS_CATEGORY


class KatanaExtractorPlugin(publish.Extractor):
    """Base class for Katana extract plugins.

    Note:
        ``KatanaExtractorPlugin`` is a subclass of ``publish.Extractor``,
        which in turn is a subclass of ``pyblish.api.InstancePlugin``.
        If a context extractor is needed, it should incorporate the staging
        functionality provided by ``publish.Extractor``.
    """

    hosts = ["katana"]
    settings_category = SETTINGS_CATEGORY
