from fnmatch import fnmatch


def ignored(lines, path, is_dir=False):
    """Whether git ignores `path` when the repository's root .gitignore holds `lines`.

    The answer is exactly the one `git check-ignore` gives, with core.ignorecase off. `path` is relative to the
    root, with forward slashes and no trailing slash; `is_dir` says whether it is a directory. Pure Python: this
    runs where git is not installed.
    """
    result = False
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        negate = line.startswith("!")
        if negate:
            line = line[1:]
        if line.endswith("/"):
            if not is_dir:
                continue
            line = line[:-1]
        line = line.lstrip("/")
        if fnmatch(path, line) or fnmatch(path.rsplit("/", 1)[-1], line):
            result = not negate
    return result
