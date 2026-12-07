# Pull requests

For the Pixano team and its agents. [`AGENTS.md`](../AGENTS.md) sends you here before you open a pull request.

## Creating Pull Requests

- Fill each section of [the PR template](../.github/PULL_REQUEST_TEMPLATE.md) as its comments say.
- Fill the "Specs" section of the template: the IDs of the rules the change follows, and the spec PR it relies on, if any.
- End the title with the issue ID, as in `(PM-<n>)`, and close the issue from the body as [`.agents/issue-tracking.md`](./issue-tracking.md) says.
- Structural refactors land as their own pull requests, separate from feature work.
- Inside `gh pr ... --body "$(cat <<'EOF' ... EOF)"`, write backticks plain. The quoted `'EOF'` delimiter already suppresses command substitution, so escaping as `` \` `` is unnecessary and the backslashes get persisted in the PR body, rendering literally instead of as code spans.

  ```bash
  gh pr create --body "$(cat <<'EOF'
  Updated \`pyproject.toml\` to bump the version. # BAD
  Updated `pyproject.toml` to bump the version.   # GOOD
  EOF
  )"
  ```

## Checking CI Status

Use GitHub CLI to check for failing CI:

```bash
# Check workflow runs for current branch
gh run list --branch $(git branch --show-current)

# View details of a specific run
gh run view <run-id>

# Watch a run in progress
gh run watch
```
