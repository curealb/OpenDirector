# Generate storyboard video with OpenDev

[中文](opendev-video.zh-CN.md)

In **Settings → Model connections → Video → Add service**, select **OpenDev video** and choose MAGI-2 or Seedance. Enter your OpenDev Credits API key and choose the model IDs available to your account.

| Preset | Base URL | Video protocol | Model ID |
| --- | --- | --- | --- |
| MAGI-2 | `https://api.openai-next.com` | `opendev_magi` | `magi-2` |
| Seedance | `https://api.openai-next.com/seedance/api/v3` | `volcengine` | For example, `doubao-seedance-2-0-260128`. Use **Add manually** for other IDs enabled on your account. |

Select the saved model in a storyboard video node, enter a prompt and generate. For a Seedance text-to-video request, leave the frames empty and use automatic resolution. You can preview a completed clip on the node and adopt it from the result history.

MAGI-2 requires a prompt of up to 15,000 characters and generates 1080p video in whole seconds from 4 to 30. Choose the aspect ratio and whether to generate audio. To guide the result, add up to 10 images, 5 videos and 5 audio files under **Reference media links**. Enter one public HTTPS URL per file, readable without a sign-in. Use links your provider can fetch and keep them available while the task is running. To use local reference images, edit the MAGI-2 service and enter a **NextLabs upload token**: a NextLabs personal access token with `works:write` permission, separate from the model API key. Connect image nodes to the video node, enter a prompt, and generate. OpenDirector uploads the images to NextLabs and submits their public HTTPS URLs automatically. Local images and image links share the 10-image limit; each local image must be a valid PNG, JPEG, WebP or GIF, at most 30,000,000 bytes. Local video and audio references still require public links.

NextLabs uploads are publicly accessible by URL and normally expire after 24 hours; the original assets remain in your local project. Upload tokens are stored with local model credentials and are excluded from project snapshots and public model responses. Leave the token field blank to preserve a saved token, or select **Remove the saved upload token** to remove it. Upload errors stop before the video generation request. After a generation request has been accepted, recovery polls its task ID without uploading again. If an upload was interrupted before confirmation, review the failed task before starting a new attempt.

Create a personal token in NextLabs with `works:write` permission; do not use the OpenDev model API key in this field. The [NextLabs API schema](https://labs.openai-next.com/v1/openapi.json) documents token creation (`POST /v1/me/tokens`, authenticated with your NextLabs session) and the upload ticket / PUT / completion flow. Configure the token in the application, never in a project prompt.

OpenDirector keeps the returned MAGI-2 task ID for polling and recovery. When a result link expires, resuming the original task queries a fresh link. If submission times out before an ID is returned, check the OpenDev console for the original task before trying again, since a new submission can incur a new charge. OpenDev's documented MAGI-2 flow has no remote cancellation call. After stopping locally, check the provider console for the remote task.

Protocol references, accessed 2026-12-02. [MAGI-2 async tasks](https://labs.openai-next.com/docs/tasks#magi-2) · [Input files](https://labs.openai-next.com/docs/files) · [Seedance async tasks](https://labs.openai-next.com/docs/tasks#seedance-ark)
