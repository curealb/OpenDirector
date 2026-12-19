"""Print one versioned prompt edit for a published replacement batch without applying it."""
import argparse
import json
from pathlib import Path
from uuid import uuid4

from opendirector.domain.creation.commands import parse_command
from opendirector.domain.creation.project import ProjectSnapshot
from opendirector.domain.creation.replacement_prompts import segment_prompt


def prepare(snapshot, identities, segment, prompt):
    project = ProjectSnapshot.model_validate({k: v for k, v in snapshot.items() if k != 'turnReferences'})
    items = {str(item.id): item for item in project.canvasItems}
    group = items[identities['groupId']]
    item = items[identities['items'][segment]]
    if (not group.runDefinitionId or not group.runPlan or item.id not in group.runPlan.execution_order()
            or item.parentId != group.id or item.binding.role != 'generation' or item.binding.materialOverride
            or str(item.binding.objectRef.id) != identities['specs'][segment]):
        raise ValueError('Recheck the published group, segment and generation spec.')
    spec = next((s for s in project.generationSpecs if s.id == item.binding.objectRef.id), None)
    if not spec or spec.kind != 'video' or spec.promptContent is not None:
        raise ValueError('Expected a plain video prompt. Preserve rich prompt tokens separately.')
    refs = sorted((r for r in project.references if r.active and r.targetSpecId == spec.id), key=lambda r: r.order)
    if any(r.binding != 'pinned' and r.id != getattr(spec.parameters.h3Segment, 'guideReferenceId', None)
           for r in refs):
        raise ValueError('Inspect dynamic references before editing.')
    portraits = [str(r.source.assetId) for r in refs if r.binding == 'pinned' and r.source.kind == 'image']
    text = segment_prompt(prompt, portraits)
    if text == spec.prompt:
        raise ValueError('Prompt unchanged.')
    version = dict(objectType='generation_spec', id=spec.id, revision=spec.revision)
    return parse_command(dict(type='generationSpec.update', projectId=project.project.id, commandId=uuid4(),
                              expectedVersions=[version], payload=dict(spec={**spec.model_dump(), 'prompt': text})))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('snapshot', 'identities', 'prompts'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--segment', required=True)
    args = parser.parse_args()
    try:
        snapshot, identities, prompts = (json.loads(p.read_text(encoding='utf-8'))
                                         for p in (args.snapshot, args.identities, args.prompts))
        edit = prepare(snapshot, identities, args.segment, prompts[args.segment])
        print(edit.model_dump_json())
    except (KeyError, ValueError, OSError, TypeError, AttributeError) as error:
        parser.error(str(error))
