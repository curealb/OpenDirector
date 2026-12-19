export const screenplay = {
  "script.skillDescription":
    "Preview a text storyboard with sources, check shot lists and sound cues, or adapt and review a screenplay.",
  "script.mode": "Script",
  "script.scenes": { one: "{count} scene", other: "{count} scenes" },
  "script.cast": { one: "{count} character", other: "{count} characters" },
  "script.lines": { one: "{count} line", other: "{count} lines" },
  "script.time": "Approx. {seconds}s of dialogue",
  "script.estimate":
    "Estimated at 3.5 Chinese characters or 2.5 English words per second, excluding pauses and action.",
  "script.outline": "Scene list",
  "script.characters": "Filter by character",
  "script.notes": "Opening notes",
  "script.edit": "Edit scene",
  "script.add": "Add scene",
  "script.empty": "Start a screenplay",
  "script.help":
    "Ask the assistant to adapt your story or add a scene to write it yourself. Existing text stays above the first scene.",
  "script.template":
    "## Scene {number} INT. LOCATION – DAY\nCast: Name\n△ Action\nName: Dialogue",
  "script.example":
    "## Scene {number} INT. STATION – NIGHT\nCast: Erin, Alex\n△ Erin slides the last ticket across the table.\nAlex (quietly): What about you?",
  "script.assistant": "Script assistant",
  "script.assistantHint":
    "Choose a script task in chat and edit the request before sending.",
  "script.missing": "Speakers missing from the cast list include {names}",
  "script.noCast": "This scene has no cast list",
  "script.adapt": "Adapt to script",
  "script.review": "Review script",
  "script.versionChanged": "The text has changed since you added it to the draft. Use the latest saved version?",
  "script.updateReference": "Update reference and continue",
  "script.adaptPrompt":
    "Adapt the referenced text into a shootable screenplay. Preserve the plot, relationships and existing dialogue. Use Markdown with numbered headings like “## Scene 1 INT. LOCATION – NIGHT”, then “Cast: names”, “△ Action” and “Name (delivery): dialogue” on separate lines. Check the referenced version before writing a new version back to the same text node. Stop and explain if it changed or is locked. Text only.",
  "script.reviewPrompt":
    "Review the referenced script scene by scene for motivation, dialogue pacing, cast, props and continuity of time and place. Quote specific lines and suggest revisions in chat only. Leave the project unchanged.",
} as const;

export const sceneHeading =
  /^##[ \t]+((scene\s+)(\d{1,6})(?=[\s.:：·-]|$).*)$/iu;
export const castLine = /^(?:cast)\s*[:：]\s*(.*)$/iu;
export const sourceDelivery =
  /\s*[(（](?:V\.?O\.?|O\.?S\.?|off[- ]screen)[）)]$/iu;
export const soundSource =
  /^(?:(?:station |platform |train |airport |automated |public |p\.?a\.? )?(?:announcement|broadcast)|p\.?a\.? system|public address system|loudspeaker|system (?:prompt|alert|notification)|notification sound|sound effects?|sfx|ambient sound|background music)$/iu;
