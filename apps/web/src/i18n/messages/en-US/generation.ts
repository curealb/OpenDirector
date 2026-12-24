/** Composer, generation state, model choice and generation rules. */
export const generation = {
  "generation.magiLinks.frames": "Choose a first frame before adding a last frame. Remove reference links in frame mode.",
  "generation.magiLinks.combinedLimit": "Use up to 10 images, 5 videos and 5 audio clips across local files and links.",
  "generation.seedance.videoRequired": "Editing requires a 4–30 second video. Extension requires a 2–30 second video.",
  "generation.seedance.referenceRequired": "Add reference media or choose Automatic.",
  "generation.seedance.priority": "Queue priority",
  "generation.seedance.library": "Ark library assets",
  "generation.seedance.first_frame": "First frame",
  "generation.seedance.last_frame": "Last frame",
  "generation.seedance.reference_image": "Image",
  "generation.seedance.reference_audio": "Audio",
  "generation.seedance.reference_video": "Video",
  "generation.seedance.add": "Add",
  "generation.seedance.remove": "Remove",
  "generation.seedance.invalid": "Enter an asset:// ID from the Ark library.",
  "generation.seedance.task": "Reference task",
  "generation.seedance.auto": "Automatic",
  "generation.seedance.reference": "Generate from references",
  "generation.seedance.edit": "Edit video",
  "generation.seedance.extend": "Extend video",
  "generation.seedance.webSearch": "Allow web search",
  "generation.seedance.expires": "Task expiry (seconds)",
  "generation.magiLinks.imageLimit": "Use at most 10 image references, counting local images and links together.",
  "generation.duration.fractionalHint":
    "H3 accepts fractional seconds and aligns output frames upward to 17k+5 at 24 fps.",
  "generation.duration.aligned": "Output: {frames} frames · {seconds} s",
  "generation.bigmodel.watermarkWaiver":
    "BigModel requires a signed waiver to remove watermarks. Complete it in Personal Center → Security Management → Watermark Removal Management; otherwise outputs may still contain watermarks.",
  "generation.model.unconfigured":
    "No generation model is configured yet. Add one in Settings → Model services.",
  "generation.model.localStopped": "The local service is not running. Start it in Settings → Model services → Local models.",
  "generation.model.unavailable": "The selected model is unavailable",
  "generation.model.unavailableTag": " (unavailable)",
  "generation.model.select": "Generation model",
  "generation.model.unconfiguredOption": "No generation model configured",
  "generation.model.localGroup": "Local service",
  "generation.model.localDemo": "Local interactive demo",
  "generation.model.agent": "Agent model",
  "generation.model.agentPlaceholder": "Choose an Agent model",
  "generation.model.agentUnavailable":
    "The previous Agent model is unavailable",
  "generation.model.agentUnsupported":
    "This Agent does not support that reference",
  "generation.model.agentRequired": "Choose an Agent model first",

  "generation.mode.reference": "Universal reference",
  "generation.mode.firstLast": "First and last frames",
  "generation.mode.control": "Structure control",
  "generation.duration.followsControl": "Follows control video",
  "generation.duration.controlLocked": "In Structure Control mode, the control video determines the duration. This setting is locked.",
  "generation.mode.continuation": "Continue",
  "generation.imagePreset": "Image presets",
  "generation.videoMode": "Video mode",
  "generation.preset.none": "Free creation",
  "generation.preset.hint": "Choose a preset image style",
  "generation.preset.productViews": "Product three views",
  "generation.preset.demo": "Local interaction demo",
  "generation.preset.audioWorkflow": "Local audio workflow",
  "generation.preset.musicIdea": "Music idea",
  "generation.preset.ambienceIdea": "Ambient sound idea",
  "generation.preset.skill.heading": "Preset: {preset}",
  "generation.preset.skill.references":
    "{count} reference images are attached: {list}. Match subjects, scenes and other references by number and do not mix the roles of different references.",
  "generation.preset.skill.referenceItem": "reference {index} ({title})",
  "generation.preset.skill.separator": ", ",
  "generation.preset.skill.sequence":
    "Produce one image per step, in this order:",
  "generation.preset.description.three-view":
    "Shows the same character in front, side and back full-body views. Upload a reference image or describe the character in words.",
  "generation.preset.description.four-view":
    "Creates a horizontal four-view character sheet with a frontal close-up in the last panel. Upload a reference image or describe the character in words.",
  "generation.preset.description.face-three-view":
    "Shows the same face from the front, left and right. Upload a reference image or describe the facial features and hair.",
  "generation.preset.description.product-three-view":
    "Shows the same product from the front, side and back. Upload a reference image or describe the product in words.",
  "generation.preset.description.storyboard":
    "Plans wide, medium, close and detail shots of the same scene. Upload a reference image or describe the setting and action.",
  "generation.preset.description.multi-camera":
    "Shows one scene from the front, front left, front right and above. Upload a reference image or describe the subject and setting.",
  "generation.preset.description.recommendedRatio":
    "Recommended aspect ratio {ratio}.",
  "generation.preset.description.faceEmphasis":
    "The front and side views keep facial features out of frame to emphasize the frontal close-up.",
  "generation.preset.faceEmphasis": "Face emphasis",
  "generation.preset.labelWithEmphasis": "{preset} ({emphasis})",
  "generation.preset.faceEmphasisHint":
    "Frames the front and side body views from the shoulders down, with the frontal face shown in the fourth panel.",
  "generation.preset.tune": "Adjust",
  "generation.preset.remove": "Remove preset",
  "generation.preset.view": "View the {preset} prompt",
  "generation.preset.promptTitle": "{preset} - Prompt",
  "generation.preset.copy": "Copy",
  "generation.preset.copied": "Copied",
  "generation.preset.close": "Close",
  "generation.referenceMode": "Reference mode",
  "generation.magiLinks.label": "Reference media links",
  "generation.magiLinks.kind": "Media type",
  "generation.magiLinks.url": "Public HTTPS media URL",
  "generation.magiLinks.image": "Image",
  "generation.magiLinks.video": "Video",
  "generation.magiLinks.audio": "Audio",
  "generation.magiLinks.add": "Add link",
  "generation.magiLinks.remove": "Remove reference link {index}",
  "generation.magiLinks.invalid": "Enter a public HTTPS URL readable without signing in.",
  "generation.magiLinks.limit": "This media type accepts up to {count} links.",
  "generation.magiLinks.localReference": "Configure a NextLabs upload token in the model service for local images. Use public links for video and audio references.",
  "generation.referenceMode.melody": "Follow reference melody",
  "generation.referenceMode.full": "Follow melody and chords",
  "generation.audioType": "Audio type",
  "generation.audioType.audio": "Audio generation",
  "generation.audioType.music": "Music generation",
  "generation.audioMode": "Audio mode",
  "generation.audioMode.unified": "Universal voice",
  "generation.audioMode.tts": "Text to speech",
  "generation.issue.audioTaskTarget": "Choose the dubbing language",
  "generation.audioTask": "Audio operation",
  "generation.audioTask.text2audio": "Speech",
  "generation.audioTask.dubbing": "Video dubbing",
  "generation.audioTask.separation": "Track separation",
  "generation.separation.hint":
    "Separation outputs three tracks: voice (the node's main output), accompaniment, and the mixed original. Connect a mix of voice and music, such as a clip with speech over marimba, to split it.",
  "generation.text2audio.tav2aHint":
    "A quoted line is read verbatim: the video no longer drives speech generation (which repeated or rewrote the line to fill the picture) and only supplies the playable clip; the sample still sets the timbre. To follow the picture instead, remove the quotes or describe a sound design.",
  "generation.audioTask.reference": "Voice reference",
  "generation.outputVideo": "Create a playable re-voiced video",
  "generation.outputVideo.short": "Video output",
  "generation.outputVideo.hint":
    "Render the voice into the video and output a playable clip; off outputs audio only.",
  "generation.outputVideo.storageRequired":
    "Compositing the output video needs object storage; configure it in the service settings or turn this off.",
  "generation.field.seedVoicePlaceholder":
    "Default voice, or pick a preset / registered voice ID",
  "generation.voice.seed.zh_female_vv_uranus_bigtts": "Vivi (Chinese female)",
  "generation.voice.seed.zh_female_xiaohe_uranus_bigtts":
    "Xiaohe (Chinese female)",
  "generation.voice.seed.zh_male_m191_uranus_bigtts": "Yunzhou (Chinese male)",
  "generation.voice.seed.zh_male_liufei_uranus_bigtts": "Liufei (Chinese male)",
  "generation.voice.seed.zh_female_shuangkuaisisi_uranus_bigtts":
    "Shuangkuai Sisi (Chinese female)",
  "generation.voice.seed.zh_female_tianmeitaozi_uranus_bigtts":
    "Sweet Peach (Chinese female)",
  "generation.dubbing.options": "Dubbing settings",
  "generation.dubbing.targetLanguage": "Target language",
  "generation.dubbing.targetLanguagePlaceholder": "Choose the dubbing language",
  "generation.dubbing.sourceLanguage": "Source language",
  "generation.dubbing.sourceLanguagePlaceholder": "Detected automatically",
  "generation.dubbing.resultSubtitle": "Result subtitles",
  "generation.dubbing.resultSubtitleOn": "Generate target-language subtitles",
  "generation.dubbing.resultSubtitleOff": "No subtitles",
  "generation.dubbing.resultSubtitleHint":
    "The result includes a {language} subtitle file that the player can show or hide.",
  "generation.dubbing.resultSubtitleOffHint":
    "The result has no subtitle file. Subtitles already burned into the video frames are kept.",
  "generation.dubbing.audioReferenceConflict":
    "Video dubbing keeps the original voice and cannot take reference audio. Use Speech instead to re-voice with a sample.",
  "generation.dubbing.useText2Audio": "Use speech generation",
  "generation.dubbing.sourceNote":
    "The line comes from the video's audio and is translated into {language}; subtitles already burned into the frames are kept.",
  "generation.videoLink.options": "Video link",
  "generation.videoLink.placeholder":
    "Paste a direct video link or a Bilibili/YouTube page",
  "generation.videoLink.hint":
    "Ark reads direct links itself; Bilibili, YouTube and other pages are downloaded by the service and re-hosted in object storage, so they need object storage configured. Use a connected video for intranet or local files.",
  "generation.videoLink.requireSource":
    "Dubbing and playable results need a video: connect a video or paste a public link here.",
  "generation.videoLink.connected":
    "A connected video takes precedence. The link is kept and resumes once the video is removed.",
  "generation.videoLink.apply": "Use link",
  "generation.videoLink.clear": "Clear link",
  "generation.videoLink.invalid": "Enter a public http(s) video link.",
  "generation.language.zh": "Chinese",
  "generation.language.en": "English",
  "generation.language.ja": "Japanese",
  "generation.language.ko": "Korean",
  "generation.language.es": "Spanish",
  "generation.language.fr": "French",
  "generation.language.de": "German",
  "generation.language.it": "Italian",
  "generation.language.pt": "Portuguese",
  "generation.language.ru": "Russian",
  "generation.language.ar": "Arabic",
  "generation.language.th": "Thai",
  "generation.language.vi": "Vietnamese",
  "generation.language.id": "Indonesian",
  "generation.language.ms": "Malay",
  "generation.language.tr": "Turkish",
  "generation.language.hi": "Hindi",
  "generation.duration": "Video duration",
  "generation.duration.choose": "Choose video duration",
  "generation.duration.default": "Service default",
  "generation.duration.unavailable":
    "This model has no selectable durations yet",
  "generation.duration.seconds": {
    one: "{count} second",
    other: "{count} seconds",
  },
  "generation.duration.settings": "Video duration settings",
  "generation.composer.title": "{title} creation settings",

  "generation.field.ratio": "Aspect ratio",
  "generation.field.resolution": "Resolution",
  "generation.field.quality": "Quality",
  "generation.field.qualityAria": "Image quality {value}",
  "generation.quality.auto": "Auto",
  "generation.quality.low": "Low",
  "generation.quality.medium": "Medium",
  "generation.quality.high": "High",
  "generation.field.count": "Count",
  "generation.field.audio": "Generate audio",
  "generation.field.audioPending":
    "Request audio (service support unconfirmed)",
  "generation.field.waitCapabilities":
    "Waiting for service capabilities; not verified",
  "generation.field.followReference": "Follow reference duration",
  "generation.field.maxDuration":
    "Maximum duration (the model may finish earlier)",
  "generation.field.maxDurationSeconds": "Up to {count} seconds",
  "generation.field.imageCount": {
    one: "{count} image",
    other: "{count} images",
  },
  "generation.field.resolutionAria": "Resolution {value}",
  "generation.field.duration": "Duration",
  "generation.field.durationUnverified":
    "The duration range for regular generation with this model is not verified",
  "generation.field.voice": "Service voice",
  "generation.field.defaultVoice": "Default voice",
  "generation.field.seedVoice": "Voice library",
  "generation.field.defaultVoiceAuto": "Unspecified (model-chosen)",
  "generation.field.defaultVoiceChoice": "Model-chosen (default)",
  "generation.field.customVoice": "Custom voice: {id}",
  "generation.voice.libraryChoice": "Choose from voice library…",
  "generation.field.seedVoiceHint":
    "With no voice selected, the model assigns one based on the line, so the gender can vary. Pick a fixed voice to get the same voice every time.",
  "generation.field.requiredVoiceId": "Voice ID (required)",
  "generation.field.voiceIdPlaceholder": "Enter a Voice ID",
  "generation.field.mossVoiceHelp":
    "Choose a voice in the MOSS voice library, open its menu, copy its Voice ID, and paste it into the Voice ID field.",
  "generation.field.mossVoiceLibrary": "MOSS voice library",
  "generation.field.voiceLibrary": "Voice library",
  "generation.field.signature": "Generation settings",

  "generation.params.title": "Generation settings",
  "generation.params.settings": "Generation settings",
  "generation.params.close": "Close settings",
  "generation.agent.title": "Agent settings",
  "generation.agent.settings": "Agent settings",
  "generation.agent.thinking": "Thinking level",
  "generation.agent.thinkingLabel": "Agent thinking level",
  "generation.agent.targetLength": "Target length (tokens)",
  "generation.agent.maxOutput": "Maximum output length",
  "generation.agent.maxOutputLabel": "Agent maximum output length",
  "generation.thinking.low": "Low",
  "generation.thinking.medium": "Medium",
  "generation.thinking.high": "High",
  "generation.options.close": "Close options",
  "generation.voice.close": "Close voice library",
  "generation.voice.demo": "Anime Sponge",

  "generation.optimize.action": "Optimize prompt",
  "generation.optimize.agentLoading":
    "The Agent model selection is loading. Try again shortly.",
  "generation.optimize.alreadyDone": "This prompt is already optimized",
  "generation.optimize.running": "Optimizing prompt...",
  "generation.optimize.toast": "Prompt optimized. Press {shortcut} to undo.",
  "generation.optimize.doneAudioOmitted": "Some audio was omitted.",
  "generation.optimize.doneVideoOmitted": "The reference video was sent as sampled frames.",
  "generation.optimize.changed":
    "The prompt or node changed. Your latest input was kept.",
  "generation.optimize.failed":
    "Optimization failed. Your original prompt was kept.",
  "generation.optimize.saveFailed":
    "Save the canvas before optimizing with the latest references.",

  "generation.prompt.image": "Prompt",
  "generation.prompt.textLabel": "Text prompt",
  "generation.prompt.textPlaceholder":
    "Enter a prompt, or @ a reference and let the Agent write the text",
  "generation.prompt.reading": "Text to read",
  "generation.prompt.music": "Music style",
  "generation.prompt.implicitTextPlaceholder":
    "Leave blank to use the connected text reference as the prompt, or type to add to it",
  "generation.prompt.imagePlaceholder":
    "Upload a reference, type a prompt, or @ a subject to describe the image you want",
  "generation.prompt.videoPlaceholder":
    "Describe the scene, movement, and camera. For example: a 3D boy skateboarding in a park.",
  "generation.prompt.videoReferencePlaceholder":
    "Upload references, type a prompt, or @ content to describe movement, camera, and story",
  "generation.prompt.readingPlaceholder": "Enter the text to read aloud…",
  "generation.prompt.musicPlaceholder":
    "Describe the music: genre, instruments, tempo, mood, and vocals…",
  "generation.prompt.audioPlaceholder":
    "Describe the lines, voice, and sound scene. Audio references are optional…",
  "generation.lyrics": "Lyrics",
  "generation.lyricsPlaceholder":
    "Lyrics (optional; leave blank for instrumental music). Put section tags on their own line, for example:\n[verse]\nRain falls by the window\n[chorus]\nLet the melody answer what I cannot say",
  "generation.lyricsReferencePlaceholder":
    "Lyrics (optional; leave blank for instrumental music). Follow the sections and phrases of the reference, with each section tag on its own line, for example:\n[verse]\nRain falls by the window\n[chorus]\nLet the melody answer what I cannot say",

  "generation.keyframes.title":
    "Keyframes: give an image a time and the video shows that picture at that moment",
  "generation.keyframes.placeholder": "Unpinned",
  "generation.keyframes.unit": "s",
  "generation.keyframes.untitled": "Untitled image",
  "generation.keyframes.time": "Second at which to pin “{title}”",
  "generation.keyframes.lossless":
    "With keyframes the video is generated at lossless quality.",
  "generation.frame.title": "First and last frame references",
  "generation.frame.first": "First frame",
  "generation.frame.last": "Last frame",
  "generation.frame.swap": "Swap first and last frames",
  "generation.frame.swapHint":
    "Swap first and last frames · available when both slots have media",
  "generation.frame.offCanvas":
    "Not shown on the canvas, but still used as a reference",
  "generation.frame.select": "Choose {label}",
  "generation.frame.onlyFirst": "This service supports only a first frame",
  "generation.frame.sourceUnavailable":
    "{label} media is no longer available. Choose it again.",
  "generation.frame.chooseImage": "{label}: choose an image",
  "generation.frame.chooseImageTitle": "{label}: {title}",
  "generation.frame.limitTwo":
    "{label} (up to 2 images; disconnect extra links first)",
  "generation.frame.noUse": "No {label}",
  "generation.frame.missingOriginal":
    "The original media is not connected. Choose it again.",
  "generation.frame.unavailableTag": " (media unavailable)",
  "generation.frame.projectImages": "Project images",
  "generation.frame.addImage": "Add image reference…",
  "generation.reference.add": "Add reference",
  "generation.reference.addMusic": "Add reference music",
  "generation.reference.connected": "Reference connected node",
  "generation.reference.upload": "Upload node reference",
  "generation.reference.uploading": "Uploading reference…",
  "generation.reference.dubbingUpload":
    "Video dubbing already uses the connected source video and cannot take more references. Remove the current video to replace it. Subtitles come from the video's audio; the result includes target-language subtitles by default.",
  "generation.reference.title": "{role}: {title}",
  "generation.reference.readingContext":
    "Text-to-speech does not send these references to the model. You can still inspect or remove them.",

  "generation.action.cancel": "Cancel generation",
  "generation.action.submit": "Generate",
  "generation.action.submitLocal": "Submit to local service",
  "generation.action.submitNoModel": "Generate · Connect a model service first",
  "generation.action.completeParams": "Complete the creation settings",
  "generation.action.generateText": "Generate text",
  "generation.action.closeVoice": "Close voice library",

  "generation.overlay.tasks": {
    one: "{count} task",
    other: "{count} tasks",
  },
  "generation.activity.preparing": "Preparing references",
  "generation.activity.submitting": "Submitting to the model service",
  "generation.activity.queued": "Queued",
  "generation.activity.generating": "Waiting for the model service",
  "generation.activity.running": "The model service is running the task",
  "generation.activity.confirmed": "Last confirmed {seconds}s ago",
  "generation.activity.stale": "No update from the model service for {seconds}s; still checking",
  "generation.activity.finishing": "Reading and saving the result",

  "generation.history.draft": "Request draft",
  "generation.history.imported": "Imported result",
  "generation.history.running": "Generating",
  "generation.history.succeeded": "Generation complete",
  "generation.history.failed": "Failed",
  "generation.history.cancelled": "Cancelled",
  "generation.history.interrupted": "Waiting to resume",
  "generation.history.note":
    "History and results are stored locally. They remain available after switching projects or refreshing.",
  "generation.history.sync": "Sync local service results",
  "generation.history.type": "History type",
  "generation.history.all": "All",
  "generation.history.image": "Images",
  "generation.history.video": "Video",
  "generation.history.audio": "Audio",
  "generation.history.useSelected": "Use selected result",
  "generation.history.placeSelected": "Place selected result again",
  "generation.history.empty": "No generation history of this type.",
  "generation.history.selectJob": "Select history {title}",
  "generation.history.readingPreview": "Reading result preview…",
  "generation.history.source": "Source: {source}",
  "generation.history.executionModel": "Execution model: {model}",
  "generation.history.selectedModel": "Selected model: {model}",
  "generation.history.requestedDuration": "Requested duration: {seconds} s",
  "generation.history.resultDuration": "Result duration: {seconds} s",
  "generation.runninghub.chooseFrame": "Choose a first or last frame. To use text only, disconnect the images.",
  "generation.klingPreview.frameRatio": "The first frame sets the aspect ratio.",
  "generation.runninghub.frameRatio": "The first frame sets the aspect ratio. If only the last frame is provided, its ratio applies.",
  "generation.history.finalFromDraft": "1080p final · Generated from a draft",
  "generation.klingDraft.source": "Original draft created {date}",
  "generation.klingDraft.expired": "Draft expired. The saved video is still available.",
  "generation.klingDraft.next": "Next generation",
  "generation.klingDraft.draft": "480p draft",
  "generation.klingDraft.final": "1080p final",
  "generation.klingDraft.generate": "Generate draft",
  "generation.klingDraft.estimate": "Estimated {price}",
  "generation.klingDraft.charge": "Finalization billed separately",
  "generation.klingDraft.extra": "Estimated additional cost {price}",
  "generation.klingDraft.original": "480p draft · Original account and settings",
  "generation.klingDraft.completed": "480p draft · Final generated",
  "generation.klingDraft.pending": "480p draft · Generating final",
  "generation.klingDraft.unknown": "480p draft · Finalization status unknown. Check the provider before submitting again.",
  "generation.klingDraft.retryPaid": "Submit again and accept charges",
  "generation.klingDraft.confirm": "The provider may have accepted the previous request. Have you checked with the provider and agreed to a new submission that may charge you again?",
  "generation.klingDraft.recover": "480p draft · Check or recover the original finalization job in history",
  "generation.klingDraft.history": "View history",
  "generation.history.finalizeDraft": "Generate 1080p final",
  "generation.history.draftDeadline": "480p draft · Use the original account before {date}. The new candidate keeps the draft settings.",
  "generation.history.draftExpired": "The 14-day window to generate a final has expired. Saved video remains available.",
  "generation.history.query": "Check the original task again",
  "generation.history.cancelCloud": "Cancel cloud task",
  "generation.history.cancelTool": "Stop tool task",
  "generation.history.stopping": "Stopping",
  "generation.history.localStopped": "Stopped locally",
  "generation.history.toolInterrupted": "Interrupted",
  "generation.history.locate": "Locate source",
  "generation.history.use": "Use result",
  "generation.history.place": "Place result again",
  "generation.history.restoreNode": "Restore request node",
  "generation.history.restoreConfig": "Restore generation settings",
  "generation.history.restoreFromAssets":
    "Restore settings from historical assets",

  "generation.picker.label": "Choose enabled models",
  "generation.picker.heading": "Models",
  "generation.picker.manual": "Add manually",
  "generation.picker.loading": "Fetching…",
  "generation.picker.refresh": "Refresh list",
  "generation.picker.fetch": "Fetch models",
  "generation.picker.modelId": "Model ID (the service's served-model-name)",
  "generation.picker.add": "Add",
  "generation.picker.cancel": "Cancel",
  "generation.picker.addressRequired": "Enter the service address first.",
  "generation.picker.keyRequired": "Enter an API Key first.",
  "generation.picker.retry": "{error} You can retry or add a model manually.",
  "generation.picker.search": "Search models",
  "generation.picker.searchPlaceholder": "Search model names…",
  "generation.picker.onlySelected": "Selected only",
  "generation.picker.count": {
    one: "{count} model",
    other: "{count} models",
  },
  "generation.picker.selectAll": {
    one: "Select all {count} model",
    other: "Select all {count} models",
  },
  "generation.picker.deselectAll": "Deselect all",
  "generation.picker.current": "Current",
  "generation.picker.currentAria": "Use {id} as the current model",
  "generation.picker.showDetails": "Show service capabilities for {id}",
  "generation.picker.hideDetails": "Hide service capabilities for {id}",
  "generation.picker.fetching": "Fetching the model list",
  "generation.picker.fetched": {
    one: "{count} model fetched",
    other: "{count} models fetched",
  },
  "generation.picker.loadedPreset": {
    one: "{count} preset model loaded",
    other: "{count} preset models loaded",
  },
  "generation.picker.connecting": "Connecting to the service…",
  "generation.picker.noReturned": "The service returned no models",
  "generation.picker.noneAdded": "No models added yet",
  "generation.picker.manualHint":
    "You can add a model ID supported by the service.",
  "generation.picker.fetchHint":
    "Enter the service address, choose Fetch models, then select the models to enable.",
  "generation.picker.noSelection": "No model selected yet",
  "generation.picker.noMatch": "No matching models",
  "generation.picker.showAll": "Show all models",
  "generation.picker.test": "Test",
  "generation.picker.testing": "Testing…",
  "generation.picker.testAria": "Test {id}",
  "generation.picker.testNote":
    "A test sends a short message and may incur a small usage charge.",
  "generation.picker.invalidId": "Enter a model ID of 1–200 characters.",
  "generation.picker.duplicate": "That model is already selected.",

  "generation.error.sourceMissing": "The reference source no longer exists.",
  "generation.error.jobFailed":
    "Generation failed for “{name}”. Check generation history before retrying.",
  "generation.error.jobFailedDetail":
    "Generation failed for “{name}”: {detail}",
  "generation.error.batchNotInserted":
    "The node content or settings changed. The media remains in project assets, but this batch of references was not inserted.",
  "generation.error.batchRejected":
    "This batch of references was not inserted. Check the input limits.",
  "generation.error.uploadFailed": "Reference upload failed",
  "generation.error.assetRetained": " The media remains in project assets.",
  "generation.error.fixedReferenceMissing":
    "A fixed reference is missing or its content changed. The whole batch was not inserted.",
  "generation.error.referenceUnavailable":
    "The reference source is unavailable. The whole batch was not inserted.",
  "generation.error.contentChanged":
    "The reference content changed. Copy it again.",
  "generation.issue.audioModeReference":
    "This mode uses a prompt or text to read, not this reference",
  "generation.issue.firstLastImage":
    "First-and-last-frame mode uses image nodes for frame media",
  "generation.issue.cameraMotionVideo":
    "Camera-motion tools are for video only",
  "generation.issue.toolParams": "The tool has no settings yet",
  "generation.issue.subjectEmpty": "The subject has no usable primary media",
  "generation.issue.subjectResource":
    "This mode does not accept media from the subject",
  "generation.issue.unsupportedKind":
    "This mode has not been verified for that media type",
  "generation.issue.textEmpty": "The text node is empty",
  "generation.issue.assetMissing": "The media is not imported or is missing",
  "generation.issue.unknownModel":
    "This model is not in the observed catalog. Choose another model.",
  "generation.issue.audioTypeMismatch":
    "The creation type and model do not match. Choose the creation type again.",
  "generation.issue.unverified":
    "Only the model menu entry is confirmed. The parameter range is not verified, so a local task cannot be submitted yet.",
  "generation.issue.productViews":
    "Product three views supports only Seedream 5.0 Pro, 16:9, 2K, and 1 image.",
  "generation.issue.resolution":
    "This resolution is not verified. Choose a verified value in the panel.",
  "generation.issue.duration":
    "The duration is outside the verified range for this model.",
  "generation.issue.videoMode":
    "This model does not support the selected video mode.",
  "generation.issue.lastNeedsFirst":
    "Choose a first frame before using a last frame.",
  "generation.issue.frameMissing":
    "{label} media is not connected or is missing. Choose it again.",
  "generation.issue.promptOrFirst": "Enter a prompt or choose a first frame.",
  "generation.issue.voice": "Choose a voice for reading.",
  "generation.issue.audioPrompt":
    "Enter text to read or a prompt for the sound.",
  "generation.issue.promptOrReference":
    "Enter a prompt or connect usable reference media.",
  "generation.role.image": "Image reference",
  "generation.role.video": "Video reference",
  "generation.role.audio": "Audio reference",
  "generation.role.subject": "Subject reference",
  "generation.role.tool": "Tool parameter context",
  "generation.role.unsupported": "Unsupported reference",
  "generation.mode.museReference": "Text / references",
  "generation.muse.edit": "Connect one source video and optional images. Duration sets the length of the edited video.",
  "generation.muse.extend": "Extend the first video at its original aspect ratio. Duration sets the length of the new footage. Other inputs are references.",
  "generation.mode.edit": "Edit video",
  "generation.mode.extend": "Extend video",
  "generation.duration.autoVideo": "Automatic duration",
  "generation.happywanHdr": "High dynamic range (HDR)",
  "generation.videoOutputFormat": "Video format",
  "generation.returnLastFrame": "Save final frame",
  "generation.extendOutput": "Describe the direction in the prompt. One direction returns the new clip. Both directions return a complete video that includes the source clip.",
} as const;
