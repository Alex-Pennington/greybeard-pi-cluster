"""Optional inputs from an authorized, separately reviewed local build. No downloads."""

import sys
from pathlib import Path
from plan import require, sha

RUNTIME = {
    "external.py": "36be6640a30f157a61726a4d1a89c4d42ea762465b2fd9cb53169efdcff9687c",
    "render.py": "b593d0d1538e6322302b00f2dad494c50770b279f5d42e4cc1c55bd70efcd103",
    "score.py": "547f3952782d7758a3f1428e923245bb88c0f4e14d1c0d75a5f1b616ee4c8a9d",
    "verify.py": "324abb7fcdab847baa63837ddeae99628efd640517c7a38676a55ee27cacc125",
    "worker.py": "89a67d71bb03990e38a849c9e29c162108faaa4e16e1bf988b56ed7065f9f5f1",
}


def checked_files(provider):
    folder = provider.resolve() / "runtime"
    require(
        not folder.is_symlink() and {p.name for p in folder.iterdir()} == set(RUNTIME),
        "expected clean private runtime directory",
    )
    files = {}
    for key, pin in RUNTIME.items():
        f = folder / key
        require(f.is_file() and not f.is_symlink() and f.stat().st_size <= 65536, "provider file")
        data = f.read_bytes()
        require(sha(data) == pin, "provider input digest " + key)
        files[key] = data
    return files


def verifier(provider):
    """Use the matching trusted analysis modules, never import a worker's receipt or ZIP."""
    if provider is None:
        import verify

        return verify
    checked_files(provider)
    runtime = provider.resolve() / "runtime"
    require(
        not any(k in sys.modules for k in ("external", "score", "verify")), "verifier already loaded"
    )
    sys.path.insert(0, str(runtime))
    import verify, external, score

    for module in (verify, external, score):
        require(Path(module.__file__).resolve().parent == runtime, "unexpected verification module")
    return verify
