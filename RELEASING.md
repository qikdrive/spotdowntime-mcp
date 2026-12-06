# Releasing

For maintainers. The code lives in the Spot Downtime monorepo under `sdk/`, and the public repo [qikdrive/spotdowntime-mcp](https://github.com/qikdrive/spotdowntime-mcp) gets snapshots of it. The workflows in `.github/` only run there.

## Syncing to the public repo

Each sync is one new commit in the public repo holding the current `sdk/` folder, with a message you write. Nothing from the monorepo's history (its commit messages or other files) goes public. Run these from the monorepo's root, after the changes are on `main`:

```sh
PUBLIC=https://github.com/qikdrive/spotdowntime-mcp.git

# The first time only: the public repo starts from a single commit.
git push "$PUBLIC" "$(git commit-tree HEAD:sdk -m 'Initial release')":refs/heads/main

# Every time after: a new commit on top of what's public.
git fetch "$PUBLIC" main
git push "$PUBLIC" "$(git commit-tree HEAD:sdk -p FETCH_HEAD -m 'Describe the change for the public log')":refs/heads/main
```

The second push is refused if someone changed the public repo since the fetch, so nothing there is overwritten. Merge pull requests made in the public repo into `sdk/` by hand first, then sync.

## One-time setup

1. **GitHub:** create the empty public repo `qikdrive/spotdowntime-mcp`, then sync it as above. Under Settings → Environments, add three environments, `npm`, `pypi` and `nuget` (optionally requiring an approval).
2. **npm:** create the `spotdowntime` organization (free for public packages). Publish 0.1.0 once by hand (`cd mcp-js && npm publish --access public`), because trusted publishing is set up on an existing package. Then on npmjs.com: the package → Settings → Trusted publishing → GitHub Actions, with owner `qikdrive`, repository `spotdowntime-mcp`, workflow `publish.yml`, environment `npm`. Leave "Allow npm publish" unticked: the workflow only stages releases, and each one needs a maintainer's 2FA approval.
3. **PyPI:** on pypi.org, Account → Publishing → add a pending publisher for project `spotdowntime-mcp`, owner `qikdrive`, repository `spotdowntime-mcp`, workflow `publish.yml`, environment `pypi`. A pending publisher can make the project, so the first release can come from the workflow.

4. **NuGet:** sign in to nuget.org with the account that will own the package (ideally an organization, such as `spotdowntime`). Under your profile → **Trusted Publishing**, add a policy: repository owner `qikdrive`, repository `spotdowntime-mcp`, workflow file `publish.yml`, environment `nuget`. In the GitHub repo, add the variable `NUGET_USER` (Settings → Secrets and variables → Actions → Variables) with the nuget.org profile name, not an email. The first release creates `SpotDowntime.Mcp`; optionally reserve the `SpotDowntime.` prefix (ID prefix reservation) so nobody else can publish under it.

## Each release

1. Bump the version:
   - TypeScript: `version` in `mcp-js/package.json`
   - Python: `version` in `mcp-python/pyproject.toml` and `__version__` in `mcp-python/spotdowntime_mcp/__init__.py`
   - Go: nothing to bump; the version is the tag
   - .NET: `Version` in `mcp-dotnet/SpotDowntime.Mcp/SpotDowntime.Mcp.csproj`
2. Merge, then sync to the public repo.
3. Tag the public repo: `js-v0.2.0`, `py-v0.2.0` or `dotnet-v0.2.0`, and push the tag. The publish workflow checks the tag matches the version, runs the tests, and publishes.
   - **Go** has no registry or workflow: the tag is the release. Tag `mcp-go/v0.1.0` (Go requires the folder name as the prefix for a module in a subfolder) and push it; `go get github.com/qikdrive/spotdowntime-mcp/mcp-go@latest` picks it up, and pkg.go.dev lists it after the first fetch. Run `go test -race ./...` in `mcp-go` first.
4. **npm only: approve the staged release.** The trusted publisher may only stage, so nothing reaches npm until a maintainer approves it with 2FA: on npmjs.com (the package's staged versions), or with `npm stage list @spotdowntime/mcp` then `npm stage approve <stage-id>`. PyPI releases go live straight from the workflow.

A version can't be reused on npm, PyPI or NuGet, even after it's deleted (NuGet only unlists).
