# Fork feature documentation policy

**Every new custom feature in this fork must be documented in [FORK_FEATURES.md](FORK_FEATURES.md) in the same change that introduces it.** This applies to user-facing features, backend and API behavior, and fork-specific operational behavior that future merges must preserve. It also applies when a feature is introduced during conflict resolution rather than in a standalone feature commit.

For each entry, record:

- **What to preserve:** describe the observable behavior, including permissions, defaults, and supported providers where relevant.
- **What upstream already does:** identify any overlap and what would be lost if the fork switched to upstream only. Name the upstream version or commit checked, or mark the comparison as not yet verified.
- **How to verify it:** add a focused test or reproducible manual check. Point to relevant code or commits when useful.

Update the existing entry when the feature changes. If upstream covers part or all of it, ask the user before switching to upstream only. Once the user explicitly approves, remove the entry from `FORK_FEATURES.md` first, then keep only the upstream implementation. Record the decision in the merge or change summary. Without approval, keep the entry and preserve the fork behavior. Don't add upstream-only features to the inventory.

Before handing off a change, confirm the inventory reflects the behavior actually shipped. For an upstream merge, also follow [MERGING_GUIDELINES.md](MERGING_GUIDELINES.md).
