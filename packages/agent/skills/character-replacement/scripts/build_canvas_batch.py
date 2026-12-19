"""Build validated creation batch and Pipeline files from an explicit material manifest."""
import argparse
import json
import runpy
from pathlib import Path
from uuid import uuid4

from opendirector.domain.creation.replacement_prompts import segment_prompt
from opendirector.domain.creation.commands import parse_command


frame_plan = runpy.run_path(str(Path(__file__).with_name("validate_frame_plan.py")))


def build(snapshot, plan, prompts, inputs, *, inspection=None):
    frame_plan["validate_plan"](plan, canvas=True, inspection=inspection)
    pid = snapshot["project"]["id"]
    assets = {asset["id"]: asset for asset in snapshot["assets"]}
    operations = []
    group, timeline, document, output = (str(uuid4()) for _ in range(4))
    items = {segment["id"]: str(uuid4()) for segment in plan["segments"]}
    specs = {key: str(uuid4()) for key in items}
    guide_ids = {row["id"]: str(uuid4()) for row in plan["segments"] if row.get("guide")}
    fps, width, height = (plan["delivery"][key] for key in ("fps", "width", "height"))
    seed = inputs["seed"]
    if len(items) != len(plan["segments"]) or set(prompts) != set(items) or set(inputs["sources"]) != set(items):
        raise ValueError("Provide one prompt and input per unique segment.")
    if "h3Segment" in inputs.get("parameters", {}):
        raise ValueError("Declare guides per segment.")
    locale = inputs["locale"]
    zh = locale == "zh-CN"
    if type(seed) is not int:
        raise ValueError("seed must be an explicit integer.")

    def ref(identity, kind):
        asset = assets[identity]
        if asset["kind"] != kind:
            raise ValueError(f"{identity} must be {kind}.")
        return dict(assetId=identity, revision=asset["revision"], kind=kind, fingerprint=asset["fingerprint"])

    def check_video(identity, frames):
        video = ref(identity, "video")
        meta = assets[identity]["metadata"]
        if meta.get("frameRate") != fps or abs((meta.get("durationSeconds") or 0) * fps - frames) > 0.5:
            raise ValueError(f"{identity} must cover exactly {frames} frames at {fps} FPS.")
        return video

    def add(kind, **payload):
        operations.append(dict(type=kind, payload=payload))

    def show(identity, kind, title, binding, index, parent=group):
        item = dict(id=identity, projectId=pid, kind=kind, title=title, binding=binding,
                    position=dict(x=24 + index % 4 * 360, y=504 + index // 4 * 280),
                    width=330, height=220, parentId=parent)
        add("canvas.show", item=item, **({"positionSpace": "parent"} if parent else {}))

    show(group, "group", inputs.get("title", "人物替换" if zh else "Character replacement"), dict(role="container"), 0, parent=None)
    if len(set(inputs["portraits"])) != len(inputs["portraits"]):
        raise ValueError("Use one portrait index per asset.")
    portraits = [ref(identity, "image") for identity in inputs["portraits"]]
    material_items = {}
    for index, identity in enumerate(dict.fromkeys([*inputs["sources"].values(), *inputs["portraits"], inputs["soundtrack"], inputs["master"]])):
        asset = assets[identity]
        item = str(uuid4())
        material_items[identity] = item
        show(item, asset["kind"], asset["name"], dict(role="material", objectRef=ref(identity, asset["kind"])), index)
    audio = ref(inputs["soundtrack"], "audio")
    duration = plan["totalFrames"] / fps
    resource = dict(asset=audio, title="原声音轨" if zh else "Delivery soundtrack", durationSeconds=assets[inputs["soundtrack"]]["metadata"]["durationSeconds"])
    if not resource["durationSeconds"] or resource["durationSeconds"] < duration:
        raise ValueError("Soundtrack does not cover the delivery.")
    master = check_video(inputs["master"], plan["totalFrames"])
    connections = [dict(id=str(uuid4()), sourceId=material_items[inputs["soundtrack"]], slotId="soundtrack", asset=audio)]
    add("editor.create", document=dict(id=document, projectId=pid, kind="timeline",
        inputConnections=connections,
        data=dict(fps=fps, width=width, height=height, tracks=[
            dict(id="visual", kind="visual", title="换人画面" if zh else "Replacement footage", clips=[]),
            dict(id="audio", kind="audio", title="原声音轨" if zh else "Delivery soundtrack", clips=[
                dict(id="soundtrack", resource=resource, start=0, inPoint=0, outPoint=duration),
            ]),
        ])))
    count_materials = len(material_items)
    show(timeline, "timeline", "交付时间线" if zh else "Delivery", dict(role="editor", objectRef=dict(id=document, kind="timeline")), count_materials)
    for index, row in enumerate(plan["segments"]):
        key = row["id"]
        frames = row["rawFrames"]
        parameters = dict(inputs.get("parameters", {}), seed=seed, videoMode="reference",
                          durationSeconds=frames / fps)
        if row.get("guide"):
            parameters["h3Segment"] = dict(guideReferenceId=guide_ids[key], sourceFrames=row["guide"]["frames"])
        if any(type(number) is not int or not 1 <= number <= len(portraits) for number in row["portraits"]):
            raise ValueError(f"{key} portrait indices must be between 1 and {len(portraits)}.")
        prompt = segment_prompt(prompts[key], [inputs["portraits"][i-1] for i in row["portraits"]])
        add("generationSpec.create", spec=dict(id=specs[key], projectId=pid, kind="video", purpose="generation",
            modelConfigId=inputs["modelConfigId"], prompt=prompt,
            parameters=parameters))
        show(items[key], "video", row.get("title", key), dict(role="generation", objectRef=dict(id=specs[key])), index + count_materials + 1)
    for row in plan["segments"]:
        key = row["id"]
        source = check_video(inputs["sources"][key], row["source"][1] - row["source"][0])
        selected = [source, *[portraits[number - 1] for number in row["portraits"]]]
        for order, asset in enumerate(selected):
            add("reference.add", reference=dict(id=str(uuid4()), projectId=pid, targetSpecId=specs[key], order=order,
                role="reference", binding="pinned", source=asset,
                sourceVersion=dict(objectType="canvas_item", id=material_items[asset["assetId"]], revision=1)))
        if row.get("guide"):
            add("reference.add", reference=dict(id=guide_ids[key], projectId=pid, targetSpecId=specs[key], order=len(selected),
                role="reference", binding="follow_current", source=dict(id=items[row["guide"]["segment"]])))

    clips, entries = [], []
    by_key = {row["id"]: row for row in plan["segments"]}
    for entry in plan["timeline"]:
        start, end = entry["source"]
        interval = dict(kind=entry["owner"], sourceStart=start, sourceEnd=end)
        if entry["owner"] == "generated":
            row = by_key[entry["segment"]]
            step = dict(kind="anchor")
            if guide := row.get("guide"):
                step = dict(kind="continuation", upstreamItemId=items[guide["segment"]], sourceFrames=guide["frames"])
            interval.update(itemId=items[row["id"]], shot=row["shot"], step=step)
            clip = dict(itemId=interval["itemId"], inFrame=entry["keep"][0], outFrame=entry["keep"][1])
            if "reverseLimit" in row:
                clip.update(reverse=True, frameLimit=row["reverseLimit"])
            clips.append(clip)
        entries.append(interval)
    assembly = dict(timelineItemId=timeline, outputItemId=output, clips=clips)
    anchors = [row for row in plan["segments"] if not row.get("guide")]
    if guide_ids and len(anchors) == 1:
        assembly.update(requireTimelineGuides=True, guideExemptItemId=items[anchors[0]["id"]])
    publication = dict(type="group.publishRun", projectId=pid, commandId=str(uuid4()),
        expectedVersions=[dict(objectType="canvas_item", id=group, revision=1)],
        payload=dict(groupId=group, assembly=assembly, planLocale=locale, planNotes=inputs.get("notes", ""),
                     plan=dict(source=master, fps=fps, frameCount=plan["totalFrames"], entries=entries)))
    parse_command(publication)
    group_item = operations[0]["payload"]["item"]
    group_item["width"] = 1488
    group_item["height"] = 552 + 280 * ((count_materials + len(items) + 4) // 4)
    right_edge = max((item["position"]["x"] + item["width"] for item in snapshot["canvasItems"]
                      if item["visible"] and item["parentId"] is None), default=-100)
    group_item["position"] = dict(x=max(0, right_edge + 100), y=0)
    batch = dict(type="creation.batch", projectId=pid, commandId=str(uuid4()), payload=dict(operations=operations))
    parse_command(batch)
    scope = dict(scope=dict(kind="group", groupId=group), cachePolicy="reuse")
    start = dict(type="pipeline.start", projectId=pid, commandId=str(uuid4()), payload=scope)
    parse_command(start)
    return {"publish.json": publication, "batch.json": batch, "pipeline-plan.json": scope, "pipeline-start.json": start,
            "identities.json": dict(groupId=group, timelineId=timeline, outputItemId=output, items=items, specs=specs)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("snapshot", "plan", "prompts", "inputs"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--directory", type=Path, required=True, help="New directory for the validated command files.")
    parser.add_argument("--inspection", type=Path, help="Independent JSON shot list.")
    args = parser.parse_args()
    try:
        inspection = frame_plan["read_inspection"](args.inspection)
        files = build(*(json.loads(getattr(args, key).read_text(encoding="utf-8"))
                        for key in ("snapshot", "plan", "prompts", "inputs")), inspection=inspection)
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        parser.error(str(error))
    args.directory.mkdir()
    for name, value in files.items():
        (args.directory / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(dict(directory=str(args.directory), files=list(files))))


if __name__ == "__main__":
    main()
