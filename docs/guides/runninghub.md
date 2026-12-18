# Generate a video with RunningHub Kling 4.5 Preview

[中文](runninghub.zh-CN.md)

In **Settings → Model connections → Video → Add service**, choose **RunningHub**. [Create an Enterprise Shared API key](https://www.runninghub.cn/call-api/bill-task?tab=keys&type=shared) and paste it into the API Key field, select `kling-v4.5-preview`, and save. The service uses `https://www.runninghub.cn/openapi/v2`. Keep your official Kling connection separate.

## Choose the input and output

Select the RunningHub model on a video node. Choose 3 to 45 whole seconds. Use **480P** to compare drafts or **1080P** for a direct final.

- For [text-to-video](https://www.runninghub.cn/call-api/api-detail/2131966446915958784), enter a prompt and leave both frame slots empty. Choose an automatic ratio or 21:9, 16:9, 4:3, 1:1, 3:4, or 9:16.
- For [image-to-video](https://www.runninghub.cn/call-api/api-detail/2131966474829051904), supply a first frame, a last frame, or both. The prompt is optional. The first frame sets the aspect ratio. With only a last frame, that frame sets it.
- Each slot accepts one JPEG or PNG up to 30 MB. Both dimensions must be at least 300 pixels. The width-to-height ratio must be between 0.4 and 2.5.

## Turn a draft into a final

Select a successful 480p draft on the canvas or in **Generation history** and choose **Generate 1080p final**. Use the original connection and key within 14 days of draft completion. OpenDirector estimates the deadline from the first successful status check. RunningHub decides eligibility. This starts a separate provider job and can incur charges. [RunningHub uses the original draft task](https://www.runninghub.cn/call-api/api-detail/2131966498812147456) and keeps its prompt, frames, duration, and aspect ratio. To change them, generate a new video.

Review the new candidate and choose **Use result** to adopt it. The draft stays in history. A pending, resumable or completed final blocks another paid submission. Check history and recover a resumable job before trying again. You can also ask the assistant to finalize a specific draft. Identify the version and specify whether to adopt it.

If a submission times out without a task ID, check the provider first. Choose **Generate 1080p final** again only if you accept a possible second charge. Cancel the confirmation to keep the original attempt without submitting again. If the assistant reports an unknown submission, check the provider and confirm in **Generation history**. The assistant cannot authorize another charge.

RunningHub download links expire after 24 hours. If a download fails, retry recovery of the existing task promptly. If submission is uncertain, check the RunningHub console before starting another job. Expiration does not remove videos already saved in your project.

Each download is limited to 50 MiB. If the service returns multiple MP4 files, OpenDirector saves the first one. After a local cancellation, RunningHub may still complete and charge for the job.
