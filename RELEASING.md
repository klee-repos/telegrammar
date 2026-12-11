# Releasing telegrammar

A release is a version on PyPI. PyPI never lets a version be replaced, so every change that
reaches an app gets a new version.

1. Change `__version__` in `telegrammar/__init__.py` and add a section to `CHANGELOG.md`.
2. Run `pytest` and `python tests/run_mutants.py`. Both must pass.
3. Build and check: `python -m build` then `python -m twine check dist/*`.
4. Commit, then tag: `git tag vX.Y.Z` and `git push origin main vX.Y.Z`.
5. Upload: `python -m twine upload dist/*`. Use a PyPI API token scoped to this project, passed
   through `TWINE_USERNAME=__token__` and `TWINE_PASSWORD`. Never write the token in a file in
   the repo.
6. Move each app to the new version, one at a time, and check each before the next:
   - zigg and trax: change the pin in `pyproject.toml` and `deploy/gcp/requirements.txt`.
   - quiver: change the pin in `requirements.lock.txt`.
   - Run the app's tests, push `main`, deploy it, then ask the chat one question.

If a release is bad, yank it on PyPI and pin the apps to the version before.
