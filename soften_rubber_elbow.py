"""Soften rubber-elbow deformation and reset the L-arm demo rig to rest.

Three changes, all reversible via Maya undo:

1. ``drive_mid_joint_scale()`` - the mid ``L_elbow_rubber_JNT`` currently stays
   at scale 1.0 while its neighbours scale 3.0 / 2.55. This wires its scale to
   the geometric mean of the two segment stretch factors, with matching volume
   preservation, so the mid section deforms with the rest of the arm.

2. ``smooth_weights()`` - rebuilds smooth weight falloff across the four arm
   joints instead of the hard 0.5/0.5 elbow/rubber band, and raises the skin
   cluster's max influences to 4.

3. ``reset_pose()`` - zeros the four arm controllers back to their rest pose.

Run inside Maya's Python tab:

    import soften_rubber_elbow as sre
    sre.apply_all()
"""
import maya.cmds as cmds
import json

CTRLS = [
    "L_shoulder_CTRL",
    "L_elbow_CTRL",
    "L_elbow_rubber_CTRL",
    "L_wrist_CTRL",
]
ARMS = [("polySurface4", "skinCluster1"), ("polySurface5", "skinCluster2")]
JOINTS = ["L_shoulder_JNT", "L_elbow_JNT", "L_elbow_rubber_JNT", "L_wrist_JNT"]

UPPER_BLEND = "L_arm_upper_SS_scale_blendColors"
LOWER_BLEND = "L_arm_lower_SS_scale_blendColors"
RUBBER_CTRL = "L_elbow_rubber_CTRL"
MID_JNT = "L_elbow_rubber_JNT"

MID_PRODUCT = "L_arm_mid_SS_product_MDL"
MID_STRETCH = "L_arm_mid_SS_stretch_MD"
MID_VOL_EXP = "L_arm_mid_SS_volumeExp_MDL"
MID_VOLUME = "L_arm_mid_SS_volume_MD"


def _node(node_type, name):
    if not cmds.objExists(name):
        cmds.createNode(node_type, name=name)
    return name


def _connect(src, dst):
    existing = cmds.listConnections(dst, source=True, destination=False, plugs=True) or []
    for plug in existing:
        cmds.disconnectAttr(plug, dst)
    cmds.connectAttr(src, dst, force=True)


def reset_pose():
    """Zero all four arm controllers back to rest."""
    result = {}
    for ctrl in CTRLS:
        if not cmds.objExists(ctrl):
            result[ctrl] = "MISSING"
            continue
        for compound, value in [("translate", (0, 0, 0)), ("rotate", (0, 0, 0)), ("scale", (1, 1, 1))]:
            cmds.setAttr(ctrl + "." + compound, *value)
        result[ctrl] = "RESET"
    cmds.refresh(f=True)
    return result


def drive_mid_joint_scale():
    """Make the mid rubber joint stretch/volume-preserve like its neighbours."""
    if not all(cmds.objExists(n) for n in [UPPER_BLEND, LOWER_BLEND, RUBBER_CTRL, MID_JNT]):
        return {"error": "required SS nodes missing; rebuild the rig first"}

    product = _node("multDoubleLinear", MID_PRODUCT)
    stretch = _node("multiplyDivide", MID_STRETCH)
    vol_exp = _node("multDoubleLinear", MID_VOL_EXP)
    volume = _node("multiplyDivide", MID_VOLUME)

    cmds.setAttr(stretch + ".operation", 3)   # power
    cmds.setAttr(stretch + ".input2X", 0.5)   # sqrt
    cmds.setAttr(volume + ".operation", 3)    # power
    cmds.setAttr(vol_exp + ".input2", -0.5)

    _connect(UPPER_BLEND + ".outputR", product + ".input1")
    _connect(LOWER_BLEND + ".outputR", product + ".input2")
    _connect(product + ".output", stretch + ".input1X")
    _connect(RUBBER_CTRL + ".volumeFactor", vol_exp + ".input1")
    _connect(stretch + ".outputX", volume + ".input1X")
    _connect(vol_exp + ".output", volume + ".input2X")

    _connect(stretch + ".outputX", MID_JNT + ".scaleX")
    _connect(volume + ".outputX", MID_JNT + ".scaleY")
    _connect(volume + ".outputX", MID_JNT + ".scaleZ")

    return {
        "mid_stretch": stretch + ".outputX",
        "mid_volume": volume + ".outputX",
        "scale_x": round(cmds.getAttr(MID_JNT + ".scaleX"), 4),
        "scale_yz": round(cmds.getAttr(MID_JNT + ".scaleY"), 4),
    }


def _smoothstep(a, b, x):
    t = max(0.0, min(1.0, (x - a) / float(b - a)))
    return t * t * (3.0 - 2.0 * t)


def smooth_weights():
    """Rebuild gradual 4-joint weights from rest-position along the arm."""
    report = {}
    start = cmds.xform("L_shoulder_JNT", q=True, ws=True, t=True)[0]
    end = cmds.xform("L_hand_end_JNT", q=True, ws=True, t=True)[0]
    if end <= start:
        return {"error": "unexpected arm axis bounds: %s -> %s" % (start, end)}

    for mesh, sc in ARMS:
        if not cmds.objExists(mesh) or not cmds.objExists(sc):
            report[sc] = "MISSING"
            continue
        cmds.skinCluster(sc, e=True, maximumInfluences=4)
        verts = cmds.polyEvaluate(mesh, vertex=True)
        changed = 0
        for i in range(verts):
            vtx = "%s.vtx[%d]" % (mesh, i)
            x = cmds.xform(vtx, q=True, ws=True, t=True)[0]
            t = max(0.0, min(1.0, (x - start) / (end - start)))

            shoulder = 1.0 - _smoothstep(0.0, 0.5, t)
            wrist = _smoothstep(0.5, 1.0, t)
            mid = max(0.0, 1.0 - shoulder - wrist)
            rubber_share = 0.5 + 0.2 * (1.0 - abs(t - 0.5) * 2.0)
            weights = [
                shoulder,
                mid * (1.0 - rubber_share),
                mid * rubber_share,
                wrist,
            ]
            total = sum(weights)
            if total <= 0:
                weights = [1.0, 0.0, 0.0, 0.0]
                total = 1.0
            weights = [w / total for w in weights]
            try:
                cmds.skinPercent(sc, vtx, tv=[[j, w] for j, w in zip(JOINTS, weights)])
                changed += 1
            except Exception as exc:
                report[sc] = "ERROR on %s: %s" % (vtx, exc)
                break
        else:
            report[sc] = {"vertices_reweighted": changed, "max_influences": 4}
    return report


def apply_all():
    """Reset pose, then soften the rig. Returns a JSON-safe report."""
    cmds.undoInfo(openChunk=True, chunkName="SoftenRubberElbow")
    try:
        report = {
            "pose": reset_pose(),
            "weights": smooth_weights(),
            "mid_joint": drive_mid_joint_scale(),
        }
    finally:
        cmds.undoInfo(closeChunk=True)
    cmds.refresh(f=True)
    print(json.dumps(report, indent=2))
    return report
