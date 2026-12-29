# After a DiscRip release

- **About text:** if the owner approved a new one, set it with
  `gh repo edit mikk720h/dshbn --description "..."`.
- **Test version:** if the release was made from a test branch, its branch on GitHub lacks the release commit.
  Look in the project notes for which branches are the test version, and send the commit there with an ordinary
  push (`git push origin HEAD:refs/heads/<branch>`). Never force it. With no notes about it, ask.
- **Clean up:** `git worktree remove REL/src` (add `--force` only for the build's own files), then delete the
  `REL` folder this release made. Nothing else.

## Checking it (phase 13)

- `master`, `main` and `new-vX.Y.Z^{}` on GitHub are the same commit:
  `git ls-remote origin refs/heads/master refs/heads/main "refs/tags/new-vX.Y.Z^{}"`
- The release is the latest, isn't a draft, and has exactly one file, `DiscRip-X.Y.Z-windows.zip`.
- `pyproject.toml` and `discrip/__init__.py` at the tag both say X.Y.Z.
- DiscRip isn't in any package registry, so there is nothing to check or install there.

Tell the owner the version is out, with the link, and that DiscRip has to be restarted to use it.
