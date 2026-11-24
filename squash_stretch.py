"""Squash & Stretch Rigging Tool for Autodesk Maya.

Automates modular, volume-preserving squash and stretch setups across any
character rig or joint chain. Fully cycle-free, topology-agnostic, and
multi-character compatible. Includes bidirectional blendshape drivers and
JSON preset management.

Author: Alfredo M.
Course: Programming for Animators - Research Project 1
Environment: Maya 2027 / Python 3
"""

import json
import math
import pathlib
import re
from typing import Dict, List, Optional, Tuple
import maya.cmds as cmds


# -----------------------------------------------------------------------------
# Metadata & Directory Constants
# -----------------------------------------------------------------------------
META_NODE_TYPE = "network"
META_TAG_ATTR = "isSquashStretchMeta"
META_TARGET_ATTR = "ssTargetJoints"
META_NODES_ATTR = "ssCreatedNodes"
META_CTRL_ATTR = "ctrlForAttrs"
PRESETS_DIR = pathlib.Path(__file__).parent / "presets"


def _ensure_plugin(plugin_name: str = "matrixNodes") -> None:
    """Ensure required Maya plugins are loaded (e.g. matrixNodes)."""
    if not cmds.pluginInfo(plugin_name, query=True, loaded=True):
        try:
            cmds.loadPlugin(plugin_name)
        except Exception as err:
            cmds.warning(f"Failed to load plugin {plugin_name}: {err}")


def _create_node(node_type: str, name: str) -> str:
    """Create a Maya node, preferring Maya 2027+ short types (addDL, multDL) with fallback."""
    aliases = {
        "addDoubleLinear": "addDL",
        "multDoubleLinear": "multDL",
    }
    target_type = aliases.get(node_type, node_type)
    try:
        return cmds.createNode(target_type, name=name)
    except Exception:
        return cmds.createNode(node_type, name=name)


def calculate_distance(node_a: str, node_b: str) -> float:
    """Calculate the Euclidean distance between two nodes in world space."""
    pos_a = cmds.xform(node_a, query=True, worldSpace=True, translation=True)
    pos_b = cmds.xform(node_b, query=True, worldSpace=True, translation=True)
    return math.sqrt(
        (pos_a[0] - pos_b[0]) ** 2
        + (pos_a[1] - pos_b[1]) ** 2
        + (pos_a[2] - pos_b[2]) ** 2
    )


def add_animator_attributes(ctrl: str) -> None:
    """Add user-facing squash & stretch control attributes to a rig controller."""
    if not cmds.attributeQuery("squashStretchDivider", node=ctrl, exists=True):
        cmds.addAttr(
            ctrl,
            longName="squashStretchDivider",
            niceName="--- S & S ---",
            attributeType="enum",
            enumName="------",
            keyable=False,
        )
        cmds.setAttr(f"{ctrl}.squashStretchDivider", channelBox=True)

    attrs = [
        ("squashStretch", "Squash & Stretch", "float", 0.0, 1.0, 1.0),
        ("volumeFactor", "Volume Factor", "float", 0.0, 5.0, 1.0),
        ("minSquash", "Min Squash Limit", "float", 0.01, 1.0, 0.2),
        ("maxStretch", "Max Stretch Limit", "float", 1.0, 10.0, 3.0),
        ("stretchOffset", "Stretch Offset", "float", -5.0, 5.0, 0.0),
        ("squashBS_mult", "Squash BS Multiplier", "float", 0.0, 10.0, 1.0),
        ("stretchBS_mult", "Stretch BS Multiplier", "float", 0.0, 10.0, 1.0),
    ]

    for long_n, nice_n, attr_type, min_v, max_v, def_v in attrs:
        if not cmds.attributeQuery(long_n, node=ctrl, exists=True):
            kwargs = {
                "longName": long_n,
                "niceName": nice_n,
                "attributeType": attr_type,
                "defaultValue": def_v,
                "keyable": True,
            }
            if min_v is not None:
                kwargs["minValue"] = min_v
            if max_v is not None:
                kwargs["maxValue"] = max_v
            cmds.addAttr(ctrl, **kwargs)


# -----------------------------------------------------------------------------
# Core Node Network Construction
# -----------------------------------------------------------------------------
def build_squash_stretch(
    start_driver: str,
    end_driver: str,
    target_joints: List[str],
    ctrl_for_attrs: Optional[str] = None,
    primary_axis: str = "Y",
    prefix: str = "ss",
    rest_length: Optional[float] = None,
) -> dict:
    """Build a cycle-free, volume-preserving squash and stretch node network.

    Parameters
    ----------
    start_driver : str
        The root transform/joint/locator defining the origin of the distance.
    end_driver : str
        The tip/handle transform/joint/locator defining the stretch distance.
    target_joints : list of str
        The joints or transforms whose scales will be modulated by the system.
    ctrl_for_attrs : str, optional
        The controller where animator attributes will be placed (defaults to end_driver).
    primary_axis : str
        The primary axis of bone stretch ('X', 'Y', or 'Z'). Default is 'Y'.
    prefix : str
        Prefix for naming created utility nodes.
    rest_length : float, optional
        Pre-calculated rest distance. If None, measured automatically.

    Returns
    -------
    dict
        Dictionary containing references to created nodes and metadata.
    """
    _ensure_plugin("matrixNodes")
    primary_axis = primary_axis.upper()
    if primary_axis not in ("X", "Y", "Z"):
        raise ValueError(f"Primary axis must be 'X', 'Y', or 'Z', got: {primary_axis}")

    if not cmds.objExists(start_driver):
        raise ValueError(f"Start driver does not exist: {start_driver}")
    if not cmds.objExists(end_driver):
        raise ValueError(f"End driver does not exist: {end_driver}")
    for jnt in target_joints:
        if not cmds.objExists(jnt):
            raise ValueError(f"Target joint does not exist: {jnt}")

    ctrl = ctrl_for_attrs or end_driver
    add_animator_attributes(ctrl)

    # Calculate rest distance
    measured_rest = calculate_distance(start_driver, end_driver)
    if rest_length is None or rest_length <= 0.0001:
        rest_length = measured_rest
    if rest_length <= 0.0001:
        rest_length = 1.0  # Guard against division by zero

    cmds.undoInfo(openChunk=True, chunkName=f"Build_SquashStretch_{prefix}")
    created_nodes = []

    try:
        # 1. World Matrix Decomposition to avoid cyclic scene graph dependencies
        start_decomp = cmds.createNode("decomposeMatrix", name=f"{prefix}_start_decompMatrix")
        end_decomp = cmds.createNode("decomposeMatrix", name=f"{prefix}_end_decompMatrix")
        created_nodes.extend([start_decomp, end_decomp])

        cmds.connectAttr(f"{start_driver}.worldMatrix[0]", f"{start_decomp}.inputMatrix", force=True)
        cmds.connectAttr(f"{end_driver}.worldMatrix[0]", f"{end_decomp}.inputMatrix", force=True)

        # 2. Distance Between Node
        dist_node = cmds.createNode("distanceBetween", name=f"{prefix}_distBetween")
        created_nodes.append(dist_node)
        cmds.connectAttr(f"{start_decomp}.outputTranslate", f"{dist_node}.point1", force=True)
        cmds.connectAttr(f"{end_decomp}.outputTranslate", f"{dist_node}.point2", force=True)

        # Optional user stretch offset addition
        add_offset_node = _create_node("addDoubleLinear", name=f"{prefix}_addOffset_ADL")
        created_nodes.append(add_offset_node)
        cmds.connectAttr(f"{dist_node}.distance", f"{add_offset_node}.input1", force=True)
        cmds.connectAttr(f"{ctrl}.stretchOffset", f"{add_offset_node}.input2", force=True)

        # 3. Ratio Calculation (Current Distance / Rest Length)
        ratio_md = cmds.createNode("multiplyDivide", name=f"{prefix}_ratio_MD")
        created_nodes.append(ratio_md)
        cmds.setAttr(f"{ratio_md}.operation", 2)  # Divide
        cmds.connectAttr(f"{add_offset_node}.output", f"{ratio_md}.input1X", force=True)
        cmds.setAttr(f"{ratio_md}.input2X", rest_length)

        # 4. Clamping (Clamp stretch ratio between minSquash and maxStretch)
        clamp_node = cmds.createNode("clamp", name=f"{prefix}_stretch_clamp")
        created_nodes.append(clamp_node)
        cmds.connectAttr(f"{ctrl}.minSquash", f"{clamp_node}.minR", force=True)
        cmds.connectAttr(f"{ctrl}.maxStretch", f"{clamp_node}.maxR", force=True)
        cmds.connectAttr(f"{ratio_md}.outputX", f"{clamp_node}.inputR", force=True)

        # 5. Volume Preservation Math: S_secondary = S ^ (-0.5 * volumeFactor)
        # 5a. Exponent multiplier: -0.5 * volumeFactor
        exp_mdl = _create_node("multDoubleLinear", name=f"{prefix}_volumeExp_MDL")
        created_nodes.append(exp_mdl)
        cmds.connectAttr(f"{ctrl}.volumeFactor", f"{exp_mdl}.input1", force=True)
        cmds.setAttr(f"{exp_mdl}.input2", -0.5)

        # 5b. Power node: clamp.outputR ^ exp_mdl.output
        volume_pow_md = cmds.createNode("multiplyDivide", name=f"{prefix}_volumePow_MD")
        created_nodes.append(volume_pow_md)
        cmds.setAttr(f"{volume_pow_md}.operation", 3)  # Power
        cmds.connectAttr(f"{clamp_node}.outputR", f"{volume_pow_md}.input1X", force=True)
        cmds.connectAttr(f"{exp_mdl}.output", f"{volume_pow_md}.input2X", force=True)

        # 6. Master Blend Colors (Blends between normal 1.0 scale and squash/stretch scale)
        scale_blend = cmds.createNode("blendColors", name=f"{prefix}_scale_blendColors")
        created_nodes.append(scale_blend)
        cmds.connectAttr(f"{ctrl}.squashStretch", f"{scale_blend}.blender", force=True)

        # Default rest scale = (1.0, 1.0, 1.0)
        cmds.setAttr(f"{scale_blend}.color2R", 1.0)
        cmds.setAttr(f"{scale_blend}.color2G", 1.0)
        cmds.setAttr(f"{scale_blend}.color2B", 1.0)

        # Map axes based on primary axis
        # Primary axis gets clamp_node.outputR
        # Secondary axes get volume_pow_md.outputX
        if primary_axis == "X":
            cmds.connectAttr(f"{clamp_node}.outputR", f"{scale_blend}.color1R", force=True)
            cmds.connectAttr(f"{volume_pow_md}.outputX", f"{scale_blend}.color1G", force=True)
            cmds.connectAttr(f"{volume_pow_md}.outputX", f"{scale_blend}.color1B", force=True)
        elif primary_axis == "Y":
            cmds.connectAttr(f"{volume_pow_md}.outputX", f"{scale_blend}.color1R", force=True)
            cmds.connectAttr(f"{clamp_node}.outputR", f"{scale_blend}.color1G", force=True)
            cmds.connectAttr(f"{volume_pow_md}.outputX", f"{scale_blend}.color1B", force=True)
        elif primary_axis == "Z":
            cmds.connectAttr(f"{volume_pow_md}.outputX", f"{scale_blend}.color1R", force=True)
            cmds.connectAttr(f"{volume_pow_md}.outputX", f"{scale_blend}.color1G", force=True)
            cmds.connectAttr(f"{clamp_node}.outputR", f"{scale_blend}.color1B", force=True)

        # 7. Connect to target joints
        for jnt in target_joints:
            cmds.connectAttr(f"{scale_blend}.outputR", f"{jnt}.scaleX", force=True)
            cmds.connectAttr(f"{scale_blend}.outputG", f"{jnt}.scaleY", force=True)
            cmds.connectAttr(f"{scale_blend}.outputB", f"{jnt}.scaleZ", force=True)

        # 8. Tagging Meta Node for clean tracking and removal
        meta_node = cmds.createNode(META_NODE_TYPE, name=f"{prefix}_SS_Meta")
        cmds.addAttr(meta_node, longName=META_TAG_ATTR, attributeType="bool", defaultValue=True)
        cmds.addAttr(meta_node, longName=META_TARGET_ATTR, dataType="string")
        cmds.addAttr(meta_node, longName=META_NODES_ATTR, dataType="string")
        cmds.addAttr(meta_node, longName=META_CTRL_ATTR, dataType="string")
        cmds.addAttr(meta_node, longName="restLength", attributeType="float", defaultValue=rest_length)
        cmds.addAttr(meta_node, longName="primaryAxis", dataType="string")

        cmds.setAttr(f"{meta_node}.{META_TARGET_ATTR}", ",".join(target_joints), type="string")
        cmds.setAttr(f"{meta_node}.{META_NODES_ATTR}", ",".join(created_nodes), type="string")
        cmds.setAttr(f"{meta_node}.{META_CTRL_ATTR}", ctrl, type="string")
        cmds.setAttr(f"{meta_node}.primaryAxis", primary_axis, type="string")

        # Connect meta node to controller
        if not cmds.attributeQuery("ssMetaNode", node=ctrl, exists=True):
            cmds.addAttr(ctrl, longName="ssMetaNode", attributeType="message")
        cmds.connectAttr(f"{meta_node}.message", f"{ctrl}.ssMetaNode", force=True)

        result = {
            "meta_node": meta_node,
            "controller": ctrl,
            "target_joints": target_joints,
            "rest_length": rest_length,
            "primary_axis": primary_axis,
            "created_nodes": created_nodes,
            "ratio_node": ratio_md,
            "clamp_node": clamp_node,
            "scale_blend": scale_blend,
        }
        return result

    finally:
        cmds.undoInfo(closeChunk=True)


def build_rubber_limb(
    start_driver: str,
    mid_driver: str,
    end_driver: str,
    upper_joints: List[str],
    lower_joints: List[str],
    ctrl_for_upper_attrs: Optional[str] = None,
    ctrl_for_lower_attrs: Optional[str] = None,
    primary_axis: str = "X",
    prefix: str = "rubber_limb",
) -> dict:
    """Build a 2-segment rubber-hose limb with independent volume preservation.

    Enables cartoon/rubber elbow bending where moving the mid/elbow controller
    stretches and squashes both the upper limb and lower limb independently,
    each with its own volume preservation math (V = 1.0).

    Parameters
    ----------
    start_driver : str
        Shoulder/hip controller or root transform.
    mid_driver : str
        Elbow/knee controller driving the rubber bend.
    end_driver : str
        Wrist/foot controller driving the tip.
    upper_joints : list of str
        Joints in the upper segment (e.g. shoulder/bicep).
    lower_joints : list of str
        Joints in the lower segment (e.g. elbow/forearm).
    ctrl_for_upper_attrs : str, optional
        Controller where upper segment animator attributes reside (defaults to mid_driver).
    ctrl_for_lower_attrs : str, optional
        Controller where lower segment animator attributes reside (defaults to end_driver).
    primary_axis : str
        Stretch axis ('X', 'Y', or 'Z'). Default 'X'.
    prefix : str
        Naming prefix.

    Returns
    -------
    dict
        References to both segment setups and master meta node.
    """
    cmds.undoInfo(openChunk=True, chunkName=f"Build_RubberLimb_{prefix}")
    try:
        # Segment 1: Upper Limb (Start to Mid)
        upper_ctrl = ctrl_for_upper_attrs or mid_driver
        res_upper = build_squash_stretch(
            start_driver=start_driver,
            end_driver=mid_driver,
            target_joints=upper_joints,
            ctrl_for_attrs=upper_ctrl,
            primary_axis=primary_axis,
            prefix=f"{prefix}_upper",
        )

        # Segment 2: Lower Limb (Mid to End)
        lower_ctrl = ctrl_for_lower_attrs or end_driver
        res_lower = build_squash_stretch(
            start_driver=mid_driver,
            end_driver=end_driver,
            target_joints=lower_joints,
            ctrl_for_attrs=lower_ctrl,
            primary_axis=primary_axis,
            prefix=f"{prefix}_lower",
        )

        # Master Meta Node linking both segments for unified tracking and 1-click removal
        master_meta = cmds.createNode(META_NODE_TYPE, name=f"{prefix}_Master_Meta")
        cmds.addAttr(master_meta, longName=META_TAG_ATTR, attributeType="bool", defaultValue=True)
        cmds.addAttr(master_meta, longName="isRubberMaster", attributeType="bool", defaultValue=True)
        cmds.addAttr(master_meta, longName="childMetaNodes", dataType="string")
        cmds.setAttr(
            f"{master_meta}.childMetaNodes",
            f"{res_upper['meta_node']},{res_lower['meta_node']}",
            type="string",
        )

        # Cross-link master meta to mid and end drivers
        for c in (mid_driver, end_driver):
            if not cmds.attributeQuery("rubberMasterMeta", node=c, exists=True):
                cmds.addAttr(c, longName="rubberMasterMeta", attributeType="message")
            cmds.connectAttr(f"{master_meta}.message", f"{c}.rubberMasterMeta", force=True)

        return {
            "master_meta": master_meta,
            "upper_setup": res_upper,
            "lower_setup": res_lower,
            "mid_ctrl": mid_driver,
            "end_ctrl": end_driver,
        }
    finally:
        cmds.undoInfo(closeChunk=True)


def remove_squash_stretch(ctrl_or_meta: str) -> bool:
    """Remove a squash and stretch setup cleanly and restore joint scales."""
    if not cmds.objExists(ctrl_or_meta):
        cmds.warning(f"Object does not exist: {ctrl_or_meta}")
        return False

    meta_node = ctrl_or_meta
    if cmds.attributeQuery("rubberMasterMeta", node=ctrl_or_meta, exists=True):
        conn = cmds.listConnections(f"{ctrl_or_meta}.rubberMasterMeta", destination=False, source=True)
        if conn:
            meta_node = conn[0]
    elif cmds.attributeQuery("ssMetaNode", node=ctrl_or_meta, exists=True):
        conn = cmds.listConnections(f"{ctrl_or_meta}.ssMetaNode", destination=False, source=True)
        if conn:
            meta_node = conn[0]

    if cmds.attributeQuery("isRubberMaster", node=meta_node, exists=True):
        children_str = cmds.getAttr(f"{meta_node}.childMetaNodes") or ""
        children = [c.strip() for c in children_str.split(",") if c.strip()]
        for child in children:
            if cmds.objExists(child):
                remove_squash_stretch(child)
        if cmds.objExists(meta_node):
            cmds.delete(meta_node)
        return True

    if not cmds.attributeQuery(META_TAG_ATTR, node=meta_node, exists=True):
        cmds.warning(f"No Squash & Stretch metadata found on {ctrl_or_meta}")
        return False

    cmds.undoInfo(openChunk=True, chunkName="Remove_SquashStretch")
    try:
        targets_str = cmds.getAttr(f"{meta_node}.{META_TARGET_ATTR}") or ""
        nodes_str = cmds.getAttr(f"{meta_node}.{META_NODES_ATTR}") or ""
        ctrl_str = cmds.getAttr(f"{meta_node}.{META_CTRL_ATTR}") or ""

        target_joints = [t.strip() for t in targets_str.split(",") if t.strip()]
        created_nodes = [n.strip() for n in nodes_str.split(",") if n.strip()]

        # Disconnect and reset scale on target joints
        for jnt in target_joints:
            if cmds.objExists(jnt):
                for axis in ("X", "Y", "Z"):
                    conns = cmds.listConnections(f"{jnt}.scale{axis}", source=True, destination=False, plugs=True)
                    if conns:
                        cmds.disconnectAttr(conns[0], f"{jnt}.scale{axis}")
                    cmds.setAttr(f"{jnt}.scale{axis}", 1.0)

        # Delete created utility nodes
        for node in created_nodes:
            if cmds.objExists(node):
                cmds.delete(node)

        # Remove attributes from controller if requested
        if ctrl_str and cmds.objExists(ctrl_str):
            for attr in (
                "squashStretchDivider",
                "squashStretch",
                "volumeFactor",
                "minSquash",
                "maxStretch",
                "stretchOffset",
                "squashBS_mult",
                "stretchBS_mult",
                "ssMetaNode",
            ):
                if cmds.attributeQuery(attr, node=ctrl_str, exists=True):
                    cmds.deleteAttr(f"{ctrl_str}.{attr}")

        # Delete meta node
        if cmds.objExists(meta_node):
            cmds.delete(meta_node)

        return True
    finally:
        cmds.undoInfo(closeChunk=True)


# -----------------------------------------------------------------------------
# Blendshape Integration
# -----------------------------------------------------------------------------
def find_blendshapes(target_geo_or_node: str) -> List[str]:
    """Find any blendShape deformers attached to a transform or shape."""
    if not cmds.objExists(target_geo_or_node):
        return []
    history = cmds.listHistory(target_geo_or_node, pruneDagObjects=True) or []
    return [node for node in history if cmds.nodeType(node) == "blendShape"]


def get_blendshape_targets(blendshape_node: str) -> List[str]:
    """Retrieve list of weight target names on a blendShape node."""
    if not cmds.objExists(blendshape_node) or cmds.nodeType(blendshape_node) != "blendShape":
        return []
    aliases = cmds.aliasAttr(blendshape_node, query=True) or []
    # aliasAttr returns list of [aliasName, weightName, ...]
    targets = []
    for i in range(0, len(aliases), 2):
        targets.append(aliases[i])
    return targets


def connect_blendshape_driver(
    meta_or_ctrl: str,
    blendshape_node: str,
    squash_target_name: Optional[str] = None,
    stretch_target_name: Optional[str] = None,
    multiplier: float = 1.0,
    prefix: str = "ss_bs",
) -> dict:
    """Connect squash and stretch delta drivers into Maya blendshape target weights.

    Parameters
    ----------
    meta_or_ctrl : str
        The controller or meta node containing the setup.
    blendshape_node : str
        The Maya blendshape node name.
    squash_target_name : str, optional
        Name of the squash target shape attribute (e.g. 'squash_wide').
    stretch_target_name : str, optional
        Name of the stretch target shape attribute (e.g. 'stretch_long').
    multiplier : float
        Sensitivity multiplier for blendshape weight activation.
    prefix : str
        Prefix for created driver nodes.

    Returns
    -------
    dict
        Created driver nodes.
    """
    if not cmds.objExists(blendshape_node):
        raise ValueError(f"Blendshape node does not exist: {blendshape_node}")

    meta_node = meta_or_ctrl
    ctrl = meta_or_ctrl
    if cmds.attributeQuery("ssMetaNode", node=meta_or_ctrl, exists=True):
        conn = cmds.listConnections(f"{meta_or_ctrl}.ssMetaNode", destination=False, source=True)
        if conn:
            meta_node = conn[0]
    elif cmds.attributeQuery(META_CTRL_ATTR, node=meta_or_ctrl, exists=True):
        ctrl = cmds.getAttr(f"{meta_or_ctrl}.{META_CTRL_ATTR}")

    nodes_str = cmds.getAttr(f"{meta_node}.{META_NODES_ATTR}") or ""
    created_nodes = [n.strip() for n in nodes_str.split(",") if n.strip()]

    # Find the clamp node
    clamp_node = None
    for n in created_nodes:
        if cmds.nodeType(n) == "clamp":
            clamp_node = n
            break

    if not clamp_node:
        raise RuntimeError("Could not find clamp node from Squash & Stretch setup.")

    drivers = {}
    new_nodes = []

    # Ensure multiplier attributes on controller
    if ctrl and cmds.objExists(ctrl):
        if not cmds.attributeQuery("squashBS_mult", node=ctrl, exists=True):
            cmds.addAttr(ctrl, longName="squashBS_mult", niceName="Squash BS Mult", attributeType="float", defaultValue=multiplier, keyable=True)
        if not cmds.attributeQuery("stretchBS_mult", node=ctrl, exists=True):
            cmds.addAttr(ctrl, longName="stretchBS_mult", niceName="Stretch BS Mult", attributeType="float", defaultValue=multiplier, keyable=True)

    # Squash driver: activates when S < 1.0 -> weight = clamp(0, 1, (1.0 - S) * multiplier)
    if squash_target_name and cmds.attributeQuery(squash_target_name, node=blendshape_node, exists=True):
        squash_sub = cmds.createNode("plusMinusAverage", name=f"{prefix}_squashDelta_PMA")
        cmds.setAttr(f"{squash_sub}.operation", 2)  # Subtract
        cmds.setAttr(f"{squash_sub}.input1D[0]", 1.0)
        cmds.connectAttr(f"{clamp_node}.outputR", f"{squash_sub}.input1D[1]", force=True)

        squash_mult = _create_node("multDoubleLinear", name=f"{prefix}_squashMult_MDL")
        cmds.connectAttr(f"{squash_sub}.output1D", f"{squash_mult}.input1", force=True)
        if ctrl and cmds.attributeQuery("squashBS_mult", node=ctrl, exists=True):
            cmds.connectAttr(f"{ctrl}.squashBS_mult", f"{squash_mult}.input2", force=True)
        else:
            cmds.setAttr(f"{squash_mult}.input2", multiplier)

        squash_clamp = cmds.createNode("clamp", name=f"{prefix}_squashBS_clamp")
        cmds.setAttr(f"{squash_clamp}.minR", 0.0)
        cmds.setAttr(f"{squash_clamp}.maxR", 1.0)
        cmds.connectAttr(f"{squash_mult}.output", f"{squash_clamp}.inputR", force=True)

        cmds.connectAttr(f"{squash_clamp}.outputR", f"{blendshape_node}.{squash_target_name}", force=True)
        drivers["squash"] = [squash_sub, squash_mult, squash_clamp]
        new_nodes.extend([squash_sub, squash_mult, squash_clamp])

    # Stretch driver: activates when S > 1.0 -> weight = clamp(0, 1, (S - 1.0) * multiplier)
    if stretch_target_name and cmds.attributeQuery(stretch_target_name, node=blendshape_node, exists=True):
        stretch_sub = cmds.createNode("plusMinusAverage", name=f"{prefix}_stretchDelta_PMA")
        cmds.setAttr(f"{stretch_sub}.operation", 2)  # Subtract
        cmds.connectAttr(f"{clamp_node}.outputR", f"{stretch_sub}.input1D[0]", force=True)
        cmds.setAttr(f"{stretch_sub}.input1D[1]", 1.0)

        stretch_mult = _create_node("multDoubleLinear", name=f"{prefix}_stretchMult_MDL")
        cmds.connectAttr(f"{stretch_sub}.output1D", f"{stretch_mult}.input1", force=True)
        if ctrl and cmds.attributeQuery("stretchBS_mult", node=ctrl, exists=True):
            cmds.connectAttr(f"{ctrl}.stretchBS_mult", f"{stretch_mult}.input2", force=True)
        else:
            cmds.setAttr(f"{stretch_mult}.input2", multiplier)

        stretch_clamp = cmds.createNode("clamp", name=f"{prefix}_stretchBS_clamp")
        cmds.setAttr(f"{stretch_clamp}.minR", 0.0)
        cmds.setAttr(f"{stretch_clamp}.maxR", 1.0)
        cmds.connectAttr(f"{stretch_mult}.output", f"{stretch_clamp}.inputR", force=True)

        cmds.connectAttr(f"{stretch_clamp}.outputR", f"{blendshape_node}.{stretch_target_name}", force=True)
        drivers["stretch"] = [stretch_sub, stretch_mult, stretch_clamp]
        new_nodes.extend([stretch_sub, stretch_mult, stretch_clamp])

    # Register new nodes in meta node
    if new_nodes and cmds.objExists(meta_node):
        updated_nodes = created_nodes + new_nodes
        cmds.setAttr(f"{meta_node}.{META_NODES_ATTR}", ",".join(updated_nodes), type="string")

    return drivers


# -----------------------------------------------------------------------------
# JSON Preset Management
# -----------------------------------------------------------------------------
def get_presets_dir() -> pathlib.Path:
    """Return the presets folder path, ensuring it exists."""
    PRESETS_DIR.mkdir(parents=True, exist_ok=True)
    return PRESETS_DIR


def list_presets() -> Dict[str, pathlib.Path]:
    """Scan presets directory and return {displayName: filePath}."""
    presets = {}
    pdir = get_presets_dir()
    for f in pdir.glob("*.json"):
        try:
            with open(f, "r", encoding="utf-8") as fp:
                data = json.load(fp)
                name = data.get("name", f.stem.replace("_", " ").title())
                presets[name] = f
        except Exception:
            presets[f.stem.replace("_", " ").title()] = f
    return presets


def load_preset(preset_name_or_file: str, ctrl: str) -> bool:
    """Load settings from a JSON preset file and apply them to a controller."""
    if not cmds.objExists(ctrl):
        cmds.warning(f"Controller {ctrl} does not exist.")
        return False

    preset_map = list_presets()
    target_path = None

    if preset_name_or_file in preset_map:
        target_path = preset_map[preset_name_or_file]
    else:
        p = pathlib.Path(preset_name_or_file)
        if p.is_file():
            target_path = p
        else:
            p_named = get_presets_dir() / f"{preset_name_or_file}.json"
            if p_named.is_file():
                target_path = p_named

    if not target_path or not target_path.exists():
        cmds.warning(f"Preset file not found: {preset_name_or_file}")
        return False

    with open(target_path, "r", encoding="utf-8") as fp:
        data = json.load(fp)

    settings = data.get("settings", {})
    cmds.undoInfo(openChunk=True, chunkName=f"Apply_Preset_{target_path.stem}")
    try:
        for attr, val in settings.items():
            if cmds.attributeQuery(attr, node=ctrl, exists=True):
                # Clamp within min/max if defined on attribute
                min_v = cmds.attributeQuery(attr, node=ctrl, min=True)
                max_v = cmds.attributeQuery(attr, node=ctrl, max=True)
                clamped_val = val
                if min_v:
                    clamped_val = max(min_v[0], clamped_val)
                if max_v:
                    clamped_val = min(max_v[0], clamped_val)
                cmds.setAttr(f"{ctrl}.{attr}", clamped_val)
        return True
    finally:
        cmds.undoInfo(closeChunk=True)


def save_preset(name: str, ctrl: str, description: str = "") -> str:
    """Save current controller settings to a new JSON preset file."""
    if not cmds.objExists(ctrl):
        raise ValueError(f"Controller {ctrl} does not exist.")

    slug = re.sub(r"[^\w\-]", "_", name.lower().strip())
    pdir = get_presets_dir()
    filepath = pdir / f"{slug}.json"

    tracked_attrs = [
        "squashStretch",
        "volumeFactor",
        "minSquash",
        "maxStretch",
        "stretchOffset",
        "squashBS_mult",
        "stretchBS_mult",
    ]

    settings = {}
    for attr in tracked_attrs:
        if cmds.attributeQuery(attr, node=ctrl, exists=True):
            settings[attr] = round(cmds.getAttr(f"{ctrl}.{attr}"), 4)

    payload = {
        "name": name,
        "description": description or f"Custom squash & stretch preset saved from {ctrl}.",
        "settings": settings,
    }

    with open(filepath, "w", encoding="utf-8") as fp:
        json.dump(payload, fp, indent=2)

    return str(filepath)


# -----------------------------------------------------------------------------
# 1-Click Interactive Test Rig Generator
# -----------------------------------------------------------------------------
def create_test_rig(rig_type: str = "bouncing_ball") -> dict:
    """Generate a clean, self-contained test rig in Maya with geometry and controllers.

    Types supported:
        - 'bouncing_ball': Stylized cartoon bouncing ball with root + stretch handle.
        - 'cartoon_limb': 3-joint cartoon leg/arm with IK handle and stretch.
        - 'ball_with_blendshapes': Bouncing ball with live squash & stretch blendshapes.
    """
    cmds.file(new=True, force=True)

    if rig_type == "bouncing_ball":
        sphere = cmds.polySphere(radius=2.0, subdivisionsX=24, subdivisionsY=24, name="test_ball_geo")[0]
        cmds.move(0, 2.0, 0, sphere)

        cmds.select(clear=True)
        root_jnt = cmds.joint(name="ball_root_jnt", position=(0, 0, 0))
        center_jnt = cmds.joint(name="ball_center_jnt", position=(0, 2.0, 0))
        top_jnt = cmds.joint(name="ball_top_jnt", position=(0, 4.0, 0))

        skin = cmds.skinCluster(center_jnt, sphere, name="ball_skinCluster", toSelectedBones=True)[0]

        root_ctrl = cmds.circle(normal=(0, 1, 0), radius=3.0, name="ball_root_ctrl")[0]
        cmds.move(0, 0, 0, root_ctrl)

        top_ctrl = cmds.circle(normal=(0, 1, 0), radius=1.5, name="ball_stretch_ctrl")[0]
        cmds.move(0, 4.0, 0, top_ctrl)

        cmds.parentConstraint(root_ctrl, root_jnt, maintainOffset=True)
        cmds.pointConstraint(top_ctrl, top_jnt, maintainOffset=True)

        ss_result = build_squash_stretch(
            start_driver=root_ctrl,
            end_driver=top_ctrl,
            target_joints=[center_jnt],
            ctrl_for_attrs=top_ctrl,
            primary_axis="Y",
            prefix="ball_ss",
            rest_length=4.0,
        )

        cmds.select(top_ctrl)
        return {
            "type": "bouncing_ball",
            "geo": sphere,
            "root_ctrl": root_ctrl,
            "top_ctrl": top_ctrl,
            "center_jnt": center_jnt,
            "setup": ss_result,
        }

    elif rig_type == "ball_with_blendshapes":
        # 1. Base sphere
        base_sphere = cmds.polySphere(radius=2.0, subdivisionsX=24, subdivisionsY=24, name="bs_ball_geo")[0]
        cmds.move(0, 2.0, 0, base_sphere)

        # 2. Duplicate to create Squash Target (flattened and wide)
        squash_target = cmds.duplicate(base_sphere, name="ball_squash_target")[0]
        cmds.setAttr(f"{squash_target}.scaleX", 1.5)
        cmds.setAttr(f"{squash_target}.scaleY", 0.4)
        cmds.setAttr(f"{squash_target}.scaleZ", 1.5)
        cmds.makeIdentity(squash_target, apply=True, scale=True)
        cmds.move(-5.0, 2.0, 0, squash_target)

        # 3. Duplicate to create Stretch Target (tall and tapered)
        stretch_target = cmds.duplicate(base_sphere, name="ball_stretch_target")[0]
        cmds.setAttr(f"{stretch_target}.scaleX", 0.6)
        cmds.setAttr(f"{stretch_target}.scaleY", 2.2)
        cmds.setAttr(f"{stretch_target}.scaleZ", 0.6)
        cmds.makeIdentity(stretch_target, apply=True, scale=True)
        cmds.move(5.0, 2.0, 0, stretch_target)

        # 4. Create BlendShape on base mesh
        bs_node = cmds.blendShape(squash_target, stretch_target, base_sphere, name="ball_blendShape")[0]

        # 5. Hide target meshes so scene stays clean
        cmds.setAttr(f"{squash_target}.visibility", 0)
        cmds.setAttr(f"{stretch_target}.visibility", 0)

        # 6. Build Skeleton & Controls
        cmds.select(clear=True)
        root_jnt = cmds.joint(name="bs_ball_root_jnt", position=(0, 0, 0))
        center_jnt = cmds.joint(name="bs_ball_center_jnt", position=(0, 2.0, 0))
        top_jnt = cmds.joint(name="bs_ball_top_jnt", position=(0, 4.0, 0))

        cmds.skinCluster(center_jnt, base_sphere, name="bs_ball_skinCluster", toSelectedBones=True)

        root_ctrl = cmds.circle(normal=(0, 1, 0), radius=3.0, name="bs_ball_root_ctrl")[0]
        cmds.move(0, 0, 0, root_ctrl)

        top_ctrl = cmds.circle(normal=(0, 1, 0), radius=1.5, name="bs_ball_stretch_ctrl")[0]
        cmds.move(0, 4.0, 0, top_ctrl)

        cmds.parentConstraint(root_ctrl, root_jnt, maintainOffset=True)
        cmds.pointConstraint(top_ctrl, top_jnt, maintainOffset=True)

        # 7. Build Core Squash & Stretch
        ss_result = build_squash_stretch(
            start_driver=root_ctrl,
            end_driver=top_ctrl,
            target_joints=[center_jnt],
            ctrl_for_attrs=top_ctrl,
            primary_axis="Y",
            prefix="bs_ball_ss",
            rest_length=4.0,
        )

        # 8. Automatically Wire BlendShape Drivers
        bs_drivers = connect_blendshape_driver(
            meta_or_ctrl=top_ctrl,
            blendshape_node=bs_node,
            squash_target_name="ball_squash_target",
            stretch_target_name="ball_stretch_target",
            multiplier=1.2,
            prefix="bs_ball_driver",
        )

        cmds.select(top_ctrl)
        return {
            "type": "ball_with_blendshapes",
            "geo": base_sphere,
            "root_ctrl": root_ctrl,
            "top_ctrl": top_ctrl,
            "blendshape_node": bs_node,
            "setup": ss_result,
            "bs_drivers": bs_drivers,
        }

    elif rig_type == "cartoon_limb":
        cmds.select(clear=True)
        hip_jnt = cmds.joint(name="limb_hip_jnt", position=(0, 6.0, 0))
        knee_jnt = cmds.joint(name="limb_knee_jnt", position=(0, 3.0, 0.3))
        ankle_jnt = cmds.joint(name="limb_ankle_jnt", position=(0, 0.0, 0))
        cmds.joint(hip_jnt, edit=True, orientJoint="xyz", secondaryAxisOrient="yup", children=True)

        cyl = cmds.polyCylinder(radius=0.8, height=6.0, subdivisionsY=12, name="limb_geo")[0]
        cmds.move(0, 3.0, 0, cyl)
        cmds.skinCluster([hip_jnt, knee_jnt, ankle_jnt], cyl, name="limb_skinCluster")

        ik_handle = cmds.ikHandle(startJoint=hip_jnt, endEffector=ankle_jnt, solver="ikRPsolver", name="limb_ikHandle")[0]

        foot_ctrl = cmds.circle(normal=(0, 1, 0), radius=1.8, name="limb_foot_ctrl")[0]
        cmds.move(0, 0, 0, foot_ctrl)
        cmds.parent(ik_handle, foot_ctrl)

        hip_ctrl = cmds.circle(normal=(0, 1, 0), radius=2.0, name="limb_hip_ctrl")[0]
        cmds.move(0, 6.0, 0, hip_ctrl)
        cmds.parentConstraint(hip_ctrl, hip_jnt, maintainOffset=True)

        ss_result = build_squash_stretch(
            start_driver=hip_ctrl,
            end_driver=foot_ctrl,
            target_joints=[hip_jnt, knee_jnt],
            ctrl_for_attrs=foot_ctrl,
            primary_axis="X",
            prefix="limb_ss",
            rest_length=6.0,
        )

        cmds.select(foot_ctrl)
        return {
            "type": "cartoon_limb",
            "geo": cyl,
            "hip_ctrl": hip_ctrl,
            "foot_ctrl": foot_ctrl,
            "setup": ss_result,
        }

    elif rig_type == "rubber_limb":
        cmds.select(clear=True)
        shoulder_jnt = cmds.joint(name="rl_shoulder_jnt", position=(0, 6.0, 0))
        elbow_jnt = cmds.joint(name="rl_elbow_jnt", position=(0, 3.0, 0))
        wrist_jnt = cmds.joint(name="rl_wrist_jnt", position=(0, 0.0, 0))
        cmds.joint(shoulder_jnt, edit=True, orientJoint="xyz", secondaryAxisOrient="yup", children=True)

        cyl = cmds.polyCylinder(radius=0.7, height=6.0, subdivisionsY=16, name="rl_limb_geo")[0]
        cmds.move(0, 3.0, 0, cyl)
        cmds.skinCluster([shoulder_jnt, elbow_jnt, wrist_jnt], cyl, name="rl_skinCluster")

        shoulder_ctrl = cmds.circle(normal=(0, 1, 0), radius=1.8, name="rl_shoulder_ctrl")[0]
        cmds.move(0, 6.0, 0, shoulder_ctrl)
        cmds.parentConstraint(shoulder_ctrl, shoulder_jnt, maintainOffset=True)

        elbow_ctrl = cmds.circle(normal=(0, 0, 1), radius=1.2, name="rl_elbow_ctrl")[0]
        cmds.move(0, 3.0, -1.0, elbow_ctrl)

        wrist_ctrl = cmds.circle(normal=(0, 1, 0), radius=1.6, name="rl_wrist_ctrl")[0]
        cmds.move(0, 0, 0, wrist_ctrl)

        ik1 = cmds.ikHandle(startJoint=shoulder_jnt, endEffector=elbow_jnt, solver="ikSCsolver", name="rl_upper_ik")[0]
        cmds.setAttr(f"{ik1}.visibility", 0)
        cmds.parent(ik1, elbow_ctrl)

        ik2 = cmds.ikHandle(startJoint=elbow_jnt, endEffector=wrist_jnt, solver="ikSCsolver", name="rl_lower_ik")[0]
        cmds.setAttr(f"{ik2}.visibility", 0)
        cmds.parent(ik2, wrist_ctrl)

        res = build_rubber_limb(
            start_driver=shoulder_ctrl,
            mid_driver=elbow_ctrl,
            end_driver=wrist_ctrl,
            upper_joints=[shoulder_jnt],
            lower_joints=[elbow_jnt],
            primary_axis="X",
            prefix="rl_ss",
        )
        cmds.select(elbow_ctrl)
        return {
            "type": "rubber_limb",
            "geo": cyl,
            "shoulder_ctrl": shoulder_ctrl,
            "elbow_ctrl": elbow_ctrl,
            "wrist_ctrl": wrist_ctrl,
            "setup": res,
        }

    else:
        raise ValueError(f"Unknown rig type: {rig_type}")


# -----------------------------------------------------------------------------
# Interactive Maya Tool UI
# -----------------------------------------------------------------------------
def show_ui() -> None:
    """Display the Squash & Stretch Rigging Tool UI inside Maya."""
    win_id = "MayaSquashStretchToolUI"
    if cmds.window(win_id, exists=True):
        cmds.deleteUI(win_id)

    win = cmds.window(win_id, title="Maya Squash & Stretch Tool (M2)", widthHeight=(400, 560), resizeToFitChildren=True)
    main_layout = cmds.columnLayout(adjustableColumn=True, rowSpacing=6, columnOffset=("both", 10))

    cmds.text(label="SQUASH & STRETCH RIGGER v2.0", font="boldLabelFont", height=30)
    cmds.separator(height=8, style="in")

    tab_layout = cmds.tabLayout(innerMarginWidth=5, innerMarginHeight=5)

    # ---------------- TAB 1: RIGGING ----------------
    tab1 = cmds.columnLayout(adjustableColumn=True, rowSpacing=6)
    cmds.text(label="Step 1: Drivers & Controller", align="left", font="boldLabelFont")
    cmds.rowLayout(numberOfColumns=3, columnWidth3=(90, 190, 70), adjustableColumn=2)
    cmds.text(label="Start Driver:")
    start_field = cmds.textField("ss_start_field")
    cmds.button(label="< Set", command=lambda *_: _load_selected_into_field(start_field))
    cmds.setParent("..")

    cmds.rowLayout(numberOfColumns=3, columnWidth3=(90, 190, 70), adjustableColumn=2)
    cmds.text(label="End Driver:")
    end_field = cmds.textField("ss_end_field")
    cmds.button(label="< Set", command=lambda *_: _load_selected_into_field(end_field))
    cmds.setParent("..")

    cmds.rowLayout(numberOfColumns=3, columnWidth3=(90, 190, 70), adjustableColumn=2)
    cmds.text(label="Attr Ctrl:")
    ctrl_field = cmds.textField("ss_ctrl_field")
    cmds.button(label="< Set", command=lambda *_: _load_selected_into_field(ctrl_field))
    cmds.setParent("..")

    cmds.separator(height=8, style="in")
    cmds.text(label="Step 2: Target Joints & Axis", align="left", font="boldLabelFont")
    cmds.rowLayout(numberOfColumns=3, columnWidth3=(90, 190, 70), adjustableColumn=2)
    cmds.text(label="Target Joints:")
    target_field = cmds.textField("ss_target_field")
    cmds.button(label="< Set", command=lambda *_: _load_selected_into_field(target_field, multi=True))
    cmds.setParent("..")

    axis_menu = cmds.optionMenuGrp(label="Primary Axis:", columnWidth=(1, 90))
    for ax in ("X", "Y", "Z"):
        cmds.menuItem(label=ax)
    cmds.optionMenuGrp(axis_menu, edit=True, value="Y")

    prefix_field = cmds.textFieldGrp(label="Prefix:", text="ss", columnWidth=(1, 90))

    cmds.separator(height=8, style="in")

    def _on_build(*_):
        start = cmds.textField(start_field, query=True, text=True).strip()
        end = cmds.textField(end_field, query=True, text=True).strip()
        ctrl = cmds.textField(ctrl_field, query=True, text=True).strip() or end
        targets = [t.strip() for t in cmds.textField(target_field, query=True, text=True).split(",") if t.strip()]
        axis = cmds.optionMenuGrp(axis_menu, query=True, value=True)
        pfx = cmds.textFieldGrp(prefix_field, query=True, text=True).strip() or "ss"

        if not start or not end or not targets:
            cmds.warning("Please specify Start Driver, End Driver, and at least one Target Joint!")
            return

        build_squash_stretch(
            start_driver=start,
            end_driver=end,
            target_joints=targets,
            ctrl_for_attrs=ctrl,
            primary_axis=axis,
            prefix=pfx,
        )
        cmds.inViewMessage(amg=f"Squash & Stretch setup built on <hl>{', '.join(targets)}</hl>!", pos="topCenter", fade=True)

    def _on_remove(*_):
        sel = cmds.ls(selection=True)
        if not sel:
            cmds.warning("Select the controller or meta node to remove.")
            return
        if remove_squash_stretch(sel[0]):
            cmds.inViewMessage(amg="Squash & Stretch setup removed cleanly.", pos="topCenter", fade=True)

    cmds.button(label="BUILD SQUASH & STRETCH", backgroundColor=(0.2, 0.5, 0.3), height=35, command=_on_build)
    cmds.button(label="REMOVE SELECTED SETUP", backgroundColor=(0.5, 0.2, 0.2), height=28, command=_on_remove)
    cmds.setParent("..")

    # ---------------- TAB 2: PRESETS ----------------
    tab2 = cmds.columnLayout(adjustableColumn=True, rowSpacing=6)
    cmds.text(label="Volume Presets (JSON)", align="left", font="boldLabelFont")
    cmds.text(label="Select the controller and choose a preset configuration:", align="left", wordWrap=True)

    preset_menu = cmds.optionMenuGrp("ss_preset_menu", label="Preset:", columnWidth=(1, 70))
    preset_dict = list_presets()
    for pname in preset_dict.keys():
        cmds.menuItem(label=pname)

    def _on_apply_preset(*_):
        sel = cmds.ls(selection=True)
        if not sel:
            cmds.warning("Select a rig controller with S&S attributes to apply the preset.")
            return
        chosen = cmds.optionMenuGrp(preset_menu, query=True, value=True)
        if load_preset(chosen, sel[0]):
            cmds.inViewMessage(amg=f"Applied preset <hl>{chosen}</hl> to {sel[0]}!", pos="topCenter", fade=True)

    def _on_save_preset(*_):
        sel = cmds.ls(selection=True)
        if not sel:
            cmds.warning("Select a rig controller with S&S attributes to save.")
            return
        result = cmds.promptDialog(
            title="Save Custom Preset",
            message="Enter Preset Name:",
            button=["Save", "Cancel"],
            defaultButton="Save",
            cancelButton="Cancel",
            dismissString="Cancel",
        )
        if result == "Save":
            pname = cmds.promptDialog(query=True, text=True).strip()
            if pname:
                saved_path = save_preset(pname, sel[0])
                cmds.inViewMessage(amg=f"Saved preset <hl>{pname}</hl> to disk!", pos="topCenter", fade=True)
                # Refresh menu
                items = cmds.optionMenuGrp(preset_menu, query=True, itemListLong=True) or []
                for it in items:
                    cmds.deleteUI(it)
                new_dict = list_presets()
                for p in new_dict.keys():
                    cmds.menuItem(label=p, parent=f"{preset_menu}|OptionMenu")

    cmds.rowLayout(numberOfColumns=2, columnWidth2=(180, 180))
    cmds.button(label="Apply to Selected Ctrl", height=32, backgroundColor=(0.2, 0.4, 0.5), command=_on_apply_preset)
    cmds.button(label="Save Current as Preset...", height=32, command=_on_save_preset)
    cmds.setParent("..")

    cmds.separator(height=10, style="in")
    cmds.text(label="Preset Descriptions:", font="boldLabelFont", align="left")
    cmds.text(label="• Cartoony Rubber: volume=1.4, limits=[0.1, 4.0]\n• Realistic Flesh: volume=0.85, limits=[0.65, 1.35]\n• Mechanical: volume=0.0, limits=[0.85, 1.25]\n• Impact Squash: volume=1.8, limits=[0.05, 2.0]", align="left")
    cmds.setParent("..")

    # ---------------- TAB 3: BLENDSHAPES ----------------
    tab3 = cmds.columnLayout(adjustableColumn=True, rowSpacing=6)
    cmds.text(label="BlendShape Driver Wiring", align="left", font="boldLabelFont")
    cmds.text(label="Wire squash & stretch deltas to drive blendshapes automatically:", align="left", wordWrap=True)

    cmds.rowLayout(numberOfColumns=3, columnWidth3=(90, 190, 70), adjustableColumn=2)
    cmds.text(label="Controller:")
    bs_ctrl_field = cmds.textField("ss_bs_ctrl_field")
    cmds.button(label="< Set", command=lambda *_: _load_selected_into_field(bs_ctrl_field))
    cmds.setParent("..")

    cmds.rowLayout(numberOfColumns=3, columnWidth3=(90, 190, 70), adjustableColumn=2)
    cmds.text(label="BlendShape:")
    bs_node_field = cmds.textField("ss_bs_node_field")
    def _detect_bs():
        sel = cmds.ls(selection=True)
        if not sel:
            cmds.warning("Select a mesh or blendshape node.")
            return
        if cmds.nodeType(sel[0]) == "blendShape":
            cmds.textField(bs_node_field, edit=True, text=sel[0])
        else:
            bss = find_blendshapes(sel[0])
            if bss:
                cmds.textField(bs_node_field, edit=True, text=bss[0])
            else:
                cmds.warning(f"No blendShape found on {sel[0]}")
    cmds.button(label="< Detect", command=lambda *_: _detect_bs())
    cmds.setParent("..")

    cmds.rowLayout(numberOfColumns=2, columnWidth2=(130, 220), adjustableColumn=2)
    cmds.text(label="Squash Target Name:")
    squash_target_field = cmds.textField("ss_squash_target_field")
    cmds.setParent("..")

    cmds.rowLayout(numberOfColumns=2, columnWidth2=(130, 220), adjustableColumn=2)
    cmds.text(label="Stretch Target Name:")
    stretch_target_field = cmds.textField("ss_stretch_target_field")
    cmds.setParent("..")

    mult_slider = cmds.floatSliderGrp(label="Sensitivity:", field=True, minValue=0.1, maxValue=5.0, value=1.0, step=0.1, columnWidth=(1, 90))

    def _on_connect_bs(*_):
        c = cmds.textField(bs_ctrl_field, query=True, text=True).strip()
        bs = cmds.textField(bs_node_field, query=True, text=True).strip()
        sq = cmds.textField(squash_target_field, query=True, text=True).strip() or None
        st = cmds.textField(stretch_target_field, query=True, text=True).strip() or None
        m = cmds.floatSliderGrp(mult_slider, query=True, value=True)

        if not c or not bs:
            cmds.warning("Please specify both Controller and BlendShape node!")
            return

        connect_blendshape_driver(
            meta_or_ctrl=c,
            blendshape_node=bs,
            squash_target_name=sq,
            stretch_target_name=st,
            multiplier=m,
        )
        cmds.inViewMessage(amg="BlendShape drivers connected successfully!", pos="topCenter", fade=True)

    cmds.button(label="CONNECT BLENDSHAPE DRIVERS", backgroundColor=(0.3, 0.4, 0.5), height=35, command=_on_connect_bs)
    cmds.setParent("..")

    # ---------------- TAB 4: DEMOS & RIG GENERATORS ----------------
    tab4 = cmds.columnLayout(adjustableColumn=True, rowSpacing=8)
    cmds.text(label="Procedural Verification Rigs", align="left", font="boldLabelFont")
    cmds.text(label="Generates clean self-contained test scenes for demonstration:", align="left")

    cmds.button(
        label="1. Bouncing Ball (Volume S&S)",
        height=32,
        command=lambda *_: create_test_rig("bouncing_ball"),
    )
    cmds.button(
        label="2. Ball with Live BlendShapes (Squash/Stretch Shapes)",
        height=32,
        backgroundColor=(0.2, 0.45, 0.35),
        command=lambda *_: create_test_rig("ball_with_blendshapes"),
    )
    cmds.button(
        label="3. Cartoon IK Leg/Arm (Multi-Joint Bone Chain)",
        height=32,
        command=lambda *_: create_test_rig("cartoon_limb"),
    )
    cmds.setParent("..")

    # Finalize Tabs
    cmds.tabLayout(
        tab_layout,
        edit=True,
        tabLabel=(
            (tab1, "1. Rigging"),
            (tab2, "2. Presets"),
            (tab3, "3. BlendShapes"),
            (tab4, "4. Demos"),
        ),
    )

    cmds.showWindow(win)


def _load_selected_into_field(field_name: str, multi: bool = False) -> None:
    sel = cmds.ls(selection=True)
    if not sel:
        cmds.warning("Nothing selected in viewport.")
        return
    text = ", ".join(sel) if multi else sel[0]
    cmds.textField(field_name, edit=True, text=text)
