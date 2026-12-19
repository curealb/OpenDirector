"""Check local Pipeline delivery files against two trusted project snapshots."""
import argparse
import hashlib
import json
import runpy
from pathlib import Path
from uuid import UUID

from opendirector.application.creation.creation_canvas import asset_ref
from opendirector.application.timeline.creation_timeline import timeline_source_refs
from opendirector.domain.creation.project import ProjectSnapshot
from opendirector.domain.projects import ProjectError
from opendirector.media.workflow_assembly import verify_workflow_output

frame_plan = runpy.run_path(str(Path(__file__).with_name('validate_frame_plan.py')))


def find(objects, key, label):
    matches = [obj for obj in objects if obj.id == key]
    if len(matches) != 1:
        raise ValueError(f'Expected one {label} for {key}.')
    return matches[0]


def resolve(snapshot, ref):
    asset = find(snapshot.assets, ref.assetId, 'asset')
    if asset_ref(asset) != ref:
        raise ValueError(f'Stale asset {ref.assetId}.')
    return asset


def check_file(path, ref, label):
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    if ref.fingerprint != f'sha256:{digest}':
        raise ValueError(f'Wrong {label} file.')


def adopted(snapshot, item_id):
    item = find(snapshot.canvasItems, item_id, 'generation node')
    if item.binding.role != 'generation' or item.binding.materialOverride:
        raise ValueError(f'Expected adopted generation at {item_id}.')
    spec = find(snapshot.generationSpecs, item.binding.objectRef.id, 'spec')
    result = find(snapshot.results, spec.currentResultId, 'adopted result')
    job = find(snapshot.jobs, result.jobId, 'job')
    if (result.specId != spec.id or job.status != 'succeeded' or job.asset != result.asset
            or job.originItemId != item_id or result.role != 'primary'):
        raise ValueError(f'Unverified result at {item_id}.')
    resolve(snapshot, result.asset)
    return result.asset


def timeline(snapshot, assembly):
    item = find(snapshot.canvasItems, assembly.timelineItemId, 'timeline')
    if item.binding.role != 'editor':
        raise ValueError('Expected a timeline editor.')
    doc = find(snapshot.editorDocuments, item.binding.objectRef.id, 'document')
    if doc.kind != 'timeline' or [t.kind for t in doc.data.tracks] != ['visual', 'audio']:
        raise ValueError('Expected Pipeline visual and audio tracks.')
    visual, audio = doc.data.tracks
    if visual.muted or audio.muted or len(audio.clips) != 1:
        raise ValueError('Expected one active soundtrack.')
    return doc, visual.clips, audio.clips[0]


def verify(before, after, group_id, output, soundtrack, inspection=None):
    published = find(before.canvasItems, group_id, 'published group')
    group = find(after.canvasItems, group_id, 'delivered group')
    plan, assembly = group.runPlan, group.assembly
    if (before.project.id != after.project.id or not plan or not assembly or not group.runDefinitionId
            or published.runDefinitionId != group.runDefinitionId or published.runPlan != plan
            or published.assembly != assembly):
        raise ValueError('Missing or changed published plan.')
    rows = [dict(source=[e.sourceStart, e.sourceEnd]) for e in plan.entries]
    if inspection is not None:
        original = [r['source'] for r, e in zip(rows, plan.entries) if e.kind == 'source']
        frame_plan['check_inspection'](inspection, plan.frameCount, rows,
                                       frame_plan['ranges'](original, plan.frameCount, 'source'))
    old, _, original_audio = timeline(before, assembly)
    doc, clips, audio = timeline(after, assembly)
    data = doc.data
    if (doc.id != old.id or data.fps != plan.fps or len(clips) != len(plan.entries)
            or (data.width, data.height, data.fps) != (old.data.width, old.data.height, old.data.fps)):
        raise ValueError('Changed timeline or clip count.')
    if (audio.resource.asset != original_audio.resource.asset or audio.start not in (0, None)
            or audio.muted or audio.volume != 1 or audio.speed != 1 or audio.inPoint != 0
            or audio.outPoint != plan.frameCount / plan.fps):
        raise ValueError('Changed soundtrack or playback.')
    for snapshot in (before, after):
        resolve(snapshot, audio.resource.asset)
        resolve(snapshot, plan.source)
    check_file(soundtrack, audio.resource.asset, 'soundtrack')
    cursor = 0
    for index, (clip, entry) in enumerate(zip(clips, plan.entries, strict=True), 1):
        source_id = entry.itemId if entry.kind == 'generated' else None
        ref = adopted(after, source_id) if source_id else plan.source
        provenance = resolve(after, clip.resource.asset).provenance
        if (entry.sourceStart != cursor or clip.start is not None or clip.inPoint != 0 or not clip.muted
                or clip.speed != 1 or clip.outPoint != (entry.sourceEnd - cursor) / plan.fps
                or provenance.source != 'edited' or provenance.sourceItemId != source_id
                or provenance.editorDocumentId != doc.id or provenance.editorRevision != doc.revision
                or provenance.sources != (ref,)):
            raise ValueError(f'Unexpected clip {index} at frame {cursor}.')
        cursor = entry.sourceEnd
    item = find(after.canvasItems, assembly.outputItemId, 'output')
    if cursor != plan.frameCount or item.binding.role != 'material':
        raise ValueError('Incomplete delivery.')
    render = resolve(after, item.binding.objectRef).provenance
    if (render.source != 'rendered' or render.sourceItemId != assembly.timelineItemId
            or render.editorDocumentId != doc.id or render.editorRevision != doc.revision
            or render.sources != timeline_source_refs(data)):
        raise ValueError('Stale output provenance.')
    check_file(output, item.binding.objectRef, 'output')
    verify_workflow_output(output, fps=plan.fps, width=data.width, height=data.height, frames=cursor)
    return dict(frames=cursor, fps=plan.fps, cuts=[e.sourceStart for e in plan.entries[1:]],
                inspectionChecked=inspection is not None, output=item.binding.objectRef.fingerprint,
                soundtrack=audio.resource.asset.fingerprint)


def snapshot(path):
    data = json.loads(path.read_text(encoding='utf-8'))
    if isinstance(data, dict):
        data.pop('turnReferences', None)
    return ProjectSnapshot.model_validate(data)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('published', type=Path)
    parser.add_argument('delivered', type=Path)
    parser.add_argument('--group-id', type=UUID, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--soundtrack', type=Path, required=True)
    parser.add_argument('--inspection', type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(snapshot(args.published), snapshot(args.delivered), args.group_id,
                                args.output, args.soundtrack, frame_plan['read_inspection'](args.inspection))))
    except (OSError, ValueError, ProjectError) as error:
        parser.error(str(error))
