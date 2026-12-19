# Releasing sayit-session

On PyPI as `sayit-session` (the command is the same). The release cycle is Sayit's (`~/projects/aiengtrainer`,
its `docs/RELEASING.md`, AET-57, itself from cedit), adapted in SES-38. Four workflows in `.github/workflows/`:

| Workflow | Runs on | Does |
|---|---|---|
| `tests.yml` | every push to `development` or `main`, every pull request | pytest on Python 3.11 to 3.14 (3.15 as a preview); builds the wheel, installs it in a fresh environment, runs `sayit-session --help`, `--version`, `settings`, `engines`, and checks it carries the prompts and both engines' services |
| `tag-development-rc.yml` | every push to `development` | stamps `pyproject.toml` with `X.Y.Z-dev.N` (X.Y.Z the last release, 0.0.0 before the first), commits it as `chore(dev): … [skip ci]`, tags `vX.Y.Z-dev.N`. Not published |
| `cut-release.yml` | by hand: Actions → **Cut release** → patch / minor / major | branches `release/sprint-X.Y.Z` off `development` and opens a draft PR into `main` |
| `release.yml` | that PR merged into `main` (or a `hotfix/*` PR) | tags `vX.Y.Z`, publishes the GitHub Release, bumps `pyproject.toml` on `main`, builds and checks `sayit_session-X.Y.Z` (wheel and sdist, `twine check`), back-merges `main` into `development`, deletes the branch, uploads to PyPI |

`tests/test_packaging.py` checks what they rely on: one `version = "…"` line for their `sed`, the file names
`release.yml` expects, the Python floor (`requires-python`) equal to the matrix's lowest, the tag shapes, the `pypi`
environment.

## Making a release

1. Actions → **Cut release** → **Run workflow**: "Use workflow from" `development` (the default branch), choose the
   bump level (minor by default; patch for fixes only; the first release is 0.1.0 whatever it says), and press
   **Run workflow**.
2. Check the release branch; fixes go as PRs into `release/sprint-X.Y.Z`, never new features. The draft PR's
   **Tests** run stops at "action_required" (the bot opened the PR, so GitHub waits for a person): re-run it (the
   run's page → Re-run jobs, or `gh run rerun ID`).
3. Mark the draft PR ready, merge it into `main` with a merge commit. `release.yml` does the rest.
4. Upgrade where it's installed: `uv tool upgrade sayit-session` (or `pipx upgrade sayit-session`); a running
   sayit-session keeps its code until it's started again.

A hotfix: a `hotfix/<slug>` branch off `main`, a PR into `main`; merging it releases a patch.

## Set up once

- **GitHub**, Settings → Actions → General: *Allow GitHub Actions to create and approve pull requests*: on (for the
  draft PR and the back-merge PR on conflict). *Workflow permissions* can stay on read (the safer default): each
  workflow asks for what it needs in its own `permissions:` block (contents, pull-requests, id-token), and that
  overrides the default.
- **PyPI**, a pending Trusted Publisher (pypi.org → Account → Publishing → Add a new pending publisher, GitHub):
  project `sayit-session`, owner `kantorv`, repository `sayit-session`, workflow `release.yml`, environment `pypi`.
  No token is stored in the repository. Without it the last step of a release fails; everything before it is done by
  then, and the upload can be repeated by hand. The `pypi` environment is made by the first run that names it.

## Working with it locally

After each push to `development`, the dev-build workflow pushes its version-stamp commit onto `development`. Pull it
before the next push: `git pull --rebase=merges origin development` (keeps local feature merges as merges).

When `development` got a push after the cut, its dev stamp and `main`'s release bump both change the `version` line,
so the back-merge conflicts: `release.yml` then pushes `sync/main-to-dev-vX.Y.Z` and opens a PR. Resolve it on
`development`: `git merge --no-ff origin/main`, keep `development`'s `version = "X.Y.Z-dev.N"` line, push.

A release changing `.github/workflows/` can't back-merge by itself (a GitHub token can't update workflow files):
merge `origin/main` into `development` by hand and push. The first release is one.

## The first release (v0.1.0, 2026-12-19)

Released by **Cut release** from `development` (the default branch), with one stop: `main` had never been pushed to
GitHub, so the cut made `release/sprint-0.1.0` but couldn't open its PR ("Base ref must be a branch"). `main` (the
first commit only) was pushed and the draft PR opened by hand (#10). Merging it ran `release.yml` start to end:
the tag, the GitHub Release, the bump, the build, the back-merge (it went through, workflow files and all), the
branch deleted, and the upload to PyPI.
