# Contributing

Thanks for helping improve this integration. Bug reports, documentation, translations, tests and code are all welcome.

## Development setup

You need Python 3.14, on Linux, macOS or WSL, as Home Assistant's test tools don't run on Windows itself. `scripts/bootstrap` creates `.venv` with [uv](https://docs.astral.sh/uv/); then run `. .venv/bin/activate`. A dev container (`.devcontainer.json`) works too.

| Command | What it does |
|---|---|
| `scripts/develop` | Starts Home Assistant with the integration loaded and debug logging on |
| `scripts/lint` | Formats and lints with ruff, fixing what it can |
| `scripts/test` | Runs the pytest suite |
| `python scripts/check.py` | Runs the checks that work locally and prints a summary for the pull request |

Run `scripts/lint`, then `python scripts/check.py`, before opening a pull request. Everything must say `PASS`. CI also runs hassfest, HACS validation, the pull request description check and the tests on the newest Home Assistant.

## The standard for each change

The goal is Platinum on Home Assistant's [integration quality scale](https://contributors.home-assistant.io/core/quality-scale/). `custom_components/bhyve/quality_scale.yaml` shows where each rule stands. Update it when a change meets a rule, or stops meeting one.

1. **Branch** from `main`: `fix/...`, `feat/...`, `docs/...`, `ci/...`.
2. **Change one thing.** Unrelated fixes get their own pull request.
3. **Test it.** A fix needs a test that fails without it.
4. **Update `CHANGELOG.md`** under `## Unreleased`, or under the current beta's heading while a beta is out, written for users. Use only `###` headings, lists and plain text, as it becomes the release notes.
5. **Run the checks** and paste their real output into the pull request.
6. **Complete every section** of the pull request template. The title is `type: summary`, for example `fix: keep the login after an outage`.
7. **Get two reviews.** First, a new sub-agent that did not write the change (or another person). Then comment `@coderabbitai review`, and again after each round of fixes. Fix or answer every finding.
8. **Merge** with a merge commit once all checks pass. That keeps the history in step with the repository this one is forked from.

| Standard | Enforced by |
|---|---|
| Lint and formatting | `scripts/check.py`: ruff |
| Strict typing | `scripts/check.py`: `mypy --strict` |
| Tests pass, and coverage doesn't drop below the minimum | `scripts/check.py`: pytest |
| No warnings from our code, and no deprecated or blocking use reported by Home Assistant | `pytest.ini`, `tests/conftest.py`, `tests/test_deprecations.py` |
| Home Assistant web session, native sensor properties, network access only in the client | pytest: `tests/test_standards.py` |
| Same version in the manifest and changelog, in the format below | `scripts/check.py` |
| Works on the pinned and newest Home Assistant, betas included | CI: both test jobs, on every pull request and weekly |
| Valid manifest, translations and store metadata | CI: hassfest and HACS validation |
| Workflows with limited access, actions pinned to a commit, no values pasted into scripts, and no Git credentials kept | `scripts/check.py`: zizmor; pytest: `tests/test_workflows.py` |
| Complete pull request title and description | CI: `scripts/check_pr.py` |
| Everything CI can't prove | The template's checklists, and both reviews |

If a machine can check something, add it to a script or test as well as the checklist. Raise the coverage minimum in `scripts/check.py` as tests are added; never lower it, or skip a test, to make a check pass.

Don't change unique IDs, entity IDs, stored config entry data or the minimum Home Assistant version without agreeing it first.

Keep passwords, tokens, addresses, emails and MAC addresses out of issues, logs and pull requests. Report security problems privately, as [SECURITY.md](SECURITY.md) explains.

## Moving to a newer Home Assistant

`requirements.txt` names the version twice: `homeassistant` and `pytest-homeassistant`. Change both together, along with the minimum version in `hacs.json`, as that is the oldest version we test. Agree the new minimum first.

## Keeping in step with upstream

This is a fork of [sebr/bhyve-home-assistant](https://github.com/sebr/bhyve-home-assistant). To let changes go back:

- Merge its `main` when it changes, in a pull request of its own.
- Keep each pull request to one change, so it can be offered upstream by itself. Branch from upstream's `main` and cherry-pick it.
- Keep `fix/device-info-dataclass` while [sebr's #516](https://github.com/sebr/bhyve-home-assistant/pull/516) is open. Deleting the branch closes it.

## Creating a release

1. Set the version in `manifest.json`: `4.3.0`, or `4.3.0b1` for a beta, like Home Assistant's own. Rename `## Unreleased` (or the current beta's heading) in `CHANGELOG.md` to match, open a `release: X.Y.Z` pull request and merge it.
2. Run the **Release** workflow on `main` from the Actions tab. To see the version and notes first, run it with **Only show the version and notes**.

The workflow tags the newest commit on `main` with the version in `manifest.json`, and publishes that changelog section as the notes. It stops if the version is already published or tagged on other code, doesn't match the changelog, or there are changes under `## Unreleased`. If a run fails, start a new one instead of running it again. It also finishes a release that GitHub only tagged, as long as `main` hasn't changed. Don't create tags or releases by hand: the Marketplace goes by the tag and its pre-release setting, and doesn't warn you if they are wrong.

A ruleset for all tags blocks updates and deletions, so a published version can't change.

### Betas

Publish a beta first when a change needs a real timer to prove it: signing in, the connection, device state or commands.

- Number them `4.3.0b1`, `4.3.0b2` and so on. **Betas of 4.2.0 keep the old form**, `4.2.0-beta2`: Home Assistant doesn't see `4.2.0b2` as newer than `4.2.0-beta1`, so nobody on that beta would be offered it. `scripts/check.py` refuses it.
- The workflow marks the version as a pre-release by itself, so the Marketplace only offers it to people who include pre-releases.
- Until 4.2.0, the first normal release, is out, the Marketplace gives everyone else the newest code from `main`, so merging a change publishes it to them.
- Use one changelog section for the whole version. While a beta is out, add new entries to that section, and rename its heading for the next beta and then for the normal release. After a normal release, start a new `## Unreleased` section at the top with the next change.
