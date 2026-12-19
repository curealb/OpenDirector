"""Compare published segment steps with live references and frozen job inputs."""
from .canvas import GroupCanvasItem
from .generation import FollowingReference, resolve_h3_timeline_guide
from .project import ProjectSnapshot


GUIDE_MISMATCH = '请按已发布计划恢复锚点、导帧来源和帧顺序。'


def guide_matches(step, spec, donor):
    segment = spec.parameters.h3Segment
    if step.kind == 'anchor':
        return not segment or segment.guideReferenceId is None
    return (spec.parameters.videoMode == 'reference' and segment is not None
            and segment.sourceFrames == step.sourceFrames and donor == step.upstreamItemId)


def invalid_guides(snapshot: ProjectSnapshot):
    groups = [g for g in snapshot.canvasItems if isinstance(g, GroupCanvasItem) and g.runPlan]
    if not groups:
        return {}
    items = {item.id: item for item in snapshot.canvasItems}
    specs = {spec.id: spec for spec in snapshot.generationSpecs}
    refs = {ref.id: ref for ref in snapshot.references if ref.active}
    errors = {}
    for group in groups:
        for key, entry in group.runPlan.by_item().items():
            item = items.get(key)
            if (not item or item.kind != 'video' or item.parentId != group.id
                    or item.binding.role != 'generation'):
                errors[key] = None
                continue
            spec = specs[item.binding.objectRef.id]
            segment = spec.parameters.h3Segment
            ref = refs.get(segment.guideReferenceId) if segment else None
            donor = (ref.source.id if isinstance(ref, FollowingReference) and ref.targetSpecId == spec.id
                     and ref.role == 'reference' else None)
            if not guide_matches(entry.step, spec, donor):
                errors[key] = (spec.id, spec.parameters.videoMode, segment, ref)
    return errors


def frozen_guide_matches(entry, spec, references):
    if entry is None:
        return True
    try:
        guide = resolve_h3_timeline_guide(spec, references)
    except ValueError:
        return False
    donor = guide.sourceVersion.id if guide and guide.sourceVersion else None
    return guide_matches(entry.step, spec, donor)


def submission_matches(snapshot, spec, references, origin):
    if spec.kind != 'video':
        return True
    plans = [item.runPlan for item in snapshot.canvasItems if isinstance(item, GroupCanvasItem) and item.runPlan]
    if not plans:
        return True
    owners = {item.id for item in snapshot.canvasItems
              if item.binding.role == 'generation' and item.binding.objectRef.id == spec.id}
    return all(frozen_guide_matches(entry, spec, references)
               for plan in plans for key, entry in plan.by_item().items() if key == origin or key in owners)
