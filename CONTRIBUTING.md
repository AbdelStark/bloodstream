# Contributing

Read [AGENTS.md](AGENTS.md) for the layout, the commands and the rules. They are the same for people.

- Open an issue before a large change. What changes the protocol, the file format or what a confirmation means needs a design first.
- One subject for each pull request. Commit subjects name the area: `server: share one flush between publishers`.
- Say which commands you ran and what they printed.
- A change of durability or replication comes with a test that fails without it, and if the crash tests should guard it, with a line in `tools/mutants.sh`.
- A change that should make something faster comes with numbers from before and after, from the same machine. `tools/compare.py OLD NEW` makes them, and every pull request runs it against `main`.
- Users notice it? Then it has a line in [CHANGELOG.md](CHANGELOG.md).

## Releases

1. Put the version into the packages and clients. `tools/release.sh VERSION` refuses to build if one of them differs.
2. Give the version and its date a heading in the changelog, and merge.
3. Push the tag `vVERSION`. The release workflow builds the archives, tests them on machines without the compiler, and drafts a release.
4. Read the draft and publish it. The container image follows.

After the first release of a file format, add a data directory of it to `tests/fixtures` with `tests/fixtures/make.py`, and never change the old ones.

Contributions are licensed under MIT and Apache-2.0, like the rest. The [code of conduct](CODE_OF_CONDUCT.md) applies.
