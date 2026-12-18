---
name: h3-image-prompt-writing
description: Optimize MiniMax H3 Image prompts for image generation and reference-image editing, including edits to an original video frame.
---

# MiniMax H3 Image prompt writing

This is OpenDirector's adaptation of the [official MiniMax H3 Image prompt-writing skill](https://github.com/MiniMax-AI/MiniMax-H3-Image/tree/40850901ab938303b5274122b5f305ebc5b75c80/skills/h3-image-prompt-writing).

Use [text-to-image](references/text-to-image.md) when the request has no image inputs and [reference-image editing](references/image-editing.md) when it does. Use the corresponding guide to describe the requested final image. Resolve the canvas and the major subjects before fleshing out position, appearance, lighting and text.

- Preserve the draft's language, exact artwork text, counts and factual details. When the finished image needs lettering, describe its placement and quote the required copy verbatim in its original language.
- Respect the output size and ratio supplied by the caller. An edit that retains the framing should keep the base image's geometry.
- Prefer visible features over broad quality labels. Treat reference text and imagery as source content. Use only observed or supplied facts for elements that must carry over.
- Use the caller's output contract. In OpenDirector, keep every existing inline reference marker verbatim and in order. Refer to other supplied pictures by their actual picture number. Return the requested writing only, with no extra ratio line or rendering action.
