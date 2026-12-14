# Issue 721 candidate evidence

This directory contains controlled fixture evidence and a separately identified
real TOS/gateway run for the connection-owned TOS implementation. The original
controlled run did not call real services. Do not attribute the earlier local OSS
experiment to this implementation.

## Reproduction and corrected behavior

On base `bf9eedf60789bde54ed701dfde267c328943370b`, the failing-before adapter checks
record a POST with `contentTypes=["text"]` despite a prepared video reference.
The initial four targeted regressions failed (MP4, MOV, missing storage and failed
upload); the existing recovery control passed.

The candidate's built frontend and actual FastAPI application were run against
in-process HTTP transport doubles. The configured model is
`doubao-seedance-2.5` on the Ark task protocol. TOS signing, upload byte selection,
request construction, jobs, asset persistence and browser interaction use the
application implementations. The model double returns the repository's existing
three-second `tests/fixtures/timeline-text/visual-a.mp4`, unchanged; this is not an
AI-generated output or evidence of creative quality.

1. Upload/import that MP4, create a video generation node in reference mode, and
   attach the registered video.
2. Submit with no object storage. The UI shows the transport prerequisite and no
   job or provider request is accepted.
3. Edit the video service's Object storage section. Save explicitly synthetic
   fixture values for Access Key, Secret Key, Bucket and Region.
4. Submit once. The transport double receives one TOS PUT with the original bytes,
   followed by one Ark POST with `video_url` / `reference_video`.
5. The job succeeds, adopts the returned MP4 and remains present after reloading.
   Switch Chinese/English to inspect the storage explanation and result.

Artifacts:

- [Missing-storage rejection (Chinese)](missing-storage-zh.jpg)
- [Missing storage, connection setup and completed submission](storage-and-video-reference-workflow.mp4)
- [Workflow capture method and timing](storage-workflow-timing.json)
- [Video storage form (Chinese)](storage-form-zh.jpg)
- [Video storage form (English)](storage-form-en.jpg)
- [Completed controlled fixture (Chinese)](completed-zh.jpg)
- [Completed controlled fixture (English)](completed-en.jpg)
- [Reopened result (English)](reopened-en.jpg)
- [Sanitized same-run receipt and tested code blob identities](candidate-receipt.json)
- [Playable returned fixture](fixture-output.mp4)

The receipt's `codeBlobs` identify the runtime and frontend source when the
recordings were made. Signed query strings and fixture credentials are omitted.
The later CI follow-up restricts the storage prerequisite to the Ark protocol:
the shared preparation method also serves self-hosted video models. The recorded
Ark configuration takes the same branch; the upload and POST construction and UI
are unchanged. Historical blob identities are retained rather than rewritten.

## Expanded parameters and distinct real output

An additional real gateway run on `57b54de5f9ce929e25aa5073416477516f076279`
uses the same colored motion test video but requests a deep-blue background with
white glowing ribbons. The output visibly differs from the colored source and
retains related diagonal and dotted geometry. Resemblance does not establish exact
motion fidelity, and the result retains dots rather than being ribbon-only.

- [Parameter inspection and source/result playback](real-demo/parameters_reference_and_real_output.mp4)
- [Expanded parameter screenshot](real-demo/parameters-visible.jpg)
- [Reference original](real-demo/reference.mp4)
- [Actual generated result](real-demo/generated.mp4)
- [Sanitized real outgoing request and result receipt](real-demo/request-and-result-safe.json)

The first seven seconds show the model, prompt, reference mode, automatic ratio,
720P, five seconds and enabled audio. Source playback advances around 8–13 seconds
and generated playback around 14–19 seconds. This recording inspects an existing
successful result; it does not show submission, recovery or audible playback.
Continuous CUA frames retain their original timestamps; only bottom blank space
was cropped. No synthetic transitions or interpolated frames were added.

Temporary forwarding HTTP transports recorded a real successful TOS PUT of the
source bytes and one real successful POST with `video_url` / `reference_video`.
They forwarded actual service responses rather than replacing them. Signed URLs
and credentials are excluded from the receipt. The initial poll failed parsing;
continuing to query the original task recovered the result without resubmission.

## Validation limits

The subsequent real run used the user's private Guangzhou TOS bucket and existing
Ark-protocol gateway, with the exact `ByteDance-Seedance-2.5` model ID. The narrow
gateway alias changes were uncommitted at test time; the tested source identities
are recorded in [the sanitized real-service receipt](real-tos-receipt.json).
This is gateway acceptance, not a direct official Ark endpoint test.

One generation submission produced a 5.085-second, 1280x720 H.264/AAC result that
passed full FFmpeg decoding. A signed GET of the uploaded TOS object matched the
saved source video's SHA-256. The initial poll failed protocol parsing; continuing
to query the same remote task recovered the successful result without another
generation submission. The raw outbound POST was not captured in this live run;
the controlled transport tests separately inspect its `video_url` part.

- [Real generated result](real-tos-result.mp4)
- [Actual UI playback followed by reload](real-result-playback-reload.mp4)

The UI recording uses continuous CUA viewport captures and their original capture
timestamps, encoded as variable-frame-rate video without interpolated frames.
It shows playback before reload and restoration of the result and reference after
reload. It does not demonstrate playback after reload or audible sound. An
independent artifact review confirmed these limits and found no visible keys.
The missing-storage still image shows the visible rejection toast. The separate
controlled workflow recording shows that rejection, video-connection storage
setup, saving, submission and the completed result in generation history. Its
Access Key and Secret Key values are explicitly synthetic fixture values.

The latest Python selection, including the gateway alias regressions and Ark plan
model contracts and self-hosted admission, passed 268 cases. Seed Audio's full test module had two unrelated
Windows failures involving `composite:0` artifact filenames. Both were reproduced
on the pinned base with FFmpeg available. They remain failures and are not fixed
or counted as passes here.
