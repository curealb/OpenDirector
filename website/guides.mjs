export const guides = {
  "creative-harness": {
    film: true,
    "en-US": {
      heading: "Make an AI short film with OpenDirector’s creative harness",
      description: "See how a script, six FastH3 shots, and an editable timeline came together in a 60-second film. Then try the workflow on your own footage or an example canvas.",
      link: "How we made a 60-second AI short film",
      videoCaption: "We Can Still Win · 60 seconds · 720p · 24 fps",
      imageAlt: "OpenDirector canvas with the script, six shots, and the timeline for We Can Still Win",
      referencePath: "docs/guides/user-guide.md#make-your-first-short-film",
      referenceLabel: "First short film guide",
      sections: [
        {
          title: "What the creative harness does",
          paragraphs: [
            "Chat, Canvas, and the CLI work with the same OpenDirector project. An agent can help plan a shot or generate an asset. You can open that asset on the canvas, compare takes, and change the cut yourself.",
            "We Can Still Win follows a player returning to Dota 2. The project holds the script and six shots, generated with FastH3 served through vLLM-Omni. The timeline places the selected takes in story order and is the source of the exported MP4.",
          ],
        },
        {
          title: "Try the workflow with one shot",
          paragraphs: [
            "Install OpenDirector. To inspect a ready-to-edit project, choose Open an example canvas, then Video creation example canvas. This sample contains its own clips and timeline.",
            "To make a new shot, connect a video model in Settings → Model connections, create a video node, and select the model. Start with a short prompt such as “A player hesitates before opening an old game. Hold on their hand over the mouse.” If the model accepts a first frame, connect an image reference to keep the starting composition consistent.",
            "Compare results in Generation history and adopt the take you want. Add it to a timeline, trim the clip, and preview the cut before selecting Render MP4. When exporting in the browser, use Chrome or Edge and keep the page open until rendering finishes.",
          ],
        },
        {
          title: "Choose where generation runs",
          paragraphs: [
            "Your project is saved on your machine. If you connect a hosted API, that service receives the prompts and references used by the job. A self-hosted service such as vLLM-Omni can run generation on a machine you control. For a first edit, you can also import existing footage into your project.",
          ],
        },
      ],
    },
    "zh-CN": {
      heading: "用 OpenDirector 创作框架（Creative Harness）制作 AI 短片",
      description: "看《我们还能赢》如何把剧本、六个 FastH3 生成镜头和可编辑时间线做成 60 秒短片，再用示例画布或自己的素材试一遍。",
      link: "拆解一部 60 秒 AI 短片",
      videoCaption: "《我们还能赢》 · 60 秒 · 720p · 24 fps",
      imageAlt: "《我们还能赢》的 OpenDirector 画布，包含剧本、六个镜头和时间线",
      referencePath: "docs/guides/user-guide.zh-CN.md#制作第一支短片",
      referenceLabel: "第一支短片制作指南",
      sections: [
        {
          title: "创作框架怎么协作",
          paragraphs: [
            "对话、画布和 CLI 读取同一个 OpenDirector 工程。你可以让 Agent 拆镜头或生成素材，再到画布上打开素材、对比版本，亲手调整剪辑。",
            "《我们还能赢》讲的是一位重新打开 Dota 2 的玩家。工程里保留了剧本和六个镜头，镜头由 vLLM-Omni 上的 FastH3 生成。时间线把选定的镜头按故事顺序编排，再导出 MP4。",
          ],
        },
        {
          title: "从一个镜头开始",
          paragraphs: [
            "安装 OpenDirector。想先看一个可编辑工程，选「打开示例画布」里的「视频创作示例画布」。该示例自带视频片段和时间线。",
            "要制作新镜头，先在「设置 → 模型接入」连接视频模型，再新建视频节点并选择模型。可以从这个提示词开始：「玩家在重新打开一款老游戏前犹豫了一下，镜头停在他搭在鼠标上的手。」如果模型支持首帧，可以接一张参考图来固定起始构图。",
            "在生成历史里对比结果，选用合适的版本。把片段加到时间线，裁掉多余的部分，预览后点击「合成 MP4」。用浏览器导出时，使用 Chrome 或 Edge，并保持页面打开直到渲染完成。",
          ],
        },
        {
          title: "选择在哪运行生成",
          paragraphs: [
            "工程保存在本机。接入云端 API 时，配置的服务会收到生成任务所用的提示词和参考素材。自部署 vLLM-Omni 等服务可以在你控制的机器上运行生成。也可以先把现有片段导入工程，直接开始剪辑。",
          ],
        },
      ],
    },
  },
  "local-minimax-h3": {
    "en-US": {
      heading: "Run MiniMax H3 Lite locally on Windows",
      description: "Install MiniMax H3 Lite from OpenDirector’s Local models tab, generate a short clip on an NVIDIA GPU, and cut it on the same project timeline.",
      link: "Run MiniMax H3 Lite locally on Windows",
      referencePath: "docs/development/local-h3-runtime.md",
      referenceLabel: "Local H3 runtime details",
      sections: [
        {
          title: "Check your Windows PC",
          paragraphs: [
            "The managed MiniMax H3 Lite runtime requires Windows x64, an NVIDIA GPU with at least 8 GB of VRAM, and an NVIDIA driver compatible with CUDA 13. The initial install also needs network access and about 50 GB of free disk space for the standard setup.",
            "OpenDirector installs a local ComfyUI runtime and the selected model weights. Once installed, this model generates on your machine. In the same app, you can separately connect an existing self-hosted vLLM-Omni server under API services.",
          ],
        },
        {
          title: "Install and start the model",
          paragraphs: [
            "Open Settings → Model connections → Local models. On the MiniMax H3 Lite card, choose Deploy model. Select Text to video for your first clip, review the license terms, and accept them if you agree. Then choose Download selected.",
            "On the model card, select Start environment. OpenDirector registers the model connection during installation. The model becomes selectable once the environment is running.",
          ],
        },
        {
          title: "Generate and edit a first clip",
          paragraphs: [
            "Create a video node on the canvas, choose MiniMax H3 Lite, and enter a prompt without attaching references. For a first generation, try 480p and a short duration with a prompt such as “A fox crossing a quiet snowy path, wide shot, fixed camera.” Select Generate.",
            "Open Generation history to check the result. Add the selected clip to a timeline, trim it, and render MP4. If you later need full reference generation, install the Full reference capability from Local models. It downloads additional weights.",
          ],
        },
      ],
    },
    "zh-CN": {
      heading: "在 Windows 上本地运行 MiniMax H3 Lite",
      description: "在 OpenDirector 的「本地模型」里安装 MiniMax H3 Lite，用 NVIDIA 显卡生成一个短镜头，再放回同一个工程的时间线剪辑。",
      link: "在 Windows 上本地运行 MiniMax H3 Lite",
      referencePath: "docs/development/local-h3-runtime.zh-CN.md",
      referenceLabel: "本地 H3 运行时详情",
      sections: [
        {
          title: "检查 Windows 电脑",
          paragraphs: [
            "MiniMax H3 Lite 本地运行环境需要 Windows x64、至少 8 GB 显存的 NVIDIA 显卡，以及兼容 CUDA 13 的 NVIDIA 驱动。首次安装需要联网，标准安装建议预留约 50 GB 磁盘空间。",
            "OpenDirector 会安装本地 ComfyUI 环境和你选用的模型权重。安装后，这个模型在本机生成。已有自部署 vLLM-Omni 服务的话，也可以在「接口服务」下单独接入。",
          ],
        },
        {
          title: "安装并启动模型",
          paragraphs: [
            "打开「设置 → 模型接入 → 本地模型」，在「MiniMax H3 轻量版」卡片上选择「部署模型」。第一次可以先选「文生视频」，阅读许可条款，同意后勾选接受，再点击「下载所选能力」。",
            "回到模型卡片，选择「一键拉起环境」。安装时会自动创建本地模型连接，环境运行后就能在生成面板选择它。",
          ],
        },
        {
          title: "生成并剪辑第一个镜头",
          paragraphs: [
            "在画布里新建视频节点，选择「MiniMax H3 轻量版」，先直接填写提示词。第一次可以选 480p 和较短的时长，试试「一只狐狸穿过安静的雪地小径，固定机位，全景」。填好后点击「提交生成」。",
            "在生成历史中查看结果，把选中的片段加到时间线，裁剪后点击「合成 MP4」。后续要用全参考生成，可以在「本地模型」中安装「全能参考」，它会额外下载对应的权重。",
          ],
        },
      ],
    },
  },
};
