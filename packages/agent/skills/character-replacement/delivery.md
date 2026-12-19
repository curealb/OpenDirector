# Verify a Pipeline delivery · 核验 Pipeline 交付

Immediately after publication save the full project with `opendirector project show > published.json`. Keep the original imported soundtrack bytes and the independent 24 FPS inspection. After successful assembly download the current output asset unchanged and save a fresh snapshot. Run locally in the skill directory with OpenDirector and FFprobe installed. Keep project snapshots private.

发布后立即用 `opendirector project show > published.json` 保存完整工程，保留导入的原声音频文件和独立核实的 24 FPS 镜头清单。组装成功后原样下载当前成片素材并重新读取工程。在安装了 OpenDirector 和 FFprobe 的本地技能目录执行，工程快照不要外传。

```sh
opendirector project show > delivered.json
python scripts/verify_delivery.py published.json delivered.json --group-id GROUP_UUID \
  --output assembled.mp4 --soundtrack original.m4a --inspection inspection.json
```

Example inspection for 48 frames, with no selected person during frames 12–35. Use the actual inspection for the project. Without this file the receipt reports `inspectionChecked=false`.

48 帧示例中第 12–35 帧没有选中人物。实际任务使用独立核验的记录，省略该文件时回执标记 `inspectionChecked=false`。

```json
{"shots":[{"source":[0,12],"selectedTracks":["a"]},{"source":[12,36],"selectedTracks":[]},{"source":[36,48],"selectedTracks":["a"]}]}
```

A failure stops delivery. Check the group, saved versions and files before any retry. Success checks the published plan, current adoption and timeline lineage, file fingerprints, video geometry, count, timing and audio duration. This assumes trusted project receipts. Scrub both sides of every cut and listen against the original. Check identity, speaker timing and preserved footage separately before reporting creative acceptance.

失败时暂停交付，重试前核对分组、版本和文件。通过表示在可信工程记录下核对了发布计划、当前采用和时间线来源、文件指纹、视频尺寸、帧数、时长及音轨时长。仍需逐切点查看前后画面并对照原片听音，单独核实身份、口型和原片保留区间，才能报告创作验收结果。
