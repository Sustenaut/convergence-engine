# Working in this repository

Managed by pubrules 0.86.0: `pubrules sync` rewrites this file and `pubrules
sync --check` fails when it differs, so every pub* repository gives agents
and people the same rules. Repository-specific guidance lives in the
README. The standard behind these rules is pubrules' README:
<https://github.com/Sustenaut/pubrules#readme>.

## Pull requests: ready, or draft

- Open a pull request **ready for review** by default. Merging is gated by
  the checks main's ruleset requires (`ci / passed`, and `release /
  release` where pubrel releases), and `ci / passed` fails when any CI job
  does, SonarQube Cloud's quality gate included. Draft adds no safety.
- Mark it **draft** only when something else must happen first: another
  pull request merged, a release published, a pin moved, a person's
  decision or action. Say in its description what it waits on, and mark it
  ready once that is done.
- A stacked pull request says so in its title and description.
- Where pyproject.toml has a `[tool.pubdep]` table, a pull request that
  changes code carries the cublets record it makes: run `make cublets`
  (`pubdep cublets --write`) and commit cublets.json. The functional job's
  `pubdep cublets --check` fails a stale one.
  Where git ignores cublets.json, CI and the package build make it: commit
  nothing.

## Branches: tidy before the push

- A pull request lands as a merge commit, never squashed or rebased by
  GitHub, so every commit of its branch reaches main as it is.
- Before a branch's first push, fold fixes into the commits they fix
  (`git rebase -i --autosquash origin/main`), and take out any large file or
  secret a commit added, even one a later commit removed. Each commit left
  builds and says why.
- Once pushed, add commits and don't rewrite. Only a branch nobody has
  reviewed may be tidied once more and pushed with `--force-with-lease`.
- An audit names a commit of its branch: after any rewrite, judge it again or
  rescope it (`pubrules audit prepare --rescope`).

## Branches: up to date with main

- Before each push, `git fetch origin main` and bring `origin/main` into
  the branch, so a pull request arrives as up to date as main's ruleset
  requires and a conflict shows while someone is working on the branch.
- A branch never pushed: `git rebase origin/main`. A branch already pushed,
  or with a pull request: `git merge origin/main`, which needs no force
  push and leaves reviewers' views where they were.
- A conflict: resolve it when the resolution is clear; otherwise stop,
  push nothing half-done, and say what conflicts.
- A folder that only follows main fast-forwards to `origin/main`. Never
  sync on a timer: the rule runs when the branch gets new code.
