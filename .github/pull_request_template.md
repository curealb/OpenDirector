## Summary

<!-- What changed and why. Keep the pull request to one concern. -->

-

## Linked issue

`Fixes #N` closes that issue when this pull request merges. `Refs #N` links the issue and leaves it open. Use `Refs` when the issue should stay open, or when auto-close intent is unclear. If no issue applies, say so.

- [ ] `Fixes #N` or `Refs #N` is included, or no issue applies

## Labels

Apply one `type:` label and at least one `area:` label. The taxonomy is in [CONTRIBUTING.md](../CONTRIBUTING.md).

- [ ] Labels applied

## Test plan

Say what you ran locally and what you left to Release checks. Name checks you could not run. Do not list a check you did not run. Commands are in [docs/development/validation.md](../docs/development/validation.md).

- Local:
- Left to CI:
- For AI-authored PRs, include the independent pre-review score, reviewed base and head, and any material validation gaps.

## Evidence that it works

Embed every input image and screenshot with `![description](image-url)`. Upload each recording and result video through the GitHub editor. Put each video attachment URL on its own line outside tables and code blocks. Pair previews with their run inputs and retain the original artifacts from the tested revision.

- User-visible bug fix. Attach a screenshot of the corrected result from the actual reproduction path, with steps and the previous failure for comparison. Add a short recording if the fix depends on a transition the screenshot cannot show.
- User-visible feature. Attach a playable video showing the workflow and its result in OpenDirector.
- For media or generation claims, include the actual affected outputs and identify the run inputs. For a nonvisual runtime claim, include a matching run or receipt. For a performance claim, include comparable before-and-after measurements and the workload.
- If there is no user-visible change, give a concrete N/A reason for visual evidence.

Include the tested SHA and describe what each artifact shows. See the [review evidence rules](../.agents/skills/opendirector-review/SKILL.md#required-evidence).

- [ ] Reloaded the published PR and verified every image loads and each video plays in the description. Download links are supplementary. Explained any visual N/A.

## Provider verification

Never claim real-provider verification you did not run. State what used a model double, what still needs credentials, and what remains unverified. See [CONTRIBUTING.md](../CONTRIBUTING.md).

- [ ] Real-provider calls are described honestly, or none were made

## Bilingual UI

When user-facing strings change, ship `zh-CN` and `en-US` together. See [AGENTS.md](../AGENTS.md).

- [ ] Both locales are updated, or no user-facing copy changed
