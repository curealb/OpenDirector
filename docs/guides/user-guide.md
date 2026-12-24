# User guide

[English](user-guide.md) · [简体中文](user-guide.zh-CN.md) · [Back to README](../../README.md)

## Choose how to create

On first launch, select **Get started** and connect a language model or a ready local assistant. Choose **Create with chat** to start with an idea. You can open model settings during the conversation to add image, video, or audio models as needed. Choose **Create on canvas** to see the canvas starting options. Your first canvas requires one image or video generation model. If you use Codex and have verified image generation, you can enter without adding an image or video API. If you have none yet, choose **Create with chat instead** on that step and add a model later from the chat. You can then enter an empty canvas, start selected tasks, import media, or open an example. If you start in chat, you can complete this setup the first time you switch to the canvas.

- In **Create with chat**, use the composer to describe a goal or attach a reference. Open **Conversation history** from the chat header to search and switch conversations in this project. Desktop chat also uses the full workspace. Switch projects from the top bar. Select **Float on canvas** to keep chatting while you edit. Press `Shift` twice to focus the composer.
- In **Create on canvas**, chat starts docked on the right of a wide workspace, taking up about a third of its width. The browser restores any saved dock side, width, and collapsed state. Hover over a docking icon in the chat header or focus it with `Tab` to see its destination, then activate it to switch sides.
- To float chat over the canvas, drag the chat title or select **Float chat**. Drag the floating title until the pointer reaches the left or right edge of the workspace. A preview shows where chat will dock when you release. Move away from the edge before releasing to keep chat floating, or press `Esc` to cancel the drag. You can also dock on either side using the icons in the chat header.
- In a narrow window, **Canvas** shows one area at a time. Use **Show canvas** and **Chat with AI** to switch between them.

[Watch how to dock chat, create nodes, and reopen the project (MP4)](assets/canvas-chat-docking.mp4)

Both modes share the same project, conversation, draft and attachments. Switching modes preserves the canvas view and keeps replies and generation tasks running without submitting them again.

You can switch modes while a reference is uploading. It will appear in the same conversation when the upload finishes. While cropping an image or editing a timeline, use **Chat** or **Canvas** in the editor header to switch and keep your unsaved edits. If an MP4 is rendering, leave the page open. You can switch modes and download or publish the finished video from the same editor.

Change the interface language in **Settings → General → Language**. In **Chat**, the settings button is in the top bar. In **Canvas**, it is at the bottom left. The assistant's reply language follows your question.

## Preview the same project in another browser window

Open the project menu and select **Open in new tab** next to the project. The preview uses the same workspace and disables editing controls. You can pan the canvas, inspect media, and play a saved timeline while the editing window stays open. Saved changes appear automatically.

Select **Edit in this window** to request edit access. In the editing window, select **Save and hand off** to switch roles or **Keep editing here** to decline. If the editing window is already closed, edit access is granted as soon as its lease is released.

## Connect models

On the welcome screen, select **Get started**. Set up a language model for the built-in assistant or choose an existing harness. Then check one or more tasks. Each checked task shows its saved models or opens its setup form if you have none. **Start creating** places a node for each checked task on the same canvas. **Import media** opens the file picker. **Open an example canvas** opens an editable example project directly, with download progress in step two. Cancelling keeps your task selections. You can add more models in Settings anytime.

Choose **Generate an image** to configure an online service or select **Set up a local image model**. The desktop app and local model downloads are separate. Return to image setup to keep an unfinished online form, or select a ready local model. Chat, images and voice-over may use different accounts and credits. Signing in to an assistant alone does not give the other services a balance.

**Connect DeepSeek Harness Desktop**. Select **DeepSeek Harness** on the welcome screen when it is ready. If OpenDirector cannot find `dsh`, open DeepSeek Harness on the computer running the OpenDirector service. Choose **Apps → Manage dsh command → Install**. Sign in if prompted. Return to the welcome screen or the harness list to check automatically, or select **Check again**. You can keep OpenDirector running throughout setup.

**If DeepSeek can chat but cannot run a command**, check the folder shown under the failed reply. The path starts at `agent-work` under OpenDirector’s state directory. Check only your account’s read and write access there. If dsh could not start, check permission to run it. A tool failure after startup can occur after other work has already run. Review existing jobs first. Use **Edit and resend** on the original message to review the input and send it again when safe. OpenDirector does not automatically retry or request full access.

For external agent harnesses (Codex, OpenCode, Claude Code, DeepSeek Harness, JiuwenSwarm, Pi, Antigravity and WorkBuddy Code), OpenDirector checks the backend's `PATH` first, then common CLI installation directories. These include user bins, npm/nvm, Bun, Volta, Windows Scoop and Python Scripts, and macOS Homebrew and user Python bins. It also checks Codex desktop installs, OpenCode's `.opencode/bin`, Claude's `.claude/local`, Pi's `~/.pi/agent/bin`, Antigravity's `~/.gemini/bin`, the WorkBuddy desktop app's bundled CLI directory, and configured npm, pipx and uv bin directories. It checks known directories without scanning the whole disk. Finding a CLI does not establish authentication or configuration readiness. For other locations, add the CLI directory to the backend's `PATH` and restart the backend.

The desktop **Default** agent uses the bundled Pi runtime and the language model you saved in OpenDirector. You do not need to install Pi, sign in to Pi, or reenter your model settings. Open an existing conversation and send your next message. The first turn after the upgrade uses the conversation saved in the project. Earlier turns retain their OpenCode traces.

Choose **Pi** or **OpenCode** under external harnesses to use your own CLI and its settings. Source and standalone Python installations still use bundled OpenCode for **Default**.

Antigravity has been verified on macOS only. On Linux and Windows, whether `agy` applies OpenDirector's sandbox policy is unverified. Antigravity keeps its conversations in the global `agy` history under `~/.gemini/antigravity-cli/`.

WorkBuddy Code runs the `codebuddy` or `cbc` executable. Install the standalone npm CLI with `npm install -g @tencent-ai/codebuddy-code`, or use the CLI bundled with the WorkBuddy desktop app. Run `codebuddy` in a terminal and sign in with `/login`, then check again in OpenDirector.

Open **Settings → Model connections**. Add models for chat, image, video, or audio generation as needed.

Connect an external Harness in the AI assistant, then open **Settings → Model connections → External Harness** to configure its generation capabilities. Save your choices and verify each capability you want to use. Verified text sources appear on text nodes. For an external Harness, **Target length (tokens)** is a suggestion in the prompt. The node keeps the full reply even when it exceeds that target. Verified Codex image generation appears on image nodes and in the assistant media picker. The canvas and the assistant use the capabilities of the active Harness. Existing nodes retain their source and content. If the source is unavailable, select an available one in the model picker before generating again. Verifying or rechecking a capability generates a short text or one image and may use your account quota. Images generated in the project are saved to its asset library. Refresh the capability status after changing the CLI installation, account, or default model. Use **Verify again** if the capability still shows **Available** after you change accounts.

For each new generation or manual retry, the canvas and assistant use the model currently selected in the assistant for that Harness. When you retry after changing the model, the new attempt uses the new selection. Existing jobs keep their execution history. With the assistant set to follow the CLI default, generation uses the current Harness default. A change of default alone does not require another test generation. Before sending a request, OpenDirector checks authorization, verification, the required tool and the inputs the model supports. If the model cannot read a reference image, the job stops before sending it. You can still generate from text alone. If the runtime reports that you need to sign in again, your previous verification expires. After signing in, verify the capability in Settings and submit a new job. The old job will not be sent automatically. A job with a saved output can recover that output without starting another CLI generation.

For optional Kling 4.0 and Flash video generation, follow [Generate videos with Kling](kling-video.md). Both support text, first-frame, and image-reference generation. Standard Kling 4.0 also supports first-and-last frames. Adding the service preserves your existing model selection.

1. Choose the connection type and API protocol.
2. Enter the service URL, Model ID, and the credentials or authentication method required by the service.
3. For video models, check the adapter, supported modes, resolutions, and durations.
4. Save the model, then select it in the generation panel or chat.

Use the following guide to check the configuration fields:

| Field | What to enter |
| --- | --- |
| Connection type | Choose **Provider API** or **Self-hosted service** to match your service |
| API protocol | Choose a protocol that matches the service's actual API and the model category; matching names alone do not guarantee media compatibility |
| Service URL (Base URL) | Enter an address reachable from the machine running the application; for an SSH tunnel, use the locally forwarded address |
| API Key | Enter the key required by the service. If the service does not require authentication, select **No key required**; a placeholder key is unnecessary |
| Model ID | Use the model name actually exposed by the service; select it with **Fetch models** or add it manually |

A service can provide multiple models within the same category. After entering its URL and authentication settings, click **Fetch models**, search for and select the models you need, then save. Use **Add manually** for models that are not listed. Chat models can be tested individually in the list. The service URL and credentials are stored once and can be updated together by editing the service. Deselecting a model removes its configuration; wherever that configuration was selected, you will need to select a model again.

The service URL and Model ID must match your model service. Self-hosted service URLs typically include `/v1`; use the model name actually exposed by the service as the Model ID. For third-party services, follow the information provided by the service.

Self-hosted video connections default to the asynchronous `/videos` API. If an existing vLLM-Omni service appears as local H3, open **Settings → Model connections → Video model → Manage**, select **vLLM-Omni video API** and save. This keeps the address, credentials and selected models.

For MiniMax assistant chat, open **Settings → Model connections → Chat → Add service** and choose **MiniMax (China)** or **MiniMax (Global)**. The preset selects both `MiniMax-M4` and `MiniMax-M3.1-Flash` and fills `https://api.minimax.cn/v1` or `https://api.minimax.io/v1`. Enter the API key for that platform, test the models you want to use, then save and choose one in the Default Agent. **Auto** uses MiniMax’s default thinking level. [MiniMax OpenAI SDK guide](https://platform.minimax.io/docs/api-reference/text-openai-api)

Kimi assistant chat is billed in two separate ways, each with its own key and base URL, so pick the row that matches your account. **Moonshot Kimi Open Platform** is pay-per-token: enter a mainland key from the Moonshot open platform and the preset fills `https://api.moonshot.cn/v1`. **Moonshot Kimi Code subscription** draws on a Kimi Code Plan quota instead: enter the key issued with that subscription and the preset fills `https://api.kimi.com/coding/v1`. Keys are not interchangeable between the two. In both cases **Fetch models** lists the models that key can reach, such as `kimi-k3` and `kimi-k3.1-pro`. Neither preset covers the international endpoint; add that one as a custom OpenAI-compatible service with its own base URL. [Moonshot platform documentation](https://platform.kimi.com/docs), [Kimi Code provider configuration](https://moonshotai.github.io/kimi-cli/en/configuration/providers.html)

For Alibaba Cloud Model Studio, open **Settings → Model connections** (or the first-run model setup), choose **Alibaba Cloud Model Studio (Beijing)**, and enter one Model Studio API key. The same preset covers chat, image generation, video (HappyWan), and speech synthesis, and all four modality sections appear directly in the service form: chat defaults to `qwen3.8-max`, speech defaults to `qwen3-tts-flash`, and image and video each start with one randomly selected supported model. Other preset models stay available to select manually, and **Add manually** accepts a custom model id in the UI; saving image, video, or speech configs still validates supported media model ids while chat accepts out-of-preset agent ids. Clicking **Save service** (or **Save and continue** in first-run setup) saves all four modalities together; the first saved chat model becomes the agent's default. The preset fills the Beijing compatible-mode URL, and you can enter the Singapore compatible-mode URL or a workspace Base URL ending in `/compatible-mode/v1` in the language-model editor (media services use the equivalent workspace address). The API key must belong to the same region or workspace: the key link opens the console for the detected region (Beijing, Singapore, Tokyo, Frankfurt, Virginia, or Hong Kong) and changing the canonical region clears the key field. [Alibaba Cloud endpoint guide](https://help.aliyun.com/en/model-studio/compatibility-of-openai-with-dashscope)

For a self-hosted chat service, allow at least 8192 tokens of context: the
application sends `max_tokens: 8192`, so a smaller `--max-model-len` (for
example vLLM's 4096 default) rejects every request with HTTP 400.

For vLLM-Omni video connections, enter fractional seconds directly, for example `6.583333`. The CLI accepts `opendirector video create --duration 6.583333` together with the other required options. Read `opendirector video create --help` and `opendirector model list` first; `inputRules.fractionalDuration` identifies support, and each output's duration list defines the allowed range. H3 can align output to its supported frame count, so inspect the actual result duration before assembling segments.

Self-hosted H3 models add four ways to condition a video. Continue and keyframes work on native MiniMax-H3 and on models using the FastH3-Omni request shape; the other two are as noted:

- **Continue**: generate a video with the model, choose **Extend** on it, and the next clip continues from where it ended, picture and sound. This only continues clips this same service generated and still holds; for an uploaded video, **Extend** opens in Universal reference mode with the video as a reference, on models that accept reference videos (the FastH3-Omni request shape does; native MiniMax-H3 does not).
- **Keyframes**: in Universal reference mode, each connected image shows a time box above the prompt. Give an image a time and the video shows that picture at that moment; leave it empty and the image stays an ordinary reference. Up to eight keyframes, each earlier than the end of the video and at least 1/24 second from the others (a keyframe is pinned to one frame), and at least one image or video must stay unpinned. Copying the node together with its pictures keeps the times. The CLI takes `opendirector video create --keyframe ITEM_UUID@SECONDS`.
- **Redraw part of a video**: **Partial reshoot**, **Video edit** and **Subtitle erasure** redraw a time span or a boxed region and keep the rest of the clip. On a model that uses the FastH3-Omni request format, a boxed redraw is generated twice to bring the change to the start of the clip, which takes about twice as long. The change can still arrive up to a couple of seconds into the clip; run the edit again if it does.
- **Structure control**: connect a depth video and choose structure control, as before. This needs a service started with the ControlNet weights and is available on the FastH3-Omni request shape.

Structure control, continuation and keyframes cannot be combined in one generation.

To use few-step H3 adapters such as Pika Flex Turbo, which need a LoRA and their own step count on every request, or to offer several such variants from one vLLM-Omni server, see the [video gateway](video-gateway.md) that starts with OpenDirector.

For detailed video settings, see [Video model capability configuration](video-model-capabilities.md). When no explicit output specification is provided, use **Auto** or **Service default duration**.

Automatic region selection in images and video matting require a model with segmentation capabilities. Image generation and editing still require the corresponding generation or editing model.

Creative panels show only the models missing for your task. If a compatible model is already connected, continue editing. You can paint image selections without a segmentation model. To edit an existing service, open **Advanced settings**.

Select a video node and choose **Cut & crop**, **Quality & compression**, **Rewrite**, **Subject & structure**, or **Audio**. On narrow screens, open **More** to see the remaining groups. Select an action marked **Setup needed** to connect its models. The label disappears once connected, and the action stays in place.

In **Subject & structure**, choose **Video matting** for a black, green, or transparent background or a white-on-black mask. Choose **Structure & subject depth** and set **Output** to **Subject depth** to get the subject’s depth on black. Generating runs tracking and depth models and adds only the final video to the canvas.

To reuse a mask, select the original or its depth video and choose **Apply mask**. A sole match is automatic. Choose the subject if several match. For an imported mask, select both videos and identify the mask. They must align frame by frame. Local compositing preserves brightness by default and offers optional stretching.

For example, choose **Rewrite → Partial reshoot**. If you have no model for editing a video region, the panel recommends MiniMax H3. Choose **Connect model**, then select a saved service to check it automatically. For a new service, enter its URL and an API key if required, then choose **Check service**.

The panel selects a single match automatically. If several models match, choose one under **Compatible models**. A service that lists only SAM 3 offers no matches for partial reshoot. Choose a different service. For custom model aliases or services without a model list, open **Advanced settings** to configure the model manually.

If the same service provides all missing models, select **Use one service for all models**. Choose **Connect and continue** to save the configuration and return to your task. Retry only the connections that failed. The check reads the service’s model list and compares it with supported adapter capabilities. It does not upload media or run inference.

When all required models are connected, the panel returns to your original inputs. Review them and choose **Generate** when ready.

**Ready to submit** beside the title means the current configuration and inputs allow submission. The remote service may still fail during processing.

To generate music, add an audio model with the **vLLM-Omni music** protocol, for example `m-a-p/YuE2-3B` or `MiniMaxAI/MiniMax-Music3` served by `vllm serve <model> --omni`. An audio node that uses it takes a style description as its prompt, optional lyrics (leave them empty for an instrumental piece) and a maximum length of 8–360 seconds; the model may end the piece earlier. Each generation draws its own seed, so generating again gives another take; the seed is kept with the job, and a job resumed after a restart renders the take it was accepted with. Speech models keep reading the prompt aloud.

To make music from a reference recording, connect an audio node to a YuE2 music node and also add an audio model with the **vLLM-Omni score** protocol: SheetSage2 served by vLLM-Omni's `tools/sheetsage2_serve.py` (see its SheetSage2 recipe). The recording is first transcribed into a score, then YuE2 renders that score in the new style, following its melody only (the default) or its melody and chords. Lyrics work as without a reference: write them to the reference's phrasing, or leave them empty for an instrumental piece. This keeps the tune, not the original voice or sound. Without a connected recording, music is generated from text alone.

To use **Depth video** on a video, add a video model with the **vLLM-Omni depth** protocol, for example `depth-anything/Video-Depth-Anything-Small` served by `vllm serve <model> --omni`. The tool turns a clip of up to 30 seconds into a grayscale depth video at 480P or 720P, frame for frame, with near objects bright and far ones dark, ready to use as a motion and structure reference. The depth model does not generate video.

**Structure reference** turns a video of up to 30 seconds into a reference for regenerating it with the same motion, timing and camera: a video aligned frame by frame with the source, in which the scene is rendered as gray relief and each tracked subject (people by default; name other subjects separated by commas) gets one fixed solid color. The source's faces, clothing, materials, lighting and colors are not kept. Frame rate and duration match the source, and so does the frame count of a constant-frame-rate clip; a variable-frame-rate clip is first resampled at its nominal rate, so the structure reference lines up with the source by time. The output is silent and capped at 8 Mbit/s. It needs both a segmentation model that can track through video (such as SAM 3) and the depth model above. The structure reference is an ordinary video asset: connect it to a video node as a reference video so the new footage follows the source's motion, pacing, camera and scene structure, and set the new character and style with reference images or the prompt. The structure reference is rendered from per-frame depth and masks. It is not an editable 3D scene and does not infer occluded limbs. When no person is found for the default subject, the result still contains the scene. Agents and the CLI run the same task with the `video_structure_reference` and `structure_reference_task` tools or `opendirector video structure-reference` and `video structure-reference-task` (see the [CLI guide](cli.md)).

**3D blockout** rebuilds a clip of up to 30 seconds in 3D and renders it from the source camera: the scene becomes gray geometry and each person a body model in one fixed color (the first person red), with the same frame rate and size as the source and no sound. The frame rate is read from the gaps between the source's frame timestamps, not from the container's own guess. A constant-frame-rate clip keeps its frame count; a variable-frame-rate clip is resampled at that rate, so the blockout lines up with the source by time. It needs three models: a segmentation model that tracks through video (SAM 3), **Depth Anything 3** on the **vLLM-Omni depth** protocol (for example `depth-anything/DA3-LARGE-1.1`; it estimates the camera of every frame and the scene's depth), and **SAM 3D Body** on the **vLLM-Omni 3D body** protocol (for example `jetjodh/sam-3d-body-dinov3`; it reconstructs each tracked person's pose in meters). A Depth Anything 3 configuration serves video blockout only, not depth motion capture. The scene is built from the estimated depth of up to eight frames with the people, and what they hold, removed, so it stays fixed while the camera moves; areas the depth model is least sure of, such as sky and distant foliage, are left as background. Depth Anything 3 measures depth in a unit of its own, so each person's depth is matched to the depth of their own pixels and the scale in meters is recorded. When no person is tracked there is nothing to set the scale, and the layout says so (`unit` is `depth_model_unit`). Next to the video, the tool saves a layout file (named after the source, `<source>-blockout-layout.json`) with every frame's camera, the scale, and each person's position and body parameters per frame. Its frame `i` is at `i / fps` seconds of the source; `timeline` records the source's own frame count, whether any output frame shows another source frame than its own number, and in that case `sourceFrameOf`, the source frame each output frame shows. The layout's intrinsics and boxes are in the pixels of its own `width` and `height`; for a source above 720 pixels on the short edge that is the working size, smaller than the video. A clip may hold at most 8,192 person-frames (each person on each frame counts once; for example 4 people over 2,048 frames). Bodies that the tracker does not follow, objects other than people, and limbs hidden throughout are not reconstructed, and the layout cannot be edited on the canvas yet. Use the blockout as a reference video so new footage follows the source's motion, timing and camera. Agents and the CLI run the same task with the `video_blockout` and `blockout_task` tools or `opendirector video blockout` and `video blockout-task` (see the [CLI guide](cli.md)).

In **General** settings, you can switch themes and adjust the watermark removal option. Watermark settings affect only content generated afterward, and the actual effect depends on support from the model service.

### Alibaba Cloud Model Studio image, video, and speech

The unified **Alibaba Cloud Model Studio** preset works across chat, image generation, video, and speech synthesis with one regional API key. In **Add service**, choose **Alibaba Cloud Model Studio (Beijing)**, then paste the pay-as-you-go **Base URL**
and **API Key** from the same region or workspace in the Model Studio console. Check the detected workspace
and region. Open **Advanced connection settings** to see the request URL. The service form shows chat, image, video, and speech modalities inline with one supported preset model checked by default for each; keep that default or choose another supported model, then save once to enable them with the same key. Select `happywan` or `happywan-prime` for video, then choose the model in a video node or ask the Agent to use it. Use **First/last frame**
for either frame or both, **Reference** for mixed media, and **Edit video** or
**Extend video** with a single source video. When editing, you can also attach reference images and audio. **Save final frame** adds a JPEG
to the same generation's version history. [HappyWan API reference](https://docs.bailian.console.aliyun.com/zh/model-studio/happywan-video-generation-api-reference)

In Beijing, Prime defaults to 1080P. Choose 4K in Generation settings to enable HDR. The output is an MP4 with 10-bit HEVC video. For text input, 16:9 selects UHD and 17:9 selects DCI. Frame-guided generation cannot request these two 4K formats. Editing and extension follow the source aspect ratio.

![Search for happywan in the video model picker and select happywan-prime](assets/happywan-en-US.png)

## Make your first short film

In first and last frame mode, open a frame slot and choose an image under **Project images**. The choice connects the image to that slot. Available slots depend on the video model.

Start by generating and exporting a single shot, then expand to more clips.

1. **Connect models**: In **Settings → Model connections**, configure the image and video models you need. Add an audio model if you want narration.
2. **Prepare an image**: Create an image node and generate an image, or upload one you already have. For example, try “a street on a morning after rain, soft morning light, reflections on the ground.”
3. **Generate a video**: Create a video node, choose a video model, and connect the image node containing your image as a reference. Describe the motion using a mode the model supports, then generate. Check progress and results in **Generation history**.
4. **Refine your assets**: Check the result and edit the image or video as needed. For narration, create an audio node, enter the text to be read aloud, and choose a voice supported by the service.
5. **Arrange the timeline**: Create a timeline node and open its editor. Add your prepared visuals and audio, adjust their order, start and end points, speed, and volume, then preview the result.
6. **Download your film**: Click **Render MP4** and keep the page open until it finishes. Download the result or add it to the canvas.

You can also [chat with AI](#chat-with-ai) first to develop ideas, save text, or generate assets, then continue editing on the canvas and timeline. If something fails, check the [generation task status](#monitor-and-manage-generation-tasks) and identify the cause before deciding whether to submit again.

## Create and manage canvases

The first launch creates an untitled canvas. Later launches can restore the most recently used project.

- Click the project name at the top left to rename it. Press `Enter` or click elsewhere to save, or press `Esc` to cancel.
- Click the arrow next to the name to switch projects. Choose **New canvas project** to create one.
- In the canvas toolbar, select **Text**, **Image**, **Video**, **Audio**, **Timeline**, or **Subject** to create that type of node in one step. To place it at a particular spot, double-click that spot on the empty canvas and choose its type. With the canvas focused, press `T` to add a text node directly.
- To explore a complete project, select **Browse example canvases** on an empty canvas or **Example canvases** in the project menu. The list shows sample sizes and download progress, and offers manual download links where available. Importing a sample opens a new project. A ZIP containing one `.canvas` file is unpacked automatically. If a download returns a webpage, the picker reports the error.
- To connect a generation model, open **Settings → Model connections**.
- Right-click empty canvas space to create a node, paste, undo, or redo.
- To copy nodes between tabs in the same browser profile, select them and press `Ctrl+C` (`⌘C` on Mac). Wait for the copy confirmation, then focus the destination canvas and press `Ctrl+V` (`⌘V` on Mac). You can also right-click the canvas and choose **Paste** if your browser allows clipboard access.
- Focus the canvas and paste text, a screenshot, or media files from your clipboard to add them as nodes. Copy a text node to paste its text into another app.
- Click **Upload** on the left or drag files onto the canvas to add assets. Click **Asset library** to choose existing material.
- Single-image HEIC and HEIF photos are supported; multi-image files and sequences are rejected. OpenDirector retains the original file and creates an oriented, full-resolution PNG for browser display. Downloads, canvas archives and timeline media packages retain the original. Files must decode successfully and contain at most 25 million pixels. If an original is unavailable, exporting reports an error instead of substituting the display preview.
- Double-click a node's name to rename it. Double-click its content to open the appropriate editor or preview.

The canvas saves automatically. Before closing it or switching projects, check that the top-left status reads **Saved locally**. If saving fails, keep the page open and follow the error message.

## Generate content and add references

Type `@` in a generation prompt to see connected canvas sources first. The **Connected** label applies to the current node.

1. Create a text, image, video, or audio node, then click it to open the generation panel.
2. Choose a model, enter a prompt, and set the available parameters.
3. Connect a source node that has content to the target node, or type `@` in the input field to select reference assets.
4. Check the references and parameters, then generate. When the task finishes, view its result in the node or **Generation history**.

In an image or video node, enter a draft and click the **Optimize prompt** wand below the editor. Optimization follows the model selected in the Agent panel, including the CLI default for Codex and Claude Code. H3 and Seedance 2.0 video models use their built-in skills. MiniMax-H3-Image uses its reference-image editing guide when images are attached and its text-to-image guide otherwise. In model settings, enable the input types supported by the model's API. OpenDirector sends full-length videos to models with video input and samples frames for models with image input only. Audio files and video soundtracks are sent only when the model accepts audio. Press Ctrl+Z (Command+Z on Mac) to undo the replacement. Edit the text to optimize it again. Optimizing a prompt does not submit a generation job.

For GPT Image models, open **Generation settings** and choose **Quality** from **Auto**, **Low**, **Medium**, or **High**. **Auto** keeps the service default. The choice is saved with the project and frozen when a task is submitted. Changing it later affects subsequent tasks. Other image services do not show this option. Standalone image tools retain their service default. The Agent can set the same value through `parameters.quality` in the image generation spec.

After typing `@`, use the up and down arrow keys to select an asset, the left and right arrow keys to switch categories, `Enter` to insert, and `Esc` to close the picker. References are inserted into the text as single units. Removing the last reference to a source also removes its corresponding reference connection.

The picker shows the first frame for saved video nodes. If a preview is unavailable, the video icon appears and the reference remains selectable.

When an image or video node is connected to a text node with content, the prompt may stay blank: generation uses the text as is as the prompt, and anything typed in the prompt is added to it. Connected text carries no "Reference N: title" label; only text inserted with `@` keeps its label so the inline mention points at it. One text node can feed several generation nodes that use different models, and they all pick up edits to the text. Speech and music never read text references and still need their own text or style.

An empty node must first receive an upload, saved text, or generated content before it can serve as a valid reference for other nodes. When uploading a node's own content, the file type must match the node. To add references, use connections, `@`, or the reference controls in the generation panel.

**MiniMax-H3-Image / MiniMax-H3-Image-Highspeed** can mix HEIC, HEIF, PNG, JPEG and WebP references in the selected order, through the canvas or Agent commands. Both use the original project assets. Each edge must be 128–8192 pixels, the long-to-short edge ratio at most 4:1, and there can be at most 16 images. The complete Base64-encoded request must fit within 64 MiB; oversized inputs are rejected without automatic compression. Other models retain their own format restrictions.

For video generation, choose a mode supported by the model:

- **Multimodal references**: Add image, video, audio, or text references supported by the model.
- **First and last frames**: Connect up to two image sources and assign them to the first- and last-frame slots. Last-frame support depends on the model's capabilities and the guidance in the interface.
- **Continuation**: Select a model that supports continuation and a source video. If the service restarts or the source is no longer available, you may need to regenerate the source video.

For audio generation, enter the text to be read aloud in the prompt. Supported vLLM-Omni speech models, MOSS Open Platform, and MiniMax Official Speech offer **Voice library** beside the model controls. The library opens above the composer with **All voices**, **My voices**, and **Favorites**. Click a compatible voice’s name to select it. When a preview is available, click the circular play button to listen. When a compatible voice has no preview, its icon and card background also select it. Metadata filters appear only when supplied by the service.

On MOSS Open Platform, select the stable `moss-tts-1.5-flash` or `moss-tts-1.0-pro` model, or choose its dated snapshot to pin a version. All four use the same voice library on a given account connection. The library shows up to 150 MOSS voices per page. Use **Next page** and **Previous page** to browse. The **Favorites** tab shows saved voices from across the catalog. If an older favorite needs voice details, the library finds them in the background.

Use **Search voices** to match part of a voice name across pages in the active tab. Matches appear as pages load, and the library keeps looking for more until it reaches the last page. Switching tabs keeps your query and returns to the first results page. Use **Clear search** to stop searching and return to browsing in that tab.

For MiniMax, choose **Settings → Model connections → Audio → Add service → MiniMax Official Speech**, enter your mainland China API key, and save `speech-2.8-hd` or `speech-2.8-turbo`. The preset uses `https://api.minimax.cn/v1`. Unsupported model IDs are rejected when saving the service; choose a supported model from the preset. In an audio node, select that model, choose a system voice from **Voice library**, and enter up to 3,000 characters. MiniMax recommends streaming for longer text; this integration uses non-streaming synthesis. Reference assets, voice cloning, voice design, and deletion are not supported by this integration. The system voice API does not provide previews; selecting a voice does not start a paid synthesis request. Compatible MiniMax speech models on the same account connection retain the selection.

MiniMax speech uses the [synchronous T2A API](https://platform.minimax.cn/docs/api-reference/speech-t2a-http) and saves an MP3 in the project. A saved result URL permits download recovery without another synthesis request, even after removing the model configuration. The provider's URLs expire after 24 hours; an expired link cannot be recovered locally. An unknown submission is not retried automatically. This integration covers the mainland China endpoint; international endpoints and real-account availability need separate verification.

![MiniMax system voice selection with a mocked catalog](images/minimax-speech-voices-en-US.png)

Choose **Create voice** to upload a local recording, name it, and review its playback, format, size and duration before submitting. Managed Breeze prefills an editable local recording ID. Other vLLM-Omni services require the consent recording ID. Breeze and Drama3 also require the transcript. MOSS-TTS-Nano needs a registered voice with reference audio: a listed `default` voice is insufficient. This upload registers the voice with the selected service without adding a canvas reference node.

On Zhipu BigModel Open Platform, select `glm-tts`. The library lists the seven documented system voices and the voices cloned on that account. To clone a voice, upload a 3–30 second MP3 or WAV recording of at most 10 MB; the recording transcript is optional but improves similarity. OpenDirector deletes the uploaded sample from the account after registration. Each request reads at most 1,024 characters, and references are not accepted. Cloned voices can be deleted from the library.

The same provider also offers conversation models: select the Agent category and the preset preselects the supported GLM chat models without contacting the service, as described under model connections.

Selected voices are saved in the project; favorites are saved as browser preferences. Both are scoped to the configured service and account. Compatible models sharing a service can retain the selection; another service or account requires its own registered voice. Use a voice’s secondary menu to copy its provider ID or delete an uploaded voice where supported. Deletion requires confirmation; MOSS deletion is unavailable until its API supports it. Service errors are shown without credentials; an unsupported model keeps its existing voice controls.

Agents use the same validation through `voice_list`, `voice_create`, and `voice_delete`. The [business CLI](cli.md) also exposes `voice list`, `voice create`, and `voice delete`.

## Monitor and manage generation tasks

Open **Generation history** at the top right to view task progress, results, and failure details.

- You can request cancellation of queued or running tasks.
- For recoverable interrupted tasks, choose **Continue checking the original task**.
- If the submission status is unknown, first check whether the server accepted the task before deciding to generate again. This avoids duplicate submissions.
- After changing the service URL, model, or protocol, you may no longer be able to query older tasks.

## Chat with AI

Codex web search citations appear as numbered source links when the search result supplies a matching source. Copying a reply keeps those links in Markdown. Saved replies can recover sources from their corresponding local run traces without changing the original text; if the trace or source is unavailable, the reply shows **Source unavailable**. Incomplete citations remain hidden while a reply is streaming and show that message if the reply ends without a complete citation. Literal examples inside code remain unchanged.

Click a source number to view its full URL in a bordered information card, then choose **Copy link** or **Open link**. Close the card with the button at its top right, by pressing `Esc`, or by clicking outside it.

Use the chat in either creation mode, select a chat model, and describe what you want to create. If the chat is collapsed in **Canvas**, click **Chat with AI** to reopen it. You can upload, drag and drop, or paste assets, or type `@` to reference canvas content. The assistant can save text as requested and call configured generation models to create assets.

In chat you can also choose or drop a `.docx` script up to 8 MiB and remove it before sending. The browser only checks the `.docx` type and 8 MiB size; the server validates the document package and body when the file is uploaded and again when the assistant reads its paragraphs and simple tables through that turn's asset ID, rejecting corrupt, spoofed, empty or oversized files with bilingual reasons and next steps. Uploading or reading does not change the canvas or timeline or create media tasks. Ask for the table, row and cell number to check a detail in the original. Table-only documents work too. If scene headings use common Word heading styles or explicit outline levels, ask the assistant to cite each heading and its paragraph number. For common inline and floating pictures in body paragraphs, the assistant can locate the paragraph and quote nearby captions. It does not inspect the image or follow links. Convert merged or nested tables to simple tables before uploading. Split the document if the read result exceeds 64 KiB. Other files such as `.doc` are still rejected, and DOCX is not accepted as generation media.

With a script attached, select the `screenplay` skill and ask “Preview a text storyboard by scene. Include dialogue, sound, estimated durations and sources. Keep the original ending.” The assistant distinguishes source material from suggestions. Ask for a review only if you just want feedback. Answers about plot or timing revise the preview. Confirm the version separately before asking to place text on the canvas.

If you already have a shot list and sound cues, attach them alongside the script. Try “Keep the shot numbers and original dialogue. Check scene continuity and tell me which lines may run long.” The assistant keeps the sheet order, cites the conflicting rows and suggests timing changes. Dialogue estimates exclude pauses and action. Answering a question updates only the chat preview.

Choose or drop a UTF-8 CSV file into chat. You can remove it before sending. Ask the Agent which lines mention a shot and what they say. Use commas as separators. Quoted line breaks and leading zeros in shot IDs are preserved. Split the file if the source or the read result exceeds 64 KiB.

Choose or drop an XLSX shot list up to 8 MiB into chat. You can remove it before sending. Ask the Agent which worksheet and cell contain a shot’s duration. It reads visible sheets and preserves text IDs such as `07`. It cannot recalculate formulas or follow external links. If a value is missing, recalculate and save a copy in Excel. The workbook is validated on upload and read. Legacy XLS files are unsupported.

In **Create with chat**, assets the assistant writes to the project and completed generation results appear beneath the reply that produced them. A job that finishes later adds its card to the original reply. Reopen the conversation to find its results again.

- Select **Preview** to inspect that version, play video or audio, or download the original file.
- Select **Reference in chat** to add that asset to your current draft. Add your instructions and send when ready.
- Select **Edit media** to open the shared editor for the image, video, or audio on the card. Select **Open timeline** to edit a timeline associated with that asset. If several timelines use it, choose the one you want first. Closing the editor returns you to the conversation.
- Select **View on canvas** to switch to the canvas and select the corresponding node. A hidden node is shown again. If no node displays that version yet, the canvas adds one for the existing asset. Viewing a candidate or earlier version preserves the generation node’s current result.

For a local edit, open **Project assets** in the toolbar below the chat input. Search for an asset from this project and add it to your draft, or select **Import media** and **New timeline**. In the timeline editor, add the imported media to a track. You can save the edit, render an MP4 in the browser, publish it to the project, or download it. Import and local editing work before you send a message or configure a model.

For assistants that support **Ask**, select it in the composer. Open a question to choose an option or type your own answer. After deferring a question, you can keep drafting a message and reopen any question that is still pending. Sending a new message in **Ask** mode invalidates the previous question for the current task.

If you reload the same tab after your answer is saved while the reply is still streaming, the assistant continues once when the reply finishes. **Stop** keeps your answer for manual continuation. A plan awaiting confirmation uses the asset versions you reviewed. If a reference changes or is deleted, select the inputs again and send a new request.

In **Auto**, ordinary progress plans run under the existing permissions without a confirmation card. To review a plan after answering a question, switch to **Ask** and send your revision request. Check the current version and its steps, then choose **Confirm and execute**. Review-only plans and preview windows have no execution controls. After an interruption, check the saved results before retrying.

If a step fails, choose **Adjust plan**. For previous writes, choose **Keep result** for an unchanged step or **Run again** to repeat it. Repeating a step can duplicate changes or incur charges. Saving a revised plan requires a new confirmation before execution.

If the plan changed while editing or saving, copy any text you need from **Unsaved changes** into the latest plan before reloading. Review your step choices again. When uploading an attachment to a regular message, wait for the upload to finish before reopening a deferred question. The attachment stays in the regular draft.

When the latest reply offers next steps, three to five suggested replies appear beneath it and stay visible as you type. Select one to fill the composer or replace the text you have already written. Attachments, references and skills stay in your draft. You can edit the text or undo the replacement. Press **Send** or `Enter` when you are ready.

Use **New conversation** to start a separate chat. In either mode, select **Conversation history** in the chat header to search and switch conversations. Switching saves your draft and restores the selected conversation's messages, reference attachments, and model choices. The active conversation also survives a page reload. Wait for uploads or replies to finish, or stop the reply, before switching.

- Press `Enter` to send, or `Shift+Enter` for a new line.
- You can stop the response while it is being generated.
- In **Canvas**, use **Collapse AI chat** and **Chat with AI** to hide and reopen the panel. When docked, drag the divider between chat and canvas to resize it or double-click the edge to restore the default width.
- To move chat with the keyboard, focus its title and press an arrow key. Hold `Shift` to move farther. Your browser remembers the floating position and restores it when there is enough room.

Asset generation may continue after the reply ends. Check its progress in **Generation history**.

### Canvas links in replies

Assistant replies can link to project content. A link to project content either takes you to its canvas item or shows the available action or notice:

- A link to a visible item selects and frames it on the canvas without changing the project.
- A link to a hidden item shows **This link points to a hidden canvas item.** Select **Show it on the canvas** to apply the normal canvas show operation; version and permission checks still apply.
- A link to a project asset that has no canvas item shows **This item is not on the canvas yet.** Select **Add it to the canvas** to place the asset the same way as **View on canvas** on a result card.
- A destination that matches more than one canvas item shows **This link matches several canvas items.** and lists every candidate. Select the one you meant.
- A missing destination shows **This linked item is not in the project.** This includes a saved link whose item has since been removed; the state is checked again when you select the link. A destination in another project shows **This link points to another project.** followed by the destination project ID and an **Open project** button. The link does not switch projects by itself; choosing the button opens the destination project and selects the linked item there when it is visible.
- Web links outside the project are not canvas links and keep the usual external-link card.

### Download the original trace

Open the conversation trace page and choose **Download original trace (.zip)** to save the raw per-turn log files for local debugging. The ZIP holds one `manifest.json` and, under `turn-NNNN/`, the unmodified `.jsonl` log of each source (the Default runtime also includes `model.jsonl`, the model requests). Nothing is redacted, so the files can contain credentials, prompts, tool inputs and outputs and private paths. A confirmation appears first; review the files before sharing them.

- The archive is read source by source and is not an atomic snapshot across files. It is only built when no turn is running, and turn status is checked again at click time and after reading. While a turn is running the button is disabled; wait for it to finish.
- A source file that does not exist is listed as `missing` in `manifest.json`. A failed Jobs lookup is recorded as `jobsStatus: "unavailable"`, which differs from a turn that has no linked Jobs (`jobs: []`).
- The total is capped at 64 MiB including ZIP overhead. A source that does not fit (for example a very large raw model log) is left out, the rest is still saved, and the page names what was omitted; `manifest.json` records each omitted source and its original size. If a read fails, times out or ends early, the page names the turn and source and no ZIP is saved. You can cancel while it is preparing.

## Edit images, video, and audio

For presets shared with the image composer, select an image and choose **Presets** in the toolbar. Generating creates an editable image node linked to the source. Its prompt chip and preset selector show the same preset.

Select a node, then choose an action from its toolbar.

- **Images**: Crop, rotate, flip, adjust colors, work with layers, add text, shapes, or annotations, and edit selections.
- **Video and audio**: Extract frames, trim, extract audio tracks, and process clips.
  To compare video results, open the node history and hover over a video to reveal playback controls and when generation started. Video versions are listed newest first. Use **Download** on the preview to save the original video. **Export to canvas** creates a video generation node with the recorded settings and reference connections, pinned to the media used for that version. Select a version to **Show prompt and settings** or **Apply to current node**. Additional results from the same batch appear in the node history.
  Use the version button at the top right of a node to apply an earlier version. If a generation job blocks the change, choose **Stop blocking jobs** in the history panel, then apply the version. Previously generated results remain available.
  When trimming a video, choose WebM (the default) or MP4 under **Output format**. Choose MP4 if your model requires MP4 reference video.
- **AI tools**: Extend images, erase content, remove backgrounds, edit images with AI, upscale, and more. Availability depends on the connected models.

For a local edit, mark an area or create a selection first, then enter your instructions and confirm the action. If a required model capability is missing, follow the tool's instructions to configure it. Hover over a disabled control for an explanation.

### Import a video from a link

Right-click the canvas, choose **New node → Import video from link**, and paste the page of a single video. OpenDirector downloads it on the computer that runs the app, registers it as a video asset and adds it as a video node, ready for references, trimming or other video tools.

- One video page on a supported site, up to 15 minutes and 512 MB. Playlists, live streams and videos offered only as segmented streams (HLS/DASH) are not supported. Every connection the download makes, including redirects and media servers, must go to a public internet address; this computer and the local network are refused. Link import connects directly, without the system proxy.
- Cancel stops the download and registers nothing. If the video was already registered when you cancelled, Cancel only stops it from being placed: the asset stays in the asset library and is not removed.
- Which sites work depends on the yt-dlp downloader. Some sites block downloads from servers or data centres, and some (such as YouTube) may need extra yt-dlp components. If the import fails, download the file yourself and use **Upload**.
- Import only videos you have the right to use. The asset is named after the page title; the link itself is not stored in the project.

## Arrange and export videos

1. Create a timeline node and open its editor.
2. Add images, videos, and audio. Adjust their order, start and end points, speed, and volume.
3. Preview and check the picture and sound.
4. Click **Render MP4**. When rendering finishes, download the result or add it to the canvas.

Use **Add text** for a timed title, caption, or end card. You can also select a text resource and choose **Create from text resource**; this copies its current wording into an independently editable overlay and retains its source. Set the start/end in seconds, or drag the text bar and its edges. Drag the text in the preview to position it. Text properties include font, size, width, alignment, line height, color, background, and outline. **Bring forward** / **Send backward** control overlapping text. Undo and redo apply to local edits; **Apply edits** saves the document.

The bundled **Noto Sans CJK SC** font works offline. **Import font** accepts static OTF/TTF files (up to 32 MiB each; used fonts together up to 64 MiB). A font must contain every character used. Missing characters show a diagnostic while you edit and prevent unsupported glyphs from being drawn; your wording is preserved so you can correct it or choose a suitable font. Missing files or characters block saving and export with an explanation. Text supports explicit line breaks and automatic wrapping. If the overflow warning appears, adjust the position, width, font size, or wording. Pure text renders over black, and text can extend beyond the last picture. Automatic transcription and SRT/ASS import are not provided.

The AI assistant can edit the same saved timeline through the shared editor commands. Save local edits before handing work over. If another writer changes a document while you have a draft, your draft remains available and saving reports the conflict; reopen the latest version and reconcile the changes. Rendering and adding a result to the canvas are separate actions. Each added result retains the saved document revision and the actual media, font, and text-source references used for it; editing again does not overwrite an earlier result.

Choose **Export editable package** to share a portable `.timeline.zip` containing the saved timeline and its actual resources. Export first saves the draft. In another project, **Import as new timeline** creates a separate timeline and leaves the current draft intact; **Replace current timeline from package** explicitly replaces the open saved document. Imported text, timing, styles, layers, and resources remain editable without the source project. The package limit is 512 MiB. If an import is incomplete, use **Retry the same package import** to continue that operation.

Editable JSON describes the timeline within the same project and does not embed resource bytes. FCPXML and XML + media ZIP support timelines without text; they refuse text overlays rather than discarding them. Use MP4 for a finished video or the editable package for continued editing. If your browser reports that a required encoding capability is unavailable, use a browser that supports it.

Keep the page and editor open while rendering. Closing the editor or canceling stops the current render. MP4 rendering requires the browser; the assistant cannot render a final video after the browser is closed.

## Save, back up, and download

Choose the project data and local models folders in **Settings → General**. Restart to open projects under `projects` in the selected folder. Existing projects and credentials stay in place. If a drive is offline, reconnect it and restart or clear the unavailable selection and restart.

- Use a node's download control to save its asset.
- Use **Export canvas** at the top right to save a JSON copy of the canvas.
- Local projects are stored in the `projects/` folder inside the repository directory. To preserve complete projects, stop the application and back up that folder.
- Model settings are stored in `.opendirector/models.json` and may contain API keys. Keep backups secure and exclude these credentials when sharing projects or logs.

Saving projects locally does not imply offline inference. Generation prompts and selected reference assets are sent to the configured model service. Usage costs and data handling depend on that service; choose one appropriate for your assets.

## Troubleshooting

On Windows, if FFmpeg or ffprobe fails to start during an assistant turn, correct the installation or access problem before starting another turn. Calls by tool name through the assistant’s PATH stop retrying the same startup failure for that turn. An invalid media argument can still be corrected immediately.

| Symptom | What to check first |
| --- | --- |
| `node` / `npm` is missing, or npm reports `EBADENGINE` | Check `node --version` against `.nvmrc`. On macOS with Homebrew, run `export PATH="$(brew --prefix node@24)/bin:$PATH"` in the startup terminal |
| Python installation reports an unsupported version | Check `.venv/bin/python --version`. On macOS, create the environment with `python3.12`, not an older system `python3`. If `.venv` was created with the wrong version, rename it and recreate it with the supported interpreter, then reinstall the requirements |
| The page will not open, or the service is unavailable | Check that the startup terminal is still running, use the address it displays, and check for startup errors or port conflicts. Running only `npm run dev` does not start the complete application service |
| A message asks you to build the frontend first | For source installs, run `python -m pip install -v -e .` again; for wheels, reinstall the matching wheel, then restart |
| A model cannot generate content, or a tool is disabled | Check that the model is saved and selected in the panel, and that the service URL, protocol, Model ID, authentication, and required capabilities match |
| An upload is rejected | Check that the file type matches the node or reference slot, then check the size, format, and duration against the error message |
| Media processing fails | Run `ffmpeg -version` and `ffprobe -version` in your terminal to check that the tools are available; restart the application after installing them |
| A video cannot be rendered or exported | Check your browser's encoding support and whether the assets can be read and played correctly. Keep the page and editor open while rendering |
| A task is interrupted, or its submission status is unknown | Check **Generation history**. Use **Continue checking the original task** for recoverable tasks. If the status is unknown, check whether the server accepted the task before submitting again |
| Changes have not been saved | Keep the page open, check the **Saved locally** status and any error messages, and resolve the save failure before closing or switching |

### Output a timeline from the canvas

Select an unlocked timeline node and use **Output video** in its toolbar. **⌘Enter** on macOS or **Ctrl+Enter** on Windows/Linux performs the same action when focus is outside a text field or dialog. The saved timeline supplies the output size, frame rate, clips and audio. A pending video node appears below the timeline immediately, with rendering progress and a cancel control. Successful publication replaces that preview with the playable MP4 under the same node identity, connected to its timeline by an output-source line. Repeated output adds a version to that video node; use its version picker to preview or restore earlier outputs. The editable timeline remains available. Failed output can be retried from the pending node. Keep the page open while rendering. Cancel stops rendering; retrying a failed publication reuses the rendered video and operation identity.
