# Assistant storage contention / 助手存储并发

The controlled browser reproduction keeps an image generation job running and
sends an assistant message. Exactly one draft PUT receives the same HTTP 409
`storage_busy` response observed from a paused real project publication. Other
requests reach the isolated application and gated fixture runtime. No paid model
or private project is used.

- [Before: busy-draft error and retained unsent message](before_busy_draft.png).
- [After: one reply and retained draft](after_single_reply.png).
- [Actual browser send, reply and draft retention](draft_busy_retry_and_single_reply.mp4).
- [Sanitized counts, validation scope and tested source blobs](receipt.json).

The five-second corrected recording shows the pending send, one fixture reply
and retained draft while the image job remains active. Retry counts and the one
message POST are supported by the receipt/network evidence. The full auxiliary
workflow passed in the test, but its browsing and completion are not shown here.
It is a trimmed native browser recording, without fabricated transitions. The
source blob identities identify the tested chat/catalog paths. The test build
precedes integration with the video-reference PR, whose unrelated video settings
do not participate in this scenario.

The separate HTTP regressions inject manifest read/metadata permission failures:
one or two refusals recover; persistent refusal returns 503 without changing file
bytes, unknown project IDs still return 404, readable neighbors remain available,
and incomplete scans cannot authorize another project with a concealed ID.
This establishes reproducible failure paths, not that every historical CI timeout
had exactly the same cause. Hosted Linux checks still need to validate the tip.

---

受控浏览器复现保留正在运行的图片任务，再发送助手消息。仅一次草稿 PUT
返回与真实发布占锁时一致的 `409 storage_busy`，其他请求仍进入隔离应用和固定回复运行时。
修复前显示存储繁忙并保留未发送内容；修复后录屏显示消息、固定回复及保留的草稿，图片任务仍在运行。
重试同一草稿、仅一次消息 POST 和完整面板流程通过，由网络回执与测试记录证明，不是录屏的直接证据。
录屏来自实际浏览器，只裁去准备阶段，没有伪造转场；未调用付费模型或使用私人项目。

HTTP 回归另行验证清单短暂拒读能够恢复、持续失败返回 503、真实缺失仍为 404，
原文件字节保留、其他可读工程正常，以及目录未读全时不能误建重复标识的工程。
这些证据证明了可复现的问题路径，不代表所有历史 CI 超时都由同一原因导致；远端仍需验证。
