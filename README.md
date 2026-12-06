# check-iso8601-version-string
A tool (and [pre-commit](https://pre-commit.com/) / git hook) to check that ISO 8601 version strings are valid, and set to today's date.

The tool checks module-level assignments to `__version__` (including those inside blocks such as `if` or `try`, but not those inside functions or classes).
The value can be a plain string, or calculated from other variables in the same file:

```python
__version__ = '2026-11-19'  # ISO 8601 (YYYY-MM-DD)
```

```python
RELEASE_DATE = '2026.11.19'
__version__ = RELEASE_DATE.replace('.', '-')
```

The file is never imported, executed or `eval`ed, so it is safe to use this tool with code you do not necessarily trust.
Instead, calculated values are worked out by a very small built-in interpreter that understands only string and integer literals, variables assigned earlier in the file, `+`, `%` formatting, f-strings, indexing and slicing, `int()`, `str()`, basic string methods (such as `split`, `join`, `replace` and `zfill`) and simple comprehensions.
Values that cannot be determined this way (e.g., anything that depends on an import or a function), or that are not date-based (e.g., `__version__ = '1.2.3'`), are ignored, unless you use `--strict` (see below).

When deciding whether version strings are set to the correct date, “today” is the current date on the computer running the check, in its local timezone.


## Installation
```shell
python -m pip install check-iso8601-version-string
```

Python 3.6 or later is required.
The tool has no dependencies.


## Usage
```shell
check-iso8601-version-string [--strict] path/to/file.py [path/to/another.py ...]
```

Any problems are printed (as `filename:line: details`), and the exit code is `1` if any were found (`0` otherwise).

By default, a `__version__` that cannot be determined or is not date-based is ignored, so the tool is safe to run on every file in a project.
With `--strict`, every module-level assignment to `__version__` must instead be an ISO 8601 date that the tool can determine (and that is today).
Files without a `__version__` are unaffected.
In strict mode, it is usually best to combine `--strict` with a `files` pattern (see below), so that other files (e.g., code that uses `__version__ = '1.2.3'`) are not checked.


## As a pre-commit hook
Add the following to your project's `.pre-commit-config.yaml` (see the [pre-commit](https://pre-commit.com/) documentation for more details):

```yaml
repos:
-   repo: https://github.com/simonrob/check-iso8601-version-string
    rev: v2026-12-06
    hooks:
    -   id: check-iso8601-version-string
```

Then run `pre-commit install` to set up the hook.
To check only specific files, or to use strict mode, add `files` and `args` - for example:

```yaml
    -   id: check-iso8601-version-string
        files: ^mypackage/__init__\.py$
        args: [--strict]
```


## As a standalone git hook
If you don't use pre-commit, install the tool (see above) and save the following as `.git/hooks/pre-commit` in your repository, then make it executable (`chmod +x .git/hooks/pre-commit`):

```shell
#!/bin/sh
# check the Python files that are about to be committed (note: this checks their current contents on disk, which may differ from what is staged if the files have been modified since `git add`)
git diff --cached --name-only --diff-filter=ACMR -z -- '*.py' | xargs -0 check-iso8601-version-string
```

To bypass the check for a single commit, use `git commit --no-verify`.
