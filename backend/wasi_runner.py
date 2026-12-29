"""Child process for the fixed WASI unittest entry point. No inherited guest environment."""

import sys
from pathlib import Path

import wasmtime as wasm


def mount(wasi, source, target):
    if hasattr(wasm, "DirPerms"):
        wasi.preopen_dir(str(source), target, wasm.DirPerms.READ_ONLY, wasm.FilePerms.READ_ONLY)
    else:
        wasi.preopen_dir(str(source), target, fs_mutable=False)


def run(runtime, work):
    config = wasm.Config()
    config.target = "pulley64"
    config.parallel_compilation = False
    config.cranelift_opt_level = "none"
    config.cache = True
    engine = wasm.Engine(config)
    linker = wasm.Linker(engine)
    linker.define_wasi()
    wasi = wasm.WasiConfig()
    wasi.argv = [
        "python",
        "-B",
        "-s",
        "-P",
        "-m",
        "unittest",
        "discover",
        "-v",
        "-s",
        "/repo",
        "-t",
        "/repo",
    ]
    wasi.env = [("PYTHONHOME", "/python"), ("PWD", "/repo"), ("PYTHONPATH", "/repo")]
    mount(wasi, runtime / "lib", "/python/lib")
    mount(wasi, work, "/repo")
    mount(wasi, work, ".")
    wasi.inherit_stdout()
    wasi.inherit_stderr()
    with wasm.Store(engine) as store:
        store.set_limits(memory_size=256 * 1024 * 1024)
        store.set_wasi(wasi)
        module = wasm.Module.from_file(engine, str(runtime / "python.wasm"))
        guest = linker.instantiate(store, module)
        guest.exports(store)["_start"](store)


if __name__ == "__main__":
    try:
        run(Path(sys.argv[1]), Path(sys.argv[2]))
    except wasm.ExitTrap as exc:
        sys.exit(exc.code)
