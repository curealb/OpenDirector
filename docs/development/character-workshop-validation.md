# Character workshop validation

Use a disposable project. Install the project dependencies, FFmpeg, FFprobe, Chromium and Playwright. Start the isolated API, Vite and browser workflow in separate shells with the source paths on PYTHONPATH.

```sh
python tests/browser/creation_server.py --workshop-fixture --port 8504
OPENDIRECTOR_API_URL=http://127.0.0.1:8504 npm run dev -- --port 5504
CREATION_WEB_URL=http://127.0.0.1:5504 node tests/browser/canvas/character_workshop.mjs
```

Set `WORKSHOP_TEST_OUTPUT` to an empty output folder. The workflow creates a portrait test pattern with an audio track, uses explicit model doubles, and exercises the actual upload, editor, project storage and FFmpeg export. Check that selection boxes follow the picture inside the letterbox, the selected candidate can be changed before adoption, and the adopted clip survives a reload. Inspect the exported MP4 and the English and Chinese screenshots. Run the Python suites for the workshop, dialogue, subtitles and visual prompt under `tests/python/creation` for request, timing and recovery cases.

The workflow downloads a video through the shared browser timeline renderer, checks that the export contains a video stream, an audio stream and audible source audio, reuses the render-only timeline document on repeat downloads, and checks that **Export video** creates a new editable timeline node and publishes its rendered MP4 through the timeline publication command. Set `WORKSHOP_RECORD=1` to also save the browser recording, then keep the recorded section from the result track through the export and reload for review.

The Python workshop suite measures hand-annotated cut boundaries against the detected segments (one-frame tolerance on synthetic cuts), verifies that manual split and merge stay available, exercises manual prompt input with no configured analysis model, checks that changing a character reference or source clears selected/adopted placements, that rebinding, moving an anchor or deleting an anchor rejects old candidates, that generic `editor.save` cannot change workshop sources, references, timing or placements, and runs the `workshop` Agent tool through detection, binding, generation, adoption and timeline return.

Keep the browser open while the workshop renders an export. The workbench creates and publishes the editable timeline; the shared timeline renderer performs the final MP4 encoding in this browser.

## Checking real generation

For each comparison save the input clip, segment boundaries, bindings, reference order, model, seed, resolution, actual request and raw result. Change one input at a time. Compare the raw result on the model clock and the restored candidate on the original clock. Check the first and last frames separately. Keep unbound segments unchanged. A successful job only confirms delivery.

- For an extreme close-up check the visible facial features and crop. For distant full figures compare head size against shoulders and neck. Compare focus, light falloff and shutter blur against a nearby edge at the same depth. A sharper face may look pasted on even when the identity is correct.
- For a turn check onset, profile, loss of face visibility and the final shoulder direction. In a crowd compare foreground occlusions, relative scale and depth. A passerby must leave on the original path without acquiring a target identity.
- For group motion compare the opening pose, hand contact, time of release, background entrances and camera motion. Check whether a state persists across a cut before assigning it to the next shot.
- For speech compare the visible mouth with caption changes and speech activity. A voice interval alone cannot identify the speaker. Mark ambiguous intervals as unresolved.
- For keyframe references compare the same prompt with and without the preview and check the untouched regions. A strong still can shift action timing, crop or sharpness. Repeat promising changes across seeds before treating them as general guidance.
