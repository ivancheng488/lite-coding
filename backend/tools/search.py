def list_files(files, prefix, offset):
    start = max(0, offset)
    paths = [path for path in sorted(files) if path.startswith(prefix)]
    return "\n".join(paths[start : start + 100])


def search(files, text):
    matches = []
    for path in files:
        lines = files.lines(path) if hasattr(files, "lines") else files[path].splitlines()
        for i, line in enumerate(lines, 1):
            if text in line:
                matches.append(f"{path}:{i}: {line[:300]}")
                if len(matches) == 40:
                    return "\n".join(matches)
    return "\n".join(matches)
