# System clipboard evidence

These captures use an isolated creation server and synthetic project content.
The baseline is `93bd25b08a53633c08a9d904b1043e8cf6c2de65`. The recording and
corrected screenshots use the build from `cd82ad1ae2294decdd3162806228922b2117bd86`.

1. Copy an image node. Copy `External clipboard en-US` from a separate
   text field, then paste it onto the canvas.
2. On the baseline, the canvas pastes another image. The system
   clipboard still contains the external text. [Baseline screenshot](before.png)
3. The candidate creates a text node containing `External clipboard en-US`.
   [Corrected screenshot](after.png)

The [video](clipboard.mp4) shows the same reproduction, cut and paste, menu
paste, screenshot and HTML image paste, and the project after reopening.
It also shows a large UTF-8 paste rejected before the canvas changes.
The model service is a fixture. The recording does not call a real provider.

The [browser regression](../../tests/browser/canvas_system_clipboard.mjs)
checks the same workflow in English and Chinese.

The [cross-tab screenshot](cross-tab-after.png) shows the destination project
after the source tab closed and the destination reopened. The
[cross-canvas browser test](../../tests/browser/cross_canvas_paste.mjs) verifies
the registered assets by fingerprint.
