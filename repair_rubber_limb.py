"""Verify or repair a dual-segment rubber-hose limb in the current Maya scene.

The rubber elbow can go stiff when its distance nodes stop measuring the
controls, the rest-length divisor is lost, or the neutral blend value is
cleared. This module restores that wiring using the rest length stored on the
squash/stretch meta node (never the current pose) and keeps the stretchOffset
addition intact.

Run inside Maya's Python tab:

    import repair_rubber_limb as rrl
    rrl.verify()          # report problems only
    rrl.repair()          # fix the L arm and print a report

Or from an external process with the project's maya_bridge:

    from maya_bridge import run_file
    run_file("repair_rubber_limb.py", "repair_rubber_limb.repair()")
"""
import json
import maya.cmds as cmds

DEFAULT_SEGMENTS = (
    {
        "prefix": "L_arm_upper_SS",
        "start": "L_shoulder_CTRL",
        "end": "L_elbow_rubber_CTRL",
    },
    {
        "prefix": "L_arm_lower_SS",
        "start": "L_elbow_rubber_CTRL",
        "end": "L_wrist_CTRL",
    },
)

META_TAG = "isSquashStretchMeta"
META_CTRL = "ctrlForAttrs"
META_REST = "restLength"


def _sources(plug):
    return cmds.listConnections(plug, source=True, destination=False, plugs=True) or []


def _normalize(plug):
    """Maya drops trailing [0] when reporting plugs; compare in one form."""
    return plug.replace(".worldMatrix[0]", ".worldMatrix")


def _connect(src, dst):
    for plug in _sources(dst):
        cmds.disconnectAttr(plug, dst)
    cmds.connectAttr(src, dst, force=True)


def _meta_for(prefix):
    node = prefix + "_SS_Meta"
    if cmds.objExists(node) and cmds.attributeQuery(META_TAG, node=node, exists=True):
        return node
    return None


def _rest_length(prefix):
    meta = _meta_for(prefix)
    if meta and cmds.attributeQuery(META_REST, node=meta, exists=True):
        return cmds.getAttr(meta + "." + META_REST)
    return None


def _ctrl_for(prefix, fallback):
    meta = _meta_for(prefix)
    if meta and cmds.attributeQuery(META_CTRL, node=meta, exists=True):
        value = cmds.getAttr(meta + "." + META_CTRL)
        if value and cmds.objExists(value):
            return value
    return fallback


def verify_segment(seg):
    """Return a dict of problems found for one segment."""
    p = seg["prefix"]
    issues = []

    dist = p + "_distBetween"
    ratio = p + "_ratio_MD"
    add = p + "_addOffset_ADL"
    blend = p + "_scale_blendColors"
    start_dcm = p + "_start_decompMatrix"
    end_dcm = p + "_end_decompMatrix"

    for node in [dist, ratio, add, blend, start_dcm, end_dcm]:
        if not cmds.objExists(node):
            issues.append("missing node: " + node)

    if cmds.objExists(start_dcm):
        src = [_normalize(x) for x in _sources(start_dcm + ".inputMatrix")]
        expected = _normalize(seg["start"] + ".worldMatrix[0]")
        if expected not in src:
            issues.append("start decomp source: %s (expected %s)" % (src, expected))
    if cmds.objExists(end_dcm):
        src = [_normalize(x) for x in _sources(end_dcm + ".inputMatrix")]
        expected = _normalize(seg["end"] + ".worldMatrix[0]")
        if expected not in src:
            issues.append("end decomp source: %s (expected %s)" % (src, expected))

    rest = _rest_length(p)
    if rest is None or rest <= 0:
        issues.append("no stored rest length on meta node")
    elif cmds.objExists(ratio):
        current = cmds.getAttr(ratio + ".input2X")
        if abs(current - rest) > 1e-4:
            issues.append("ratio input2X=%s, meta rest=%s" % (current, rest))

    if cmds.objExists(add):
        if seg["end"] + ".stretchOffset" not in _sources(add + ".input2"):
            issues.append("addOffset.input2 not driven by stretchOffset")
    if cmds.objExists(ratio) and add + ".output" not in _sources(ratio + ".input1X"):
        issues.append("ratio.input1X not driven by addOffset.output")

    if cmds.objExists(blend):
        for ch in "RGB":
            value = cmds.getAttr(blend + ".color2" + ch)
            if abs(value - 1.0) > 1e-5:
                issues.append("blend color2%s=%s (should be 1.0)" % (ch, value))

    ctrl = _ctrl_for(p, seg["end"])
    if cmds.objExists(blend) and ctrl + ".squashStretch" not in _sources(blend + ".blender"):
        issues.append("blend.blender not driven by %s.squashStretch" % ctrl)

    return issues


def repair_segment(seg, apply=False):
    """Repair one segment. Returns a report dict; only writes when apply=True."""
    p = seg["prefix"]
    start = seg["start"]
    end = seg["end"]
    ctrl = _ctrl_for(p, end)
    rest = _rest_length(p)

    report = {
        "prefix": p,
        "start": start,
        "end": end,
        "ctrl": ctrl,
        "rest_length": rest,
        "before": verify_segment(seg),
    }

    if cmds.objExists(p + "_start_decompMatrix") and cmds.objExists(p + "_end_decompMatrix"):
        pass
    else:
        report["error"] = "decompMatrix nodes missing; rebuild the rig instead"
        return report

    if rest is None or rest <= 0:
        report["error"] = "no trustworthy rest length; rebuild the rig instead"
        return report

    if apply:
        cmds.undoInfo(openChunk=True, chunkName="RepairRubberLimb_" + p)
        try:
            start_dcm = p + "_start_decompMatrix"
            end_dcm = p + "_end_decompMatrix"
            dist = p + "_distBetween"
            add = p + "_addOffset_ADL"
            ratio = p + "_ratio_MD"
            blend = p + "_scale_blendColors"

            for node in [add, ratio, blend, dist]:
                if not cmds.objExists(node):
                    report["error"] = "missing node: " + node
                    return report

            _connect(start + ".worldMatrix[0]", start_dcm + ".inputMatrix")
            _connect(end + ".worldMatrix[0]", end_dcm + ".inputMatrix")
            _connect(start_dcm + ".outputTranslate", dist + ".point1")
            _connect(end_dcm + ".outputTranslate", dist + ".point2")

            _connect(dist + ".distance", add + ".input1")
            if not cmds.attributeQuery("stretchOffset", node=ctrl, exists=True):
                cmds.addAttr(ctrl, longName="stretchOffset", attributeType="float", defaultValue=0.0)
            _connect(ctrl + ".stretchOffset", add + ".input2")
            _connect(add + ".output", ratio + ".input1X")

            for plug in _sources(ratio + ".input2X"):
                cmds.disconnectAttr(plug, ratio + ".input2X")
            cmds.setAttr(ratio + ".input2X", rest)
            cmds.setAttr(ratio + ".operation", 2)

            for ch in "RGB":
                plug = blend + ".color2" + ch
                for source in _sources(plug):
                    cmds.disconnectAttr(source, plug)
                cmds.setAttr(plug, 1.0)
            _connect(ctrl + ".squashStretch", blend + ".blender")
        finally:
            cmds.undoInfo(closeChunk=True)
        report["after"] = verify_segment(seg)
    return report


def verify(segments=None):
    segments = segments or DEFAULT_SEGMENTS
    result = {}
    for seg in segments:
        result[seg["prefix"]] = verify_segment(seg)
    print(json.dumps(result, indent=2))
    return result


def repair(segments=None, apply=True):
    segments = segments or DEFAULT_SEGMENTS
    result = {}
    for seg in segments:
        result[seg["prefix"]] = repair_segment(seg, apply=apply)
    print(json.dumps(result, indent=2))
    return result
