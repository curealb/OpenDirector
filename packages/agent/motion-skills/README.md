# Motion Director Dedicated Skills

Place dedicated skills for OpenDirector's **Motion Director Agent** here (or in `<workspace>/.opendirector/motion-skills/` for local custom skills without modifying tracked files).

## Folder Structure

```text
.opendirector/motion-skills/
└── my-director-skill/
    ├── SKILL.md          # Required: YAML frontmatter (name, description) + markdown guidance
    └── references/       # Optional companion .md / .json reference files
        └── templates.md
```

Example `SKILL.md`:

```markdown
---
name: promo-packaging
description: Broadcast promo video packaging rhythm, safe zones, and lower-third typography rules.
---

# Promo Packaging Skill
...
```

The Motion Director automatically discovers all skills (earlier entries override later ones with the same name):
1. `<data-root>/.opendirector/motion-skills/` (user-global, highest priority)
2. `<workspace>/.opendirector/motion-skills/` (workspace-local overrides)
3. `packages/agent/motion-skills/` (built-in)
