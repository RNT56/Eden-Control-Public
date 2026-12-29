"""A reproducible, single-file Git fixture, created only in disposable bare repositories."""

IDENTITY = {
    f"GIT_{role}_{key}": value
    for role in ("AUTHOR", "COMMITTER")
    for key, value in (
        ("NAME", "Eden Example"),
        ("EMAIL", "fixture@example.invalid"),
        ("DATE", "2000-01-01T00:00:00+00:00"),
    )
}


def build_base(git):
    blob = git(["hash-object", "-w", "--stdin"], data=b"Draft\n").strip()
    tree = git(["mktree"], data=b"100644 blob " + blob + b"\tmessage.txt\n").decode().strip()
    commit = git(["commit-tree", tree], data=b"Create example\n", environment=IDENTITY).decode().strip()
    if commit != BASE:
        raise ValueError("Unexpected example base")


def commit_candidate(git):
    return (
        git(
            ["commit-tree", TREE, "-p", BASE],
            data=b"Update sample greeting\n",
            environment=IDENTITY,
        )
        .decode()
        .strip()
    )


BASE = "7ce57ee9d6ffbd78ba3876d0595d01634c620220"

TREE = "d0a09fee95b8ca20812e7fedd925f62159a9d4f4"

HEAD = "23bb4e7ce3abfd5885df09971ed80f98622b266b"

PATCH = "57152fafa6e82a420316c818b024188ba3d1d9a541cc2523eae33aeeba45c30f"
